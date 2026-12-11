"""docs/routing.example.json must parse and use only the keys documented in docs/routing.md.

The documented keys are read from the tables of docs/routing.md itself, so the document and the example cannot
drift apart. No network, no git, standard library only.
"""
import json
import re
import unittest
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
ROLES = ("implementer", "scenario_author", "verifier", "diagnoser")
SECRET_WORDS = ("key", "token", "secret", "password", "credential")
BYPASS = ("bypass", "skip-permissions", "danger", "yolo")


def doc_text() -> str:
    return (DOCS / "routing.md").read_text(encoding="utf-8")


def table_keys(md: str, heading: str, occurrence: int = 0) -> set[str]:
    """First-column backticked names of the table that follows the heading (or the nth table after it)."""
    lines = md.splitlines()
    start = next(i for i, l in enumerate(lines) if l.strip() == heading)
    tables, i = [], start + 1
    while i < len(lines) and not lines[i].startswith("#"):
        if lines[i].startswith("|") and i + 1 < len(lines) and re.match(r"^\|\s*-", lines[i + 1]):
            keys, j = set(), i + 2
            while j < len(lines) and lines[j].startswith("|"):
                m = re.match(r"^\|\s*`([^`]+)`", lines[j])
                if m:
                    keys.add(m.group(1))
                j += 1
            tables.append(keys)
            i = j
        else:
            i += 1
    return tables[occurrence]


class DocumentedKeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.md = doc_text()
        cls.policy = json.loads((DOCS / "routing.example.json").read_text(encoding="utf-8"))
        cls.top = table_keys(cls.md, "### Top-level keys")
        cls.provider = table_keys(cls.md, "### Provider keys")
        cls.independence = table_keys(cls.md, "### Independence keys")
        cls.rule = table_keys(cls.md, "### Rule keys")
        cls.match = table_keys(cls.md, "### Match keys")
        cls.route = table_keys(cls.md, "### Route keys")
        cls.candidate = table_keys(cls.md, "### Candidate keys")
        cls.entry_common = table_keys(cls.md, "### Profile entry keys", 0)
        cls.entry = {"claude": table_keys(cls.md, "### Profile entry keys", 1) | cls.entry_common,
                     "codex": table_keys(cls.md, "### Profile entry keys", 2) | cls.entry_common,
                     "freehand": table_keys(cls.md, "### Profile entry keys", 3) | cls.entry_common}

    def test_documented_tables_were_found(self):
        for name in ("top", "provider", "independence", "rule", "match", "route", "candidate"):
            self.assertTrue(getattr(self, name), f"no keys read for {name}")
        self.assertIn("role", self.match)
        self.assertIn("attempt_min", self.match)

    def test_top_level(self):
        self.assertEqual(set(self.policy) - self.top, set())
        self.assertEqual(self.top - set(self.policy), set())
        self.assertEqual(self.policy["version"], 1)

    def test_providers(self):
        for name, p in self.policy["providers"].items():
            self.assertEqual(set(p) - self.provider, set(), name)
            self.assertIn(p["cli"], ("claude", "codex", "freehand"))
            self.assertEqual(p["login"], "actions-secret" if p["cli"] == "freehand" else "cli-login")
            self.assertIsInstance(p.get("enabled", True), bool)

    def test_independence(self):
        ind = self.policy["independence"]
        self.assertEqual(set(ind) - self.independence, set())
        self.assertIn(ind["require"], ("model", "provider"))
        self.assertIsInstance(ind["prefer_different_provider"], bool)

    def test_profiles(self):
        profiles = self.policy["permission_profiles"]
        self.assertTrue(profiles)
        for pname, by_provider in profiles.items():
            for prov, e in by_provider.items():
                self.assertIn(prov, self.policy["providers"], f"{pname}: undeclared provider {prov}")
                cli = self.policy["providers"][prov]["cli"]
                self.assertEqual(set(e) - self.entry[cli], set(), f"{pname}/{prov}")
                self.assertIsInstance(e["approved"], bool)
                if cli == "freehand":
                    self.assertEqual(e["isolation"], "ephemeral-github-hosted-runner")
                    self.assertFalse(e["approved"], "the Freehand profile ships unapproved")
                elif cli == "claude":
                    self.assertEqual(e["permission_mode"], "dontAsk")
                    self.assertLessEqual(set(e["tool_profiles"]), {"git", "gh", "python", "maven"})
                else:
                    self.assertIn(e["sandbox"], ("read-only", "workspace-write"))
                    self.assertEqual(e["approval_policy"], "never")
                    self.assertIsInstance(e["network_access"], bool)
                    if e["sandbox"] == "read-only":
                        self.assertFalse(e["network_access"])

    def check_route(self, route: dict, where: str):
        self.assertEqual(set(route) - self.route, set(), where)
        self.assertEqual({"profile", "budget", "candidates"} - set(route), set(), where)
        self.assertIn(route["profile"], self.policy["permission_profiles"], where)
        budget = route["budget"]
        self.assertEqual(set(budget) - {"usd", "minutes"}, set(), where)
        self.assertGreater(budget["minutes"], 0, where)
        if "usd" in budget:
            self.assertGreater(budget["usd"], 0, where)
        self.assertTrue(route["candidates"], where)
        seen = set()
        for c in route["candidates"]:
            self.assertEqual(set(c) - self.candidate, set(), where)
            self.assertEqual({"provider", "model", "effort"} - set(c), set(), where)
            self.assertIn(c["provider"], self.policy["providers"], where)
            self.assertTrue(c["model"] and c["effort"], where)
            self.assertNotIn((c["provider"], c["model"]), seen, f"{where}: duplicate candidate")
            seen.add((c["provider"], c["model"]))
            # a candidate whose provider has no entry would always be skipped as no-permission-profile
            self.assertIn(c["provider"], self.policy["permission_profiles"][route["profile"]], where)

    def test_defaults_cover_every_role(self):
        self.assertEqual(set(self.policy["defaults"]), set(ROLES))
        for role, route in self.policy["defaults"].items():
            self.check_route(route, f"default:{role}")

    def test_rules(self):
        ids = [r["id"] for r in self.policy["rules"]]
        self.assertEqual(len(ids), len(set(ids)), "rule ids must be unique")
        for r in self.policy["rules"]:
            self.assertEqual(set(r) - self.rule, set(), r["id"])
            self.assertEqual({"id", "match", "route"} - set(r), set(), r["id"])
            m = r["match"]
            self.assertEqual(set(m) - self.match, set(), r["id"])
            self.assertIn(m["role"], ROLES, r["id"])
            self.assertGreaterEqual(len(m), 2, f"{r['id']}: a rule needs more than a role")
            for k in ("labels_any", "labels_all", "labels_none", "repo"):
                if k in m:
                    self.assertIsInstance(m[k], list, r["id"])
                    self.assertTrue(all(isinstance(x, str) for x in m[k]), r["id"])
            for k in ("kind", "workstream"):
                if k in m:
                    self.assertIsInstance(m[k], (str, list), r["id"])
            for k in ("attempt_min", "attempt_max"):
                if k in m:
                    self.assertIsInstance(m[k], int, r["id"])
                    self.assertGreaterEqual(m[k], 1, r["id"])
            for lo, hi in (("attempt_min", "attempt_max"), ("estimate_min", "estimate_max")):
                if lo in m and hi in m:
                    self.assertLessEqual(m[lo], m[hi], r["id"])
            self.check_route(r["route"], r["id"])

    def test_every_documented_match_key_and_role_is_exercised(self):
        used = {k for r in self.policy["rules"] for k in r["match"]}
        # labels_all and estimate_max are documented but the example has no use for them
        self.assertEqual(self.match - used, {"labels_all", "estimate_max"})
        self.assertEqual({r["match"]["role"] for r in self.policy["rules"]} - set(ROLES), set())
        self.assertEqual({"implementer", "scenario_author", "diagnoser"} - {r["match"]["role"] for r in self.policy["rules"]}, set())

    def test_rule_order_puts_escalation_first(self):
        ids = [r["id"] for r in self.policy["rules"]]
        late = [i for i, r in enumerate(self.policy["rules"]) if "attempt_min" in r["match"]]
        other = [i for i, r in enumerate(self.policy["rules"]) if "attempt_min" not in r["match"]]
        self.assertTrue(max(late) < min(other), ids)

    def test_no_secrets_and_no_bypass_anywhere(self):
        def walk(node, path=""):
            if isinstance(node, dict):
                for k, v in node.items():
                    low = k.lower()
                    self.assertFalse(any(w in low for w in SECRET_WORDS), f"{path}/{k} looks like a secret field")
                    self.assertFalse(any(b in low for b in BYPASS), f"{path}/{k} looks like a bypass setting")
                    walk(v, f"{path}/{k}")
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, f"{path}[{i}]")
            elif isinstance(node, str):
                self.assertNotIn("dangerously", node.lower(), path)
                self.assertNotIn("danger-full-access", node.lower(), path)
                self.assertNotIn("bypassPermissions", node, path)
        walk(self.policy)

    def test_doc_states_the_required_rules(self):
        md = self.md
        for needle in ("first** rule", "never fall back to a weaker permission set", "route_held",
                       "CODEX_API_KEY", "single provider", "model_not_in_accessible_catalog", "measured"):
            self.assertIn(needle.lower(), md.lower(), needle)


if __name__ == "__main__":
    unittest.main()
