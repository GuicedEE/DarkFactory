import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from darkfactory import executor as ex
from darkfactory.executor import (ClaudeExecutor, CommandExecutor, ExecutorError, FakeExecutor, RunRequest, RunResult,
                                  SimulatedCrash, assert_no_bypass, permission_rules)
from darkfactory.ops import MemoryOps

STUB = str(Path(__file__).parent / "fixtures" / "orchestrate" / "stub_claude.py")
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    if r.returncode:
        raise AssertionError(f"git {args} failed: {r.stderr}")
    return r.stdout.strip()


def make_remote(root: Path) -> str:
    """A local bare remote with one commit on master. No network."""
    bare, seed = root / "remote.git", root / "seed"
    git(root, "init", "--bare", "-b", "master", str(bare))
    git(root, "init", "-b", "master", str(seed))
    (seed / "README.md").write_text("seed\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "seed")
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "origin", "HEAD:master")
    return str(bare)


def request(root: Path, url: str, **kw) -> RunRequest:
    base = dict(key="local/smoke#1", repo="local/smoke", number=1, title="t", attempt=1, brief="BRIEF TEXT",
                workdir=str(root / "work"), clone_url=url, default_branch="master", base_sha="0" * 40, project=99,
                owner="GuicedEE", allowed_paths=["notes/hello.txt"], read_only_paths=["factory/scenarios/**"])
    base.update(kw)
    return RunRequest(**base)


class Permissions(unittest.TestCase):
    def test_allow_list_is_narrow_and_explicit(self):
        allow, deny = permission_rules(allowed_paths=["docs/x.md", "src/**"], read_only_paths=["factory/scenarios/**"])
        self.assertIn("Edit(docs/x.md)", allow)
        self.assertIn("Edit(src/**)", allow)
        self.assertIn("Bash(git push origin HEAD:*)", allow)
        self.assertIn("Bash(python -m unittest:*)", allow)
        self.assertIn("Bash(gh project item-edit:*)", allow)
        for blanket in ("Bash", "Bash(*)", "Edit", "Write", "*", "PowerShell"):
            self.assertNotIn(blanket, allow)
        self.assertFalse([r for r in allow if r.startswith("Bash(python") and "-m unittest" not in r and "compileall" not in r
                          and "py_compile" not in r and "--version" not in r])
        self.assertIn("Edit(factory/scenarios/**)", deny)
        for rule in ("Bash(gh pr:*)", "Bash(gh release:*)", "Bash(gh api:*)", "Bash(git tag:*)", "Bash(git reset:*)",
                     "Bash(git push *--force*)", "Bash(git push *--delete*)", "Bash(git push *refs/tags*)",
                     "Read(**/keys/**)", "Edit(.git/**)"):
            self.assertIn(rule, deny)

    def test_maven_profile_denies_deploy(self):
        allow, deny = permission_rules(("git", "maven"))
        self.assertIn("Bash(mvn verify:*)", allow)
        self.assertIn("Bash(mvn *deploy*)", deny)
        self.assertFalse(any("gh issue" in r for r in allow))

    def test_blanket_and_unknown_requests_are_refused(self):
        for rule in ("Bash", "Bash(*)", "Bash(:*)", "*", "Edit", "--dangerously-skip-permissions"):
            with self.assertRaises(ExecutorError):
                permission_rules(extra_allow=[rule])
        with self.assertRaises(ExecutorError):
            permission_rules(("git", "docker"))
        allow, _ = permission_rules(extra_allow=["Bash(npm test:*)"])
        self.assertIn("Bash(npm test:*)", allow)

    def test_bypass_is_never_allowed(self):
        for bad in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "bypassPermissions"):
            with self.assertRaises(ExecutorError):
                assert_no_bypass(["claude", bad])
        with self.assertRaises(ExecutorError):
            CommandExecutor(["claude", "--dangerously-skip-permissions"])


