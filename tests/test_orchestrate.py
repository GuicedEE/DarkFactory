import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from darkfactory import orchestrate as orch
from darkfactory.executor import Executor, FakeExecutor, RunResult, SimulatedCrash
from darkfactory.ops import MemoryOps
from darkfactory.runners import RunnerInfo
from darkfactory.orchestrate import (Orchestrator, Plan, disjoint, format_marker, history, parse_markers,
                                     paths_overlap)
from darkfactory.snapshot import Snapshot

FIX = Path(__file__).parent / "fixtures" / "orchestrate"
A, B, C, D, E = ("GuicedEE/DarkFactory#101", "GuicedEE/Services#201", "GuicedEE/DarkFactory#102",
                 "GuicedEE/DarkFactory#103", "GuicedEE/Services#202")
SHA = "0123456789abcdef0123456789abcdef01234567"


def load_snapshot() -> Snapshot:
    return Snapshot.from_json((FIX / "five-issues.json").read_text(encoding="utf-8"))


def load_plan(edit=None) -> Plan:
    d = json.loads((FIX / "plan.json").read_text(encoding="utf-8"))
    if edit:
        edit(d)
    return Plan.from_dict(d)


def split(key: str):
    repo, n = key.rsplit("#", 1)
    return repo, int(n)


def item_of(snap: Snapshot, key: str):
    return next(i for i in snap.items if i.key == key)


