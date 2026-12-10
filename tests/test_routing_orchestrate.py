"""The router inside the orchestrator, the repair loop and the scenario author (DarkFactory#12).

Offline: MemoryOps, fake providers (a FakeExecutor that reads the route on each request and can report a provider as
unable to start), fixture board snapshots and, for repair, a local bare git repository. No CLI, no network."""
import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from darkfactory import orchestrate as orch
from darkfactory import router as rt
from darkfactory.executor import FakeExecutor, RunResult
from darkfactory.ledger import build_ledger, render_markdown
from darkfactory.orchestrate import parse_markers, run_git
from darkfactory.repair import parse_history
from tests.test_orchestrate import A, B, C, D, E, FIX, Harness, SpyOps, item_of, load_plan, load_snapshot, split
from tests.test_repair import FIX_CHANGE, USELESS, Gate, RepairBase, agent
from tests.test_router import cand, policy_dict, spec
from tests.test_scenario import AuthorHarness


def snapshot_with(**edits):
    """The fixture board with labels, estimate or workstream changed per issue key: {key: {field: value}}."""
    snap = load_snapshot()
    snap.items = [replace(i, **edits.get(i.key, {})) for i in snap.items]
    return snap


class ProviderFake(FakeExecutor):
    """FakeExecutor that reads ``request.route``. ``down`` maps a provider to the unavailability reason it reports when a
    run is started on it (nothing ran: the way the Codex and Claude executors report a model or login failure)."""

    def __init__(self, ops, down=None, limits=(), **kw):
        super().__init__(ops, **kw)
        self.down, self.limits = dict(down or {}), set(limits)
        self.seen: list[tuple[str, str]] = []        # (issue, provider) at the moment each run started

    def _behaviour(self, req):
        def run(r, ex):
            route = r.route
            self.seen.append((r.key, route.provider if route else None))
            if route is not None and route.provider in self.down:
                return RunResult(ok=False, exit_code=1, output="could not start",
                                 details={"unavailable": {"reason": self.down[route.provider], "detail": "stub"}})
            if route is not None and route.provider in self.limits:      # a quota error after the run had started
                return RunResult(ok=False, exit_code=1, output="limit",
                                 details={"provider_limit": {"reason": "quota-exhausted", "detail": "usage limit"}})
            return ex._apply(super(ProviderFake, ex)._behaviour(r), r)
        return run

    def routes(self):
        return [(c.key, c.route.provider, c.route.model, c.route.rule) for c in self.calls if c.route is not None]


def routed_policy(**edits):
    d = policy_dict(rules=[
        {"id": "docs-only", "match": {"role": "implementer", "labels_any": ["agent-docs-only"]},
         "route": spec(cand("claude", "haiku", "low"), minutes=30, usd=1)},
        {"id": "large", "match": {"role": "implementer", "estimate_min": 2}, "route": spec(cand("codex", "gpt-big", "high"), cand("claude", "sonnet", "high"), minutes=120)},
        {"id": "design", "match": {"role": "implementer", "kind": "design"}, "route": spec(cand("claude", "sonnet", "high"), minutes=45, usd=3)},
    ])
    d.update(edits)
    return rt.validate_policy(d)


def new_harness(policy=None, availability=None, down=None, limits=(), snap=None, **kw):
    snap = snap or load_snapshot()
    ops = SpyOps({(i.repo, i.number): i.status for i in snap.items})
    router = rt.Router(policy or routed_policy(), availability or rt.Availability())
    h = Harness(snap=snap, ops=ops, executor=ProviderFake(ops, down, limits), router=router, **kw)
    h.router = router
    return h


