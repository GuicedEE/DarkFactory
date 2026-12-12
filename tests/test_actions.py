"""darkfactory.actions and the two workflow files (DarkFactory#13). No network, no GitHub, no runner."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from darkfactory import actions
from darkfactory.actions import Problem, check_caller, check_workflow, preflight, render_blocked_comment, report, sandbox_selftest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "drive-board.yml"
CALLER = ROOT / "templates" / "dark-factory-caller.yml"

SHA = "0123456789abcdef0123456789abcdef01234567"
GOOD_ENV = {"DF_BOARD": "13", "DF_BOARD_OWNER": "GuicedEE", "DF_DARKFACTORY_REF": SHA, "DF_HAS_APP_ID": "true", "DF_HAS_APP_KEY": "true"}
ALL_TOOLS = {"git", "gh", "node", "npm", "codex", "bwrap"}
# The whole toolchain a self-hosted runner needs; sudo only matters when bwrap has to be installed or the sysctl relaxed.
TOOLCHAIN = {"git", "gh", "node", "npm", "codex", "bwrap", "sudo"}


def which_of(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def names(problems):
    return [p.name for p in problems]


class PreflightTests(unittest.TestCase):
    def test_complete_environment_has_no_problems(self):
        self.assertEqual(preflight(GOOD_ENV, which_of(*ALL_TOOLS), "pre"), [])

    def test_missing_app_secrets_are_listed_by_name(self):
        env = {**GOOD_ENV, "DF_HAS_APP_ID": "false", "DF_HAS_APP_KEY": ""}
        problems = preflight(env, which_of(*ALL_TOOLS), "pre")
        self.assertEqual(names(problems), ["DARK_FACTORY_APP_ID", "DARK_FACTORY_APP_PRIVATE_KEY"])
        self.assertTrue(all(p.kind == "secret" for p in problems))

    def test_missing_tools_are_listed_by_name(self):
        problems = preflight(GOOD_ENV, which_of("git", "node", "bwrap"), "pre")
        self.assertEqual(names(problems), ["gh", "npm"])
        self.assertTrue(all(p.kind == "tool" for p in problems))
        # with no bwrap the job must install it, which needs sudo, so that is named as well
        self.assertEqual(names(preflight(GOOD_ENV, which_of("git", "node"), "pre")), ["gh", "npm", "sudo"])

    def test_each_tool_of_the_runner_toolchain_is_reported_by_name_when_missing(self):
        """One case per tool a self-hosted runner needs: it is named, nothing else is, and the stage says where it is checked."""
        stage_of = {"git": "pre", "gh": "pre", "node": "pre", "npm": "pre", "codex": "tools", "bwrap": "tools"}
        for tool, stage in stage_of.items():
            with self.subTest(tool=tool):
                present = TOOLCHAIN - {tool}
                problems = preflight({**GOOD_ENV, "DF_ROUTING_PATH": "/r", "DF_PLAN_PATH": ""}, which_of(*present), stage,
                                     exists=lambda p: True, python_version=(3, 12))
                self.assertEqual(names(problems), [tool])
                self.assertEqual({p.kind for p in problems}, {"tool"})

    def test_python_older_than_3_11_is_reported_as_python(self):
        self.assertEqual(preflight(GOOD_ENV, which_of(*ALL_TOOLS), "pre", python_version=(3, 11)), [])
        self.assertEqual(preflight(GOOD_ENV, which_of(*ALL_TOOLS), "pre", python_version=(3, 14)), [])
        for old in ((3, 10), (3, 9), (2, 7)):
            problems = preflight(GOOD_ENV, which_of(*ALL_TOOLS), "pre", python_version=old)
            self.assertEqual(names(problems), ["python"])
            self.assertIn("3.11", problems[0].detail)
            self.assertEqual(problems[0].kind, "tool")

    def test_sudo_is_named_only_when_the_job_needs_it(self):
        no_sudo = ALL_TOOLS            # bwrap present: nothing to install
        self.assertEqual(preflight(GOOD_ENV, which_of(*no_sudo), "pre"), [])
        # bwrap missing: the install step runs sudo apt-get
        problems = preflight(GOOD_ENV, which_of(*(no_sudo - {"bwrap"})), "pre")
        self.assertEqual(names(problems), ["sudo"])
        self.assertIn("bubblewrap", problems[0].detail)
        self.assertEqual(preflight(GOOD_ENV, which_of(*(no_sudo - {"bwrap"}), "sudo"), "pre"), [])
        # relaxing the user namespace restriction runs sudo sysctl even when bwrap is there
        relax = {**GOOD_ENV, "DF_RELAX_USERNS": "true"}
        problems = preflight(relax, which_of(*no_sudo), "pre")
        self.assertEqual(names(problems), ["sudo"])
        self.assertIn("user namespace", problems[0].detail)
        self.assertEqual(preflight(relax, which_of(*no_sudo, "sudo"), "pre"), [])
        self.assertEqual(preflight({**GOOD_ENV, "DF_RELAX_USERNS": "false"}, which_of(*no_sudo), "pre"), [])

    def test_sudo_that_needs_a_password_is_reported(self):
        env = {**GOOD_ENV, "DF_RELAX_USERNS": "true"}
        which = which_of(*ALL_TOOLS, "sudo")
        self.assertEqual(preflight(env, which, "pre", sudo_works=lambda: True), [])
        problems = preflight(env, which, "pre", sudo_works=lambda: False)
        self.assertEqual(names(problems), ["sudo"])
        self.assertIn("password", problems[0].detail)
        # not asked when sudo is not needed
        self.assertEqual(preflight(GOOD_ENV, which, "pre", sudo_works=lambda: self.fail("must not be asked")), [])

    def test_every_missing_tool_is_reported_together_before_any_issue_starts(self):
        problems = preflight(GOOD_ENV, which_of(), "pre", python_version=(3, 9))
        self.assertEqual(names(problems), ["git", "gh", "node", "npm", "python", "sudo"])
        lines = []
        rc = report(problems, {}, stage="pre", gh=lambda a: self.fail("no gh call expected"), out=lines.append)
        self.assertEqual(rc, actions.BLOCKED_EXIT)
        self.assertEqual(len([l for l in lines if l.startswith("::error")]), 6)

    def test_bad_inputs_are_named(self):
        problems = preflight({**GOOD_ENV, "DF_BOARD": "thirteen", "DF_BOARD_OWNER": " "}, which_of(*ALL_TOOLS), "pre")
        self.assertEqual(names(problems), ["board", "board-owner"])

    def test_an_empty_or_missing_darkfactory_ref_is_named(self):
        for value in ("", "  ", None):
            with self.subTest(value=value):
                env = {k: v for k, v in GOOD_ENV.items() if k != "DF_DARKFACTORY_REF"}
                if value is not None:
                    env["DF_DARKFACTORY_REF"] = value
                problems = preflight(env, which_of(*ALL_TOOLS), "pre")
                self.assertEqual(names(problems), ["darkfactory-ref"])
                self.assertEqual(problems[0].kind, "input")
                self.assertIn("40-character commit SHA", problems[0].detail)
        # the other stages do not look at it
        self.assertEqual(preflight({"CODEX_API_KEY": "x"}, which_of(), "executor"), [])

    def test_tools_stage_names_codex_bwrap_and_files(self):
        env = {"DF_ROUTING_PATH": "/w/target/factory/routing.json", "DF_PLAN_PATH": "/w/target/factory/plan.json"}
        problems = preflight(env, which_of("git"), "tools", exists=lambda p: False)
        self.assertEqual(names(problems), ["codex", "bwrap", "/w/target/factory/routing.json", "/w/target/factory/plan.json"])
        self.assertEqual(preflight(env, which_of(*ALL_TOOLS), "tools", exists=lambda p: True), [])

    def test_plan_is_optional(self):
        env = {"DF_ROUTING_PATH": "/r.json", "DF_PLAN_PATH": ""}
        self.assertEqual(preflight(env, which_of(*ALL_TOOLS), "tools", exists=lambda p: p == "/r.json"), [])

    def test_executor_stage_names_the_codex_key_without_its_value(self):
        problems = preflight({"CODEX_API_KEY": "  "}, which_of(), "executor")
        self.assertEqual(names(problems), ["CODEX_API_KEY"])
        self.assertEqual(preflight({"CODEX_API_KEY": "sk-test-value"}, which_of(), "executor"), [])
        self.assertNotIn("sk-test-value", " ".join(p.line() for p in preflight({"CODEX_API_KEY": ""}, which_of(), "executor")))

    def test_access_token_mode_requires_the_dedicated_credential(self):
        env = {"DF_CODEX_AUTH": "access-token", "CODEX_API_KEY": "unused"}
        self.assertEqual(names(preflight(env, which_of(), "executor")), ["CODEX_ACCESS_TOKEN"])
        self.assertEqual(preflight({**env, "CODEX_ACCESS_TOKEN": "fixture"}, which_of(), "executor"), [])
        self.assertEqual(names(preflight({**env, "DF_CODEX_AUTH": "unknown"}, which_of(), "executor")), ["codex-auth"])

    def test_unknown_stage_is_refused(self):
        with self.assertRaises(ValueError):
            preflight({}, which_of(), "later")


class BlockedCommentTests(unittest.TestCase):
    PROBLEMS = [Problem("secret", "CODEX_API_KEY", "not set"), Problem("tool", "bwrap", "not found on PATH")]

    def test_comment_has_the_blocked_form_and_names_every_problem(self):
        body = render_blocked_comment(self.PROBLEMS, board=13, stage="executor", run_url="https://github.com/o/r/actions/runs/1", repository="o/r")
        for text in ("Blocked", "**Attempted:**", "**Stopped by:**", "**Needed (maintainer):**", "CODEX_API_KEY", "bwrap", "board 13",
                     "https://github.com/o/r/actions/runs/1"):
            self.assertIn(text, body)
        self.assertTrue(body.startswith(f"<!-- {actions.MARKER} board=13 problems=CODEX_API_KEY,bwrap -->"))

    def test_report_posts_once_and_marks_later_steps_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            files = {k: os.path.join(d, k) for k in ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_STEP_SUMMARY")}
            env = {**files, "DF_BOARD": "13", "DF_REPOSITORY": "o/r", "DF_TRACKING_ISSUE": "7"}
            calls, existing = [], [""]

            def gh(args):
                calls.append(args)
                return existing[0] if args[:2] == ["issue", "view"] else ""
            lines = []
            self.assertEqual(report(self.PROBLEMS, env, stage="executor", gh=gh, out=lines.append), actions.BLOCKED_EXIT)
            posted = [c for c in calls if c[:2] == ["issue", "comment"]]
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0][2:5], ["7", "--repo", "o/r"])
            self.assertTrue(any(l.startswith("::error") and "CODEX_API_KEY" in l for l in lines))
            self.assertIn("ok=false", Path(files["GITHUB_OUTPUT"]).read_text())
            self.assertIn("DF_BLOCKED=true", Path(files["GITHUB_ENV"]).read_text())
            self.assertIn("CODEX_API_KEY", Path(files["GITHUB_STEP_SUMMARY"]).read_text())
            # the same problems again: the comment is already there, so nothing more is posted
            existing[0] = posted[0][posted[0].index("--body") + 1]
            calls.clear()
            self.assertEqual(report(self.PROBLEMS, env, stage="executor", gh=gh, out=lines.append), actions.BLOCKED_EXIT)
            self.assertFalse([c for c in calls if c[:2] == ["issue", "comment"]])

    def test_dry_run_blocks_without_contacting_a_configured_tracking_issue(self):
        for stage in ("pre", "tools", "executor"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as d:
                files = {k: os.path.join(d, k) for k in ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_STEP_SUMMARY")}
                env = {**files, "DF_DRY_RUN": "true", "DF_BOARD": "13", "DF_REPOSITORY": "o/r",
                       "DF_TRACKING_ISSUE": "7"}
                lines = []
                self.assertEqual(report(self.PROBLEMS, env, stage=stage,
                                        gh=lambda args: self.fail(f"unexpected GitHub call: {args}"),
                                        out=lines.append), actions.BLOCKED_EXIT)
                self.assertTrue(any("tracking issue not changed" in line for line in lines))
                self.assertIn("ok=false", Path(files["GITHUB_OUTPUT"]).read_text())
                self.assertIn("DF_BLOCKED=true", Path(files["GITHUB_ENV"]).read_text())
                self.assertIn("CODEX_API_KEY", Path(files["GITHUB_STEP_SUMMARY"]).read_text())

    def test_report_without_tracking_issue_uses_the_summary_only_and_a_comment_failure_is_not_an_error(self):
        lines = []
        self.assertEqual(report(self.PROBLEMS, {}, stage="pre", gh=lambda a: self.fail("no gh call expected"), out=lines.append),
                         actions.BLOCKED_EXIT)
        self.assertTrue(any("summary only" in l for l in lines))

        def broken(args):
            raise RuntimeError("HTTP 403")
        lines.clear()
        self.assertEqual(report(self.PROBLEMS, {"DF_REPOSITORY": "o/r", "DF_TRACKING_ISSUE": "7"}, stage="pre", gh=broken, out=lines.append),
                         actions.BLOCKED_EXIT)
        self.assertTrue(any(l.startswith("::warning") for l in lines))

    def test_report_ok_returns_zero(self):
        self.assertEqual(report([], {}, stage="pre", out=lambda s: None), 0)


class SelfTestTests(unittest.TestCase):
    FACTS = lambda self: {"OS": "Ubuntu 24.04", "Kernel": "6.8", actions.USERNS_SYSCTL: "1"}

    def test_failure_records_exact_command_and_output(self):
        def run(argv, **kw):
            return subprocess.CompletedProcess(argv, 1, "", "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\n")
        r = sandbox_selftest(run, which_of("bwrap"), self.FACTS)
        self.assertFalse(r.ok)
        self.assertEqual(r.argv, actions.SELFTEST_ARGV)
        text = r.render()
        self.assertIn("bwrap --unshare-user --unshare-pid --unshare-net", text)
        self.assertIn("Exit code: 1", text)
        self.assertIn("RTM_NEWADDR", text)
        self.assertIn("Ubuntu 24.04", text)
        self.assertIn("relax-userns-restriction", actions.selftest_problem(r).detail)

    def test_success_and_missing_bwrap(self):
        ok = sandbox_selftest(lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""), which_of("bwrap"), self.FACTS)
        self.assertTrue(ok.ok)
        missing = sandbox_selftest(lambda *a, **k: self.fail("must not run"), which_of(), self.FACTS)
        self.assertFalse(missing.ok)
        self.assertIsNone(missing.returncode)

    def test_selftest_command_has_no_bypass_flag(self):
        self.assertEqual(actions.SELFTEST_ARGV[0], "bwrap")
        self.assertFalse([a for a in actions.SELFTEST_ARGV if a in actions.BYPASS_ARGS])


class WorkflowInvariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.caller = CALLER.read_text(encoding="utf-8")

    def test_reusable_workflow_has_no_violations(self):
        self.assertEqual(check_workflow(self.text), [])

    def test_caller_template_has_no_violations(self):
        self.assertEqual(check_caller(self.caller), [])

    def test_no_pull_request_trigger_or_command_in_either_file(self):
        for text in (self.text, self.caller):
            self.assertNotRegex(text, r"(?m)^\s*pull_request(_target)?\s*:")
            self.assertNotIn("gh pr create", text)
            self.assertNotRegex(text, r"\bgh pr\b")

    def test_nothing_that_holds_a_credential_is_ever_cached(self):
        """DarkFactory#21: the install step is deliberately not cached (docs/actions.md). Should a cache ever be added (a
        `actions/cache` step or a `cache:` input of a setup action), what it names must not be the Codex home, the gh
        configuration, git credentials or the App token."""
        forbidden = (".codex", ".config/gh", "git-credentials", "app_token", "app-token", "steps.app.outputs.token")
        lines = self.text.splitlines()
        for i, line in enumerate(lines):
            if re.search(r"uses:\s*actions/cache", line) or re.match(r"\s*cache(-dependency-path)?\s*:", line):
                block = "\n".join(lines[i:i + 12]).lower()
                for word in forbidden:
                    self.assertNotIn(word, block, f"line {i + 1}: a cache names {word}")

    def test_no_bypass_flags(self):
        for text in (self.text, self.caller):
            for flag in ("--dangerously", "--yolo", "--full-auto", "danger-full-access", "bypassPermissions"):
                self.assertNotIn(flag, text)

    def test_one_concurrency_group_keyed_by_board_that_never_cancels(self):
        self.assertEqual(len(re.findall(r"(?m)^\s*concurrency:", self.text)), 1)
        groups = re.findall(r"(?m)^\s*group:\s*(.+)$", self.text)
        self.assertEqual(len(groups), 1)
        self.assertIn("inputs.board}}", groups[0].replace(" ", ""))
        self.assertIn("cancel-in-progress: false", self.text)
        self.assertNotRegex(self.caller, r"(?m)^\s*concurrency:")

    def test_codex_key_is_only_in_the_executor_step_env(self):
        head, steps = actions._steps(self.text)
        holders = [s for s in steps if "CODEX_API_KEY" in s]
        self.assertEqual(len(holders), 1)
        self.assertIn("id: executor", holders[0])
        self.assertRegex(holders[0], r"(?m)^          CODEX_API_KEY: \$\{\{ secrets\.CODEX_API_KEY \}\}$")
        self.assertEqual(len(re.findall(r"secrets\.CODEX_API_KEY", self.text)), 1)
        # not in the job-level or workflow-level env
        self.assertEqual([l for l in head.splitlines() if "CODEX_API_KEY" in l], ["      CODEX_API_KEY:"])

    def test_access_token_is_only_in_the_selected_executor_environment(self):
        _, steps = actions._steps(self.text)
        holders = [step for step in steps if "CODEX_ACCESS_TOKEN" in step]
        self.assertEqual(len(holders), 1)
        self.assertIn("id: executor", holders[0])
        self.assertIn("inputs.codex-auth == 'access-token' && secrets.CODEX_ACCESS_TOKEN", holders[0])
        leaked = self.text.replace("id: choose", "id: choose\n        env:\n          TOKEN: ${{ secrets.CODEX_ACCESS_TOKEN }}", 1)
        self.assertTrue(any("CODEX_ACCESS_TOKEN" in violation for violation in check_workflow(leaked)))

    def test_permissions_are_declared_and_minimal(self):
        self.assertRegex(self.text, r"(?m)^permissions:\n  contents: read$")
        self.assertRegex(self.text, r"(?m)^    permissions:\n      contents: read\n      issues: write$")
        # the caller also declares actions: write, for the successor job only (DarkFactory#15)
        self.assertRegex(self.caller, r"(?m)^permissions:\n  contents: read\n  issues: write\n  actions: write$")
        for text in (self.text, self.caller):
            self.assertNotIn("write-all", text)

    def test_only_named_secrets_and_no_personal_token(self):
        for text in (self.text, self.caller):
            self.assertLessEqual(set(re.findall(r"secrets\.([A-Za-z0-9_]+)", text)), set(actions.ALLOWED_SECRETS))
            self.assertNotRegex(text, r"(?i)secrets\.\w*(PAT|PERSONAL)\w*")
            self.assertNotIn("secrets: inherit", text)

    def test_every_action_is_pinned_to_a_full_sha_with_its_tag_in_a_comment(self):
        lines = re.findall(r"(?m)^\s+(?:-\s+)?uses:\s*(.+)$", self.text)
        self.assertGreaterEqual(len(lines), 4)
        for line in lines:
            self.assertRegex(line, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
        self.assertIn("actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0", lines)
        self.assertEqual(actions.unpinned_uses(self.text), [])
        self.assertEqual(actions.unpinned_uses(self.caller), [])

    def test_every_app_token_mint_uses_client_id_and_stays_pinned(self):
        # DarkFactory#18: `app-id` is deprecated in create-github-app-token v3; the secret keeps its name, its value is the client id
        mints = re.findall(r"(?ms)uses: actions/create-github-app-token@(\S+) # (\S+)\n\s+with:\n(.*?)(?=\n\s{6}- |\n\S|\Z)", self.text)
        self.assertEqual(len(mints), 3)
        for sha, tag, block in mints:
            self.assertEqual((sha, tag), ("f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc", "v3.4.0"))
            self.assertIn("client-id: ${{ secrets.DARK_FACTORY_APP_ID }}", block)
            self.assertNotRegex(block, r"(?m)^\s+app-id:")
        self.assertNotRegex(self.text, r"(?m)^\s+app-id:")
        self.assertTrue(any("app-id" in v for v in check_workflow(self.text.replace("client-id:", "app-id:", 1))))

    def test_the_darkfactory_ref_input_has_no_branch_default(self):
        self.assertRegex(self.text, r'(?ms)^      darkfactory-ref:\n.*?default: ""$')
        block = self.text.split("      darkfactory-ref:\n", 1)[1].split("      codex-version:", 1)[0]
        self.assertEqual(re.findall(r"(?m)^        default: (.*)$", block), ['""'])
        self.assertIn("DF_DARKFACTORY_REF: ${{ inputs.darkfactory-ref }}", actions._job_block(self.text, "drive"))
        self.assertTrue(any("darkfactory-ref" in v for v in check_workflow(self.text.replace(
            '        type: string\n        default: ""\n      codex-version:', "        type: string\n        default: master\n      codex-version:", 1))))

    def test_runner_is_chosen_by_a_hosted_job_and_the_drive_job_follows_it(self):
        choose = actions._job_block(self.text, "choose-runner")
        drive = actions._job_block(self.text, "drive")
        self.assertRegex(choose, r"(?m)^    runs-on: ubuntu-latest$")
        self.assertRegex(drive, r"(?m)^    needs: choose-runner$")
        self.assertRegex(drive, r"(?m)^    runs-on: \$\{\{ fromJSON\(needs\.choose-runner\.outputs\.runs-on\) \}\}$")
        self.assertNotIn("inputs.runner-labels", drive)
        self.assertIn("python3 -m darkfactory.runners choose", choose)

    def test_runner_inputs_and_defaults(self):
        self.assertRegex(self.text, r"(?ms)^      runner-mode:\n.*?default: auto$")
        self.assertRegex(self.text, r"(?ms)^      runner-labels:\n.*?default: \"\[\]\"$")
        self.assertRegex(self.text, r"(?ms)^      assume-online:\n.*?type: boolean\n        default: false$")
        self.assertIn("vars.DARK_FACTORY_RUNNER_LABELS", self.text)
        for mode in ("auto", "self-hosted", "hosted"):
            self.assertIn(mode, actions._job_block(self.text, "choose-runner") + self.text)

    def test_the_runner_listing_token_is_read_only_and_may_fail(self):
        choose = actions._job_block(self.text, "choose-runner")
        self.assertEqual(re.findall(r"permission-([\w-]+): (\w+)", choose),
                         [("administration", "read"), ("organization-self-hosted-runners", "read")])
        self.assertRegex(choose, r"(?ms)id: lister\n.*?continue-on-error: true")
        self.assertIn("steps.lister.outputs.token", choose)
        self.assertEqual(len(re.findall(r"steps\.lister\.outputs\.token", self.text)), 1)
        self.assertNotIn("permission-contents", choose)
        self.assertNotRegex(choose, r"(?m)^\s+concurrency:")
        self.assertNotIn("CODEX_API_KEY", choose)
        # the write token of the drive job is a different step, with the four permissions of #13 and no runner permission
        drive = actions._job_block(self.text, "drive")
        self.assertNotIn("self-hosted-runners", drive)
        self.assertNotIn("administration", drive)

    def test_drive_job_records_where_it_runs(self):
        drive = actions._job_block(self.text, "drive")
        self.assertIn("DF_RUNNER_KIND: ${{ needs.choose-runner.outputs.kind }}", drive)
        self.assertIn("DF_RUNNER_LABELS: ${{ needs.choose-runner.outputs.labels }}", drive)
        self.assertIn("DF_RELAX_USERNS: ${{ inputs.relax-userns-restriction }}", drive)

    def test_caller_template_shows_the_runner_inputs(self):
        self.assertRegex(self.caller, r"(?m)^      runner-mode: \$\{\{ github\.event_name == 'workflow_dispatch' && inputs\.runner-mode \|\| 'auto' \}\}$")
        self.assertRegex(self.caller, r"options: \[auto, self-hosted, hosted\]")
        self.assertRegex(self.caller, r"(?m)^      runner-labels: '\[\]'$")
        self.assertIn("assume-online", self.caller)
        self.assertNotIn('["ubuntu-latest"]', self.caller)

    def test_trigger_events_and_poll_in_the_caller(self):
        self.assertRegex(self.caller, r"types: \[opened, edited, labeled, reopened, closed\]")
        self.assertRegex(self.caller, r"cron: \"\*/15 \* \* \* \*\"")
        self.assertIn("workflow_dispatch:", self.caller)

    def test_every_step_after_preflight_is_skipped_when_blocked(self):
        _, steps = actions._steps(self.text)
        ungated = [re.search(r"name:\s*(.+)", s).group(1) for s in steps if "DF_BLOCKED" not in s and "if: always()" not in s]
        self.assertEqual(ungated, ["Check out DarkFactory", "Set up Python", "Set up Node", "Preflight inputs, App secrets and tools"])

    def test_the_checker_catches_violations(self):
        bad = self.text.replace("cancel-in-progress: false", "cancel-in-progress: true")
        self.assertTrue(check_workflow(bad))
        leaked = self.text.replace("      - name: Install the Codex CLI\n", "      - name: Install the Codex CLI\n        env:\n          K: ${{ secrets.CODEX_API_KEY }}\n", 1)
        self.assertTrue(any("CODEX_API_KEY" in v for v in check_workflow(leaked)))
        self.assertTrue(check_workflow(self.text + "\n      - run: gh pr create --fill\n"))
        self.assertTrue(check_workflow(self.text.replace("on:\n  workflow_call:", "on:\n  pull_request:\n  workflow_call:", 1)))
        self.assertTrue(check_workflow(self.text + "\n      - run: codex exec --dangerously-bypass-approvals-and-sandbox\n"))
        self.assertTrue(any("@main" in v for v in check_workflow(self.text.replace(
            "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0", "actions/create-github-app-token@main", 1))))
        self.assertTrue(any("choose-runner" in v for v in check_workflow(self.text.replace("needs: choose-runner", "needs: []"))))
        self.assertTrue(any("runs-on" in v for v in check_workflow(self.text.replace(
            "fromJSON(needs.choose-runner.outputs.runs-on)", "fromJSON(inputs.runner-labels)"))))
        self.assertTrue(any("write permission" in v for v in check_workflow(self.text.replace(
            "permission-administration: read", "permission-administration: write"))))
        self.assertTrue(any("GitHub-hosted" in v for v in check_workflow(self.text.replace(
            "  choose-runner:\n    # Always GitHub-hosted: it must run whether or not a self-hosted runner is online. It writes nothing and holds no\n    # write permission; the token it may mint is read-only and is only used to list runners.\n    runs-on: ubuntu-latest",
            "  choose-runner:\n    runs-on: self-hosted"))))
        self.assertTrue(any("variable" in v for v in check_workflow(self.text + "\n# ${{ vars.SOMETHING_ELSE }}\n")))
        self.assertTrue(check_workflow(self.text.replace("  choose-runner:", "  chooser:", 1)))
        self.assertTrue(check_caller(self.caller.replace("issues:\n    types", "pull_request:\n    types", 1)))
        self.assertTrue(check_caller(self.caller + "\nconcurrency:\n  group: x\n"))

    def test_yaml_parses_when_pyyaml_is_present(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        wf = yaml.safe_load(self.text)
        triggers = wf.get("on", wf.get(True))
        self.assertEqual(list(triggers), ["workflow_call"])
        self.assertEqual(wf["jobs"]["drive"]["concurrency"]["cancel-in-progress"], False)
        self.assertEqual(wf["permissions"], {"contents": "read"})
        caller = yaml.safe_load(self.caller)
        self.assertEqual(sorted(caller.get("on", caller.get(True))), ["issues", "schedule", "workflow_dispatch"])
        self.assertEqual(list(wf["jobs"]), ["choose-runner", "drive", "successor"])
        successor = wf["jobs"]["successor"]
        self.assertEqual(successor["permissions"], {"contents": "read", "actions": "write"})
        self.assertEqual(successor["needs"], "drive")
        self.assertEqual(successor["if"], "needs.drive.outputs.dispatch == 'true'")
        self.assertNotIn("concurrency", successor)
        self.assertNotIn("actions", wf["jobs"]["drive"]["permissions"])
        self.assertEqual(sorted(wf["jobs"]["drive"]["outputs"]), ["dispatch", "next-generation", "stop"])
        for name, default in (("max-slices", 0), ("time-budget-minutes", 0), ("failure-budget", 3), ("generation", "1"), ("max-generation", 20)):
            self.assertEqual(wf.get("on", wf.get(True))["workflow_call"]["inputs"][name]["default"], default, name)
        dispatch_inputs = caller["on"]["workflow_dispatch"]["inputs"] if "on" in caller else caller[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(sorted(dispatch_inputs), ["dry-run", "generation", "runner-mode"])
        self.assertEqual(caller["permissions"], {"contents": "read", "issues": "write", "actions": "write"})
        choose = wf["jobs"]["choose-runner"]
        self.assertEqual(choose["runs-on"], "ubuntu-latest")
        self.assertEqual(wf["jobs"]["drive"]["needs"], "choose-runner")
        self.assertEqual(wf["jobs"]["drive"]["runs-on"], "${{ fromJSON(needs.choose-runner.outputs.runs-on) }}")
        self.assertEqual(sorted(choose["outputs"]), ["kind", "labels", "runs-on"])
        lister = [s for s in choose["steps"] if s.get("id") == "lister"]
        self.assertEqual(len(lister), 1)
        self.assertTrue(lister[0]["continue-on-error"])
        self.assertEqual({k: v for k, v in lister[0]["with"].items() if k.startswith("permission-")},
                         {"permission-administration": "read", "permission-organization-self-hosted-runners": "read"})
        inputs = wf.get("on", wf.get(True))["workflow_call"]["inputs"]
        self.assertEqual((inputs["runner-mode"]["default"], inputs["runner-labels"]["default"], inputs["assume-online"]["default"]),
                         ("auto", "[]", False))
        self.assertNotIn("CODEX_API_KEY", str(choose))
        executor = [s for s in wf["jobs"]["drive"]["steps"] if s.get("id") == "executor"]
        self.assertEqual(len(executor), 1)
        self.assertIn("CODEX_API_KEY", executor[0]["env"])
        others = [s for s in wf["jobs"]["drive"]["steps"] if s.get("id") != "executor"]
        self.assertFalse([s for s in others if "CODEX_API_KEY" in str(s)])
        self.assertNotIn("CODEX_API_KEY", str(wf["jobs"]["drive"].get("env", {})))


class DriveWorkflowTests(unittest.TestCase):
    """DarkFactory#15: the keep-working loop in the workflow files."""

    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.caller = CALLER.read_text(encoding="utf-8")

    def test_the_drive_replaces_the_bare_orchestrator_in_the_executor_step_and_only_there(self):
        _, steps = actions._steps(self.text)
        executor = [s for s in steps if "id: executor" in s][0]
        self.assertIn("python3 -m darkfactory.drive", executor)
        self.assertNotIn("python3 -m darkfactory.orchestrate", self.text)
        self.assertIn("--max-slices", executor)
        # every stop condition has a documented exit code the step maps; only a refusal fails the job
        for code in ("0)", "10)", "11)", "12)", "13)", "14)"):
            self.assertIn(code, executor)

    def test_the_successor_job_is_minimal_hosted_and_holds_the_only_actions_write(self):
        successor = actions._job_block(self.text, "successor")
        self.assertRegex(successor, r"(?m)^    permissions:\n      contents: read\n      actions: write(?=\n    \S)")
        self.assertRegex(successor, r"(?m)^    runs-on: ubuntu-latest$")
        self.assertRegex(successor, r"(?m)^    if: needs\.drive\.outputs\.dispatch == 'true'$")
        self.assertEqual(re.findall(r"permission-([\w-]+): (\w+)", successor), [("actions", "write"), ("metadata", "read")])
        self.assertNotIn("CODEX_API_KEY", successor)
        self.assertNotRegex(successor, r"(?m)^    concurrency:")
        self.assertIn("python3 -m darkfactory.drive dispatch", successor)
        self.assertIn("github.workflow_ref", successor)
        self.assertEqual(len(re.findall(r"(?m)^\s+actions: write$", self.text)), 1)
        self.assertEqual(len(re.findall(r"(?m)^\s+permission-actions: write$", self.text)), 1)

    def test_the_drive_inputs_and_outputs(self):
        for name in ("time-budget-minutes", "failure-budget", "generation", "max-generation"):
            self.assertRegex(self.text, rf"(?m)^      {name}:$")
        self.assertRegex(self.text, r"(?ms)^      max-slices:\n.*?default: 0$")
        self.assertRegex(self.text, r"(?ms)^      generation:\n.*?type: string\n        default: \"1\"$")
        drive = actions._job_block(self.text, "drive")
        for name in ("stop", "dispatch", "next-generation"):
            self.assertIn(f"{name}: ${{{{ steps.executor.outputs.{name} }}}}", drive)
        self.assertIn("DF_PAUSED_VAR: ${{ vars.DARK_FACTORY_PAUSED }}", drive)
        self.assertEqual(sorted(set(re.findall(r"\bvars\.([A-Za-z0-9_]+)", self.text))), ["DARK_FACTORY_PAUSED", "DARK_FACTORY_RUNNER_LABELS"])

    def test_scenario_author_attempts_is_an_input_passed_to_the_drive(self):
        self.assertRegex(self.text, r"(?ms)^      scenario-author-attempts:\n.*?type: number\n        default: 2$")
        _, steps = actions._steps(self.text)
        executor = [s for s in steps if "id: executor" in s][0]
        self.assertIn("DF_SCENARIO_AUTHOR_ATTEMPTS: ${{ inputs.scenario-author-attempts }}", executor)
        self.assertIn('--scenario-author-attempts "$DF_SCENARIO_AUTHOR_ATTEMPTS"', executor)
        self.assertIn("scenario-author-attempts", self.caller)       # documented in the caller template, not an active input
        self.assertNotRegex(self.caller, r"(?m)^      scenario-author-attempts:")
        self.assertEqual(check_caller(self.caller), [])
        self.assertEqual(check_workflow(self.text), [])

    def test_the_caller_declares_what_a_successor_is_dispatched_with(self):
        self.assertRegex(self.caller, r"(?m)^      generation:\n        description: .*\n        type: string\n        default: \"1\"$")
        self.assertIn("generation: ${{ github.event_name == 'workflow_dispatch' && inputs.generation || '1' }}", self.caller)
        self.assertRegex(self.caller, r"(?m)^      max-slices: 0$")
        self.assertEqual(check_caller(self.caller), [])

    def test_the_checker_catches_a_widened_or_missing_successor(self):
        self.assertTrue(any("successor" in v for v in check_workflow(self.text.replace("  successor:", "  later:", 1))))
        widened = self.text.replace("      contents: read\n      actions: write\n    env:", "      contents: read\n      actions: write\n      issues: write\n    env:", 1)
        self.assertNotEqual(widened, self.text)
        self.assertTrue(any("exactly" in v for v in check_workflow(widened)))
        self.assertTrue(any("dispatch" in v for v in check_workflow(self.text.replace("needs.drive.outputs.dispatch == 'true'", "always()", 1))))
        self.assertTrue(any("actions: write" in v for v in check_workflow(self.text.replace(
            "      issues: write\n    concurrency:", "      issues: write\n      actions: write\n    concurrency:", 1))))
        self.assertTrue(any("CODEX_API_KEY" in v for v in check_workflow(self.text.replace(
            "    steps:\n      - name: Check out DarkFactory\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n        with:\n          repository: ${{ inputs.darkfactory-repository }}\n          ref: ${{ inputs.darkfactory-ref }}\n          path: .darkfactory\n          persist-credentials: false\n\n      - name: Set up Python\n        uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0\n        with:\n          python-version: \"3.12\"\n\n      - name: Mint a token that can only dispatch",
            "    steps:\n      - run: echo ${{ secrets.CODEX_API_KEY }}\n      - name: Check out DarkFactory\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n        with:\n          repository: ${{ inputs.darkfactory-repository }}\n          ref: ${{ inputs.darkfactory-ref }}\n          path: .darkfactory\n          persist-credentials: false\n\n      - name: Set up Python\n        uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0\n        with:\n          python-version: \"3.12\"\n\n      - name: Mint a token that can only dispatch", 1))))
        self.assertTrue(any("actions: write" in v for v in check_caller(self.caller.replace("  actions: write\n", "", 1))))
        self.assertTrue(any("generation" in v for v in check_caller(self.caller.replace("      generation:\n", "      gen:\n", 1))))


