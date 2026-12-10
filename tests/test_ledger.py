"""Tests for darkfactory.ledger. Offline: event files are recorded or hand-built fixtures, nothing touches GitHub.

Fixtures in tests/fixtures/ledger:
  rehearsal.jsonl   recorded from the orchestrator's own fixture rehearsal (MemoryOps and the fake executor)
  session.jsonl     HAND-BUILT two-segment session with cost, tokens, commits, a repair event, an unknown event and two
                    interventions added with the `intervene` command
  *.expected.md     the ledgers those files must produce, byte for byte

To refresh a golden file after an intended change to the layout:
  python -m darkfactory.ledger build --events tests/fixtures/ledger/X.jsonl --out tests/fixtures/ledger/X.expected.md
"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from darkfactory import ledger as L
from darkfactory.ledger import build_ledger, render_markdown, summary_line

FIX = Path(__file__).parent / "fixtures" / "ledger"
DOC = Path(__file__).parent.parent / "docs" / "ledger.md"
D2, D3, S10 = "GuicedEE/DarkFactory#2", "GuicedEE/DarkFactory#3", "GuicedEE/Services#10"
SHA = "a" * 40


def ev(name, ts="2026-12-10T08:00:00Z", **f):
    return json.dumps({"event": name, "ts": ts, "project": 13, "pass": 1, **f})


def lines(*events):
    return "\n".join(events) + "\n"


def run_cli(*argv, cwd=None):
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    try:
        if cwd:
            os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = L.main(list(argv))
    finally:
        os.chdir(old)
    return code, out.getvalue(), err.getvalue()


def one_issue(outcome="review", executor=None, **dispatch):
    return lines(ev("run_start", resume_interrupted=False),
                 ev("dispatch", issue=D2, attempt=1, base_sha=SHA, **dispatch),
                 ev("executor_finished", issue=D2, attempt=1, **{"ok": True, "exit_code": 0, "elapsed_s": 60.0, "details": {},
                                                                    "output_tail": "", **(executor or {})}),
                 ev("issue_finished", issue=D2, attempt=1, outcome=outcome, detail="", elapsed_s=60.0),
                 ev("run_end", "2026-12-10T08:01:00Z"))


class RecordedFixtures(unittest.TestCase):
    def test_rehearsal_ledger_is_complete_and_matches_golden(self):
        led = build_ledger((FIX / "rehearsal.jsonl").read_bytes())
        self.assertEqual((led.project, len(led.issues), led.subagents_started), (99, 5, 5))
        self.assertEqual(led.outcome_counts(), {"In Review": 5})
        self.assertEqual(led.intervention_counts(), (0, 0))
        self.assertEqual(led.malformed, [])
        self.assertEqual(render_markdown(led), (FIX / "rehearsal.expected.md").read_text(encoding="utf-8"))
        # a fake executor reports no tokens, cost or commits: said so, not guessed
        text = render_markdown(led)
        self.assertIn("| Token usage | unavailable |", text)
        self.assertIn("| Cost | unavailable |", text)
        self.assertIn("| Pushed commits reported | none reported |", text)
        self.assertIn("cost unavailable", summary_line(led))

    def test_session_ledger_matches_golden(self):
        led = build_ledger((FIX / "session.jsonl").read_bytes())
        self.assertEqual(render_markdown(led), (FIX / "session.expected.md").read_text(encoding="utf-8"))

    def test_session_numbers(self):
        led = build_ledger((FIX / "session.jsonl").read_bytes())
        self.assertEqual(led.intervention_counts(), (1, 1))
        self.assertEqual(led.subagents_started, 5)
        self.assertEqual(len(led.attempted), 4)
        self.assertEqual(led.repair_attempts, 1)
        self.assertEqual(led.outcome_counts(), {"held": 1, "In Review": 3, "Blocked": 1})
        self.assertEqual(led.wall_seconds, 21 * 60 + 47 + 11 * 60 + 7)       # two segments, the gap between them excluded
        cost, got, total = led.cost()
        self.assertEqual((cost, got, total), (4.7106, 4, 5))                # the failed attempt reported none: partial
        self.assertEqual(led.issues[D2].commits, ["3f9c2ab0d1", "9e8d7c6"])
        self.assertEqual(led.issues["GuicedEE/Services#11"].dispatches, 2)
        self.assertEqual(led.issues["GuicedEE/DarkFactory#4"].state, "held")

    def test_summary_line_is_one_readable_ascii_line_with_interventions_first(self):
        line = summary_line(build_ledger((FIX / "session.jsonl").read_bytes()))
        self.assertTrue(line.startswith("interventions: 1 routine / 1 protected | run 13: 5 issues (3 In Review, 1 Blocked, 1 held)"),
                        line)
        self.assertIn("5 subagents", line)
        self.assertIn("32m 54s", line)
        self.assertNotIn("\n", line)
        line.encode("ascii")
        self.assertLess(len(line), 170)

    def test_building_twice_is_byte_identical(self):
        for name in ("rehearsal", "session"):
            raw = (FIX / f"{name}.jsonl").read_bytes()
            self.assertEqual(render_markdown(build_ledger(raw)).encode(), render_markdown(build_ledger(raw)).encode())
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d, "a.md"), Path(d, "b.md")
            for out in (a, b):
                self.assertEqual(run_cli("build", "--events", str(FIX / "session.jsonl"), "--out", str(out))[0], 0)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            self.assertNotIn(b"\r", a.read_bytes())

    def test_docs_sample_is_the_generated_session_ledger(self):
        sample = (FIX / "session.expected.md").read_text(encoding="utf-8").rstrip("\n")
        self.assertIn(sample, DOC.read_text(encoding="utf-8"))


class RealOrchestratorStream(unittest.TestCase):
    def test_events_written_by_the_orchestrator_rehearsal_build_a_ledger(self):
        from darkfactory import orchestrate
        fx = Path(__file__).parent / "fixtures" / "orchestrate"
        with tempfile.TemporaryDirectory() as d:
            events = Path(d, "events.jsonl")
            with contextlib.redirect_stdout(io.StringIO()):
                code = orchestrate.main(["99", "--snapshot", str(fx / "five-issues.json"), "--executor", "fake",
                                         "--plan", str(fx / "plan.json"), "--events", str(events)])
            self.assertEqual(code, 0)
            led = build_ledger(events.read_bytes())
            self.assertEqual((led.project, len(led.issues), led.subagents_started), (99, 5, 5))
            self.assertEqual(led.outcome_counts(), {"In Review": 5})
            self.assertEqual(led.unknown, [])
            self.assertEqual(led.warnings, [])


class Fields(unittest.TestCase):
    def test_nothing_is_guessed_when_the_executor_reports_nothing(self):
        led = build_ledger(lines(ev("run_start"), ev("dispatch", issue=D2, attempt=1),
                                 ev("executor_finished", issue=D2, attempt=1, ok=True, exit_code=0, details={}, output_tail="done"),
                                 ev("issue_finished", issue=D2, attempt=1, outcome="review", detail=""),
                                 ev("run_end")))
        self.assertEqual(led.cost(), (None, 0, 1))
        self.assertEqual(led.tokens(), (None, 0, 1))
        self.assertEqual(led.subagent_seconds(), (None, 0, 1))
        text = render_markdown(led)
        self.assertIn("| GuicedEE/DarkFactory#2 | In Review | 1 | 0 | unavailable | unavailable | unavailable | none reported |", text)

    def test_cost_and_usage_come_from_executor_details_and_partial_is_labelled(self):
        raw = lines(ev("run_start"),
                    ev("dispatch", issue=D2, attempt=1), ev("dispatch", issue=D2, attempt=2),
                    ev("executor_finished", issue=D2, attempt=1, ok=True, elapsed_s=10.0,
                       details={"total_cost_usd": 0.5, "usage": {"input_tokens": 100, "output_tokens": 20}}),
                    ev("executor_finished", issue=D2, attempt=2, ok=True, elapsed_s=5.0, details={}),
                    ev("issue_finished", issue=D2, attempt=2, outcome="review"), ev("run_end"))
        led = build_ledger(raw)
        self.assertEqual(led.cost(), (0.5, 1, 2))
        self.assertEqual(led.tokens()[0], {"input_tokens": 100, "output_tokens": 20})
        text = render_markdown(led)
        self.assertIn("$0.5000 (partial: 1 of 2 attempts report it)", text)
        self.assertIn("in 100 / out 20 (partial: 1 of 2 attempts report it)", text)
        self.assertIn("cost $0.5000 partial", summary_line(led))

    def test_commits_are_taken_from_the_output_tail_minus_the_base_revision(self):
        base = "0123456789abcdef0123456789abcdef01234567"
        raw = lines(ev("run_start"), ev("dispatch", issue=D2, attempt=1, base_sha=base),
                    ev("executor_finished", issue=D2, attempt=1, ok=True,
                       details={}, output_tail=f"based on {base}; pushed 3f9c2ab and 3f9c2ab0d1e2 then 4d5e6f7a, tests 1234567 passed, deadbeef"),
                    ev("issue_finished", issue=D2, attempt=1, outcome="review"), ev("run_end"))
        # 1234567 (digits only) and deadbeef (letters only) are not revisions; the short 3f9c2ab folds into its long form
        self.assertEqual(build_ledger(raw).issues[D2].commits, ["3f9c2ab0d1e2", "4d5e6f7a"])

    def test_explicit_commit_lists_are_used_when_an_executor_provides_them(self):
        raw = lines(ev("run_start"), ev("dispatch", issue=D2, attempt=1),
                    ev("executor_finished", issue=D2, attempt=1, ok=True, details={"commits": ["abc1234", "not-a-sha"]}),
                    ev("issue_finished", issue=D2, attempt=1, outcome="review"), ev("run_end"))
        self.assertEqual(build_ledger(raw).issues[D2].commits, ["abc1234"])

    def test_outcomes_blocked_failed_held_interrupted_done(self):
        raw = lines(ev("run_start"),
                    ev("dispatch", issue="o/r#1", attempt=1), ev("issue_finished", issue="o/r#1", attempt=1, outcome="blocked"),
                    ev("dispatch", issue="o/r#2", attempt=1), ev("issue_finished", issue="o/r#2", attempt=1, outcome="failed"),
                    ev("held", issue="o/r#3", reasons=["no scenario"]),
                    ev("dispatch", issue="o/r#4", attempt=1),                       # never finished
                    ev("interrupted", issue="o/r#5", attempt=1),
                    ev("dispatch", issue="o/r#6", attempt=1), ev("issue_finished", issue="o/r#6", attempt=1, outcome="done"),
                    ev("dispatch", issue="o/r#7", attempt=1), ev("issue_finished", issue="o/r#7", attempt=1, outcome="weird"))
        led = build_ledger(raw)
        self.assertEqual({k.split("#")[1]: r.state for k, r in led.issues.items()},
                         {"1": "Blocked", "2": "failed", "3": "held", "4": "interrupted", "5": "interrupted", "6": "Done", "7": "weird"})
        self.assertTrue(any("no run_end" in w for w in led.warnings))
        self.assertIn("1 held", summary_line(led))

    def test_an_issue_only_named_by_unknown_events_is_not_given_an_outcome(self):
        led = build_ledger(one_issue() + lines(ev("budget_warning", issue="o/r#9"), ev("repair_attempt", issue="o/r#9")))
        self.assertEqual(list(led.issues), [D2])
        self.assertEqual((led.repair_attempts, len(led.unknown)), (1, 2))      # still counted and preserved

    def test_a_hold_repeated_in_the_later_run_and_resolved_there_is_not_an_intervention(self):
        raw = lines(ev("run_start"), ev("held", issue=D2, reasons=["x"]), ev("run_end"),
                    ev("run_start", "2026-12-10T09:00:00Z"), ev("held", "2026-12-10T09:00:01Z", issue=D2, reasons=["x"]),
                    ev("dispatch", "2026-12-10T09:00:02Z", issue=D2, attempt=1), ev("run_end", "2026-12-10T09:01:00Z"))
        self.assertEqual(build_ledger(raw).intervention_counts(), (0, 0))

    def test_held_then_dispatched_in_the_same_run_ends_with_its_real_outcome(self):
        led = build_ledger(lines(ev("run_start"), ev("held", issue=D2, reasons=["x"]), ev("dispatch", issue=D2, attempt=1),
                                 ev("issue_finished", issue=D2, attempt=1, outcome="review"), ev("run_end")))
        self.assertEqual(led.issues[D2].state, "In Review")
        self.assertEqual(led.intervention_counts(), (0, 0))

    def test_elapsed_time_is_per_issue_and_in_total(self):
        led = build_ledger(one_issue())
        self.assertEqual(led.wall_seconds, 60)
        self.assertEqual(led.subagent_seconds(), (60.0, 1, 1))
        self.assertIn("| GuicedEE/DarkFactory#2 | In Review | 1 | 0 | 1m 00s |", render_markdown(led))

    def test_permission_denials_are_reported_not_counted_as_interventions(self):
        led = build_ledger(one_issue(executor={"details": {"permission_denials": [{"tool_name": "Bash"}]}}))
        self.assertIn("1 permission denial", render_markdown(led))
        self.assertEqual(led.intervention_counts(), (0, 0))

    def test_durations(self):
        self.assertEqual([L.fmt_duration(x) for x in (None, 0, 59.4, 60, 2471.2, 3723)],
                         ["unavailable", "0s", "59s", "1m 00s", "41m 11s", "1h 02m 03s"])


class Interventions(unittest.TestCase):
    def test_resume_interrupted_is_a_routine_intervention(self):
        led = build_ledger(lines(ev("run_start", resume_interrupted=True), ev("dispatch", issue=D2, attempt=2, resume=True),
                                 ev("issue_finished", issue=D2, attempt=2, outcome="review"), ev("run_end")))
        self.assertEqual(led.intervention_counts(), (1, 0))
        self.assertEqual(led.counted[0].code, "resume-interrupted")
        self.assertTrue(summary_line(led).startswith("interventions: 1 routine / 0 protected"))

    def test_foreign_in_progress_counts_once_per_run_not_once_per_pass(self):
        led = build_ledger(lines(ev("run_start"), ev("foreign_in_progress", issue=D3), ev("foreign_in_progress", issue=D3, **{"pass": 2}),
                                 ev("run_end")))
        self.assertEqual(led.intervention_counts(), (1, 0))

    def test_returned_to_ready_after_blocked_is_detected(self):
        raw = lines(ev("run_start"), ev("dispatch", issue=S10, attempt=1), ev("issue_finished", issue=S10, attempt=1, outcome="blocked"),
                    ev("run_end"), ev("run_start", "2026-12-10T09:00:00Z"), ev("dispatch", "2026-12-10T09:00:01Z", issue=S10, attempt=2),
                    ev("issue_finished", "2026-12-10T09:05:00Z", issue=S10, attempt=2, outcome="review"), ev("run_end", "2026-12-10T09:05:01Z"))
        led = build_ledger(raw)
        self.assertEqual(led.intervention_counts(), (1, 0))
        self.assertEqual(led.counted[0].code, "returned-to-ready")

    def test_held_issue_resolved_between_runs_is_detected_but_not_within_a_run(self):
        raw = lines(ev("run_start"), ev("held", issue=D2, reasons=["no scenario"]), ev("run_end"),
                    ev("run_start", "2026-12-10T09:00:00Z"), ev("dispatch", "2026-12-10T09:00:01Z", issue=D2, attempt=1),
                    ev("issue_finished", "2026-12-10T09:01:00Z", issue=D2, attempt=1, outcome="review"), ev("run_end", "2026-12-10T09:01:01Z"))
        led = build_ledger(raw)
        self.assertEqual([i.code for i in led.counted], ["held-resolved"])

    def test_recorded_intervention_covers_the_detected_one_for_the_same_issue(self):
        base = lines(ev("run_start"), ev("dispatch", issue=S10, attempt=1), ev("issue_finished", issue=S10, attempt=1, outcome="blocked"),
                     ev("run_end"), ev("run_start", "2026-12-10T09:00:00Z"), ev("dispatch", "2026-12-10T09:00:01Z", issue=S10, attempt=2))
        self.assertEqual(build_ledger(base).intervention_counts(), (1, 0))
        rec = base + ev("intervention", "2026-12-10T08:30:00Z", kind="protected-action", reason="published by hand", issue=S10) + "\n"
        led = build_ledger(rec)
        self.assertEqual(led.intervention_counts(), (0, 1))                  # one human act, counted once, as protected
        self.assertEqual(len(led.interventions), 2)
        self.assertIn("covered by the record on line", render_markdown(led))

    def test_recorded_interventions_are_counted_by_kind_in_time_order(self):
        raw = one_issue() + ev("intervention", "2026-12-10T08:50:00Z", kind="routine", reason="later") + "\n" \
            + ev("intervention", "2026-12-10T08:10:00Z", kind="protected-action", reason="earlier") + "\n"
        led = build_ledger(raw)
        self.assertEqual(led.intervention_counts(), (1, 1))
        self.assertEqual([i.reason for i in led.counted], ["earlier", "later"])

    def test_unknown_kind_is_counted_as_routine_and_flagged(self):
        led = build_ledger(one_issue() + ev("intervention", kind="surprise", reason="x") + "\n")
        self.assertEqual(led.intervention_counts(), (1, 0))
        self.assertTrue(any("surprise" in w for w in led.warnings))

    def test_a_clean_run_has_zero(self):
        led = build_ledger(one_issue())
        self.assertEqual(led.intervention_counts(), (0, 0))
        self.assertIn("None: 0 routine / 0 protected-action.", render_markdown(led))


class RunnerRecording(unittest.TestCase):
    """DarkFactory#14: the runner kind, labels, OS and architecture of each dispatch, only when the events carry them."""

    RUNNER = {"runner": "self-hosted", "runner_labels": ["self-hosted", "linux", "x64"], "runner_os": "Linux", "runner_arch": "X64"}

    def two_runners(self):
        return lines(ev("run_start"),
                     ev("dispatch", issue=D2, attempt=1, base_sha=SHA, **self.RUNNER),
                     ev("issue_finished", issue=D2, attempt=1, outcome="blocked"),
                     ev("dispatch", issue=D2, attempt=2, base_sha=SHA, runner="github-hosted", runner_labels=["ubuntu-latest"],
                        runner_os="Linux", runner_arch="X64"),
                     ev("issue_finished", issue=D2, attempt=2, outcome="review"),
                     ev("dispatch", issue=D3, attempt=1, base_sha=SHA),
                     ev("issue_finished", issue=D3, attempt=1, outcome="review"),
                     ev("run_end", "2026-12-10T08:05:00Z"))

    def test_each_attempt_records_where_it_ran(self):
        led = build_ledger(self.two_runners())
        a1, a2 = led.issues[D2].attempts
        self.assertEqual((a1.runner, a1.runner_labels, a1.runner_os, a1.runner_arch), ("self-hosted", ["self-hosted", "linux", "x64"], "Linux", "X64"))
        self.assertEqual(a1.runner_label, "self-hosted [self-hosted, linux, x64] Linux/X64")
        self.assertEqual(a2.runner_label, "github-hosted [ubuntu-latest] Linux/X64")
        self.assertEqual(led.issues[D2].runners, ["self-hosted [self-hosted, linux, x64] Linux/X64", "github-hosted [ubuntu-latest] Linux/X64"])

    def test_the_issue_table_gains_a_runner_column_only_when_a_dispatch_named_one(self):
        text = render_markdown(build_ledger(self.two_runners()))
        self.assertIn("| Issue | Outcome | Runner | Subagents |", text)
        row = next(l for l in text.splitlines() if l.startswith(f"| {D2} "))
        self.assertIn("`self-hosted [self-hosted, linux, x64] Linux/X64`; `github-hosted [ubuntu-latest] Linux/X64`", row)
        self.assertIn(f"| {D3} | In Review | - |", text)          # an older event: shown as unknown, not guessed
        plain = render_markdown(build_ledger(one_issue()))
        self.assertNotIn("Runner", plain)

    def test_older_events_without_runner_fields_still_build_and_render_unchanged(self):
        led = build_ledger(one_issue())
        a = led.issues[D2].attempts[0]
        self.assertEqual((a.runner, a.runner_labels, a.runner_label, led.issues[D2].runners), (None, [], None, []))
        self.assertEqual(led.warnings, [])

    def test_labels_may_be_a_comma_list_and_bad_values_are_ignored(self):
        led = build_ledger(lines(ev("run_start"), ev("dispatch", issue=D2, attempt=1, runner="self-hosted", runner_labels="a,b"),
                                 ev("dispatch", issue=D3, attempt=1, runner="self-hosted", runner_labels=[1, "x"], runner_os=7),
                                 ev("run_end")))
        self.assertEqual(led.issues[D2].attempts[0].runner_labels, ["a", "b"])
        self.assertEqual(led.issues[D3].attempts[0].runner_label, "self-hosted [x]")

    def test_runner_and_routing_columns_together(self):
        route = {"provider": "claude", "model": "sonnet", "rule": "default:implementer"}
        text = render_markdown(build_ledger(lines(ev("run_start"), ev("dispatch", issue=D2, attempt=1, **route, **self.RUNNER),
                                                  ev("issue_finished", issue=D2, attempt=1, outcome="review"), ev("run_end"))))
        self.assertIn("| Issue | Outcome | Provider / model | Runner | Subagents |", text)
        row = next(l for l in text.splitlines() if l.startswith(f"| {D2} "))
        self.assertLess(row.index("implementer claude/sonnet"), row.index("`self-hosted"))


