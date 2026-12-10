"""darkfactory.runners (DarkFactory#14): the runner decision against a fake API. No network, no GitHub, no runner."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from darkfactory import runners
from darkfactory.runners import LookupUnavailable, decide, runner_from_env

REPO = "GuicedEE/DarkFactory"
REPO_PATH = f"/repos/{REPO}/actions/runners"
ORG_PATH = "/orgs/GuicedEE/actions/runners"
PREFERRED = ["self-hosted", "linux", "x64", "factory"]


def runner(rid, labels, status="online", busy=False):
    return {"id": rid, "name": f"r{rid}", "status": status, "busy": busy, "os": "linux",
            "labels": [{"id": i, "name": n, "type": "custom" if i > 2 else "read-only"} for i, n in enumerate(labels)]}


class FakeApi:
    """A fake `gh api`: maps a scope to its runners (paged like GitHub) or to an HTTP status that fails."""

    def __init__(self, repo=None, org=None, per_page=None):
        self.scopes = {REPO_PATH: repo if repo is not None else [], ORG_PATH: org if org is not None else []}
        self.calls = []
        self.per_page = per_page

    def __call__(self, path):
        self.calls.append(path)
        scope, _, query = path.partition("?")
        params = dict(p.split("=") for p in query.split("&"))
        data = self.scopes[scope]
        if isinstance(data, int):
            raise LookupUnavailable(scope, data)
        size = self.per_page or int(params["per_page"])
        page = int(params["page"])
        return {"total_count": len(data), "runners": data[(page - 1) * size: page * size]}


class DecisionTests(unittest.TestCase):
    def test_online_matching_runner_chooses_self_hosted(self):
        api = FakeApi(org=[runner(1, PREFERRED)])
        d = decide(PREFERRED, "auto", api, REPO)
        self.assertEqual((d.kind, d.runs_on, d.lookup), ("self-hosted", tuple(PREFERRED), "ok"))
        self.assertEqual((d.matching, d.busy), (1, 0))
        self.assertIn("self-hosted runner", d.reason)

    def test_no_matching_runner_falls_back_to_hosted(self):
        for case, repo, org in (("none at all", [], []),
                                ("offline", [runner(1, PREFERRED, status="offline")], []),
                                ("missing a label", [], [runner(2, ["self-hosted", "linux", "x64"])]),
                                ("other labels", [], [runner(3, ["self-hosted", "windows", "x64", "factory"])])):
            with self.subTest(case):
                d = decide(PREFERRED, "auto", FakeApi(repo=repo, org=org), REPO)
                self.assertEqual((d.kind, d.runs_on, d.lookup), ("github-hosted", ("ubuntu-latest",), "ok"))
                self.assertIn("falling back", d.reason)

    def test_labels_are_a_subset_match_and_case_insensitive(self):
        extra = runner(1, ["self-hosted", "Linux", "X64", "factory", "gpu", "extra"])
        self.assertEqual(decide(PREFERRED, "auto", FakeApi(org=[extra]), REPO).kind, "self-hosted")
        self.assertTrue(runners.matches(extra, ["self-hosted"]))
        self.assertFalse(runners.matches(extra, ["self-hosted", "arm64"]))
        self.assertFalse(runners.matches({"status": "online"}, ["self-hosted"]))
        self.assertFalse(runners.matches({"status": "online", "labels": "nonsense"}, ["self-hosted"]))

    def test_self_hosted_label_is_added_when_left_out(self):
        api = FakeApi(org=[runner(1, ["self-hosted", "factory"])])
        d = decide(["factory"], "auto", api, REPO)
        self.assertEqual((d.kind, d.runs_on), ("self-hosted", ("self-hosted", "factory")))

    def test_hosted_runner_labels_are_not_mistaken_for_a_self_hosted_one(self):
        d = decide(["ubuntu-latest"], "auto", FakeApi(org=[runner(1, ["self-hosted", "linux"])]), REPO)
        self.assertEqual(d.kind, "github-hosted")   # ubuntu-latest is no label of a self-hosted runner

    def test_repository_and_organisation_scopes_are_both_listed(self):
        api = FakeApi(repo=[runner(1, PREFERRED)], org=[])
        self.assertEqual(decide(PREFERRED, "auto", api, REPO).kind, "self-hosted")
        self.assertTrue(any(c.startswith(ORG_PATH) for c in api.calls))
        self.assertTrue(any(c.startswith(REPO_PATH) for c in api.calls))

    def test_the_same_runner_at_both_scopes_is_counted_once(self):
        r = runner(7, PREFERRED)
        d = decide(PREFERRED, "auto", FakeApi(repo=[r], org=[r]), REPO)
        self.assertEqual(d.matching, 1)

    def test_paging_reaches_a_runner_on_a_later_page(self):
        many = [runner(i, ["self-hosted", "windows"]) for i in range(1, 8)] + [runner(99, PREFERRED)]
        api = FakeApi(org=many, per_page=3)
        # the fake serves three per page whatever per_page says, so a short page does not end the listing early
        found = runners.list_runners(api, ORG_PATH)
        self.assertEqual(len(found), 8)
        self.assertEqual([c.split("?")[1] for c in api.calls], ["per_page=100&page=1", "per_page=100&page=2", "per_page=100&page=3"])

    def test_paging_stops_on_an_empty_page_and_on_the_page_limit(self):
        self.assertEqual(runners.list_runners(lambda p: {"runners": []}, ORG_PATH), [])
        pages = []

        def endless(path):
            pages.append(path)
            return {"total_count": 10 ** 6, "runners": [runner(len(pages) * 1000 + i, ["x"]) for i in range(runners.PER_PAGE)]}
        runners.list_runners(endless, ORG_PATH)
        self.assertEqual(len(pages), runners.MAX_PAGES)

    def test_a_match_on_page_two_is_found(self):
        page1 = [runner(i, ["self-hosted", "windows"]) for i in range(runners.PER_PAGE)]
        api = FakeApi(org=page1 + [runner(500, PREFERRED)])
        self.assertEqual(decide(PREFERRED, "auto", api, REPO).kind, "self-hosted")
        self.assertTrue(any(c.endswith("page=2") for c in api.calls))

    def test_busy_runners_still_count_and_are_reported(self):
        d = decide(PREFERRED, "auto", FakeApi(org=[runner(1, PREFERRED, busy=True)]), REPO)
        self.assertEqual((d.kind, d.matching, d.busy), ("self-hosted", 1, 1))
        self.assertIn("queues", d.reason)
        d = decide(PREFERRED, "auto", FakeApi(org=[runner(1, PREFERRED, busy=True), runner(2, PREFERRED)]), REPO)
        self.assertEqual((d.matching, d.busy), (2, 1))
        self.assertNotIn("queues", d.reason)
        self.assertIn("1 idle", d.reason)

    def test_auto_without_labels_is_hosted_and_does_not_call_the_api(self):
        api = FakeApi()
        d = decide([], "auto", api, REPO)
        self.assertEqual((d.kind, d.lookup, api.calls), ("github-hosted", "skipped", []))
        self.assertIn("DARK_FACTORY_RUNNER_LABELS", d.reason)


class ForcedModeTests(unittest.TestCase):
    def test_hosted_mode_ignores_an_online_runner_and_the_api(self):
        api = FakeApi(org=[runner(1, PREFERRED)])
        d = decide(PREFERRED, "hosted", api, REPO)
        self.assertEqual((d.kind, d.runs_on, d.lookup, api.calls), ("github-hosted", ("ubuntu-latest",), "skipped", []))

    def test_self_hosted_mode_uses_the_labels_when_one_is_online(self):
        d = decide(PREFERRED, "self-hosted", FakeApi(org=[runner(1, PREFERRED)]), REPO)
        self.assertEqual((d.kind, d.runs_on, d.warning), ("self-hosted", tuple(PREFERRED), ""))

    def test_self_hosted_mode_never_falls_back_and_warns_when_none_is_online(self):
        d = decide(PREFERRED, "self-hosted", FakeApi(), REPO)
        self.assertEqual((d.kind, d.runs_on, d.lookup), ("self-hosted", tuple(PREFERRED), "ok"))
        self.assertIn("no online self-hosted runner", d.warning)
        self.assertIn("never falls back", d.warning)

    def test_self_hosted_mode_survives_a_failed_lookup_and_a_missing_token(self):
        for lookup in (FakeApi(repo=403, org=403), None):
            d = decide(PREFERRED, "self-hosted", lookup, REPO)
            self.assertEqual((d.kind, d.runs_on, d.lookup), ("self-hosted", tuple(PREFERRED), "unavailable"))
            self.assertIn("not known", d.reason)
            self.assertTrue(d.warning)

    def test_self_hosted_mode_without_labels_asks_for_any_self_hosted_runner(self):
        d = decide([], "self-hosted", FakeApi(org=[runner(1, ["self-hosted"])]), REPO)
        self.assertEqual((d.kind, d.runs_on), ("self-hosted", ("self-hosted",)))

    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            decide(PREFERRED, "sometimes", FakeApi(), REPO)


class LookupFailureTests(unittest.TestCase):
    def test_forbidden_degrades_to_hosted_and_says_why(self):
        d = decide(PREFERRED, "auto", FakeApi(repo=403, org=403), REPO)
        self.assertEqual((d.kind, d.lookup), ("github-hosted", "unavailable"))
        self.assertIn("HTTP 403", d.reason)
        self.assertIn("assume-online is not set", d.reason)
        self.assertIn("docs/actions.md", d.warning)

    def test_no_token_degrades_to_hosted(self):
        d = decide(PREFERRED, "auto", None, REPO)
        self.assertEqual((d.kind, d.lookup), ("github-hosted", "unavailable"))
        self.assertIn("no token", d.reason)

    def test_assume_online_uses_the_configured_labels_when_the_lookup_fails(self):
        d = decide(PREFERRED, "auto", FakeApi(repo=403, org=403), REPO, assume_online=True)
        self.assertEqual((d.kind, d.runs_on, d.lookup), ("self-hosted", tuple(PREFERRED), "unavailable"))
        self.assertIn("assume-online", d.reason)
        self.assertEqual(decide(PREFERRED, "auto", None, REPO, assume_online=True).kind, "self-hosted")

    def test_assume_online_does_not_override_a_successful_lookup_that_found_nothing(self):
        d = decide(PREFERRED, "auto", FakeApi(), REPO, assume_online=True)
        self.assertEqual((d.kind, d.lookup), ("github-hosted", "ok"))

    def test_one_scope_failing_still_uses_a_match_from_the_other(self):
        d = decide(PREFERRED, "auto", FakeApi(repo=[runner(1, PREFERRED)], org=403), REPO)
        self.assertEqual((d.kind, d.lookup), ("self-hosted", "ok"))

    def test_one_scope_failing_and_no_match_is_unavailable_not_none(self):
        d = decide(PREFERRED, "auto", FakeApi(repo=[], org=403), REPO)
        self.assertEqual((d.kind, d.lookup), ("github-hosted", "unavailable"))
        self.assertEqual(decide(PREFERRED, "auto", FakeApi(repo=[], org=403), REPO, assume_online=True).kind, "self-hosted")

    def test_a_malformed_response_is_a_failed_lookup(self):
        def bad(path):
            return {"runners": "nope"}
        d = decide(PREFERRED, "auto", bad, REPO)
        self.assertEqual((d.kind, d.lookup), ("github-hosted", "unavailable"))

    def test_gh_lookup_keeps_only_the_status_of_a_failure(self):
        def run(argv, **kw):
            self.assertEqual(argv, ["gh", "api", "/orgs/o/actions/runners?per_page=100&page=1"])
            return subprocess.CompletedProcess(argv, 1, "", "gh: Resource not accessible by integration (HTTP 403)\n")
        with self.assertRaises(LookupUnavailable) as cm:
            runners.gh_lookup("/orgs/o/actions/runners?per_page=100&page=1", run=run)
        self.assertEqual(cm.exception.status, 403)
        self.assertNotIn("integration", str(cm.exception))
        ok = runners.gh_lookup("/x", run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, '{"runners": []}', ""))
        self.assertEqual(ok, {"runners": []})
        with self.assertRaises(LookupUnavailable):
            runners.gh_lookup("/x", run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "[]", ""))
        with self.assertRaises(LookupUnavailable):
            runners.gh_lookup("/x", run=lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError("gh")))


class LabelParsingTests(unittest.TestCase):
    def test_json_array_comma_list_and_blank(self):
        self.assertEqual(runners.parse_labels('["self-hosted", "linux"]'), ["self-hosted", "linux"])
        self.assertEqual(runners.parse_labels("self-hosted, linux ,Linux"), ["self-hosted", "linux"])
        self.assertEqual(runners.parse_labels("[]"), [])
        self.assertEqual(runners.parse_labels("  "), [])
        self.assertEqual(runners.parse_labels(None), [])

    def test_bad_labels_are_refused(self):
        for bad in ("[1, 2]", '{"a": 1}', "[unterminated"):
            with self.assertRaises(ValueError):
                runners.parse_labels(bad)

    def test_the_input_wins_over_the_variable(self):
        self.assertEqual(runners.preferred_labels('["a"]', '["b"]'), ["a"])
        self.assertEqual(runners.preferred_labels("[]", '["b"]'), ["b"])
        self.assertEqual(runners.preferred_labels("", ""), [])


class ChooseCommandTests(unittest.TestCase):
    def run_choose(self, env, lookup=None):
        with tempfile.TemporaryDirectory() as d:
            files = {k: os.path.join(d, k) for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")}
            lines = []
            rc = runners.choose({**files, "DF_REPOSITORY": REPO, **env}, lookup=lookup, out=lines.append)
            out = Path(files["GITHUB_OUTPUT"]).read_text() if os.path.exists(files["GITHUB_OUTPUT"]) else ""
            return rc, dict(l.split("=", 1) for l in out.splitlines()), lines

    def test_outputs_for_a_self_hosted_choice(self):
        rc, out, lines = self.run_choose({"DF_RUNNER_LABELS_INPUT": '["self-hosted","linux"]'}, FakeApi(org=[runner(1, ["self-hosted", "linux"])]))
        self.assertEqual(rc, 0)
        self.assertEqual(out["runs-on"], '["self-hosted","linux"]')
        self.assertEqual((out["kind"], out["labels"], out["lookup"]), ("self-hosted", "self-hosted,linux", "ok"))
        self.assertNotIn("\n", out["reason"])

    def test_the_variable_is_used_when_the_input_is_empty(self):
        rc, out, _ = self.run_choose({"DF_RUNNER_LABELS_INPUT": "[]", "DF_RUNNER_LABELS_VAR": '["self-hosted","factory"]'},
                                     FakeApi(org=[runner(1, ["self-hosted", "factory"])]))
        self.assertEqual((rc, out["kind"]), (0, "self-hosted"))

    def test_default_is_hosted_with_no_labels_and_no_token(self):
        rc, out, _ = self.run_choose({})
        self.assertEqual((rc, out["runs-on"], out["kind"]), (0, '["ubuntu-latest"]', "github-hosted"))

    def test_no_token_means_no_lookup(self):
        rc, out, lines = self.run_choose({"DF_RUNNER_LABELS_INPUT": '["self-hosted"]', "GH_TOKEN": ""})
        self.assertEqual((rc, out["kind"], out["lookup"]), (0, "github-hosted", "unavailable"))
        rc, out, lines = self.run_choose({"DF_RUNNER_LABELS_INPUT": '["self-hosted"]', "DF_ASSUME_ONLINE": "true"})
        self.assertEqual((rc, out["kind"]), (0, "self-hosted"))
        self.assertTrue(any(l.startswith("::warning") for l in lines))

    def test_bad_labels_degrade_in_auto_and_fail_a_forced_mode(self):
        rc, out, lines = self.run_choose({"DF_RUNNER_LABELS_INPUT": "[1]"})
        self.assertEqual((rc, out["kind"]), (0, "github-hosted"))
        rc, out, lines = self.run_choose({"DF_RUNNER_LABELS_INPUT": "[1]", "DF_RUNNER_MODE": "self-hosted"})
        self.assertEqual(rc, 2)
        self.assertEqual(out, {})
        rc, _, lines = self.run_choose({"DF_RUNNER_MODE": "nonsense"})
        self.assertEqual(rc, 2)
        self.assertTrue(any(l.startswith("::error") for l in lines))

    def test_the_token_value_is_never_printed(self):
        secret = "ghs_not_a_real_token_value"
        rc, out, lines = self.run_choose({"GH_TOKEN": secret, "DF_RUNNER_LABELS_INPUT": '["self-hosted"]'}, FakeApi(repo=403, org=403))
        self.assertNotIn(secret, " ".join(lines) + " ".join(out.values()))


class RunnerInfoTests(unittest.TestCase):
    def test_actual_environment_wins_over_the_decision(self):
        info = runner_from_env({"RUNNER_ENVIRONMENT": "self-hosted", "DF_RUNNER_KIND": "github-hosted",
                                "DF_RUNNER_LABELS": "self-hosted,linux", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64"})
        self.assertEqual((info.kind, info.labels, info.os, info.arch), ("self-hosted", ("self-hosted", "linux"), "Linux", "X64"))
        self.assertEqual(info.marker_attrs(), " runner=self-hosted runner_labels=self-hosted,linux runner_os=Linux runner_arch=X64")
        self.assertEqual(info.event_fields(), {"runner": "self-hosted", "runner_labels": ["self-hosted", "linux"],
                                               "runner_os": "Linux", "runner_arch": "X64"})

    def test_the_decision_is_used_when_the_runner_says_nothing(self):
        info = runner_from_env({"DF_RUNNER_KIND": "github-hosted", "DF_RUNNER_LABELS": "ubuntu-latest"})
        self.assertEqual((info.kind, info.labels, info.os), ("github-hosted", ("ubuntu-latest",), ""))
        self.assertEqual(info.marker_attrs(), " runner=github-hosted runner_labels=ubuntu-latest")

    def test_a_local_run_has_no_runner_info(self):
        self.assertIsNone(runner_from_env({}))
        self.assertIsNone(runner_from_env({"RUNNER_ENVIRONMENT": "elsewhere"}))

    def test_marker_values_cannot_end_the_comment(self):
        info = runner_from_env({"RUNNER_ENVIRONMENT": "self-hosted", "DF_RUNNER_LABELS": "a b,c>d", "RUNNER_OS": "Linux -->"})
        attrs = info.marker_attrs()
        self.assertNotIn(">", attrs)
        self.assertNotIn(" b", attrs.replace("runner_", ""))


if __name__ == "__main__":
    unittest.main()
