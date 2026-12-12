"""Executors: run one factory subagent for one issue.

An :class:`Executor` takes a :class:`RunRequest` (the brief plus where and how to run it) and returns a
:class:`RunResult`. It is the only way the orchestrator starts work, and the interface is deliberately narrow:
there is no method to open a pull request, push, or change the board. The subagent does that itself under its
brief (push to the default branch, tick the acceptance boxes, post the evidence, move the status).

Implementations
---------------
* :class:`ClaudeExecutor`: a headless ``claude`` CLI run in print mode, in an isolated clone, with a narrow
  explicit permission allow-list. It never passes ``--dangerously-skip-permissions`` or any permission-bypass mode;
  see :func:`permission_rules` and docs/orchestrate.md for the exact flags and why.
* :class:`~darkfactory.codex_executor.CodexExecutor`: a headless ``codex exec`` run (DarkFactory#12) with an explicit
  sandbox mode and never the flag that skips approvals and the sandbox; imported lazily from this module.
* :class:`~darkfactory.freehand_executor.FreehandExecutor`: an optional headless ``freehand -p`` run (DarkFactory#22) for the
  implementer role only. Freehand has no sandbox, so it only runs on an ephemeral GitHub-hosted Linux runner, pinned, with a
  minimal environment, and the trusted delivery step commits what it left in the tree.
* :class:`CommandExecutor`: any command line, with the brief on stdin and in environment variables. For scripted
  agents and for exercising the orchestrator with real processes.
* :class:`FakeExecutor`: a scriptable stand-in that moves the board the way a subagent would (In Review,
  Blocked, silent failure, crash). Tests use it with ``MemoryOps``.

Python 3.11+, standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Callable, Protocol


@dataclass
class RunRequest:
    """Everything an executor needs to run one subagent. ``brief`` is the complete prompt."""
    key: str                      # "owner/repo#n"
    repo: str
    number: int
    title: str
    attempt: int
    brief: str
    workdir: str                  # the isolated clone the subagent works in
    clone_url: str
    default_branch: str
    base_sha: str
    project: int
    owner: str                    # organisation that owns the project
    allowed_paths: list[str] = field(default_factory=list)
    read_only_paths: list[str] = field(default_factory=list)   # e.g. factory/scenarios/**; never writable
    env: dict[str, str] = field(default_factory=dict)
    route: object | None = None   # the routing decision (darkfactory.router.Route) when --routing is in force; else None
    # Delivery by the executor (DarkFactory#19, darkfactory/delivery.py). A subagent that cannot write .git (the Codex
    # workspace-write sandbox) is briefed with ``executor_brief`` instead of ``brief``: it edits files and never runs git
    # commit or git push, and the executor commits the allowed files with ``commit_message`` and ``co_author`` after it exits.
    # The Claude executor ignores all three: its subagent commits and pushes itself from ``brief``.
    executor_brief: str = ""
    commit_message: str = ""
    co_author: str = ""
    # DarkFactory#22: the variant for a subagent that has no GitHub access at all (Freehand: no gh, no git credentials, no
    # board). It edits files and runs local checks only; the executor delivers the files and the orchestrator posts the
    # evidence and sets In Review. An executor that needs it and finds it empty refuses to run.
    edit_only_brief: str = ""


@dataclass
class RunResult:
    ok: bool                      # the process ran to completion and exited 0 (the board decides the outcome)
    exit_code: int | None = None
    timed_out: bool = False
    output: str = ""              # tail of the subagent's final output, for the log and the Blocked comment
    error: str | None = None      # the executor could not run it (missing CLI, clone failure, ...)
    elapsed_s: float = 0.0
    details: dict = field(default_factory=dict)    # cost, turns, permission denials, log paths, ...
    clone_kept: str | None = None                  # clone left on disk for inspection, with the reason in details

    def to_dict(self) -> dict:
        return asdict(self)


class Executor(Protocol):
    def preflight(self) -> list[str]:
        """Problems that make every run impossible (missing CLI, unsupported flags). Empty when ready."""
        ...

    def run(self, request: RunRequest) -> RunResult: ...


class ExecutorError(RuntimeError):
    pass


# ----------------------------------------------------------------------------------------------- helpers

def tail(text: str, limit: int = 4000) -> str:
    return text if len(text) <= limit else "..." + text[-limit:]


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _rmtree(path: str) -> None:
    def onerror(func, p, _exc):   # git object files are read-only on Windows
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onerror)
    else:
        shutil.rmtree(path, onerror=onerror)


class _Procs:
    """Child processes of one executor, so they can all be stopped when the orchestrator is interrupted."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live: set[subprocess.Popen] = set()

    def run(self, argv: list[str], *, cwd: str | None, env: dict[str, str] | None, stdin: str | None,
            timeout: float | None) -> tuple[int | None, str, str, bool]:
        """Run to completion. Returns (exit code, stdout, stderr, timed_out)."""
        kwargs: dict = {}
        if os.name != "nt":
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **kwargs)
        with self._lock:
            self._live.add(proc)
        try:
            try:
                out, err = proc.communicate(stdin, timeout=timeout)
                return proc.returncode, out, err, False
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                out, err = proc.communicate()
                return None, out or "", err or "", True
        finally:
            with self._lock:
                self._live.discard(proc)

    def abort(self) -> None:
        with self._lock:
            live = list(self._live)
        for p in live:
            _kill_tree(p)