class UnknownAndMalformed(unittest.TestCase):
    def test_unknown_event_types_are_preserved_and_counted(self):
        raw = one_issue() + lines(ev("budget_warning", issue=D2, spent=1), ev("budget_warning", spent=2), ev("future_thing", payload={"a": [1, 2]}))
        led = build_ledger(raw)
        self.assertEqual({k: v for k, v in led.event_counts.items() if k not in L.KNOWN_EVENTS},
                         {"budget_warning": 2, "future_thing": 1})
        self.assertEqual(len(led.unknown), 3)
        text = render_markdown(led)
        self.assertIn('"payload": {"a": [1, 2]}', text)
        self.assertIn("| budget_warning | 2 | no (preserved below) |", text)
        self.assertEqual(led.issues[D2].state, "In Review")                  # unknown events do not disturb the known ones

    def test_repair_start_and_attempt_pair_counts_one_attempt(self):
        raw = one_issue() + lines(ev("repair_start", issue=D2, attempt=1), ev("repair_attempt", issue=D2, attempt=1, result="failed"),
                                  ev("repair_escalated", issue=D2, attempts=1))
        led = build_ledger(raw)
        self.assertEqual((led.repair_attempts, led.issues[D2].repairs), (1, 1))

    def test_repair_events_count_as_repair_attempts_and_are_still_preserved(self):
        raw = one_issue() + lines(ev("repair_attempt", issue=D2, attempt=1), ev("repair_attempt", issue=D2, attempt=2),
                                  ev("repair_finished", issue=D2, attempt=2, ok=True))
        led = build_ledger(raw)
        self.assertEqual((led.repair_attempts, led.issues[D2].repairs), (2, 2))
        self.assertEqual(len(led.unknown), 3)
        text = render_markdown(led)
        self.assertIn("| Attempts in total (subagents plus repairs) | 3 |", text)
        self.assertIn("2 repair attempts", summary_line(led))

    def test_malformed_lines_are_reported_with_line_numbers_not_dropped(self):
        raw = (ev("run_start") + "\n" + "this is not json\n" + "[1, 2]\n" + '{"no_event": true}\n' + '{"event": 5}\n' + "\n"
               + ev("dispatch", issue=D2, attempt=1) + "\n").encode() + b"\xff\xfe broken\n" + b'{"event": "run_end", "ts": \n'
        led = build_ledger(raw)
        self.assertEqual([m.line for m in led.malformed], [2, 3, 4, 5, 8, 9])
        self.assertEqual(len(led.issues), 1)                                 # the good lines still count
        text = render_markdown(led)
        self.assertIn("**6 malformed lines**", text)
        self.assertIn("| 2 | not JSON", text)
        self.assertIn("not valid UTF-8", text)
        self.assertIn("6 malformed lines", summary_line(led))

    def test_events_without_a_readable_timestamp_are_warned_about(self):
        led = build_ledger(lines(json.dumps({"event": "run_start"}), json.dumps({"event": "run_end", "ts": "yesterday"})))
        self.assertEqual(len([w for w in led.warnings if "no readable ts" in w]), 2)
        self.assertIsNone(led.wall_seconds)
        self.assertIn("unavailable", summary_line(led))

    def test_pipes_and_newlines_do_not_break_the_tables(self):
        raw = one_issue() + ev("intervention", kind="routine", reason="a | b\nc") + "\n"
        self.assertIn("| a \\| b c |", render_markdown(build_ledger(raw)))

    def test_byte_order_mark_and_crlf_are_tolerated(self):
        led = build_ledger(b"\xef\xbb\xbf" + one_issue().replace("\n", "\r\n").encode())
        self.assertEqual((len(led.issues), led.malformed), (1, []))


