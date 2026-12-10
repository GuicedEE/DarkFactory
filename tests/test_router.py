"""Tests for darkfactory.router (DarkFactory#12): policy validation, rule precedence, independence, unavailability.

Pure and offline: policies are dictionaries, providers are fakes (Availability.fixed), no CLI is started."""
import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from darkfactory import router as rt
from darkfactory.router import (Availability, IssueAttrs, PolicyError, Route, RunRecord, collect_runs, format_route_marker,
                                load_policy, marker_attrs, model_id, route, routing_attempt, validate_policy)

DOCS = Path(__file__).resolve().parent.parent / "docs"


def cand(provider, model, effort="medium"):
    return {"provider": provider, "model": model, "effort": effort}


def spec(*cands, profile="delivery", minutes=60, usd=None):
    b = {"minutes": minutes}
    if usd is not None:
        b["usd"] = usd
    return {"profile": profile, "budget": b, "candidates": list(cands)}


def policy_dict(**over):
    """Two providers, delivery approved for both, a read-only profile, one doing and one checking default per provider."""
    d = {
        "version": 1,
        "providers": {"codex": {"cli": "codex", "login": "cli-login"}, "claude": {"cli": "claude", "login": "cli-login"}},
        "permission_profiles": {
            "delivery": {"claude": {"approved": True, "permission_mode": "dontAsk", "tool_profiles": ["git", "gh", "python"]},
                         "codex": {"approved": True, "sandbox": "workspace-write", "approval_policy": "never",
                                   "network_access": True}},
            "review-readonly": {"claude": {"approved": True, "permission_mode": "dontAsk", "tool_profiles": []},
                                "codex": {"approved": True, "sandbox": "read-only", "approval_policy": "never",
                                          "network_access": False}},
        },
        "independence": {"require": "model", "prefer_different_provider": True},
        "defaults": {
            "implementer": spec(cand("codex", "gpt-a"), cand("claude", "sonnet")),
            "scenario_author": spec(cand("claude", "opus"), cand("codex", "gpt-b")),
            "verifier": spec(cand("codex", "gpt-b"), cand("claude", "opus"), profile="review-readonly"),
            "diagnoser": spec(cand("codex", "gpt-a", "high"), cand("claude", "sonnet", "high")),
        },
        "rules": [],
    }
    d.update(over)
    return d


def pol(**over):
    return validate_policy(policy_dict(**over))


def attrs(labels=(), estimate=None, repo="GuicedEE/DarkFactory", workstream=None):
    return IssueAttrs(f"{repo}#1", repo, tuple(labels), workstream, estimate)


def rec(role, provider, model, effort=None, source="run"):
    return RunRecord(role, provider, model, effort, None, None, source)


