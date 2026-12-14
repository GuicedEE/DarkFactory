"""Tests for darkfactory.scenario and the orchestrator's scenario-author phase (DarkFactory#7).

Everything is offline: MemoryOps, a fake executor that also plays the scenario author, and (in one test) local
temporary git repositories. No network, no GitHub, no real claude CLI."""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from darkfactory import orchestrate as orch
from darkfactory import scenario as scen
from darkfactory.executor import RunResult, SimulatedCrash
from darkfactory.ops import MemoryOps
from darkfactory.orchestrate import Orchestrator, format_marker, paths_overlap, run_git
from tests.test_orchestrate import (A, B, C, D, E, FIX, SHA, Harness, SpyOps, item_of, load_plan, load_snapshot, split)

SDIR = {k: scen.scenario_dir(*split(k)) for k in (A, B, C, D, E)}
ALL = "all"


def strip_scenarios(d, keys=ALL):
    for k in (list(d["issues"]) if keys == ALL else keys):
        d["issues"][k].pop("scenario", None)


class FailureOutput(unittest.TestCase):
    def test_failed_author_log_cannot_supply_or_mask_a_record(self):
        report = (scen.format_author_marker(A, 2, "finished", "failed")
                  + "\nLast output:\n~~~\nScenario: " + SDIR[A] + " (files ready)\nScenario: skipped\n~~~")
        record = "Scenario: " + SDIR[A] + " at " + SHA
        self.assertEqual([], scen.scenario_lines([report]))
        self.assertEqual([record[10:]], scen.scenario_lines([record, report]))
        self.assertTrue(scen.scenario_lines(["Scenario: " + SDIR[A]]))


class AuthorHarness(Harness):
    """The fixture board with the plan's scenarios removed (so every issue needs an author), MemoryOps, a recording
    git whose default-branch tip advances when a fake author "pushes", and a fake executor that plays both roles."""

    def __init__(self, strip=ALL, edit=None, author_script=None, script=None, author_default="scenario", **kw):
        self.tips: dict[str, int] = {}                  # the default-branch tip of each repository
        self.pushes: list[str] = []
        snap = load_snapshot()
        ops = SpyOps({(i.repo, i.number): i.status for i in snap.items})
        executor = scen.FakeScenarioExecutor(ops, script, author_script=author_script, author_default=author_default,
                                             on_push=self.push)

        def plan_edit(d):
            strip_scenarios(d, strip)
            if edit:
                edit(d)
        super().__init__(snap=snap, plan=load_plan(plan_edit), ops=ops, executor=executor, **kw)

    def push(self, req):
        self.tips[req.repo] = self.tips.get(req.repo, int(SHA, 16)) + 1
        self.pushes.append(req.key)

    def git(self, args):
        self.git_calls.append(args)
        repo = args[2].removeprefix("https://github.com/").removesuffix(".git")
        return f"ref: refs/heads/master\tHEAD\n{self.tips.get(repo, int(SHA, 16)):040x}\tHEAD\n"

    def calls_of(self, key):
        return [c for c in self.executor.calls if c.key == key]

    def authors_of(self, key):
        return self.executor.authors_of(key)

    def implementers_of(self, key):
        return [c for c in self.calls_of(key) if c.env.get(scen.ROLE_ENV) != scen.ROLE]

    def events_named(self, name, key=None):
        return [e for e in self.events if e["event"] == name and (key is None or e.get("issue") == key)]


def post(h, key, text):
    h.ops.comment(*split(key), text)