def _git(args: list[str], cwd: str | None = None) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise ExecutorError(f"git {' '.join(args[:3])} failed: {r.stderr.strip()[:300]}")
    return r.stdout


def prepare_clone(req: RunRequest) -> None:
    """Create the isolated clone the brief names. A read-only operation on the remote."""
    if os.path.exists(req.workdir):
        raise ExecutorError(f"{req.workdir} already exists; refusing to reuse a clone")
    os.makedirs(os.path.dirname(req.workdir) or ".", exist_ok=True)
    _git(["clone", "--quiet", req.clone_url, req.workdir])


def finish_clone(req: RunRequest, run_ok: bool, keep: bool) -> tuple[str | None, str]:
    """Remove the clone when the run ended cleanly and nothing is unpushed; otherwise keep it.

    Returns (kept path or None, reason)."""
    if not os.path.isdir(req.workdir):
        return None, "no clone"
    if keep:
        return req.workdir, "kept by --keep-clones"
    if not run_ok:
        return req.workdir, "the run did not finish cleanly"
    try:
        dirty = _git(["status", "--porcelain"], req.workdir).strip()
        unpushed = _git(["log", f"origin/{req.default_branch}..HEAD", "--oneline"], req.workdir).strip()
    except ExecutorError as exc:
        return req.workdir, f"could not inspect the clone ({exc})"
    if dirty:
        return req.workdir, "uncommitted changes in the clone"
    if unpushed:
        return req.workdir, "commits not on origin (unpushed)"
    _rmtree(req.workdir)
    return None, "removed"


def _log_stem(req: RunRequest) -> str:
    stem = f"{req.repo.replace('/', '-')}-{req.number}-a{req.attempt}"
    repair = req.env.get("DARKFACTORY_REPAIR_ATTEMPT")
    return f"{stem}-r{repair}" if repair else stem


def _write_log(log_dir: str | None, req: RunRequest, name: str, text: str) -> str | None:
    if not log_dir:
        return None
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, f"{_log_stem(req)}.{name}")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


# ------------------------------------------------------------------------------------------- permissions

CLAUDE_TOOLS = ("Bash", "Read", "Edit", "Write", "Glob", "Grep")   # the only built-in tools the subagent gets