class TwoTicketsRoutedDifferently(unittest.TestCase):
    """Acceptance 1 (the label, kind and estimate part) and acceptance 5 (marker and events)."""

    def setUp(self):
        self.snap = snapshot_with(**{
            A: {"labels": ["dark-factory", "factory-tooling", "kind: implementation", "agent-docs-only"], "estimate": 1},
            B: {"labels": ["dark-factory", "factory-tooling", "kind: implementation"], "estimate": 2, "forecast_finish": "2026-12-15"}})
        self.h = new_harness(snap=self.snap)
        self.report = self.h.run(max_slices=1)

    def test_the_two_roots_go_to_different_providers_by_label_and_estimate(self):
        got = {k: (p, m, rule) for k, p, m, rule in self.h.executor.routes()}
        self.assertEqual(got[A], ("claude", "haiku", "docs-only"))
        self.assertEqual(got[B], ("codex", "gpt-big", "large"))
        self.assertEqual({o.outcome for o in self.report.outcomes.values()}, {"review"})

    def test_the_budget_of_the_route_reaches_the_request(self):
        calls = {c.key: c.route for c in self.h.executor.calls}
        self.assertEqual((calls[A].budget_minutes, calls[A].budget_usd), (30, 1))
        self.assertEqual((calls[B].budget_minutes, calls[B].budget_usd, calls[B].effort), (120, None, "high"))
        self.assertEqual(calls[A].permission["tool_profiles"], ["git", "gh", "python"])
        self.assertEqual(calls[B].permission["sandbox"], "workspace-write")

    def test_the_run_marker_carries_provider_model_effort_and_rule(self):
        text = "\n".join(self.h.comments(A))
        self.assertIn(f"<!-- dark-factory:run issue={A} attempt=1 state=started role=implementer provider=claude model=haiku "
                      "effort=low rule=docs-only -->", text)
        m = parse_markers(self.h.comments(A), A)[0]
        self.assertEqual((m.role, m.provider, m.model, m.effort, m.rule), ("implementer", "claude", "haiku", "low", "docs-only"))
        # the finished marker keeps its old shape
        self.assertIn(f"<!-- dark-factory:run issue={A} attempt=1 state=finished outcome=review -->", text)

    def test_events_carry_provider_and_model(self):
        ev = {(e["event"], e.get("issue")): e for e in self.h.events if e["event"] in ("route", "dispatch", "executor_finished")}
        for name in ("route", "dispatch", "executor_finished"):
            self.assertEqual((ev[(name, A)]["provider"], ev[(name, A)]["model"]), ("claude", "haiku"), name)
            self.assertEqual((ev[(name, B)]["provider"], ev[(name, B)]["model"]), ("codex", "gpt-big"), name)
        r = ev[("route", B)]
        self.assertEqual((r["role"], r["attempt"], r["rule"], r["profile"], r["effort"]), ("implementer", 1, "large", "delivery", "high"))
        self.assertEqual(r["budget"], {"minutes": 120})
        self.assertEqual(r["skipped"], [])

    def test_the_ledger_shows_provider_and_model_per_issue(self):
        raw = "\n".join(json.dumps(e) for e in self.h.events)
        ledger = build_ledger(raw)
        text = render_markdown(ledger)
        self.assertIn("Provider / model", text)
        self.assertIn("implementer claude/haiku (low)", text)
        self.assertIn("implementer codex/gpt-big (high)", text)
        self.assertIn("## Routing", text)
        self.assertNotIn("Unknown event types\n\nEvery event", text)        # route events are known to the ledger
        self.assertEqual(ledger.unknown, [])

    def test_the_report_names_the_route_of_each_run(self):
        self.assertEqual(self.report.to_dict()["routes"][A], "claude/haiku")
        self.assertEqual(self.report.to_dict()["routes"][B], "codex/gpt-big")

    def test_the_kind_label_selects_a_route_too(self):
        h = new_harness(snap=snapshot_with(**{A: {"labels": ["dark-factory", "factory-tooling", "kind: design"]}}))
        h.run(max_slices=1)
        got = {k: (p, m, r) for k, p, m, r in h.executor.routes()}
        self.assertEqual(got[A], ("claude", "sonnet", "design"))
        self.assertEqual(got[B][2], "default:implementer")


class NoRoutingIsToday(unittest.TestCase):
    def test_nothing_changes_without_a_router(self):
        h = Harness()
        report = h.run(max_slices=1)
        self.assertEqual(report.to_dict().get("routes"), None)
        self.assertTrue(all(c.route is None for c in h.executor.calls))
        self.assertFalse([e for e in h.events if e["event"] in ("route", "route_held")])
        for e in h.events:
            if e["event"] in ("dispatch", "executor_finished"):
                self.assertNotIn("provider", e)
        self.assertNotIn("provider=", "\n".join(h.comments(A)))
        self.assertIn(f"<!-- dark-factory:run issue={A} attempt=1 state=started -->", "\n".join(h.comments(A)))