class ClaudeArgv(unittest.TestCase):
    def req(self):
        return request(Path(tempfile.gettempdir()), "u")

    def test_flags(self):
        argv = ClaudeExecutor(["claude"], model="sonnet", max_budget_usd=2.5).argv(self.req())
        joined = " ".join(argv)
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertIn("--permission-mode dontAsk", joined)
        self.assertIn("--permission-prompts none", joined)
        self.assertIn("--no-session-persistence", joined)
        self.assertIn("--strict-mcp-config", joined)
        self.assertIn("--tools Bash,Read,Edit,Write,Glob,Grep", joined)
        self.assertIn("--max-budget-usd 2.5", joined)
        self.assertIn("--model sonnet", joined)
        self.assertIn("--allowedTools Read Glob Grep Edit(notes/hello.txt)", joined)
        self.assertNotIn("skip-permissions", joined)
        self.assertNotIn("bypassPermissions", joined)
        self.assertNotIn("acceptEdits", joined)
        self.assertNotIn("BRIEF", joined)        # the brief goes in on stdin, never on the command line

    def test_a_bypass_flag_smuggled_in_the_command_is_refused_at_run_time(self):
        e = ClaudeExecutor(["claude", "--dangerously-skip-permissions"], clone=False)
        r = e.run(self.req())
        self.assertFalse(r.ok)
        self.assertIn("permission checks must stay on", r.error)

    def test_preflight(self):
        self.assertEqual(ClaudeExecutor([sys.executable, STUB]).preflight(), [])
        with mock.patch.dict(os.environ, {"STUB_HELP": "old"}):
            problems = ClaudeExecutor([sys.executable, STUB]).preflight()
        self.assertTrue(any("--permission-prompts" in p for p in problems))
        self.assertTrue(any("dontAsk" in p for p in problems))
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(ex.shutil, "which", lambda _: None):
            os.environ.pop("DARKFACTORY_CLAUDE", None)
            self.assertIn("not found", ClaudeExecutor().preflight()[0])


class ClaudeRun(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.url = make_remote(self.root)
        self.out = self.root / "stub-out.json"

    def tearDown(self):
        try:
            self._tmp.cleanup()
        except OSError:
            pass

    def run_stub(self, mode, **kw):
        e = ClaudeExecutor([sys.executable, STUB], log_dir=str(self.root / "logs"), **kw)
        with mock.patch.dict(os.environ, {"STUB_OUT": str(self.out), "STUB_MODE": mode, **GIT_ENV}):
            return e, e.run(request(self.root, self.url))

    def test_runs_in_an_isolated_clone_with_the_brief_on_stdin(self):
        e, res = self.run_stub("push")
        seen = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertTrue(res.ok, res)
        self.assertEqual(Path(seen["cwd"]).resolve(), (self.root / "work").resolve())
        self.assertEqual(seen["stdin"], "BRIEF TEXT")
        self.assertIn("dontAsk", seen["argv"])
        self.assertEqual(res.details["num_turns"], 3)
        self.assertEqual(res.output, "Status: In Review")
        self.assertTrue(Path(res.details["brief_log"]).exists())
        # the subagent pushed to the remote, so the clean, fully pushed clone is removed
        self.assertIsNone(res.clone_kept)
        self.assertFalse((self.root / "work").exists())
        self.assertEqual(git(self.root / "remote.git", "log", "master", "-1", "--format=%s"), "Add hello note")

    def test_clone_of_an_unchanged_run_is_removed(self):
        _, res = self.run_stub("ok")
        self.assertTrue(res.ok)
        self.assertFalse((self.root / "work").exists())

    def test_dirty_clone_is_kept(self):
        _, res = self.run_stub("dirty")
        self.assertEqual(Path(res.clone_kept).resolve(), (self.root / "work").resolve())
        self.assertIn("uncommitted", res.details["clone"])

    def test_unpushed_commit_keeps_the_clone(self):
        _, res = self.run_stub("unpushed")
        self.assertTrue(res.clone_kept)
        self.assertIn("unpushed", res.details["clone"])
        self.assertTrue((self.root / "work" / "notes" / "hello.txt").exists())

    def test_nonzero_exit_is_a_failed_run_and_keeps_the_clone(self):
        _, res = self.run_stub("exit1")
        self.assertFalse(res.ok)
        self.assertEqual(res.exit_code, 1)
        self.assertIn("boom", res.output)
        self.assertTrue(res.clone_kept)

    def test_timeout_kills_the_run(self):
        t0 = time.monotonic()
        _, res = self.run_stub("sleep", timeout_s=1.5)
        self.assertLess(time.monotonic() - t0, 30)
        self.assertTrue(res.timed_out)
        self.assertFalse(res.ok)

    def test_existing_clone_directory_is_never_reused(self):
        (self.root / "work").mkdir()
        _, res = self.run_stub("ok")
        self.assertFalse(res.ok)
        self.assertIn("already exists", res.error)

    def test_the_executor_itself_only_runs_git_clone_status_log_and_the_cli(self):
        started = []
        real = ex.subprocess.Popen

        def spy(argv, *a, **kw):
            started.append(list(argv))
            return real(argv, *a, **kw)
        real_run = ex.subprocess.run

        def spy_run(argv, *a, **kw):
            started.append(list(argv))
            return real_run(argv, *a, **kw)
        with mock.patch.object(ex.subprocess, "Popen", spy), mock.patch.object(ex.subprocess, "run", spy_run):
            self.run_stub("push")
        git_verbs = [a[1] for a in started if a[0] == "git"]
        self.assertEqual(sorted(set(git_verbs)), ["clone", "log", "status"])
        self.assertFalse([a for a in started if a[0] == "gh"])
        self.assertFalse([a for a in started if "push" in a and a[0] == "git"])


class ClaudeLogs(unittest.TestCase):
    def test_original_and_two_repairs_keep_their_briefs_and_outputs(self):
        stub = [sys.executable, "-c", "import json, sys; print(json.dumps({'result': sys.stdin.read()}))"]
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d)
            executor = ClaudeExecutor(stub, clone=False, log_dir=d)
            runs = [
                ("original", {}, "local-smoke-1-a37"),
                ("repair five", {"DARKFACTORY_REPAIR_ATTEMPT": "5"}, "local-smoke-1-a37-r5"),
                ("repair six", {"DARKFACTORY_REPAIR_ATTEMPT": "6"}, "local-smoke-1-a37-r6"),
            ]
            results = [
                executor.run(request(logs, "unused", attempt=37, brief=brief, env=env))
                for brief, env, _ in runs
            ]

            for (brief, _, stem), result in zip(runs, results):
                with self.subTest(stem=stem):
                    self.assertTrue(result.ok, result)
                    brief_log = logs / f"{stem}.brief.md"
                    output_log = logs / f"{stem}.out.json"
                    self.assertEqual(Path(result.details["brief_log"]), brief_log)
                    self.assertEqual(Path(result.details["output_log"]), output_log)
                    self.assertEqual(brief_log.read_text(encoding="utf-8"), brief)
                    self.assertEqual(json.loads(output_log.read_text(encoding="utf-8")), {"result": brief})


