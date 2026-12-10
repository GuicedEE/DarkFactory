import contextlib
import io
import json
import unittest
from pathlib import Path

from darkfactory import queue as q
from darkfactory.queue import QueueError, build_queue
from darkfactory.snapshot import Item, Snapshot

FIX = Path(__file__).parent / "fixtures" / "queue"


def load(name: str) -> Snapshot:
    return Snapshot.from_json((FIX / f"{name}.json").read_text(encoding="utf-8"))


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = q.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def slice_of(queue):
    return {e.key: e.slice for e in queue.entries}


def item(n, status="Backlog", by=(), repo="o/r", **kw):
    return Item(repo, n, f"item {n}", status=status, blocked_by=[b if isinstance(b, str) else f"o/r#{b}" for b in by],
                blocker_states={(b if isinstance(b, str) else f"o/r#{b}"): "OPEN" for b in by}, **kw)


class RecordedBoard10(unittest.TestCase):
    """Board 10 is fully Done, so it is checked with ignore_status. Recorded live on 2026-12-10."""

    @classmethod
    def setUpClass(cls):
        cls.snap = load("board10-live")
        cls.queue = build_queue(cls.snap, ignore_status=True)
        cls.slices = slice_of(cls.queue)
        cls.items = cls.snap.by_key()

    def test_default_mode_has_nothing_left_to_do_except_the_externally_blocked_item(self):
        default = build_queue(self.snap)
        self.assertEqual(default.slices, [])
        self.assertEqual([h["key"] for h in default.externally_blocked], ["GuicedEE/MicroProfile-TCK#10"])

    def test_every_issue_lands_after_all_its_blockers(self):
        self.assertEqual(len(self.slices), 14)
        for key, n in self.slices.items():
            for b in self.items[key].blocked_by:
                if b in self.slices:
                    self.assertLess(self.slices[b], n, f"{b} must precede {key}")

    def test_slice_is_exactly_one_past_the_latest_blocker(self):
        for key, n in self.slices.items():
            on_board = [self.slices[b] for b in self.items[key].blocked_by if b in self.slices]
            self.assertEqual(n, 1 + max(on_board, default=0), key)

    def test_slices_are_consistent_with_forecast_start_dates(self):
        by_slice: dict[int, list[str]] = {}
        for key, n in self.slices.items():
            by_slice.setdefault(n, []).append(self.items[key].forecast_start)
        self.assertEqual(sorted(by_slice), [1, 2, 3, 4])
        for n in (1, 2, 3):
            self.assertLessEqual(max(by_slice[n]), min(by_slice[n + 1]), f"slice {n} starts before slice {n + 1}")
        for key in self.slices:
            for b in self.items[key].blocked_by:
                if b in self.slices:
                    self.assertLessEqual(self.items[b].forecast_start, self.items[key].forecast_start)

    def test_known_shape(self):
        sizes = [len(s) for s in self.queue.slices]
        self.assertEqual(sizes, [11, 1, 1, 1])
        self.assertEqual(self.queue.slices[3][0].key, "GuicedEE/DevelopmentSuite#64")

    def test_open_blockers_outside_the_board_hold_the_item_back(self):
        self.assertEqual([h["key"] for h in self.queue.externally_blocked], ["GuicedEE/MicroProfile-TCK#10"])
        self.assertNotIn("GuicedEE/MicroProfile-TCK#10", self.slices)