class AuthorRunsFirst(unittest.TestCase):
    """Acceptance: an issue with no scenario gets an author run before its implementer run; the implementer's
    allowed paths exclude the scenario directory."""

    def test_every_issue_without_a_scenario_gets_an_author_before_its_implementer(self):
        h = AuthorHarness()
        report = h.run()
        self.assertIsNone(report.refused)
        self.assertEqual({k: o.outcome for k, o in report.outcomes.items()}, {k: "review" for k in (A, B, C, D, E)})
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.authored, {k: "scenario" for k in (A, B, C, D, E)})
        for k in (A, B, C, D, E):
            roles = [c.env.get(scen.ROLE_ENV) for c in h.calls_of(k)]
            self.assertEqual(roles, [scen.ROLE, None], k)                      # the author, then the implementer
            self.assertEqual(h.status(k), "In Review")
        ev = h.executor.events
        for k in (A, B, C, D, E):
            starts = [i for i, (e, key) in enumerate(ev) if e == "start" and key == k]
            finishes = [i for i, (e, key) in enumerate(ev) if e == "finish" and key == k]
            self.assertLess(finishes[0], starts[1], f"the author of {k} must finish before its implementer starts")

    def test_the_implementer_cannot_write_the_scenario_and_sees_where_it_is(self):
        h = AuthorHarness()
        h.run()
        for k in (A, B, C, D, E):
            req = h.implementers_of(k)[0]
            self.assertIn("factory/scenarios/**", req.read_only_paths)
            for p in req.allowed_paths:
                self.assertFalse(paths_overlap(p, SDIR[k]), f"{p} must not include {SDIR[k]}")
            deliverables = req.brief.split("DELIVERABLES")[1].split("CONCURRENT BRIEFS")[0]
            numbered = [ln for ln in deliverables.splitlines() if ln[:1].isdigit()]
            self.assertTrue(numbered and all("factory/scenarios" not in ln for ln in numbered), numbered)
            self.assertIn(f"- Scenario: {SDIR[k]} at {'ab' * 20}", req.brief)
            self.assertIn("`factory/scenarios/**` is read-only for you", req.brief)

    def test_the_implementer_starts_from_a_revision_that_includes_the_scenario_commit(self):
        h = AuthorHarness()
        h.run(max_slices=1)
        author, impl = h.authors_of(A)[0], h.implementers_of(A)[0]
        self.assertEqual(author.base_sha, SHA)
        self.assertNotEqual(impl.base_sha, author.base_sha)
        self.assertEqual(impl.base_sha, f"{int(SHA, 16) + 1:040x}")     # the tip after the scenario push

    def test_an_allowed_path_that_includes_the_scenario_directory_holds_the_issue(self):
        for pattern in ("**", "factory/**", "factory/scenarios/DarkFactory-101/**", "factory/scenarios/DarkFactory-101/scenario.md"):
            with self.subTest(pattern):
                h = AuthorHarness(edit=lambda d, p=pattern: d["issues"][A].update(allowed_paths=[p]))
                report = h.run()
                self.assertEqual(h.authors_of(A), [])
                self.assertEqual(h.status(A), "Ready")
                self.assertTrue(any("include the scenario" in r for r in report.held[A]), report.held)

    def test_plan_scenario_test_paths_are_writable_by_the_author_and_read_only_for_the_implementer(self):
        h = AuthorHarness(edit=lambda d: d["issues"][A].update(scenario_test_paths=["src/test/java/ContractTest.java"]))
        h.run()
        author, impl = h.authors_of(A)[0], h.implementers_of(A)[0]
        self.assertEqual(author.allowed_paths, ["factory/scenarios/DarkFactory-101/**", "src/test/java/ContractTest.java"])
        self.assertIn("src/test/java/ContractTest.java", impl.read_only_paths)
        self.assertIn("`src/test/java/ContractTest.java`: a check that must live in the build's test tree", author.brief)

    def test_issues_in_other_repositories_are_authored_in_parallel(self):
        h = AuthorHarness(rendezvous=[{A, B}])      # the rendezvous also holds the implementers, which also overlap
        report = h.run(max_slices=1)
        self.assertEqual(set(report.outcomes), {A, B})
        self.assertEqual(report.authored, {A: "scenario", B: "scenario"})