class PolicyValidation(unittest.TestCase):
    def problems(self, d):
        with self.assertRaises(PolicyError) as cm:
            validate_policy(d)
        return cm.exception.problems

    def test_the_example_policy_loads_with_no_warnings(self):
        p = load_policy(DOCS / "routing.example.json")
        self.assertEqual(p.warnings, [])
        self.assertEqual(set(p.defaults), set(rt.ROLES))
        self.assertGreater(len(p.rules), 5)

    def test_a_valid_minimal_policy(self):
        p = pol()
        self.assertEqual(p.require, "model")
        self.assertTrue(p.prefer_different_provider)
        self.assertIsNone(p.defaults["implementer"].usd)

    def test_unknown_keys_are_errors_at_every_level(self):
        for path, key in (((), "extra"), (("providers", "codex"), "extra"), (("independence",), "extra"),
                          (("defaults", "implementer"), "extra"), (("defaults", "implementer", "budget"), "extra"),
                          (("defaults", "implementer", "candidates", 0), "extra"),
                          (("permission_profiles", "delivery", "codex"), "extra")):
            d = policy_dict()
            node = d
            for p in path:
                node = node[p]
            node[key] = 1
            self.assertTrue(any("unknown key" in x for x in self.problems(d)), path)

    def test_a_typo_in_a_match_key_cannot_silently_disable_a_rule(self):
        d = policy_dict(rules=[{"id": "r", "match": {"role": "implementer", "label_any": ["x"]}, "route": spec(cand("codex", "m"))}])
        self.assertTrue(any("label_any" in x for x in self.problems(d)))

    def test_an_unknown_provider_fails_closed_with_a_clear_message(self):
        d = policy_dict()
        d["defaults"]["implementer"]["candidates"].append(cand("gemini", "x"))
        msg = " ".join(self.problems(d))
        self.assertIn("gemini", msg)
        self.assertIn("not declared", msg)
        d = policy_dict()
        d["providers"]["other"] = {"cli": "gemini", "login": "cli-login"}
        self.assertTrue(any("cli must be one of" in x for x in self.problems(d)))

    def test_undeclared_profile_duplicate_rule_id_missing_default_bad_version(self):
        d = policy_dict()
        d["defaults"]["verifier"]["profile"] = "nope"
        d["defaults"].pop("diagnoser")
        d["version"] = 2
        d["rules"] = [{"id": "a", "match": {"role": "implementer", "kind": "design"}, "route": spec(cand("codex", "m"))},
                      {"id": "a", "match": {"role": "implementer", "kind": "design"}, "route": spec(cand("codex", "m"))}]
        probs = " | ".join(self.problems(d))
        for needle in ("profile 'nope'", "defaults.diagnoser is missing", "version must be 1", "duplicate rule id"):
            self.assertIn(needle, probs)

    def test_every_problem_is_reported_not_only_the_first(self):
        d = policy_dict()
        d["version"] = 3
        d["independence"]["require"] = "both"
        d["defaults"].pop("verifier")
        self.assertGreaterEqual(len(self.problems(d)), 3)

    def test_bypass_settings_are_refused_wherever_they_hide(self):
        for edit in (lambda d: d["permission_profiles"]["delivery"]["codex"].update(bypass=True),
                     lambda d: d["permission_profiles"]["delivery"]["codex"].update(sandbox="danger-full-access"),
                     lambda d: d["permission_profiles"]["delivery"]["codex"].update(note="use --yolo here"),
                     lambda d: d["permission_profiles"]["delivery"]["claude"].update(permission_mode="bypassPermissions"),
                     lambda d: d["providers"]["codex"].update(launcher=["wsl", "--dangerously-bypass-approvals-and-sandbox"]),
                     lambda d: d.update(description="--dangerously-skip-permissions")):
            d = policy_dict()
            edit(d)
            self.problems(d)

    def test_codex_entry_rules(self):
        d = policy_dict()
        d["permission_profiles"]["review-readonly"]["codex"]["network_access"] = True
        self.assertTrue(any("workspace-write" in x for x in self.problems(d)))
        d = policy_dict()
        d["permission_profiles"]["delivery"]["codex"]["approval_policy"] = "on-failure"
        self.assertTrue(any("approval_policy" in x for x in self.problems(d)))
        d = policy_dict()
        d["permission_profiles"]["delivery"]["claude"]["tool_profiles"] = ["git", "rm"]
        self.assertTrue(any("tool_profiles" in x for x in self.problems(d)))

    def test_launcher_is_codex_only_and_must_be_strings(self):
        d = policy_dict()
        d["providers"]["claude"]["launcher"] = ["wsl", "--"]
        self.assertTrue(any("codex provider only" in x for x in self.problems(d)))
        d = policy_dict()
        d["providers"]["codex"]["launcher"] = "wsl -d Ubuntu --"
        self.assertTrue(any("launcher must be a list" in x for x in self.problems(d)))
        d = policy_dict()
        d["providers"]["codex"]["launcher"] = ["wsl", "-d", "Ubuntu", "--"]
        self.assertEqual(validate_policy(d).providers["codex"].launcher, ("wsl", "-d", "Ubuntu", "--"))

    def test_budget_and_match_value_checks(self):
        d = policy_dict()
        d["defaults"]["implementer"]["budget"] = {"usd": 1}
        self.assertTrue(any("minutes" in x for x in self.problems(d)))
        d = policy_dict(rules=[{"id": "r", "match": {"role": "implementer", "attempt_min": 3, "attempt_max": 2},
                               "route": spec(cand("codex", "m"))}])
        self.assertTrue(any("can never match" in x for x in self.problems(d)))
        d = policy_dict(rules=[{"id": "r", "match": {"role": "tester"}, "route": spec(cand("codex", "m"))}])
        self.assertTrue(any("role" in x for x in self.problems(d)))

    def test_a_secret_looking_key_is_called_out(self):
        d = policy_dict()
        d["providers"]["codex"]["api_key"] = "x"
        self.assertTrue(any("secret" in x for x in self.problems(d)))

    def test_unreadable_and_malformed_files_fail_closed(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            with self.assertRaises(PolicyError) as cm:
                load_policy(Path(d) / "missing.json")
            self.assertIn("cannot read", str(cm.exception))
            (Path(d) / "bad.json").write_text("{not json", encoding="utf-8")
            with self.assertRaises(PolicyError) as cm:
                load_policy(Path(d) / "bad.json")
            self.assertIn("not valid JSON", str(cm.exception))
            (Path(d) / "list.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(PolicyError):
                load_policy(Path(d) / "list.json")

    def test_a_candidate_without_a_profile_entry_is_a_warning_not_an_error(self):
        d = policy_dict()
        del d["permission_profiles"]["review-readonly"]["codex"]
        self.assertTrue(any("no entry in profile" in w for w in validate_policy(d).warnings))

    def test_a_dead_rule_is_reported(self):
        d = policy_dict(rules=[
            {"id": "broad", "match": {"role": "implementer", "labels_any": ["a", "b"]}, "route": spec(cand("codex", "m1"))},
            {"id": "narrow", "match": {"role": "implementer", "labels_any": ["a"], "estimate_min": 2}, "route": spec(cand("codex", "m2"))},
            {"id": "other-role", "match": {"role": "verifier", "labels_any": ["a"]}, "route": spec(cand("codex", "m3"), profile="review-readonly")},
            {"id": "live", "match": {"role": "implementer", "labels_any": ["c"]}, "route": spec(cand("codex", "m4"))}])
        warnings = validate_policy(d).warnings
        self.assertEqual(len([w for w in warnings if "dead" in w]), 1, warnings)
        self.assertIn("rule narrow is dead", warnings[0])
        self.assertIn("broad", warnings[0])

    def test_escalation_ahead_of_a_general_rule_is_not_dead_but_the_reverse_is(self):
        general = {"id": "general", "match": {"role": "implementer"}, "route": spec(cand("codex", "m1"))}
        escalate = {"id": "escalate", "match": {"role": "implementer", "attempt_min": 2}, "route": spec(cand("codex", "m2"))}
        self.assertEqual(validate_policy(policy_dict(rules=[escalate, general])).warnings, [])
        self.assertTrue(validate_policy(policy_dict(rules=[general, escalate])).warnings)


class Selection(unittest.TestCase):
    """Precedence: the first matching rule in file order, else the role default; nothing is merged."""

    def test_the_default_applies_when_no_rule_matches(self):
        r = route(pol(), attrs(), "implementer", 1)
        self.assertEqual((r.rule, r.provider, r.model, r.effort), ("default:implementer", "codex", "gpt-a", "medium"))
        self.assertEqual((r.profile, r.budget_minutes, r.budget_usd), ("delivery", 60, None))
        self.assertFalse(r.held)

    def test_the_first_matching_rule_wins_even_when_a_later_one_is_more_specific(self):
        p = pol(rules=[
            {"id": "general-docs", "match": {"role": "implementer", "labels_any": ["docs"]}, "route": spec(cand("claude", "haiku"))},
            {"id": "docs-and-large", "match": {"role": "implementer", "labels_any": ["docs"], "estimate_min": 3},
             "route": spec(cand("codex", "gpt-big"))}])
        r = route(p, attrs(["docs"], 5), "implementer", 1)
        self.assertEqual((r.rule, r.model), ("general-docs", "haiku"))

    def test_a_rule_route_is_complete_it_is_not_merged_with_the_default(self):
        p = pol(rules=[{"id": "r", "match": {"role": "implementer", "labels_any": ["x"]},
                        "route": spec(cand("claude", "haiku"), minutes=10, usd=1.5)}])
        r = route(p, attrs(["x"]), "implementer", 1)
        self.assertEqual((r.budget_minutes, r.budget_usd, r.provider), (10, 1.5, "claude"))
        self.assertEqual([c.label for c in p.defaults["implementer"].candidates], ["codex/gpt-a", "claude/sonnet"])

    def test_match_keys_label_kind_repo_workstream_estimate(self):
        def rule(rid, **m):
            return {"id": rid, "match": {"role": "implementer", **m}, "route": spec(cand("claude", rid))}
        p = pol(rules=[rule("any", labels_any=["a", "b"]), rule("all", labels_all=["c", "d"]), rule("none", labels_none=["z"], labels_any=["n"]),
                       rule("kind", kind=["design", "verification"]), rule("repo", repo=["GuicedEE/BOM", "Other/*"]),
                       rule("ws", workstream="Verification"), rule("est", estimate_min=2, estimate_max=4)])
        pick = lambda **kw: route(p, attrs(**kw), "implementer", 1).rule          # noqa: E731
        self.assertEqual(pick(labels=["b"]), "any")
        self.assertEqual(pick(labels=["c"]), "default:implementer")                   # labels_all needs both
        self.assertEqual(pick(labels=["c", "d"]), "all")
        self.assertEqual(pick(labels=["n"]), "none")
        self.assertEqual(pick(labels=["n", "z"]), "default:implementer")
        self.assertEqual(pick(labels=["kind: design"]), "kind")                       # the board's own label form
        self.assertEqual(pick(labels=["kind:verification"]), "kind")
        self.assertEqual(pick(labels=["kind: design", "kind: verification"]), "default:implementer")   # several kinds: no match
        self.assertEqual(pick(repo="GuicedEE/BOM"), "repo")
        self.assertEqual(pick(repo="Other/thing"), "repo")
        self.assertEqual(pick(repo="GuicedEE/Services"), "default:implementer")
        self.assertEqual(pick(workstream="Verification"), "ws")
        self.assertEqual(pick(estimate=2), "est")
        self.assertEqual(pick(estimate=4), "est")
        self.assertEqual(pick(estimate=4.5), "default:implementer")
        self.assertEqual(pick(estimate=None), "default:implementer")                  # no estimate: no estimate rule matches

    def test_a_rule_for_another_role_never_applies(self):
        p = pol(rules=[{"id": "v", "match": {"role": "verifier", "labels_any": ["x"]}, "route": spec(cand("claude", "opus"), profile="review-readonly")}])
        self.assertEqual(route(p, attrs(["x"]), "implementer", 1).rule, "default:implementer")
        self.assertEqual(route(p, attrs(["x"]), "verifier", 1).rule, "v")

    def test_attempt_escalation_by_rule(self):
        p = pol(rules=[
            {"id": "esc3", "match": {"role": "implementer", "attempt_min": 3}, "route": spec(cand("codex", "gpt-a", "high"), minutes=120)},
            {"id": "esc2", "match": {"role": "implementer", "attempt_min": 2, "attempt_max": 2},
             "route": spec(cand("codex", "gpt-a", "high"), minutes=90)}])
        self.assertEqual(p.warnings, [])
        got = [(route(p, attrs(), "implementer", n).rule, route(p, attrs(), "implementer", n).effort) for n in (1, 2, 3, 7)]
        self.assertEqual(got, [("default:implementer", "medium"), ("esc2", "high"), ("esc3", "high"), ("esc3", "high")])
        self.assertEqual(route(p, attrs(), "implementer", 2).budget_minutes, 90)

    def test_no_model_named_means_the_clis_own_default(self):
        d = policy_dict()
        d["defaults"]["implementer"] = {"profile": "delivery", "budget": {"minutes": 5}, "candidates": [{"provider": "codex"}]}
        p = validate_policy(d)
        r = route(p, attrs(), "implementer", 1)
        self.assertIsNone(r.model)
        self.assertEqual(r.model_name, "default")
        self.assertEqual(model_id("codex", None), "codex:default")
        self.assertEqual(marker_attrs(r), " role=implementer provider=codex model=default rule=default:implementer")

    def test_the_route_carries_the_profile_entry_the_executor_turns_into_flags(self):
        r = route(pol(), attrs(), "implementer", 1)
        self.assertEqual(r.permission["sandbox"], "workspace-write")
        self.assertTrue(r.permission["network_access"])
        self.assertIn("rule default", r.why.replace("the implementer default (no rule matched)", "rule default"))

    def test_an_unknown_role_is_an_error(self):
        with self.assertRaises(ValueError):
            route(pol(), attrs(), "janitor", 1)


class Unavailability(unittest.TestCase):
    """Acceptance 3: an unavailable provider is skipped with a recorded reason; none available means held."""

    def test_an_unavailable_provider_is_skipped_with_its_reason(self):
        r = route(pol(), attrs(), "implementer", 1, Availability.fixed(codex=("not-logged-in", "codex login status said no")))
        self.assertEqual((r.provider, r.model), ("claude", "sonnet"))
        self.assertEqual([(s.provider, s.reason) for s in r.skipped], [("codex", "not-logged-in")])
        self.assertIn("codex login status said no", r.skipped[0].detail)
        self.assertIn("skipped 1", r.why)

    def test_every_health_reason(self):
        for reason in ("cli-missing", "not-logged-in", "model-not-accessible", "quota-exhausted"):
            r = route(pol(), attrs(), "implementer", 1, Availability.fixed(codex=reason))
            self.assertEqual(r.skipped[0].reason, reason)
            self.assertEqual(r.provider, "claude")

    def test_a_disabled_provider_is_skipped(self):
        d = policy_dict()
        d["providers"]["codex"]["enabled"] = False
        r = route(validate_policy(d), attrs(), "implementer", 1)
        self.assertEqual((r.provider, r.skipped[0].reason), ("claude", "provider-disabled"))

    def test_a_provider_without_an_approved_profile_entry_is_skipped_however_the_others_fail(self):
        d = policy_dict()
        d["permission_profiles"]["delivery"]["codex"]["approved"] = False
        r = route(validate_policy(d), attrs(), "implementer", 1)
        self.assertEqual((r.provider, r.skipped[0].reason), ("claude", "profile-not-approved"))
        r = route(validate_policy(d), attrs(), "implementer", 1, Availability.fixed(claude="cli-missing"))
        self.assertTrue(r.held)                              # codex is never used, whatever claude's state
        self.assertEqual([s.reason for s in r.skipped], ["profile-not-approved", "cli-missing"])
        d = policy_dict()
        del d["permission_profiles"]["delivery"]["codex"]
        r = route(validate_policy(d), attrs(), "implementer", 1)
        self.assertEqual(r.skipped[0].reason, "no-permission-profile")

    def test_when_no_provider_is_available_the_issue_is_held_with_every_reason(self):
        r = route(pol(), attrs(), "implementer", 1, Availability.fixed(codex="not-logged-in", claude="cli-missing"))
        self.assertTrue(r.held)
        self.assertIsNone(r.provider)
        self.assertEqual([(s.provider, s.reason) for s in r.skipped], [("codex", "not-logged-in"), ("claude", "cli-missing")])
        self.assertIn("not-logged-in", r.held_reason)
        self.assertIn("cli-missing", r.held_reason)
        ev = r.event_fields()
        self.assertEqual(set(ev), {"role", "attempt", "rule", "skipped", "reason"})
        self.assertEqual(r.label, "(held)")

    def test_a_fallback_never_changes_the_permission_profile(self):
        p = pol()
        first = route(p, attrs(), "implementer", 1)
        second = route(p, attrs(), "implementer", 1, Availability.fixed(codex="not-logged-in"))
        self.assertEqual(first.profile, second.profile)
        self.assertEqual(second.permission, p.profiles["delivery"]["claude"])     # claude's entry of the SAME profile
        self.assertEqual(first.budget_minutes, second.budget_minutes)

    def test_a_model_verdict_learned_while_running_skips_that_model_only(self):
        a = Availability()
        a.mark_model("codex", "gpt-a", "model-not-accessible", "refused")
        r = route(pol(), attrs(), "implementer", 1, a)
        self.assertEqual((r.provider, r.skipped[0].reason), ("claude", "model-not-accessible"))
        self.assertEqual(route(pol(), attrs(), "verifier", 1, a).provider, "codex")        # codex's other model is still fine

    def test_the_health_answer_is_asked_once_per_provider(self):
        calls = []
        a = Availability(lambda p: calls.append(p))
        for _ in range(3):
            route(pol(), attrs(), "implementer", 1, a)
        self.assertEqual(calls, ["codex"])
        a.refresh()
        route(pol(), attrs(), "implementer", 1, a)
        self.assertEqual(calls, ["codex", "codex"])


class Independence(unittest.TestCase):
    """Acceptance 4: the scenario author and verifier get a different model from the implementer whenever the policy allows."""

    def test_the_checking_side_avoids_the_models_the_doing_side_used(self):
        history = [rec("implementer", "claude", "opus")]
        r = route(pol(), attrs(), "scenario_author", 1, history=history)      # default list starts with claude/opus
        self.assertEqual((r.provider, r.model), ("codex", "gpt-b"))
        self.assertEqual(r.skipped, [])        # reordered by prefer_different_provider, not skipped

    def test_the_doing_side_avoids_the_models_the_checking_side_used(self):
        r = route(pol(), attrs(), "implementer", 1, history=[rec("scenario_author", "codex", "gpt-a")])
        self.assertEqual((r.provider, r.model), ("claude", "sonnet"))

    def test_a_collision_is_reported_as_independence_model(self):
        d = policy_dict()
        d["independence"]["prefer_different_provider"] = False
        r = route(validate_policy(d), attrs(), "scenario_author", 1, history=[rec("implementer", "claude", "opus")])
        self.assertEqual([(s.provider, s.model, s.reason) for s in r.skipped], [("claude", "opus", "independence-model")])
        self.assertIn("opus", r.skipped[0].detail)

    def test_the_same_model_at_another_effort_is_the_same_model(self):
        d = policy_dict()
        d["independence"]["prefer_different_provider"] = False
        d["defaults"]["scenario_author"] = spec(cand("claude", "opus", "high"), cand("codex", "gpt-b"))
        r = route(validate_policy(d), attrs(), "scenario_author", 1, history=[rec("implementer", "claude", "opus", "low")])
        self.assertEqual(r.model, "gpt-b")

    def test_both_checking_roles_may_share_a_model_and_both_doing_roles_may(self):
        r = route(pol(), attrs(), "verifier", 1, history=[rec("scenario_author", "codex", "gpt-b")])
        self.assertEqual(r.model, "gpt-b")
        r = route(pol(), attrs(), "diagnoser", 2, history=[rec("implementer", "codex", "gpt-a")])
        self.assertEqual(r.model, "gpt-a")

    def test_with_no_history_nothing_is_filtered(self):
        self.assertEqual(route(pol(), attrs(), "scenario_author", 1).model, "opus")

    def test_prefer_different_provider_tries_those_candidates_first(self):
        d = policy_dict()
        d["defaults"]["implementer"] = spec(cand("claude", "sonnet"), cand("codex", "gpt-a"))
        history = [rec("scenario_author", "claude", "opus")]
        self.assertEqual(route(validate_policy(d), attrs(), "implementer", 1, history=history).provider, "codex")
        d["independence"]["prefer_different_provider"] = False
        self.assertEqual(route(validate_policy(d), attrs(), "implementer", 1, history=history).provider, "claude")

    def test_single_provider_uses_a_different_model_when_there_is_one(self):
        d = policy_dict()
        d["providers"]["codex"]["enabled"] = False
        d["defaults"]["implementer"] = spec(cand("claude", "opus"), cand("claude", "sonnet"))
        r = route(validate_policy(d), attrs(), "implementer", 1, history=[rec("scenario_author", "claude", "opus")])
        self.assertEqual((r.provider, r.model), ("claude", "sonnet"))

    def test_single_provider_where_every_candidate_collides_is_held_naming_the_conflict(self):
        d = policy_dict()
        d["providers"]["codex"]["enabled"] = False
        d["defaults"]["implementer"] = spec(cand("claude", "opus"), cand("claude", "opus", "high"))
        r = route(validate_policy(d), attrs(), "implementer", 1, history=[rec("scenario_author", "claude", "opus")])
        self.assertTrue(r.held)
        self.assertEqual({s.reason for s in r.skipped if s.provider == "claude"}, {"independence-model"})
        self.assertIn("models in conflict: opus", r.held_reason)

    def test_escalation_steps_to_the_doing_sides_own_model_when_the_strongest_is_taken(self):
        d = policy_dict(rules=[{"id": "esc", "match": {"role": "implementer", "attempt_min": 3},
                                "route": spec(cand("claude", "opus", "high"), cand("claude", "sonnet", "high"))}])
        d["providers"]["codex"]["enabled"] = False
        r = route(validate_policy(d), attrs(), "implementer", 3, history=[rec("scenario_author", "claude", "opus")])
        self.assertEqual((r.rule, r.model, r.effort), ("esc", "sonnet", "high"))

    def test_require_provider_holds_in_the_single_provider_case_and_separates_otherwise(self):
        d = policy_dict()
        d["independence"]["require"] = "provider"
        history = [rec("scenario_author", "claude", "opus")]
        r = route(validate_policy(d), attrs(), "implementer", 1, history=history)
        self.assertEqual(r.provider, "codex")
        r = route(validate_policy(d), attrs(), "implementer", 1, Availability.fixed(codex="cli-missing"), history)
        self.assertTrue(r.held)
        self.assertIn("independence-provider", [s.reason for s in r.skipped])

    def test_history_from_before_routing_existed_is_ignored(self):
        comments = ["<!-- dark-factory:run issue=o/r#1 attempt=1 state=started -->"]
        self.assertEqual(collect_runs(comments, "o/r#1"), [])


class RecordedHistory(unittest.TestCase):
    KEY = "owner/repo#7"

    def test_marker_attributes_round_trip(self):
        r = route(pol(), attrs(), "implementer", 1)
        text = f"<!-- dark-factory:run issue={self.KEY} attempt=1 state=started{marker_attrs(r)} -->\nbody"
        self.assertIn("role=implementer provider=codex model=gpt-a effort=medium rule=default:implementer", text)
        got = collect_runs([text], self.KEY)
        self.assertEqual([(g.role, g.provider, g.model, g.effort, g.rule, g.source) for g in got],
                         [("implementer", "codex", "gpt-a", "medium", "default:implementer", "run")])

    def test_only_started_run_and_repair_markers_and_route_markers_count(self):
        c = [f"<!-- dark-factory:run issue={self.KEY} attempt=1 state=started role=implementer provider=codex model=m1 -->",
             f"<!-- dark-factory:run issue={self.KEY} attempt=1 state=finished outcome=review -->",
             f"<!-- dark-factory:repair issue={self.KEY} attempt=1 run=1 state=started role=diagnoser provider=claude model=m2 -->",
             f"<!-- dark-factory:repair issue={self.KEY} attempt=1 run=1 result=fixed -->",
             f"<!-- dark-factory:route issue={self.KEY} role=scenario_author provider=claude model=m3 -->",
             "<!-- dark-factory:run issue=other/repo#1 attempt=1 state=started role=implementer provider=codex model=zz -->",
             f"<!-- dark-factory:route issue={self.KEY} role=bogus provider=claude model=m4 -->"]
        self.assertEqual([(g.role, g.model, g.source) for g in collect_runs(c, self.KEY)],
                         [("implementer", "m1", "run"), ("diagnoser", "m2", "repair"), ("scenario_author", "m3", "route")])

    def test_the_attempt_number_counts_started_runs_and_started_repairs(self):
        self.assertEqual(routing_attempt([], self.KEY), 1)
        run1 = f"<!-- dark-factory:run issue={self.KEY} attempt=1 state=started -->"
        fin1 = f"<!-- dark-factory:run issue={self.KEY} attempt=1 state=finished outcome=review -->"
        rep1 = f"<!-- dark-factory:repair issue={self.KEY} attempt=1 run=1 state=started -->"
        rep1r = f"<!-- dark-factory:repair issue={self.KEY} attempt=1 run=1 result=failed -->"
        esc = f"<!-- dark-factory:repair-escalated issue={self.KEY} attempts=1 limit=1 reason=exhausted -->"
        other = "<!-- dark-factory:run issue=other/x#1 attempt=1 state=started -->"
        self.assertEqual(routing_attempt([run1, fin1], self.KEY), 2)
        self.assertEqual(routing_attempt([run1, fin1, rep1, rep1r], self.KEY), 3)       # a repair attempt is at least attempt 2
        self.assertEqual(routing_attempt([run1, fin1, rep1, rep1r, esc, other], self.KEY), 3)   # not reset by an escalation
        self.assertEqual(routing_attempt(["\n".join([run1, fin1, rep1])], self.KEY), 3)          # one comment holding several markers

    def test_values_cannot_break_out_of_the_comment(self):
        r = Route("implementer", 1, "r-->x", "delivery", 1, None, "co dex", "m\n-->odel", "e>f")
        m = format_route_marker(self.KEY, r)
        self.assertEqual(m.count("-->"), 1)
        self.assertTrue(m.endswith("-->"))
        self.assertNotIn("\n", m)

    def test_the_route_marker_names_the_fallback(self):
        r = route(pol(), attrs(), "implementer", 2, Availability.fixed(codex="cli-missing"))
        m = format_route_marker(self.KEY, r, fallback_from="codex/gpt-a")
        self.assertIn("attempt=2 role=implementer provider=claude model=sonnet", m)
        self.assertIn("fallback_from=codex/gpt-a", m)


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = rt.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_check_the_example(self):
        code, out, _ = self.run_cli("check", str(DOCS / "routing.example.json"))
        self.assertEqual(code, 0)
        self.assertIn("valid", out)

    def test_check_a_broken_policy_exits_2_with_the_problems(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            p = Path(d) / "p.json"
            data = policy_dict()
            data["defaults"]["implementer"]["candidates"][0]["provider"] = "gemini"
            p.write_text(json.dumps(data), encoding="utf-8")
            code, _, err = self.run_cli("check", str(p))
        self.assertEqual(code, 2)
        self.assertIn("gemini", err)

    def test_route_explains_a_decision_and_exits_1_when_held(self):
        ex = str(DOCS / "routing.example.json")
        code, out, _ = self.run_cli("route", ex, "--role", "implementer", "--label", "agent-docs-only")
        data = json.loads(out)
        self.assertEqual((code, data["rule"]), (0, "implementer-docs-only"))
        self.assertEqual(data["provider"], "claude")           # the example's delivery entry for codex is not approved
        code, out, _ = self.run_cli("route", ex, "--role", "implementer", "--unavailable", "claude", "--unavailable", "codex")
        self.assertEqual(code, 1)
        self.assertTrue(json.loads(out)["held"])


if __name__ == "__main__":
    unittest.main()