class SpyOps(MemoryOps):
    """MemoryOps that remembers which Ops methods were used."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.used: set[str] = set()

    def set_status(self, *a):
        self.used.add("set_status")
        super().set_status(*a)

    def comment(self, *a):
        self.used.add("comment")
        super().comment(*a)

    def comments(self, *a):
        self.used.add("comments")
        return super().comments(*a)

    def issue_body(self, *a):
        self.used.add("issue_body")
        return super().issue_body(*a)


class Harness:
    """The fixture board on MemoryOps, a recording git and a FakeExecutor, wired into an Orchestrator."""

    def __init__(self, snap=None, plan=None, script=None, rendezvous=(), ops=None, executor=None, **kw):
        self.snap = snap or load_snapshot()
        self.ops = ops or SpyOps({(i.repo, i.number): i.status for i in self.snap.items})
        self.executor = executor or FakeExecutor(self.ops, script, rendezvous=rendezvous)
        self.plan = plan or load_plan()
        self.events: list[dict] = []
        self.git_calls: list[list[str]] = []
        self.snapshot_calls = 0
        self.kw = kw

    def git(self, args):
        self.git_calls.append(args)
        return f"ref: refs/heads/master\tHEAD\n{SHA}\tHEAD\n"

    def snapshot(self) -> Snapshot:
        self.snapshot_calls += 1
        items = []
        for i in self.snap.items:
            st = self.ops.statuses.get((i.repo, i.number), i.status)
            items.append(replace(i, status=st, state="CLOSED" if st == "Done" else i.state))
        return Snapshot(self.snap.owner, self.snap.project, items, self.snap.fetched_at, self.snap.complete)

    def orchestrator(self, executor=None, **over) -> Orchestrator:
        kw = {"git": self.git, "on_event": self.events.append, "log": lambda s: None, **self.kw, **over}
        snapshot_fn = kw.pop("snapshot_fn", self.snapshot)
        return Orchestrator(99, "GuicedEE", self.ops, snapshot_fn, executor or self.executor, self.plan, **kw)

    def run(self, **over):
        return self.orchestrator(**over).run()

    def status(self, key):
        return self.ops.statuses[split(key)]

    def comments(self, key):
        return self.ops.comments(*split(key))

    def started(self):
        return [k for e, k in self.executor.events if e == "start"]


class Ordering(unittest.TestCase):
    def test_five_dependent_issues_complete_in_dependency_order(self):
        h = Harness(rendezvous=[{A, B}, {D, E}])
        report = h.run()
        self.assertIsNone(report.refused)
        self.assertEqual({k: o.outcome for k, o in report.outcomes.items()}, {k: "review" for k in (A, B, C, D, E)})
        self.assertEqual(report.exit_code, 0)
        for k in (A, B, C, D, E):
            self.assertEqual(h.status(k), "In Review")
        ev = h.executor.events
        finish = {k: i for i, (e, k) in enumerate(ev) if e == "finish"}
        start = {k: i for i, (e, k) in enumerate(ev) if e == "start"}
        for key, dep in ((C, A), (D, A), (E, C), (E, B)):
            self.assertLess(finish[dep], start[key], f"{dep} must finish before {key} starts")
        self.assertEqual(len(h.executor.calls), 5)
        self.assertEqual(set(report.promoted), {C, D, E})

    def test_slices_run_in_parallel_across_repositories_and_serialize_inside_one(self):
        # A and B (two repositories) ran together, D and E (two repositories) ran together: the rendezvous would
        # have failed the run otherwise. C and D share a repository and overlapping paths, so they never overlap.
        h = Harness(rendezvous=[{A, B}, {D, E}])
        report = h.run()
        self.assertEqual(h.executor.max_running_per_repo["GuicedEE/DarkFactory"], 1)
        self.assertEqual(h.executor.max_running, 2)
        self.assertEqual(report.passes, 3)
        self.assertTrue(all(o.outcome == "review" for o in report.outcomes.values()))

    def test_disjoint_allowed_paths_let_one_repository_run_two_at_once(self):
        plan = load_plan(lambda d: d["issues"][D].update(allowed_paths=["docs/**"]))
        h = Harness(plan=plan, rendezvous=[{A, B}, {C, D}])
        report = h.run()
        self.assertEqual(report.passes, 3)    # {A, B}, {C, D}, {E}
        self.assertEqual(h.executor.max_running_per_repo["GuicedEE/DarkFactory"], 2)
        self.assertTrue(all(o.outcome == "review" for o in report.outcomes.values()), report.outcomes)
        brief = next(c for c in h.executor.calls if c.key == C).brief
        self.assertIn(f"{D} owns `docs/**`", brief)

    def test_max_parallel_one_runs_one_at_a_time(self):
        h = Harness()
        h.run(max_parallel=1)
        self.assertEqual(h.executor.max_running, 1)
        self.assertEqual(len(h.executor.calls), 5)

    def test_max_slices_limits_the_work(self):
        h = Harness()
        report = h.run(max_slices=1)
        self.assertEqual(set(report.outcomes), {A, B})
        self.assertEqual(h.status(C), "Ready")        # promoted when A finished, but its slice was not worked
        self.assertEqual(h.status(E), "Blocked")
        self.assertIn(C, report.waiting)

    def test_backlog_is_never_promoted(self):
        snap = load_snapshot()
        item_of(snap, D).status = "Backlog"
        h = Harness(snap=snap)
        report = h.run()
        self.assertNotIn(D, report.outcomes)
        self.assertEqual(h.status(D), "Backlog")
        self.assertEqual(set(report.outcomes), {A, B, C, E})

    def test_blocked_without_native_blockers_is_not_promoted(self):
        snap = load_snapshot()
        item_of(snap, A).status = "Blocked"          # parked by hand for a reason the board does not record
        h = Harness(snap=snap)
        report = h.run()
        self.assertNotIn(A, report.outcomes)
        self.assertEqual(h.status(A), "Blocked")

    def test_a_done_issue_is_never_redone(self):
        snap = load_snapshot()
        a = item_of(snap, A)
        a.status, a.state = "Done", "CLOSED"
        h = Harness(snap=snap)
        report = h.run()
        self.assertNotIn(A, h.started())
        self.assertEqual(set(report.outcomes), {B, C, D, E})

    def test_strict_done_waits_for_the_maintainer(self):
        h = Harness()
        report = h.run(accept_in_review=False)
        self.assertEqual(set(report.outcomes), {A, B})
        self.assertEqual(report.passes, 1)


class Resume(unittest.TestCase):
    def test_interrupted_run_is_neither_redone_nor_doubled(self):
        h = Harness(script={C: "crash"})
        with self.assertRaises(SimulatedCrash):
            h.run()
        self.assertEqual((h.status(A), h.status(B), h.status(C)), ("In Review", "In Review", "In Progress"))
        started = parse_markers(h.comments(C), C)
        self.assertEqual([(m.attempt, m.state) for m in started], [(1, "started")])

        # Re-run without the flag: nothing is started, C is reported as interrupted.
        second = FakeExecutor(h.ops)
        report = h.run(executor=second)
        self.assertEqual(second.calls, [])
        self.assertEqual(report.interrupted, [C])
        self.assertEqual(report.exit_code, 1)
        self.assertEqual(h.status(C), "In Progress")
        self.assertEqual(len(parse_markers(h.comments(C), C)), 1)

        # Re-run with the flag: C is attempt 2, finished work (A, B) is untouched, everything completes.
        third = FakeExecutor(h.ops)
        report = h.run(executor=third, resume_interrupted=True)
        self.assertEqual(sorted(c.key for c in third.calls), sorted([C, D, E]))
        self.assertEqual(next(c for c in third.calls if c.key == C).attempt, 2)
        self.assertEqual([(m.attempt, m.state, m.outcome) for m in parse_markers(h.comments(C), C)],
                         [(1, "started", None), (2, "started", None), (2, "finished", "review")])
        self.assertIn("interrupted", next(c for c in third.calls if c.key == C).brief)
        for k in (A, B, C, D, E):
            self.assertEqual(h.status(k), "In Review")
        total = [c.key for c in h.executor.calls] + [c.key for c in second.calls] + [c.key for c in third.calls]
        self.assertEqual(sorted(total), sorted([A, B, C, C, D, E]))

    def test_second_orchestrator_does_not_double_start_an_in_progress_issue(self):
        # One at a time: with parallel workers the crash can also leave the independent root issue in another
        # repository started but unfinished, so what is interrupted would depend on thread timing (it did on a
        # hosted Linux runner, DarkFactory#8).
        h = Harness(script={A: "crash"}, max_parallel=1)
        with self.assertRaises(SimulatedCrash):
            h.run()
        for _ in range(2):
            ex = FakeExecutor(h.ops)
            report = h.run(executor=ex)
            self.assertNotIn(A, [c.key for c in ex.calls])
            self.assertEqual(report.interrupted, [A])

    def test_in_progress_without_marker_is_left_alone_even_when_resuming(self):
        snap = load_snapshot()
        item_of(snap, A).status = "In Progress"   # started by hand, not by this tool
        h = Harness(snap=snap)
        report = h.run(resume_interrupted=True)
        self.assertNotIn(A, h.started())
        self.assertEqual(report.foreign, [A])
        self.assertEqual(h.status(A), "In Progress")

    def test_ready_issue_with_a_stale_started_marker_is_dispatched_as_the_next_attempt(self):
        h = Harness()
        h.ops.comment(*split(A), format_marker(A, 1, "started"))     # crashed between the marker and In Progress
        h.run()
        self.assertEqual(next(c for c in h.executor.calls if c.key == A).attempt, 2)

    def test_markers_of_other_issues_do_not_count(self):
        h = Harness()
        h.ops.comment(*split(A), format_marker(B, 1, "started"))
        h.run()
        self.assertEqual(next(c for c in h.executor.calls if c.key == A).attempt, 1)


class Stops(unittest.TestCase):
    def test_protected_action_stops_that_issue_and_its_dependants(self):
        h = Harness(script={C: "blocked"})
        report = h.run()
        self.assertEqual(report.outcomes[C].outcome, "blocked")
        self.assertEqual(h.status(C), "Blocked")
        self.assertNotIn(E, h.started())                 # E needs C
        self.assertEqual(h.status(E), "Blocked")
        self.assertIn("waiting for", report.waiting[E])
        self.assertEqual(report.outcomes[D].outcome, "review")      # independent work continues
        self.assertEqual(report.exit_code, 1)
        # The blocked issue is not promoted back to Ready by a later run.
        again = FakeExecutor(h.ops)
        h.run(executor=again)
        self.assertEqual(again.calls, [])
        self.assertEqual(h.status(C), "Blocked")

    def test_failed_blocker_means_dependants_are_not_dispatched(self):
        h = Harness(script={A: "fail"})
        report = h.run()
        self.assertEqual(report.outcomes[A].outcome, "failed")
        self.assertEqual(h.status(A), "Blocked")
        self.assertIn("Stopped by:", h.comments(A)[-2])
        self.assertEqual(h.started(), [B, A] if h.started()[0] == B else [A, B])
        for k in (C, D, E):
            self.assertEqual(h.status(k), "Blocked")
            self.assertIn(k, report.waiting)
        self.assertEqual(report.outcomes[B].outcome, "review")
        self.assertEqual(report.exit_code, 1)

    def test_reconcile_only_a_bound_verified_push_and_review_report(self):
        def execute(text, **changes):
            def finish(req, ex):
                receipt = dict(status="pushed", base_sha=req.base_sha, head_sha="a"*40,
                               branch=req.default_branch, files=["src/parser/a"])
                receipt.update(changes)
                return RunResult(ok=True, exit_code=0, output=text,
                                 details=dict(provider="codex", delivery_by="executor", delivery=receipt))
            h = Harness(script={A: finish})
            h.run(max_slices=1)
            return h

        plain = f"Issue: {A}  \nStatus: In Review"
        for text in (plain, plain + " for executor handoff", f"**Issue:** {A}\n**Status:** In Review"):
            h = execute(text)
            self.assertEqual(h.status(A), "In Review")
            self.assertEqual(sum("reconcile the explicit" in c for c in h.comments(A)), 1)
        for text in ("", f"Issue: {B}\nStatus: In Review", plain + "\nStatus: Blocked",
                     f"Issue: {A}\nStatus: Blocked"):
            self.assertEqual(execute(text).status(A), "Blocked")
        for change in (dict(status="no-change"), dict(status="failed"), dict(branch="other"),
                       dict(head_sha=""), dict(base_sha="b"*40), dict(files=[])):
            self.assertEqual(execute(plain, **change).status(A), "Blocked")

    def test_controller_reports_without_github_writes_in_brief(self):
        h = Harness()
        h.plan.defaults["controller_reports"] = True
        h.run(max_slices=1)
        brief = h.executor.calls[0].executor_brief
        self.assertIn("Do not run gh", brief)
        self.assertNotIn("gh project item-list", brief)
        self.assertIn("Status: In Review | Blocked", brief)

    def test_reconciliation_does_not_override_manual_block(self):
        def stop(req, ex):
            h.ops.set_status(req.repo, req.number, "Blocked")
            return RunResult(ok=True, exit_code=0, output=f"Issue: {A}\nStatus: In Review",
                             details=dict(delivery_by="executor", delivery=dict(status="pushed",
                                 base_sha=req.base_sha, head_sha="a"*40, branch=req.default_branch, files=["x"])))
        h = Harness(script={A: stop})
        h.run(max_slices=1)
        self.assertEqual(h.status(A), "Blocked")
        self.assertFalse(any("reconcile the explicit" in line for line in h.comments(A)))

    def test_exit_zero_without_a_reported_outcome_is_a_failure(self):
        h = Harness(script={A: "silent"})
        report = h.run()
        self.assertEqual(report.outcomes[A].outcome, "failed")
        self.assertIn("left the status at In Progress", report.outcomes[A].detail)
        self.assertEqual(h.status(A), "Blocked")

    def test_executor_exception_and_timeout_are_failures(self):
        h = Harness(script={A: "raise", B: lambda req, ex: RunResult(ok=False, timed_out=True, elapsed_s=12)})
        report = h.run()
        self.assertEqual(report.outcomes[A].outcome, "failed")
        self.assertIn("executor error", report.outcomes[A].detail)
        self.assertEqual(report.outcomes[B].outcome, "failed")
        self.assertIn("timed out", report.outcomes[B].detail)

    def test_board_status_wins_over_a_nonzero_exit(self):
        def review_then_exit_3(req, ex):
            ex.ops.set_status(req.repo, req.number, "In Review")
            return RunResult(ok=False, exit_code=3)
        h = Harness(script={A: review_then_exit_3})
        report = h.run()
        self.assertEqual(report.outcomes[A].outcome, "review")
        self.assertIn("exited 3", report.outcomes[A].detail)

    def test_finished_marker_records_each_outcome(self):
        h = Harness(script={A: "fail", B: "blocked"})
        h.run()
        self.assertEqual([(m.state, m.outcome) for m in parse_markers(h.comments(A), A)], [("started", None), ("finished", "failed")])
        self.assertEqual([(m.state, m.outcome) for m in parse_markers(h.comments(B), B)], [("started", None), ("finished", "blocked")])


class Verifier(unittest.TestCase):
    def test_hook_runs_for_each_in_review_issue(self):
        seen = []
        h = Harness()
        h.run(verifier=lambda ctx: seen.append((ctx.key, ctx.attempt, ctx.base_sha, ctx.result.ok)) or "pass")
        self.assertEqual(sorted(k for k, *_ in seen), sorted([A, B, C, D, E]))
        self.assertTrue(all(s[2] == SHA and s[3] for s in seen))

    def test_hook_that_moves_the_issue_to_blocked_stops_its_dependants(self):
        def verifier(ctx):
            if ctx.key == A:
                ctx.ops.set_status(ctx.repo, ctx.number, "Blocked")
                return "fail"
        h = Harness()
        report = h.run(verifier=verifier)
        self.assertEqual(report.outcomes[A].outcome, "blocked")
        self.assertNotIn(C, h.started())

    def test_hook_that_raises_blocks_the_issue(self):
        def verifier(ctx):
            raise RuntimeError("verifier down")
        h = Harness()
        report = h.run(verifier=verifier)
        self.assertEqual({o.outcome for o in report.outcomes.values()}, {"blocked"})
        self.assertEqual(h.status(A), "Blocked")
        self.assertNotIn(C, h.started())

    def test_verifier_is_optional_and_verify_module_is_not_imported(self):
        code = "import sys, darkfactory.orchestrate; sys.exit('darkfactory.verify' in sys.modules)"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).parent.parent)).returncode, 0)
        h = Harness()
        self.assertEqual(h.run().exit_code, 0)       # no verifier given: nothing is verified, nothing is imported

    def test_verifier_that_sends_the_issue_back_to_in_progress_stops_it(self):
        def verifier(ctx):
            if ctx.key == A:
                ctx.ops.set_status(ctx.repo, ctx.number, "In Progress")   # what darkfactory.verify does on a failed row
                return "fail"
        h = Harness()
        report = h.run(verifier=verifier)
        self.assertEqual(report.outcomes[A].outcome, "failed")
        self.assertIn("verifier", report.outcomes[A].detail)
        self.assertEqual(h.status(A), "Blocked")
        self.assertNotIn(C, h.started())

    def test_make_verifier_calls_verify_issue_at_the_tip_of_the_default_branch(self):
        calls = []

        class Receipt:
            outcome = "pass"

        def fake_verify_issue(repo, number, commit, ops, work_dir, runner=None, now=None, *, remote=None, timeout=300, keep_clone=False):
            calls.append((repo, number, commit, str(work_dir), remote, timeout))
            return Receipt()
        h = Harness()
        with mock.patch("darkfactory.verify.verify_issue", fake_verify_issue):
            h.run(verifier=orch.make_verifier("W", 77, git=h.git))
        self.assertEqual(len(calls), 5)
        self.assertEqual({c[2] for c in calls}, {SHA})
        self.assertEqual({c[3] for c in calls}, {"W"})
        self.assertEqual({c[5] for c in calls}, {77})
        self.assertEqual({c[4] for c in calls}, {None})     # GitHub repositories clone from their own URL


class NoPullRequests(unittest.TestCase):
    def test_orchestrator_only_reads_git_and_only_uses_comment_and_status_ops(self):
        h = Harness()
        h.run()
        self.assertTrue(h.git_calls)
        self.assertTrue(all(c[0] == "ls-remote" for c in h.git_calls), h.git_calls)
        self.assertTrue(h.ops.used <= {"set_status", "comment", "comments"}, h.ops.used)
        self.assertEqual({e[0] for e in h.ops.log}, {"status", "comment"})

    def test_no_subprocess_started_by_the_orchestrator_mentions_pr_or_push(self):
        h = Harness()
        calls = []

        def fake_run(argv, *a, **kw):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, f"ref: refs/heads/master\tHEAD\n{SHA}\tHEAD\n", "")
        with mock.patch.object(orch.subprocess, "run", fake_run):
            report = Orchestrator(99, "GuicedEE", h.ops, h.snapshot, h.executor, h.plan, log=lambda s: None).run()
        self.assertEqual(report.exit_code, 0)
        self.assertTrue(calls)
        for argv in calls:
            self.assertEqual(argv[:2], ["git", "ls-remote"])
            self.assertNotIn("push", argv)
            self.assertNotIn("pr", argv)

    def test_executor_interface_has_no_way_to_open_a_pull_request(self):
        names = {n for n in vars(Executor) if not n.startswith("_")}
        self.assertEqual(names, {"preflight", "run"})
        self.assertFalse([n for n in dir(Orchestrator) if "pull" in n.lower() or "push" in n.lower()])

    def test_every_brief_forbids_pull_requests_and_force_pushes(self):
        h = Harness()
        h.run()
        for c in h.executor.calls:
            self.assertIn("Never force-push. No pull request.", c.brief)
            self.assertIn("Never set Done and never close the issue.", c.brief)


class Refusals(unittest.TestCase):
    def assertNothingHappened(self, h, report, kind):
        self.assertEqual(report.refusal_kind, kind)
        self.assertEqual(report.exit_code, 2)
        self.assertEqual(h.executor.calls, [])
        self.assertEqual(h.ops.log, [])
        self.assertEqual(report.outcomes, {})

    def test_invalid_board_is_refused_before_anything_is_dispatched(self):
        snap = load_snapshot()
        item_of(snap, A).body = "No sections at all."
        h = Harness(snap=snap)
        report = h.run()
        self.assertNothingHappened(h, report, "invalid")
        self.assertIn("acceptance-checkboxes", report.refused)

    def test_incomplete_snapshot_is_refused(self):
        snap = load_snapshot()
        snap.complete = False
        h = Harness(snap=snap)
        self.assertNothingHappened(h, h.run(), "incomplete")

    def test_unreadable_board_is_refused(self):
        h = Harness()

        def boom():
            raise RuntimeError("gh exploded")
        report = h.run(snapshot_fn=boom)
        self.assertNothingHappened(h, report, "unreadable")
        self.assertIn("gh exploded", report.refused)

    def test_ensure_valid_is_called_on_a_fresh_snapshot_before_the_first_dispatch(self):
        h = Harness()
        order = []
        real = orch.ensure_valid

        def spy(snap, profile="dark-factory", include_closed=False):
            order.append((h.snapshot_calls, len(h.executor.calls)))
            return real(snap, profile, include_closed)
        with mock.patch.object(orch, "ensure_valid", spy):
            h.run()
        self.assertEqual(order[0], (1, 0))          # first validation: right after one fetch, before any run
        self.assertGreaterEqual(len(order), 3)      # and again on every later pass

    def test_board_that_turns_invalid_mid_run_stops_further_dispatch(self):
        h = Harness()
        good = h.snapshot

        def flipping():
            snap = good()
            if len(h.executor.calls) >= 2:
                item_of(snap, C).body = "broken"
            return snap
        report = h.run(snapshot_fn=flipping)
        self.assertEqual(report.refusal_kind, "invalid")
        self.assertEqual(set(report.outcomes), {A, B})
        self.assertEqual(len(h.executor.calls), 2)
        self.assertEqual(report.exit_code, 2)

    def test_preflight_failure_refuses_without_touching_the_board(self):
        h = Harness(executor=FakeExecutor(MemoryOps(), problems=["claude not found"]))
        report = h.run()
        self.assertEqual(report.refusal_kind, "preflight")
        self.assertEqual(h.ops.log, [])

    def test_queue_errors_refuse(self):
        snap = load_snapshot()
        a = item_of(snap, A)
        a.blocked_by, a.blocker_states = [C], {C: "OPEN"}      # a dependency cycle cannot be sliced
        h = Harness(snap=snap)
        report = h.run()
        self.assertEqual(report.exit_code, 2)
        self.assertEqual(h.executor.calls, [])


class Briefs(unittest.TestCase):
    def test_brief_follows_the_template(self):
        h = Harness()
        h.run()
        brief = next(c for c in h.executor.calls if c.key == C).brief
        for section in ("CONTEXT", "REPOSITORY", "ISOLATION", "DELIVERABLES (the only paths you may create or edit)",
                        "CONCURRENT BRIEFS", "DELIVERY RULES", "FINAL REPORT (brief, this form only)"):
            self.assertIn(section, brief)
        self.assertIn('You are a factory subagent delivering GitHub issue GuicedEE/DarkFactory#102 ("Fixture C: engine").', brief)
        self.assertIn("gh issue view 102 --repo GuicedEE/DarkFactory --comments", brief)
        self.assertIn("It is an item on org project 99.", brief)
        self.assertIn(f"default branch master, base revision {SHA}", brief)
        self.assertIn("Push mode (guardrails table, checked 2026-12-10): Direct push.", brief)
        self.assertIn("`src/engine/**`", brief)
        self.assertIn("skipped (documentation-only)", brief)
        self.assertIn("git push origin HEAD:master", brief)
        self.assertIn("Co-Authored-By: Claude <noreply@anthropic.com>", brief)
        self.assertIn("GuicedEE/DarkFactory#101 (In Review)", brief)
        self.assertNotIn("{", brief.replace("{id, options: [.options[] | {name, id}]}", ""))

    def test_scenario_comment_is_read_from_the_issue_and_scenarios_are_read_only(self):
        plan = load_plan(lambda d: d["issues"][A].pop("scenario"))
        h = Harness(plan=plan)
        h.ops.comment(*split(A), "Scenario: factory/scenarios/DarkFactory-101/ at abcdef0 (base 0123456)")
        h.run()
        call = next(c for c in h.executor.calls if c.key == A)
        self.assertIn("factory/scenarios/DarkFactory-101/ at abcdef0", call.brief)
        self.assertIn("factory/scenarios/**", call.read_only_paths)

    def test_incomplete_briefs_are_held_not_started_and_not_written_to_the_board(self):
        cases = {
            "scenario": (lambda d: d["issues"][A].pop("scenario"), "no scenario"),
            "paths": (lambda d: d["issues"][A].pop("allowed_paths"), "allowed paths"),
            "archived": (lambda d: d["repos"]["GuicedEE/DarkFactory"].update(push_mode="Read-only (archived)"), "Read-only"),
            "unverified": (lambda d: d["repos"]["GuicedEE/DarkFactory"].pop("push_mode"), "push mode"),
            "pr": (lambda d: d["repos"]["GuicedEE/DarkFactory"].update(push_mode="PR required (operator bypass)"), "authorisation"),
            "agents": (lambda d: d["defaults"].pop("agents_md"), "AGENTS.md"),
        }
        for name, (edit, text) in cases.items():
            with self.subTest(name):
                h = Harness(plan=load_plan(edit))
                report = h.run(scenario_author=False)    # the scenario author (DarkFactory#7) is on by default; see test_scenario.py
                self.assertNotIn(A, h.started())
                self.assertEqual(h.status(A), "Ready")
                self.assertTrue(any(text in r for r in report.held[A]), report.held)
                self.assertEqual(report.exit_code, 1)
                self.assertEqual([e for e in h.ops.log if e[1:3] == split(A)], [])

    def test_pr_required_with_authorisation_quotes_it(self):
        plan = load_plan(lambda d: d["repos"]["GuicedEE/DarkFactory"].update(
            push_mode="PR required (operator bypass)",
            push_authorisation="Direct push is authorised for this issue (comment https://example/1)"))
        h = Harness(plan=plan)
        h.run()
        self.assertIn("Direct push is authorised for this issue (comment https://example/1)", h.executor.calls[0].brief)

    def test_base_revision_failure_holds_the_issue_without_starting_it(self):
        h = Harness()

        def bad_git(args):
            raise RuntimeError("network down")
        report = h.run(git=bad_git)
        self.assertEqual(h.executor.calls, [])
        self.assertIn("cannot resolve the base revision", report.held[A][0])
        self.assertEqual(h.ops.log, [])

    def test_clone_location_is_per_issue_and_attempt(self):
        h = Harness()
        h.run()
        dirs = {c.workdir for c in h.executor.calls}
        self.assertEqual(len(dirs), 5)
        self.assertTrue(all(Path(d).parent.name == "clones" for d in dirs))

    def test_resolve_base_parses_ls_remote(self):
        out = f"ref: refs/heads/main\tHEAD\n{SHA}\tHEAD\n"
        self.assertEqual(orch.resolve_base(lambda a: out, "u"), ("main", SHA))
        with self.assertRaises(RuntimeError):
            orch.resolve_base(lambda a: "", "u")


class DryRun(unittest.TestCase):
    def test_dry_run_validates_and_plans_but_writes_and_starts_nothing(self):
        h = Harness()
        lines = []
        report = h.run(dry_run=True, log=lines.append, show_briefs=True)
        self.assertEqual(h.executor.calls, [])
        self.assertEqual(h.ops.log, [])
        self.assertEqual(report.exit_code, 0)
        self.assertTrue(any("would start GuicedEE/DarkFactory#101" in l for l in lines))
        self.assertTrue(any("brief for GuicedEE/Services#201" in l for l in lines))

    def test_dry_run_still_refuses_an_invalid_board(self):
        snap = load_snapshot()
        item_of(snap, A).body = ""
        report = Harness(snap=snap).run(dry_run=True)
        self.assertEqual(report.refusal_kind, "invalid")


class Events(unittest.TestCase):
    def test_events_cover_the_run(self):
        h = Harness()
        h.run()
        kinds = [e["event"] for e in h.events]
        self.assertEqual(kinds[0], "run_start")
        self.assertEqual(kinds[-1], "run_end")
        for k in ("validated", "pass_start", "dispatch", "executor_finished", "issue_finished", "promote", "pass_end"):
            self.assertIn(k, kinds)
        self.assertEqual(sum(e["event"] == "dispatch" for e in h.events), 5)
        for e in h.events:
            self.assertIn("ts", e)
            self.assertEqual(e["project"], 99)
            json.dumps(e, default=str)

    def test_a_failing_ledger_does_not_stop_the_run(self):
        h = Harness()
        msgs = []

        def broken(ev):
            raise OSError("ledger offline")
        report = h.run(on_event=broken, log=msgs.append)
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(sum("on_event callback failed" in m for m in msgs), 1)


class Markers(unittest.TestCase):
    def test_round_trip_and_history(self):
        a = format_marker(A, 1, "started")
        b = format_marker(A, 1, "finished", "blocked")
        c = format_marker(A, 2, "started")
        self.assertEqual(a, f"<!-- dark-factory:run issue={A} attempt=1 state=started -->")
        h = history(["text\n" + a, b, "noise <!-- other -->", c, format_marker(B, 9, "started"),
                     "<!-- dark-factory:run issue=x attempt=zz state=started -->"], A)
        self.assertEqual([(m.attempt, m.state, m.outcome) for m in h.markers],
                         [(1, "started", None), (1, "finished", "blocked"), (2, "started", None)])
        self.assertEqual(h.attempt, 2)
        self.assertTrue(h.interrupted)
        self.assertFalse(history([a, b], A).interrupted)
        self.assertFalse(history([], A).interrupted)

    def test_one_joined_comment_blob_is_enough(self):
        # GhOps.comments returns all comment bodies as one string
        blob = "\n".join([format_marker(A, 1, "started"), "other text", format_marker(A, 1, "finished", "review")])
        self.assertFalse(history([blob], A).interrupted)
        self.assertEqual(history([blob], A).attempt, 1)


class Paths(unittest.TestCase):
    def test_overlap(self):
        yes = [("src/**", "src/engine/**"), ("src/a.py", "src/a.py"), ("src", "src/a.py"), ("docs/**", "docs/x.md"),
               ("**", "docs/x.md"), ("src/*.py", "src/a.py"), ("README.md", "README.md"), ("src/**/x.py", "src/a/**")]
        no = [("src/engine/**", "docs/**"), ("a.py", "b.py"), ("tests/fixtures/a/**", "tests/fixtures/b/**"),
              ("docs/orchestrate.md", "docs/verify.md"), ("src/a/**", "src/ab/**")]
        for a, b in yes:
            self.assertTrue(paths_overlap(a, b) and paths_overlap(b, a), (a, b))
        for a, b in no:
            self.assertFalse(paths_overlap(a, b) or paths_overlap(b, a), (a, b))

    def test_disjoint_needs_both_sides_to_declare_paths(self):
        self.assertTrue(disjoint(["a/**"], ["b/**"]))
        self.assertFalse(disjoint([], ["b/**"]))
        self.assertFalse(disjoint(["a/**"], []))
        self.assertFalse(disjoint(["a/**", "b/x"], ["b/**"]))


class RunnerRecording(unittest.TestCase):
    """DarkFactory#14: the started run marker and the dispatch event say where the run executed."""

    INFO = RunnerInfo("self-hosted", ("self-hosted", "linux", "x64"), "Linux", "X64")

    def test_started_marker_and_dispatch_event_carry_the_runner(self):
        h = Harness()
        h.run(runner=self.INFO)
        started = [m for m in parse_markers(h.comments(A), A) if m.state == "started"]
        self.assertEqual(len(started), 1)
        m = started[0]
        self.assertEqual((m.runner, m.runner_labels, m.runner_os, m.runner_arch), ("self-hosted", "self-hosted,linux,x64", "Linux", "X64"))
        text = next(c for c in h.comments(A) if "state=started" in c)
        self.assertIn("runner=self-hosted runner_labels=self-hosted,linux,x64 runner_os=Linux runner_arch=X64 -->", text)
        finished = [m for m in parse_markers(h.comments(A), A) if m.state == "finished"]
        self.assertEqual([m.runner for m in finished], [None])           # only the start says where the run began
        dispatch = [e for e in h.events if e["event"] == "dispatch"]
        self.assertEqual(len(dispatch), 5)
        for e in dispatch:
            self.assertEqual((e["runner"], e["runner_labels"], e["runner_os"], e["runner_arch"]),
                             ("self-hosted", ["self-hosted", "linux", "x64"], "Linux", "X64"))

    def test_without_a_runner_nothing_is_added(self):
        h = Harness()
        h.run()
        text = next(c for c in h.comments(A) if "state=started" in c)
        self.assertNotIn("runner", text.split("-->")[0])
        self.assertFalse([e for e in h.events if e["event"] == "dispatch" and "runner" in e])
        self.assertEqual([m.runner for m in parse_markers(h.comments(A), A)], [None, None])

    def test_old_markers_parse_and_the_runner_does_not_change_the_state_machine(self):
        old = "<!-- dark-factory:run issue=GuicedEE/DarkFactory#101 attempt=1 state=started -->"
        m = parse_markers([old], A)[0]
        self.assertEqual((m.attempt, m.runner, m.runner_labels, m.runner_os, m.runner_arch), (1, None, None, None, None))
        new = format_marker(A, 1, "started", runner=self.INFO)
        self.assertEqual(history([new], A).attempt, 1)
        self.assertTrue(history([new], A).interrupted)

    def test_runner_is_read_from_the_environment_by_the_command_line(self):
        env = {"RUNNER_ENVIRONMENT": "github-hosted", "DF_RUNNER_LABELS": "ubuntu-latest", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64"}
        with tempfile.TemporaryDirectory() as d:
            events = Path(d) / "events.jsonl"
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = orch.main(["99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake",
                                  "--plan", str(FIX / "plan.json"), "--events", str(events)])
            self.assertEqual(code, 0, err.getvalue() + out.getvalue())
            dispatched = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines() if '"event": "dispatch"' in l]
        self.assertEqual(len(dispatched), 5)
        self.assertTrue(all(e["runner"] == "github-hosted" and e["runner_labels"] == ["ubuntu-latest"] for e in dispatched))