class AuthorSeesOnlyWhatItMay(unittest.TestCase):
    """Acceptance: the author never sees the implementer's branch or diff, because it always starts first."""

    def test_the_author_runs_while_the_issue_is_ready_with_no_implementer_and_no_run_marker(self):
        h = AuthorHarness()
        seen = {}

        def capture(req, ex):
            seen["status"] = h.ops.statuses[split(A)]
            seen["comments"] = "\n".join(h.ops.comments(*split(A)))
            seen["calls"] = list(ex.calls)
            seen["board_log"] = [e for e in h.ops.log if e[1:3] == split(A)]
            return ex.play_author("scenario", req)

        h.executor.author_script[A] = capture
        h.run()
        self.assertEqual(seen["status"], "Ready")
        self.assertNotIn("dark-factory:run", seen["comments"])
        self.assertEqual([c.key for c in seen["calls"] if c.key == A], [A])           # only this very author request
        self.assertTrue(all(c.env.get(scen.ROLE_ENV) == scen.ROLE for c in seen["calls"]))      # no implementer yet
        self.assertEqual([e[0] for e in seen["board_log"]], ["comment"])              # only the author's own start marker
        self.assertNotIn(("status", *split(A), "In Progress"), seen["board_log"])
        names = [e["event"] for e in h.events if e.get("issue") == A]
        self.assertLess(names.index("scenario_author_start"), names.index("scenario_author_done"))
        self.assertLess(names.index("scenario_author_done"), names.index("dispatch"))

    def test_the_author_brief_has_what_the_author_may_read_and_nothing_of_the_implementer(self):
        h = AuthorHarness(edit=lambda d: d["issues"][A].update(context="HINT: write a recursive descent parser in src/parser"))
        h.run()
        brief = h.authors_of(A)[0].brief
        impl = h.implementers_of(A)[0]
        for text in ("You are a factory scenario author preparing GitHub issue GuicedEE/DarkFactory#101",
                     'Fixture A: parser', "gh issue view 101 --repo GuicedEE/DarkFactory --comments", "It is an item on org project 99.",
                     f"default branch master, base revision {SHA}", "Push mode (guardrails table, checked 2026-12-10): Direct push.",
                     "AGENTS.md: AGENTS.md.", "factory/scenarios/DarkFactory-101/scenario.md", "# Scenario for GuicedEE/DarkFactory#101",
                     "Scenario: skipped.", "Rule: <documentation-only | evidence-only>", "Scenario for DarkFactory#101",
                     "Co-Authored-By: Claude <noreply@anthropic.com>", "git push origin HEAD:master", "Never force-push. No pull request.",
                     "No implementer has started on this issue", "You do not change the board", "Run the scenario once against the base revision",
                     "Scenario: factory/scenarios/DarkFactory-101/ at <full scenario commit SHA>", "FINAL REPORT (brief, this form only)"):
            self.assertIn(text, brief)
        for text in ("src/parser/**", "HINT", "recursive descent",                  # the implementer's paths and the plan's context
                     "dark-factory:run", impl.workdir, "Orchestrated run, attempt", "Evidence for #101", "In Review"):
            self.assertNotIn(text, brief)
        self.assertIn("HINT: write a recursive descent parser", impl.brief)           # it did go to the implementer
        self.assertNotEqual(h.authors_of(A)[0].workdir, impl.workdir)                  # separate clones
        self.assertEqual(h.authors_of(A)[0].allowed_paths, ["factory/scenarios/DarkFactory-101/**"])
        self.assertEqual(h.authors_of(A)[0].read_only_paths, [])
        self.assertEqual(h.authors_of(A)[0].env, {scen.ROLE_ENV: scen.ROLE, scen.SCENARIO_DIR_ENV: SDIR[A]})
        self.assertEqual(h.authors_of(A)[0].base_sha, SHA)
        self.assertEqual(h.authors_of(A)[0].attempt, scen.AUTHOR_ATTEMPT_OFFSET + 1)   # logs never clash with the implementer's

    def test_the_author_brief_states_the_independence_rules(self):
        h = AuthorHarness()
        h.run(max_slices=1)
        brief = h.authors_of(A)[0].brief
        self.assertIn("Nothing else.", brief)
        self.assertIn("there is no branch, plan, commit or", brief)
        self.assertIn("Each scenario row quotes one acceptance item verbatim", brief)
        self.assertIn("a scenario that passes at the base proves nothing", brief)

    def test_an_issue_with_an_earlier_implementer_run_gets_no_author(self):
        h = AuthorHarness()
        h.ops.comment(*split(A), format_marker(A, 1, "started"))
        h.ops.comment(*split(A), format_marker(A, 1, "finished", "blocked"))
        report = h.run()
        self.assertEqual(h.authors_of(A), [])
        self.assertEqual(h.implementers_of(A), [])
        self.assertTrue(any("already recorded on the issue" in r for r in report.held[A]), report.held)

    def test_an_interrupted_implementer_run_without_a_scenario_is_not_given_an_author(self):
        h = AuthorHarness()
        h.ops.statuses[split(A)] = "In Progress"
        h.ops.comment(*split(A), format_marker(A, 1, "started"))
        report = h.run(resume_interrupted=True)
        self.assertEqual(h.authors_of(A), [])
        self.assertEqual(h.implementers_of(A), [])
        self.assertTrue(any("already recorded" in r for r in report.held[A]), report.held)


class NoExtraRun(unittest.TestCase):
    """Acceptance: an issue that already has a scenario or a recorded skip gets no extra run."""

    def assert_none(self, h, key=A):
        report = h.run()
        self.assertEqual(h.authors_of(key), [])
        self.assertEqual(len(h.implementers_of(key)), 1)
        self.assertEqual(h.events_named("scenario_author_start", key), [])
        self.assertEqual(h.events_named("scenario_author_done", key), [])
        self.assertNotIn(key, report.authored)
        self.assertEqual(h.status(key), "In Review")
        self.assertFalse([c for c in h.ops.comments(*split(key)) if "dark-factory:scenario-author" in c])

    def test_scenario_in_the_plan(self):
        self.assert_none(AuthorHarness(strip=[B, C, D, E]))

    def test_skip_in_the_plan(self):
        self.assert_none(AuthorHarness(strip=[B, C, D, E], edit=lambda d: d["issues"][A].update(scenario="skipped (evidence-only), see the comment")))

    def test_scenario_comment_on_the_issue(self):
        h = AuthorHarness()
        post(h, A, f"Scenario: {SDIR[A]} at abcdef0 (base 0123456)")
        self.assert_none(h)

    def test_skip_comment_on_the_issue(self):
        h = AuthorHarness()
        post(h, A, "Scenario: skipped.\nRule: documentation-only\nReason: a file with stated content.\nRecorded by: me")
        self.assert_none(h)

    def test_a_scenario_comment_for_another_directory_is_not_accepted_and_is_not_replaced_by_an_author(self):
        h = AuthorHarness()
        post(h, A, "Scenario: factory/scenarios/Other-9/ at abcdef0 (base 0123456)")
        report = h.run()
        self.assertEqual(h.authors_of(A), [])
        self.assertEqual(h.implementers_of(A), [])
        self.assertTrue(any("not `factory/scenarios/DarkFactory-101/`" in r for r in report.held[A]), report.held)

    def test_the_fixture_plan_with_all_scenarios_never_runs_an_author(self):
        snap = load_snapshot()
        ops = SpyOps({(i.repo, i.number): i.status for i in snap.items})
        h = Harness(snap=snap, ops=ops, executor=scen.FakeScenarioExecutor(ops))
        report = h.run()
        self.assertEqual(h.executor.authors, [])
        self.assertEqual(report.authored, {})
        self.assertFalse([e for e in h.events if e["event"].startswith("scenario_author")])


