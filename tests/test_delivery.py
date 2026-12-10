"""Tests for delivery by the executor, outside the sandbox (DarkFactory#19).

Offline. A fake Codex executable (tests/fixtures/orchestrate/stub_codex.py, mode ``edit``) edits files and never touches git,
exactly as a Codex subagent does in the ``workspace-write`` sandbox whose ``.git`` is read-only; the executor then commits and
pushes to a local bare repository. No network, no GitHub, no real Codex CLI."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from darkfactory import delivery as dlv
from darkfactory import orchestrate as orch
from darkfactory import scenario as scen
from darkfactory.codex_executor import CodexExecutor
from darkfactory.executor import ClaudeExecutor, RunResult
from tests.test_executor import GIT_ENV, git, make_remote, request
from tests.test_orchestrate import A, B, Harness, split
from tests.test_scenario import AuthorHarness, SDIR

FIXTURES = Path(__file__).parent / "fixtures" / "orchestrate"
STUB = [sys.executable, str(FIXTURES / "stub_codex.py")]
CO = "Codex <noreply@openai.com>"


class PathRules(unittest.TestCase):
    def test_matching_files_directories_and_globs(self):
        self.assertTrue(dlv.matches("docs/a.md", ["docs/**"]))
        self.assertTrue(dlv.matches("docs/deep/a.md", ["docs/**"]))
        self.assertTrue(dlv.matches("docs/a.md", ["docs/"]))
        self.assertTrue(dlv.matches("docs/a.md", ["docs/a.md"]))
        self.assertTrue(dlv.matches("./docs\\a.md", ["docs/a.md"]))
        self.assertTrue(dlv.matches("tests/test_x.py", ["tests/test_*.py"]))
        self.assertFalse(dlv.matches("docs2/a.md", ["docs/**"]))
        self.assertFalse(dlv.matches("src/a.py", ["docs/**", "tests/**"]))
        self.assertFalse(dlv.matches("src/a.py", []))
        self.assertFalse(dlv.matches("docs/a.md.bak", ["docs/a.md"]))

    def test_an_existing_directory_without_a_glob_covers_what_is_under_it(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            (Path(d) / "docs").mkdir()
            self.assertTrue(dlv.matches("docs/a.md", ["docs"], d))
            self.assertFalse(dlv.matches("docs2/a.md", ["docs"], d))
            self.assertFalse(dlv.matches("docs/a.md", ["docs"]))      # unknown to the matcher without the clone

    def test_agent_state_and_secret_looking_names_never_pass(self):
        for path in (".git/config", "sub/.git/hooks/x", ".codex/config.toml", ".codex/auth.json", ".agents/skills/x.md",
                     "a/.codex/b", ".env", "app/.env", ".env.production", "certs/server.pem", "id_rsa", "id_ed25519.pub",
                     "keys/anything.txt", "x/keys/y.txt", ".ssh/known_hosts", "auth.json", "credentials.json", ".netrc",
                     "infra/prod.tfvars", "my.secret", "secrets.yml", "store.jks"):
            self.assertIsNotNone(dlv.forbidden_reason(path), path)
        for path in ("darkfactory/tokens.py", "docs/keys.md", "src/Keyboard.java", ".env.example", "docs/secrets-policy.md",
                     "tests/test_credentials_check.py", ".github/workflows/x.yml", "mykeys.txt"):
            self.assertIsNone(dlv.forbidden_reason(path), path)

    def test_classify_names_each_file_and_gives_the_read_only_path_precedence(self):
        bad = dlv.classify(["src/a.py", "docs/b.md", "factory/scenarios/X-1/scenario.md", ".codex/x"],
                           allowed=["src/**", "factory/**"], read_only=["factory/scenarios/**"])
        self.assertEqual({b["file"]: b["why"] for b in bad},
                         {"docs/b.md": "outside the allowed paths",
                          "factory/scenarios/X-1/scenario.md": "inside a read-only path",
                          ".codex/x": "inside `.codex`, which is never committed"})

    def test_commit_text_ends_with_the_co_author_line_once(self):
        self.assertEqual(dlv.commit_text("Subject", CO), f"Subject\n\nCo-Authored-By: {CO}\n")
        self.assertEqual(dlv.commit_text(f"Subject\n\nCo-Authored-By: {CO}", CO), f"Subject\n\nCo-Authored-By: {CO}\n")
        self.assertEqual(dlv.commit_text("Subject", ""), "Subject\n")


class ExecutorDeliveryBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.url = make_remote(self.root)
        self.out = self.root / "stub-out.json"

    def req(self, files, **kw):
        env = {"STUB_OUT": str(self.out), "STUB_MODE": "edit", "STUB_FILES": json.dumps(files),
               **({} if kw.pop("no_identity", False) else GIT_ENV), **kw.pop("env", {})}
        base = dict(allowed_paths=["notes/**"], read_only_paths=["factory/scenarios/**"], commit_message="Add notes (X#1)",
                    co_author=CO, brief="CLAUDE BRIEF", executor_brief="CODEX BRIEF")
        base.update(kw)
        return request(self.root, self.url, env=env, **base)

    def executor(self, **kw):
        return CodexExecutor(STUB, sandbox="workspace-write", log_dir=str(self.root / "logs"), **kw)

    def remote_tip(self):
        return git(self.root / "remote.git", "rev-parse", "master")

    def stdin(self):
        return json.loads(self.out.read_text(encoding="utf-8"))["stdin"]


class CodexDeliversOutsideTheSandbox(ExecutorDeliveryBase):
    """Acceptance 1 and 4: edit an allowed file, never run git; the executor commits and pushes and returns the SHA."""

    def test_an_allowed_file_is_committed_pushed_verified_and_its_sha_returned(self):
        before = self.remote_tip()
        r = self.executor().run(self.req({"notes/a.txt": "alpha\n", "notes/sub/b.txt": "beta\n"}))
        self.assertTrue(r.ok, r)
        self.assertIsNone(r.error)
        d = r.details["delivery"]
        self.assertEqual(d["status"], "pushed")
        self.assertEqual(d["files"], ["notes/a.txt", "notes/sub/b.txt"])
        self.assertEqual(r.details["head_sha"], d["head_sha"])
        self.assertEqual(r.details["head_sha"], self.remote_tip())           # on the bare remote's default branch
        self.assertNotEqual(self.remote_tip(), before)
        self.assertEqual(d["base_sha"], before)
        bare = self.root / "remote.git"
        self.assertEqual(git(bare, "show", "-s", "--format=%B", "master").strip(), f"Add notes (X#1)\n\nCo-Authored-By: {CO}")
        self.assertEqual(git(bare, "diff", "--name-only", f"{before}..master").splitlines(), ["notes/a.txt", "notes/sub/b.txt"])
        self.assertEqual(git(bare, "show", "master:notes/a.txt"), "alpha")
        self.assertEqual(git(bare, "rev-list", "--count", f"{before}..master"), "1")
        self.assertEqual(r.details["delivery_by"], "executor")
        self.assertIsNone(r.clone_kept)                                      # clean and pushed: the clone is removed
        self.assertFalse((self.root / "work").exists())

    def test_the_subagent_is_briefed_with_the_executor_variant_and_the_stub_never_ran_git(self):
        self.executor().run(self.req({"notes/a.txt": "alpha\n"}))
        self.assertEqual(self.stdin(), "CODEX BRIEF")
        src = (FIXTURES / "stub_codex.py").read_text(encoding="utf-8")
        edit = src[src.index('if mode == "edit":'):src.index('if mode == "push":')]
        self.assertNotIn("git(", edit)
        self.assertNotIn("subprocess", edit)

    def test_a_deleted_tracked_file_is_delivered_too(self):
        r = self.executor().run(self.req({"README.md": None}, allowed_paths=["README.md"]))
        self.assertTrue(r.ok, r)
        self.assertEqual(r.details["delivery"]["files"], ["README.md"])
        self.assertEqual(git(self.root / "remote.git", "ls-tree", "--name-only", "master"), "")

    def test_a_missing_git_identity_falls_back_to_a_neutral_one(self):
        empty = self.root / "empty.gitconfig"
        empty.write_text("", encoding="utf-8")
        env = {"GIT_CONFIG_GLOBAL": str(empty), "HOME": str(self.root), "USERPROFILE": str(self.root)}
        if True:
            r = self.executor().run(self.req({"notes/a.txt": "alpha\n"}, env=env, no_identity=True))
        self.assertTrue(r.ok, r)
        self.assertEqual(git(self.root / "remote.git", "show", "-s", "--format=%an", "master"), "Dark Factory")

    def test_a_push_that_races_another_agent_is_rebased_and_retried_never_forced(self):
        r1 = self.req({"notes/a.txt": "alpha\n"})
        # another agent pushes to the same branch after the clone and before the executor delivers
        seed2 = self.root / "other"
        git(self.root, "clone", "-q", self.url, str(seed2))
        (seed2 / "OTHER.md").write_text("other\n", encoding="utf-8")
        git(seed2, "add", "-A")
        git(seed2, "commit", "-q", "-m", "other agent")
        other_pushed = []

        real_run = CodexExecutor.run

        def run_then_race(ex, req):
            real_pull = dlv._Git.run

            def racing(self_, args, **kw):
                if args[:2] == ["pull", "--rebase"] and not other_pushed:
                    other_pushed.append(git(seed2, "push", "-q", "origin", "HEAD:master") or True)
                return real_pull(self_, args, **kw)
            with mock.patch.object(dlv._Git, "run", racing):
                return real_run(ex, req)
        with mock.patch.object(CodexExecutor, "run", run_then_race):
            r = self.executor().run(r1)
        self.assertTrue(r.ok, r)
        bare = self.root / "remote.git"
        self.assertEqual(r.details["head_sha"], self.remote_tip())
        self.assertEqual(git(bare, "ls-tree", "--name-only", "master").splitlines(), ["OTHER.md", "README.md", "notes"])
        self.assertEqual(git(bare, "log", "--format=%s", "master").splitlines(), ["Add notes (X#1)", "other agent", "seed"])


class OutsideTheAllowedPathsIsRefused(ExecutorDeliveryBase):
    """Acceptance 2: nothing is committed, the result names the file, the clone is kept."""

    def check_refused(self, r, *named, work=None):
        before = self.before
        work = work or self.root / "work"
        self.assertFalse(r.ok)
        d = r.details["delivery"]
        self.assertEqual(d["status"], "refused")
        for name in named:
            self.assertIn(name, r.error)
            self.assertIn(name, d["reason"])
            self.assertIn(name, d["files"])
        self.assertNotIn("head_sha", r.details)
        self.assertEqual(self.remote_tip(), before)
        self.assertEqual(r.clone_kept, str(work))
        self.assertEqual(git(work, "diff", "--cached", "--name-only"), "")          # nothing was staged
        self.assertEqual(git(work, "rev-parse", "HEAD"), before)                    # nothing was committed

    def setUp(self):
        super().setUp()
        self.before = self.remote_tip()

    def test_a_file_outside_the_allowed_paths_refuses_the_whole_delivery(self):
        r = self.executor().run(self.req({"notes/a.txt": "ok\n", "src/evil.py": "x = 1\n"}))
        self.check_refused(r, "src/evil.py")
        self.assertNotIn("notes/a.txt", r.details["delivery"]["files"])             # the allowed file is not committed alone
        self.assertIn("outside the allowed paths", r.error)
        self.assertIn("notes/a.txt", git(self.root / "work", "status", "--porcelain", "-uall"))   # the work is still there

    def test_a_modified_existing_file_outside_the_allowed_paths_is_refused(self):
        r = self.executor().run(self.req({"README.md": "changed\n"}))
        self.check_refused(r, "README.md")

    def test_a_read_only_path_is_refused_even_when_an_allowed_glob_covers_it(self):
        r = self.executor().run(self.req({"factory/scenarios/X-1/scenario.md": "mine\n"}, allowed_paths=["factory/**"]))
        self.check_refused(r, "factory/scenarios/X-1/scenario.md")
        self.assertIn("read-only", r.error)

    def test_agent_state_and_secret_looking_files_are_refused_even_inside_the_allowed_paths(self):
        for path in (".codex/config.toml", ".agents/x.md", "notes/.env", "notes/server.pem", "notes/credentials.json"):
            with self.subTest(path):
                work = self.root / f"work-{abs(hash(path))}"
                r = self.executor().run(self.req({path: "made-up-value\n"}, allowed_paths=["**"], workdir=str(work)))
                self.check_refused(r, path, work=work)

    def test_no_allowed_paths_at_all_refuses_everything(self):
        r = self.executor().run(self.req({"notes/a.txt": "x\n"}, allowed_paths=[]))
        self.check_refused(r, "notes/a.txt")


class NothingToDeliver(ExecutorDeliveryBase):
    def test_no_change_makes_no_commit_and_is_still_ok(self):
        before = self.remote_tip()
        r = self.executor().run(self.req({}))
        self.assertTrue(r.ok, r)
        self.assertEqual(r.details["delivery"]["status"], "no-change")
        self.assertNotIn("head_sha", r.details)
        self.assertEqual(self.remote_tip(), before)
        self.assertEqual(git(self.root / "remote.git", "rev-list", "--count", "master"), "1")

    def test_a_failed_run_is_not_delivered(self):
        before = self.remote_tip()
        r = self.executor().run(self.req({"notes/a.txt": "x\n"}, env={"STUB_MODE": "exit1"}))
        self.assertFalse(r.ok)
        self.assertNotIn("delivery", r.details)
        self.assertEqual(self.remote_tip(), before)

    def test_without_a_commit_message_or_with_a_read_only_sandbox_nothing_changes(self):
        before = self.remote_tip()
        for n, (ex, kw) in enumerate(((self.executor(), {"commit_message": ""}), (CodexExecutor(STUB, sandbox="read-only"), {}),
                                      (self.executor(deliver=False), {}))):
            work = self.root / f"work{n}"
            r = ex.run(self.req({"notes/a.txt": "x\n"}, workdir=str(work), **kw))
            self.assertNotIn("delivery", r.details, n)
            self.assertEqual(self.stdin(), "CLAUDE BRIEF", n)       # the ordinary brief
            self.assertEqual(self.remote_tip(), before)
            self.assertEqual(r.clone_kept, str(work), n)            # uncommitted changes: kept, as before


class GitFailuresAreReportedNotForced(unittest.TestCase):
    """The delivery step called directly, with real git: a rebase conflict and an unreachable remote."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.url = make_remote(self.root)
        self.work = self.root / "work"
        git(self.root, "clone", "-q", self.url, str(self.work))

    def deliver(self, **kw):
        base = dict(workdir=str(self.work), branch="master", allowed_paths=["**"], read_only_paths=[], message="Change",
                    co_author=CO, env=dict(GIT_ENV))
        base.update(kw)
        return dlv.deliver(**base)

    def test_a_rebase_conflict_is_reported_not_forced_and_the_commit_stays_in_the_clone(self):
        other = self.root / "other"
        git(self.root, "clone", "-q", self.url, str(other))
        (other / "README.md").write_text("their version\n", encoding="utf-8")
        git(other, "commit", "-q", "-am", "theirs")
        git(other, "push", "-q", "origin", "HEAD:master")
        theirs = git(self.root / "remote.git", "rev-parse", "master")
        (self.work / "README.md").write_text("my version\n", encoding="utf-8")
        d = self.deliver()
        self.assertEqual(d.status, dlv.FAILED)
        self.assertIn("git pull --rebase origin master", d.reason)
        self.assertIn("nothing was pushed or forced", d.reason)
        self.assertEqual(git(self.root / "remote.git", "rev-parse", "master"), theirs)      # the remote is untouched
        self.assertEqual(git(self.work, "log", "-1", "--format=%s"), "Change")              # the commit is kept
        self.assertEqual(git(self.work, "status", "--porcelain"), "")                       # the rebase was aborted
        self.assertFalse((self.work / ".git" / "rebase-merge").exists())

    def test_a_rejected_push_is_retried_then_reported_without_force(self):
        (self.work / "a.txt").write_text("a\n", encoding="utf-8")
        calls = []
        real = dlv._Git.run

        def reject(self_, args, **kw):
            if args[0] == "push":
                calls.append(args)
                return subprocess.CompletedProcess(args, 1, "", "! [rejected] HEAD -> master (fetch first)")
            return real(self_, args, **kw)
        with mock.patch.object(dlv._Git, "run", reject):
            d = self.deliver()
        self.assertEqual(d.status, dlv.FAILED)
        self.assertEqual(len(calls), dlv.PUSH_TRIES)
        self.assertEqual(calls[0], ["push", "origin", "HEAD:master"])
        self.assertFalse([a for c in calls for a in c if "force" in a or a.startswith("+") or a == "-f"])
        self.assertIn("rejected", d.reason)

    def test_an_unverifiable_push_is_a_failure(self):
        (self.work / "a.txt").write_text("a\n", encoding="utf-8")
        real = dlv._Git.run

        def lying(self_, args, **kw):
            if args[0] == "ls-remote":
                return subprocess.CompletedProcess(args, 0, f"{'0' * 40}\trefs/heads/master\n", "")
            return real(self_, args, **kw)
        with mock.patch.object(dlv._Git, "run", lying):
            d = self.deliver()
        self.assertEqual(d.status, dlv.FAILED)
        self.assertIn("not verified", d.reason)

    def test_a_directory_that_is_not_a_repository_and_a_bad_branch_fail_cleanly(self):
        empty = self.root / "plain"
        empty.mkdir()
        self.assertEqual(self.deliver(workdir=str(empty)).status, dlv.FAILED)
        self.assertEqual(self.deliver(branch="--force").status, dlv.FAILED)
        self.assertEqual(self.deliver(branch="a..b").status, dlv.FAILED)