class RecordedBoard13(unittest.TestCase):
    def test_slices_of_the_live_board(self):
        queue = build_queue(load("board13-live-bodies-stripped"))
        self.assertEqual([len(s) for s in queue.slices], [4, 2, 2, 1, 1])
        self.assertEqual({e.key for e in queue.slices[0]},
                         {"GuicedEE/DarkFactory#2", "GuicedEE/DarkFactory#3", "GuicedEE/DevelopmentSuite#290",
                          "GuicedEE/DevelopmentSuite#298"})
        self.assertNotIn("GuicedEE/DevelopmentSuite#286", slice_of(queue))   # closed and Done

    def test_ready_items_are_marked_and_dispatchable(self):
        snap = load("board13-live-bodies-stripped")
        ready = {"GuicedEE/DarkFactory#2", "GuicedEE/DarkFactory#3", "GuicedEE/DevelopmentSuite#290",
                 "GuicedEE/DevelopmentSuite#298"}
        for i in snap.items:
            if i.key in ready:
                i.status = "Ready"
        queue = build_queue(snap)
        self.assertEqual({e.key for e in queue.ready}, ready)
        self.assertEqual({e.key for e in queue.entries if e.dispatchable}, ready)
        self.assertEqual(queue.to_dict()["counts"]["ready"], 4)

    def test_ready_item_with_an_unfinished_blocker_is_not_dispatchable(self):
        snap = load("board13-live-bodies-stripped")
        for i in snap.items:
            if i.key == "GuicedEE/DarkFactory#4":
                i.status = "Ready"
        entry = {e.key: e for e in build_queue(snap).entries}["GuicedEE/DarkFactory#4"]
        self.assertTrue(entry.ready)
        self.assertFalse(entry.dispatchable)
        self.assertEqual(entry.slice, 2)


class Parked(unittest.TestCase):
    def test_closed_archived_no_action_and_done_never_appear(self):
        queue = build_queue(load("parked"))
        self.assertEqual(slice_of(queue), {"o/r#1": 1, "o/r#7": 1})   # 7's blockers are all finished or parked
        self.assertEqual(queue.externally_blocked, [])

    def test_ignore_status_keeps_closed_and_done_but_not_archived_or_no_action(self):
        queue = build_queue(load("parked"), ignore_status=True)
        self.assertEqual(set(slice_of(queue)), {"o/r#1", "o/r#2", "o/r#3", "o/r#7"})
        self.assertEqual(slice_of(queue)["o/r#7"], 2)


class Slicing(unittest.TestCase):
    def snap(self, *items):
        return Snapshot("o", 1, list(items))

    def test_diamond(self):
        queue = build_queue(self.snap(item(1), item(2, by=[1]), item(3, by=[1]), item(4, by=[2, 3]), item(5, by=[1, 4])))
        self.assertEqual(slice_of(queue), {"o/r#1": 1, "o/r#2": 2, "o/r#3": 2, "o/r#4": 3, "o/r#5": 4})

    def test_blocker_unfinished_only_when_not_done(self):
        queue = build_queue(self.snap(item(1, "Done", state="CLOSED"), item(2, by=[1])))
        self.assertEqual(slice_of(queue), {"o/r#2": 1})

    def test_order_within_slice_is_priority_then_forecast_start(self):
        queue = build_queue(self.snap(item(1, priority="P2", forecast_start="2026-12-01"),
                                      item(2, priority="P0", forecast_start="2026-12-09"),
                                      item(3, priority="P0", forecast_start="2026-12-02"),
                                      item(4)))
        self.assertEqual([e.number for e in queue.slices[0]], [3, 2, 1, 4])

    def test_serialize_repos_splits_same_repository(self):
        snap = self.snap(item(1), item(2), item(3, repo="o/other"), item(4, repo="o/other", by=["o/other#3"]), item(5, by=[2]))
        self.assertEqual(slice_of(build_queue(snap)),
                         {"o/r#1": 1, "o/r#2": 1, "o/other#3": 1, "o/other#4": 2, "o/r#5": 2})
        serial = build_queue(snap, serialize_repos=True)
        slices = slice_of(serial)
        self.assertEqual(slices["o/r#1"], 1)
        self.assertEqual(slices["o/r#2"], 2)
        self.assertEqual(slices["o/other#3"], 1)
        self.assertEqual(slices["o/r#5"], 3)           # pushed behind its blocker, which moved
        for s in serial.slices:
            repos = [e.repo for e in s]
            self.assertEqual(len(repos), len(set(repos)))

    def test_closed_off_board_blocker_is_satisfied_and_open_one_holds_back_transitively(self):
        a = item(1, by=["x/y#1"])
        a.blocker_states["x/y#1"] = "CLOSED"
        b = item(2, by=["x/y#2"])           # open, off board
        c = item(3, by=[2])
        queue = build_queue(self.snap(a, b, c, item(4)))
        self.assertEqual(slice_of(queue), {"o/r#1": 1, "o/r#4": 1})
        self.assertEqual([h["key"] for h in queue.externally_blocked], ["o/r#2", "o/r#3"])