class DocumentationOnlySkip(unittest.TestCase):
    """Acceptance: a documentation-only issue is skipped with the reason recorded by the author, as a comment."""

    def test_the_author_records_a_skip_and_the_implementer_follows(self):
        h = AuthorHarness(author_script={C: "skip"})
        report = h.run()
        self.assertEqual(report.outcomes[C].outcome, "review")
        self.assertEqual(report.authored[C], "skip")
        skip = [t for t in h.comments(C) if "Scenario: skipped." in t]
        self.assertEqual(len(skip), 1)
        self.assertIn("Rule: documentation-only", skip[0])
        self.assertIn("Reason: every acceptance item is met by a file", skip[0])
        # the skip comment was posted by the author run, before the implementer was dispatched
        log = [e for e in h.ops.log if e[1:3] == split(C)]
        kinds = [(e[0], e[3][:40] if e[0] == "comment" else e[3]) for e in log]
        skip_at = next(i for i, e in enumerate(log) if e[0] == "comment" and "Scenario: skipped." in e[3])
        in_progress_at = next(i for i, e in enumerate(log) if e == ("status", *split(C), "In Progress"))
        self.assertLess(skip_at, in_progress_at, kinds)
        # nothing was committed for it, and its implementer got the skip, not a scenario directory
        self.assertNotIn(C, h.pushes)
        impl = h.implementers_of(C)[0]
        self.assertIn("- Scenario: skipped.", impl.brief)
        self.assertNotIn("factory/scenarios/**", impl.read_only_paths)
        done = h.events_named("scenario_author_done", C)[0]
        self.assertEqual((done["outcome"], done["skip_rule"], done["scenario_sha"]), ("skip", "documentation-only", None))

    def test_a_skip_without_a_rule_or_reason_is_not_accepted(self):
        for name, text in (("no rule", "Scenario: skipped.\nReason: docs only"),
                           ("bad rule", "Scenario: skipped.\nRule: trivial\nReason: docs only"),
                           ("no reason", "Scenario: skipped.\nRule: documentation-only\nRecorded by: me")):
            with self.subTest(name):
                h = AuthorHarness(author_script={C: lambda req, ex, t=text: post(h, C, t) or RunResult(ok=True, exit_code=0)})
                report = h.run()
                self.assertEqual(h.implementers_of(C), [])
                self.assertEqual(report.authored[C], "failed")
                self.assertTrue(any("skip comment" in r for r in report.held[C]), report.held)
                again = h.run()                       # a later invocation does not trust the malformed skip either
                self.assertEqual(h.implementers_of(C), [])
                self.assertEqual(len(h.authors_of(C)), 1)
                self.assertTrue(any("skip comment" in r for r in again.held[C]), again.held)