class Cli(unittest.TestCase):
    def run_cli(self, *argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = orch.main(list(argv), **kw)
        return code, out.getvalue(), err.getvalue()

    def test_rehearsal_on_the_fixture_board_completes_all_five(self):
        code, out, err = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake",
                                      "--plan", str(FIX / "plan.json"))
        self.assertEqual(code, 0, err + out)
        self.assertEqual(out.count("review "), 5 + out.count("passes:") * 0, out)
        self.assertIn("passes: 3; dispatched: 5; promoted: 3", out)

    def test_rehearsal_json_and_events_file(self):
        with tempfile.TemporaryDirectory() as d:
            events = Path(d) / "events.jsonl"
            code, out, _ = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake",
                                        "--plan", str(FIX / "plan.json"), "--json", "--events", str(events))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["exit_code"], 0)
            lines = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(lines[0]["event"], "run_start")
            self.assertEqual(sum(l["event"] == "dispatch" for l in lines), 5)

    def test_snapshot_requires_the_fake_executor(self):
        code, _, err = self.run_cli("99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "claude")
        self.assertEqual(code, 2)
        self.assertIn("needs --executor fake", err)

    def test_invalid_rehearsal_board_exits_2(self):
        snap = load_snapshot()
        snap.items[0].labels = []
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text(snap.to_json(), encoding="utf-8")
            code, out, _ = self.run_cli("99", "--snapshot", str(p), "--executor", "fake", "--plan", str(FIX / "plan.json"))
        self.assertEqual(code, 2)
        self.assertIn("REFUSED (invalid)", out)

    def test_incomplete_rehearsal_board_exits_2(self):
        snap = load_snapshot()
        snap.complete = False
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "incomplete.json"
            p.write_text(snap.to_json(), encoding="utf-8")
            code, out, _ = self.run_cli("99", "--snapshot", str(p), "--executor", "fake", "--plan", str(FIX / "plan.json"))
        self.assertEqual(code, 2)
        self.assertIn("REFUSED (incomplete)", out)

    def test_bad_plan_exits_2(self):
        code, _, err = self.run_cli("99", "--plan", str(FIX / "missing.json"))
        self.assertEqual(code, 2)
        self.assertIn("cannot read plan", err)


if __name__ == "__main__":
    unittest.main()
