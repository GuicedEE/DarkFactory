"""The Freehand executor: one headless ``freehand -p`` per run, behind the :class:`~darkfactory.executor.Executor` interface.

DarkFactory#22, docs/freehand.md. Freehand (Microsoft Research, MIT, PyPI ``freehand-ai``) is a minimal coding-agent harness
with one bash tool. It is an *optional* executor for the implementer role; Codex stays the default and nothing selects Freehand
unless the routing file says so and the maintainer has approved the profile (it ships ``approved: false``).

Freehand has **no sandbox and asks nothing before it runs a command**: every command is the model's, with the permissions of
the account that started it. So this executor puts the boundary around it:

* **Where.** Only an ephemeral GitHub-hosted Linux runner (:func:`runner_refusal`): a self-hosted runner, Windows, macOS and a
  local machine are refused before anything starts.
* **What it is.** The exact release the policy pins (``version``; the install is hash-checked, :func:`install`). A different
  installed version is refused.
* **What it sees.** A minimal environment (:func:`child_env`): a few harmless variables and the model key, nothing else. Its
  ``HOME`` is a scratch directory, so the git and GitHub CLI logins of the runner user are not found by default; its commands
  get no ``*KEY*``, ``*SECRET*`` or ``*TOKEN*`` variable (``shell_environment_policy``), and a ``pre_bash`` hook
  (:mod:`darkfactory.freehand_hook`) refuses ``gh``, git writes and credential paths.
* **What it may do to the repository.** Edit the working tree of the clone. It is never asked to commit, push or call ``gh``.
  After it exits, the trusted step takes over: the executor compares the working tree with the revision it was cloned at
  **without running git in the clone** (Freehand could have rewritten ``.git/config`` or a hook, which git would then run with
  the runner's credentials), copies the changed files into a fresh clone it made itself, and
  :func:`darkfactory.delivery.deliver` commits and pushes from there, with the same allowed-path, read-only-path and
  secret-name checks as for Codex. A changed symbolic link or special file is refused.
* **What the orchestrator does.** Freehand cannot post the evidence or move the board, so the result says
  ``report_by="executor"`` and the orchestrator does both after a verified push.

Command line, the brief on stdin (``-``)::

    freehand --provider <openai-responses|anthropic> [--model M] [--effort E] --json -p -

``--json`` makes stdout one JSON object per line; the last, ``result``, carries the status, the summary, the model and the
token usage (:mod:`darkfactory.usage`). Never passed, and refused by :func:`assert_freehand_argv`: a bypass flag of any kind,
``--api-base``, ``--api-key-env``, a resumed or continued session. Freehand 0.1.5 has no flag that switches a safety control
off, because it has none to switch off; ``shell_environment_policy`` and the hook are used to *add* limits.

Python 3.11+, standard library only. Nothing here reads or prints a credential value: the key is copied into the child's
environment under the name the provider expects and is removed from every log and result text.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Mapping

from darkfactory import delivery as dlv
from darkfactory import usage as use
from darkfactory.executor import (ExecutorError, RunRequest, RunResult, _git, _log_stem, _Procs, _rmtree, assert_no_bypass,
                                  prepare_clone, subagent_env, tail)

PACKAGE = "freehand-ai"
COMMAND = "freehand"
APIS = {"openai-responses": True, "anthropic": False}                  # api -> qualified (docs/freehand.md)
QUALIFIED_API = "openai-responses"
# The environment variables that may hold the model key, in the order they are looked for, and the name the key is handed to
# Freehand under: each provider's own, which Freehand sends only to that provider's own address.
KEY_SOURCES = {"openai-responses": ("CODEX_API_KEY", "OPENAI_API_KEY"), "anthropic": ("ANTHROPIC_API_KEY",)}
KEY_TARGET = {"openai-responses": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
# The only variables copied from the operator's environment. Not secrets, not credentials, not tokens.
PASS_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR")
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
REQUIRED_FLAGS = ("--print", "--json", "--model", "--effort", "--provider")
ISOLATION = "ephemeral-github-hosted-runner"
LOCK_FILE = Path(__file__).with_name("freehand.lock.txt")
HOOK_FILE = Path(__file__).with_name("freehand_hook.py")
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")
_KEY_LIKE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")
_MODEL_REFUSED = re.compile(r"model_not_found|model_not_in_accessible_catalog|does not exist or you do not have access|"
                            r"model .{0,80}(?:not found|not supported)|unknown model", re.I)
_NOT_SIGNED_IN = re.compile(r"not signed in|no anthropic api key|incorrect api key|invalid api key|invalid_api_key|"
                            r"authentication[_ ]error|unauthorized", re.I)
_QUOTA = re.compile(r"usage limit|rate limit|quota (?:exceeded|exhausted)|insufficient_quota|stopped_usage_limit", re.I)
_FORBIDDEN_FLAGS = ("--api-base", "--api-key-env", "--resume", "--continue", "-c", "--fork", "--fork-session", "--allow-plaintext")


# ------------------------------------------------------------------------------------------------ the guards

def runner_refusal(environ: Mapping[str, str], platform_name: str | None = None) -> str | None:
    """Why Freehand may not run here, or ``None``. It runs only on an ephemeral GitHub-hosted Linux runner: the runner is its
    sandbox. Windows has no native Freehand and no sandbox; macOS and a developer machine have no ephemeral VM around them; a
    self-hosted runner may be shared and may keep a stored login between jobs."""
    plat = platform_name or sys.platform
    if plat.startswith(("win", "cygwin", "msys")):
        return "Windows is refused: Freehand has no native Windows support and no sandbox of its own"
    if not plat.startswith("linux"):
        return f"{plat} is refused: Freehand only runs on an ephemeral GitHub-hosted Linux runner, which is its sandbox"
    if (environ.get("GITHUB_ACTIONS") or "").strip().lower() != "true":
        return ("this is not a GitHub Actions job: Freehand has no sandbox, so it only runs on an ephemeral GitHub-hosted "
                "runner (never on a developer machine or a server that keeps state)")
    kind = (environ.get("RUNNER_ENVIRONMENT") or "").strip().lower()
    if kind == "self-hosted" or (environ.get("DF_RUNNER_KIND") or "").strip().lower() == "self-hosted":
        return "a self-hosted runner is refused: it is not ephemeral and may keep logins and files between jobs"
    if kind != "github-hosted":
        return f"RUNNER_ENVIRONMENT is {kind or 'not set'}, so a GitHub-hosted runner cannot be confirmed; refusing"
    if (environ.get("RUNNER_OS") or "").strip().lower() != "linux":
        return f"RUNNER_OS is {environ.get('RUNNER_OS') or 'not set'}; Freehand only runs on a Linux runner"
    return None


def check_version(version) -> str:
    """The pinned release, or :class:`ExecutorError`: exactly ``MAJOR.MINOR.PATCH``. ``latest``, a range, a wildcard and a
    pre-release are all refused, because the package is alpha and its code must not change without a decision."""
    if not (isinstance(version, str) and _VERSION.match(version)):
        raise ExecutorError(f"refusing to run Freehand without an exact pinned version (got {version!r}); pin one release such as 0.1.5")
    return version


def _check_options(api: str, model: str | None, effort: str | None) -> None:
    if api not in APIS:
        raise ExecutorError(f"refusing Freehand api {api!r}: only {', '.join(APIS)} are supported")
    if model is not None and not _MODEL_RE.match(model):
        raise ExecutorError(f"refusing model name {model!r}")
    if effort is not None and effort not in EFFORTS:
        raise ExecutorError(f"refusing reasoning effort {effort!r}; Freehand takes {', '.join(EFFORTS)}")


def freehand_argv(*, cmd: list[str], api: str = QUALIFIED_API, model: str | None = None, effort: str | None = None) -> list[str]:
    """The full command line (the brief goes in on stdin). Raises :class:`ExecutorError` for anything not allowed."""
    _check_options(api, model, effort)
    argv = [*cmd, "--provider", api]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    argv += ["--json", "-p", "-"]
    assert_freehand_argv(argv)
    return argv


def assert_freehand_argv(argv: list[str]) -> None:
    """Fail loudly unless ``argv`` is a headless one-shot run (``--json -p -``) of a supported api, with no bypass flag, no
    address or key flag (the key travels in the environment under the provider's own name) and no resumed session."""
    assert_no_bypass(argv)
    if argv[-2:] != ["-p", "-"] or "--json" not in argv:
        raise ExecutorError("refusing to launch: this is not a headless `freehand --json -p -` command line")
    bad = [a for a in argv if a in _FORBIDDEN_FLAGS or a.startswith(("--api-base=", "--api-key-env=", "--resume="))]
    if bad:
        raise ExecutorError(f"refusing {bad[0]}: it widens where the key goes or what the run continues from")
    if "--provider" in argv and argv[argv.index("--provider") + 1] not in APIS:
        raise ExecutorError("refusing to launch with an unsupported --provider")


# ------------------------------------------------------------------------------------ the environment of the run

def redact(text: str, secret: str | None) -> str:
    """``text`` with the key value (when there is one) and anything key-shaped masked."""
    if secret and len(secret) >= 6:
        text = text.replace(secret, "[key]")
    return _KEY_LIKE.sub("sk-***", text)


def key_source(environ: Mapping[str, str], api: str) -> tuple[str, str] | None:
    """(variable name, value) of the model key in ``environ`` for ``api``, or ``None``. A blank value is no key."""
    for name in KEY_SOURCES.get(api, ()):
        value = (environ.get(name) or "").strip()
        if value:
            return name, value
    return None


def child_env(environ: Mapping[str, str], home: str, api: str, key: str | None) -> dict[str, str]:
    """The whole environment of the Freehand process: a few harmless variables, a scratch ``HOME`` and the model key. Nothing
    else of the operator's environment is passed on, so no App token, ``GH_TOKEN``, ``GITHUB_TOKEN`` or other secret reaches
    it. The git and GitHub CLI settings are pointed at empty places, so their stored logins are not picked up by default."""
    env = {k: environ[k] for k in PASS_ENV if k in environ}
    env.setdefault("PATH", DEFAULT_PATH)
    tmp = os.path.join(home, "tmp")
    env.update({"HOME": home, "FREEHAND_HOME": os.path.join(home, ".freehand"), "XDG_CONFIG_HOME": os.path.join(home, ".config"),
                "GH_CONFIG_DIR": os.path.join(home, ".config", "gh"), "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp, "TERM": "dumb",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"})
    if key:
        env[KEY_TARGET[api]] = key
    return env


def hook_command(python: str, hook_path: str) -> str:
    return " ".join(shlex.quote(x) for x in (python, "-I", hook_path))


def freehand_config(api: str, hook: str) -> dict:
    """The ``config.json`` of the run's own Freehand home. It adds limits and removes nothing: commands get no ``*KEY*``,
    ``*SECRET*`` or ``*TOKEN*`` variable and a minimal set of the rest, every command goes past the ``pre_bash`` hook, a lost
    network ends the turn instead of waiting forever, and the model catalog is not fetched."""
    return {"provider": api,
            "shell_environment_policy": {"inherit": "core", "ignore_default_excludes": False},
            "hooks": {"pre_bash": [{"command": hook, "timeout_s": 10}]},
            "unbounded_connection_retries": False, "model_catalog_url": None, "progress_updates": False}


def write_home(home: str, api: str, python: str | None = None) -> str:
    """Create the scratch home: Freehand's private directory with its ``config.json`` and the hook beside it. Returns the
    ``pre_bash`` command. Nothing in it comes from the operator's own Freehand home."""
    for sub in ("tmp", os.path.join(".config", "gh"), ".freehand"):
        os.makedirs(os.path.join(home, sub), exist_ok=True)
    os.chmod(os.path.join(home, ".freehand"), 0o700)
    hook_path = os.path.join(home, ".freehand", "pre_bash_hook.py")
    shutil.copyfile(HOOK_FILE, hook_path)
    command = hook_command(python or sys.executable, hook_path)
    with open(os.path.join(home, ".freehand", "config.json"), "w", encoding="utf-8") as fh:
        json.dump(freehand_config(api, command), fh, indent=1)
    return command


# ------------------------------------------------------------------------------------- the trusted delivery step

def _walk(root: str) -> dict[str, tuple[str, str | None]]:
    """Every file, symbolic link and special file under ``root``, ignoring ``.git``: ``{posix path: (kind, link target)}``.
    Reads the tree only; runs no git."""
    out: dict[str, tuple[str, str | None]] = {}

    def rel(path: str) -> str:
        return os.path.relpath(path, root).replace(os.sep, "/")

    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if d == ".git":
                continue
            if os.path.islink(full):
                out[rel(full)] = ("link", os.readlink(full))
            else:
                keep.append(d)
        dirnames[:] = keep
        for f in filenames:
            full = os.path.join(dirpath, f)
            if f == ".git":
                continue
            if os.path.islink(full):
                out[rel(full)] = ("link", os.readlink(full))
            elif os.path.isfile(full):
                out[rel(full)] = ("file", None)
            else:
                out[rel(full)] = ("other", None)
    return out


def _exec_bit(path: str) -> bool:
    return bool(os.stat(path).st_mode & 0o111) if os.name != "nt" else False


def diff_trees(base_root: str, work_root: str) -> tuple[list[str], list[str], list[dict]]:
    """(files to copy over, files to delete, problems) turning the pristine tree ``base_root`` into the working tree
    ``work_root``. A changed symbolic link or special file is a problem (a link would commit where it points, not what is
    there, and the model made it). Compares bytes and the executable bit; runs no git, so a hostile ``.git`` is never read."""
    filecmp.clear_cache()
    base, work = _walk(base_root), _walk(work_root)
    copy: list[str] = []
    delete: list[str] = []
    problems: list[dict] = []
    for path in sorted(set(base) | set(work)):
        b, w = base.get(path), work.get(path)
        if w is None:
            delete.append(path)
        elif w[0] == "link":
            if b != w:
                problems.append({"file": path, "why": f"is a symbolic link to {w[1]!r}, which is never committed"})
        elif w[0] == "other":
            if b is None or b[0] != "other":
                problems.append({"file": path, "why": "is not a regular file, which is never committed"})
        elif b is None or b[0] != "file":
            copy.append(path)
        else:
            a, c = os.path.join(base_root, path), os.path.join(work_root, path)
            if not filecmp.cmp(a, c, shallow=False) or _exec_bit(a) != _exec_bit(c):
                copy.append(path)
    return copy, delete, problems


def sync_tree(fresh_root: str, work_root: str, copy: list[str], delete: list[str]) -> None:
    """Make ``fresh_root`` (a clone this process made) carry the working tree's changes."""
    for path in delete:
        target = os.path.join(fresh_root, path)
        if os.path.lexists(target):
            os.remove(target)
    for path in copy:
        src, dst = os.path.join(work_root, path), os.path.join(fresh_root, path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.lexists(dst):
            os.remove(dst)
        shutil.copyfile(src, dst)
        if os.name != "nt":
            shutil.copymode(src, dst)


# ----------------------------------------------------------------------------------------------- the executor

def _quick(argv: list[str], env: dict[str, str], timeout: float = 60) -> tuple[int | None, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _first_line(text: str, pattern: re.Pattern) -> str:
    for line in text.splitlines():
        if pattern.search(line):
            return line.strip()
    return text.strip()[:300]


class FreehandExecutor:
    """Launch one headless ``freehand -p`` per run in an isolated clone, then deliver what it left (module docstring).

    ``version`` is required and exact. ``environ`` and ``platform_name`` are what the refusal and the key lookup read
    (default: this process); tests pass their own, production never does."""

    def __init__(self, freehand_cmd: list[str] | str | None = None, *, version, api: str = QUALIFIED_API, model: str | None = None,
                 effort: str | None = None, timeout_s: float = 90 * 60, keep_clones: bool = False, log_dir: str | None = None,
                 clone: bool = True, environ: Mapping[str, str] | None = None, platform_name: str | None = None,
                 python: str | None = None):
        self.version = check_version(version)
        _check_options(api, model, effort)
        self.api, self.model, self.effort = api, model, effort
        self.timeout_s, self.keep_clones, self.log_dir, self.clone = timeout_s, keep_clones, log_dir, clone
        self.environ = os.environ if environ is None else environ
        self.platform_name, self.python = platform_name, python or sys.executable
        if freehand_cmd is None:
            found = self.environ.get("DARKFACTORY_FREEHAND") or shutil.which(COMMAND)
            freehand_cmd = [found] if found else []
        self.cmd = [freehand_cmd] if isinstance(freehand_cmd, str) else list(freehand_cmd)
        assert_no_bypass(self.cmd)
        self._procs = _Procs()
        if self.cmd:
            self.argv()

    def argv(self) -> list[str]:
        if not self.cmd:
            raise ExecutorError("the freehand CLI was not found; install the pinned release (docs/freehand.md), set DARKFACTORY_FREEHAND or pass --freehand")
        return freehand_argv(cmd=self.cmd, api=self.api, model=self.model, effort=self.effort)

    # -- health and preflight (no model call, no secret printed)
    def key_status(self) -> str:
        found = key_source(self.environ, self.api)
        return f"{found[0]} is set (value not shown)" if found else f"no model key in the environment ({' or '.join(KEY_SOURCES[self.api])})"

    def health(self) -> tuple[str, str] | None:
        """``None`` when Freehand may run here: a GitHub-hosted Linux runner, the CLI installed at exactly the pinned
        release with the flags the executor needs, and a model key present. Else ``(reason, detail)`` with reason
        ``runner-refused``, ``cli-missing``, ``version-mismatch`` or ``not-logged-in``."""
        refusal = runner_refusal(self.environ, self.platform_name)
        if refusal:
            return "runner-refused", refusal
        if not self.cmd:
            return "cli-missing", "the freehand CLI was not found; install the pinned release, set DARKFACTORY_FREEHAND or pass --freehand"
        with tempfile.TemporaryDirectory(prefix="freehand-probe-") as home:
            env = child_env(self.environ, home, self.api, None)
            base = _resolve(self.cmd)
            code, text = _quick([*base, "--version"], env)
            if code != 0:
                return "cli-missing", f"cannot run {' '.join(self.cmd)} --version: {tail(text.strip(), 200)}"
            m = re.search(r"\b(\d+\.\d+\.\d+)\b", text)
            if not m or m.group(1) != self.version:
                return "version-mismatch", f"installed {m.group(1) if m else tail(text.strip(), 80)!r}, pinned {self.version}"
            code, text = _quick([*base, "--help"], env)
            missing = [f for f in REQUIRED_FLAGS if f not in text]
            if code != 0 or missing:
                return "cli-missing", f"freehand {self.version}: `freehand --help` lacks {', '.join(missing) or 'a successful exit'}"
        if not key_source(self.environ, self.api):
            return "not-logged-in", self.key_status()
        return None

    def preflight(self) -> list[str]:
        problem = self.health()
        return [f"{problem[0]}: {problem[1]}"] if problem else []

    # -- the run
    def _log(self, req: RunRequest, name: str, text: str) -> str | None:
        if not self.log_dir:
            return None
        os.makedirs(self.log_dir, exist_ok=True)
        stem = f"{_log_stem(req)}-freehand"
        path, n = os.path.join(self.log_dir, f"{stem}.{name}"), 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(self.log_dir, f"{stem}-t{n}.{name}")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _refuse(self, t0: float, details: dict, reason: str, detail: str) -> RunResult:
        """The run could not start: nothing ran and nothing was cloned, so the router treats it as unavailability."""
        details["unavailable"] = {"reason": reason, "detail": tail(detail, 300)}
        return RunResult(ok=False, error=f"{reason}: {detail}", elapsed_s=time.monotonic() - t0, details=details)

    def run(self, req: RunRequest) -> RunResult:
        t0 = time.monotonic()
        details: dict = {"provider": "freehand", "api": self.api, "executor_version": self.version, "model": self.model,
                         "effort": self.effort, "qualified": APIS[self.api], "isolation": "runner"}
        problem = self.health()
        if problem:
            return self._refuse(t0, details, *problem)
        if not (req.commit_message and req.edit_only_brief):
            return RunResult(ok=False, elapsed_s=time.monotonic() - t0, details=details,
                             error="Freehand runs only with executor delivery and the edit-only brief: this request carries no commit "
                                   "message or no edit-only brief, and Freehand is never given the means to commit, push or call gh")
        found = key_source(self.environ, self.api)
        key = found[1] if found else None
        try:
            argv = _resolve(self.argv())
            assert_freehand_argv(argv)
            if self.clone:
                prepare_clone(req)
            base = _git(["rev-parse", "HEAD"], req.workdir).strip()      # before Freehand ran: the clone is still pristine
        except (ExecutorError, OSError) as exc:
            return RunResult(ok=False, error=str(exc), elapsed_s=time.monotonic() - t0, details=details)
        details["command"] = " ".join(self.argv())
        details["delivery_by"] = "executor"
        details["report_by"] = "executor"
        details["brief_log"] = self._log(req, "brief.md", req.edit_only_brief)
        home = tempfile.mkdtemp(prefix="freehand-home-")
        try:
            hook = write_home(home, self.api, self.python)
            env = child_env(self.environ, home, self.api, key)
            details["env_names"] = sorted(env)          # names only, for the evidence: which variables the run was given
            details["pre_bash_hook"] = hook
            try:
                code, out, err, timed_out = self._procs.run(argv, cwd=req.workdir, env=env, stdin=req.edit_only_brief,
                                                            timeout=self.timeout_s)
            except OSError as exc:
                return RunResult(ok=False, error=f"could not start freehand: {exc}", elapsed_s=time.monotonic() - t0, details=details,
                                 clone_kept=req.workdir if os.path.isdir(req.workdir) and self.clone else None)
        finally:
            shutil.rmtree(home, ignore_errors=True)
        out, err = redact(out, key), redact(err, key)
        details["output_log"] = self._log(req, "out.txt", out + ("\n--- stderr ---\n" + err if err else ""))
        stream = use.parse_freehand_events(out)
        details["json_events"] = stream.events
        res = stream.result or {}
        status = res.get("status") if isinstance(res.get("status"), str) else None
        summary = res.get("summary") if isinstance(res.get("summary"), str) else ""
        if status:
            details["freehand_status"] = status
        if isinstance(res.get("model"), str):
            details["observed_model"] = res["model"]
        if stream.session:
            details["session_id"] = stream.session
        raw_usage = res.get("usage") if isinstance(res.get("usage"), dict) else None
        reported = use.from_freehand(raw_usage)
        if reported:
            details["usage"] = reported
        if raw_usage:
            details["freehand_usage"] = {k: raw_usage.get(k) for k in use.FREEHAND_KEYS}
        ok = code == 0 and not timed_out and status == "done"
        error = None
        text = out + "\n" + err
        if code == 0 and not timed_out and status != "done":
            error = f"freehand ended with status {status or 'none (no result event)'}" + (f": {tail(summary, 200)}" if summary else "")
        if not ok and not timed_out:
            tools_ran = (raw_usage or {}).get("tool_calls") or 0
            if not tools_ran and _MODEL_REFUSED.search(text):
                details["unavailable"] = {"reason": "model-not-accessible", "detail": tail(_first_line(text, _MODEL_REFUSED), 300)}
            elif not tools_ran and _NOT_SIGNED_IN.search(text):
                details["unavailable"] = {"reason": "not-logged-in", "detail": tail(_first_line(text, _NOT_SIGNED_IN), 300)}
            elif _QUOTA.search(text):
                details["provider_limit"] = {"reason": "quota-exhausted", "detail": tail(_first_line(text, _QUOTA), 300)}
        clone_kept: str | None = None
        if ok:
            d, fresh = self._deliver(req, base)
            details["delivery"] = d.to_dict()
            if d.head_sha:
                details["head_sha"] = d.head_sha
            if d.ok:
                if not self.keep_clones:
                    _rmtree(fresh)
                    _rmtree(req.workdir)
                    details["clone"] = "removed"
                else:
                    details["clone"] = "kept by --keep-clones"
                    clone_kept = req.workdir
            else:
                ok, error = False, f"delivery {d.status}: {d.reason}"
                details["delivery_clone"] = fresh
                details["clone"] = f"kept: {error[:200]}"
                clone_kept = req.workdir
        elif details.get("unavailable") and self.clone and os.path.isdir(req.workdir):
            _rmtree(req.workdir)
            details["clone"] = "removed (the run could not start, nothing ran in it)"
        elif os.path.isdir(req.workdir):
            clone_kept = req.workdir
            details["clone"] = "kept: the run did not finish cleanly"
        return RunResult(ok=ok, exit_code=code, timed_out=timed_out, output=tail((summary or out).strip() or err.strip()),
                         error=error, elapsed_s=time.monotonic() - t0, details=details, clone_kept=clone_kept)

    def _deliver(self, req: RunRequest, base: str) -> tuple[dlv.Delivery, str]:
        """Commit and push the working tree's changes from a fresh clone (module docstring: git is never run in the clone
        Freehand worked in). Returns (the delivery, the path of the fresh clone)."""
        fresh = req.workdir.rstrip("/\\") + "-delivery"
        branch = req.default_branch
        if not dlv._BRANCH.match(branch or "") or ".." in branch:
            return dlv.Delivery(dlv.FAILED, f"refusing the branch name {branch!r}", branch=branch), fresh
        try:
            if os.path.exists(fresh):
                return dlv.Delivery(dlv.FAILED, f"{fresh} already exists; refusing to reuse a clone", branch=branch), fresh
            _git(["clone", "--quiet", req.clone_url, fresh])
            _git(["checkout", "--quiet", "-B", branch, base], fresh)
            copy, delete, problems = diff_trees(fresh, req.workdir)
        except (ExecutorError, OSError) as exc:
            return dlv.Delivery(dlv.FAILED, f"could not prepare the delivery clone: {exc}", branch=branch), fresh
        if problems:
            names = "; ".join(f"{p['file']} ({p['why']})" for p in problems)
            return dlv.Delivery(dlv.REFUSED, f"{len(problems)} changed file(s) may not be committed: {names}. Nothing was staged, "
                                             "committed or pushed.", files=[p["file"] for p in problems], branch=branch,
                                base_sha=base, problems=problems), fresh
        try:
            sync_tree(fresh, req.workdir, copy, delete)
        except OSError as exc:
            return dlv.Delivery(dlv.FAILED, f"could not copy the changes into the delivery clone: {exc}", branch=branch, base_sha=base), fresh
        return dlv.deliver(workdir=fresh, branch=branch, allowed_paths=req.allowed_paths, read_only_paths=req.read_only_paths,
                           message=req.commit_message, co_author=req.co_author, env=subagent_env(req.env)), fresh

    def abort(self) -> None:
        self._procs.abort()


def _resolve(cmd: list[str]) -> list[str]:
    if not cmd:
        return cmd
    found = shutil.which(cmd[0])
    return [found, *cmd[1:]] if found else list(cmd)


# --------------------------------------------------------------------------- the policy: pin, lock, install

def approved_providers(policy) -> list:
    """The enabled ``freehand`` providers that some route can actually use: named by a candidate whose profile entry for it is
    approved. Nothing else triggers an install or a check."""
    names: list[str] = []
    for spec in [*policy.defaults.values(), *(r.route for r in policy.rules)]:
        for cand in spec.candidates:
            prov = policy.providers[cand.provider]
            entry = policy.profiles[spec.profile].get(cand.provider)
            if prov.cli == "freehand" and prov.enabled and entry and entry.get("approved") is True and prov.name not in names:
                names.append(prov.name)
    return [policy.providers[n] for n in names]


_LOCK_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+?)(?:\s*\\)?$")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")


def parse_lock(text: str) -> dict[str, tuple[str, set[str]]]:
    """``{package: (version, {sha256, ...})}`` of a ``pip --require-hashes`` requirements file."""
    out: dict[str, tuple[str, set[str]]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LOCK_LINE.match(line)
        if m:
            current = m.group(1).lower().replace("_", "-")
            out[current] = (m.group(2), set())
        elif current and _HASH.search(line):
            out[current][1].add(_HASH.search(line).group(1))
        else:
            out[f"?{line}"] = ("", set())
    return out


def lock_problems(text: str, version: str | None, sha256: str | None) -> list[str]:
    """What is wrong with the lock for a policy that pins ``version`` and the wheel hash ``sha256``: a line that is not an
    exact ``name==version`` with hashes, a requirement without a hash, or a ``freehand-ai`` entry that is not the pin."""
    problems: list[str] = []
    entries = parse_lock(text)
    for name, (ver, hashes) in entries.items():
        if name.startswith("?"):
            problems.append(f"the lock has a line that is not `name==version --hash=sha256:...`: {name[1:][:80]}")
        elif not hashes:
            problems.append(f"{name}=={ver} has no --hash: every package must be hash-checked")
    mine = entries.get(PACKAGE)
    if not mine:
        problems.append(f"the lock has no {PACKAGE} entry")
    else:
        if mine[0] != version:
            problems.append(f"the lock pins {PACKAGE}=={mine[0]} but the policy pins {version}: regenerate the lock")
        if sha256 not in mine[1]:
            problems.append(f"the policy's sha256 for {PACKAGE} {version} is not among the lock's hashes: regenerate the lock or correct the policy")
    return problems


def preflight_problems(policy, environ: Mapping[str, str], which: Callable[[str], str | None] = shutil.which,
                       probe: Callable[[list[str]], tuple[int | None, str]] | None = None, platform_name: str | None = None,
                       lock_text: str | None = None) -> list[tuple[str, str, str]]:
    """``(kind, name, detail)`` for each thing that stops an *approved* Freehand route in this job, as the ``tools`` stage of
    :mod:`darkfactory.actions` reports it: the runner, the install, the pinned version and the lock. Empty when no approved
    route uses Freehand. No key is read here (the key exists only in the executor step; its presence is checked there)."""
    problems: list[tuple[str, str, str]] = []
    providers = approved_providers(policy)
    if not providers:
        return problems
    refusal = runner_refusal(environ, platform_name)
    if refusal:
        problems.append(("runner", "freehand", refusal + ". An approved Freehand route cannot run here; use an ephemeral GitHub-hosted Linux runner (runner-mode: hosted)"))
        return problems
    if len({p.version for p in providers}) > 1:
        problems.append(("input", "freehand", "more than one Freehand version is pinned; one run installs one release"))
    prov = providers[0]
    text = lock_text if lock_text is not None else (LOCK_FILE.read_text(encoding="utf-8") if LOCK_FILE.exists() else "")
    for p in lock_problems(text, prov.version, prov.sha256):
        problems.append(("file", LOCK_FILE.name, p))
    path = environ.get("DARKFACTORY_FREEHAND") or which(COMMAND)
    if not path:
        problems.append(("tool", COMMAND, f"not found on PATH after the install step (the pinned release is {prov.version})"))
        return problems
    run = probe or (lambda argv: _quick(argv, {k: v for k, v in environ.items() if k in PASS_ENV}))
    code, out = run([path, "--version"])
    m = re.search(r"\b(\d+\.\d+\.\d+)\b", out or "")
    if code != 0 or not m:
        problems.append(("tool", COMMAND, f"`{COMMAND} --version` failed: {tail((out or '').strip(), 120)}"))
    elif m.group(1) != prov.version:
        problems.append(("tool", COMMAND, f"installed {m.group(1)} but the policy pins {prov.version}"))
    return problems


def status_lines(policy, environ: Mapping[str, str], which: Callable[[str], str | None] = shutil.which) -> list[str]:
    """What the preflight reports about Freehand, without a key value: where it is, what is pinned, how it is qualified and
    whether a key variable is set. Empty when no approved route uses it. Unqualified combinations are marked ``warning:``."""
    out: list[str] = []
    for prov in approved_providers(policy):
        path = environ.get("DARKFACTORY_FREEHAND") or which(COMMAND) or "not installed"
        key = key_source(environ, prov.api or QUALIFIED_API)
        out.append(f"freehand {prov.version} (sha256 {str(prov.sha256)[:12]}...), api {prov.api}, at {path}; model key: "
                   + (f"{key[0]} is set (value not shown)" if key else "not set in this step")
                   + f"; last qualified live: {prov.last_qualified or 'never'}")
        if not prov.qualified:
            out.append(f"warning: freehand api {prov.api!r} is NOT qualified: only Freehand with OpenAI (Codex family) models "
                       "through the organisation key on a GitHub-hosted Linux runner has been tested (docs/freehand.md)")
    return out


def install(policy_path: str, *, venv: str, lock: str | Path = LOCK_FILE, environ: Mapping[str, str] | None = None,
            platform_name: str | None = None, run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
            out: Callable[[str], None] = print) -> int:
    """Install the pinned Freehand into ``venv`` if an approved route uses it. Exit 0 installed or nothing to do (a missing or
    invalid policy included: the preflight and the orchestrator report those), 3 refused (not an ephemeral GitHub-hosted Linux
    runner), 2 the pin or the lock is wrong, 1 the install failed. The
    install is ``pip install --require-hashes --only-binary=:all: --no-deps -r <lock>``: every package, the dependencies
    included, is checked against a SHA-256 and no source distribution is built, so no package code runs while installing."""
    from darkfactory.router import PolicyError, load_policy
    environ = os.environ if environ is None else environ
    if not Path(policy_path).exists():
        out(f"no routing policy at {policy_path}: nothing to install (the preflight names the missing file)")
        return 0
    try:
        policy = load_policy(policy_path)
    except PolicyError as exc:
        out(f"{exc}\nnothing to install: the orchestrator refuses an invalid policy itself")
        return 0
    providers = approved_providers(policy)
    if not providers:
        out("no approved Freehand route in the routing policy: nothing to install")
        return 0
    refusal = runner_refusal(environ, platform_name)
    if refusal:
        out(f"refusing to install Freehand: {refusal}")
        return 3
    if len({(p.version, p.sha256) for p in providers}) > 1:
        out("more than one Freehand pin in the policy: one run installs one release")
        return 2
    prov = providers[0]
    text = Path(lock).read_text(encoding="utf-8") if Path(lock).exists() else ""
    bad = lock_problems(text, prov.version, prov.sha256)
    if bad:
        for b in bad:
            out(f"lock: {b}")
        return 2
    py = os.path.join(venv, "Scripts" if os.name == "nt" else "bin", "python")
    steps = [[sys.executable, "-m", "venv", venv],
             [py, "-m", "pip", "install", "--require-hashes", "--only-binary=:all:", "--no-deps", "--disable-pip-version-check",
              "--no-input", "-r", str(lock)]]
    for argv in steps:
        out("$ " + " ".join(argv))
        r = run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        out(tail((r.stdout or "") + (r.stderr or ""), 1500).strip())
        if r.returncode:
            out(f"install failed with exit code {r.returncode}")
            return 1
    exe = os.path.join(venv, "Scripts" if os.name == "nt" else "bin", COMMAND)
    r = run([exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    got = re.search(r"\b(\d+\.\d+\.\d+)\b", (r.stdout or "") + (r.stderr or ""))
    if r.returncode or not got or got.group(1) != prov.version:
        out(f"the installed freehand reports {got.group(1) if got else 'no version'}, not the pinned {prov.version}")
        return 1
    out(f"freehand {prov.version} installed at {exe}")
    env_file = environ.get("GITHUB_ENV")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as fh:
            fh.write(f"DARKFACTORY_FREEHAND={exe}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m darkfactory.freehand_executor",
                                 description="Freehand executor helpers: is it wanted, is the lock consistent, install it.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wanted", help="exit 0 when an approved route of the policy uses Freehand, else 1")
    w.add_argument("policy")
    c = sub.add_parser("check-lock", help="check the hash lock against the policy's pin (exit 0 consistent, 2 not)")
    c.add_argument("policy")
    c.add_argument("--lock", default=str(LOCK_FILE))
    i = sub.add_parser("install", help="install the pinned release into a virtual environment (GitHub-hosted Linux only)")
    i.add_argument("policy")
    i.add_argument("--venv", required=True)
    i.add_argument("--lock", default=str(LOCK_FILE))
    args = ap.parse_args(argv)
    from darkfactory.router import PolicyError, load_policy
    if args.cmd == "install":
        return install(args.policy, venv=args.venv, lock=args.lock)
    try:
        policy = load_policy(args.policy)
    except PolicyError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.cmd == "wanted":
        return 0 if approved_providers(policy) else 1
    providers = [p for p in policy.providers.values() if p.cli == "freehand"]
    if not providers:
        print("the policy declares no Freehand provider")
        return 0
    bad = [b for p in providers for b in lock_problems(Path(args.lock).read_text(encoding="utf-8"), p.version, p.sha256)]
    for b in bad:
        print(b)
    print("lock: consistent with the policy's pin" if not bad else f"lock: {len(bad)} problem(s)")
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