class AuthorFailureHoldsTheIssue(unittest.TestCase):
    """If the author run fails or leaves neither a scenario nor a skip, the issue is held and no implementer starts."""

    def check_held(self, h, report, key, text):
        self.assertEqual(h.implementers_of(key), [], "no implementer may start")
        self.assertEqual(h.status(key), "Ready")
        self.assertTrue(any(text in r for r in report.held[key]), report.held[key])
        self.assertEqual(report.exit_code, 1)
        self.assertEqual(report.authored[key], "failed")
        done = h.events_named("scenario_author_done", key)
        self.assertEqual([e["outcome"] for e in done], ["failed"])
        self.assertIn(text, done[0]["reason"])
        self.assertIn(text, h.events_named("held", key)[0]["reasons"][0])
        self.assertEqual(h.events_named("dispatch", key), [])
        self.assertEqual(scen.author_history(h.comments(key), key).finished, ("failed",))
        self.assertTrue(any("## Scenario author stopped on" in t and "stays Ready and is held" in t for t in h.comments(key)))
        self.assertFalse([t for t in h.comments(key) if "dark-factory:run" in t])       # no implementer run was recorded

    def test_the_author_leaves_nothing(self):
        h = AuthorHarness(author_script={A: "nothing"})
        report = h.run()
        self.check_held(h, report, A, "left neither a `Scenario:` comment nor a skip comment")

    def test_the_author_run_fails(self):
        h = AuthorHarness(author_script={A: "fail"})
        report = h.run()
        self.check_held(h, report, A, "the run exited with code 1 and left neither")

    def test_the_executor_raises(self):
        h = AuthorHarness(author_script={A: "raise"})
        report = h.run()
        self.check_held(h, report, A, "executor error")

    def test_a_scenario_comment_without_a_pushed_commit(self):
        h = AuthorHarness(author_script={A: "claim"})
        report = h.run()
        self.check_held(h, report, A, "nothing was pushed")

    def test_a_scenario_comment_for_the_wrong_directory_or_with_no_commit(self):
        for name, line, text in (("dir", "Scenario: factory/scenarios/Other-1/ at abcdef0 (base x)", "not `factory/scenarios/DarkFactory-101/`"),
                                 ("sha", f"Scenario: {SDIR[A]} (base x)", "names no commit")):
            with self.subTest(name):
                def author(req, ex, line=line):
                    post(h, A, line)
                    h.push(req)
                    return RunResult(ok=True, exit_code=0)
                h = AuthorHarness(author_script={A: author})
                report = h.run()
                self.check_held(h, report, A, text)

    def test_the_author_that_changes_the_status_is_not_trusted(self):
        def author(req, ex):
            ex.play_author("scenario", req)
            h.ops.set_status(*split(A), "Blocked")
            return RunResult(ok=True, exit_code=0)
        h = AuthorHarness(author_script={A: author})
        report = h.run()
        self.assertEqual(h.implementers_of(A), [])
        self.assertEqual(h.status(A), "Blocked")                  # left as the author set it: the orchestrator does not override
        self.assertTrue(any("not Ready" in r for r in report.held[A]), report.held)

    def test_a_valid_record_from_a_run_that_exited_badly_is_accepted_with_a_note(self):
        def author(req, ex):
            ex.play_author("scenario", req)
            return RunResult(ok=False, exit_code=3, output="killed after the comment")
        h = AuthorHarness(author_script={A: author})
        report = h.run()
        self.assertEqual(report.outcomes[A].outcome, "review")
        done = h.events_named("scenario_author_done", A)[0]
        self.assertEqual(done["outcome"], "scenario")
        self.assertIn("exited with code 3", done["reason"])

    def test_other_issues_in_the_slice_carry_on_and_dependants_wait(self):
        h = AuthorHarness(author_script={A: "nothing"})
        report = h.run()
        self.assertEqual(report.outcomes[B].outcome, "review")
        for k in (C, D):
            self.assertEqual(h.calls_of(k), [])
            self.assertEqual(h.status(k), "Blocked")           # never promoted: A never reached In Review
        self.assertEqual(h.status(E), "Blocked")

    def test_the_failed_author_is_not_run_again_in_the_same_run_but_is_on_the_next_up_to_the_limit(self):
        h = AuthorHarness(author_script={A: "nothing"})
        h.run()
        self.assertEqual(len(h.authors_of(A)), 1)               # B finished, more passes ran, A was not retried
        self.assertEqual(scen.author_history(h.comments(A), A).started, 1)
        report = h.run()                                         # the operator runs it again: attempt 2
        self.assertEqual(len(h.authors_of(A)), 2)
        self.assertEqual(h.authors_of(A)[1].attempt, scen.AUTHOR_ATTEMPT_OFFSET + 2)
        self.assertTrue(h.authors_of(A)[1].workdir.endswith("-s2"))
        self.assertTrue(any("left neither" in r for r in report.held[A]))
        report = h.run()                                         # the limit of 2 is used up: held without a run
        self.assertEqual(len(h.authors_of(A)), 2)
        self.assertTrue(any("already run 2 time(s) (limit 2)" in r for r in report.held[A]), report.held)
        h.run(scenario_author_attempts=3)                        # the operator raises the limit
        self.assertEqual(len(h.authors_of(A)), 3)

    def test_a_crash_leaves_a_started_marker_and_the_next_run_tells_the_author(self):
        h = AuthorHarness(author_script={A: [lambda req, ex: (_ for _ in ()).throw(SimulatedCrash(req.key)), "scenario"]})
        with self.assertRaises(SimulatedCrash):
            h.run()
        hist = scen.author_history(h.comments(A), A)
        self.assertEqual((hist.started, hist.finished, hist.interrupted), (1, (), True))
        self.assertEqual(h.status(A), "Ready")
        self.assertEqual(h.implementers_of(A), [])
        h2 = h.run()
        self.assertEqual(h2.outcomes[A].outcome, "review")
        second = h.authors_of(A)[1]
        self.assertIn("An earlier scenario-author attempt (1) started and never reported an end", second.brief)
        self.assertIn("amend what is already pushed", second.brief)

    def test_the_opt_out_flag_restores_the_hold_for_want_of_a_scenario(self):
        h = AuthorHarness()
        report = h.run(scenario_author=False)
        self.assertEqual(h.executor.authors, [])
        self.assertEqual(h.executor.calls, [])
        self.assertTrue(any("no scenario" in r for r in report.held[A]))
        self.assertEqual(h.ops.log, [])

    def test_attempt_limit_must_be_positive(self):
        with self.assertRaises(ValueError):
            AuthorHarness().orchestrator(scenario_author_attempts=0)