class UnavailableProviders(unittest.TestCase):
    """Acceptance 3: skipped with a recorded reason; none available means held, not failed."""

    def test_an_unavailable_provider_is_skipped_and_the_reason_recorded(self):
        h = new_harness(availability=rt.Availability.fixed(codex=("not-logged-in", "codex login status: no")),
                        snap=snapshot_with(**{B: {"labels": ["dark-factory", "factory-tooling", "kind: implementation"], "estimate": 2, "forecast_finish": "2026-12-15"}}))
        report = h.run(max_slices=1)
        self.assertEqual(h.executor.routes()[0][1], "claude")
        self.assertEqual({k: p for k, p, _m, _r in h.executor.routes()}, {A: "claude", B: "claude"})
        ev = next(e for e in h.events if e["event"] == "route" and e["issue"] == B)
        self.assertEqual(ev["skipped"], [{"provider": "codex", "model": "gpt-big", "reason": "not-logged-in", "detail": "codex login status: no"}])
        self.assertEqual({o.outcome for o in report.outcomes.values()}, {"review"})
        text = render_markdown(build_ledger("\n".join(json.dumps(e) for e in h.events)))
        self.assertIn("skipped: codex/gpt-big not-logged-in", text)

    def test_when_no_provider_is_available_every_issue_is_held_and_none_fails(self):
        h = new_harness(availability=rt.Availability.fixed(codex="not-logged-in", claude="cli-missing"))
        report = h.run()
        self.assertEqual(h.executor.calls, [])
        self.assertEqual(report.outcomes, {})
        self.assertEqual(set(report.held), {A, B})
        self.assertIn("not-logged-in", report.held[A][0])
        self.assertIn("cli-missing", report.held[A][0])
        self.assertEqual(report.exit_code, 1)
        # held means: Ready, no marker, no board write, no comment
        self.assertEqual(h.status(A), "Ready")
        self.assertEqual(h.ops.log, [])
        for e in [e for e in h.events if e["event"] == "route_held"]:
            self.assertEqual({s["reason"] for s in e["skipped"]}, {"not-logged-in", "cli-missing"})
            self.assertEqual(e["role"], "implementer")
        self.assertEqual(len([e for e in h.events if e["event"] == "route_held"]), 2)
        self.assertFalse([e for e in h.events if e["event"] in ("dispatch", "issue_finished")])
        ledger = build_ledger("\n".join(json.dumps(e) for e in h.events))
        self.assertEqual({r.state for r in ledger.issues.values()}, {"held"})

    def test_an_unapproved_profile_holds_rather_than_weakening_it(self):
        d = policy_dict()
        d["permission_profiles"]["delivery"]["claude"]["approved"] = False
        d["permission_profiles"]["delivery"]["codex"]["approved"] = False
        h = new_harness(policy=rt.validate_policy(d))
        report = h.run()
        self.assertEqual(h.executor.calls, [])
        self.assertIn("profile-not-approved", report.held[A][0])
        self.assertEqual(h.ops.log, [])

    def test_the_held_issue_is_tried_again_when_a_provider_comes_back(self):
        down = {"codex": ("not-logged-in", "x"), "claude": ("cli-missing", "y")}
        avail = rt.Availability(lambda p: down.get(p))
        h = new_harness(availability=avail)
        h.run()
        self.assertEqual(h.executor.calls, [])
        down.clear()
        avail.refresh()
        report = h.run()
        self.assertEqual(report.outcomes[A].outcome, "review")

    def test_a_model_the_account_cannot_use_falls_back_within_the_attempt(self):
        h = new_harness(down={"codex": "model-not-accessible"})
        report = h.run(max_slices=2)
        by: dict[str, list[str]] = {}
        for key, provider in h.executor.seen:
            by.setdefault(key, []).append(provider)
        self.assertEqual(by[A], ["codex", "claude"])
        self.assertEqual(by[B], ["codex", "claude"])
        self.assertEqual(by[C], ["claude"])           # the verdict is remembered: the next pass does not try codex again
        self.assertEqual(report.outcomes[A].outcome, "review")
        text = "\n".join(h.comments(A))
        self.assertIn("fallback_from=codex/gpt-a", text)
        self.assertEqual(len([m for m in parse_markers(h.comments(A), A) if m.state == "started"]), 1)   # one attempt, not two
        fb = [e for e in h.events if e["event"] == "route" and e.get("fallback_from") and e["issue"] == A]
        self.assertEqual([(e["attempt"], e["provider"], e["fallback_from"]) for e in fb], [(1, "claude", "codex/gpt-a")])
        fin = [e for e in h.events if e["event"] == "executor_finished" and e["issue"] == A]
        self.assertEqual([e["ok"] for e in fin], [True])      # the refused start is not an executor outcome of the attempt

    def test_a_start_failure_with_nothing_left_returns_the_issue_to_ready_held(self):
        h = new_harness(down={"codex": "model-not-accessible", "claude": "not-logged-in"}, snap=snapshot_with())
        report = h.run(max_slices=1)
        self.assertEqual(report.outcomes, {})
        self.assertEqual(set(report.held), {A, B})
        self.assertEqual(h.status(A), "Ready")
        self.assertEqual(h.status(B), "Ready")
        text = "\n".join(h.comments(A))
        self.assertIn(f"<!-- dark-factory:run issue={A} attempt=1 state=finished outcome=held -->", text)
        self.assertNotIn("Blocked", text)
        self.assertNotIn(("status", "GuicedEE/DarkFactory", 101, "Blocked"), h.ops.log)
        fin = [e for e in h.events if e["event"] == "issue_finished" and e["issue"] == A]
        self.assertEqual([e["outcome"] for e in fin], ["held"])
        self.assertEqual(report.exit_code, 1)
        ledger = build_ledger("\n".join(json.dumps(e) for e in h.events))
        self.assertEqual(ledger.issues[A].state, "held")

    def test_a_quota_signal_from_a_run_that_started_stops_later_routing_to_that_provider(self):
        h = new_harness(limits={"codex"})
        report = h.run(max_slices=1)
        self.assertEqual(report.outcomes[A].outcome, "failed")          # an ordinary failed run: it had started
        self.assertEqual(h.status(A), "Blocked")
        self.assertEqual(h.router.availability.check("codex", "gpt-a")[0], "quota-exhausted")
        later = h.router.route_issue(item_of(h.snap, C), "implementer", [])
        self.assertEqual((later.provider, later.skipped[0].reason), ("claude", "quota-exhausted"))


