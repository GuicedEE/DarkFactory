import json
import unittest
from unittest import mock

from darkfactory import board
from darkfactory.board import BoardReadError, fetch_snapshot


def sel(field, name):
    return {"__typename": "ProjectV2ItemFieldSingleSelectValue", "name": name, "field": {"name": field}}


def num(field, n):
    return {"__typename": "ProjectV2ItemFieldNumberValue", "number": n, "field": {"name": field}}


def date(field, d):
    return {"__typename": "ProjectV2ItemFieldDateValue", "date": d, "field": {"name": field}}


def conn(nodes, more=False, cursor=None, total=None):
    d = {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}
    if total is not None:
        d["totalCount"] = total
    return d


def blocker(repo, number, state="OPEN"):
    return {"number": number, "state": state, "repository": {"nameWithOwner": repo}}


def raw_item(number, repo="o/r", fields=None, labels=None, blockers=None, archived=False, content=None,
             blockers_total=None):
    blockers = blockers if blockers is not None else []
    return {
        "id": f"ITEM{number}", "isArchived": archived,
        "fieldValues": conn(fields if fields is not None else [{"__typename": "ProjectV2ItemFieldTextValue"}]),
        "content": content if content is not None else {
            "__typename": "Issue", "id": f"ISSUE{number}", "number": number, "title": f"t{number}",
            "state": "OPEN", "body": "b", "repository": {"nameWithOwner": repo},
            "labels": conn([{"name": n} for n in (labels or [])]),
            "blockedBy": conn(blockers, total=len(blockers) if blockers_total is None else blockers_total),
        },
    }


class FakeBoard:
    """Serves ITEMS_QUERY pages and the nested follow-up queries from an in-memory board."""

    def __init__(self, pages, total=None, more=None):
        self.pages = pages
        self.total = total if total is not None else sum(len(p) for p in pages)
        self.more = more or {}
        self.calls = []

    def __call__(self, query, variables):
        self.calls.append((query, variables))
        if query is board.ITEMS_QUERY:
            idx = int(variables["after"] or 0)
            last = idx == len(self.pages) - 1
            return {"organization": {"projectV2": {"items": {
                "totalCount": self.total, "nodes": self.pages[idx],
                "pageInfo": {"hasNextPage": not last, "endCursor": None if last else str(idx + 1)}}}}}
        key = (query, variables["id"])
        pages = self.more[key]
        cursor = int(variables["after"])
        field = {board.FIELDS_MORE: "fieldValues", board.BLOCKERS_MORE: "blockedBy",
                 board.LABELS_MORE: "labels"}[query]
        nodes, more = pages[cursor]
        return {"node": {field: conn(nodes, more, str(cursor + 1) if more else None)}}