class PushAuthority(unittest.TestCase):
    """The author pushes under the guardrails exactly like an implementer."""

    PR = {"push_mode": "PR required (operator bypass)"}

    def test_pr_required_without_the_issue_authorisation_holds_the_author_run(self):
        h = AuthorHarness(edit=lambda d: d["repos"]["GuicedEE/DarkFactory"].update(self.PR))
        report = h.run()
        self.assertEqual(h.authors_of(A), [])               # held, not forced
        self.assertEqual(h.calls_of(A), [])
        self.assertTrue(any("authorisation" in r for r in report.held[A]), report.held)
        self.assertEqual([e for e in h.ops.log if e[1:3] == split(A)], [])
        self.assertEqual(h.status(A), "Ready")
        self.assertEqual(report.exit_code, 1)

    def test_pr_required_with_the_authorisation_quotes_it_to_the_author(self):
        auth = "Direct push is authorised for this issue (comment https://example/1)"
        h = AuthorHarness(edit=lambda d: d["repos"]["GuicedEE/DarkFactory"].update(**self.PR, push_authorisation=auth))
        h.run()
        self.assertIn(auth, h.authors_of(A)[0].brief)
        self.assertIn("Push mode (guardrails table, checked 2026-12-10): PR required (operator bypass).", h.authors_of(A)[0].brief)

    def test_archived_and_unverified_repositories_get_no_author(self):
        for mode in ("Read-only (archived)", "Unverified"):
            with self.subTest(mode):
                h = AuthorHarness(edit=lambda d, m=mode: d["repos"]["GuicedEE/DarkFactory"].update(push_mode=m))
                report = h.run()
                self.assertEqual(h.authors_of(A), [])
                self.assertTrue(any(mode in r for r in report.held[A]))


class DryRunAndEvents(unittest.TestCase):
    def test_dry_run_runs_no_author_and_writes_nothing(self):
        h = AuthorHarness()
        lines = []
        report = h.run(dry_run=True, log=lines.append, show_briefs=True)
        self.assertEqual(h.executor.calls, [])
        self.assertEqual(h.ops.log, [])
        self.assertEqual(report.exit_code, 0)
        text = "\n".join(lines)
        self.assertIn("would run the scenario author for GuicedEE/DarkFactory#101 first (attempt 1)", text)
        self.assertIn("--- scenario author brief for GuicedEE/DarkFactory#101 ---", text)
        self.assertIn("would start GuicedEE/DarkFactory#101 attempt 1", text)
        self.assertIn("<recorded by the scenario author before this run starts>", text)

    def test_new_events_and_existing_events_keep_their_names_and_shapes(self):
        h = AuthorHarness()
        h.run()
        start = h.events_named("scenario_author_start", A)[0]
        self.assertEqual(set(start), {"event", "ts", "project", "pass", "issue", "attempt", "base_sha", "branch", "scenario_dir",
                                      "allowed_paths", "workdir"})
        self.assertEqual((start["attempt"], start["base_sha"], start["scenario_dir"]), (1, SHA, SDIR[A]))
        done = h.events_named("scenario_author_done", A)[0]
        self.assertEqual(set(done), {"event", "ts", "project", "pass", "issue", "attempt", "outcome", "reason", "ok", "exit_code",
                                     "timed_out", "error", "elapsed_s", "base_sha", "head_sha", "scenario_sha", "skip_rule",
                                     "details", "clone_kept", "output_tail"})
        self.assertEqual((done["outcome"], done["ok"], done["scenario_sha"]), ("scenario", True, "ab" * 20))
        self.assertNotEqual(done["head_sha"], done["base_sha"])
        self.assertEqual(set(h.events_named("dispatch", A)[0]),
                         {"event", "ts", "project", "pass", "issue", "attempt", "base_sha", "branch", "resume", "allowed_paths"})
        self.assertEqual(set(h.events_named("issue_finished", A)[0]),
                         {"event", "ts", "project", "pass", "issue", "attempt", "outcome", "detail", "elapsed_s"})
        self.assertEqual(h.events_named("dispatch", A)[0]["attempt"], 1)       # the author's runs do not use up implementer attempts
        for e in h.events:
            self.assertEqual(e["project"], 99)
            json.dumps(e, default=str)

    def test_the_ledger_keeps_the_new_events_and_its_counts_are_unchanged(self):
        from darkfactory.ledger import build_ledger
        h = AuthorHarness()
        h.run()
        led = build_ledger("\n".join(json.dumps(e, default=str) for e in h.events))
        self.assertEqual((led.project, len(led.issues), led.subagents_started), (99, 5, 5))     # authors are not implementer runs
        self.assertEqual(led.outcome_counts(), {"In Review": 5})
        self.assertEqual(led.warnings, [])
        kept = [u for u in led.unknown if "scenario_author" in json.dumps(u, default=str)]
        self.assertTrue(kept, led.unknown)

    def test_the_run_markers_of_the_implementer_are_not_confused_by_author_markers(self):
        h = AuthorHarness()
        h.run()
        comments = h.comments(A)
        self.assertEqual([(m.attempt, m.state) for m in orch.parse_markers(comments, A)], [(1, "started"), (1, "finished")])
        self.assertEqual(scen.author_history(comments, A), scen.AuthorHistory(1, ("scenario",)))


