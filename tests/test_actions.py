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

GOOD_ENV = {"DF_BOARD": "13", "DF_BOARD_OWNER": "GuicedEE", "DF_HAS_APP_ID": "true", "DF_HAS_APP_KEY": "true"}
ALL_TOOLS = {"git", "gh", "node", "npm", "codex", "bwrap"}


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
        problems = preflight(GOOD_ENV, which_of("git", "node"), "pre")
        self.assertEqual(names(problems), ["gh", "npm"])
        self.assertTrue(all(p.kind == "tool" for p in problems))

    def test_bad_inputs_are_named(self):
        problems = preflight({**GOOD_ENV, "DF_BOARD": "thirteen", "DF_BOARD_OWNER": " "}, which_of(*ALL_TOOLS), "pre")
        self.assertEqual(names(problems), ["board", "board-owner"])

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

    def test_permissions_are_declared_and_minimal(self):
        self.assertRegex(self.text, r"(?m)^permissions:\n  contents: read$")
        self.assertRegex(self.text, r"(?m)^    permissions:\n      contents: read\n      issues: write$")
        self.assertRegex(self.caller, r"(?m)^permissions:\n  contents: read\n  issues: write$")
        for text in (self.text, self.caller):
            self.assertNotIn("write-all", text)

    def test_only_named_secrets_and_no_personal_token(self):
        for text in (self.text, self.caller):
            self.assertLessEqual(set(re.findall(r"secrets\.([A-Za-z0-9_]+)", text)), set(actions.ALLOWED_SECRETS))
            self.assertNotRegex(text, r"(?i)secrets\.\w*(PAT|PERSONAL)\w*")
            self.assertNotIn("secrets: inherit", text)

    def test_third_party_actions_are_pinned(self):
        uses = re.findall(r"(?m)^\s+(?:-\s+)?uses:\s*(\S+)", self.text)
        self.assertGreaterEqual(len(uses), 4)
        for u in uses:
            self.assertRegex(u, r"^[\w.-]+/[\w.-]+@v\d+\.\d+\.\d+$")
        self.assertIn("actions/create-github-app-token@v3.4.0", uses)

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
        self.assertTrue(check_workflow(self.text.replace("@v3.4.0", "@main")))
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
        executor = [s for s in wf["jobs"]["drive"]["steps"] if s.get("id") == "executor"]
        self.assertEqual(len(executor), 1)
        self.assertIn("CODEX_API_KEY", executor[0]["env"])
        others = [s for s in wf["jobs"]["drive"]["steps"] if s.get("id") != "executor"]
        self.assertFalse([s for s in others if "CODEX_API_KEY" in str(s)])
        self.assertNotIn("CODEX_API_KEY", str(wf["jobs"]["drive"].get("env", {})))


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