class BriefsTellTheSubagentWhatToDo(unittest.TestCase):
    """Acceptance 4: the Codex brief forbids git commit and git push and keeps gh; the Claude brief is unchanged."""

    def setUp(self):
        self.h = Harness()
        orch_ = self.h.orchestrator()
        snap = orch_._validated()
        orch_._remember(snap)
        queue = orch_._queue(snap)
        chosen, _ = orch_._plan_pass(snap, queue)
        self.cand = orch_._prepare(chosen[:1])[0]

    def test_the_executor_variant_forbids_git_writes_and_keeps_gh_and_checks(self):
        text = self.cand.executor_brief
        self.assertIn("Do NOT run `git add`, `git commit`, `git pull`, `git push`", text)
        self.assertIn("uncommitted", text)
        self.assertIn("use `gh` as usual", text)
        self.assertIn("Run\n  your local checks", text)
        self.assertIn("gh issue edit", text)
        self.assertIn("gh project item-list", text)
        self.assertIn("Co-Authored-By: Claude <noreply@anthropic.com>", text)          # the plan's co-author, named for the executor
        self.assertIn("Commits: none (the executor commits and pushes after you exit)", text)
        self.assertNotIn("Finish with `git status` clean", text)
        self.assertNotIn("Then `git pull --rebase", text)
        self.assertIn("`src/parser/**`: owned by this issue.", text)

    def test_the_claude_brief_is_the_old_text(self):
        text = self.cand.brief
        self.assertIn("- Commit with a clear message ending with the line `Co-Authored-By:", text)
        self.assertIn("- Then `git pull --rebase origin master` and `git push origin HEAD:master`. Never force-push.", text)
        self.assertIn("Finish with `git status` clean and `git log origin/master..HEAD` empty.", text)
        self.assertIn("If a push is rejected, leave the clone in place", text)
        self.assertNotIn("Do NOT run `git add`", text)
        self.assertIn("Commits: <full SHA> on GuicedEE/DarkFactory master, or none", text)

    def test_the_author_variant_leaves_the_scenario_comment_to_the_orchestrator(self):
        h = AuthorHarness()
        h.run(max_slices=1)
        req = h.authors_of(A)[0]
        self.assertIn("Commit only the paths above, with the message `Scenario for DarkFactory#101`", req.brief)
        text = req.executor_brief
        self.assertIn("Do NOT run `git add`, `git commit`, `git pull`, `git push`", text)
        self.assertIn("use `gh` as usual", text)
        self.assertIn("the orchestrator posts `Scenario: factory/scenarios/DarkFactory-101/ at <SHA> (base", text)
        self.assertIn("post the skip comment yourself", text)
        self.assertNotIn("Then `git pull --rebase", text)
        self.assertEqual(req.commit_message, "Scenario for DarkFactory#101")
        self.assertEqual(req.co_author, "Claude <noreply@anthropic.com>")

    def test_the_implementer_request_carries_the_commit_message_and_both_briefs(self):
        h = Harness()
        h.run(max_slices=1)
        req = h.executor.calls[0]
        self.assertEqual(req.commit_message, f"{req.title} ({scen.issue_repo(req.repo)}#{req.number})")
        self.assertEqual(req.co_author, "Claude <noreply@anthropic.com>".replace("Claude <noreply@anthropic.com>", h.plan.co_author))
        self.assertIn("Do NOT run `git add`", req.executor_brief)
        self.assertNotIn("Do NOT run `git add`", req.brief)