class Units(unittest.TestCase):
    def test_location(self):
        self.assertEqual(scen.scenario_dir("GuicedEE/GuicedInjection", 7), "factory/scenarios/GuicedInjection-7/")
        self.assertEqual(scen.scenario_dir("o/r", 12), "factory/scenarios/r-12/")
        self.assertTrue(scen.names_expected_dir("factory/scenarios/r-12/ at abc1234 (base x)", "o/r", 12))
        self.assertTrue(scen.names_expected_dir("factory/scenarios/r-12", "o/r", 12))
        self.assertFalse(scen.names_expected_dir("factory/scenarios/r-123/ at abc1234", "o/r", 12))
        self.assertFalse(scen.names_expected_dir("factory/scenarios/x-12/", "o/r", 12))

    def test_find_scenario_takes_the_latest_line_and_accepts_the_blob_form(self):
        self.assertIsNone(scen.find_scenario(["nothing", "Scenario: unknown"]))
        self.assertEqual(scen.find_scenario(["Scenario: factory/scenarios/r-1/ at aaaaaaa (base b)",
                                             "x\nScenario: skipped.\nRule: evidence-only"]), "skipped.")
        self.assertEqual(scen.find_scenario(["a\nScenario: factory/scenarios/r-1/ at aaaaaaa\nb"]), "factory/scenarios/r-1/ at aaaaaaa")
        self.assertIs(orch.SCENARIO_RE, scen.SCENARIO_RE)

    def test_inspect_record(self):
        ok = scen.inspect_record(["Scenario: factory/scenarios/r-1/ at 0123abc (base 4567def)"], "o/r", 1)
        self.assertTrue(ok.ok)
        self.assertEqual((ok.kind, ok.sha), ("scenario", "0123abc"))
        skip = scen.inspect_record(["Scenario: skipped.\nRule: Evidence-Only\nReason: an inventory.\nRecorded by: me"], "o/r", 1)
        self.assertTrue(skip.ok)
        self.assertEqual((skip.kind, skip.rule), ("skip", "evidence-only"))
        self.assertFalse(scen.inspect_record([], "o/r", 1).ok)
        self.assertIsNone(scen.inspect_record([], "o/r", 1).kind)
        self.assertEqual(scen.inspect_record(["Scenario: factory/scenarios/r-1/"], "o/r", 1).problems,
                         ["the Scenario comment names no commit (`at <sha>`)"])

    def test_markers_round_trip_and_ignore_other_issues_and_run_markers(self):
        a = scen.format_author_marker(A, 1, "started")
        b = scen.format_author_marker(A, 1, "finished", "failed")
        self.assertEqual(a, f"<!-- dark-factory:scenario-author issue={A} attempt=1 state=started -->")
        h = scen.author_history([a, b, scen.format_author_marker(B, 5, "started"), format_marker(A, 9, "started"),
                                 "<!-- dark-factory:scenario-author issue=x attempt=zz state=started -->",
                                 scen.format_author_marker(A, 2, "started")], A)
        self.assertEqual((h.started, h.finished, h.interrupted), (2, ("failed",), True))
        self.assertEqual(orch.parse_markers([a, b], A), [])             # the implementer history never sees them

    def test_author_blockers(self):
        self.assertEqual(scen.author_blockers(A, [], False, 2), [])
        self.assertEqual(len(scen.author_blockers(A, [], True, 2)), 1)
        used = [scen.format_author_marker(A, 1, "started"), scen.format_author_marker(A, 2, "started")]
        self.assertIn("already run 2 time(s)", scen.author_blockers(A, used, False, 2)[0])
        self.assertEqual(scen.author_blockers(A, used, False, 3), [])

    def test_judge(self):
        run = scen.AuthorRun(A, 1, "b" * 40, "master", "u", None)
        ok = RunResult(ok=True, exit_code=0)
        line = [f"Scenario: {SDIR[A]} at abcdef0 (base {'b' * 40})"]
        self.assertEqual(scen.judge(run, "GuicedEE/DarkFactory", 101, line, ok, "c" * 40).outcome, "scenario")
        self.assertEqual(scen.judge(run, "GuicedEE/DarkFactory", 101, line, ok, "b" * 40).outcome, "failed")
        v = scen.judge(run, "GuicedEE/DarkFactory", 101, line, ok, None, "network down")
        self.assertEqual((v.outcome, "network down" in v.reason), ("failed", True))
        v = scen.judge(run, "GuicedEE/DarkFactory", 101, [], RunResult(ok=False, timed_out=True, elapsed_s=5), "c" * 40)
        self.assertEqual(v.outcome, "failed")
        self.assertIn("timed out", v.reason)

    def test_the_brief_is_deterministic_and_complete(self):
        kw = dict(repo="o/r", number=3, title="T", project=1, owner="o", attempt=1, base_sha="a" * 40, branch="main",
                  clone_url="u", workdir="/w", push_mode="Direct push", push_checked="2026-12-10", push_authorisation=None,
                  agents_md="AGENTS.md", skills="none", prerequisites="none", co_author="C <c@x>", maintainer_checkout=None,
                  clone_root_note="N.")
        a = scen.render_author_brief(**kw)
        self.assertEqual(a, scen.render_author_brief(**kw))
        self.assertIn("any existing checkout of this repository", a)
        self.assertNotIn("{", a.replace("{id, options", ""))
        self.assertNotIn("Direct push is authorised", a)