class Independence(unittest.TestCase):
    """Acceptance 4: the scenario author and the verifier get a different model from the implementer."""

    def single_provider_policy(self):
        d = policy_dict()
        d["providers"]["codex"]["enabled"] = False
        d["defaults"]["scenario_author"] = spec(cand("claude", "opus"))
        d["defaults"]["verifier"] = spec(cand("claude", "opus"), profile="review-readonly")
        d["defaults"]["implementer"] = spec(cand("claude", "opus"), cand("claude", "sonnet"))
        return rt.validate_policy(d)

    def test_the_implementer_is_filtered_by_what_the_author_actually_used(self):
        h = AuthorHarness(router=rt.Router(self.single_provider_policy()))
        h.run(max_slices=1)
        author = h.executor.authors_of(A)[0].route
        impl = h.calls_of(A)[-1].route
        self.assertEqual((author.role, author.model), ("scenario_author", "opus"))
        self.assertEqual((impl.role, impl.model), ("implementer", "sonnet"))
        self.assertEqual([s.reason for s in impl.skipped], ["independence-model"])
        text = "\n".join(h.comments(A))
        self.assertIn(f"<!-- dark-factory:route issue={A} attempt=1 role=scenario_author provider=claude model=opus", text)
        ev = next(e for e in h.events if e["event"] == "scenario_author_start" and e["issue"] == A)
        self.assertEqual((ev["provider"], ev["model"]), ("claude", "opus"))
        # the route marker, not the plan, is what independence reads
        self.assertEqual([r.model for r in rt.collect_runs(h.comments(A), A) if r.role == "scenario_author"], ["opus"])

    def test_with_two_providers_the_implementer_goes_to_the_other_provider(self):
        h = AuthorHarness(router=rt.Router(rt.validate_policy(policy_dict())))
        h.run(max_slices=1)
        author, impl = h.executor.authors_of(A)[0].route, h.calls_of(A)[-1].route
        self.assertEqual((author.provider, author.model), ("claude", "opus"))
        self.assertEqual((impl.provider, impl.model), ("codex", "gpt-a"))
        self.assertNotEqual(author.provider, impl.provider)

    def test_a_model_backed_verifier_is_routed_away_from_the_implementer(self):
        d = policy_dict()
        d["defaults"]["verifier"] = spec(cand("codex", "gpt-a"), cand("claude", "opus"), profile="review-readonly")
        h = new_harness(policy=rt.validate_policy(d))
        h.run(max_slices=1)
        orchestrator = h.orchestrator()
        item = item_of(h.snap, A)
        verifier = orchestrator.route_for(item, "verifier")
        self.assertEqual(verifier.role, "verifier")
        self.assertEqual(verifier.model, "opus")                       # gpt-a implemented A; the verifier may not use it
        self.assertEqual(verifier.permission["tool_profiles"], [])      # claude, read-only
        self.assertEqual(verifier.profile, "review-readonly")
        ev = [e for e in h.events if e["event"] == "route" and e["role"] == "verifier"]
        self.assertEqual(len(ev), 1)

    def test_an_issue_whose_author_is_held_gets_no_run_and_no_comment(self):
        avail = rt.Availability.fixed(claude="cli-missing", codex="cli-missing")
        h = AuthorHarness(router=rt.Router(rt.validate_policy(policy_dict()), avail))
        report = h.run()
        self.assertEqual(h.executor.calls, [])
        self.assertEqual(set(report.held), {A, B})
        self.assertEqual(h.ops.log, [])
        self.assertTrue(all(e["role"] == "scenario_author" for e in h.events if e["event"] == "route_held"))