_GIT_ALLOW = (
    "git status", "git diff", "git log", "git show", "git rev-parse", "git ls-files", "git remote get-url",
    "git fetch origin", "git add", "git commit", "git pull --rebase origin", "git push origin HEAD:*",
)
_GIT_DENY = (
    "git push *--force*", "git push * -f", "git push * -f *", "git push *--delete*", "git push *+*",
    "git push *--tags*", "git push *refs/tags*", "git push *--mirror*", "git push --force*", "git push -f*",
    "git tag", "git reset", "git rebase", "git filter-repo", "git filter-branch", "git clean", "git config",
    "git remote add", "git remote set-url", "git branch -D", "git branch -d", "git update-ref",
)
_GH_ALLOW = (
    "gh issue view", "gh issue comment", "gh issue edit", "gh project view", "gh project field-list",
    "gh project item-list", "gh project item-edit",
)
_GH_DENY = (
    "gh pr", "gh release", "gh repo", "gh api", "gh secret", "gh variable", "gh workflow", "gh run", "gh auth",
    "gh issue close", "gh issue delete", "gh issue transfer", "gh issue lock", "gh label", "gh ruleset",
    "gh extension", "gh alias", "gh gist", "gh codespace", "gh project delete", "gh project create",
    "gh project close", "gh project edit", "gh project field-create", "gh project field-delete",
    "gh project item-delete", "gh project item-create", "gh project item-add", "gh project item-archive",
)
_PYTHON_ALLOW = (
    "python -m unittest", "python -m compileall", "python -m py_compile", "python --version",
    "python3 -m unittest", "python3 -m compileall", "python3 -m py_compile", "python3 --version",
)
_MAVEN_ALLOW = (
    "mvn -v", "mvn --version", "mvn test", "mvn verify", "mvn package", "mvn clean", "mvn -o -B -ntp verify",
    "mvn -B -ntp verify", "mvn -o -B -ntp test", "./mvnw -v", "./mvnw test", "./mvnw verify", "./mvnw package",
    "./mvnw clean", "./mvnw -o -B -ntp verify", "./mvnw -B -ntp verify",
)
_MAVEN_DENY = ("mvn *deploy*", "mvn *release*", "mvn *publish*", "./mvnw *deploy*", "./mvnw *release*",
               "./mvnw *publish*")
_ALWAYS_DENY = (
    "Read(**/keys/**)", "Read(**/.env)", "Read(**/.env.*)", "Read(~/.ssh/**)", "Read(~/.aws/**)",
    "Read(~/.config/gh/**)", "Edit(**/keys/**)", "Edit(.git/**)", "Edit(**/.git/**)", "Edit(~/**)",
)
TOOL_PROFILES = {"git": 1, "gh": 1, "python": 1, "maven": 1}
DEFAULT_PROFILES = ("git", "gh", "python")

_BLANKET = {"", "*", "Bash", "Bash(*)", "Bash(:*)", "Bash(**)", "Edit", "Write", "Edit(*)", "Edit(**)", "Write(*)",
            "PowerShell", "PowerShell(*)", "Read(*)"}
# Claude flags and modes, then the Codex ones (DarkFactory#12): the bypass flag and its alias, the full-access sandbox
# and --full-auto, which means approval on-failure (a failed sandboxed command may be offered an unsandboxed retry).
BYPASS_ARGS = ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "bypassPermissions",
               "--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust", "--yolo",
               "danger-full-access", "--full-auto")
# Never handed to a subagent: the hosted worker's Codex key is an Actions-only secret (docs/routing.md, Secrets).
WITHHELD_ENV = ("CODEX_API_KEY", "CODEX_ACCESS_TOKEN")


