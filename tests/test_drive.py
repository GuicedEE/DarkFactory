"""darkfactory.drive (DarkFactory#15): the continuation loop, stop conditions, pause, successor, status comment.

Everything runs on the fixture board (tests/fixtures/orchestrate/five-issues.json), MemoryOps and FakeExecutor with an
injected clock: no network, no GitHub, no runner. The fixture is a chain: A (DarkFactory#101) and B (Services#201) are
Ready, C and D wait for A, E waits for C and B.
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from darkfactory import drive
from darkfactory.drive import DriveConfig, EXIT_CODES, STOPS
from darkfactory.executor import FakeExecutor
from darkfactory.ledger import build_ledger, render_markdown
from darkfactory.ops import MemoryOps, OpsError
from tests.test_orchestrate import A, B, C, D, E, FIX, Harness, SpyOps, load_snapshot, split

REPO = "GuicedEE/DarkFactory"
TRACKING = (REPO, 1)
ALL = (A, B, C, D, E)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def cfg(**kw) -> DriveConfig:
    base = dict(time_budget_s=3600, failure_budget=3, generation=1, max_generation=20, repository=REPO, tracking_issue=1,
                run_id="1001", run_url="https://github.com/GuicedEE/DarkFactory/actions/runs/1001", runner_kind="github-hosted")
    return DriveConfig(**(base | kw))


def board(h: Harness, config: DriveConfig | None = None, clock=None, pause_check=None, **orch_kw):
    """Drive one run of ``h`` and return (result, orchestrator)."""
    orch = h.orchestrator(**({"max_parallel": 1} | orch_kw))
    result = drive.drive(orch, config or cfg(), clock=clock or Clock(), pause_check=pause_check, out=lambda s: None)
    return result, orch


def status_comments(h: Harness) -> list[str]:
    return [c for c in h.ops.comments(*TRACKING) if "dark-factory:board-status run=" in c]


class ChainTests(unittest.TestCase):
    def test_a_chain_of_blocked_issues_is_worked_in_blocker_order_and_ends_complete_with_a_status_comment(self):
        h = Harness()
        result, _ = board(h)
        self.assertEqual(result.stop, "complete")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual({k: h.status(k) for k in ALL}, {k: "In Review" for k in ALL})
        order = h.started()
        self.assertEqual(sorted(order), sorted(ALL))
        for blocker, dependant in ((A, C), (A, D), (C, E), (B, E)):
            self.assertLess(order.index(blocker), order.index(dependant), f"{blocker} must start before {dependant}")
        self.assertEqual(sorted(result.completed), sorted(ALL))
        comments = status_comments(h)
        self.assertEqual(len(comments), 1)
        self.assertIn("Dark Factory: the board is complete", comments[0])
        self.assertIn("no further run is started", comments[0])
        self.assertIn("generation 1, github-hosted runner", comments[0])
        self.assertFalse(result.successor)

    def test_promotion_is_the_orchestrators_and_each_blocked_issue_is_promoted_once_with_its_comment(self):
        h = Harness()
        board(h)
        for key in (C, D, E):
            promoted = [c for c in h.comments(key) if "dark-factory:promote" in c]
            self.assertEqual(len(promoted), 1, key)

    def test_a_board_with_nothing_left_ends_with_a_completion_comment_and_no_dispatch_and_repeats_nothing(self):
        snap = load_snapshot()
        for i in snap.items:
            i.status = "In Review"
        h = Harness(snap=snap)
        first, _ = board(h)
        self.assertEqual((first.stop, first.exit_code, first.successor), ("complete", 0, False))
        self.assertEqual(h.executor.calls, [])
        self.assertEqual(len(status_comments(h)), 1)
        self.assertIn("all 5 issue(s) are In Review or Done", status_comments(h)[0])
        # the next poll finds the same finished board under a new run id: it says nothing new
        second, _ = board(h, cfg(run_id="1002"))
        self.assertEqual(second.stop, "complete")
        self.assertEqual(len(status_comments(h)), 1)
        # a re-run of the first run id updates its comment instead of adding one
        board(h, cfg(run_id="1001"))
        self.assertEqual(len(status_comments(h)), 1)

    def test_a_dry_run_posts_nothing_and_never_dispatches(self):
        h = Harness()
        result, _ = board(h, dry_run=True)
        self.assertFalse(result.successor)
        self.assertEqual(status_comments(h), [])
        self.assertEqual(h.executor.calls, [])


class TimeBudgetTests(unittest.TestCase):
    def advancing(self, clock, seconds):
        def behaviour(req, executor):
            clock.advance(seconds)
            return executor._apply("review", req)
        return behaviour

    def test_a_run_near_the_limit_ends_and_its_successor_continues_without_repeating_finished_work(self):
        clock = Clock()
        h = Harness()
        h.executor = FakeExecutor(h.ops, default=self.advancing(clock, 100))
        first, _ = board(h, cfg(time_budget_s=60), clock=clock)
        self.assertEqual(first.stop, "time-budget")
        self.assertEqual(first.exit_code, EXIT_CODES["time-budget"])
        self.assertEqual(len(first.completed), 1)            # the issue in flight finished, nothing new started
        self.assertEqual(len(h.executor.calls), 1)
        self.assertTrue(first.successor, first.successor_reason)
        self.assertEqual(first.next_generation, 2)
        self.assertIn("A successor run (generation 2) was dispatched", status_comments(h)[0])
        done_in_first = {c.key for c in h.executor.calls}
        # the successor is a new run, a new orchestrator and a new executor; the state it needs is on the board
        second_exec = FakeExecutor(h.ops)
        orch2 = h.orchestrator(executor=second_exec, max_parallel=1)
        second = drive.drive(orch2, cfg(generation=2, run_id="1002"), clock=Clock(), out=lambda s: None)
        self.assertEqual(second.stop, "complete")
        self.assertEqual(second.generation, 2)
        run_in_second = {c.key for c in second_exec.calls}
        self.assertFalse(done_in_first & run_in_second, "finished work was repeated")
        self.assertEqual(done_in_first | run_in_second, set(ALL))
        self.assertFalse(second.successor)
        self.assertEqual(len(status_comments(h)), 2)          # one comment per run id

    def test_the_time_budget_is_read_before_every_start_not_only_between_passes(self):
        clock = Clock()
        h = Harness()
        h.executor = FakeExecutor(h.ops, default=self.advancing(clock, 100))
        result, _ = board(h, cfg(time_budget_s=60), clock=clock, max_parallel=2)
        # two issues were Ready and could have run together; both were started before any time passed
        self.assertEqual(result.stop, "time-budget")
        self.assertEqual(len(result.completed), 2)

    def test_no_successor_when_the_run_completed_nothing(self):
        clock = Clock()
        clock.advance(10_000)
        h = Harness()
        result, _ = board(h, cfg(time_budget_s=60), clock=lambda: clock.t + (clock.advance(1000) or 0))
        self.assertEqual(result.stop, "time-budget")
        self.assertEqual(result.completed, [])
        self.assertFalse(result.successor)
        self.assertIn("no issue", result.successor_reason)

    def test_the_generation_cap_ends_a_chain(self):
        clock = Clock()
        h = Harness()
        h.executor = FakeExecutor(h.ops, default=self.advancing(clock, 100))
        result, _ = board(h, cfg(time_budget_s=60, generation=20, max_generation=20), clock=clock)
        self.assertEqual(result.stop, "time-budget")
        self.assertFalse(result.successor)
        self.assertIn("cap of 20", result.successor_reason)
        self.assertIn("No successor run was dispatched", status_comments(h)[0])


class SliceCapTests(unittest.TestCase):
    def test_a_capped_run_ends_no_ready_with_work_left_and_dispatches_a_successor_that_finishes_the_board(self):
        h = Harness()
        first, _ = board(h, max_slices=1, max_parallel=4)
        self.assertEqual(first.stop, "no-ready")
        self.assertEqual(sorted(first.completed), sorted([A, B]))
        self.assertEqual(sorted(first.dispatchable), sorted([C, D]))      # promoted by the first slice, not yet started
        self.assertTrue(first.successor)
        self.assertIn("A successor run (generation 2) was dispatched", status_comments(h)[0])
        second_exec = FakeExecutor(h.ops)
        second = drive.drive(h.orchestrator(executor=second_exec, max_parallel=4, max_slices=2), cfg(generation=2, run_id="1002"),
                             clock=Clock(), out=lambda s: None)
        self.assertEqual(second.stop, "complete")
        self.assertEqual(sorted(c.key for c in second_exec.calls), sorted([C, D, E]))


class PauseTests(unittest.TestCase):
    def test_a_pause_label_lets_the_issue_in_flight_finish_and_resume_continues_from_the_same_place(self):
        h = Harness()

        def pause_then_review(req, executor):
            h.ops.labels[TRACKING] = ["dark-factory-tracking", "factory-paused"]    # the maintainer pauses mid-flight
            return executor._apply("review", req)
        h.executor = FakeExecutor(h.ops, default=pause_then_review)
        first, _ = board(h)
        self.assertEqual(first.stop, "paused")
        self.assertEqual(first.exit_code, 11)
        self.assertEqual(len(h.executor.calls), 1)
        started = h.executor.calls[0].key
        self.assertEqual(h.status(started), "In Review")               # the issue in flight finished
        self.assertEqual(sorted(k for k in ALL if h.status(k) != "In Review"), sorted(set(ALL) - {started}))
        self.assertIn("factory-paused", first.pause_reason)
        self.assertFalse(first.successor)
        self.assertIn("Dark Factory: paused", status_comments(h)[0])
        self.assertIn("remove the label factory-paused", status_comments(h)[0])
        # still paused: a later run starts nothing at all
        again, _ = board(h, cfg(run_id="1002"))
        self.assertEqual(again.stop, "paused")
        self.assertEqual(len(h.executor.calls), 1)
        # resume: remove the label; a new run continues and repeats nothing
        h.ops.labels[TRACKING] = ["dark-factory-tracking"]
        resumed_exec = FakeExecutor(h.ops)
        resumed = drive.drive(h.orchestrator(executor=resumed_exec, max_parallel=1), cfg(run_id="1003"), clock=Clock(), out=lambda s: None)
        self.assertEqual(resumed.stop, "complete")
        self.assertNotIn(started, {c.key for c in resumed_exec.calls})
        self.assertEqual({k: h.status(k) for k in ALL}, {k: "In Review" for k in ALL})

    def test_the_variable_pauses_too_and_nothing_starts(self):
        h = Harness()
        h.ops.variables[(REPO, "DARK_FACTORY_PAUSED")] = "true"
        result, _ = board(h)
        self.assertEqual(result.stop, "paused")
        self.assertEqual(h.executor.calls, [])
        self.assertIn("DARK_FACTORY_PAUSED", result.pause_reason)
        h.ops.variables[(REPO, "DARK_FACTORY_PAUSED")] = "false"
        resumed, _ = board(h, cfg(run_id="1002"))
        self.assertEqual(resumed.stop, "complete")

    def test_the_pause_function_is_read_before_every_start(self):
        calls = []

        def pause():
            calls.append(1)
            return "paused for the test" if len(calls) >= 3 else None
        h = Harness()
        result, _ = board(h, pause_check=pause, max_parallel=2)
        # call 1: before anything is prepared; call 2: before the first start; call 3: before the second start
        self.assertEqual(len(h.executor.calls), 1)
        self.assertEqual(result.stop, "paused")
        first = h.executor.calls[0].key
        other_root = ({A, B} - {first}).pop()
        self.assertEqual(h.status(other_root), "Ready")        # the one that was not started stays Ready, untouched
        self.assertFalse([c for c in h.comments(other_root) if "dark-factory:run" in c])

    def test_pause_check_reads_the_variable_and_the_label_and_survives_unreadable_state(self):
        ops = MemoryOps()
        check = drive.make_pause_check(ops, REPO, 1)
        self.assertIsNone(check())
        ops.labels[TRACKING] = ["factory-paused"]
        self.assertIn("label factory-paused", check())
        ops.labels[TRACKING] = []
        ops.variables[(REPO, "DARK_FACTORY_PAUSED")] = " TRUE "
        self.assertIn("DARK_FACTORY_PAUSED", check())
        # the variable cannot be read live: the value the job started with is used
        class Unreadable(MemoryOps):
            def repo_variable(self, repo, name):
                raise OpsError("HTTP 403")
        logged = []
        self.assertIsNone(drive.make_pause_check(Unreadable(), REPO, 1, log=logged.append)())
        self.assertIn("DARK_FACTORY_PAUSED", drive.make_pause_check(Unreadable(), REPO, 1, paused_at_start=True)())
        self.assertEqual(len(logged), 1)
        # a label that cannot be read holds the starts instead of ignoring the pause
        class NoLabels(MemoryOps):
            def issue_labels(self, repo, number):
                raise OpsError("HTTP 502")
        self.assertIn("could not be read", drive.make_pause_check(NoLabels(), REPO, 1)())
        # no tracking issue: only the variable counts
        self.assertIsNone(drive.make_pause_check(NoLabels(), REPO, None)())


class WaitingTests(unittest.TestCase):
    def test_a_decision_blocked_issue_stays_blocked_with_its_comment_and_the_run_continues_with_others(self):
        h = Harness(script={A: "blocked"})
        result, _ = board(h)
        self.assertEqual(h.status(A), "Blocked")
        self.assertTrue(any("**Stopped by:** a protected action" in c for c in h.comments(A)))
        self.assertEqual(h.status(B), "In Review")                       # others went on
        self.assertEqual(sum(c.key == A for c in h.executor.calls), 1)    # never retried
        self.assertEqual({h.status(k) for k in (C, D, E)}, {"Blocked"})  # dependants are not dispatched
        self.assertEqual(result.stop, "waiting")
        self.assertEqual(result.exit_code, 10)
        self.assertEqual(sorted(result.waiting), sorted([A, C, D, E]))
        self.assertIn("decision, a protected action or a missing secret", result.waiting[A])
        self.assertEqual(result.waiting[C], f"waits for {A}")
        self.assertEqual(result.waiting[E], f"waits for {C}")
        self.assertFalse(result.successor)
        body = status_comments(h)[0]
        self.assertIn("Waiting on the maintainer (4)", body)
        self.assertIn(f"`{A}`:", body)
        self.assertIn("Nothing runs until you act", body)

    def test_a_failed_issue_is_parked_blocked_and_not_retried(self):
        h = Harness(script={A: "fail"})
        result, _ = board(h)
        self.assertEqual(h.status(A), "Blocked")
        self.assertEqual(sum(c.key == A for c in h.executor.calls), 1)
        self.assertEqual(result.failed, [A])
        self.assertEqual(result.stop, "waiting")
        self.assertIn("failed in this run", result.waiting[A])

    def test_held_work_is_no_ready_not_waiting(self):
        h = Harness(plan=None)
        h.plan.issues[B]["allowed_paths"] = []          # B cannot be briefed: held, still Ready
        result, _ = board(h)
        self.assertEqual(result.stop, "no-ready")
        self.assertEqual(result.exit_code, 14)
        self.assertIn(B, result.held)
        self.assertFalse(result.successor)               # held work is not dispatchable work
        self.assertIn(f"`{B}`", status_comments(h)[0])


class FailureBudgetTests(unittest.TestCase):
    def test_the_failure_budget_stops_the_run_and_never_dispatches(self):
        outcomes = iter(["review", "fail", "fail", "fail", "fail"])
        h = Harness()
        h.executor = FakeExecutor(h.ops, default=lambda req, ex: ex._apply(next(outcomes), req))
        result, _ = board(h, cfg(failure_budget=1))
        self.assertEqual(result.stop, "failure-budget")
        self.assertEqual(result.exit_code, 12)
        self.assertEqual(len(result.failed), 1)
        self.assertEqual(len(result.completed), 1)       # progress was made, and still no successor after this stop
        self.assertFalse(result.successor)
        self.assertEqual(len(h.executor.calls), 2)
        self.assertIn("Failed this run (1)", status_comments(h)[0])

    def test_a_zero_budget_means_no_limit(self):
        h = Harness(script={A: "fail", B: "fail"})
        result, _ = board(h, cfg(failure_budget=0))
        self.assertEqual(len(result.failed), 2)
        self.assertNotEqual(result.stop, "failure-budget")


class SuccessorDecisionTests(unittest.TestCase):
    def decide(self, stop, **kw):
        base = dict(completed=1, generation=1, max_generation=20, dispatchable=0)
        return drive.decide_successor(stop, **(base | kw))

    def test_dispatch_only_after_time_budget_or_remaining_dispatchable_work(self):
        self.assertTrue(self.decide("time-budget")[0])
        self.assertTrue(self.decide("no-ready", dispatchable=2)[0])
        for stop in ("complete", "waiting", "paused", "failure-budget", "refused"):
            self.assertFalse(self.decide(stop, dispatchable=3)[0], stop)
        self.assertFalse(self.decide("no-ready", dispatchable=0)[0])

    def test_progress_generation_dry_run_and_a_pause_set_in_the_meantime_all_stop_the_chain(self):
        self.assertFalse(self.decide("time-budget", completed=0)[0])
        self.assertTrue(self.decide("time-budget", generation=19)[0])
        self.assertFalse(self.decide("time-budget", generation=20)[0])
        self.assertFalse(self.decide("time-budget", dry_run=True)[0])
        self.assertFalse(self.decide("time-budget", pause_check=lambda: "the label is on")[0])
        self.assertTrue(self.decide("time-budget", pause_check=lambda: None)[0])

    def test_every_stop_has_a_documented_distinct_exit_code(self):
        self.assertEqual(set(STOPS), {"complete", "waiting", "paused", "failure-budget", "time-budget", "no-ready"})
        codes = [EXIT_CODES[s] for s in STOPS]
        self.assertEqual(len(set(codes)), len(codes))
        self.assertEqual(EXIT_CODES["complete"], 0)
        self.assertEqual(EXIT_CODES["refused"], 2)
        self.assertFalse({1, 130} & set(EXIT_CODES.values()))

    def test_the_time_budget_defaults_to_5h20m_and_stays_inside_the_job_timeout(self):
        self.assertEqual(drive.resolve_time_budget(None, None), 320 * 60)
        self.assertEqual(drive.resolve_time_budget(0, 0), 320 * 60)
        self.assertEqual(drive.resolve_time_budget(0, 55), 50 * 60)
        self.assertEqual(drive.resolve_time_budget(0, 360), 320 * 60)
        self.assertEqual(drive.resolve_time_budget(90, 55), 90 * 60)       # an explicit value is the operator's


class DispatchTests(unittest.TestCase):
    ENV = {"DF_WORKFLOW_REF": "GuicedEE/DevelopmentSuite/.github/workflows/dark-factory.yml@refs/heads/master",
           "DF_REPOSITORY": "GuicedEE/DevelopmentSuite", "DF_NEXT_GENERATION": "3", "DF_RUNNER_MODE": "hosted"}

    def test_the_successor_is_the_same_caller_workflow_with_the_next_generation_and_never_a_dry_run(self):
        self.assertEqual(drive.dispatch_command(self.ENV),
                         ["gh", "workflow", "run", ".github/workflows/dark-factory.yml", "--repo", "GuicedEE/DevelopmentSuite", "--ref", "master",
                          "-f", "generation=3", "-f", "runner-mode=hosted", "-f", "dry-run=false"])
        tag = self.ENV | {"DF_WORKFLOW_REF": self.ENV["DF_WORKFLOW_REF"].replace("heads/master", "tags/v1.2")}
        self.assertIn("v1.2", drive.dispatch_command(tag))

    def test_bad_input_is_refused_before_anything_is_run(self):
        for bad in ({"DF_WORKFLOW_REF": "Other/repo/.github/workflows/x.yml@refs/heads/master"},
                    {"DF_WORKFLOW_REF": "GuicedEE/DevelopmentSuite/.github/workflows/x.yml@refs/pull/1/merge"},
                    {"DF_WORKFLOW_REF": "GuicedEE/DevelopmentSuite/scripts/x.yml@refs/heads/master"},
                    {"DF_WORKFLOW_REF": ""}, {"DF_NEXT_GENERATION": "1"}, {"DF_NEXT_GENERATION": "x; rm"},
                    {"DF_RUNNER_MODE": "--yolo"}, {"DF_REPOSITORY": "not a repo"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                drive.dispatch_command(self.ENV | bad)

    def test_dispatch_runs_gh_once_and_reports_a_failure_by_exit_code(self):
        calls = []

        def ok(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        lines = []
        self.assertEqual(drive.dispatch(self.ENV, run=ok, out=lines.append), 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(drive.dispatch(self.ENV | {"DF_NEXT_GENERATION": "0"}, run=ok, out=lines.append), 2)
        self.assertEqual(len(calls), 1)
        failing = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "HTTP 422: Unexpected inputs provided")
        self.assertEqual(drive.dispatch(self.ENV, run=failing, out=lines.append), 1)
        self.assertTrue(any("must declare the inputs" in l for l in lines))


class StatusCommentTests(unittest.TestCase):
    def result(self, **kw):
        return drive.DriveResult(**({"stop": "waiting", "exit_code": 10, "board": "13", "finished": 3, "total": 5,
                                     "waiting": {A: "Blocked: a decision"}} | kw))

    def test_one_comment_per_run_id_updated_not_duplicated(self):
        ops = MemoryOps()
        self.assertEqual(drive.post_status(ops, cfg(), self.result(), out=lambda s: None), "created")
        self.assertEqual(drive.post_status(ops, cfg(), self.result(completed=[B]), out=lambda s: None), "updated")
        self.assertEqual(len(ops.comments(*TRACKING)), 1)
        self.assertEqual(drive.post_status(ops, cfg(run_id="1002"), self.result(completed=[B]), out=lambda s: None), "created")
        self.assertEqual(len(ops.comments(*TRACKING)), 2)

    def test_the_comment_is_short_and_names_stop_runner_waiting_and_the_next_step(self):
        body = drive.render_status(self.result(completed=[B], failed=[C]), cfg())
        self.assertLess(len(body.splitlines()), 20)
        for text in ("`waiting`", "github-hosted runner", "3 of 5", "Finished this run (1)", "Failed this run (1)",
                     f"`{A}`: Blocked: a decision", "**Next:**", "generation 1"):
            self.assertIn(text, body)

    def test_a_long_list_is_cut_and_without_a_tracking_issue_only_the_summary_is_written(self):
        many = {f"o/r#{n}": "x" for n in range(40)}
        body = drive.render_status(self.result(waiting=many), cfg())
        self.assertIn("and 25 more", body)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "summary.md")
            ops = MemoryOps()
            self.assertEqual(drive.post_status(ops, cfg(tracking_issue=None), self.result(), summary_path=path, out=lambda s: None), "summary")
            self.assertEqual(ops.log, [])
            text = Path(path).read_text(encoding="utf-8")
            self.assertIn("Stop condition", text)
            self.assertNotIn("<!--", text)

    def test_a_failure_to_comment_is_a_warning_not_an_error(self):
        class Broken(MemoryOps):
            def upsert_comment(self, *a):
                raise OpsError("HTTP 403")
        lines = []
        self.assertEqual(drive.post_status(Broken(), cfg(), self.result(), out=lines.append), "failed")
        self.assertTrue(any(l.startswith("::warning") for l in lines))


class GhOpsTests(unittest.TestCase):
    """The three GhOps methods the drive uses, against a fake ``gh``: nothing leaves the process."""

    def ops(self, answers):
        from darkfactory.ops import GhOps
        calls = []

        def gh(args):
            calls.append(args)
            for key, value in answers.items():
                if key in " ".join(args):
                    if isinstance(value, Exception):
                        raise value
                    return value
            return ""
        return GhOps("GuicedEE", 13, gh), calls

    def test_labels_and_variable(self):
        ops, calls = self.ops({"--json labels": "dark-factory\nfactory-paused\n", "actions/variables/DARK_FACTORY_PAUSED": "true\n"})
        self.assertEqual(ops.issue_labels(REPO, 1), ["dark-factory", "factory-paused"])
        self.assertEqual(ops.repo_variable(REPO, "DARK_FACTORY_PAUSED"), "true")
        self.assertEqual(calls[0][:2], ["issue", "view"])
        missing, _ = self.ops({"actions/variables": OpsError("gh api repos failed: gh: Not Found (HTTP 404)")})
        self.assertIsNone(missing.repo_variable(REPO, "DARK_FACTORY_PAUSED"))
        denied, _ = self.ops({"actions/variables": OpsError("gh api repos failed: HTTP 403")})
        with self.assertRaises(OpsError):
            denied.repo_variable(REPO, "DARK_FACTORY_PAUSED")

    def test_upsert_edits_the_comment_that_starts_with_the_marker_else_creates_one(self):
        marker = "<!-- dark-factory:board-status run=5 -->"
        listing = f"11\t<!-- dark-factory:board-status run=4 -->\n12\t{marker}\n"
        ops, calls = self.ops({"issues/1/comments --paginate": listing})
        self.assertEqual(ops.upsert_comment(REPO, 1, marker, marker + "\nbody"), "updated")
        patch = calls[-1]
        self.assertEqual(patch[:3], ["api", "-X", "PATCH"])
        self.assertIn("issues/comments/12", patch[3])
        fresh, calls = self.ops({"issues/1/comments --paginate": "11\t<!-- other -->\n"})
        self.assertEqual(fresh.upsert_comment(REPO, 1, marker, marker + "\nbody"), "created")
        self.assertEqual(calls[-1][:2], ["issue", "comment"])
        with self.assertRaises(OpsError):
            fresh.upsert_comment(REPO, 1, marker, "no marker first")


class EventsAndLedgerTests(unittest.TestCase):
    def test_events_carry_generation_and_end_reason_and_the_ledger_shows_them(self):
        clock = Clock()
        h = Harness()
        h.executor = FakeExecutor(h.ops, default=lambda req, ex: (clock.advance(100), ex._apply("review", req))[1])
        board(h, cfg(time_budget_s=60, generation=4), clock=clock)
        names = [e["event"] for e in h.events]
        self.assertIn("drive_stop", names)
        self.assertEqual(names[-1], "drive_end")
        start = next(e for e in h.events if e["event"] == "run_start")
        self.assertEqual(start["generation"], 4)
        end = h.events[-1]
        self.assertEqual((end["stop"], end["generation"], end["successor"]), ("time-budget", 4, True))
        ledger = build_ledger("\n".join(json.dumps(e) for e in h.events))
        seg = ledger.segments[0]
        self.assertEqual((seg.stop, seg.generation), ("time-budget", 4))
        self.assertEqual(ledger.unknown, [])
        text = render_markdown(ledger)
        self.assertIn("generation 4", text)
        self.assertIn("stopped: time-budget", text)

    def test_old_events_without_the_new_fields_still_parse_and_render_as_before(self):
        for name in ("rehearsal", "session"):
            raw = (FIX.parent / "ledger" / f"{name}.jsonl").read_bytes()
            ledger = build_ledger(raw)
            self.assertTrue(all(s.stop is None and s.generation is None for s in ledger.segments))
            self.assertNotIn("stopped:", render_markdown(ledger))
            expected = (FIX.parent / "ledger" / f"{name}.expected.md").read_text(encoding="utf-8")
            self.assertEqual(render_markdown(ledger), expected.replace("\r\n", "\n"), name)


class CliTests(unittest.TestCase):
    SNAP = ["99", "--snapshot", str(FIX / "five-issues.json"), "--executor", "fake", "--plan", str(FIX / "plan.json"),
            "--max-parallel", "1"]

    def run_cli(self, *extra, env=None, **kw):
        import contextlib
        import io
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            e = {"GITHUB_OUTPUT": os.path.join(d, "out"), "GITHUB_STEP_SUMMARY": os.path.join(d, "sum")} | (env or {})
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = drive.main([*self.SNAP, *extra], env=e, **kw)
            outputs = Path(e["GITHUB_OUTPUT"]).read_text(encoding="utf-8") if os.path.exists(e["GITHUB_OUTPUT"]) else ""
            summary = Path(e["GITHUB_STEP_SUMMARY"]).read_text(encoding="utf-8") if os.path.exists(e["GITHUB_STEP_SUMMARY"]) else ""
        return code, out.getvalue(), outputs, summary

    def test_the_rehearsal_board_completes_and_the_outputs_say_so(self):
        code, out, outputs, summary = self.run_cli("--tracking-issue", "1", "--repository", REPO, env={"DF_RUN_ID": "7"})
        self.assertEqual(code, 0)
        self.assertIn("stop: complete (exit 0)", out)
        self.assertIn("stop=complete\n", outputs)
        self.assertIn("dispatch=false\n", outputs)
        self.assertIn("completed=5\n", outputs)
        self.assertIn("the board is complete", summary)

    def test_env_supplies_the_defaults_and_a_time_budget_stop_has_its_own_exit_code(self):
        ticks = iter(range(0, 10**6, 1000))
        code, out, outputs, _ = self.run_cli(env={"DF_TIME_BUDGET_MINUTES": "1", "DF_GENERATION": "3"}, clock=lambda: next(ticks))
        self.assertEqual(code, 13)
        self.assertIn("stop=time-budget\n", outputs)
        self.assertIn("generation 3", out)
        self.assertIn("dispatch=false\n", outputs)        # nothing was completed, so no successor

    def test_the_start_value_of_the_variable_pauses_the_run(self):
        code, _, outputs, _ = self.run_cli(env={"DF_PAUSED_VAR": "true"})
        self.assertEqual(code, 11)
        self.assertIn("stop=paused\n", outputs)

    def test_json_output_and_a_refused_board(self):
        code, out, _, _ = self.run_cli("--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["drive"]["stop"], "complete")
        self.assertEqual(data["report"]["passes"], 5)
        snap = load_snapshot()
        snap.items[0].labels = []
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text(snap.to_json(), encoding="utf-8")
            argv = list(self.SNAP)
            argv[argv.index("--snapshot") + 1] = str(p)
            import contextlib
            import io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                refused = drive.main(argv, env={})
        self.assertEqual(refused, 2)
        self.assertIn("stop: refused (exit 2)", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
