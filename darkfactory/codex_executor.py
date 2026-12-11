"""The Codex executor: one headless ``codex exec`` per run, behind the :class:`~darkfactory.executor.Executor` interface.

DarkFactory#12, docs/routing.md. The command line, with the brief on stdin (``-``)::

    [launcher...] codex exec --color never --ephemeral --json -s <read-only|workspace-write>
        -c approval_policy=never [-c sandbox_workspace_write.network_access=true]
        [-m <model>] [-c model_reasoning_effort=<effort>] [--skip-git-repo-check] -

* The sandbox mode is always explicit. ``danger-full-access`` does not exist here, and neither does
  ``--dangerously-bypass-approvals-and-sandbox`` (alias ``--yolo``) or ``--full-auto``: :func:`assert_codex_argv` refuses
  to launch if any of them, or any sandbox or approval override that this module did not write, is in the argument
  list, in the launcher prefix or in the extra arguments.
* ``network_access=true`` is added only when the permission profile says so, and only with ``workspace-write``.
* ``-m`` is added only when the policy names a model; otherwise the CLI's own default applies.
* ``launcher`` is a prefix such as ``["wsl", "-d", "Ubuntu", "--"]`` that runs the CLI inside WSL2. On native Windows the
  Codex sandbox cannot run shell commands non-interactively (see the evidence on DarkFactory#12), so delivery roles that
  run git, gh and builds need that, or another provider. The working directory is inherited, not passed with ``-C``.
* ``--json`` makes stdout a stream of JSON events (DarkFactory#21). The executor reads the token usage from the ``usage`` of
  the ``turn.completed`` events (:mod:`darkfactory.usage`) and keeps the text of the last ``agent_message`` as the run's
  ``output``, which is what the final report was before. Without usage in the stream the run has no token figures
  (``unavailable``); it is never recorded as zero.
* ``preflight`` runs ``codex --version``, ``codex login status`` and ``codex exec --help`` (no model call). No credential
  file is read and no credential is printed or passed on: ``CODEX_API_KEY`` is removed from the subagent's environment.

Result mapping follows :class:`~darkfactory.executor.ClaudeExecutor`: ``ok`` is "the process exited 0 and did not time
out"; the board decides the outcome. A start failure that happened before any tool call (a model the account cannot use,
no login) is recorded in ``details["unavailable"]`` so a router treats it as provider unavailability, not a spent attempt.

Delivery (DarkFactory#19): the ``workspace-write`` sandbox keeps ``.git`` read-only, so a Codex subagent cannot commit or push.
When the request carries a commit message (and the sandbox is ``workspace-write``) the subagent is briefed with
``request.executor_brief`` (edit files, run checks, never ``git commit`` or ``git push``) and, after it exits 0, a trusted step
outside the sandbox (:func:`darkfactory.delivery.deliver`) commits exactly the changed files that are inside the allowed paths,
rebases, pushes without force and verifies the commit on the remote. The outcome is ``details["delivery"]`` and, for a pushed
commit, ``details["head_sha"]``. A file outside the allowed paths, in a read-only path or with a secret-looking name makes the
result not ok, with the files named in ``error``, and the clone is kept. No file changes means no commit.

Python 3.11+, standard library only.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

from darkfactory import delivery as dlv
from darkfactory import usage as use
from darkfactory.executor import (ExecutorError, RunRequest, RunResult, _Procs, _log_stem, _rmtree, assert_no_bypass,
                                  finish_clone, prepare_clone, subagent_env, tail)

SANDBOXES = ("read-only", "workspace-write")
REQUIRED_EXEC_FLAGS = ("--sandbox", "--model", "--config", "--color", "--skip-git-repo-check", "--ephemeral", "--json")

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")
_EFFORT_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# Start failures, as text. The first is documented on DarkFactory#11/#12 (CLI 0.46.0 on a ChatGPT login); the others are
# the messages the CLI is expected to print and have not been seen by this project.
_MODEL_REFUSED = re.compile(r"model_not_in_accessible_catalog|model_not_found|is not supported when using codex with a chatgpt"
                            r"|does not exist or you do not have access", re.I)
# `codex login status` prints "Logged in using ChatGPT" for a ChatGPT login and "API key configured - sk-proj-***abcde" for
# one made with `codex login --with-api-key` (DarkFactory#18). The CLI masks the key; anything key-shaped is masked again
# before any status text is reported, so no key value reaches an event, a log or a comment.
_LOGGED_IN = re.compile(r"\blogged in\b|\bAPI key configured\b", re.I)
_LOGGED_OUT = re.compile(r"\bnot logged in\b", re.I)
_KEY_LIKE = re.compile(r"\bsk-[A-Za-z0-9_\-]+")


def _login_ok(code: int | None, text: str) -> bool:
    return code == 0 and bool(_LOGGED_IN.search(text)) and not _LOGGED_OUT.search(text)


def _redact_keys(text: str) -> str:
    return _KEY_LIKE.sub("sk-***", text)


_NOT_LOGGED_IN = re.compile(r"not logged in|please (?:log ?in|run `?codex login)|run `?codex login`? to", re.I)
_QUOTA = re.compile(r"usage limit|rate limit|quota (?:exceeded|exhausted)|insufficient_quota", re.I)


_WIDENING_FLAGS = ("--add-dir", "--trust", "--approve-for-me", "--cloud", "--remote", "--oss")


def _check_options(sandbox: str, network_access: bool, model: str | None, effort: str | None) -> None:
    if sandbox not in SANDBOXES:
        raise ExecutorError(f"refusing sandbox {sandbox!r}: only {', '.join(SANDBOXES)} are allowed")
    if network_access and sandbox != "workspace-write":
        raise ExecutorError("network_access is only meaningful with the workspace-write sandbox")
    if model is not None and not _MODEL_RE.match(model):
        raise ExecutorError(f"refusing model name {model!r}")
    if effort is not None and not _EFFORT_RE.match(effort):
        raise ExecutorError(f"refusing reasoning effort {effort!r}")


def assert_codex_argv(argv: list[str]) -> None:
    """Fail loudly unless ``argv`` runs ``codex exec`` with one allowed explicit sandbox and approval never.

    Refuses every bypass flag and mode (:data:`~darkfactory.executor.BYPASS_ARGS`), a missing or repeated ``-s``, a sandbox
    outside :data:`SANDBOXES`, any ``-c`` override of the sandbox or approval settings other than the two the executor
    writes, and any approval policy other than ``never``."""
    assert_no_bypass(argv)
    if "exec" not in argv:
        raise ExecutorError("refusing to launch: this is not a `codex exec` command line")
    after = list(argv[argv.index("exec") + 1:])
    for a in after:
        if a in _WIDENING_FLAGS:
            raise ExecutorError(f"refusing {a}: it widens what the sandboxed run may reach")
    sandboxes: list[str] = []
    configs: list[str] = []
    for i, a in enumerate(after):
        nxt = after[i + 1] if i + 1 < len(after) else ""
        if a in ("-s", "--sandbox"):
            sandboxes.append(nxt)
        elif a.startswith("--sandbox="):
            sandboxes.append(a.split("=", 1)[1])
        elif a in ("-c", "--config"):
            configs.append(nxt)
        elif a.startswith("--config="):
            configs.append(a.split("=", 1)[1])
    if len(sandboxes) != 1 or sandboxes[0] not in SANDBOXES:
        raise ExecutorError(f"refusing to launch without exactly one explicit sandbox of {SANDBOXES}; got {sandboxes}")
    approvals = 0
    for kv in configs:
        key = kv.split("=", 1)[0].strip()
        value = kv.split("=", 1)[1].strip().strip("\"'") if "=" in kv else ""
        if key == "approval_policy":
            approvals += 1
            if value != "never":
                raise ExecutorError(f"refusing approval_policy={value!r}: a non-interactive run needs `never`")
        elif key.startswith(("sandbox_mode", "sandbox_permissions", "approvals_reviewer", "default_permissions")):
            raise ExecutorError(f"refusing the config override {key}: the sandbox is set with -s only")
        elif key.startswith("sandbox_workspace_write.") and key != "sandbox_workspace_write.network_access":
            raise ExecutorError(f"refusing the config override {key}")
    if approvals != 1:
        raise ExecutorError("refusing to launch without exactly one `-c approval_policy=never`")


def codex_argv(*, codex_cmd: list[str], launcher: list[str] = (), sandbox: str, network_access: bool = False,
               model: str | None = None, effort: str | None = None, skip_git_repo_check: bool = False,
               extra_args: list[str] = ()) -> list[str]:
    """The full command line (the brief goes in on stdin). Raises :class:`ExecutorError` for anything not allowed."""
    _check_options(sandbox, network_access, model, effort)
    argv = [*launcher, *codex_cmd, "exec", "--color", "never", "--ephemeral", "--json", "-s", sandbox, "-c",
            "approval_policy=never"]
    if network_access:
        argv += ["-c", "sandbox_workspace_write.network_access=true"]
    if model:
        argv += ["-m", model]
    if effort:
        argv += ["-c", f"model_reasoning_effort={effort}"]
    if skip_git_repo_check:
        argv.append("--skip-git-repo-check")
    argv += list(extra_args)
    argv.append("-")
    assert_codex_argv(argv)
    return argv


def _resolve(cmd: list[str]) -> list[str]:
    """Resolve the executable (on Windows ``codex`` is an npm ``codex.cmd`` that ``CreateProcess`` does not find by name)."""
    if not cmd:
        return cmd
    found = shutil.which(cmd[0])
    return [found, *cmd[1:]] if found else list(cmd)


def _run_quick(argv: list[str], timeout: float = 60) -> tuple[int | None, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env=subagent_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    return r.returncode, (r.stdout or "") + (r.stderr or "")


class CodexExecutor:
    """Launch one headless ``codex exec`` per run, with an explicit sandbox, in an isolated clone."""

    def __init__(self, codex_cmd: list[str] | str | None = None, *, launcher: list[str] = (), sandbox: str = "read-only",
                 network_access: bool = False, model: str | None = None, effort: str | None = None,
                 timeout_s: float = 90 * 60, keep_clones: bool = False, log_dir: str | None = None, clone: bool = True,
                 skip_git_repo_check: bool = False, extra_args: list[str] = (), deliver: bool = True):
        if codex_cmd is None:
            found = os.environ.get("DARKFACTORY_CODEX") or ("codex" if launcher else shutil.which("codex"))
            codex_cmd = [found] if found else []
        self.codex_cmd = [codex_cmd] if isinstance(codex_cmd, str) else list(codex_cmd)
        self.launcher = list(launcher)
        self.sandbox, self.network_access, self.model, self.effort = sandbox, bool(network_access), model, effort
        self.timeout_s, self.keep_clones, self.log_dir, self.clone = timeout_s, keep_clones, log_dir, clone
        self.skip_git_repo_check, self.extra_args = skip_git_repo_check, list(extra_args)
        self.deliver = bool(deliver)
        self._procs = _Procs()
        # validate eagerly: a bypass in the launcher, the arguments or the options never gets as far as a run
        _check_options(sandbox, self.network_access, model, effort)
        assert_no_bypass([*self.launcher, *self.codex_cmd, *self.extra_args])
        if self.codex_cmd:
            self.argv()

    # -- the command line
    def argv(self) -> list[str]:
        if not self.codex_cmd:
            raise ExecutorError("the codex CLI was not found; put it on PATH, set DARKFACTORY_CODEX or pass --codex")
        return codex_argv(codex_cmd=self.codex_cmd, launcher=self.launcher, sandbox=self.sandbox,
                          network_access=self.network_access, model=self.model, effort=self.effort,
                          skip_git_repo_check=self.skip_git_repo_check, extra_args=self.extra_args)

    def _base(self) -> list[str]:
        return _resolve([*self.launcher, *self.codex_cmd])

    # -- preflight and health
    def health(self) -> tuple[str, str] | None:
        """``None`` when the CLI is installed, has the flags the executor needs and is logged in; else (reason, detail)
        with reason ``cli-missing`` or ``not-logged-in`` (docs/routing.md). Never reads or prints a credential."""
        if not self.codex_cmd:
            return "cli-missing", "the codex CLI was not found; put it on PATH, set DARKFACTORY_CODEX or pass --codex"
        base = self._base()
        code, text = _run_quick([*base, "--version"])
        if code != 0:
            return "cli-missing", f"cannot run {' '.join(self.launcher + self.codex_cmd)} --version: {tail(text.strip(), 200)}"
        version = text.strip().splitlines()[0] if text.strip() else "unknown version"
        code, text = _run_quick([*base, "exec", "--help"])
        missing = [f for f in REQUIRED_EXEC_FLAGS if f not in text]
        if code != 0 or missing:
            return "cli-missing", f"{version}: `codex exec --help` lacks {', '.join(missing) or 'a successful exit'}"
        code, text = _run_quick([*base, "login", "status"])
        if not _login_ok(code, text):
            return "not-logged-in", f"{version}: `codex login status` says: {tail(_redact_keys(text.strip()), 200)}"
        return None

    def preflight(self) -> list[str]:
        problem = self.health()
        return [f"{problem[0]}: {problem[1]}"] if problem else []

    # -- the run
    def _log(self, req: RunRequest, name: str, text: str) -> str | None:
        if not self.log_dir:
            return None
        os.makedirs(self.log_dir, exist_ok=True)
        stem = f"{_log_stem(req)}-codex"
        path, n = os.path.join(self.log_dir, f"{stem}.{name}"), 1
        while os.path.exists(path):      # a second try of the same attempt (a fallback) never overwrites the first
            n += 1
            path = os.path.join(self.log_dir, f"{stem}-t{n}.{name}")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def delivers(self, req: RunRequest) -> bool:
        """True when the executor, not the subagent, commits and pushes this run (the request asks for it and the sandbox is
        the one whose ``.git`` is read-only)."""
        return bool(self.deliver and self.clone and self.sandbox == "workspace-write" and req.commit_message)

    def run(self, req: RunRequest) -> RunResult:
        t0 = time.monotonic()
        details: dict = {"provider": "codex", "sandbox": self.sandbox, "network_access": self.network_access,
                         "model": self.model, "effort": self.effort}
        try:
            argv = _resolve(self.argv())
            assert_codex_argv(argv)
            if self.clone:
                prepare_clone(req)
        except ExecutorError as exc:
            return RunResult(ok=False, error=str(exc), elapsed_s=time.monotonic() - t0, details=details)
        details["command"] = " ".join(self.argv())
        delivering = self.delivers(req)
        brief = req.executor_brief if (delivering and req.executor_brief) else req.brief
        details["brief_log"] = self._log(req, "brief.md", brief)
        if delivering:
            details["delivery_by"] = "executor"
        env = subagent_env(req.env)
        cwd = req.workdir if (self.clone or os.path.isdir(req.workdir)) else None
        try:
            code, out, err, timed_out = self._procs.run(argv, cwd=cwd, env=env, stdin=brief, timeout=self.timeout_s)
        except OSError as exc:
            return RunResult(ok=False, error=f"could not start codex: {exc}", elapsed_s=time.monotonic() - t0, details=details,
                             clone_kept=req.workdir if os.path.isdir(req.workdir) and self.clone else None)
        details["output_log"] = self._log(req, "out.txt", out + ("\n--- stderr ---\n" + err if err else ""))
        m = re.search(r"^model:\s*(\S+)", err, re.M | re.I)
        if m:
            details["observed_model"] = m.group(1)
        m = re.search(r"tokens used\s*[:\n]\s*([\d,]+)", err, re.I)
        if m:
            details["tokens_used"] = int(m.group(1).replace(",", ""))
        stream = use.parse_codex_events(out)
        details["json_events"] = stream.events
        if stream.thread_id:
            details["thread_id"] = stream.thread_id
        if stream.errors:
            details["reported_errors"] = stream.errors
        reported = use.from_codex(stream.usage)
        if reported:
            details["usage"] = reported                # the project's token shape (darkfactory.usage)
            details["codex_usage"] = stream.usage      # exactly what the CLI reported, summed over its turns
        raw_out = out
        if stream.last_message is not None:
            out = stream.last_message                  # the final report, as stdout was before --json
        elif stream.events:
            out = "\n".join(stream.errors)             # events but no report: the errors it did report, not JSON noise
        ok = code == 0 and not timed_out
        text = raw_out + "\n" + err                   # the events too: a start failure is reported as an `error` event
        if not ok and not timed_out:
            if _MODEL_REFUSED.search(text):
                details["unavailable"] = {"reason": "model-not-accessible", "detail": tail(_first_line(text, _MODEL_REFUSED), 300)}
            elif _NOT_LOGGED_IN.search(text):
                details["unavailable"] = {"reason": "not-logged-in", "detail": tail(_redact_keys(_first_line(text, _NOT_LOGGED_IN)), 300)}
            elif _QUOTA.search(text):
                # a limit can be hit after tools have run, so the run stays an ordinary failed one; a router still
                # stops offering this provider for the rest of the run
                details["provider_limit"] = {"reason": "quota-exhausted", "detail": tail(_first_line(text, _QUOTA), 300)}
        error = None
        if ok and delivering:
            d = dlv.deliver(workdir=req.workdir, branch=req.default_branch, allowed_paths=req.allowed_paths,
                            read_only_paths=req.read_only_paths, message=req.commit_message, co_author=req.co_author,
                            env=subagent_env(req.env))
            details["delivery"] = d.to_dict()
            if d.head_sha:
                details["head_sha"] = d.head_sha
            if not d.ok:
                ok, error = False, f"delivery {d.status}: {d.reason}"
        kept, why = (None, "no clone") if not self.clone else finish_clone(req, ok, self.keep_clones)
        if details.get("unavailable") and self.clone and kept:
            _rmtree(kept)
            kept, why = None, "removed (the run could not start, nothing ran in it)"
        if error and kept:
            why = f"kept: {error[:200]}"
        details["clone"] = why
        return RunResult(ok=ok, exit_code=code, timed_out=timed_out, output=tail((out or "").strip() or err), error=error,
                         elapsed_s=time.monotonic() - t0, details=details, clone_kept=kept)

    def abort(self) -> None:
        self._procs.abort()


def _first_line(text: str, pattern: re.Pattern) -> str:
    for line in text.splitlines():
        if pattern.search(line):
            return line.strip()
    return text.strip()[:300]


__all__ = ["CodexExecutor", "SANDBOXES", "assert_codex_argv", "codex_argv"]