class FetchSnapshot(unittest.TestCase):
    def test_maps_fields_labels_and_blockers(self):
        fields = [sel("Status", "Ready"), sel("Priority", "P1"), sel("Workstream", "Tooling"),
                  num("Estimate (days)", 3.0), date("Forecast start", "2026-12-14"),
                  date("Forecast finish", "2026-12-17"), date("Planned start", "2026-12-15"),
                  date("Planned finish", "2026-12-16"), sel("Other", "ignored")]
        it = raw_item(2, "G/D", fields, ["dark-factory"], [blocker("G/S", 286, "CLOSED"), blocker("G/S", 286)])
        snap = fetch_snapshot("G", 13, FakeBoard([[it]]))
        self.assertTrue(snap.complete)
        i = snap.items[0]
        self.assertEqual((i.key, i.title, i.state, i.archived, i.body), ("G/D#2", "t2", "OPEN", False, "b"))
        self.assertEqual((i.status, i.priority, i.workstream, i.estimate), ("Ready", "P1", "Tooling", 3.0))
        self.assertEqual((i.forecast_start, i.forecast_finish, i.planned_start, i.planned_finish),
                         ("2026-12-14", "2026-12-17", "2026-12-15", "2026-12-16"))
        self.assertEqual(i.labels, ["dark-factory"])
        self.assertEqual(i.blocked_by, ["G/S#286"])
        self.assertEqual(i.blocker_states, {"G/S#286": "CLOSED"})

    def test_pages_items_and_nested_connections(self):
        a = raw_item(1)
        a["fieldValues"] = conn([sel("Status", "Backlog")], True, "0")
        a["content"]["labels"] = conn([{"name": "l1"}], True, "0")
        a["content"]["blockedBy"] = conn([blocker("o/r", 10)], True, "0", total=3)
        b = raw_item(2, archived=True)
        fb = FakeBoard([[a], [b]], more={
            (board.FIELDS_MORE, "ITEM1"): [([sel("Priority", "P2")], False)],
            (board.LABELS_MORE, "ISSUE1"): [([{"name": "l2"}], False)],
            (board.BLOCKERS_MORE, "ISSUE1"): [([blocker("o/x", 11), blocker("o/x", 12)], False)],
        })
        snap = fetch_snapshot("o", 1, fb)
        self.assertEqual([i.key for i in snap.items], ["o/r#1", "o/r#2"])
        one = snap.items[0]
        self.assertEqual((one.status, one.priority, one.labels), ("Backlog", "P2", ["l1", "l2"]))
        self.assertEqual(one.blocked_by, ["o/r#10", "o/x#11", "o/x#12"])
        self.assertTrue(snap.items[1].archived)

    def test_missing_project_fails(self):
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 99, lambda q, v: {"organization": {"projectV2": None}})

    def test_failing_page_fails(self):
        def runner(q, v):
            if v.get("after"):
                raise BoardReadError("boom")
            return FakeBoard([[raw_item(1)], [raw_item(2)]])(q, v)
        # first page via FakeBoard says hasNextPage with cursor "1"; runner then fails on page two
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, runner)

    def test_item_count_mismatch_fails(self):
        with self.assertRaises(BoardReadError) as cm:
            fetch_snapshot("o", 1, FakeBoard([[raw_item(1)]], total=2))
        self.assertIn("reports 2", str(cm.exception))

    def test_inaccessible_item_content_fails(self):
        for content in (None, {}):
            it = raw_item(1)
            it["content"] = content
            with self.assertRaises(BoardReadError):
                fetch_snapshot("o", 1, FakeBoard([[it]]))
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, FakeBoard([[None]]))

    def test_non_issue_content_fails(self):
        it = raw_item(1, content={"__typename": "DraftIssue"})
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, FakeBoard([[it]]))

    def test_inaccessible_blockers_fail(self):
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, FakeBoard([[raw_item(1, blockers=[None])]]))
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, FakeBoard([[raw_item(1, blockers=[{"number": 5, "state": "OPEN",
                                                                      "repository": None}])]]))
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, FakeBoard([[raw_item(1, blockers=[blocker("o/x", 2)], blockers_total=2)]]))

    def test_duplicate_item_fails(self):
        with self.assertRaises(BoardReadError):
            fetch_snapshot("o", 1, FakeBoard([[raw_item(1), raw_item(1)]]))


class GhGraphql(unittest.TestCase):
    def run_gh(self, results):
        with mock.patch.object(board.subprocess, "run", side_effect=results) as run, \
                mock.patch.object(board.time, "sleep"):
            try:
                return board.gh_graphql("query{}", {"owner": "o", "project": 3, "after": None}), run
            except BoardReadError as exc:
                return exc, run

    @staticmethod
    def proc(code=0, out="", err=""):
        return mock.Mock(returncode=code, stdout=out, stderr=err)

    def test_success_and_arguments(self):
        out, run = self.run_gh([self.proc(out=json.dumps({"data": {"x": 1}}))])
        self.assertEqual(out, {"x": 1})
        cmd = run.call_args[0][0]
        self.assertIn("owner=o", cmd)
        self.assertIn("project=3", cmd)
        self.assertFalse(any(c.startswith("after=") for c in cmd))

    def test_graphql_errors_fail_even_with_data(self):
        out, _ = self.run_gh([self.proc(out=json.dumps({"data": {"x": 1}, "errors": [{"message": "no access"}]}))])
        self.assertIsInstance(out, BoardReadError)
        self.assertIn("no access", str(out))

    def test_transport_failure_is_retried_then_fails(self):
        out, run = self.run_gh([self.proc(1, err="HTTP 502")] * board.RETRIES)
        self.assertIsInstance(out, BoardReadError)
        self.assertEqual(run.call_count, board.RETRIES)

    def test_transient_failure_recovers(self):
        out, _ = self.run_gh([self.proc(1, err="HTTP 502"), self.proc(out=json.dumps({"data": {"ok": 1}}))])
        self.assertEqual(out, {"ok": 1})

    def test_invalid_json_fails(self):
        out, _ = self.run_gh([self.proc(out="not json")])
        self.assertIsInstance(out, BoardReadError)


if __name__ == "__main__":
    unittest.main()
