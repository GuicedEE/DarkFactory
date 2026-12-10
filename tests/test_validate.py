import contextlib
import copy
import io
import json
import subprocess
import sys
import types
import unittest
from unittest import mock
from dataclasses import replace
from pathlib import Path

from darkfactory import validate as v
from darkfactory.snapshot import Item, Snapshot

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "validate"


def load(name: str) -> Snapshot:
    return Snapshot.from_json((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def rules(findings, severity=None):
    return sorted({f.rule for f in findings if severity is None or f.severity == severity})


def mutated(name: str, key: str, **changes) -> Snapshot:
    snap = load(name)
    snap.items = [replace(i, **changes) if i.key == key else i for i in snap.items]
    return snap


A = "GuicedEE/DarkFactory#101"
B = "GuicedEE/DarkFactory#102"
C = "GuicedEE/DarkFactory#104"   # standalone: no blockers, blocks nothing


class ValidFixtures(unittest.TestCase):
    def test_valid_board_has_no_findings(self):
        self.assertEqual(v.validate(load("valid")), [])

    def test_done_and_closed_items_are_skipped_unless_included(self):
        snap = load("valid")
        self.assertEqual(v.validate(snap), [])
        with_closed = v.validate(snap, include_closed=True)
        self.assertTrue(with_closed)
        self.assertEqual({f.item for f in with_closed}, {"GuicedEE/DarkFactory#103"})

    def test_archived_and_no_action_are_skipped(self):
        snap = mutated("valid", C, archived=True, estimate=None)
        self.assertEqual(v.validate(snap), [])
        snap = mutated("valid", C, status="No Action", estimate=None)
        self.assertEqual(v.validate(snap), [])
        snap = mutated("valid", C, state="CLOSED", estimate=None)
        self.assertEqual(v.validate(snap), [])

    def test_recorded_board_13_passes_with_zero_errors(self):
        snap = load("board13-2026-12-10")
        findings = v.validate(snap, "dark-factory")
        self.assertEqual(v.errors_of(findings), [])
        checked = [i for i in snap.items if v.is_active(i)]
        self.assertGreaterEqual(len(checked), 5)   # the recording has 8 active items


class NegativeFixtures(unittest.TestCase):
    """Each recorded negative fixture fails, for the stated rule and only that rule."""

    def check(self, name, rule, item, profile="dark-factory"):
        findings = v.validate(load(name), profile)
        self.assertEqual(rules(findings, "error"), [rule], findings)
        self.assertEqual({f.item for f in findings}, {item})
        with self.assertRaises(v.BoardInvalid) as ctx:
            v.ensure_valid(load(name), profile)
        self.assertEqual(rules(ctx.exception.errors), [rule])

    def test_missing_label(self):
        self.check("missing-label", "label-kind", B)

    def test_missing_estimate(self):
        self.check("missing-estimate", "estimate-missing", A)

    def test_weekend_date(self):
        self.check("weekend-date", "forecast-nonworkday", A)
        messages = [f.message for f in v.validate(load("weekend-date"))]
        self.assertTrue(all("Saturday" in m for m in messages))

    def test_holiday_date_16_december(self):
        self.check("holiday-date", "forecast-nonworkday", B)
        self.assertIn("Day of Reconciliation", v.validate(load("holiday-date"))[0].message)

    def test_forecast_starting_on_blocker_finish(self):
        self.check("blocker-order", "forecast-before-blocker", B)

    def test_incomplete_snapshot(self):
        self.check("incomplete", "snapshot-incomplete", v.BOARD_KEY)


class LabelRules(unittest.TestCase):
    def test_missing_project_label(self):
        f = v.validate(mutated("valid", C, labels=["factory-tooling", "kind: design"]))
        self.assertEqual(rules(f), ["label-project"])

    def test_category_label_exactly_one(self):
        none = v.validate(mutated("valid", C, labels=["dark-factory", "kind: design"]))
        self.assertEqual(rules(none), ["label-category"])
        two = v.validate(mutated("valid", C, labels=["dark-factory", "factory-docs", "factory-tooling", "kind: design"]))
        self.assertEqual(rules(two), ["label-category"])
        self.assertIn("found 2", two[0].message)

    def test_factory_paused_is_not_a_category_label(self):
        one = v.validate(mutated("valid", C, labels=["dark-factory", "factory-tooling", "factory-paused", "kind: design"]))
        self.assertEqual(rules(one), [])
        upper = v.validate(mutated("valid", C, labels=["dark-factory", "factory-tooling", "Factory-Paused", "kind: design"]))
        self.assertEqual(rules(upper), [])
        two = v.validate(mutated("valid", C, labels=["dark-factory", "factory-docs", "factory-tooling", "factory-paused", "kind: design"]))
        self.assertEqual(rules(two), ["label-category"])
        self.assertIn("found 2", two[0].message)
        only_paused = v.validate(mutated("valid", C, labels=["dark-factory", "factory-paused", "kind: design"]))
        self.assertEqual(rules(only_paused), ["label-category"])

    def test_kind_label_missing_is_error_and_duplicate_is_warning(self):
        missing = v.validate(mutated("valid", C, labels=["dark-factory", "factory-tooling"]))
        self.assertEqual([(f.rule, f.severity) for f in missing], [("label-kind", "error")])
        double = v.validate(mutated("valid", C, labels=["dark-factory", "factory-tooling", "kind: design", "kind: verification"]))
        self.assertEqual([(f.rule, f.severity) for f in double], [("label-kind", "warn")])
        v.ensure_valid(mutated("valid", C, labels=["dark-factory", "factory-tooling", "kind: design", "kind: verification"]))

    def test_generic_profile_drops_project_and_category_labels(self):
        snap = mutated("valid", C, labels=["guicedee-lifecycle", "kind: design"])
        self.assertEqual(rules(v.validate(snap, "dark-factory")), ["label-category", "label-project"])
        self.assertEqual(v.validate(snap, "generic"), [])

    def test_generic_profile_still_requires_kind(self):
        snap = mutated("valid", C, labels=["guicedee-lifecycle"])
        self.assertEqual(rules(v.validate(snap, "generic")), ["label-kind"])

    def test_unknown_profile(self):
        with self.assertRaises(ValueError):
            v.validate(load("valid"), "nope")

    def test_profile_object_accepted(self):
        self.assertEqual(v.validate(load("valid"), v.PROFILES["generic"]), [])


class FieldRules(unittest.TestCase):
    def assert_rule(self, rule, **changes):
        f = v.validate(mutated("valid", C, **changes))
        self.assertEqual(rules(f, "error"), [rule], f)

    def test_status(self):
        self.assert_rule("status-missing", status=None)
        self.assert_rule("status-unknown", status="Doing")

    def test_workstream(self):
        self.assert_rule("workstream-missing", workstream=None)

    def test_priority(self):
        self.assert_rule("priority-missing", priority=None)

    def test_estimate(self):
        self.assert_rule("estimate-missing", estimate=None)
        self.assert_rule("estimate-invalid", estimate=0)

    def test_repository(self):
        self.assert_rule("repository-missing", repo="")

    def test_forecast_missing(self):
        f = v.validate(mutated("valid", C, forecast_start=None, forecast_finish=None))
        self.assertEqual(rules(f), ["forecast-finish-missing", "forecast-start-missing"])

    def test_forecast_not_a_date(self):
        self.assert_rule("forecast-start-invalid", forecast_start="14 Dec")

    def test_acceptance_checkboxes(self):
        self.assert_rule("acceptance-checkboxes", body="## Outcome\n\nNo boxes here.\n")
        f = v.validate(mutated("valid", C, body="- [x] ticked counts\n"))
        self.assertEqual(f, [])
        self.assertFalse(v.has_acceptance_checkboxes("- [ ]\n- [] nope\n"))
        self.assertTrue(v.has_acceptance_checkboxes("1. [ ] numbered\n"))


class ForecastRules(unittest.TestCase):
    def test_finish_must_cover_estimate_in_working_days(self):
        # 3 days from Mon 14 Dec: 14, 15, 17 (16 Dec is a holiday). 16 Dec is not allowed as a date; 15 is too early.
        f = v.validate(mutated("valid", C, estimate=3, forecast_finish="2026-12-15"))
        self.assertEqual(rules(f), ["forecast-too-short"])
        ok = v.validate(mutated("valid", C, estimate=3, forecast_finish="2026-12-17"))
        self.assertEqual(ok, [])

    def test_finish_later_than_minimum_is_allowed(self):
        self.assertEqual(v.validate(mutated("valid", C, estimate=1, forecast_finish="2026-12-18")), [])

    def test_finish_before_start(self):
        f = v.validate(mutated("valid", C, forecast_start="2026-12-15", forecast_finish="2026-12-14"))
        self.assertIn("forecast-too-short", rules(f))

    def test_fractional_estimate_rounds_up(self):
        self.assertEqual(v.validate(mutated("valid", C, estimate=0.5)), [])
        f = v.validate(mutated("valid", C, estimate=1.5))
        self.assertEqual(rules(f), ["forecast-too-short"])

    def test_estimate_across_a_weekend(self):
        # Thu 17 Dec + 3 days = Thu, Fri, Mon 21
        snap = mutated("valid", C, estimate=3, forecast_start="2026-12-17", forecast_finish="2026-12-21")
        self.assertEqual([f for f in v.validate(snap) if f.item == C], [])
        short = mutated("valid", C, estimate=3, forecast_start="2026-12-17", forecast_finish="2026-12-18")
        self.assertEqual(rules(v.validate(short)), ["forecast-too-short"])

    def test_start_must_be_after_every_blocker_finish(self):
        # B starts the day after A finishes: fine. Starting on A's finish day or earlier: error.
        self.assertEqual(v.validate(load("valid")), [])
        for start in ("2026-12-14", "2026-12-11"):
            snap = mutated("valid", B, forecast_start=start, forecast_finish="2026-12-17")
            self.assertEqual(rules(v.validate(snap)), ["forecast-before-blocker"], start)

    def test_blocker_without_forecast_is_ignored(self):
        snap = mutated("valid", A, forecast_start=None, forecast_finish=None)
        self.assertNotIn("forecast-before-blocker", rules(v.validate(snap)))

    def test_blocker_outside_the_board_is_ignored(self):
        body = load("valid").by_key()[B].body.replace(
            "issues/101)\n", "issues/101)\n- [other](https://github.com/Other/Repo/issues/9)\n")
        snap = mutated("valid", B, blocked_by=[A, "Other/Repo#9"], body=body)
        self.assertEqual(v.validate(snap), [])


class BlockerRules(unittest.TestCase):
    def test_prerequisite_not_native(self):
        f = v.validate(mutated("valid", B, blocked_by=[], status="Ready"))
        self.assertEqual(rules(f, "error"), ["blockers-mismatch"])
        self.assertIn("not a native blocked-by link", f[0].message)

    def test_native_blocker_not_in_body(self):
        f = v.validate(mutated("valid", C, blocked_by=[B]))
        self.assertIn("blockers-mismatch", rules(f, "error"))

    def test_no_prerequisites_heading_skips_the_comparison(self):
        body = "## Acceptance\n\n- [ ] x\n"
        self.assertEqual(rules(v.validate(mutated("valid", B, body=body))), [])

    def test_none_section_means_no_blockers(self):
        self.assertEqual(v.prerequisite_links(load("valid").by_key()[A].body, "GuicedEE/DarkFactory"), set())

    def test_link_forms(self):
        body = ("## Prerequisites\n\n- [F01: x](https://github.com/GuicedEE/DevelopmentSuite/issues/286)\n"
                "- [DarkFactory #2](https://github.com/GuicedEE/DarkFactory/issues/2) - text\n"
                "- Other/Repo#5\n- #7\n- https://github.com/A/b/pull/9\n\n## Next\n\n- #99\n")
        self.assertEqual(v.prerequisite_links(body, "GuicedEE/DarkFactory"),
                         {"GuicedEE/DevelopmentSuite#286", "GuicedEE/DarkFactory#2", "Other/Repo#5",
                          "GuicedEE/DarkFactory#7", "A/b#9"})

    def test_link_text_numbers_are_not_refs(self):
        body = "## Dependencies\n\n- [BOM #10](https://github.com/GuicedEE/BOM/issues/10) - why\n"
        self.assertEqual(v.prerequisite_links(body, "X/y", ("dependencies",)), {"GuicedEE/BOM#10"})
        self.assertIsNone(v.prerequisite_links(body, "X/y"))

    def test_generic_reads_dependencies_heading(self):
        body = "## Dependencies\n\n- [BOM #10](https://github.com/GuicedEE/BOM/issues/10)\n\n## Acceptance\n\n- [ ] x\n"
        snap = mutated("valid", C, body=body, blocked_by=[])
        self.assertEqual(rules(v.validate(snap, "generic")), ["blockers-mismatch"])
        self.assertEqual(rules(v.validate(snap, "dark-factory")), [])

    def test_crlf_bodies(self):
        body = load("valid").by_key()[B].body.replace("\n", "\r\n")
        self.assertEqual(v.validate(mutated("valid", B, body=body)), [])


class StatusRules(unittest.TestCase):
    def test_blocked_without_open_blocker_warns(self):
        snap = mutated("valid", C, status="Blocked")
        f = v.validate(snap)
        self.assertEqual([(x.rule, x.severity) for x in f], [("status-blocked-unblocked", "warn")])
        v.ensure_valid(snap)   # a warning never refuses dispatch

    def test_blocked_by_closed_blocker_warns(self):
        snap = load("valid")
        snap.items = [replace(i, state="CLOSED") if i.key == A else i for i in snap.items]
        f = v.validate(snap)
        self.assertEqual(rules(f), ["status-blocked-unblocked"])

    def test_ready_with_open_blocker_warns(self):
        f = v.validate(mutated("valid", B, status="Ready"))
        self.assertEqual([(x.rule, x.severity) for x in f], [("status-ready-blocked", "warn")])

    def test_off_board_blocker_state_comes_from_blocker_states(self):
        body = load("valid").by_key()[A].body.replace("None. This issue can start immediately.",
                                                      "- [x](https://github.com/Other/Repo/issues/9)")
        closed = mutated("valid", A, status="Blocked", blocked_by=["Other/Repo#9"], body=body,
                         blocker_states={"Other/Repo#9": "CLOSED"})
        self.assertEqual(rules(v.validate(closed)), ["status-blocked-unblocked"])
        open_ = mutated("valid", A, status="Ready", blocked_by=["Other/Repo#9"], body=body,
                        blocker_states={"Other/Repo#9": "OPEN"})
        self.assertEqual(rules(v.validate(open_)), ["status-ready-blocked"])
        still_blocked = mutated("valid", A, status="Blocked", blocked_by=["Other/Repo#9"], body=body,
                                blocker_states={"Other/Repo#9": "OPEN"})
        self.assertEqual(v.validate(still_blocked), [])

    def test_blocked_with_unknown_blocker_is_not_flagged(self):
        body = load("valid").by_key()[A].body.replace("None. This issue can start immediately.",
                                                      "- [x](https://github.com/Other/Repo/issues/9)")
        snap = mutated("valid", C, status="Blocked", blocked_by=["Other/Repo#9"], body=body)
        self.assertEqual(v.validate(snap), [])


class EnsureValid(unittest.TestCase):
    def test_raises_on_invalid_snapshot_and_lists_findings(self):
        with self.assertRaises(v.BoardInvalid) as ctx:
            v.ensure_valid(mutated("valid", C, estimate=None, priority=None))
        self.assertEqual(rules(ctx.exception.errors), ["estimate-missing", "priority-missing"])
        self.assertIn("2 error(s)", str(ctx.exception))
        self.assertIn("estimate-missing", str(ctx.exception))

    def test_returns_warnings_when_only_warnings(self):
        findings = v.ensure_valid(mutated("valid", C, status="Blocked"))
        self.assertEqual(rules(findings), ["status-blocked-unblocked"])

    def test_passes_on_valid_snapshot(self):
        self.assertEqual(v.ensure_valid(load("valid")), [])

    def test_refuses_incomplete_snapshot(self):
        with self.assertRaises(v.BoardInvalid):
            v.ensure_valid(load("incomplete"))

    def test_empty_snapshot_is_valid(self):
        self.assertEqual(v.ensure_valid(Snapshot("GuicedEE", 13, [])), [])

    def test_include_closed_reaches_ensure_valid(self):
        v.ensure_valid(load("valid"))
        with self.assertRaises(v.BoardInvalid):
            v.ensure_valid(load("valid"), include_closed=True)


class Cli(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = v.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def snap(self, name):
        return str(FIXTURES / f"{name}.json")

    def test_pass_exit_zero(self):
        code, out, _ = self.run_main("13", "--snapshot", self.snap("valid"))
        self.assertEqual(code, 0)
        self.assertIn("PASS", out)

    def test_fail_exit_one_and_lists_item_and_rule(self):
        code, out, _ = self.run_main("13", "--snapshot", self.snap("missing-estimate"))
        self.assertEqual(code, 1)
        self.assertIn("GuicedEE/DarkFactory#101 [estimate-missing]", out)
        self.assertIn("FAIL", out)

    def test_project_is_optional_with_snapshot(self):
        self.assertEqual(self.run_main("--snapshot", self.snap("valid"))[0], 0)

    def test_json_output(self):
        code, out, _ = self.run_main("13", "--snapshot", self.snap("weekend-date"), "--json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["errors"], 2)
        self.assertEqual({f["rule"] for f in data["findings"]}, {"forecast-nonworkday"})
        self.assertEqual(set(data["findings"][0]), {"item", "rule", "severity", "message"})

    def test_profile_and_include_closed_flags(self):
        code, out, _ = self.run_main("13", "--snapshot", self.snap("valid"), "--include-closed", "--profile", "generic")
        self.assertEqual(code, 1)
        self.assertIn("#103", out)
        self.assertNotIn("label-project", out)

    def test_missing_snapshot_file_exit_two(self):
        code, _, err = self.run_main("13", "--snapshot", str(FIXTURES / "nope.json"))
        self.assertEqual(code, 2)
        self.assertIn("error", err)

    def test_no_project_and_no_snapshot_exit_two(self):
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("--snapshot", err)

    def test_live_without_board_module_gives_clear_error(self):
        with mock.patch.dict(sys.modules, {"darkfactory.board": None}):   # makes the lazy import raise ImportError
            code, _, err = self.run_main("13")
        self.assertEqual(code, 2)
        self.assertIn("fetch_snapshot", err)

    def test_live_board_is_read_through_fetch_snapshot(self):
        fake = types.ModuleType("darkfactory.board")
        calls = []
        fake.fetch_snapshot = lambda owner, project: calls.append((owner, project)) or load("valid")
        with mock.patch.dict(sys.modules, {"darkfactory.board": fake}):
            code, out, _ = self.run_main("13", "--owner", "SomeOrg")
        self.assertEqual((code, calls), (0, [("SomeOrg", 13)]))

    def test_python_dash_m_entry_point(self):
        proc = subprocess.run([sys.executable, "-m", "darkfactory.validate", "13", "--snapshot", self.snap("holiday-date")],
                              cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("Day of Reconciliation", proc.stdout)

    def test_validate_import_does_not_need_board_module(self):
        code = "import sys; sys.modules['darkfactory.board'] = None; import darkfactory.validate"
        proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