class Aborts(unittest.TestCase):
    def test_dependency_cycle(self):
        with self.assertRaisesRegex(QueueError, r"cycle: o/r#1 -> o/r#3 -> o/r#2 -> o/r#1"):
            build_queue(load("cycle"))

    def test_self_blocking_issue_is_a_cycle(self):
        with self.assertRaisesRegex(QueueError, "cycle: o/r#1 -> o/r#1"):
            build_queue(load("self-cycle"))

    def test_cycle_among_done_items_is_ignored_but_not_with_ignore_status(self):
        snap = load("cycle")
        for i in snap.items:
            i.status, i.state = "Done", "CLOSED"
        self.assertEqual(build_queue(snap).slices, [])
        with self.assertRaises(QueueError):
            build_queue(snap, ignore_status=True)

    def test_incomplete_snapshot(self):
        with self.assertRaisesRegex(QueueError, "incomplete"):
            build_queue(load("incomplete"))

    def test_inaccessible_or_missing_blocker(self):
        with self.assertRaisesRegex(QueueError, "secret/hidden#9"):
            build_queue(load("inaccessible-blocker"))

    def test_duplicate_items(self):
        with self.assertRaises(QueueError):
            build_queue(Snapshot("o", 1, [item(1), item(1)]))


class Cli(unittest.TestCase):
    def test_json_output(self):
        code, out, err = run_cli("10", "--snapshot", str(FIX / "board10-live.json"), "--ignore-status", "--json")
        self.assertEqual((code, err), (0, ""))
        d = json.loads(out)
        self.assertEqual([len(s["items"]) for s in d["slices"]], [11, 1, 1, 1])
        self.assertEqual(d["counts"]["externally_blocked"], 1)
        self.assertEqual(d["slices"][3]["items"][0]["key"], "GuicedEE/DevelopmentSuite#64")

    def test_table_output(self):
        code, out, _ = run_cli("13", "--snapshot", str(FIX / "board13-live-bodies-stripped.json"))
        self.assertEqual(code, 0)
        self.assertIn("SLICE", out)
        self.assertIn("GuicedEE/DarkFactory#2", out)
        self.assertIn("10 queued in 5 slice(s)", out)

    def test_serialize_repos_flag(self):
        code, out, _ = run_cli("13", "--snapshot", str(FIX / "board13-live-bodies-stripped.json"),
                               "--serialize-repos", "--json")
        self.assertEqual(code, 0)
        for s in json.loads(out)["slices"]:
            repos = [i["repo"] for i in s["items"]]
            self.assertEqual(len(repos), len(set(repos)))

    def test_aborts_exit_nonzero_and_print_no_queue(self):
        for name in ("cycle", "self-cycle", "incomplete", "inaccessible-blocker"):
            for flags in ([], ["--json"], ["--ignore-status"]):
                code, out, err = run_cli("1", "--owner", "o", "--snapshot", str(FIX / f"{name}.json"), *flags)
                self.assertEqual((code, out), (2, ""), name)
                self.assertIn("no queue produced", err)

    def test_unreadable_or_mismatched_snapshot(self):
        self.assertEqual(run_cli("1", "--snapshot", str(FIX / "nope.json"))[0], 2)
        code, out, err = run_cli("5", "--owner", "o", "--snapshot", str(FIX / "cycle.json"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not o/5", err)

    def test_live_read_failure_aborts(self):
        from unittest import mock
        from darkfactory import board
        with mock.patch.object(board, "fetch_snapshot", side_effect=board.BoardReadError("page 2 failed")):
            code, out, err = run_cli("13")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("page 2 failed", err)


if __name__ == "__main__":
    unittest.main()