class ClaudeExecutorIsUnchanged(unittest.TestCase):
    def test_a_claude_run_ignores_the_delivery_fields_and_never_delivers(self):
        from tests.test_executor import STUB as CLAUDE_STUB
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            root = Path(d)
            url = make_remote(root)
            out = root / "out.json"
            ex = ClaudeExecutor([sys.executable, CLAUDE_STUB])
            req = request(root, url, env={"STUB_OUT": str(out), "STUB_MODE": "ok", **GIT_ENV}, commit_message="Should not be used",
                          co_author=CO, executor_brief="CODEX BRIEF")
            with mock.patch.dict(os.environ, {"STUB_OUT": str(out), "STUB_MODE": "ok", **GIT_ENV}), \
                    mock.patch.object(dlv, "deliver", side_effect=AssertionError("the Claude executor must not deliver")):
                r = ex.run(req)
            self.assertNotIn("delivery", r.details)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["stdin"], "BRIEF TEXT")


# ------------------------------------------------------------------------------------ the orchestrator

class OrchestratorWithRealDelivery(unittest.TestCase):
    """The orchestrator with a real CodexExecutor (stub binary, workspace-write) against local bare remotes."""

    def setUp(self):
        from tests.test_repair import Remote
        self.root = Path(tempfile.mkdtemp(prefix="df-deliver-"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.remotes = {"GuicedEE/DarkFactory": Remote(self.root, "darkfactory"), "GuicedEE/Services": Remote(self.root, "services")}
        patcher = mock.patch.dict(os.environ, {**GIT_ENV, "STUB_OUT": str(self.root / "stub.json"), "STUB_MODE": "edit"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.executor = CodexExecutor(STUB, sandbox="workspace-write", log_dir=str(self.root / "logs"))

    def codex(self, files):
        """A scripted behaviour that runs the real Codex executor with the stub editing ``files``."""
        def run(req, ex):
            with mock.patch.dict(os.environ, {"STUB_FILES": json.dumps(files)}):
                return self.executor.run(req)
        return run

    def harness(self, author=None, implementer=None, keys=(A, B), **kw):
        remotes = self.remotes

        def edit(d):
            for r in remotes:
                d["repos"][r]["clone_url"] = remotes[r].url
            d["clone_root"] = str(self.root / "clones")
        script = {k: implementer for k in (A, B) if implementer}
        h = AuthorHarness(strip=keys, edit=edit, author_script={k: author for k in (A, B)} if author else None, script=script or None, **kw)
        return h

    def run_h(self, h, **kw):
        return h.run(git=orch.run_git, **kw)

    # -- the scenario author
    def test_the_orchestrator_posts_the_scenario_comment_when_the_executor_pushed_and_the_author_did_not(self):
        h = self.harness(author=self.codex({"{sdir}scenario.md": "# Scenario\n", "{sdir}fixtures/in.txt": "x\n"}))
        before = {r: x.tip() for r, x in self.remotes.items()}
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.authored, {A: "scenario", B: "scenario"}, report.held)
        for k, repo in ((A, "GuicedEE/DarkFactory"), (B, "GuicedEE/Services")):
            sdir = SDIR[k]
            tip = self.remotes[repo].tip()
            self.assertNotEqual(tip, before[repo])
            posted = [t for t in h.comments(k) if t.startswith("Scenario:")]
            self.assertEqual(len(posted), 1, posted)
            self.assertEqual(posted[0].splitlines()[0], f"Scenario: {sdir} at {tip} (base {before[repo]})")
            rec = scen.inspect_record(h.comments(k), *split(k))
            self.assertEqual((rec.kind, rec.sha, rec.problems), ("scenario", tip, []))
            self.assertIn(f"`{sdir}scenario.md`", posted[0])
            self.assertEqual(git(self.remotes[repo].url, "show", f"master:{sdir}scenario.md"), "# Scenario")
            self.assertEqual(h.events_named("scenario_comment_posted", k)[0]["sha"], tip)
            done = h.events_named("scenario_author_done", k)[0]
            self.assertEqual((done["outcome"], done["scenario_sha"]), ("scenario", tip))
            self.assertEqual(done["details"]["delivery"]["status"], "pushed")
            impl = h.implementers_of(k)
            self.assertEqual(len(impl), 1)
            self.assertEqual(impl[0].base_sha, tip)                  # the implementer starts from the scenario commit
        self.assertEqual(git(self.remotes["GuicedEE/DarkFactory"].url, "show", "-s", "--format=%s", "master"), "Scenario for DarkFactory#101")

    def test_an_author_comment_is_never_duplicated(self):
        def author_comments_itself(req, ex):
            r = self.codex({"{sdir}scenario.md": "# S\n"})(req, ex)
            sha = scen.delivered_sha(r)
            ex.ops.comment(req.repo, req.number, f"Scenario: {req.env[scen.SCENARIO_DIR_ENV]} at {sha} (base {req.base_sha})")
            return r
        h = self.harness(author=author_comments_itself)
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.authored[A], "scenario")
        self.assertEqual(len([t for t in h.comments(A) if t.startswith("Scenario:")]), 1)
        self.assertEqual(h.events_named("scenario_comment_posted"), [])

    def test_a_skip_is_still_recorded_by_the_author_and_nothing_is_committed(self):
        def author_skips(req, ex):
            r = self.codex({})(req, ex)
            ex.play_author("skip", req)
            return r
        h = self.harness(author=author_skips)
        before = {r: x.tip() for r, x in self.remotes.items()}
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.authored, {A: "skip", B: "skip"})
        self.assertEqual({r: x.tip() for r, x in self.remotes.items()}, before)
        self.assertFalse([t for t in h.comments(A) if t.startswith("Scenario: factory")])
        self.assertEqual(h.events_named("scenario_comment_posted"), [])

    def test_no_file_changes_and_no_skip_comment_stays_failed(self):
        h = self.harness(author=self.codex({}))
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.authored, {A: "failed", B: "failed"})
        self.assertIn("left neither a `Scenario:` comment nor a skip comment", report.held[A][0])
        self.assertEqual(h.implementers_of(A), [])
        self.assertEqual(h.status(A), "Ready")
        self.assertEqual(h.events_named("scenario_comment_posted"), [])

    def test_a_file_outside_the_scenario_directory_holds_the_issue_with_the_file_named_and_keeps_the_clone(self):
        h = self.harness(author=self.codex({"{sdir}scenario.md": "# S\n", "src/impl.py": "print('no')\n"}))
        before = {r: x.tip() for r, x in self.remotes.items()}
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.authored[A], "failed")
        self.assertEqual({r: x.tip() for r, x in self.remotes.items()}, before)
        self.assertIn("src/impl.py", report.held[A][0])
        self.assertIn("outside the allowed paths", report.held[A][0])
        stopped = [t for t in h.comments(A) if "## Scenario author stopped on" in t]
        self.assertEqual(len(stopped), 1)
        self.assertIn("src/impl.py", stopped[0])
        self.assertIn("The clone was kept at", stopped[0])
        done = h.events_named("scenario_author_done", A)[0]
        self.assertTrue(Path(done["clone_kept"]).is_dir())
        self.assertEqual(h.implementers_of(A), [])
        self.assertEqual(h.status(A), "Ready")
        self.assertEqual(h.events_named("scenario_comment_posted"), [])

    # -- the implementer
    def implementer_harness(self, files):
        def implementer(req, ex):
            r = self.codex(files)(req, ex)
            ex.ops.comment(req.repo, req.number, "## Evidence\n\nEdited the files.")
            ex.ops.set_status(req.repo, req.number, "In Review")       # the subagent reports before the executor delivers
            return r
        return self.harness(implementer=implementer, keys=())

    def test_an_implementer_delivery_is_pushed_and_recorded_on_the_issue(self):
        h = self.implementer_harness({"src/parser/new.py": "x = 1\n"})
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.outcomes[A].outcome, "review", report.outcomes[A])
        tip = self.remotes["GuicedEE/DarkFactory"].tip()
        self.assertEqual(git(self.remotes["GuicedEE/DarkFactory"].url, "show", "master:src/parser/new.py"), "x = 1")
        delivery = [t for t in h.comments(A) if "dark-factory:delivery" in t]
        self.assertEqual(len(delivery), 1)
        self.assertIn(f"sha={tip}", delivery[0])
        self.assertIn("`src/parser/new.py`", delivery[0])
        self.assertEqual(h.status(A), "In Review")
        finished = [e for e in h.events if e["event"] == "executor_finished" and e["issue"] == A][0]
        self.assertEqual(finished["details"]["head_sha"], tip)
        self.assertEqual(git(self.remotes["GuicedEE/DarkFactory"].url, "show", "-s", "--format=%s", "master"),
                         f"{h.implementers_of(A)[0].title} (DarkFactory#101)")

    def test_an_implementer_edit_inside_a_read_only_path_blocks_the_issue_even_though_it_said_in_review(self):
        h = self.implementer_harness({"factory/scenarios/DarkFactory-101/scenario.md": "tampered\n"})
        before = self.remotes["GuicedEE/DarkFactory"].tip()
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.outcomes[A].outcome, "failed")
        self.assertIn("factory/scenarios/DarkFactory-101/scenario.md", report.outcomes[A].detail)
        self.assertEqual(h.status(A), "Blocked")
        self.assertEqual(self.remotes["GuicedEE/DarkFactory"].tip(), before)
        blocked = [t for t in h.comments(A) if "## Blocked on #" in t]
        self.assertEqual(len(blocked), 1)
        self.assertIn("inside a read-only path", blocked[0])
        self.assertIn("The clone was kept at", blocked[0])
        self.assertFalse([t for t in h.comments(A) if "dark-factory:delivery" in t])

    def test_an_implementer_edit_outside_its_allowed_paths_is_blocked_with_the_file_named(self):
        h = self.implementer_harness({"docs/other.md": "x\n"})
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.outcomes[A].outcome, "failed")
        self.assertIn("docs/other.md", report.outcomes[A].detail)
        self.assertEqual(h.status(A), "Blocked")

    def test_an_implementer_that_changes_nothing_fabricates_no_commit_and_behaves_as_before(self):
        h = self.implementer_harness({})
        before = self.remotes["GuicedEE/DarkFactory"].tip()
        report = self.run_h(h, max_slices=1)
        self.assertEqual(report.outcomes[A].outcome, "review")
        self.assertEqual(self.remotes["GuicedEE/DarkFactory"].tip(), before)
        self.assertFalse([t for t in h.comments(A) if "dark-factory:delivery" in t])


if __name__ == "__main__":
    unittest.main()