class ClaudeUsage(unittest.TestCase):
    def run_result(self, payload):
        stub = [sys.executable, "-c", "import sys; print(sys.argv[1])", json.dumps(payload)]
        res = ClaudeExecutor(stub, clone=False).run(request(Path("."), "unused"))
        self.assertTrue(res.ok, res)
        return res

    def test_records_reported_counts_including_zero(self):
        counts = {"input_tokens": 12, "output_tokens": 0,
                  "cache_creation_input_tokens": 4, "cache_read_input_tokens": 8}
        res = self.run_result({"usage": counts, "total_cost_usd": 0.01, "result": "done"})
        self.assertEqual(res.details["usage"], counts)
        self.assertEqual(res.details["total_cost_usd"], 0.01)
        self.assertEqual(res.output, "done")

    def test_keeps_only_valid_counts_from_partial_usage(self):
        res = self.run_result({"usage": {"input_tokens": 3, "output_tokens": True,
                                         "cache_read_input_tokens": "5", "unrelated": 42}})
        self.assertEqual(res.details["usage"], {"input_tokens": 3})

    def test_omits_usage_without_reported_counts(self):
        for payload in ({}, {"usage": None}, {"usage": []}, {"usage": {}},
                        {"usage": {"input_tokens": -1, "output_tokens": 1.5}}):
            with self.subTest(payload=payload):
                self.assertNotIn("usage", self.run_result(payload).details)


