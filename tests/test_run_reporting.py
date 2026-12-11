"""Models, tokens and time reported in the job summary and on the issues (DarkFactory#21).

Offline: MemoryOps, fake executors that attach the figures a CLI would report, a routing policy with and without prices. Token
figures are the project's shape (what the Claude executor records and what the Codex executor derives from `codex exec --json`
events); the Codex event schema itself is covered, from the documentation, in tests/test_usage.py and test_codex_executor.py."""
import json
import tempfile
import unittest
from pathlib import Path

from darkfactory import drive
from darkfactory import router as rt
from darkfactory import usage as use
from darkfactory.drive import DriveConfig, DriveResult
from darkfactory.executor import RunResult
from darkfactory.ledger import build_ledger, render_markdown
from darkfactory.orchestrate import run_git
from darkfactory.runners import RunnerInfo
from tests.test_orchestrate import A, B, C, D, E, Harness, SpyOps, load_snapshot
from tests.test_repair import FIX_CHANGE, USELESS, Gate, RepairBase, agent
from tests.test_router import policy_dict
from tests.test_routing_orchestrate import ProviderFake, routed_policy
from tests.test_scenario import AuthorHarness

USAGE = {"input_tokens": 315, "output_tokens": 122, "cache_read_input_tokens": 24448}
PRICE = {"input_per_million": 2.0, "cached_input_per_million": 0.5, "output_per_million": 8.0}
RUNNER = RunnerInfo("github-hosted", ("ubuntu-latest",), "Linux", "X64")


def priced(**extra):
    """The default routes of policy_dict (codex/gpt-a implements, claude/opus authors) with prices for the models that run."""
    models = {"codex/gpt-a": PRICE, "claude/opus": PRICE, "claude/sonnet": PRICE, "codex/gpt-b": PRICE}
    return rt.validate_policy(policy_dict(pricing={"currency": "USD", "models": models}, **extra))


def unpriced():
    return rt.validate_policy(policy_dict())


class Reporting(ProviderFake):
    """ProviderFake that attaches usage, a duration and the CLI-reported model to every result."""

    def __init__(self, ops, usage=USAGE, elapsed=192.0, extra=None, **kw):
        super().__init__(ops, **kw)
        self.usage, self.elapsed, self.extra = usage, elapsed, extra or {}

    def run(self, req):
        result = super().run(req)
        if self.usage is not None:
            result.details["usage"] = dict(self.usage)
        result.details.update(self.extra.get(req.key, {}))
        result.elapsed_s = self.elapsed
        return result


def harness(policy, usage=USAGE, extra=None, **kw):
    snap = load_snapshot()
    ops = SpyOps({(i.repo, i.number): i.status for i in snap.items})
    router = rt.Router(policy)
    h = Harness(snap=snap, ops=ops, executor=Reporting(ops, usage=usage, extra=extra), router=router, runner=RUNNER, **kw)
    h.router = router
    return h


def text(h, key=A):
    return "\n".join(h.comments(key))


class RunComments(unittest.TestCase):
    def test_the_run_end_comment_names_provider_model_effort_attempt_tokens_and_duration(self):
        h = harness(priced())
        h.run(max_slices=1)
        end = [c for c in h.comments(A) if "state=finished" in c][0]
        self.assertIn("**Run:** implementer codex/gpt-a, effort medium, attempt 1, tokens: input 315, cached input 24,448, "
                      "output 122, duration 3m 12s, estimated cost $0.0138.", end)
        # (315 * 2.0 + 24,448 * 0.5 + 122 * 8.0) per million tokens
        self.assertAlmostEqual(use.estimate_cost(priced().pricing, "codex", ["gpt-a"], USAGE), 0.01383, places=6)

    def test_a_delivery_comment_carries_the_same_facts(self):
        pushed = {"status": "pushed", "head_sha": "a" * 40, "branch": "master", "base_sha": "b" * 40, "files": ["x.txt"]}
        h = harness(priced(), extra={A: {"delivery": pushed}})
        h.run(max_slices=1)
        delivery = [c for c in h.comments(A) if "dark-factory:delivery" in c][0]
        self.assertIn("**Run:** implementer codex/gpt-a, effort medium, attempt 1, tokens: input 315", delivery)
        self.assertIn("Files committed:", delivery)

    def test_a_blocked_comment_carries_them_too(self):
        h = harness(priced())
        h.executor.script = {A: "fail"}
        h.run(max_slices=1)
        blocked = [c for c in h.comments(A) if c.startswith("## Blocked on")][0]
        self.assertIn("**Run:** implementer codex/gpt-a", blocked)

    def test_without_prices_no_comment_mentions_a_cost(self):
        h = harness(unpriced())
        h.run(max_slices=1)
        self.assertNotIn("cost", text(h).lower())
        self.assertIn("tokens: input 315", text(h))

    def test_a_run_that_reported_no_tokens_says_unavailable_not_zero(self):
        h = harness(priced(), usage=None)
        h.run(max_slices=1)
        end = [c for c in h.comments(A) if "state=finished" in c][0]
        self.assertIn("tokens: unavailable, duration 3m 12s, estimated cost unavailable.", end)
        self.assertNotIn("input 0", end)

    def test_the_model_the_cli_reports_is_the_one_named(self):
        h = harness(priced(), extra={A: {"observed_model": "gpt-a-2026-12"}})
        h.run(max_slices=1)
        self.assertIn("implementer codex/gpt-a-2026-12", [c for c in h.comments(A) if "state=finished" in c][0])

    def test_without_a_routing_policy_the_run_is_still_reported(self):
        h = Harness(script={A: "review"}, runner=RUNNER)
        h.run(max_slices=1)
        end = [c for c in h.comments(A) if "state=finished" in c][0]
        self.assertIn("**Run:** implementer executor without a routing policy, attempt 1, tokens: unavailable", end)


