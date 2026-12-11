"""Tests for darkfactory.usage (DarkFactory#21): the Codex event reader, the token shape, prices, the table and the comment lines.

Offline and pure. The Codex events below are built from the documented `codex exec --json` schema (the `Usage` struct of
codex-rs/exec/src/exec_events.rs and the sample on the Codex non-interactive page); none is copied from a real run, because
no model call was made. Where the CLI's real behaviour is not verified, the test name says "schema"."""
import copy
import json
import unittest

from darkfactory import usage as u
from darkfactory.executor import RunResult
from darkfactory.router import PolicyError, validate_policy
from tests.test_router import policy_dict

DOCUMENTED_TURN = {"type": "turn.completed", "usage": {"input_tokens": 24763, "cached_input_tokens": 24448,
                                                        "output_tokens": 122, "reasoning_output_tokens": 0}}
PRICES = {"codex/gpt-6.1-terra": u.Price(2.0, 8.0, 0.5), "claude/sonnet": u.Price(3.0, 15.0, 0.3)}


def stream(*events) -> str:
    return "\n".join(e if isinstance(e, str) else json.dumps(e) for e in events)


class CodexEventReader(unittest.TestCase):
    def test_schema_documented_usage_is_read_and_cached_input_is_taken_out_of_input(self):
        s = u.parse_codex_events(stream({"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}, DOCUMENTED_TURN))
        self.assertEqual(s.events, 3)
        self.assertEqual(u.from_codex(s.usage), {"input_tokens": 315, "output_tokens": 122, "cache_read_input_tokens": 24448})

    def test_unknown_lines_event_types_and_fields_are_skipped(self):
        s = u.parse_codex_events(stream("not json", "[1,2]", '{"no_type": 1}', {"type": "item.something_new", "x": [1]},
                                        {"type": "turn.completed", "usage": {**DOCUMENTED_TURN["usage"], "future_field": 7}}, "{"))
        self.assertEqual(s.events, 2)
        self.assertEqual(s.usage["output_tokens"], 122)

    def test_no_usage_is_none_never_zero(self):
        for text in ("", "plain text", stream({"type": "turn.completed"}), stream({"type": "turn.completed", "usage": None}),
                     stream({"type": "turn.completed", "usage": {"input_tokens": "12"}}),
                     stream({"type": "turn.completed", "usage": {"input_tokens": True}}),
                     stream({"type": "turn.completed", "usage": {"input_tokens": -4}})):
            self.assertIsNone(u.from_codex(u.parse_codex_events(text).usage), text)

    def test_input_without_output_cannot_be_stated(self):
        self.assertIsNone(u.from_codex({"input_tokens": 5, "cached_input_tokens": 1}))
        self.assertIsNone(u.from_codex(None))

    def test_more_cached_than_total_input_is_a_contradiction_and_is_not_used(self):
        self.assertIsNone(u.from_codex({"input_tokens": 5, "cached_input_tokens": 9, "output_tokens": 1}))

    def test_a_real_zero_is_kept_as_zero(self):
        self.assertEqual(u.from_codex({"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}),
                         {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0})

    def test_turns_add_up(self):
        s = u.parse_codex_events(stream(DOCUMENTED_TURN, DOCUMENTED_TURN))
        self.assertEqual(s.turns_with_usage, 2)
        self.assertEqual(s.usage["input_tokens"], 2 * 24763)

    def test_the_last_agent_message_and_the_errors(self):
        s = u.parse_codex_events(stream(
            {"type": "item.completed", "item": {"id": "1", "type": "agent_message", "text": "first"}},
            {"type": "item.completed", "item": {"id": "2", "type": "command_execution", "command": "ls"}},
            {"type": "item.completed", "item": {"id": "3", "type": "agent_message", "text": "last"}},
            {"type": "error", "message": "stream disconnected"},
            {"type": "turn.failed", "error": {"message": "boom"}}))
        self.assertEqual(s.last_message, "last")
        self.assertEqual(s.errors, ["stream disconnected", "boom"])

    def test_claude_usage_is_kept_as_the_executor_recorded_it(self):
        self.assertEqual(u.from_claude({"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 5, "junk": 1}),
                         {"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 5})
        self.assertIsNone(u.from_claude({"input_tokens": "x"}))
        self.assertIsNone(u.from_claude(None))


class Prices(unittest.TestCase):
    USAGE = {"input_tokens": 1_000_000, "output_tokens": 500_000, "cache_read_input_tokens": 2_000_000}

    def test_cost_is_tokens_times_the_configured_price(self):
        # 1M fresh input * 2.0 + 2M cached * 0.5 + 0.5M output * 8.0
        self.assertAlmostEqual(u.estimate_cost(PRICES, "codex", ["gpt-6.1-terra"], self.USAGE), 2.0 + 1.0 + 4.0)

    def test_cache_writes_are_priced_as_input(self):
        usage = {**self.USAGE, "cache_creation_input_tokens": 1_000_000}
        self.assertAlmostEqual(u.estimate_cost(PRICES, "codex", ["gpt-6.1-terra"], usage), 4.0 + 1.0 + 4.0)

    def test_no_prices_no_price_for_the_model_or_missing_tokens_is_no_cost(self):
        self.assertIsNone(u.estimate_cost({}, "codex", ["gpt-6.1-terra"], self.USAGE))
        self.assertIsNone(u.estimate_cost(None, "codex", ["gpt-6.1-terra"], self.USAGE))
        self.assertIsNone(u.estimate_cost(PRICES, "codex", ["another"], self.USAGE))
        self.assertIsNone(u.estimate_cost(PRICES, "claude", ["gpt-6.1-terra"], self.USAGE))     # the provider is part of the key
        self.assertIsNone(u.estimate_cost(PRICES, "codex", ["gpt-6.1-terra"], None))
        self.assertIsNone(u.estimate_cost(PRICES, "codex", ["gpt-6.1-terra"], {"input_tokens": 5, "output_tokens": 5}))

    def test_the_observed_model_is_tried_when_the_requested_one_has_no_price(self):
        self.assertIsNotNone(u.estimate_cost(PRICES, "codex", ["default", "gpt-6.1-terra"], self.USAGE))


class PolicyPricing(unittest.TestCase):
    GOOD = {"currency": "usd", "models": {"codex/gpt-a": {"input_per_million": 1.25, "cached_input_per_million": 0.125,
                                                          "output_per_million": 10}}}

    def policy(self, pricing):
        d = policy_dict()
        if pricing is not None:
            d["pricing"] = pricing
        return validate_policy(d)

    def test_a_policy_without_pricing_has_no_prices_and_no_warning_about_them(self):
        p = self.policy(None)
        self.assertEqual(p.pricing, {})
        self.assertFalse([w for w in p.warnings if w.startswith("pricing")])

    def test_prices_are_read_per_model(self):
        p = self.policy(copy.deepcopy(self.GOOD))
        self.assertEqual(p.currency, "USD")
        self.assertEqual(p.pricing["codex/gpt-a"], u.Price(1.25, 10.0, 0.125))
        self.assertTrue([w for w in p.warnings if "no price for claude/sonnet" in w])      # a routed model without a price is said

    def test_the_documented_pricing_example_is_a_valid_section(self):
        from pathlib import Path
        md = (Path(__file__).resolve().parent.parent / "docs" / "routing.md").read_text(encoding="utf-8")
        block = md.split("## Pricing (optional)", 1)[1].split("```json", 1)[1].split("```", 1)[0]
        section = json.loads("{" + block + "}")["pricing"]
        section["models"] = {"codex/gpt-a": next(iter(section["models"].values()))}      # the example names a model this policy lacks
        self.assertIn("codex/gpt-a", self.policy(section).pricing)

    def test_a_price_for_a_model_no_route_names_is_warned(self):
        g = copy.deepcopy(self.GOOD)
        g["models"]["codex/typo"] = g["models"]["codex/gpt-a"]
        self.assertTrue([w for w in self.policy(g).warnings if "codex/typo is priced but no route names it" in w])

    def test_every_price_is_stated_and_nothing_is_assumed(self):
        for drop in ("input_per_million", "cached_input_per_million", "output_per_million"):
            g = copy.deepcopy(self.GOOD)
            del g["models"]["codex/gpt-a"][drop]
            with self.assertRaises(PolicyError) as cm:
                self.policy(g)
            self.assertIn(drop, str(cm.exception))

    def test_bad_pricing_is_refused_with_every_reason(self):
        bad = {"currency": "$", "models": {"nobody/x": {"input_per_million": -1, "cached_input_per_million": "1",
                                                        "output_per_million": 1},
                                           "codex": {"input_per_million": 1, "cached_input_per_million": 1, "output_per_million": 1},
                                           "codex/m": {"input_per_million": True, "cached_input_per_million": 1,
                                                       "output_per_million": float("nan"), "extra": 1}},
               "unknown": 1}
        with self.assertRaises(PolicyError) as cm:
            self.policy(bad)
        text = str(cm.exception)
        for needle in ("currency", "nobody/x", "pricing.models.codex:", "unknown key 'extra'", "unknown key 'unknown'"):
            self.assertIn(needle, text)
        for shape in ([], "x", {"models": {}}, {"models": []}):
            with self.assertRaises(PolicyError):
                self.policy(shape)


class Facts(unittest.TestCase):
    def result(self, **details):
        return RunResult(ok=True, elapsed_s=192.4, details=details)

    def test_facts_come_from_the_route_the_result_and_the_prices(self):
        class R:
            provider, model_name, effort = "codex", "gpt-6.1-terra", "medium"
        usage = {"input_tokens": 315, "output_tokens": 122, "cache_read_input_tokens": 24448}
        f = u.make_facts(self.result(usage=usage), key="a/b#1", role="implementer", attempt=2, route=R(), runner="github-hosted",
                         pricing=PRICES, outcome="review")
        self.assertEqual((f.provider, f.model, f.effort, f.attempt, f.runner, f.outcome),
                         ("codex", "gpt-6.1-terra", "medium", 2, "github-hosted", "review"))
        self.assertEqual(f.usage, usage)
        self.assertAlmostEqual(f.cost, (315 * 2.0 + 24448 * 0.5 + 122 * 8.0) / 1e6)

    def test_the_model_the_cli_says_it_used_wins_over_the_requested_one(self):
        class R:
            provider, model_name, effort = "codex", "default", None
        f = u.make_facts(self.result(observed_model="gpt-6.1-terra"), key="k", role="implementer", attempt=1, route=R())
        self.assertEqual(f.model, "gpt-6.1-terra")

    def test_a_result_without_usage_has_none(self):
        f = u.make_facts(self.result(), key="k", role="implementer", attempt=1)
        self.assertIsNone(f.usage)
        self.assertIsNone(f.cost)
        self.assertIsNone(f.provider)


def runs():
    return [u.RunFacts("a/b#1", "implementer", 1, "codex", "gpt-6.1-terra", "medium", "github-hosted", 192.0,
                       {"input_tokens": 315, "output_tokens": 122, "cache_read_input_tokens": 24448}, "review", 0.0123),
            u.RunFacts("a/b#1", "scenario_author", 1, "claude", "sonnet", None, "github-hosted", 60.0, None, "scenario", None)]


class Rendering(unittest.TestCase):
    def test_the_table_has_a_row_per_run_and_a_totals_row(self):
        lines = u.render_table(runs())
        self.assertEqual(len(lines), 2 + 2 + 1)
        self.assertEqual(lines[0], "| Issue | Role | Provider | Model | Effort | Attempt | Input | Cached input | Output | Duration | "
                                   "Runner | Outcome |")
        self.assertIn("| a/b#1 | implementer | codex | gpt-6.1-terra | medium | 1 | 315 | 24,448 | 122 | 3m 12s | github-hosted | review |",
                      lines)
        self.assertTrue(lines[-1].startswith("| **Total** | 2 runs |"))

    def test_a_run_without_tokens_reads_unavailable_never_zero(self):
        lines = u.render_table(runs())
        row = [l for l in lines if "scenario_author" in l][0]
        self.assertEqual(row.count("unavailable"), 3)
        self.assertNotIn(" 0 ", row)
        total = lines[-1]
        self.assertIn("315 (1 of 2 runs report it)", total)
        self.assertIn("24,448 (1 of 2 runs report it)", total)
        self.assertIn("4m 12s", total)

    def test_all_runs_without_tokens_make_the_totals_unavailable(self):
        only = [runs()[1]]
        total = u.render_table(only)[-1]
        self.assertEqual(total.count("unavailable"), 3)

    def test_no_cost_column_without_prices_and_one_with_them(self):
        self.assertNotIn("Estimated cost", u.render_table(runs())[0])
        self.assertNotIn("$", "\n".join(u.render_table(runs())))
        priced = u.render_table(runs(), PRICES)
        self.assertTrue(priced[0].endswith("| Estimated cost |"))
        self.assertIn("$0.0123", priced[2])
        self.assertTrue(priced[3].endswith("| unavailable |"))                  # that run has no tokens, so no cost
        self.assertIn("$0.0123 (1 of 2 runs report it)", priced[-1])

    def test_another_currency_is_named_not_assumed_to_be_dollars(self):
        self.assertEqual(u.fmt_money(1.5, "ZAR"), "1.5000 ZAR")
        self.assertEqual(u.fmt_money(1.5), "$1.5000")
        self.assertEqual(u.fmt_money(None), "unavailable")

    def test_an_empty_run_still_renders_a_table_with_a_totals_row(self):
        lines = u.render_table([])
        self.assertEqual(len(lines), 4)
        self.assertIn("no subagent ran", lines[2])
        self.assertTrue(lines[3].startswith("| **Total** | 0 runs |"))

    def test_the_summary_section_explains_unavailable_and_missing_prices(self):
        text = u.render_summary(runs())
        self.assertIn("## Models, tokens and time", text)
        self.assertIn("never 0", text)
        self.assertIn("No prices are configured", text)
        self.assertIn("calculated from the prices in the routing policy", u.render_summary(runs(), PRICES))

    def test_cells_cannot_break_the_table(self):
        r = [u.RunFacts("a|b#1", "implementer", 1, "p", "m\nx", None, None, 1.0, None, "done")]
        for line in u.render_table(r):
            self.assertEqual(line.replace("\\|", "").count("|"), u.render_table(r)[0].count("|"))

    def test_the_run_line_names_provider_model_effort_attempt_tokens_and_duration(self):
        line = u.run_line(runs()[0])
        for needle in ("implementer codex/gpt-6.1-terra, effort medium", "attempt 1", "input 315, cached input 24,448, output 122",
                       "duration 3m 12s"):
            self.assertIn(needle, line)
        self.assertNotIn("cost", line)
        self.assertIn("estimated cost $0.0123", u.run_line(runs()[0], PRICES))
        self.assertIn("tokens: unavailable", u.run_line(runs()[1]))
        self.assertEqual(u.run_line(None), "")

    def test_the_totals_line(self):
        self.assertEqual(u.totals_line([]), "**Run totals:** no subagent ran in this run.")
        line = u.totals_line(runs(), PRICES)
        for needle in ("2 subagent runs", "input 315 (1 of 2 runs report it)", "duration 4m 12s", "estimated cost $0.0123"):
            self.assertIn(needle, line)
        self.assertNotIn("estimated cost", u.totals_line(runs()))


if __name__ == "__main__":
    unittest.main()
