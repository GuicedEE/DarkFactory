"""Offline acceptance checks: stub Claude output -> executor result -> ledger."""
import json
import sys
import unittest
from pathlib import Path

if len(sys.argv) >= 3 and sys.argv[1] == "--provider":
    print(sys.argv[2])
    raise SystemExit(0)

from darkfactory.executor import ClaudeExecutor, RunRequest
from darkfactory.ledger import build_ledger, render_markdown

ISSUE = "example/project#1"
KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def exercise(usage=None):
    output = {"type": "result", "subtype": "success", "is_error": False,
              "result": "done", "total_cost_usd": 0.01}
    if usage is not None:
        output["usage"] = usage
    request = RunRequest(key=ISSUE, repo="example/project", number=1, title="test", attempt=1,
                         brief="test", workdir=".", clone_url="", default_branch="master",
                         base_sha="0" * 40, project=13, owner="example")
    executor = ClaudeExecutor([sys.executable, str(Path(__file__).resolve()), "--provider", json.dumps(output)],
                              clone=False)
    result = executor.run(request)
    if not result.ok:
        raise AssertionError(f"stub execution failed: {result}")
    # These are the orchestrator's event shapes, with the actual executor details carried through.
    events = [
        {"event": "run_start", "project": 13, "ts": "2026-01-01T00:00:00Z"},
        {"event": "dispatch", "project": 13, "issue": ISSUE, "attempt": 1},
        {"event": "executor_finished", "project": 13, "issue": ISSUE, "attempt": 1,
         "ok": result.ok, "exit_code": result.exit_code, "details": result.details},
        {"event": "issue_finished", "project": 13, "issue": ISSUE, "attempt": 1, "outcome": "review"},
        {"event": "run_end", "project": 13, "ts": "2026-01-01T00:00:01Z"},
    ]
    ledger = build_ledger("\n".join(json.dumps(event) for event in events) + "\n")
    return result, ledger, render_markdown(ledger)


class TokenUsage(unittest.TestCase):
    def test_reported_counts_reach_result_and_ledger(self):
        cases = (
            ("all", dict(zip(KEYS, (123, 45, 67, 89))), "in 123 / out 45 / cache-write 67 / cache-read 89"),
            ("zero", dict(zip(KEYS, (0, 0, 0, 0))), "in 0 / out 0 / cache-write 0 / cache-read 0"),
            ("partial", {"input_tokens": 11, "cache_read_input_tokens": 22}, "in 11 / cache-read 22"),
        )
        for name, counts, display in cases:
            result, ledger, markdown = exercise(counts)
            with self.subTest(case=name, check="result"):
                self.assertEqual(result.details.get("usage"), counts)
            with self.subTest(case=name, check="ledger data"):
                self.assertEqual(ledger.tokens(), (counts, 1, 1))
            with self.subTest(case=name, check="ledger totals"):
                self.assertIn(f"| Token usage | {display} |", markdown)
            with self.subTest(case=name, check="ledger issue"):
                row = next(line for line in markdown.splitlines() if line.startswith(f"| {ISSUE} |"))
                self.assertIn(f"| {display} |", row)

    def test_missing_usage_stays_unavailable(self):
        result, ledger, markdown = exercise()
        self.assertNotIn("usage", result.details)
        for key in KEYS:
            self.assertNotIn(key, result.details)
        self.assertEqual(ledger.tokens(), (None, 0, 1))
        self.assertIn("| Token usage | unavailable |", markdown)
        row = next(line for line in markdown.splitlines() if line.startswith(f"| {ISSUE} |"))
        self.assertEqual([cell.strip() for cell in row.split("|")][6], "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