class Cli(unittest.TestCase):
    def test_build_writes_the_file_and_prints_one_line(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "x", "ledger.md")
            code, so, se = run_cli("build", "--events", str(FIX / "session.jsonl"), "--out", str(out))
            self.assertEqual(code, 0)
            self.assertEqual(len(so.strip().splitlines()), 1)
            self.assertTrue(so.startswith("interventions: 1 routine / 1 protected"))
            self.assertEqual(out.read_text(encoding="utf-8"), (FIX / "session.expected.md").read_text(encoding="utf-8"))
            self.assertIn("not committed", se)

    def test_default_path_is_docs_runs_date_project(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, _ = run_cli("build", "--events", str(FIX / "session.jsonl"), cwd=d)
            self.assertEqual(code, 0)
            self.assertTrue(Path(d, "docs", "runs", "2026-12-10-13.md").is_file())

    def test_project_option_overrides_the_events(self):
        code, so, _ = run_cli("build", "--events", str(FIX / "rehearsal.jsonl"), "--project", "7", "--print-only")
        self.assertIn("run 7:", so)

    def test_print_only_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            code, so, _ = run_cli("build", "--events", str(FIX / "session.jsonl"), "--print-only", cwd=d)
            self.assertEqual(code, 0)
            self.assertEqual(os.listdir(d), [])
            first, blank, heading = so.splitlines()[:3]
            self.assertTrue(first.startswith("interventions:"))
            self.assertEqual((blank, heading), ("", "# Run ledger: project 13"))

    def test_missing_or_empty_events_file_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_cli("build", "--events", str(Path(d, "nope.jsonl")), "--print-only")[0], 2)
            empty = Path(d, "empty.jsonl")
            empty.write_text("not json\n", encoding="utf-8")
            code, _, se = run_cli("build", "--events", str(empty), "--print-only")
            self.assertEqual(code, 2)
            self.assertIn("no events", se)
            self.assertIn("line 1", se)

    def test_malformed_lines_warn_on_stderr_and_fail_only_with_strict(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "e.jsonl")
            f.write_text(one_issue() + "garbage\n", encoding="utf-8")
            code, so, se = run_cli("build", "--events", str(f), "--print-only")
            self.assertEqual(code, 0)
            self.assertIn("line 6: not JSON", se)
            self.assertEqual(run_cli("build", "--events", str(f), "--print-only", "--strict")[0], 1)

    def test_intervene_appends_a_well_formed_event_that_is_counted(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "e.jsonl")
            f.write_text(one_issue().rstrip("\n"), encoding="utf-8")           # no trailing newline: must not glue lines
            code, so, _ = run_cli("intervene", "Approved the\nrelease by hand", "--events", str(f), "--kind", "protected-action",
                                  "--issue", D2, "--project", "13", "--at", "2026-12-10T08:30:00Z")
            self.assertEqual(code, 0)
            last = json.loads(f.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(last, {"event": "intervention", "ts": "2026-12-10T08:30:00Z", "project": 13, "kind": "protected-action",
                                    "reason": "Approved the release by hand", "issue": D2, "source": "ledger-cli"})
            led = build_ledger(f.read_bytes())
            self.assertEqual((led.intervention_counts(), led.malformed), ((0, 1), []))
            code, so, _ = run_cli("build", "--events", str(f), "--print-only")
            self.assertTrue(so.startswith("interventions: 0 routine / 1 protected"))

    def test_intervene_defaults_to_routine_and_the_current_time(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "new.jsonl")                                            # an intervention before any run is fine
            self.assertEqual(run_cli("intervene", "fixed the plan file", "--events", str(f))[0], 0)
            e = json.loads(f.read_text(encoding="utf-8"))
            self.assertEqual((e["kind"], e["source"]), ("routine", "ledger-cli"))
            self.assertIsNotNone(L._parse_ts(e["ts"]))
            self.assertEqual(build_ledger(f.read_bytes()).intervention_counts(), (1, 0))

    def test_intervene_rejects_bad_input_without_touching_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "e.jsonl")
            for args in (["   "], ["why", "--issue", "not-a-key"], ["why", "--at", "yesterday"]):
                self.assertEqual(run_cli("intervene", *args, "--events", str(f))[0], 2, args)
            self.assertFalse(f.exists())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                L.main(["intervene", "why", "--events", str(f), "--kind", "other"])

    def test_the_ledger_never_commits_or_pushes(self):
        src = (Path(L.__file__)).read_text(encoding="utf-8")
        for word in ("subprocess", "os.system", "import git"):
            self.assertNotIn(word, src)


