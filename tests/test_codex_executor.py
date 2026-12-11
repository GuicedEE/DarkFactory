"""Tests for darkfactory.codex_executor (DarkFactory#12). Offline: a stub stands in for the codex CLI, git is local.

The one live run (a single tiny prompt through the real CLI, read-only sandbox) is gated behind DARKFACTORY_LIVE=1.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from darkfactory.codex_executor import CodexExecutor, assert_codex_argv, codex_argv
from darkfactory.executor import ExecutorError, RunRequest, assert_no_bypass
from tests.test_executor import GIT_ENV, git, make_remote, request

FIXTURES = Path(__file__).parent / "fixtures" / "orchestrate"
STUB = [sys.executable, str(FIXTURES / "stub_codex.py")]
LAUNCHER = [sys.executable, str(FIXTURES / "stub_launcher.py"), "--"]


def argv(**kw):
    base = dict(codex_cmd=["codex"], sandbox="read-only")
    base.update(kw)
    return codex_argv(**base)


class CommandLine(unittest.TestCase):
    """Acceptance 2: an explicit sandbox mode on every command, and a bypass flag is refused."""

    def test_read_only_command_has_an_explicit_sandbox_and_nothing_else_that_widens_it(self):
        a = argv()
        self.assertEqual(a[:3], ["codex", "exec", "--color"])
        self.assertEqual(a[a.index("-s") + 1], "read-only")
        self.assertIn("approval_policy=never", a)
        self.assertEqual(a[-1], "-")                      # the brief is read from stdin
        self.assertNotIn("-m", a)                         # no model named: the CLI's own default
        self.assertFalse([x for x in a if "network_access" in x])
        self.assertFalse([x for x in a if "effort" in x])

    def test_network_is_switched_on_only_by_the_profile_and_only_with_workspace_write(self):
        a = argv(sandbox="workspace-write", network_access=True)
        self.assertEqual(a[a.index("-s") + 1], "workspace-write")
        self.assertIn("sandbox_workspace_write.network_access=true", a)
        self.assertFalse([x for x in argv(sandbox="workspace-write") if "network_access" in x])
        with self.assertRaises(ExecutorError):
            argv(sandbox="read-only", network_access=True)

    def test_the_run_reads_json_events_so_token_usage_can_be_recorded(self):
        a = argv()
        self.assertIn("--json", a)
        self.assertLess(a.index("--json"), a.index("-s"))
        assert_codex_argv(a)

    def test_model_and_effort_only_when_the_policy_names_them(self):
        a = argv(model="gpt-6.2-sol", effort="high")
        self.assertEqual(a[a.index("-m") + 1], "gpt-6.2-sol")
        self.assertIn("model_reasoning_effort=high", a)

    def test_the_launcher_prefix_comes_first(self):
        a = argv(launcher=["wsl", "-d", "Ubuntu", "--"])
        self.assertEqual(a[:5], ["wsl", "-d", "Ubuntu", "--", "codex"])

    def test_the_full_access_sandbox_is_not_available(self):
        for bad in ("danger-full-access", "", "workspace"):
            with self.assertRaises(ExecutorError):
                argv(sandbox=bad)
        with self.assertRaises(ExecutorError):
            CodexExecutor(STUB, sandbox="danger-full-access")

    def test_a_bypass_flag_anywhere_is_refused(self):
        for flag in ("--dangerously-bypass-approvals-and-sandbox", "--yolo", "--full-auto", "danger-full-access"):
            with self.assertRaises(ExecutorError, msg=flag):
                argv(extra_args=[flag])
            with self.assertRaises(ExecutorError, msg=flag):
                CodexExecutor(STUB, extra_args=[flag])
            with self.assertRaises(ExecutorError, msg=flag):
                CodexExecutor(STUB, launcher=["wsl", flag])
            with self.assertRaises(ExecutorError, msg=flag):
                assert_no_bypass(["codex", "exec", flag])

    def test_the_final_check_refuses_a_command_line_it_did_not_build(self):
        good = argv()
        assert_codex_argv(good)
        bad_lines = {
            "no sandbox": [a for i, a in enumerate(good) if a != "-s" and good[i - 1] != "-s"],
            "two sandboxes": good[:-1] + ["-s", "workspace-write", "-"],
            "approval relaxed": [("approval_policy=on-failure" if a == "approval_policy=never" else a) for a in good],
            "no approval setting": [a for i, a in enumerate(good) if a != "-c" and good[i - 1] != "-c"],
            "sandbox_mode override": good[:-1] + ["-c", "sandbox_mode=danger-full-access", "-"],
            "sandbox_mode override, other spelling": good[:-1] + ["--config=sandbox_mode=workspace-write", "-"],
            "extra writable root": good[:-1] + ["-c", "sandbox_workspace_write.writable_roots=[\"/\"]", "-"],
            "add-dir": good[:-1] + ["--add-dir", "/", "-"],
            "not exec": [a for a in good if a != "exec"],
        }
        for name, line in bad_lines.items():
            with self.assertRaises(ExecutorError, msg=name):
                assert_codex_argv(line)

    def test_a_model_or_effort_that_is_not_a_plain_name_is_refused(self):
        for model in ("x; rm -rf /", "-m", "a b"):
            with self.assertRaises(ExecutorError, msg=model):
                argv(model=model)
        with self.assertRaises(ExecutorError):
            argv(effort='high" -c x=1')


class StubBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.out = self.root / "stub-out.json"
        self.url = make_remote(self.root)

    def req(self, **kw):
        env = {"STUB_OUT": str(self.out), **kw.pop("env", {})}
        return request(self.root, self.url, env=env, **kw)

    def recorded(self) -> dict:
        return json.loads(self.out.read_text(encoding="utf-8"))


class StubRuns(StubBase):
    def test_the_brief_goes_in_on_stdin_in_the_clone_and_the_run_is_ok(self):
        ex = CodexExecutor(STUB, sandbox="workspace-write", model="m1", effort="low", log_dir=str(self.root / "logs"))
        r = ex.run(self.req())
        self.assertTrue(r.ok, r)
        self.assertEqual(r.exit_code, 0)
        seen = self.recorded()
        self.assertEqual(seen["stdin"], "BRIEF TEXT")
        self.assertEqual(os.path.realpath(seen["cwd"]), os.path.realpath(self.root / "work"))
        self.assertEqual(seen["argv"][:2], ["exec", "--color"])
        self.assertIn("workspace-write", seen["argv"])
        self.assertIn("m1", seen["argv"])
        self.assertEqual(r.details["provider"], "codex")
        self.assertEqual(r.details["sandbox"], "workspace-write")
        self.assertEqual(r.details["observed_model"], "stub-model")
        self.assertEqual(r.details["tokens_used"], 1234)
        self.assertIn("In Review", r.output)

    def test_the_hosted_workers_key_is_not_passed_on(self):
        with mock.patch.dict(os.environ, {"CODEX_API_KEY": "not-a-real-key"}):
            r = CodexExecutor(STUB).run(self.req())
        self.assertTrue(r.ok, r)
        self.assertFalse(self.recorded()["saw_codex_api_key"])

    def test_a_launcher_prefix_runs_the_cli(self):
        trace = self.root / "launcher.txt"
        ex = CodexExecutor(STUB, launcher=LAUNCHER)
        r = ex.run(self.req(env={"STUB_LAUNCHER_OUT": str(trace)}))
        self.assertTrue(r.ok, r)
        self.assertTrue(trace.exists(), "the launcher was not used")
        self.assertEqual(self.recorded()["stdin"], "BRIEF TEXT")      # stdin passes through the launcher

    def test_a_failed_run_keeps_its_clone_and_is_not_ok(self):
        r = CodexExecutor(STUB).run(self.req(env={"STUB_MODE": "exit1"}))
        self.assertFalse(r.ok)
        self.assertEqual(r.exit_code, 1)
        self.assertEqual(r.clone_kept, str(self.root / "work"))
        self.assertNotIn("unavailable", r.details)

    def test_a_timeout_is_reported_and_the_process_is_killed(self):
        t0 = time.monotonic()
        r = CodexExecutor(STUB, timeout_s=2).run(self.req(env={"STUB_MODE": "sleep"}))
        self.assertTrue(r.timed_out)
        self.assertFalse(r.ok)
        self.assertLess(time.monotonic() - t0, 30)

    def test_a_pushing_run_leaves_a_clean_clone_that_is_removed(self):
        r = CodexExecutor(STUB, sandbox="workspace-write").run(self.req(env={"STUB_MODE": "push", **GIT_ENV}))
        self.assertTrue(r.ok, r)
        self.assertIsNone(r.clone_kept)
        self.assertFalse((self.root / "work").exists())

    def test_a_model_the_account_cannot_use_is_unavailability_not_a_failed_run(self):
        r = CodexExecutor(STUB, model="gpt-x").run(self.req(env={"STUB_MODE": "model_refused"}))
        self.assertFalse(r.ok)
        self.assertEqual(r.details["unavailable"]["reason"], "model-not-accessible")
        self.assertIn("model_not_in_accessible_catalog", r.details["unavailable"]["detail"])
        self.assertIsNone(r.clone_kept)                       # nothing ran in it, so the next candidate can clone again
        self.assertFalse((self.root / "work").exists())

    def test_no_login_is_unavailability_and_a_quota_signal_is_recorded_without_unavailability(self):
        r = CodexExecutor(STUB).run(self.req(env={"STUB_MODE": "not_logged_in"}))
        self.assertEqual(r.details["unavailable"]["reason"], "not-logged-in")
        r2 = CodexExecutor(STUB).run(self.req(workdir=str(self.root / "work2"), env={"STUB_MODE": "quota"}))
        self.assertNotIn("unavailable", r2.details)
        self.assertEqual(r2.details["provider_limit"]["reason"], "quota-exhausted")
        self.assertEqual(r2.clone_kept, str(self.root / "work2"))     # an ordinary failed run keeps its clone

    def test_logs_are_distinct_per_attempt_repair_and_retry(self):
        logs = self.root / "logs"
        ex = CodexExecutor(STUB, log_dir=str(logs), clone=False)
        for i, (attempt, env) in enumerate([(1, {}), (2, {}), (2, {"DARKFACTORY_REPAIR_ATTEMPT": "1"}), (2, {})]):
            work = self.root / f"w{i}"
            work.mkdir()
            r = ex.run(self.req(attempt=attempt, workdir=str(work), env=env))
            self.assertTrue(r.ok, r)
        names = sorted(p.name for p in logs.iterdir())
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len([n for n in names if n.endswith(".out.txt")]), 4)
        self.assertTrue(any("-a1-codex" in n for n in names))
        self.assertTrue(any("-a2-r1-codex" in n for n in names))
        self.assertTrue(any("-t2" in n for n in names), names)         # the second run of attempt 2 did not overwrite the first

    def test_a_missing_cli_is_an_error_not_an_exception(self):
        with mock.patch.dict(os.environ, {"DARKFACTORY_CODEX": ""}), mock.patch("shutil.which", return_value=None):
            ex = CodexExecutor(None)
        self.assertEqual(ex.codex_cmd, [])
        self.assertTrue(ex.preflight()[0].startswith("cli-missing"))
        self.assertIn("not found", ex.run(self.req()).error)


class TokenUsage(StubBase):
    """DarkFactory#21. The stub emits events shaped after the documented `codex exec --json` schema (usage on turn.completed).
    These tests prove the executor's reading of that schema, not the behaviour of a real Codex run."""

    def run_it(self, env=None, **kw):
        return CodexExecutor(STUB, **kw).run(self.req(env=env or {}))

    def test_the_documented_usage_is_recorded_in_the_projects_shape_and_as_reported(self):
        r = self.run_it()
        self.assertTrue(r.ok, r)
        # input_tokens includes the cached ones in Codex's own report; the project's shape keeps them apart
        self.assertEqual(r.details["usage"], {"input_tokens": 315, "output_tokens": 122, "cache_read_input_tokens": 24448})
        self.assertEqual(r.details["codex_usage"], {"input_tokens": 24763, "cached_input_tokens": 24448, "output_tokens": 122,
                                                    "reasoning_output_tokens": 0})
        self.assertEqual(r.details["thread_id"], "stub-thread")
        self.assertEqual(r.details["json_events"], 5)

    def test_the_output_is_still_the_final_message_not_the_event_stream(self):
        r = self.run_it()
        self.assertEqual(r.output, "Status: In Review")
        self.assertNotIn("turn.completed", r.output)

    def test_the_raw_events_are_kept_in_the_log(self):
        logs = self.root / "logs"
        r = self.run_it(log_dir=str(logs))
        text = Path(r.details["output_log"]).read_text(encoding="utf-8")
        self.assertIn('"type": "turn.completed"', text)

    def test_a_stream_without_usage_is_unavailable_never_zero(self):
        r = self.run_it({"STUB_USAGE": "none"})
        self.assertTrue(r.ok, r)
        self.assertNotIn("usage", r.details)
        self.assertNotIn("codex_usage", r.details)

    def test_a_report_that_contradicts_itself_is_not_used(self):
        r = self.run_it({"STUB_USAGE": "bad"})                 # more cached than total input
        self.assertNotIn("usage", r.details)

    def test_a_missing_cached_figure_leaves_the_cached_column_out(self):
        r = self.run_it({"STUB_USAGE": "missing-cached"})
        self.assertEqual(r.details["usage"], {"input_tokens": 24763, "output_tokens": 122})

    def test_usage_of_several_turns_adds_up(self):
        two = json.dumps({"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 3, "reasoning_output_tokens": 1})
        from darkfactory.usage import from_codex, parse_codex_events
        text = "\n".join(json.dumps({"type": "turn.completed", "usage": json.loads(two)}) for _ in range(2))
        stream = parse_codex_events(text)
        self.assertEqual(stream.turns_with_usage, 2)
        self.assertEqual(from_codex(stream.usage), {"input_tokens": 12, "output_tokens": 6, "cache_read_input_tokens": 8})

    def test_a_failed_start_in_json_mode_is_still_recognised_by_its_text(self):
        r = CodexExecutor(STUB, model="gpt-x").run(self.req(env={"STUB_MODE": "model_refused"}))
        self.assertEqual(r.details["unavailable"]["reason"], "model-not-accessible")
        self.assertNotIn("usage", r.details)

    def test_the_old_stderr_total_is_kept_but_is_not_mistaken_for_input_and_output(self):
        r = self.run_it({"STUB_USAGE": "none"})
        self.assertEqual(r.details["tokens_used"], 1234)
        self.assertNotIn("usage", r.details)


class Preflight(unittest.TestCase):
    def test_ready_when_installed_flags_present_and_logged_in(self):
        self.assertEqual(CodexExecutor(STUB).preflight(), [])
        self.assertIsNone(CodexExecutor(STUB).health())

    def test_not_logged_in(self):
        with mock.patch.dict(os.environ, {"STUB_LOGIN": "out"}):
            h = CodexExecutor(STUB).health()
        self.assertEqual(h[0], "not-logged-in")
        self.assertIn("9.9.9-stub", h[1])                           # the CLI version is part of the report

    def test_an_api_key_login_is_logged_in(self):
        # DarkFactory#18: `codex login --with-api-key` makes `codex login status` print "API key configured - sk-proj-***abcde"
        with mock.patch.dict(os.environ, {"STUB_LOGIN": "apikey"}):
            self.assertIsNone(CodexExecutor(STUB).health())
            self.assertEqual(CodexExecutor(STUB).preflight(), [])

    def test_logged_out_empty_and_failing_status_are_not_logged_in(self):
        for mode in ("out", "empty", "apikey-fail"):
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {"STUB_LOGIN": mode}):
                self.assertEqual(CodexExecutor(STUB).health()[0], "not-logged-in")
                self.assertTrue(CodexExecutor(STUB).preflight()[0].startswith("not-logged-in"))

    def test_login_text_classification(self):
        from darkfactory.codex_executor import _login_ok
        self.assertTrue(_login_ok(0, "API key configured - sk-proj-***abcde"))
        self.assertTrue(_login_ok(0, "Logged in using ChatGPT"))
        self.assertFalse(_login_ok(0, "Not logged in"))
        self.assertFalse(_login_ok(0, ""))
        self.assertFalse(_login_ok(1, "API key configured - sk-proj-***abcde"))
        self.assertFalse(_login_ok(None, "Logged in using ChatGPT"))

    def test_no_key_value_is_echoed_into_a_report(self):
        full = "sk-proj-FAKE1234567890abcdef"
        with mock.patch.dict(os.environ, {"STUB_LOGIN": "leak"}):
            h = CodexExecutor(STUB).health()
            pf = CodexExecutor(STUB).preflight()
        self.assertEqual(h[0], "not-logged-in")
        self.assertNotIn(full, h[1] + "".join(pf))
        self.assertNotIn("1234567890", h[1] + "".join(pf))
        self.assertIn("sk-***", h[1])
        # a configured key is never part of the report either: a healthy preflight reports nothing at all
        with mock.patch.dict(os.environ, {"STUB_LOGIN": "apikey"}):
            self.assertEqual(CodexExecutor(STUB).preflight(), [])
        from darkfactory.codex_executor import _redact_keys
        self.assertEqual(_redact_keys(f"key {full} and sk-abc_DEF-123"), "key sk-*** and sk-***")

    def test_an_old_cli_without_the_flags_is_cli_missing(self):
        with mock.patch.dict(os.environ, {"STUB_HELP": "old"}):
            h = CodexExecutor(STUB).health()
        self.assertEqual(h[0], "cli-missing")
        self.assertIn("--sandbox", h[1])

    def test_a_command_that_cannot_start(self):
        self.assertEqual(CodexExecutor(["definitely-not-a-command-xyz"]).health()[0], "cli-missing")

    def test_through_a_launcher(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.dict(os.environ, {"STUB_LAUNCHER_OUT": str(Path(d) / "t.txt")}):
            self.assertIsNone(CodexExecutor(STUB, launcher=LAUNCHER).health())
            self.assertTrue((Path(d) / "t.txt").exists())

    def test_no_credential_file_is_read(self):
        # health() only runs the CLI; it opens no file of its own
        opened = []
        real_open = open
        with mock.patch("builtins.open", side_effect=lambda *a, **k: (opened.append(a[0]), real_open(*a, **k))[1]):
            CodexExecutor(STUB).health()
        self.assertEqual([p for p in opened if ".codex" in str(p) or "auth" in str(p).lower()], [])


class RoutedExecutorTests(unittest.TestCase):
    """RoutedExecutor turns a route into the right executor with the route's profile, model, effort and time cap."""

    def setUp(self):
        from tests.test_router import attrs, policy_dict, spec, cand
        from darkfactory import router as rt
        self.rt, self.attrs = rt, attrs
        d = policy_dict()
        d["providers"]["codex"]["launcher"] = ["wsl", "-d", "Ubuntu", "--"]
        d["defaults"]["implementer"] = spec(cand("codex", "gpt-a", "high"), cand("claude", "sonnet"), minutes=30, usd=2.5)
        d["defaults"]["verifier"] = spec(cand("claude", "opus"), cand("codex", "gpt-b"), profile="review-readonly", minutes=10)
        self.policy = rt.validate_policy(d)
        self.rx = rt.RoutedExecutor(self.policy, claude_cmd=["claude"], codex_cmd=["codex"])

    def route(self, role, avail=None):
        return self.rt.route(self.policy, self.attrs(), role, 1, avail)

    def test_a_codex_route_becomes_a_codex_executor_with_the_profiles_sandbox_network_and_launcher(self):
        ex = self.rx._build(self.route("implementer"))
        self.assertIsInstance(ex, CodexExecutor)
        a = ex.argv()
        self.assertEqual(a[:5], ["wsl", "-d", "Ubuntu", "--", "codex"])
        self.assertEqual(a[a.index("-s") + 1], "workspace-write")
        self.assertIn("sandbox_workspace_write.network_access=true", a)
        self.assertEqual(a[a.index("-m") + 1], "gpt-a")
        self.assertIn("model_reasoning_effort=high", a)
        self.assertEqual(ex.timeout_s, 30 * 60)

    def test_a_read_only_codex_route_has_no_network(self):
        ex = self.rx._build(self.route("verifier", self.rt.Availability.fixed(claude="cli-missing")))
        self.assertEqual(ex.argv()[ex.argv().index("-s") + 1], "read-only")
        self.assertFalse([a for a in ex.argv() if "network_access" in a])

    def test_a_claude_route_becomes_a_claude_executor_with_the_routes_model_budget_and_tools(self):
        from darkfactory.executor import ClaudeExecutor
        ex = self.rx._build(self.route("implementer", self.rt.Availability.fixed(codex="cli-missing")))
        self.assertIsInstance(ex, ClaudeExecutor)
        a = ex.argv(request(Path("."), "x"))
        self.assertEqual(a[a.index("--model") + 1], "sonnet")
        self.assertEqual(a[a.index("--max-budget-usd") + 1], "2.5")
        self.assertEqual(a[a.index("--tools") + 1], "Bash,Read,Edit,Write,Glob,Grep")
        self.assertIn("Bash(git push origin HEAD:*)", a)
        self.assertEqual(ex.timeout_s, 30 * 60)

    def test_a_read_only_claude_route_has_no_bash_no_edit_and_no_write(self):
        from darkfactory.executor import ClaudeExecutor
        ex = self.rx._build(self.route("verifier"))
        self.assertIsInstance(ex, ClaudeExecutor)
        a = ex.argv(request(Path("."), "x"))
        self.assertEqual(a[a.index("--tools") + 1], "Read,Glob,Grep")
        allow = a[a.index("--allowedTools") + 1:a.index("--disallowedTools")]
        self.assertEqual([r for r in allow if r.startswith(("Bash", "Edit", "Write"))], [])
        self.assertEqual(allow, ["Read", "Glob", "Grep"])

    def test_the_executor_refuses_what_the_router_should_never_have_sent(self):
        from darkfactory.router import Route
        unrouted = self.rx.run(request(Path("."), "x"))
        self.assertIn("no routing decision", unrouted.error)
        held = Route("implementer", 1, "r", "delivery", 1, None)
        req = request(Path("."), "x")
        req.route = held
        self.assertFalse(self.rx.run(req).ok)
        unapproved = self.route("implementer")
        unapproved.permission = {**unapproved.permission, "approved": False}
        req.route = unapproved
        r = self.rx.run(req)
        self.assertIn("not approved", r.error)

    def test_end_to_end_through_real_processes_for_both_providers(self):
        from darkfactory import router as rt
        from tests.test_executor import STUB as CLAUDE_STUB
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            root = Path(d)
            url = make_remote(root)
            policy = rt.validate_policy({**json.loads(json.dumps(self._raw())), "providers": {
                "codex": {"cli": "codex", "login": "cli-login", "launcher": LAUNCHER},
                "claude": {"cli": "claude", "login": "cli-login"}}})
            rx = rt.RoutedExecutor(policy, claude_cmd=[sys.executable, CLAUDE_STUB], codex_cmd=STUB, log_dir=str(root / "logs"))
            out_c, out_x = root / "c.json", root / "x.json"
            env = {"STUB_LAUNCHER_OUT": str(root / "l.txt")}
            r1 = request(root, url, workdir=str(root / "w1"), env={"STUB_OUT": str(out_x), **env})
            r1.route = rt.route(policy, self.attrs(), "implementer", 1)
            res = rx.run(r1)
            self.assertTrue(res.ok, res)
            self.assertEqual((res.details["provider"], res.details["model"]), ("codex", "gpt-a"))
            r2 = request(root, url, workdir=str(root / "w2"), env={"STUB_OUT": str(out_c)})
            r2.route = rt.route(policy, self.attrs(), "implementer", 1, rt.Availability.fixed(codex="cli-missing"))
            res = rx.run(r2)
            self.assertTrue(res.ok, res)
            self.assertEqual((res.details["provider"], res.details["model"]), ("claude", "sonnet"))
            self.assertIn("--model", json.loads(out_c.read_text(encoding="utf-8"))["argv"])
            self.assertIn("workspace-write", json.loads(out_x.read_text(encoding="utf-8"))["argv"])

    def test_health_goes_through_each_providers_own_check(self):
        with mock.patch.dict(os.environ, {"STUB_LOGIN": "out"}):
            rx = self.rt.RoutedExecutor(self.rt.validate_policy(self._raw()), codex_cmd=STUB)
            self.assertEqual(rx.health("codex")[0], "not-logged-in")
        rx = self.rt.RoutedExecutor(self.rt.validate_policy(self._raw()), codex_cmd=STUB, claude_cmd=["definitely-not-claude-xyz"])
        self.assertIsNone(rx.health("codex"))
        self.assertEqual(rx.health("claude")[0], "cli-missing")

    @staticmethod
    def _raw():
        from tests.test_router import policy_dict, spec, cand
        d = policy_dict()
        d["defaults"]["implementer"] = spec(cand("codex", "gpt-a", "high"), cand("claude", "sonnet"), minutes=1, usd=2.5)
        return d


@unittest.skipUnless(os.environ.get("DARKFACTORY_LIVE") == "1", "set DARKFACTORY_LIVE=1 to run one tiny prompt on the real codex CLI")
class LiveSmoke(unittest.TestCase):
    """One live run through the Codex executor: read-only profile, one tiny prompt, a throwaway directory. Writes
    nothing to GitHub. The elapsed time and outcome are printed and, with DARKFACTORY_LIVE_OUT, written to a file."""

    def test_one_word_prompt_read_only(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            root = Path(d)
            work = root / "work"
            work.mkdir()
            ex = CodexExecutor(sandbox="read-only", clone=False, skip_git_repo_check=True, timeout_s=300,
                               log_dir=str(root / "logs"))
            if ex.preflight():
                self.skipTest("codex is not ready: " + "; ".join(ex.preflight()))
            req = RunRequest(key="local/smoke#1", repo="local/smoke", number=1, title="smoke", attempt=1,
                             brief="Reply with exactly one word: pong. Do not run any command.", workdir=str(work),
                             clone_url="", default_branch="master", base_sha="0" * 40, project=0, owner="local")
            t0 = time.monotonic()
            r = ex.run(req)
            summary = {"elapsed_s": round(time.monotonic() - t0, 1), "ok": r.ok, "exit_code": r.exit_code,
                       "timed_out": r.timed_out, "output": r.output[-300:], "error": r.error,
                       "details": {k: v for k, v in r.details.items() if k not in ("brief_log", "output_log", "command")},
                       "command": r.details.get("command")}
            print("\nLIVE CODEX SMOKE RESULT " + json.dumps(summary, default=str))
            out = os.environ.get("DARKFACTORY_LIVE_OUT")
            if out:
                Path(out).write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
            unavailable = r.details.get("unavailable")
            if unavailable:
                self.skipTest("codex is unavailable: " + json.dumps(unavailable))
            self.assertTrue(r.ok, summary)
            self.assertIn("pong", r.output.lower())


if __name__ == "__main__":
    unittest.main()