class PinningCheckTests(unittest.TestCase):
    """DarkFactory#17: every `uses:` is a full 40-character commit SHA."""
    CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"

    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.caller = CALLER.read_text(encoding="utf-8")

    def swap(self, text, old, new):
        out = text.replace(old, new, 1)
        self.assertNotEqual(out, text)
        return out

    def test_unpinned_uses_cases(self):
        cases = [("actions/checkout@v7.0.1", "tag"), ("actions/checkout@v4", "tag"), ("actions/checkout@master", "branch"),
                 ("actions/checkout@main", "branch"), ("actions/checkout@3d3c42e", "short SHA"), ("actions/checkout", "no `@ref`"),
                 (f"actions/checkout@{SHA.upper()}", "upper case")]
        for use, kind in cases:
            with self.subTest(use=use):
                bad = actions.unpinned_uses(f"    steps:\n      - uses: {use}\n")
                self.assertEqual(len(bad), 1)
                self.assertIn(f"`uses: {use}`", bad[0])
                self.assertIn(kind, bad[0])
                self.assertIn("full 40-character commit SHA", bad[0])
        for ok in (f"{self.CHECKOUT} # v7.0.1", f"{self.CHECKOUT}", "./.github/actions/local", "./local@v1",
                   "docker://alpine:3.20", f"GuicedEE/DarkFactory/.github/workflows/drive-board.yml@{SHA}", f'"{self.CHECKOUT}"'):
            with self.subTest(ok=ok):
                self.assertEqual(actions.unpinned_uses(f"      - uses: {ok}\n"), [])
                self.assertEqual(actions.unpinned_uses(f"    uses: {ok}\n"), [])

    def test_every_unpinned_reference_is_listed_with_its_own_reason(self):
        text = f"      - uses: {self.CHECKOUT}\n      - uses: a/b@v1\n      - uses: c/d@master\n      - uses: ./x\n"
        bad = actions.unpinned_uses(text)
        self.assertEqual(len(bad), 2)
        self.assertIn("tag `v1`", bad[0])
        self.assertIn("`master`", bad[1])

    def test_check_workflow_rejects_a_tag_a_branch_and_a_short_sha(self):
        for use, word in (("actions/checkout@v7.0.1", "tag"), ("actions/checkout@master", "branch"), ("actions/checkout@3d3c42e", "short SHA")):
            with self.subTest(use=use):
                bad = check_workflow(self.swap(self.text, self.CHECKOUT + " # v7.0.1", use))
                self.assertTrue(any(f"`uses: {use}`" in v and word in v for v in bad), bad)
        self.assertEqual(check_workflow(self.text), [])
        # a local path is accepted
        local = self.swap(self.text, self.CHECKOUT + " # v7.0.1", "./.github/actions/local")
        self.assertEqual([v for v in check_workflow(local) if "uses:" in v], [])

    def test_check_caller_rejects_a_tag_a_branch_and_a_short_sha(self):
        for ref, word in (("v1", "tag"), ("master", "branch"), (SHA[:7], "short SHA")):
            with self.subTest(ref=ref):
                text = self.caller.replace(f"drive-board.yml@{self.caller_sha()}", f"drive-board.yml@{ref}", 1).replace(
                    f"darkfactory-ref: {self.caller_sha()}", f"darkfactory-ref: {ref}", 1)
                bad = check_caller(text)
                self.assertTrue(any(f"drive-board.yml@{ref}`" in v and word in v for v in bad), bad)
                # --allow-unpinned lifts the SHA requirement only
                self.assertEqual(check_caller(text, allow_unpinned=True), [])
        self.assertEqual(check_caller(self.caller), [])

    def caller_sha(self):
        return re.search(r"drive-board\.yml@([0-9a-f]{40})\n", self.caller.replace("\r\n", "\n")).group(1)

    def test_caller_darkfactory_ref_must_be_given_and_match_the_uses_ref(self):
        sha = self.caller_sha()
        other = "b" * 40
        mismatch = self.caller.replace(f"darkfactory-ref: {sha}", f"darkfactory-ref: {other}", 1)
        self.assertTrue(any("differs" in v for v in check_caller(mismatch)))
        missing = re.sub(r"(?m)^\s+darkfactory-ref:.*\r?\n", "", self.caller, count=1)
        self.assertTrue(any("does not pass `darkfactory-ref:`" in v for v in check_caller(missing)))
        self.assertTrue(any("differs" in v for v in check_caller(mismatch, allow_unpinned=True)))

    def test_the_shipped_files_pass_through_the_command_line(self):
        self.assertEqual(actions.main(["check", str(WORKFLOW)]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "w.yml"
            bad.write_text(self.text.replace(self.CHECKOUT + " # v7.0.1", "actions/checkout@v7.0.1", 1), encoding="utf-8")
            self.assertEqual(actions.main(["check", str(bad)]), 1)


class QualificationWorkflowTests(unittest.TestCase):
    def test_manual_probe_never_receives_credentials_or_relaxes_the_sandbox(self):
        probe = (WORKFLOW.parent / "sandbox-qualification.yml").read_text(encoding="utf-8")
        self.assertIn("\non:\n  workflow_dispatch:\n", probe)
        self.assertNotRegex(probe, r"(?m)^  (schedule|issues|push|pull_request|workflow_call):")
        self.assertRegex(probe, r"(?m)^permissions:\n  contents: read$")
        self.assertIn("persist-credentials: false", probe)
        self.assertIn("python -m darkfactory.actions sandbox-selftest", probe)
        self.assertNotRegex(probe, r"secrets\.|GH_TOKEN|CODEX_API_KEY|sysctl|darkfactory\.orchestrate")
        for ref in re.findall(r"(?m)^\s+uses:\s*(\S+)", probe):
            self.assertRegex(ref, r"^actions/(checkout|setup-python)@[a-f0-9]{40}$")



class CliTests(unittest.TestCase):
    def test_check_command_passes_on_the_shipped_files(self):
        self.assertEqual(actions.main(["check", str(WORKFLOW)]), 0)
        self.assertEqual(actions.main(["check", str(CALLER), "--caller"]), 0)


if __name__ == "__main__":
    unittest.main()