class RoutingColumns(unittest.TestCase):
    """DarkFactory#12: provider and model per issue, appearing only when the run used --routing."""

    def routed(self):
        route = {"provider": "codex", "model": "gpt-6.2-sol", "effort": "medium", "rule": "default:implementer"}
        return lines(
            ev("run_start", resume_interrupted=False),
            ev("route", issue=D2, role="scenario_author", attempt=1, rule="default:scenario_author", provider="claude", model="opus",
               effort="medium", profile="delivery", budget={"minutes": 60}, skipped=[]),
            ev("scenario_author_start", issue=D2, attempt=1, provider="claude", model="opus", effort="medium", rule="default:scenario_author"),
            ev("scenario_author_done", issue=D2, attempt=1, outcome="scenario", elapsed_s=20.0),
            ev("route", issue=D2, role="implementer", attempt=1, rule="default:implementer", profile="delivery", budget={"minutes": 90},
               skipped=[{"provider": "codex", "model": "gpt-6.2-sol", "reason": "not-logged-in"}], provider="claude", model="sonnet", effort="medium"),
            ev("dispatch", issue=D2, attempt=1, base_sha=SHA, **route),
            ev("executor_finished", issue=D2, attempt=1, ok=True, exit_code=0, elapsed_s=90.0, details={"total_cost_usd": 0.5},
               output_tail="", **route),
            ev("issue_finished", issue=D2, attempt=1, outcome="review", detail="", elapsed_s=90.0),
            ev("repair_attempt", issue=D2, attempt=1, ordinal=1, limit=2, result="fixed", elapsed_s=30.0, provider="claude", model="opus",
               effort="high", rule="diagnoser-escalate"),
            ev("route_held", issue=D3, role="implementer", attempt=1, rule="default:implementer",
               skipped=[{"provider": "codex", "model": "gpt-6.2-sol", "reason": "cli-missing"}], reason="no provider is available"),
            ev("held", issue=D3, reasons=["no provider is available"]),
            ev("run_end", "2026-12-10T08:05:00Z"))

    def test_the_provider_and_model_of_every_routed_run_are_shown_per_issue(self):
        text = render_markdown(build_ledger(self.routed()))
        self.assertIn("| Issue | Outcome | Provider / model | Subagents |", text)
        row = next(l for l in text.splitlines() if l.startswith(f"| {D2} "))
        for part in ("implementer codex/gpt-6.2-sol (medium)", "diagnoser claude/opus (high)", "scenario_author claude/opus (medium)"):
            self.assertIn(part, row)
        self.assertIn(f"| {D3} | held | - |", text)

    def test_the_routing_table_aggregates_by_role_provider_and_model(self):
        text = render_markdown(build_ledger(self.routed()))
        self.assertIn("## Routing", text)
        self.assertIn("| implementer | codex | gpt-6.2-sol | 1 | 1 | 0 | 0 | 0 | 1m 30s | $0.5000 |", text)
        self.assertIn("| diagnoser | claude | opus | 1 | 0 | 1 | 0 | 0 | 30s | unavailable |", text)
        self.assertIn("| scenario_author | claude | opus | 1 | 0 | 0 | 0 | 0 | 20s | unavailable |", text)

    def test_skipped_candidates_and_holds_are_listed_and_the_events_are_known(self):
        led = build_ledger(self.routed())
        text = render_markdown(led)
        self.assertIn(f"- {D2} routing: implementer attempt 1 routed to claude/sonnet by default:implementer; skipped: codex/gpt-6.2-sol not-logged-in", text)
        self.assertIn(f"- {D3} routing: implementer attempt 1 held by routing: no provider is available", text)
        self.assertIn("route_held", L.KNOWN_EVENTS)
        self.assertEqual(sorted(e["event"] for _, e in led.unknown), ["repair_attempt", "scenario_author_done", "scenario_author_start"])
        self.assertEqual(led.repair_attempts, 1)

    def test_a_run_without_routing_has_no_routing_column_or_table(self):
        text = render_markdown(build_ledger(one_issue()))
        self.assertNotIn("Provider / model", text)
        self.assertNotIn("## Routing", text)


if __name__ == "__main__":
    unittest.main()
