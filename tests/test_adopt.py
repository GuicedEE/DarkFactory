"""darkfactory.adopt (DarkFactory#16): init on a scratch directory and the adoption checker on fixtures.
No network, no GitHub, no git: the API is a FakeClient and init is run with subprocess disabled."""
import base64
import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from darkfactory import __main__ as dispatcher
from darkfactory import actions, adopt
from darkfactory.adopt import APP_ID, APP_SLUG, FAIL, PASS, UNKNOWN, InitOptions, Response
from darkfactory.router import load_policy

ROOT = Path(__file__).resolve().parent.parent
REPO = "Acme/widgets"
BRANCH = "main"
EXPECTED_FILES = {".github/workflows/dark-factory.yml", ".github/ISSUE_TEMPLATE/dark-factory.md", "factory/routing.json",
                  "factory/plan.json", "factory/README.md", "factory/.adopt-manifest.json"}


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class InitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # init must never run a process (no git, no gh): any subprocess.run is a test failure
        patcher = mock.patch("subprocess.run", side_effect=AssertionError("init must not run a process"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_init(self, *extra, target=None):
        out: list[str] = []
        code = adopt.main(["init", str(target or self.root), *extra], out=out.append)
        return code, "\n".join(out)

    def test_writes_the_files_and_only_those(self):
        code, out = self.run_init("--board", "7", "--board-owner", "Acme", "--tracking-issue", "3", "--darkfactory-ref", "a" * 40)
        self.assertEqual(code, 0)
        self.assertEqual(set(tree(self.root)), EXPECTED_FILES)
        for path in EXPECTED_FILES:
            self.assertRegex(out, rf"created\s+{path}")
        self.assertFalse((self.root / ".git").exists())

    def test_second_run_changes_nothing(self):
        args = ("--board", "7", "--board-owner", "Acme", "--tracking-issue", "3")
        self.run_init(*args)
        before = tree(self.root)
        mtimes = {p: (self.root / p).stat().st_mtime_ns for p in before}
        code, out = self.run_init(*args)
        self.assertEqual(code, 0)
        self.assertEqual(tree(self.root), before)
        self.assertEqual({p: (self.root / p).stat().st_mtime_ns for p in before}, mtimes)
        self.assertIn("nothing changed", out)
        for path in EXPECTED_FILES:
            self.assertRegex(out, rf"unchanged\s+{path}")
        self.assertNotIn("created", out)

    def test_caller_has_board_owner_tracking_issue_and_pinned_ref(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        self.run_init("--board", "7", "--board-owner", "Acme", "--tracking-issue", "3", "--darkfactory-ref", sha,
                      "--runner-labels", "self-hosted,linux,x64")
        text = (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8")
        self.assertIn("      board: 7\n", text)
        self.assertIn("      board-owner: Acme\n", text)
        self.assertIn(f"drive-board.yml@{sha}\n", text)
        self.assertIn(f"      darkfactory-ref: {sha}\n", text)
        self.assertIn('      tracking-issue: "3"', text)
        self.assertIn("""      runner-labels: '["self-hosted", "linux", "x64"]'""", text)
        self.assertEqual(actions.check_caller(text), [])
        self.assertNotIn("board: 13", text)
        self.assertNotIn("# tracking-issue", text)

    def test_init_writes_only_sha_pinned_references_by_default(self):
        code, out = self.run_init("--board", "7")
        self.assertEqual(code, 0)
        text = (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8")
        template = (ROOT / "templates/dark-factory-caller.yml").read_text(encoding="utf-8")
        sha = re.search(r"drive-board\.yml@([0-9a-f]{40})\n", template.replace("\r\n", "\n")).group(1)
        self.assertEqual(adopt.default_darkfactory_ref(), sha)
        self.assertEqual(re.findall(r"(?m)^\s*uses:\s*(\S+)", text), [f"GuicedEE/DarkFactory/.github/workflows/drive-board.yml@{sha}"])
        self.assertEqual(re.findall(r"(?m)^\s*darkfactory-ref:\s*(\S+)", text), [sha])
        self.assertEqual(actions.unpinned_uses(text), [])
        self.assertNotRegex(text, r"@(master|main)\b")
        self.assertNotIn("not a full commit SHA", out)

    def test_init_refuses_a_branch_a_tag_or_a_short_sha_without_allow_unpinned(self):
        for ref in ("master", "main", "v1.2.3", "0123456", "0123456789abcdef0123456789abcdef0123456", "A" * 40, "a" * 41):
            with self.subTest(ref=ref), contextlib.redirect_stderr(io.StringIO()) as err:
                code, _ = self.run_init("--board", "1", "--darkfactory-ref", ref)
                self.assertEqual(code, 2)
                self.assertIn("full 40-character commit SHA", err.getvalue())
                self.assertIn("--allow-unpinned", err.getvalue())
                self.assertEqual(tree(self.root), {})

    def test_allow_unpinned_accepts_a_branch_and_warns_and_the_checker_still_flags_it(self):
        code, out = self.run_init("--board", "1", "--darkfactory-ref", "master", "--allow-unpinned")
        self.assertEqual(code, 0)
        self.assertIn("warning: --allow-unpinned: the reusable workflow is at 'master'", out)
        text = (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8")
        self.assertIn("drive-board.yml@master\n", text)
        self.assertIn("      darkfactory-ref: master\n", text)
        self.assertEqual(actions.check_caller(text, allow_unpinned=True), [])
        self.assertTrue(any("`uses: GuicedEE/DarkFactory/.github/workflows/drive-board.yml@master`" in v for v in actions.check_caller(text)))
        # a full SHA with --allow-unpinned stays quiet
        with tempfile.TemporaryDirectory() as other:
            _, out2 = self.run_init("--board", "1", "--darkfactory-ref", "b" * 40, "--allow-unpinned", target=other)
        self.assertNotIn("--allow-unpinned:", out2)

    def test_render_caller_refuses_an_unpinned_ref_without_the_option(self):
        template = (ROOT / "templates/dark-factory-caller.yml").read_text(encoding="utf-8")
        with self.assertRaises(adopt.AdoptError):
            adopt.render_caller(template, InitOptions(board=1, darkfactory_ref="v1"))
        self.assertIn("drive-board.yml@v1\n", adopt.render_caller(template, InitOptions(board=1, darkfactory_ref="v1", allow_unpinned=True)))

    def test_default_secret_names_and_mapping_of_the_two_conventions(self):
        self.run_init("--board", "1")
        text = (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8")
        for n in adopt.WORKFLOW_SECRETS:
            self.assertIn(f"      {n}: ${{{{ secrets.{n} }}}}\n", text)
        with tempfile.TemporaryDirectory() as other:
            self.run_init("--board", "1", "--secret-convention", "guiced-agent", target=other)
            text = (Path(other) / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8")
        self.assertIn("      DARK_FACTORY_APP_ID: ${{ vars.GUICED_AGENT_APP_ID }}\n", text)
        self.assertIn("      DARK_FACTORY_APP_PRIVATE_KEY: ${{ secrets.GUICED_AGENT_APP_PRIVATE_KEY }}\n", text)
        self.assertIn("      CODEX_API_KEY: ${{ secrets.CODEX_API_KEY }}\n", text)
        # the mapped names are accepted by the caller check, any other name is still refused
        self.assertEqual(actions.check_caller(text), [])
        self.assertTrue(actions.check_caller(text.replace("GUICED_AGENT_APP_PRIVATE_KEY", "SOMETHING_ELSE") + "\n# ${{ secrets.OTHER }}"))

    def test_secret_map_overrides_per_name(self):
        m = adopt.parse_secret_map(["DARK_FACTORY_APP_ID=vars.APP_NUM", "CODEX_API_KEY=OPENAI_CODEX", "DARK_FACTORY_APP_PRIVATE_KEY=secrets.PEM"])
        self.assertEqual(m, {"DARK_FACTORY_APP_ID": ("vars", "APP_NUM"), "DARK_FACTORY_APP_PRIVATE_KEY": ("secrets", "PEM"),
                             "CODEX_API_KEY": ("secrets", "OPENAI_CODEX")})
        self.run_init("--board", "1", "--secret-map", "DARK_FACTORY_APP_ID=vars.APP_NUM", "--secret-map", "CODEX_API_KEY=OPENAI_CODEX")
        text = (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8")
        self.assertIn("DARK_FACTORY_APP_ID: ${{ vars.APP_NUM }}", text)
        self.assertIn("CODEX_API_KEY: ${{ secrets.OPENAI_CODEX }}", text)
        self.assertEqual(actions.check_caller(text), [])

    def test_bad_secret_map_and_arguments_exit_2_without_writing(self):
        for bad in (["--secret-map", "NOPE=secrets.X"], ["--secret-map", "CODEX_API_KEY"], ["--secret-map", "CODEX_API_KEY=env.X"],
                    ["--secret-map", "CODEX_API_KEY=secrets.a b"], ["--darkfactory-ref", "x y"], ["--board", "0"],
                    ["--repo", "not-a-repo"], ["--runner-labels", "it's"]):
            with self.subTest(bad), contextlib.redirect_stderr(io.StringIO()):
                code, _ = self.run_init(*bad)
                self.assertEqual(code, 2)
                self.assertEqual(tree(self.root), {})

    def test_missing_target_exits_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code, _ = self.run_init("--board", "1", target=self.root / "nope")
        self.assertEqual(code, 2)
        self.assertFalse((self.root / "nope").exists())

    def test_routing_starter_is_valid_codex_only_and_delivery_unapproved(self):
        self.run_init("--board", "1")
        path = self.root / "factory/routing.json"
        policy = load_policy(path)                        # the router's own validation
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(data["providers"]["claude"]["enabled"], False)
        self.assertIs(data["providers"]["codex"]["enabled"], True)
        self.assertIs(data["permission_profiles"]["delivery"]["codex"]["approved"], False)
        self.assertIs(data["permission_profiles"]["delivery"]["claude"]["approved"], False)
        routes = list(data["defaults"].values()) + [r["route"] for r in data["rules"]]
        for route in routes:
            self.assertTrue(route["candidates"])
            self.assertEqual({c["provider"] for c in route["candidates"]}, {"codex"})
        self.assertEqual(set(data["defaults"]), {"implementer", "scenario_author", "verifier", "diagnoser"})
        self.assertFalse([r for r in data["rules"] if r["id"] in ("implementer-bom", "scenario-author-infrastructure")])
        self.assertFalse(policy.providers["claude"].enabled)
        self.assertNotIn("GuicedEE", path.read_text(encoding="utf-8"))

    def test_plan_is_loadable_and_empty(self):
        self.run_init("--board", "1")
        from darkfactory.orchestrate import Plan
        plan = Plan.load(str(self.root / "factory/plan.json"))
        self.assertEqual((plan.repos, plan.issues), ({}, {}))

    def test_readme_states_the_board_variables_and_no_secret_value(self):
        self.run_init("--board", "7", "--board-owner", "Acme", "--tracking-issue", "3", "--secret-convention", "guiced-agent")
        text = (self.root / "factory/README.md").read_text(encoding="utf-8")
        for needle in ("| Project board | 7 |", "| Board owner | Acme |", "| Tracking issue | 3 |", "DARK_FACTORY_PAUSED", "factory-paused",
                       "DARK_FACTORY_RUNNER_LABELS", "`GUICED_AGENT_APP_ID` (repository or organisation variable)",
                       "`GUICED_AGENT_APP_PRIVATE_KEY` (Actions secret)", "approved: false", "docs/adopt.md"):
            self.assertIn(needle, text)

    def test_issue_template_has_the_sections_the_board_validator_reads(self):
        self.run_init("--board", "1", "--repo", "Acme/widgets")
        text = (self.root / ".github/ISSUE_TEMPLATE/dark-factory.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: Dark Factory issue\n"))
        self.assertIn("labels: dark-factory\n", text)
        for heading in ("## Outcome", "## Scope", "## Prerequisites", "## Acceptance and evidence", "## Delivery", "## Timeline"):
            self.assertIn(heading, text)
        self.assertRegex(text, r"(?m)^- \[ \] ")
        self.assertIn("Owning repository: Acme/widgets.", text)
        self.assertIn("pushed directly to the default branch", text)
        self.assertIn("Never open a pull request or force-push.", text)
        self.assertIn("set **Blocked**", text)
        self.assertNotIn("unless", text.split("## Delivery")[1].split("## Timeline")[0])

    def test_edited_file_is_kept_unless_force(self):
        self.run_init("--board", "7")
        caller = self.root / ".github/workflows/dark-factory.yml"
        edited = caller.read_text(encoding="utf-8") + "# my own note\n"
        caller.write_text(edited, encoding="utf-8", newline="\n")
        manifest_before = (self.root / "factory/.adopt-manifest.json").read_bytes()
        code, out = self.run_init("--board", "8")                   # different options AND an edited file
        self.assertEqual(code, 0)
        self.assertEqual(caller.read_text(encoding="utf-8"), edited)
        self.assertRegex(out, r"skipped\s+\.github/workflows/dark-factory\.yml")
        self.assertIn("--force", out)
        # the skipped file keeps its recorded hash, so the manifest still describes what init wrote, not the edit
        self.assertIn(json.loads(manifest_before)["files"][".github/workflows/dark-factory.yml"],
                      (self.root / "factory/.adopt-manifest.json").read_text(encoding="utf-8"))
        code, out = self.run_init("--board", "8", "--force")
        self.assertRegex(out, r"overwritten\s+\.github/workflows/dark-factory\.yml")
        self.assertIn("      board: 8\n", caller.read_text(encoding="utf-8"))
        self.assertNotIn("my own note", caller.read_text(encoding="utf-8"))
        code, out = self.run_init("--board", "8")
        self.assertIn("nothing changed", out)

    def test_file_not_written_by_init_is_never_replaced_without_force(self):
        (self.root / "factory").mkdir()
        (self.root / "factory/routing.json").write_text('{"mine": true}\n', encoding="utf-8")
        code, out = self.run_init("--board", "1")
        self.assertEqual((self.root / "factory/routing.json").read_text(encoding="utf-8"), '{"mine": true}\n')
        self.assertRegex(out, r"skipped\s+factory/routing\.json")
        self.assertRegex(out, r"created\s+\.github/workflows/dark-factory\.yml")
        self.run_init("--board", "1", "--force")
        self.assertIn("providers", (self.root / "factory/routing.json").read_text(encoding="utf-8"))

    def test_untouched_generated_file_follows_changed_options(self):
        self.run_init("--board", "7")
        code, out = self.run_init("--board", "9")
        self.assertRegex(out, r"updated\s+\.github/workflows/dark-factory\.yml")
        self.assertRegex(out, r"unchanged\s+factory/routing\.json")
        self.assertIn("      board: 9\n", (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8"))

    def test_crlf_checkout_counts_as_unchanged(self):
        self.run_init("--board", "7")
        for p in (self.root / ".github/workflows/dark-factory.yml", self.root / "factory/README.md"):
            p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
        code, out = self.run_init("--board", "7")
        self.assertIn("nothing changed", out)
        self.assertRegex(out, r"unchanged\s+\.github/workflows/dark-factory\.yml")

    def test_files_are_written_with_lf_endings(self):
        self.run_init("--board", "7")
        for rel, data in tree(self.root).items():
            self.assertNotIn(b"\r", data, rel)

    def test_dry_run_changes_nothing(self):
        code, out = self.run_init("--board", "7", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(tree(self.root), {})
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIn("Dry run, nothing written", out)
        self.assertRegex(out, r"would create\s+\.github/workflows/dark-factory\.yml")
        # on an adopted directory too: edited files are reported as would skip, nothing is touched
        self.run_init("--board", "7")
        caller = self.root / ".github/workflows/dark-factory.yml"
        caller.write_text(caller.read_text(encoding="utf-8") + "# edit\n", encoding="utf-8", newline="\n")
        before = tree(self.root)
        code, out = self.run_init("--board", "9", "--dry-run")
        self.assertEqual(tree(self.root), before)
        self.assertRegex(out, r"would skip\s+\.github/workflows/dark-factory\.yml")
        self.assertRegex(out, r"would update\s+factory/README\.md")

    def test_warnings_name_what_is_not_set(self):
        code, out = self.run_init()
        for needle in ("--board is not set", "--board-owner is not set", "--tracking-issue is not set"):
            self.assertIn(needle, out)
        self.assertNotIn("--allow-unpinned", out)      # the default is the template's full SHA: nothing to warn about
        self.assertIn("      board: 0\n", (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8"))

    def test_board_owner_defaults_to_the_owner_of_repo(self):
        self.run_init("--board", "1", "--repo", "Acme/widgets")
        self.assertIn("      board-owner: Acme\n", (self.root / ".github/workflows/dark-factory.yml").read_text(encoding="utf-8"))

    def test_template_drift_is_reported_not_silently_written(self):
        template = (ROOT / "templates/dark-factory-caller.yml").read_text(encoding="utf-8")
        with self.assertRaises(adopt.AdoptError):
            adopt.render_caller(template.replace("board: 13", "board: 14"), InitOptions(board=1))


class DispatcherTests(unittest.TestCase):
    def test_module_entry_point_runs_init_with_and_without_adopt(self):
        for argv in (["adopt", "init"], ["init"]):
            with self.subTest(argv), tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(dispatcher.main([*argv, tmp, "--board", "2"]), 0)
                self.assertIn("created", out.getvalue())
                self.assertEqual(set(tree(Path(tmp))), EXPECTED_FILES)

    def test_unknown_command_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(dispatcher.main([]), 2)
            self.assertEqual(dispatcher.main(["frobnicate"]), 2)
        self.assertIn("usage", err.getvalue())

    def test_console_script_is_declared(self):
        self.assertIn('darkfactory = "darkfactory.__main__:main"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))


# -- the checker -------------------------------------------------------------------------------------------------------------

SECRET_VALUE = "super-secret-value-DO-NOT-PRINT"
VARIABLE_VALUE = "6007437-the-variable-value"


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def caller_text(**kw) -> str:
    template = (ROOT / "templates/dark-factory-caller.yml").read_text(encoding="utf-8")
    return adopt.render_caller(template, InitOptions(board=1, board_owner="Acme", **kw))


def installation(**over) -> dict:
    inst = {"id": 9, "app_id": APP_ID, "app_slug": APP_SLUG, "repository_selection": "all", "suspended_at": None,
            "permissions": {"contents": "write", "issues": "write", "metadata": "read", "organization_projects": "write"}}
    inst.update(over)
    return inst


def secrets_body(*names):
    return {"total_count": len(names), "secrets": [{"name": n, "created_at": "x", "updated_at": "y"} for n in names]}


def variables_body(*names):
    return {"total_count": len(names), "variables": [{"name": n, "value": VARIABLE_VALUE} for n in names]}


def ruleset(rid=1, name="PRs", rules=("pull_request",), bypass=None, include=("~DEFAULT_BRANCH",), exclude=(), enforcement="active"):
    body = {"id": rid, "name": name, "target": "branch", "enforcement": enforcement,
            "conditions": {"ref_name": {"include": list(include), "exclude": list(exclude)}},
            "rules": [{"type": t} for t in rules]}
    if bypass is not None:
        body["bypass_actors"] = bypass
    return body


APP_BYPASS = {"actor_id": APP_ID, "actor_type": "Integration", "bypass_mode": "always"}


class FakeClient:
    def __init__(self, routes=None):
        self.routes = healthy()
        self.routes.update(routes or {})
        self.calls: list[str] = []

    def get(self, path: str) -> Response:
        self.calls.append(path)
        r = self.routes.get(path.split("?")[0])
        if r is None:
            return Response(404, None, "Not Found")
        if isinstance(r, int):
            return Response(r, None, "Resource not accessible")
        if isinstance(r, Response):
            return r
        return Response(200, r)


def healthy() -> dict:
    return {
        f"/repos/{REPO}": {"default_branch": BRANCH, "private": True, "archived": False},
        f"/repos/{REPO}/actions/permissions": {"enabled": True, "allowed_actions": "all"},
        f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": {"type": "file", "content": b64(caller_text())},
        f"/repos/{REPO}/rulesets": [],
        f"/repos/{REPO}/branches/{BRANCH}/protection": Response(404, None, "Branch not protected"),
        "/orgs/Acme/installations": {"total_count": 1, "installations": [installation()]},
        f"/repos/{REPO}/actions/secrets": secrets_body("DARK_FACTORY_APP_ID", "DARK_FACTORY_APP_PRIVATE_KEY", "CODEX_API_KEY"),
        f"/repos/{REPO}/actions/runners": {"total_count": 0, "runners": []},
        "/orgs/Acme/actions/runners": {"total_count": 0, "runners": []},
    }


def run(routes=None, **kw) -> adopt.Report:
    return adopt.run_checks(FakeClient(routes), REPO, **kw)


def by_id(report: adopt.Report) -> dict[str, adopt.Check]:
    return {c.id: c for c in report.checks}


class CheckerTests(unittest.TestCase):
    def test_healthy_repository_passes_every_requirement(self):
        r = run()
        self.assertEqual([(c.id, c.status) for c in r.checks if c.status != PASS], [])
        self.assertEqual(r.exit_code, 0)
        self.assertEqual({c.id for c in r.checks}, {"default-branch", "actions-enabled", "sha-pinning", "caller-workflow", "ruleset-bypass", "classic-protection",
                                                     "app-installed", "app-permissions", "app-id", "app-private-key", "codex-key", "runner"})
        self.assertEqual(r.default_branch, BRANCH)

    def test_no_calls_but_gets(self):
        client = FakeClient()
        adopt.run_checks(client, REPO)
        self.assertTrue(client.calls)
        self.assertTrue(all(c.startswith("/") for c in client.calls))

    # caller workflow
    def test_caller_missing_on_the_default_branch_fails_with_the_command(self):
        c = by_id(run({f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": 404}))["caller-workflow"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("is not on `main`", c.detail)
        self.assertIn("python -m darkfactory adopt init", c.fix)

    def test_caller_that_does_not_call_the_drive_fails(self):
        body = {"type": "file", "content": b64("name: x\non: push\njobs: {}\n")}
        c = by_id(run({f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": body}))["caller-workflow"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("does not call drive-board.yml", c.detail)

    def test_caller_that_breaks_an_invariant_fails(self):
        bad = caller_text() + "\nconcurrency:\n  group: x\n"
        c = by_id(run({f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": {"type": "file", "content": b64(bad)}}))["caller-workflow"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("concurrency", c.detail)

    def test_caller_unreadable_is_unknown(self):
        c = by_id(run({f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": 403}))["caller-workflow"]
        self.assertEqual(c.status, UNKNOWN)

    # actions enabled, default branch
    def test_actions_disabled_fails_and_unreadable_is_unknown(self):
        self.assertEqual(by_id(run({f"/repos/{REPO}/actions/permissions": {"enabled": False}}))["actions-enabled"].status, FAIL)
        self.assertEqual(by_id(run({f"/repos/{REPO}/actions/permissions": 403}))["actions-enabled"].status, UNKNOWN)
        c = by_id(run({f"/repos/{REPO}/actions/permissions": {"enabled": True, "allowed_actions": "selected"}}))["actions-enabled"]
        self.assertEqual(c.status, PASS)
        self.assertIn("selected list", c.note)

    def test_actions_disabled_names_the_organisation_policy(self):
        c = by_id(run({f"/repos/{REPO}/actions/permissions": {"enabled": False},
                       "/orgs/Acme/actions/permissions": {"enabled_repositories": "selected", "allowed_actions": "all"}}))["actions-enabled"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("organisation policy: selected", c.detail)
        self.assertIn("https://github.com/organizations/Acme/settings/actions", c.fix)
        self.assertIn("Revert", c.fix)

    # SHA pinning
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def pinning(self, caller_ref, inner, required=True):
        caller = caller_text(darkfactory_ref=caller_ref, allow_unpinned=True)
        routes = {f"/repos/{REPO}/actions/permissions": {"enabled": True, "allowed_actions": "all", "sha_pinning_required": required},
                  f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": {"type": "file", "content": b64(caller)}}
        if inner is not None:
            routes["/repos/GuicedEE/DarkFactory/contents/.github/workflows/drive-board.yml"] = {"type": "file", "content": b64(inner)}
        return by_id(run(routes))["sha-pinning"]

    def test_sha_pinning_cases(self):
        tagged = "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v7.0.1\n      - uses: ./local\n"
        pinned = f"jobs:\n  a:\n    steps:\n      - uses: actions/checkout@{self.SHA}  # v7\n      - uses: ./local\n"
        self.assertEqual(self.pinning("master", tagged, required=False).status, PASS)
        c = self.pinning("master", tagged)
        self.assertEqual(c.status, FAIL)
        self.assertIn("not a full commit SHA", c.detail)
        self.assertIn("actions/checkout@v7.0.1", c.detail)
        self.assertIn("Revert", c.fix)
        c = self.pinning(self.SHA, tagged)
        self.assertEqual((c.status, "actions/checkout@v7.0.1" in c.detail, "not a full commit SHA" in c.detail), (FAIL, True, False))
        self.assertEqual(self.pinning(self.SHA, pinned).status, PASS)
        self.assertEqual(self.pinning(self.SHA, None).status, UNKNOWN)
        self.assertEqual(by_id(run({f"/repos/{REPO}/actions/permissions": 403}))["sha-pinning"].status, UNKNOWN)

    def test_sha_pinning_required_by_the_organisation_counts_even_when_the_repository_has_actions_off(self):
        routes = {f"/repos/{REPO}/actions/permissions": {"enabled": False, "sha_pinning_required": False},
                  "/orgs/Acme/actions/permissions": {"enabled_repositories": "selected", "sha_pinning_required": True},
                  "/repos/GuicedEE/DarkFactory/contents/.github/workflows/drive-board.yml": {"type": "file", "content": b64("      - uses: actions/checkout@v7\n")}}
        c = by_id(run(routes))["sha-pinning"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("required by the organisation", c.detail)
        routes["/orgs/Acme/actions/permissions"] = {"enabled_repositories": "all", "sha_pinning_required": False}
        self.assertEqual(by_id(run(routes))["sha-pinning"].status, PASS)
        routes["/orgs/Acme/actions/permissions"] = 403
        c = by_id(run(routes))["sha-pinning"]
        self.assertEqual(c.status, PASS)
        self.assertIn("could not be read", c.note)

    def test_archived_repository_fails(self):
        c = by_id(run({f"/repos/{REPO}": {"default_branch": BRANCH, "private": True, "archived": True}}))["default-branch"]
        self.assertEqual(c.status, FAIL)

    def test_unreadable_repository_is_unknown_and_never_a_pass(self):
        r = run({f"/repos/{REPO}": 404, f"/repos/{REPO}/rulesets": 404, f"/repos/{REPO}/actions/permissions": 404,
                 f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": 404})
        self.assertEqual(by_id(r)["default-branch"].status, UNKNOWN)
        self.assertEqual(by_id(r)["caller-workflow"].status, UNKNOWN)
        self.assertEqual(by_id(r)["ruleset-bypass"].status, UNKNOWN)
        self.assertEqual(by_id(r)["classic-protection"].status, UNKNOWN)

    # rulesets
    def rs(self, *rulesets, details=None):
        routes = {f"/repos/{REPO}/rulesets": [{"id": r["id"], "name": r["name"], "target": r["target"], "enforcement": r["enforcement"]} for r in rulesets]}
        for r in rulesets:
            routes[f"/repos/{REPO}/rulesets/{r['id']}"] = (details or {}).get(r["id"], r)
        return by_id(run(routes))["ruleset-bypass"]

    def test_ruleset_requiring_prs_without_the_app_fails_with_the_exact_fix(self):
        c = self.rs(ruleset(5, "Guiced PR approvals", bypass=[]))
        self.assertEqual(c.status, FAIL)
        self.assertIn("`Guiced PR approvals` (id 5) requires pull_request", c.detail)
        self.assertIn(f"id {APP_ID}", c.fix)
        self.assertIn("Always", c.fix)
        self.assertIn("Revert: remove that actor", c.fix)
        self.assertIn(f"https://github.com/{REPO}/settings/rules", c.fix)

    def test_ruleset_with_the_app_as_always_bypass_passes(self):
        c = self.rs(ruleset(5, bypass=[{"actor_id": 1, "actor_type": "User", "bypass_mode": "always"}, APP_BYPASS]))
        self.assertEqual(c.status, PASS)
        self.assertIn("id 5", c.detail)

    def test_bypass_only_for_pull_requests_or_another_actor_does_not_count(self):
        for actor in ({**APP_BYPASS, "bypass_mode": "pull_request"}, {**APP_BYPASS, "actor_id": 123},
                      {**APP_BYPASS, "actor_type": "User"}):
            with self.subTest(actor):
                self.assertEqual(self.rs(ruleset(5, bypass=[actor])).status, FAIL)

    def test_rulesets_that_do_not_block_or_do_not_apply_are_ignored(self):
        self.assertEqual(self.rs(ruleset(1, rules=("deletion", "non_fast_forward"), bypass=[])).status, PASS)
        self.assertEqual(self.rs(ruleset(2, bypass=[], include=("refs/heads/release/*",))).status, PASS)
        self.assertEqual(self.rs(ruleset(3, bypass=[], exclude=("refs/heads/main",))).status, PASS)
        self.assertEqual(self.rs(ruleset(4, bypass=[], enforcement="evaluate")).status, PASS)
        self.assertEqual(self.rs(ruleset(6, bypass=[], enforcement="disabled")).status, PASS)
        c = self.rs(ruleset(7, bypass=[], include=("refs/heads/ma*",)))
        self.assertEqual(c.status, FAIL)
        self.assertEqual(self.rs(ruleset(8, bypass=[], include=("~ALL",))).status, FAIL)
        self.assertEqual(self.rs(ruleset(9, rules=("required_status_checks",), bypass=[])).status, FAIL)

    def test_no_rulesets_passes_and_says_so(self):
        c = by_id(run())["ruleset-bypass"]
        self.assertEqual(c.status, PASS)
        self.assertIn("no active ruleset blocks", c.detail)

    def test_ruleset_list_without_permission_is_unknown_never_a_pass(self):
        for status in (403, 401, 404):
            with self.subTest(status):
                r = run({f"/repos/{REPO}/rulesets": status})
                c = by_id(r)["ruleset-bypass"]
                self.assertEqual(c.status, UNKNOWN)
                self.assertIn("needs permission", c.detail)
                self.assertIn("a pass cannot be claimed", c.detail)

    def test_ruleset_without_a_visible_bypass_list_or_detail_is_unknown(self):
        self.assertEqual(self.rs(ruleset(5)).status, UNKNOWN)                          # no bypass_actors key at all
        r = ruleset(5, bypass=[])
        self.assertEqual(self.rs(r, details={5: Response(403, None, "denied")}).status, UNKNOWN)

    def test_a_definite_failure_wins_over_an_unreadable_ruleset(self):
        r = run({f"/repos/{REPO}/rulesets": [{"id": 1, "name": "a", "target": "branch", "enforcement": "active"},
                                              {"id": 2, "name": "b", "target": "branch", "enforcement": "active"}],
                 f"/repos/{REPO}/rulesets/1": ruleset(1, "a", bypass=[]), f"/repos/{REPO}/rulesets/2": 403})
        self.assertEqual(by_id(r)["ruleset-bypass"].status, FAIL)
        self.assertEqual(r.exit_code, 1)

    # classic protection
    def classic(self, body):
        return by_id(run({f"/repos/{REPO}/branches/{BRANCH}/protection": body}))["classic-protection"]

    def test_classic_protection_cases(self):
        self.assertEqual(self.classic(Response(404, None, "Branch not protected")).status, PASS)
        self.assertEqual(self.classic(Response(403, None, "Upgrade to GitHub Pro or make this repository public to enable this feature.")).status, PASS)
        self.assertEqual(self.classic({"enforce_admins": {"enabled": True}}).status, PASS)
        c = self.classic({"required_pull_request_reviews": {"required_approving_review_count": 1}})
        self.assertEqual(c.status, FAIL)
        self.assertIn("pull request reviews", c.detail)
        self.assertIn(APP_SLUG, c.fix)
        allowed = {"required_pull_request_reviews": {"bypass_pull_request_allowances": {"apps": [{"slug": APP_SLUG}]}}}
        self.assertEqual(self.classic(allowed).status, PASS)
        self.assertEqual(self.classic({"required_status_checks": {"contexts": ["ci"]}}).status, FAIL)
        self.assertEqual(self.classic({"restrictions": {"users": [], "teams": [], "apps": []}}).status, FAIL)
        self.assertEqual(self.classic({"restrictions": {"apps": [{"slug": APP_SLUG}]}}).status, PASS)
        self.assertEqual(self.classic({"lock_branch": {"enabled": True}}).status, FAIL)

    def test_classic_protection_unreadable_is_unknown(self):
        for resp in (Response(403, None, "Resource not accessible by integration"), Response(404, None, "Not Found"), 403):
            with self.subTest(resp):
                c = self.classic(resp)
                self.assertEqual(c.status, UNKNOWN)
                self.assertIn("needs permission", c.detail)

    # the App
    def app(self, **routes):
        r = run(routes)
        return by_id(r)["app-installed"], by_id(r)["app-permissions"]

    def test_app_not_installed_fails_with_the_steps(self):
        installed, perms = self.app(**{"/orgs/Acme/installations": {"installations": [{"id": 1, "app_id": 5, "app_slug": "other"}]}})
        self.assertEqual(installed.status, FAIL)
        self.assertIn(f"https://github.com/apps/{APP_SLUG}", installed.fix)
        self.assertIn("Revert", installed.fix)
        self.assertEqual(perms.status, UNKNOWN)

    def test_installations_unreadable_is_unknown(self):
        installed, perms = self.app(**{"/orgs/Acme/installations": 403})
        self.assertEqual((installed.status, perms.status), (UNKNOWN, UNKNOWN))

    def test_selected_repositories_installation(self):
        sel = {"installations": [installation(repository_selection="selected")]}
        self.assertEqual(self.app(**{"/orgs/Acme/installations": sel})[0].status, UNKNOWN)        # /user/installations: 403 for a gh token
        listed = {"/orgs/Acme/installations": sel, "/user/installations/9/repositories": {"repositories": [{"full_name": REPO}]}}
        self.assertEqual(self.app(**listed)[0].status, PASS)
        other = {"/orgs/Acme/installations": sel, "/user/installations/9/repositories": {"repositories": [{"full_name": "Acme/else"}]}}
        c = self.app(**other)[0]
        self.assertEqual(c.status, FAIL)
        self.assertIn("not on `Acme/widgets`", c.detail)

    def test_suspended_installation_fails(self):
        self.assertEqual(self.app(**{"/orgs/Acme/installations": {"installations": [installation(suspended_at="2026-12-01")]}})[0].status, FAIL)

    def test_app_permissions_short_fails_naming_the_permission(self):
        weak = installation(permissions={"contents": "write", "issues": "write", "metadata": "read", "organization_projects": "read"})
        installed, perms = self.app(**{"/orgs/Acme/installations": {"installations": [weak]}})
        self.assertEqual(installed.status, PASS)
        self.assertEqual(perms.status, FAIL)
        self.assertIn("organization_projects: write (has read)", perms.detail)
        self.assertEqual(self.app(**{"/orgs/Acme/installations": {"installations": [installation(permissions={})]}})[1].status, FAIL)

    def test_missing_optional_actions_permission_is_a_note_not_a_failure(self):
        perms = self.app()[1]
        self.assertEqual(perms.status, PASS)
        self.assertIn("Actions write", perms.note)

    # secrets and variables (names only)
    def cred(self, cid, **routes):
        return by_id(run(routes))[cid]

    def test_missing_secrets_fail_and_say_how_to_fix(self):
        c = self.cred("codex-key", **{f"/repos/{REPO}/actions/secrets": secrets_body("DARK_FACTORY_APP_ID")})
        self.assertEqual(c.status, FAIL)
        self.assertIn("`CODEX_API_KEY` was not found", c.detail)
        self.assertIn("Revert: delete it", c.fix)
        self.assertIn(f"https://github.com/{REPO}/settings/secrets/actions", c.fix)

    def test_names_compare_case_insensitively(self):
        self.assertEqual(self.cred("codex-key", **{f"/repos/{REPO}/actions/secrets": secrets_body("codex_api_key")}).status, PASS)

    def test_org_secret_available_to_the_repository_passes(self):
        routes = {f"/repos/{REPO}/actions/secrets": secrets_body(), f"/repos/{REPO}/actions/organization-secrets": secrets_body("CODEX_API_KEY")}
        self.assertEqual(self.cred("codex-key", **routes).status, PASS)

    def org_secret(self, visibility, private=True, selected=None, inherited=None):
        item = {"name": "CODEX_API_KEY", "visibility": visibility,
                "selected_repositories_url": "https://api.github.com/orgs/Acme/actions/secrets/CODEX_API_KEY/repositories"}
        routes = {f"/repos/{REPO}": {"default_branch": BRANCH, "private": private, "archived": False},
                  f"/repos/{REPO}/actions/secrets": secrets_body(), "/orgs/Acme/actions/secrets": secrets_body_items(item),
                  f"/repos/{REPO}/actions/organization-secrets": inherited if inherited is not None else 403}
        if selected is not None:
            routes["/orgs/Acme/actions/secrets/CODEX_API_KEY/repositories"] = selected
        return self.cred("codex-key", **routes)

    def test_org_secret_visibility_is_evaluated_when_the_repo_view_is_unreadable(self):
        self.assertEqual(self.org_secret("all").status, PASS)
        self.assertEqual(self.org_secret("private", private=True).status, PASS)
        c = self.org_secret("private", private=False)
        self.assertEqual(c.status, FAIL)
        self.assertIn("visibility (private) excludes this repository", c.detail)
        self.assertEqual(self.org_secret("selected", selected={"total_count": 1, "repositories": [{"full_name": REPO}]}).status, PASS)
        c = self.org_secret("selected", selected={"total_count": 1, "repositories": [{"full_name": "Acme/other"}]})
        self.assertEqual(c.status, FAIL)
        self.assertIn("excludes this repository", c.detail)
        self.assertEqual(self.org_secret("selected", selected=403).status, UNKNOWN)

    def test_org_secret_excluded_is_a_failure_even_when_the_repo_view_is_readable(self):
        item = {"name": "CODEX_API_KEY", "visibility": "selected", "selected_repositories_url": "https://api.github.com/orgs/Acme/actions/secrets/CODEX_API_KEY/repositories"}
        routes = {f"/repos/{REPO}/actions/secrets": secrets_body(), f"/repos/{REPO}/actions/organization-secrets": secrets_body(),
                  "/orgs/Acme/actions/secrets": secrets_body_items(item),
                  "/orgs/Acme/actions/secrets/CODEX_API_KEY/repositories": {"total_count": 0, "repositories": []}}
        c = self.cred("codex-key", **routes)
        self.assertEqual(c.status, FAIL)
        self.assertIn("exists but its visibility (selected) excludes", c.detail)

    def test_no_permission_to_read_secrets_is_unknown(self):
        routes = {f"/repos/{REPO}/actions/secrets": 403, f"/repos/{REPO}/actions/organization-secrets": 403, "/orgs/Acme/actions/secrets": 403}
        for cid in ("app-id", "app-private-key", "codex-key"):
            c = self.cred(cid, **routes)
            self.assertEqual(c.status, UNKNOWN)
            self.assertIn("names only", c.note)

    def test_app_id_as_a_variable_and_caller_mapping_is_followed(self):
        caller = caller_text(secrets=adopt.parse_secret_map([], "guiced-agent"))
        routes = {f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": {"type": "file", "content": b64(caller)},
                  f"/repos/{REPO}/actions/secrets": secrets_body("GUICED_AGENT_APP_PRIVATE_KEY", "CODEX_API_KEY"),
                  f"/repos/{REPO}/actions/variables": variables_body("GUICED_AGENT_APP_ID")}
        r = run(routes)
        self.assertEqual(r.exit_code, 0, r.render())
        c = by_id(r)["app-id"]
        self.assertIn("variable `GUICED_AGENT_APP_ID` (for `DARK_FACTORY_APP_ID`)", c.detail)
        # with the workflow's own names the same repository fails, which is what the mapping is for
        r = run(routes, mapping=adopt.parse_secret_map([], "dark-factory"))
        self.assertEqual(by_id(r)["app-id"].status, FAIL)
        self.assertEqual(by_id(r)["app-private-key"].status, FAIL)

    def test_secret_map_argument_overrides(self):
        r = run({f"/repos/{REPO}/actions/secrets": secrets_body("PEM", "CODEX_API_KEY", "DARK_FACTORY_APP_ID")},
                mapping=adopt.parse_secret_map(["DARK_FACTORY_APP_PRIVATE_KEY=secrets.PEM"]))
        self.assertEqual(by_id(r)["app-private-key"].status, PASS)

    def test_no_value_ever_reaches_the_report(self):
        routes = {f"/repos/{REPO}/actions/variables": variables_body("DARK_FACTORY_APP_ID", "OTHER"),
                  f"/repos/{REPO}/actions/secrets": {"total_count": 1, "secrets": [{"name": "CODEX_API_KEY", "value": SECRET_VALUE}]}}
        r = run(routes, mapping=adopt.parse_secret_map(["DARK_FACTORY_APP_ID=vars.DARK_FACTORY_APP_ID"]))
        text = r.render() + json.dumps(r.as_dict())
        self.assertNotIn(SECRET_VALUE, text)
        self.assertNotIn(VARIABLE_VALUE, text)

    # runners
    def test_runner_cases(self):
        def runner(i, labels, status="online", busy=False):
            return {"id": i, "status": status, "busy": busy, "labels": [{"name": n} for n in labels]}
        c = by_id(run())["runner"]
        self.assertEqual(c.status, PASS)
        self.assertIn("GitHub-hosted only", c.detail)
        routes = {f"/repos/{REPO}/actions/runners": {"total_count": 1, "runners": [runner(1, ["self-hosted", "linux"])]}}
        c = by_id(run(routes, runner_labels=["linux"]))["runner"]
        self.assertEqual((c.status, "1 online" in c.detail), (PASS, True))
        # registered but not online: auto falls back, so PASS; required self-hosted FAILs
        routes = {f"/repos/{REPO}/actions/runners": {"total_count": 1, "runners": [runner(1, ["self-hosted"], status="offline")]}}
        self.assertEqual(by_id(run(routes))["runner"].status, PASS)
        c = by_id(run(routes, require_self_hosted=True))["runner"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("Revert", c.fix)
        self.assertEqual(by_id(run(require_self_hosted=True))["runner"].status, FAIL)

    def test_runner_lists_unreadable_is_unknown_and_one_scope_is_enough(self):
        c = by_id(run({f"/repos/{REPO}/actions/runners": 403, "/orgs/Acme/actions/runners": 403}))["runner"]
        self.assertEqual(c.status, UNKNOWN)
        c = by_id(run({"/orgs/Acme/actions/runners": 403}))["runner"]
        self.assertEqual(c.status, PASS)
        self.assertIn("could not read", c.detail)

    # exit codes, JSON, command line
    def test_exit_codes(self):
        self.assertEqual(run().exit_code, 0)
        only_unknown = run({f"/repos/{REPO}/rulesets": 403})
        self.assertEqual((only_unknown.exit_code, only_unknown.counts()[FAIL], only_unknown.counts()[UNKNOWN]), (2, 0, 1))
        self.assertEqual(run({f"/repos/{REPO}/rulesets": 403, f"/repos/{REPO}/actions/permissions": {"enabled": False}}).exit_code, 1)

    def test_json_report_and_text_report(self):
        r = run({f"/repos/{REPO}/actions/permissions": {"enabled": False}})
        d = json.loads(json.dumps(r.as_dict()))
        self.assertEqual((d["ok"], d["exit_code"], d["repository"], d["default_branch"]), (False, 1, REPO, BRANCH))
        self.assertEqual(d["counts"], {"PASS": 11, "FAIL": 1, "UNKNOWN": 0})
        failing = [c for c in d["checks"] if c["status"] == "FAIL"]
        self.assertEqual([c["id"] for c in failing], ["actions-enabled"])
        self.assertIn("fix", failing[0])
        text = r.render()
        self.assertIn("FAIL     actions-enabled", text)
        self.assertIn("fix: ", text)
        self.assertIn("Result: 11 pass, 1 fail, 0 unknown (exit 1)", text)

    def run_cli(self, argv, client):
        out: list[str] = []
        with mock.patch("subprocess.run", side_effect=AssertionError("tests must not run gh")):
            code = adopt.main(argv, out=out.append, client=client)
        return code, "\n".join(out)

    def test_cli_exit_codes_and_json(self):
        code, out = self.run_cli(["check", REPO], FakeClient())
        self.assertEqual(code, 0)
        self.assertIn("Result: 12 pass, 0 fail, 0 unknown (exit 0)", out)
        code, out = self.run_cli(["check", REPO, "--json"], FakeClient({f"/repos/{REPO}/rulesets": 403}))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["exit_code"], 2)
        code, out = self.run_cli(["check", REPO, "--json"], FakeClient({f"/repos/{REPO}/actions/permissions": {"enabled": False}}))
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))

    def test_cli_secret_convention_and_runner_flags(self):
        client = FakeClient({f"/repos/{REPO}/actions/secrets": secrets_body("GUICED_AGENT_APP_PRIVATE_KEY", "CODEX_API_KEY"),
                             f"/repos/{REPO}/actions/variables": variables_body("GUICED_AGENT_APP_ID")})
        code, out = self.run_cli(["check", REPO, "--secret-convention", "guiced-agent", "--require-self-hosted"], client)
        self.assertEqual(code, 1)
        self.assertIn("PASS     app-id", out)
        self.assertIn("FAIL     runner", out)

    def test_directory_target_needs_a_repo_and_uses_the_local_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.run_cli(["check", tmp], FakeClient())[0], 2)
            (Path(tmp) / ".github/workflows").mkdir(parents=True)
            (Path(tmp) / ".github/workflows/dark-factory.yml").write_text(caller_text(), encoding="utf-8")
            code, out = self.run_cli(["check", tmp, "--repo", REPO], FakeClient())
            self.assertEqual(code, 0)
            # without the repository on the remote the local file alone can never be a pass
            client = FakeClient({f"/repos/{REPO}": 404, f"/repos/{REPO}/contents/.github/workflows/dark-factory.yml": 404})
            code, out = self.run_cli(["check", tmp, "--repo", REPO], client)
            self.assertEqual(code, 2)
            self.assertRegex(out, r"UNKNOWN\s+caller-workflow\s+the local")

    def test_gh_client_parses_failures_without_keeping_anything_but_status_and_message(self):
        def fake(status_text, stdout="", rc=1):
            return lambda *a, **k: mock.Mock(returncode=rc, stdout=stdout, stderr=status_text)
        c = adopt.GhClient(run=fake("gh: Branch not protected (HTTP 404)", '{"message":"Branch not protected","status":"404"}'))
        r = c.get("/repos/a/b/branches/main/protection")
        self.assertEqual((r.status, r.message, r.body), (404, "Branch not protected", None))
        ok = adopt.GhClient(run=fake("", '{"enabled": true}', rc=0)).get("/x")
        self.assertEqual((ok.status, ok.body), (200, {"enabled": True}))
        self.assertEqual(adopt.GhClient(run=fake("boom")).get("/x").status, 0)

        def raises(*a, **k):
            raise OSError("no gh")
        self.assertEqual(adopt.GhClient(run=raises).get("/x").status, 0)


def secrets_body_items(*items):
    return {"total_count": len(items), "secrets": list(items)}


class CallerCheckExtensionTests(unittest.TestCase):
    def test_template_still_passes_and_secret_mapping_reads_only_the_three_names(self):
        template = (ROOT / "templates/dark-factory-caller.yml").read_text(encoding="utf-8")
        self.assertEqual(actions.check_caller(template), [])
        self.assertEqual(actions.secret_mapping(template), {n: ("secrets", n) for n in adopt.WORKFLOW_SECRETS})
        sneaky = template.replace("CODEX_API_KEY: ${{ secrets.CODEX_API_KEY }}", "CODEX_API_KEY: ${{ secrets.CODEX_API_KEY }}\n      EXTRA: ${{ secrets.OTHER }}")
        self.assertTrue(any("OTHER" in b for b in actions.check_caller(sneaky)))
        self.assertTrue(any("vars.NOT_ALLOWED" in b or "NOT_ALLOWED" in b for b in actions.check_caller(template + "\n# ${{ vars.NOT_ALLOWED }}")))


if __name__ == "__main__":
    unittest.main()