class CommandRun(unittest.TestCase):
    def test_placeholders_environment_and_stdin(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "o.json"
            code = ("import json,os,sys;"
                    "json.dump({'env': os.environ['DARKFACTORY_ISSUE'], 'attempt': os.environ['DARKFACTORY_ATTEMPT'],"
                    "'stdin': sys.stdin.read(), 'argv': sys.argv[1:], 'cwd': os.getcwd()}, open(sys.argv[1], 'w'))")
            e = CommandExecutor([sys.executable, "-c", code, str(out), "{key}", "{attempt}", "{workdir}"],
                                log_dir=str(Path(d) / "logs"))
            self.assertEqual(e.preflight(), [])
            res = e.run(request(Path(d), "unused", attempt=2))
            seen = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(res.ok)
            self.assertEqual(seen["env"], "local/smoke#1")
            self.assertEqual(seen["attempt"], "2")
            self.assertEqual(seen["stdin"], "BRIEF TEXT")
            self.assertEqual(seen["argv"][1:], ["local/smoke#1", "2", str(Path(d) / "work")])

    def test_failure_and_missing_command(self):
        with tempfile.TemporaryDirectory() as d:
            res = CommandExecutor([sys.executable, "-c", "import sys; print('bad'); sys.exit(4)"]).run(request(Path(d), "u"))
            self.assertFalse(res.ok)
            self.assertEqual(res.exit_code, 4)
            self.assertIn("bad", res.output)
            self.assertEqual(CommandExecutor(["definitely-not-a-command-xyz"]).preflight(), ["command not found: definitely-not-a-command-xyz"])
            res = CommandExecutor(["definitely-not-a-command-xyz"]).run(request(Path(d), "u", workdir=str(Path(d) / "w2")))
            self.assertIn("could not start", res.error)


class Fake(unittest.TestCase):
    def req(self, key="o/r#1"):
        repo, n = key.rsplit("#", 1)
        return request(Path("."), "u", key=key, repo=repo, number=int(n))

    def test_behaviours_move_the_board_like_a_subagent(self):
        ops = MemoryOps()
        f = FakeExecutor(ops, {"o/r#2": "blocked", "o/r#3": "fail", "o/r#4": "silent", "o/r#5": ["fail", "review"]})
        self.assertTrue(f.run(self.req("o/r#1")).ok)
        self.assertEqual(ops.statuses[("o/r", 1)], "In Review")
        self.assertIn("Evidence for #1", ops.comments("o/r", 1)[0])
        f.run(self.req("o/r#2"))
        self.assertEqual(ops.statuses[("o/r", 2)], "Blocked")
        self.assertFalse(f.run(self.req("o/r#3")).ok)
        self.assertNotIn(("o/r", 3), ops.statuses)
        self.assertTrue(f.run(self.req("o/r#4")).ok)
        self.assertFalse(f.run(self.req("o/r#5")).ok)       # first attempt fails
        self.assertTrue(f.run(self.req("o/r#5")).ok)        # second attempt succeeds
        self.assertEqual(ops.statuses[("o/r", 5)], "In Review")

    def test_raise_and_crash(self):
        f = FakeExecutor(MemoryOps(), {"o/r#1": "raise", "o/r#2": "crash"})
        with self.assertRaises(ExecutorError):
            f.run(self.req("o/r#1"))
        with self.assertRaises(SimulatedCrash):
            f.run(self.req("o/r#2"))
        self.assertNotIsInstance(SimulatedCrash("x"), Exception)

    def test_unknown_behaviour_and_rendezvous_timeout(self):
        with self.assertRaises(ValueError):
            FakeExecutor(MemoryOps(), {"o/r#1": "nonsense"}).run(self.req("o/r#1"))
        f = FakeExecutor(MemoryOps(), rendezvous=[{"o/r#1", "o/r#2"}], rendezvous_timeout=0.2)
        res = f.run(self.req("o/r#1"))
        self.assertFalse(res.ok)
        self.assertIn("never ran alongside", res.error)


@unittest.skipUnless(os.environ.get("DARKFACTORY_LIVE") == "1", "set DARKFACTORY_LIVE=1 to run the real-subagent smoke test")
class LiveSmoke(unittest.TestCase):
    """One real headless `claude` run, on a throw-away local git repository with a local bare remote.

    Nothing touches GitHub: the board is MemoryOps and the remote is a directory. Because the subagent cannot reach a
    board here, the wrapper below records In Review on the in-memory board when the subagent pushed its commit; that
    stands in for the `gh project item-edit` a real subagent runs, and is stated as such in the evidence.
    """

    def test_one_tiny_task_end_to_end(self):
        from dataclasses import replace
        from darkfactory.orchestrate import Orchestrator, Plan
        from darkfactory.snapshot import Item, Snapshot

        claude = os.environ.get("DARKFACTORY_CLAUDE") or ex.shutil.which("claude")
        if not claude:
            self.skipTest("no claude CLI (set DARKFACTORY_CLAUDE)")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            url = make_remote(root)
            body = ("<!-- dark-factory:S01 -->\n## Outcome\n\nA note exists.\n\n## Prerequisites\n\nNone. This issue can start "
                    "immediately.\n\n## Acceptance and evidence\n\n- [ ] notes/hello.txt exists on master.\n")
            item = Item("local/smoke", 1, "Add a hello note", status="Ready", labels=["dark-factory", "factory-tooling", "kind: implementation"],
                        priority="P1", workstream="Smoke", estimate=1, forecast_start="2026-12-14", forecast_finish="2026-12-14", body=body)
            snap = Snapshot("GuicedEE", 99, [item], "2026-12-10T12:00:00Z", True)
            ops = MemoryOps({("local/smoke", 1): "Ready"})
            ops.bodies[("local/smoke", 1)] = body

            def snapshot_fn():
                st = ops.statuses[("local/smoke", 1)]
                return Snapshot(snap.owner, snap.project, [replace(item, status=st)], snap.fetched_at, True)

            task = ("TASK: create the file `notes/hello.txt` whose entire content is the single line `hello from the dark factory`. "
                    "This is an offline rehearsal on a local repository: there is no GitHub issue and no board, so do not run gh.")
            rules = ("DELIVERY RULES\n- Commit with a clear message ending with the line `Co-Authored-By: Claude <noreply@anthropic.com>`.\n"
                     "- Then `git pull --rebase origin master` and `git push origin HEAD:master`. Never force-push. No pull request.\n"
                     "- Do not run gh. The orchestrator records the board status for this rehearsal.\n"
                     "- Never publish, release, tag, deploy, delete, or read secrets.")
            plan = Plan.from_dict({
                "clone_root": str(root / "clones"), "defaults": {"agents_md": "none", "skills": "none"},
                "repos": {"local/smoke": {"push_mode": "Direct push", "push_checked": "2026-12-10", "clone_url": url}},
                "issues": {"local/smoke#1": {"allowed_paths": ["notes/hello.txt"], "scenario": "skipped (rehearsal, no scenario)",
                                             "context": task, "read_first": "the TASK in CONTEXT below.", "delivery_rules": rules}}})

            class Smoke(ClaudeExecutor):
                def run(self, req):
                    res = super().run(req)
                    tip = git(root / "remote.git", "log", "master", "-1", "--format=%s")
                    if res.ok and tip == "Add hello note":
                        ops.set_status("local/smoke", 1, "In Review")
                    return res

            events = []
            claude_cmd = [claude]
            e = Smoke(claude_cmd, max_budget_usd=1.0, timeout_s=600, model=os.environ.get("DARKFACTORY_MODEL"),
                      log_dir=str(root / "logs"), keep_clones=True)
            t0 = time.monotonic()
            report = Orchestrator(99, "GuicedEE", ops, snapshot_fn, e, plan, on_event=events.append, log=print).run()
            elapsed = time.monotonic() - t0
            done = [ev for ev in events if ev["event"] == "executor_finished"][0]
            summary = {"elapsed_s": round(elapsed, 1), "outcome": {k: v.outcome for k, v in report.outcomes.items()},
                       "exit_code": report.exit_code, "details": done["details"],
                       "tip_subject": git(root / "remote.git", "log", "master", "-1", "--format=%s"),
                       "output_tail": done.get("output_tail"), "error": done.get("error"),
                       "file": subprocess.run(["git", "show", "master:notes/hello.txt"], cwd=root / "remote.git",
                                              capture_output=True, text=True).stdout.strip()}
            print("\nLIVE SMOKE RESULT " + json.dumps(summary, default=str))
            out = os.environ.get("DARKFACTORY_LIVE_OUT")
            if out:
                Path(out).write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
            if "Not logged in" in (summary["output_tail"] or ""):
                self.skipTest("the claude CLI is not authenticated on this machine (run `claude auth login`); "
                              "the orchestrator recorded the run as failed: " + json.dumps(summary, default=str))
            self.assertEqual(report.outcomes["local/smoke#1"].outcome, "review", summary)
            self.assertEqual(summary["file"], "hello from the dark factory")


if __name__ == "__main__":
    unittest.main()