class RealGitRemote(unittest.TestCase):
    """The scenario commit really reaches a local bare remote and the implementer's base revision includes it."""

    def setUp(self):
        from tests.test_repair import Remote
        self.root = Path(tempfile.mkdtemp(prefix="df-scenario-"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.remotes = {"GuicedEE/DarkFactory": Remote(self.root, "darkfactory"), "GuicedEE/Services": Remote(self.root, "services")}

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_scenario_is_pushed_before_the_implementer_and_is_in_its_base_revision(self):
        from tests.test_repair import git
        remotes, seen = self.remotes, {}

        def real_author(req, ex):
            remote = remotes[req.repo]
            sdir = req.env[scen.SCENARIO_DIR_ENV]
            sha = remote.push_change({sdir + "scenario.md": f"# Scenario for {req.key}\n"}, f"Scenario for {req.key}", req.workdir)
            ex.ops.comment(req.repo, req.number, f"Scenario: {sdir} at {sha} (base {req.base_sha})")
            return RunResult(ok=True, exit_code=0)

        def implementer(req, ex):
            remote = remotes[req.repo]
            name = f"{scen.scenario_dir(req.repo, req.number)}scenario.md"
            seen[req.key] = (git(remote.url, "show", f"{req.base_sha}:{name}"), req.base_sha == remote.tip())
            return ex._apply("review", req)

        h = AuthorHarness(edit=lambda d: [d["repos"][r].update(clone_url=remotes[r].url) for r in remotes] and
                          d.update(clone_root=str(self.root / "clones")),
                          author_script={k: real_author for k in (A, B, C, D, E)}, script={k: implementer for k in (A, B, C, D, E)})
        before = {r: x.tip() for r, x in remotes.items()}
        report = h.run(git=run_git)
        self.assertEqual({k: o.outcome for k, o in report.outcomes.items()}, {k: "review" for k in (A, B, C, D, E)}, report.held)
        for k in (A, B, C, D, E):
            self.assertIn(f"# Scenario for {k}", seen[k][0])
            self.assertTrue(seen[k][1], k)       # the implementer's base is the remote tip, which holds the scenario
        for r, x in remotes.items():
            self.assertNotEqual(x.tip(), before[r])
        self.assertEqual(h.authors_of(A)[0].base_sha, before["GuicedEE/DarkFactory"])
        self.assertNotEqual(h.implementers_of(A)[0].base_sha, before["GuicedEE/DarkFactory"])
        self.assertIn("Scenario for GuicedEE/DarkFactory#", git(remotes["GuicedEE/DarkFactory"].url, "log", "-1", "--format=%s", "master"))


class Cli(unittest.TestCase):
    def run_cli(self, *argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = orch.main(list(argv), **kw)
        return code, out.getvalue(), err.getvalue()

    BOARD = ("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake", "--plan", str(FIX / "plan-no-scenarios.json"))

    def test_rehearsal_on_the_fixture_board_with_no_scenarios_runs_an_author_for_each_issue(self):
        with tempfile.TemporaryDirectory() as d:
            events = Path(d) / "events.jsonl"
            code, out, err = self.run_cli(*self.BOARD, "--events", str(events))
            self.assertEqual(code, 0, err + out)
            self.assertIn("passes: 3; dispatched: 5; promoted: 3", out)
            lines = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines()]
        kinds = [l["event"] for l in lines]
        self.assertEqual(kinds.count("scenario_author_start"), 5)
        self.assertEqual([l["outcome"] for l in lines if l["event"] == "scenario_author_done"], ["scenario"] * 5)
        for key in {l["issue"] for l in lines if l["event"] == "dispatch"}:
            idx = lambda name: next(i for i, l in enumerate(lines) if l["event"] == name and l.get("issue") == key)
            self.assertLess(idx("scenario_author_done"), idx("dispatch"))
        self.assertIn("scenario author GuicedEE/DarkFactory#101: scenario", out)

    def test_no_scenario_author_flag_restores_the_hold(self):
        code, out, _ = self.run_cli(*self.BOARD, "--no-scenario-author")
        self.assertEqual(code, 1)
        self.assertIn("held GuicedEE/DarkFactory#101: no scenario", out)
        self.assertNotIn("scenario author", out)

    def test_attempts_flag_is_validated(self):
        code, _, err = self.run_cli(*self.BOARD, "--scenario-author-attempts", "0")
        self.assertEqual(code, 2)
        self.assertIn("--scenario-author-attempts must be at least 1", err)

    def test_the_existing_fixture_plan_is_unchanged_and_needs_no_author(self):
        code, out, _ = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake", "--plan", str(FIX / "plan.json"))
        self.assertEqual(code, 0)
        self.assertNotIn("scenario author", out)


if __name__ == "__main__":
    unittest.main()