class RepairRouting(RepairBase):
    """Acceptance 1 (a repair attempt escalating by rule) and the repair loop's use of the router."""

    def policy(self, **over):
        d = policy_dict(rules=[
            {"id": "diagnoser-attempt-3", "match": {"role": "diagnoser", "attempt_min": 3},
             "route": spec(cand("claude", "opus", "high"), cand("codex", "gpt-a", "high"), minutes=120, usd=12)}])
        d.update(over)
        return rt.validate_policy(d)

    def test_a_repair_attempt_escalates_by_rule_and_is_recorded(self):
        h = self.harness([agent(self.remote, USELESS), agent(self.remote, FIX_CHANGE)], router=rt.Router(self.policy()))
        # ProviderFake is not needed: the Harness executor records every request, route included
        report = h.run(git=run_git, repair_attempts=2, verifier=Gate())
        self.assertEqual(report.outcomes[A].outcome, "review")
        repair_calls = self.repair_calls(h)
        self.assertEqual([(c.route.role, c.route.rule, c.route.provider, c.route.model, c.route.effort) for c in repair_calls],
                         [("diagnoser", "default:diagnoser", "codex", "gpt-a", "high"),
                          ("diagnoser", "diagnoser-attempt-3", "claude", "opus", "high")])
        self.assertEqual(repair_calls[1].route.attempt, 3)      # one run, one repair, then this one
        self.assertEqual(repair_calls[1].route.budget_usd, 12)
        text = self.all_text(h)
        self.assertIn(f"<!-- dark-factory:repair issue={A} attempt=1 run=1 state=started role=diagnoser provider=codex model=gpt-a effort=high rule=default:diagnoser -->", text)
        self.assertIn(f"<!-- dark-factory:repair issue={A} attempt=2 run=1 state=started role=diagnoser provider=claude model=opus effort=high rule=diagnoser-attempt-3 -->", text)
        self.assertEqual([(a.attempt, a.result) for a in self.attempts(h)], [(1, "failed"), (2, "fixed")])
        start = [e for e in h.events if e["event"] == "repair_start"]
        self.assertEqual([(e["provider"], e["model"]) for e in start], [("codex", "gpt-a"), ("claude", "opus")])
        done = [e for e in h.events if e["event"] == "repair_attempt"]
        self.assertEqual([(e["provider"], e["model"]) for e in done], [("codex", "gpt-a"), ("claude", "opus")])
        ledger = build_ledger("\n".join(json.dumps(e) for e in h.events))
        md = render_markdown(ledger)
        self.assertIn("diagnoser claude/opus (high)", md)
        self.assertIn("diagnoser codex/gpt-a (high)", md)

    def test_the_run_before_the_repair_is_attempt_one_for_the_implementer(self):
        h = self.harness([agent(self.remote, FIX_CHANGE)], router=rt.Router(self.policy()))
        h.run(git=run_git, repair_attempts=2, verifier=Gate())
        first = [e for e in h.events if e["event"] == "route" and e["role"] == "implementer" and e["issue"] == A]
        self.assertEqual([e["attempt"] for e in first], [1])
        self.assertEqual([e["attempt"] for e in h.events if e["event"] == "route" and e["role"] == "diagnoser"], [2])

    def test_a_diagnoser_that_no_provider_can_run_escalates_and_is_never_failed(self):
        avail = rt.Availability()
        h = self.harness([agent(self.remote, FIX_CHANGE)], router=rt.Router(self.policy(), avail))
        orig = h.executor.run

        def run(req):                      # the providers go away after the implementer has delivered
            if req.env.get("DARKFACTORY_REPAIR_ATTEMPT") is None:
                avail.mark_provider("codex", "not-logged-in")
                avail.mark_provider("claude", "cli-missing")
            return orig(req)
        h.executor.run = run
        report = h.run(git=run_git, repair_attempts=2, verifier=Gate())
        self.assertEqual(self.repair_calls(h), [])
        self.assertEqual(report.outcomes[A].outcome, "blocked")
        self.assertEqual(h.status(A), "Blocked")
        text = self.all_text(h)
        self.assertIn("no provider is available for the diagnoser", text)
        self.assertIn("repair-escalated", text)
        self.assertEqual(parse_history(h.comments(A), A).attempts, ())          # no repair attempt was started or spent
        self.assertTrue([e for e in h.events if e["event"] == "route_held" and e["role"] == "diagnoser"])