class JobSummary(unittest.TestCase):
    def run_board(self, policy, **kw):
        h = harness(policy, **kw)
        orch = h.orchestrator()
        orch.run()
        return h, orch

    def test_one_row_per_run_and_a_totals_row(self):
        h, orch = self.run_board(priced())
        runs = orch.runlog.snapshot()
        self.assertEqual({r.key for r in runs if r.role == "implementer"}, {A, B, C, D, E})
        table = use.render_table(runs, orch.runlog.pricing)
        self.assertEqual(len(table), 2 + len(runs) + 1)
        row = [line for line in table if line.startswith(f"| {A} |") and "implementer" in line][0]
        for needle in ("codex", "gpt-a", "medium", "| 1 |", "315", "24,448", "122", "3m 12s", "github-hosted", "review", "$0.0138"):
            self.assertIn(needle, row)
        total = table[-1]
        self.assertTrue(total.startswith("| **Total** |"))
        self.assertIn(f"{len(runs) * 315:,}", total)
        self.assertIn(f"{len(runs) * 192 // 60}m {len(runs) * 192 % 60:02d}s", total)

    def test_the_status_step_summary_and_comment_show_the_run(self):
        h, orch = self.run_board(priced())
        result = DriveResult(stop="complete", exit_code=0, runlog=orch.runlog, completed=[A, B], finished=5, total=5)
        cfg = DriveConfig(repository="GuicedEE/DarkFactory", tracking_issue=7, run_id="1", run_url="https://x/1")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "summary.md"
            ops = SpyOps({})
            drive.post_status(ops, cfg, result, summary_path=str(path), out=lambda s: None)
            summary = path.read_text(encoding="utf-8")
            comment = ops.comments("GuicedEE/DarkFactory", 7)[0]
        self.assertIn("## Models, tokens and time", summary)
        self.assertIn("| Issue | Role | Provider | Model | Effort | Attempt | Input | Cached input | Output | Duration | Runner | "
                      "Outcome | Estimated cost |", summary)
        self.assertIn("**Run totals:**", summary)
        self.assertIn("**Run totals:** 5 subagent runs; tokens: input 1,575, cached input 122,240, output 610; duration 16m 00s; "
                      "estimated cost $0.0692.", comment)
        self.assertNotIn("| Issue |", comment)          # the comment carries the totals; the table is in the job summary

    def test_without_prices_there_is_no_cost_column_and_no_cost(self):
        h, orch = self.run_board(unpriced())
        summary = orch.runlog.summary()
        self.assertNotIn("Estimated cost |", summary)
        self.assertIn("No prices are configured in the routing policy, so no cost is shown.", summary)
        self.assertNotIn("estimated cost", orch.runlog.totals_line())

    def test_a_run_without_token_figures_reads_unavailable_in_every_cell_and_the_total(self):
        h, orch = self.run_board(priced(), usage=None)
        table = use.render_table(orch.runlog.snapshot(), orch.runlog.pricing)
        self.assertTrue(all(row.count("unavailable") >= 3 for row in table[2:]))
        self.assertNotIn("| 0 |", "\n".join(table))
        self.assertIn("unavailable", orch.runlog.totals_line())

    def test_a_dry_run_still_has_the_table(self):
        h = harness(priced())
        orch = h.orchestrator(dry_run=True)
        orch.run()
        summary = orch.runlog.summary()
        self.assertIn("no subagent ran in this run", summary)
        self.assertIn("| **Total** | 0 runs |", summary)

    def test_the_summary_file_is_written_by_the_drive_itself(self):
        h = harness(priced())
        orch = h.orchestrator()
        cfg = DriveConfig(time_budget_s=3600, failure_budget=3)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "summary.md"
            drive.drive(orch, cfg, pause_check=lambda: None, summary_path=str(path), out=lambda s: None)
            summary = path.read_text(encoding="utf-8")
        self.assertIn("## Dark Factory:", summary)
        self.assertIn("## Models, tokens and time", summary)
        self.assertIn("| **Total** |", summary)