def subagent_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment of a subagent: the operator's, plus the request's, without the withheld secrets."""
    env = {**os.environ, **(extra or {})}
    for name in WITHHELD_ENV:
        env.pop(name, None)
    return env


def _bash(prefixes: tuple[str, ...]) -> list[str]:
    # ":*" is the prefix form; a rule that already contains a wildcard is used as written.
    return [f"Bash({p})" if "*" in p else f"Bash({p}:*)" for p in prefixes]


def permission_rules(profiles: tuple[str, ...] = DEFAULT_PROFILES, allowed_paths: list[str] = (),
                     read_only_paths: list[str] = (), extra_allow: list[str] = ()) -> tuple[list[str], list[str]]:
    """The (allow, deny) rule lists for one run. Deny rules win over allow rules in Claude Code.

    Allow: reading and searching, editing only the brief's allowed paths, and the git, gh and test commands the
    delivery protocol needs. Everything else is denied because the run is non-interactive and nothing can approve it.
    """
    unknown = [p for p in profiles if p not in TOOL_PROFILES]
    if unknown:
        raise ExecutorError(f"unknown tool profile(s) {unknown}; available: {sorted(TOOL_PROFILES)}")
    allow = ["Read", "Glob", "Grep"]
    deny = list(_ALWAYS_DENY)
    for path in allowed_paths:
        allow.append(f"Edit({path})")
    for path in read_only_paths:
        deny += [f"Edit({path})"]
    if "git" in profiles:
        allow += _bash(_GIT_ALLOW)
        deny += _bash(_GIT_DENY)
    if "gh" in profiles:
        allow += _bash(_GH_ALLOW)
        deny += _bash(_GH_DENY)
    if "python" in profiles:
        allow += _bash(_PYTHON_ALLOW)
    if "maven" in profiles:
        allow += _bash(_MAVEN_ALLOW)
        deny += _bash(_MAVEN_DENY)
    for rule in extra_allow:
        if rule.strip() in _BLANKET or rule.strip().startswith("--"):
            raise ExecutorError(f"refusing blanket or flag-like allow rule {rule!r}; name the exact command prefix")
        allow.append(rule.strip())
    return allow, deny


def assert_no_bypass(argv: list[str]) -> None:
    """Fail loudly if an argument list would switch permission checks off."""
    for a in argv:
        for bad in BYPASS_ARGS:
            if bad in a:
                raise ExecutorError(f"refusing to launch with {bad!r}: permission checks must stay on")


# --------------------------------------------------------------------------------------- claude executor

REQUIRED_CLAUDE_FLAGS = ("--print", "--output-format", "--permission-mode", "--permission-prompts", "--allowedTools",
                         "--disallowedTools", "--tools", "--max-budget-usd", "--no-session-persistence",
                         "--strict-mcp-config")


class ClaudeExecutor:
    """Launch one headless ``claude`` per issue, in print mode, in an isolated clone.

    Command line (the brief goes in on stdin)::

        claude -p --output-format json --permission-mode dontAsk --permission-prompts none
               --no-session-persistence --strict-mcp-config --tools Bash,Read,Edit,Write,Glob,Grep
               --max-budget-usd <cap> [--model <m>]
               --allowedTools <explicit rules...> --disallowedTools <deny rules...>

    ``dontAsk`` auto-denies anything that is not on the allow-list and ``--permission-prompts none`` makes sure
    nothing waits for a person, so an unattended run cannot hang on a prompt and cannot do more than the list
    allows. No flag that disables permission checks is ever passed; :func:`assert_no_bypass` enforces it.
    """

    def __init__(self, claude_cmd: list[str] | str | None = None, *, profiles: tuple[str, ...] = DEFAULT_PROFILES,
                 extra_allow: list[str] = (), model: str | None = None, max_budget_usd: float = 5.0,
                 timeout_s: float = 90 * 60, keep_clones: bool = False, log_dir: str | None = None,
                 clone: bool = True, read_only: bool = False):
        if claude_cmd is None:
            found = os.environ.get("DARKFACTORY_CLAUDE") or shutil.which("claude")
            claude_cmd = [found] if found else []
        self.claude_cmd = [claude_cmd] if isinstance(claude_cmd, str) else list(claude_cmd)
        self.profiles, self.extra_allow = tuple(profiles), list(extra_allow)
        self.model, self.max_budget_usd, self.timeout_s = model, max_budget_usd, timeout_s
        self.keep_clones, self.log_dir, self.clone = keep_clones, log_dir, clone
        # read_only (a routed ``review-readonly`` profile): Read, Glob and Grep only. No Bash, no Edit, no Write.
        self.read_only = read_only
        self._procs = _Procs()
        permission_rules(self.profiles, extra_allow=self.extra_allow)   # validate eagerly

    def argv(self, req: RunRequest) -> list[str]:
        if self.read_only:
            allow, deny = permission_rules((), (), req.read_only_paths)
        else:
            allow, deny = permission_rules(self.profiles, req.allowed_paths, req.read_only_paths, self.extra_allow)
        tools = ("Read", "Glob", "Grep") if self.read_only else CLAUDE_TOOLS
        argv = [*self.claude_cmd, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
                "--permission-prompts", "none", "--no-session-persistence", "--strict-mcp-config",
                "--tools", ",".join(tools), "--max-budget-usd", f"{self.max_budget_usd:g}"]
        if self.model:
            argv += ["--model", self.model]
        argv += ["--allowedTools", *allow, "--disallowedTools", *deny]
        assert_no_bypass(argv)
        return argv

    def preflight(self) -> list[str]:
        if not self.claude_cmd:
            return ["the claude CLI was not found; put it on PATH, set DARKFACTORY_CLAUDE or pass --claude"]
        try:
            r = subprocess.run([*self.claude_cmd, "--help"], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [f"cannot run {' '.join(self.claude_cmd)} --help: {exc}"]
        text = r.stdout + r.stderr
        problems = [f"this claude CLI does not support {f}" for f in REQUIRED_CLAUDE_FLAGS if f not in text]
        if "dontAsk" not in text:
            problems.append('this claude CLI has no "dontAsk" permission mode')
        return problems

    def run(self, req: RunRequest) -> RunResult:
        t0 = time.monotonic()
        details: dict = {}
        try:
            if self.clone:
                prepare_clone(req)
            argv = self.argv(req)
        except ExecutorError as exc:
            return RunResult(ok=False, error=str(exc), elapsed_s=time.monotonic() - t0)
        details["brief_log"] = _write_log(self.log_dir, req, "brief.md", req.brief)
        env = subagent_env(req.env)
        try:
            code, out, err, timed_out = self._procs.run(argv, cwd=req.workdir if self.clone else None, env=env,
                                                        stdin=req.brief, timeout=self.timeout_s)
        except OSError as exc:
            return RunResult(ok=False, error=f"could not start claude: {exc}", elapsed_s=time.monotonic() - t0,
                             clone_kept=req.workdir if os.path.isdir(req.workdir) else None)
        details["output_log"] = _write_log(self.log_dir, req, "out.json", out + ("\n--- stderr ---\n" + err if err else ""))
        final = out
        try:
            parsed = json.loads(out)
            if isinstance(parsed, dict):
                final = str(parsed.get("result", out))
                for k in ("is_error", "subtype", "num_turns", "duration_ms", "total_cost_usd", "session_id",
                          "permission_denials", "stop_reason"):
                    if k in parsed:
                        details[k] = parsed[k]
                reported_usage = parsed.get("usage")
                if isinstance(reported_usage, dict):
                    usage = {}
                    for key in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                                "cache_read_input_tokens"):
                        count = reported_usage.get(key)
                        if type(count) is int and count >= 0:
                            usage[key] = count
                    if usage:
                        details["usage"] = usage
        except ValueError:
            pass
        ok = code == 0 and not timed_out and not details.get("is_error", False)
        if not ok and not timed_out and "not logged in" in (final + "\n" + err).lower():
            # Seen for real (docs/orchestrate.md): nothing ran. A router reads this as the provider being unavailable
            # (reason not-logged-in), not as a failed attempt; without routing it is an ordinary failed run as before.
            details["unavailable"] = {"reason": "not-logged-in", "detail": tail(final or err, 300)}
        kept, why = (None, "no clone") if not self.clone else finish_clone(req, ok, self.keep_clones)
        if details.get("unavailable") and self.clone and kept:
            _rmtree(kept)
            kept, why = None, "removed (the run could not start, nothing ran in it)"
        details["clone"] = why
        return RunResult(ok=ok, exit_code=code, timed_out=timed_out, output=tail(final or err),
                         elapsed_s=time.monotonic() - t0, details=details, clone_kept=kept)

    def abort(self) -> None:
        self._procs.abort()


# ------------------------------------------------------------------------------------- command executor

class CommandExecutor:
    """Run any command for each issue. The brief is on stdin and in ``{brief_file}``.

    ``argv`` entries may use ``{key} {repo} {number} {attempt} {workdir} {brief_file} {base_sha} {branch}``. The
    environment carries ``DARKFACTORY_ISSUE``, ``DARKFACTORY_REPO``, ``DARKFACTORY_NUMBER``,
    ``DARKFACTORY_ATTEMPT``, ``DARKFACTORY_WORKDIR`` and ``DARKFACTORY_BRIEF``. With ``clone=True`` the isolated
    clone is created first and is the working directory.
    """

    def __init__(self, argv: list[str], *, timeout_s: float = 3600, clone: bool = False, keep_clones: bool = False,
                 log_dir: str | None = None):
        if not argv:
            raise ExecutorError("CommandExecutor needs a command")
        assert_no_bypass(argv)
        self.argv, self.timeout_s, self.clone = list(argv), timeout_s, clone
        self.keep_clones, self.log_dir = keep_clones, log_dir
        self._procs = _Procs()

    def preflight(self) -> list[str]:
        exe = self.argv[0]
        return [] if shutil.which(exe) or os.path.exists(exe) else [f"command not found: {exe}"]

    def run(self, req: RunRequest) -> RunResult:
        t0 = time.monotonic()
        try:
            if self.clone:
                prepare_clone(req)
            else:
                os.makedirs(req.workdir, exist_ok=True)
        except (ExecutorError, OSError) as exc:
            return RunResult(ok=False, error=str(exc), elapsed_s=time.monotonic() - t0)
        brief_file = _write_log(self.log_dir or os.path.join(req.workdir, os.pardir), req, "brief.md", req.brief)
        subst = {"key": req.key, "repo": req.repo, "number": req.number, "attempt": req.attempt,
                 "workdir": req.workdir, "brief_file": brief_file, "base_sha": req.base_sha, "branch": req.default_branch}
        argv = [re.sub(r"\{(\w+)\}", lambda m: str(subst.get(m.group(1), m.group(0))), a) for a in self.argv]
        env = {**os.environ, "DARKFACTORY_ISSUE": req.key, "DARKFACTORY_REPO": req.repo,
               "DARKFACTORY_NUMBER": str(req.number), "DARKFACTORY_ATTEMPT": str(req.attempt),
               "DARKFACTORY_WORKDIR": req.workdir, "DARKFACTORY_BRIEF": brief_file or "", **req.env}
        try:
            code, out, err, timed_out = self._procs.run(argv, cwd=req.workdir, env=env, stdin=req.brief,
                                                        timeout=self.timeout_s)
        except OSError as exc:
            return RunResult(ok=False, error=f"could not start {argv[0]}: {exc}", elapsed_s=time.monotonic() - t0)
        ok = code == 0 and not timed_out
        kept, why = (None, "no clone") if not self.clone else finish_clone(req, ok, self.keep_clones)
        return RunResult(ok=ok, exit_code=code, timed_out=timed_out, output=tail(out + (("\n" + err) if err else "")),
                         elapsed_s=time.monotonic() - t0, details={"clone": why}, clone_kept=kept)

    def abort(self) -> None:
        self._procs.abort()


# ----------------------------------------------------------------------------------------- fake executor

class SimulatedCrash(BaseException):
    """Raised by :class:`FakeExecutor` to model the orchestrator process dying mid-run (not an ``Exception``)."""


class FakeExecutor:
    """Scriptable executor for tests. It moves a board the way a subagent would, through ``ops``.

    ``script`` maps an issue key (or ``"owner/repo#n"``) to a behaviour, or to a list of behaviours used on
    successive attempts. A behaviour is one of:

    ``"review"``   set In Review and post an evidence comment (the default)
    ``"blocked"``  post a Blocked comment and set Blocked (a protected action, a failed check)
    ``"fail"``     exit non-zero and leave the status at In Progress
    ``"silent"``   exit 0 but leave the status at In Progress (the subagent forgot to report)
    ``"raise"``    the executor itself raises an ``Exception``
    ``"crash"``    raise :class:`SimulatedCrash`, which the orchestrator must not swallow
    a callable    ``f(request, executor) -> RunResult | None``

    ``rendezvous`` is a list of key groups that must be running at the same moment: each member waits for the rest
    (up to ``rendezvous_timeout`` seconds) and fails if they never overlap, which proves a slice ran in parallel.
    Every request is kept in ``calls`` and the order of starts and finishes in ``events``.
    """

    def __init__(self, ops, script: dict | None = None, default: str = "review", rendezvous: list[set[str]] = (),
                 rendezvous_timeout: float = 5.0, delay: float = 0.0, problems: list[str] = ()):
        self.ops, self.script, self.default, self.delay = ops, dict(script or {}), default, delay
        self.calls: list[RunRequest] = []
        self.events: list[tuple[str, str]] = []
        self.max_running = 0
        self.max_running_per_repo: dict[str, int] = {}
        self._problems = list(problems)
        self._running: dict[str, int] = {}
        self._total = 0
        self._lock = threading.Lock()
        self._barriers = [(set(g), threading.Barrier(len(g), timeout=rendezvous_timeout)) for g in rendezvous]

    def preflight(self) -> list[str]:
        return list(self._problems)

    def _behaviour(self, req: RunRequest):
        b = self.script.get(req.key, self.default)
        if isinstance(b, list):
            n = sum(1 for c in self.calls if c.key == req.key)
            b = b[min(n, len(b)) - 1]
        return b

    def run(self, req: RunRequest) -> RunResult:
        with self._lock:
            self.calls.append(req)
            self.events.append(("start", req.key))
            self._running[req.repo] = self._running.get(req.repo, 0) + 1
            self._total += 1
            self.max_running = max(self.max_running, self._total)
            self.max_running_per_repo[req.repo] = max(self.max_running_per_repo.get(req.repo, 0), self._running[req.repo])
        try:
            for group, barrier in self._barriers:
                if req.key in group:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        return RunResult(ok=False, exit_code=1, error=f"{req.key} never ran alongside {sorted(group - {req.key})}")
            if self.delay:
                time.sleep(self.delay)
            behaviour = self._behaviour(req)
            if callable(behaviour):
                return behaviour(req, self) or RunResult(ok=True, exit_code=0)
            return self._apply(behaviour, req)
        finally:
            with self._lock:
                self.events.append(("finish", req.key))
                self._running[req.repo] -= 1
                self._total -= 1

    def _apply(self, behaviour: str, req: RunRequest) -> RunResult:
        if behaviour == "review":
            self.ops.comment(req.repo, req.number, f"## Evidence for #{req.number}\n\nDelivered by the fake subagent.")
            self.ops.set_status(req.repo, req.number, "In Review")
            return RunResult(ok=True, exit_code=0, output="Status: In Review")
        if behaviour == "blocked":
            self.ops.comment(req.repo, req.number, f"## Blocked on #{req.number}\n\n**Attempted:** the release step\n"
                             "**Stopped by:** a protected action (publication)\n**Needed:** the maintainer")
            self.ops.set_status(req.repo, req.number, "Blocked")
            return RunResult(ok=True, exit_code=0, output="Status: Blocked")
        if behaviour == "fail":
            return RunResult(ok=False, exit_code=1, output="the subagent crashed")
        if behaviour == "silent":
            return RunResult(ok=True, exit_code=0, output="no report")
        if behaviour == "raise":
            raise ExecutorError("fake executor failure")
        if behaviour == "crash":
            raise SimulatedCrash(req.key)
        raise ValueError(f"unknown fake behaviour {behaviour!r}")


def __getattr__(name: str):
    """``from darkfactory.executor import CodexExecutor`` without a circular import (codex_executor imports this module)."""
    if name in ("CodexExecutor", "codex_argv"):
        from darkfactory import codex_executor
        return getattr(codex_executor, name)
    if name in ("FreehandExecutor", "freehand_argv"):
        from darkfactory import freehand_executor
        return getattr(freehand_executor, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