class RoutedDryRun(unittest.TestCase):
    def test_dry_run_shows_the_routes_and_writes_nothing(self):
        h = new_harness()
        h.run(dry_run=True)
        self.assertEqual(h.ops.log, [])
        self.assertEqual(h.executor.calls, [])
        routes = [e for e in h.events if e["event"] == "route"]
        self.assertTrue(routes)
        self.assertTrue(all(e.get("dry_run") for e in routes))


class RoutingCli(unittest.TestCase):
    def run_cli(self, *argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = orch.main(list(argv), **kw)
        return code, out.getvalue(), err.getvalue()

    def policy_file(self, d, policy):
        p = Path(d) / "routing.json"
        p.write_text(json.dumps(policy) if isinstance(policy, dict) else policy, encoding="utf-8")
        return str(p)

    def test_rehearsal_with_the_example_policy_routes_every_issue(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            events = Path(d) / "events.jsonl"
            code, out, err = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake", "--plan",
                                          str(FIX / "plan.json"), "--routing", str(Path(__file__).resolve().parent.parent / "docs" / "routing.example.json"),
                                          "--json", "--events", str(events))
            self.assertEqual(code, 0, err + out)
            lines = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines()]
            routes = [l for l in lines if l["event"] == "route"]
            self.assertEqual(len(routes), 5)
            # the example approves no Codex delivery entry, so everything goes to claude, with the reason recorded
            self.assertEqual({r["provider"] for r in routes}, {"claude"})
            self.assertTrue(all(r["skipped"] and r["skipped"][0]["reason"] == "profile-not-approved" for r in routes))
            self.assertEqual(json.loads(out)["routes"][A], "claude/sonnet")

    def test_a_malformed_policy_fails_closed_before_anything_runs(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            bad = policy_dict()
            bad["defaults"]["implementer"]["candidates"][0]["provider"] = "gemini"
            code, out, err = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake",
                                          "--plan", str(FIX / "plan.json"), "--routing", self.policy_file(d, bad))
        self.assertEqual(code, 2)
        self.assertIn("gemini", err)
        self.assertIn("not declared", err)
        self.assertEqual(out, "")

    def test_a_missing_policy_file_and_a_conflicting_model_flag(self):
        code, _, err = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake",
                                    "--plan", str(FIX / "plan.json"), "--routing", str(FIX / "nope.json"))
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            code, _, err = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake",
                                        "--plan", str(FIX / "plan.json"), "--routing", self.policy_file(d, policy_dict()),
                                        "--model", "opus")
        self.assertEqual(code, 2)
        self.assertIn("--model conflicts with --routing", err)

    def test_routing_is_not_available_with_the_command_executor(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            code, _, err = self.run_cli("99", "--executor", "command", "--routing", self.policy_file(d, policy_dict()),
                                        "--command", "echo")
        self.assertEqual(code, 2)
        self.assertIn("--routing needs the claude executor", err)


if __name__ == "__main__":
    unittest.main()