class Events(unittest.TestCase):
    def test_the_ledger_shows_tokens_and_the_estimate_and_hides_the_estimate_without_prices(self):
        h = harness(priced())
        h.run()
        raw = "\n".join(json.dumps(e) for e in h.events)
        md = render_markdown(build_ledger(raw))
        self.assertIn("in 315 / out 122 / cache-read 24448", md)
        self.assertIn("Estimated cost (all roles, from the routing policy's prices)", md)
        self.assertIn("| Estimated cost |", md)
        h2 = harness(unpriced())
        h2.run()
        md2 = render_markdown(build_ledger("\n".join(json.dumps(e) for e in h2.events)))
        self.assertIn("in 315 / out 122 / cache-read 24448", md2)
        self.assertNotIn("Estimated cost", md2)

    def test_the_finish_event_carries_the_estimate_only_with_prices(self):
        h = harness(priced())
        h.run(max_slices=1)
        self.assertTrue(all(isinstance(e["estimated_cost_usd"], float) for e in h.events if e["event"] == "executor_finished"))
        h2 = harness(unpriced())
        h2.run(max_slices=1)
        self.assertFalse([e for e in h2.events if e["event"] == "executor_finished" and "estimated_cost_usd" in e])

    def test_codex_usage_in_the_ledger_when_a_run_reports_none_is_unavailable(self):
        h = harness(priced(), usage=None)
        h.run(max_slices=1)
        md = render_markdown(build_ledger("\n".join(json.dumps(e) for e in h.events)))
        self.assertIn("| Token usage | unavailable |", md)
        self.assertNotIn("Estimated cost (all roles", md)


class ScenarioAuthorRuns(unittest.TestCase):
    def test_the_author_run_is_in_the_table_and_its_comment_names_it(self):
        h = AuthorHarness(router=rt.Router(priced()), runner=RUNNER)
        original = h.executor.run                 # attach the figures a CLI would report to every result

        def run(req):
            result = original(req)
            result.details["usage"] = dict(USAGE)
            result.elapsed_s = 60.0
            return result
        h.executor.run = run
        orch = h.orchestrator()
        orch.run()
        authors = [r for r in orch.runlog.snapshot() if r.role == "scenario_author"]
        self.assertTrue(authors)
        self.assertEqual((authors[0].provider, authors[0].model, authors[0].usage), ("claude", "opus", USAGE))
        self.assertIn(authors[0].outcome, ("scenario", "skip"))
        finished = [c for c in h.comments(A) if "scenario-author" in c and "state=finished" in c][0]
        self.assertIn("**Run:** scenario_author claude/opus", finished)
        done = [e for e in h.events if e["event"] == "scenario_author_done"]
        self.assertTrue(all("estimated_cost_usd" in e for e in done))


class RepairRuns(RepairBase):
    def test_a_repair_attempt_comment_and_the_table_name_the_diagnoser(self):
        def with_usage(behaviour):
            def run(req, ex):
                result = behaviour(req, ex) or RunResult(ok=True, exit_code=0)
                result.details["usage"] = dict(USAGE)
                result.elapsed_s = 45.0
                return result
            return run

        h = self.harness([with_usage(agent(self.remote, USELESS)), with_usage(agent(self.remote, FIX_CHANGE))],
                         router=rt.Router(priced()), runner=RUNNER)
        orch = h.orchestrator(git=run_git, repair_attempts=2, verifier=Gate())
        orch.run()
        text = "\n".join(h.comments(A))
        self.assertEqual(text.count("**Run:** diagnoser codex/gpt-a, effort high"), 2)
        self.assertIn("tokens: input 315, cached input 24,448, output 122, duration 45s", text)
        diag = [r for r in orch.runlog.snapshot() if r.role == "diagnoser"]
        self.assertEqual([r.outcome for r in diag], ["failed", "fixed"])
        done = [e for e in h.events if e["event"] == "repair_attempt"]
        self.assertTrue(all(e["usage"] == USAGE and "estimated_cost_usd" in e for e in done))
        md = render_markdown(build_ledger("\n".join(json.dumps(e) for e in h.events)))
        self.assertIn("| Tokens |", md)                       # the routing section grew its columns
        self.assertIn("in 630 / out 244 / cache-read 48896", md)


if __name__ == "__main__":
    unittest.main()
