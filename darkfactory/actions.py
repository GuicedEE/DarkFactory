"""Helpers for the reusable GitHub Actions workflow (DarkFactory#13, docs/actions.md).

The workflow YAML only wires steps together; the logic that decides things lives here so it can be unit-tested:

* :func:`preflight` names every missing tool, secret, input and file for one stage of the job, as :class:`Problem` values.
* :func:`render_blocked_comment` renders the Blocked-style comment (Attempted, Stopped by, Needed) for a set of problems.
* :func:`report` turns problems into a step summary, annotations, a ``DF_BLOCKED`` marker for later steps and, when a
  tracking issue is configured, one Blocked comment (never repeated for the same problems).
* :func:`sandbox_selftest` runs a minimal bubblewrap command and records the exact command, exit code and output.
* :func:`check_workflow` and :func:`check_caller` check the invariants of the workflow files from their text.

No secret value is ever read, printed or written here: a secret is passed in as a presence flag (``DF_HAS_*``) or, in
the executor step that already holds it, checked for being non-empty. Python 3.11+, standard library only.

Command line (run from a DarkFactory checkout)::

    python -m darkfactory.actions preflight --stage pre|tools|executor     exit 0 ok, 3 blocked (reported), 2 bad use
    python -m darkfactory.actions sandbox-selftest                         exit 0 ok or informational, 3 blocked
    python -m darkfactory.actions check FILE [--caller]                    exit 0 ok, 1 violations
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Mapping

from darkfactory.executor import BYPASS_ARGS

BLOCKED_EXIT = 3
STAGES = ("pre", "tools", "executor")
# Every secret the workflow may name. Anything else, or `secrets: inherit`, is refused by check_workflow/check_caller.
APP_SECRETS = {"DARK_FACTORY_APP_ID": "DF_HAS_APP_ID", "DARK_FACTORY_APP_PRIVATE_KEY": "DF_HAS_APP_KEY"}
CODEX_AUTH_SECRETS = {"api-key": "CODEX_API_KEY", "access-token": "CODEX_ACCESS_TOKEN"}
ALLOWED_SECRETS = (*APP_SECRETS, *CODEX_AUTH_SECRETS.values(), "GITHUB_TOKEN")
TOOLS_PRE = ("git", "gh", "node", "npm")
TOOLS_AFTER_INSTALL = ("codex", "bwrap")
MIN_PYTHON = (3, 11)
# Repository variables the workflow may read (a variable is not a secret, but the set is still closed).
ALLOWED_VARS = ("DARK_FACTORY_RUNNER_LABELS", "DARK_FACTORY_PAUSED", "DARK_FACTORY_CODEX_AUTH")
MARKER = "dark-factory:actions-blocked"
# Strings that must never appear in a workflow file: the bypass flags of executor.BYPASS_ARGS plus the other spellings.
FORBIDDEN_STRINGS = tuple(dict.fromkeys((*BYPASS_ARGS, "--dangerously", "--yolo", "--full-auto", "danger-full-access",
                                         "bypassPermissions", "gh pr create", "gh pr merge", "hub pull-request")))

# The exact command that is tried. These are the namespaces Codex's bubblewrap sandbox needs; --unshare-net is the one
# whose loopback set-up fails with "RTM_NEWADDR: Operation not permitted" on a runner that restricts user namespaces.
SELFTEST_ARGV = ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev",
                 "--proc", "/proc", "true"]
USERNS_SYSCTL = "kernel.apparmor_restrict_unprivileged_userns"


@dataclass(frozen=True)
class Problem:
    """One thing that stops the job. ``kind`` is tool, secret, input, file or sandbox; ``name`` is what to fix."""
    kind: str
    name: str
    detail: str

    def line(self) -> str:
        return f"{self.kind} `{self.name}`: {self.detail}"


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() == "true"


def _sudo_noninteractive() -> bool:
    try:
        return subprocess.run(["sudo", "-n", "true"], capture_output=True, stdin=subprocess.DEVNULL, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def preflight(env: Mapping[str, str], which: Callable[[str], str | None] = shutil.which, stage: str = "pre",
              exists: Callable[[str], bool] = os.path.exists, python_version: tuple[int, int] | None = None,
              sudo_works: Callable[[], bool] | None = None) -> list[Problem]:
    """The problems of one stage, in a stable order; an empty list means the stage may continue.

    ``pre`` (before the App token is minted): inputs, the two App secrets as ``DF_HAS_APP_ID``/``DF_HAS_APP_KEY`` flags
    that say ``true`` when the secret is set, and the toolchain a runner needs before anything is installed: git, gh,
    node, npm, Python 3.11 or later (``python_version``, default: this interpreter) and, only when the job will use it,
    sudo: it is needed when ``bwrap`` is not installed yet (the install step runs ``sudo apt-get``) or when
    ``DF_RELAX_USERNS`` is ``true`` (the sysctl step). ``sudo_works`` (default: not asked) says whether ``sudo -n true``
    succeeds, so a sudo that wants a password is named too. Every missing tool is named, so a self-hosted runner that
    lacks one is reported before any issue starts.
    ``tools`` (after the Codex CLI and bubblewrap are installed): codex and bwrap on PATH, and the routing policy and plan
    files named by ``DF_ROUTING_PATH`` and ``DF_PLAN_PATH`` (the plan is optional).
    ``executor`` (inside the step that holds the credentials): the secret selected by the authentication mode is set
    and not blank. The value is not printed or returned.

    When an *approved* route of the routing policy uses Freehand (DarkFactory#22), ``tools`` also names what stops it: a
    runner that is not an ephemeral GitHub-hosted Linux one (kind ``runner``), a missing or different Freehand than the pinned
    one, or a hash lock that does not match the pin (:func:`darkfactory.freehand_executor.preflight_problems`). A policy
    that does not use Freehand, or cannot be read here, adds nothing.
    """
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; use one of {', '.join(STAGES)}")
    problems: list[Problem] = []
    if stage == "pre":
        if not (env.get("DF_BOARD") or "").strip().isdigit():
            problems.append(Problem("input", "board", "the project number must be a positive integer"))
        if not (env.get("DF_BOARD_OWNER") or "").strip():
            problems.append(Problem("input", "board-owner", "the organisation or user that owns the board is empty"))
        if not (env.get("DF_DARKFACTORY_REF") or "").strip():
            problems.append(Problem("input", "darkfactory-ref", "empty: pass the full 40-character commit SHA of DarkFactory that the caller pins "
                                                                 "this workflow at (there is no branch default, docs/actions.md#refreshing-the-pins)"))
        for secret, flag in APP_SECRETS.items():
            if not _truthy(env.get(flag)):
                problems.append(Problem("secret", secret, "not set for this workflow; the GitHub App installation token cannot be minted without it"))
        for tool in TOOLS_PRE:
            if not which(tool):
                problems.append(Problem("tool", tool, "not found on PATH"))
        version = python_version if python_version is not None else tuple(sys.version_info[:2])
        if tuple(version) < MIN_PYTHON:
            problems.append(Problem("tool", "python", f"Python {version[0]}.{version[1]} is too old; the factory needs "
                                                       f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]} or later"))
        needs_sudo = not which("bwrap") or _truthy(env.get("DF_RELAX_USERNS"))
        if needs_sudo:
            why = "to install bubblewrap" if not which("bwrap") else "to relax the user namespace restriction"
            if not which("sudo"):
                problems.append(Problem("tool", "sudo", f"not found on PATH, and the job needs it {why}"))
            elif sudo_works is not None and not sudo_works():
                problems.append(Problem("tool", "sudo", f"needs a password (`sudo -n true` failed), and the job needs it {why}"))
    elif stage == "tools":
        for tool in TOOLS_AFTER_INSTALL:
            if not which(tool):
                problems.append(Problem("tool", tool, "not found on PATH after the install step"))
        routing = (env.get("DF_ROUTING_PATH") or "").strip()
        if not routing:
            problems.append(Problem("input", "routing-policy", "no routing policy path given"))
        elif not exists(routing):
            problems.append(Problem("file", routing, "the routing policy file does not exist in the checked out repository"))
        plan = (env.get("DF_PLAN_PATH") or "").strip()
        if plan and not exists(plan):
            problems.append(Problem("file", plan, "the plan file does not exist in the checked out repository"))
        if routing and exists(routing):
            problems += [Problem(k, n, d) for k, n, d in freehand_problems(routing, env, which)]
    else:
        mode = env.get("DF_CODEX_AUTH", "api-key")
        secret = CODEX_AUTH_SECRETS.get(mode)
        if secret is None:
            problems.append(Problem("input", "codex-auth", "expected api-key or access-token"))
        elif not (env.get(secret) or "").strip():
            problems.append(Problem("secret", secret, "not set for this workflow; the Codex executor cannot log in without it"))
    return problems


def _freehand_policy(path: str):
    """The routing policy at ``path`` when it loads, else ``None`` (the orchestrator refuses an invalid policy itself)."""
    try:
        from darkfactory.router import load_policy
        return load_policy(path)
    except Exception:
        return None


def freehand_problems(routing: str, env: Mapping[str, str], which: Callable[[str], str | None] = shutil.which) -> list[tuple[str, str, str]]:
    """``(kind, name, detail)`` of what stops an approved Freehand route in this job; empty when none uses it."""
    policy = _freehand_policy(routing)
    if policy is None:
        return []
    from darkfactory import freehand_executor as fh
    return fh.preflight_problems(policy, env, which)


def freehand_status(env: Mapping[str, str], which: Callable[[str], str | None] = shutil.which) -> list[str]:
    """The Freehand install and key status lines for the log (never a key value), from the policy at ``DF_ROUTING_PATH``."""
    path = (env.get("DF_ROUTING_PATH") or "").strip()
    policy = _freehand_policy(path) if path and os.path.exists(path) else None
    if policy is None:
        return []
    from darkfactory import freehand_executor as fh
    return fh.status_lines(policy, env, which)


def render_blocked_comment(problems: list[Problem], *, board: str | int = "", stage: str = "pre", run_url: str = "",
                           repository: str = "") -> str:
    """The Blocked-style comment (Attempted, Stopped by, Needed), with a marker so it is posted once per problem set."""
    names = ",".join(sorted(p.name for p in problems))
    lines = [f"<!-- {MARKER} board={board} problems={names} -->", "Blocked: the Dark Factory workflow stopped before it started any work.", "",
             "**Attempted:** the reusable `drive-board` workflow started"
             + (f" for board {board}" if board != "" else "") + (f" in {repository}" if repository else "")
             + f" and ran its `{stage}` preflight.", "", "**Stopped by:**"]
    lines += [f"- {p.line()}" for p in problems]
    lines += ["", "**Needed (maintainer):** create or correct the items above; the workflow never creates secrets, variables or "
              "permissions itself. See docs/actions.md in GuicedEE/DarkFactory for the exact names and where they go."]
    if run_url:
        lines += ["", f"Run: {run_url}"]
    lines += ["", "The next event or poll picks the work up again once this is fixed. Nothing was changed on the board."]
    return "\n".join(lines)


def _run_gh(args: list[str]) -> str:
    r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()[:200]}")
    return r.stdout


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)


def report(problems: list[Problem], env: Mapping[str, str], *, stage: str, gh: Callable[[list[str]], str] = _run_gh,
           out: Callable[[str], None] = print) -> int:
    """Report ``problems`` and return the exit code: 0 for none, :data:`BLOCKED_EXIT` for a reported block.

    A block is not a failure: it writes the step summary, an error annotation per problem, ``ok=false`` to
    ``GITHUB_OUTPUT`` and ``DF_BLOCKED=true`` to ``GITHUB_ENV`` so later steps are skipped, and posts one Blocked comment
    on ``DF_TRACKING_ISSUE`` in ``DF_REPOSITORY`` when both are set and this is not a dry run. The same comment is not posted twice. A failure to
    comment is a warning, never an error."""
    _append(env.get("GITHUB_OUTPUT"), f"ok={'false' if problems else 'true'}\n")
    if not problems:
        out(f"preflight {stage}: ok")
        return 0
    for p in problems:
        out(f"::error title=Dark Factory blocked ({stage})::{p.line()}")
    run_url = env.get("DF_RUN_URL", "")
    board = env.get("DF_BOARD", "")
    body = render_blocked_comment(problems, board=board, stage=stage, run_url=run_url, repository=env.get("DF_REPOSITORY", ""))
    _append(env.get("GITHUB_STEP_SUMMARY"), "## Dark Factory is blocked\n\n" + body.split("\n", 1)[1] + "\n")
    _append(env.get("GITHUB_ENV"), "DF_BLOCKED=true\n")
    if _truthy(env.get("DF_DRY_RUN")):
        out("dry run: tracking issue not changed; see the step summary")
        return BLOCKED_EXIT
    repo, issue = (env.get("DF_REPOSITORY") or "").strip(), (env.get("DF_TRACKING_ISSUE") or "").strip()
    if repo and issue.isdigit():
        marker = body.split("\n", 1)[0]
        try:
            if marker in gh(["issue", "view", issue, "--repo", repo, "--json", "comments", "--jq", ".comments[].body"]):
                out(f"a Blocked comment for these problems is already on {repo}#{issue}; not posting another")
            else:
                gh(["issue", "comment", issue, "--repo", repo, "--body", body])
                out(f"posted a Blocked comment on {repo}#{issue}")
        except (RuntimeError, OSError) as exc:
            out(f"::warning title=Dark Factory::could not post the Blocked comment on {repo}#{issue}: {exc}")
    else:
        out("no tracking issue configured; the problems are in the step summary only")
    return BLOCKED_EXIT


# -- sandbox self-test --------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SelfTest:
    ok: bool
    argv: list[str]
    returncode: int | None
    output: str
    facts: dict[str, str]

    def render(self) -> str:
        lines = ["Command: " + " ".join(self.argv),
                 "Exit code: " + ("not run" if self.returncode is None else str(self.returncode)),
                 "Output: " + (self.output.strip() or "(none)")]
        lines += [f"{k}: {v}" for k, v in self.facts.items()]
        lines.append("Result: " + ("bubblewrap can create the namespaces Codex needs" if self.ok else "bubblewrap FAILED"))
        return "\n".join(lines)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return "unavailable"


def sandbox_facts(read: Callable[[str], str] = _read) -> dict[str, str]:
    """Facts that explain a result: the OS, the kernel and the AppArmor user-namespace switch."""
    os_release = read("/etc/os-release")
    m = re.search(r'^PRETTY_NAME="?([^"\n]*)"?', os_release, re.M)
    return {"OS": m.group(1) if m else os_release, "Kernel": read("/proc/sys/kernel/osrelease"),
            USERNS_SYSCTL: read("/proc/sys/" + USERNS_SYSCTL.replace(".", "/"))}


def sandbox_selftest(run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run,
                     which: Callable[[str], str | None] = shutil.which, facts: Callable[[], dict[str, str]] = sandbox_facts) -> SelfTest:
    """Run the smallest bubblewrap command that needs what the Codex sandbox needs and record exactly what happened."""
    info = facts()
    if not which("bwrap"):
        return SelfTest(False, list(SELFTEST_ARGV), None, "bwrap is not on PATH", info)
    try:
        r = run(SELFTEST_ARGV, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return SelfTest(False, list(SELFTEST_ARGV), None, f"{type(exc).__name__}: {exc}", info)
    return SelfTest(r.returncode == 0, list(SELFTEST_ARGV), r.returncode, (r.stdout or "") + (r.stderr or ""), info)


def selftest_problem(result: SelfTest) -> Problem:
    return Problem("sandbox", "bubblewrap",
                   "the Codex sandbox cannot start on this runner: "
                   + (result.output.strip().splitlines() or ["no output"])[-1][:200]
                   + f". Maintainer decision: set `relax-userns-restriction: true` on the workflow call (it runs `sudo sysctl -w {USERNS_SYSCTL}=0` "
                     "on the ephemeral runner) or use a runner image that allows unprivileged user namespaces. No work was started.")


# -- workflow invariants -------------------------------------------------------------------------------------------------

def _job_span(text: str, job: str) -> tuple[int, int]:
    """(first line, line after the last) of one job (``  job:`` up to the next job); (0, 0) when there is no such job."""
    lines = text.splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if re.match(rf"^  {re.escape(job)}:\s*$", l))
    except StopIteration:
        return 0, 0
    return start, next((i for i in range(start + 1, len(lines)) if re.match(r"^  [\w-]+:\s*$", lines[i])), len(lines))


def _job_block(text: str, job: str) -> str:
    start, end = _job_span(text, job)
    return "\n".join(text.splitlines()[start:end])


def _steps(text: str, job: str = "drive") -> tuple[str, list[str]]:
    """(the text before the ``steps:`` of ``job``, one text block per step of that job)."""
    lines = text.splitlines()
    first, end = _job_span(text, job)
    try:
        start = next(i for i in range(first, end) if re.match(r"^\s{4}steps:\s*$", lines[i]))
    except StopIteration:
        return text, []
    head, blocks, current = "\n".join(lines[:start]), [], []
    for l in lines[start + 1:end]:
        if re.match(r"^\s{6}-\s", l):
            if current:
                blocks.append("\n".join(current))
            current = [l]
        elif current:
            current.append(l)
    if current:
        blocks.append("\n".join(current))
    return head, blocks


_MAPPING_LINE = re.compile(r"^\s+(" + "|".join((*APP_SECRETS, *CODEX_AUTH_SECRETS.values()))
                           + r"):\s*\$\{\{\s*(secrets|vars)\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}\s*$", re.M)


def secret_mapping(text: str) -> dict[str, tuple[str, str]]:
    """How a caller maps the reusable workflow's credentials to its own names (DarkFactory#16):
    ``{"DARK_FACTORY_APP_ID": ("vars", "GUICED_AGENT_APP_ID"), ...}``. Only known workflow names are read, and only
    from lines of the form ``NAME: ${{ secrets.X }}`` or ``NAME: ${{ vars.X }}``. Names only: no value is involved."""
    return {m.group(1): (m.group(2), m.group(3)) for m in _MAPPING_LINE.finditer(text)}


FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)", re.M)


def unpinned_uses(text: str) -> list[str]:
    """One message per ``uses:`` reference that is not pinned to a full 40-character commit SHA (DarkFactory#17).

    A tag (``@v4``), a branch (``@master``), a short SHA, a reference with no ``@`` and an upper-case SHA all fail: only
    a tag or branch that someone can move is mutable, and a short SHA can be made ambiguous. Exempt, with the reason: a
    local ``./`` path (it is part of the repository at the commit that is running, so it cannot move independently of
    it) and a ``docker://`` reference (an image reference, not a repository ref; this check has no commit to compare)."""
    bad: list[str] = []
    for m in _USES.finditer(text):
        use = m.group(1).strip("'\"")
        if use.startswith("./") or use.startswith("docker://"):
            continue
        _name, at, ref = use.partition("@")
        if not at or not ref:
            kind = "has no `@ref`"
        elif FULL_SHA.match(ref):
            continue
        elif re.fullmatch(r"[0-9a-fA-F]{40}", ref):
            kind = f"is pinned to the SHA `{ref}` in upper case (use the lower-case form `git rev-parse` prints)"
        elif re.fullmatch(r"[0-9a-fA-F]{7,39}", ref):
            kind = f"is pinned to the short SHA `{ref}`"
        elif re.fullmatch(r"v?\d+(\.\d+)*[\w.+-]*", ref):
            kind = f"is pinned to the tag `{ref}`"
        else:
            kind = f"is pinned to the branch or tag `{ref}`"
        bad.append(f"`uses: {use}` {kind}, not a full 40-character commit SHA (pin the SHA and keep the tag in a trailing "
                   "comment, docs/actions.md#refreshing-the-pins; local `./` paths and `docker://` references are exempt)")
    return bad


def _common(text: str, extra_secrets: tuple[str, ...] = (), extra_vars: tuple[str, ...] = (), allow_unpinned: bool = False) -> list[str]:
    bad: list[str] = [] if allow_unpinned else unpinned_uses(text)
    for forbidden in FORBIDDEN_STRINGS:
        if forbidden in text:
            bad.append(f"contains forbidden string {forbidden!r}")
    if re.search(r"^\s*pull_request(_target)?\s*:", text, re.M) or re.search(r"\bon:\s*\[?[^\n]*\bpull_request", text):
        bad.append("has a pull_request trigger")
    if re.search(r"^\s*secrets:\s*inherit\s*$", text, re.M):
        bad.append("uses `secrets: inherit`; name each secret")
    for name in sorted(set(re.findall(r"secrets\.([A-Za-z0-9_]+)", text))):
        if name not in ALLOWED_SECRETS and name not in extra_secrets:
            bad.append(f"references secret {name}, which is not one of {', '.join(ALLOWED_SECRETS)}")
    for name in sorted(set(re.findall(r"\bvars\.([A-Za-z0-9_]+)", text))):
        if name not in ALLOWED_VARS and name not in extra_vars:
            bad.append(f"references variable {name}, which is not one of {', '.join(ALLOWED_VARS)}")
    if not re.search(r"^permissions:\s*$", text, re.M) and not re.search(r"^\s+permissions:\s*$", text, re.M):
        bad.append("declares no `permissions:`")
    if re.search(r"^\s+permissions:\s*write-all", text, re.M):
        bad.append("grants write-all permissions")
    return bad


def _runner_violations(text: str) -> list[str]:
    """The runner selection of DarkFactory#14: a hosted ``choose-runner`` job decides, ``drive`` follows it."""
    bad: list[str] = []
    choose = _job_block(text, "choose-runner")
    drive = _job_block(text, "drive")
    if not choose:
        return ["has no `choose-runner` job"]
    if not re.search(r"^    runs-on:\s*ubuntu-latest\s*$", choose, re.M):
        bad.append("the `choose-runner` job must run on a GitHub-hosted runner (`runs-on: ubuntu-latest`)")
    if not re.search(r"^    outputs:\s*$", choose, re.M) or "runs-on:" not in choose.split("outputs:", 1)[-1].split("steps:", 1)[0]:
        bad.append("the `choose-runner` job does not output `runs-on`")
    if not re.search(r"^    needs:\s*(choose-runner|\[\s*choose-runner\s*\])\s*$", drive, re.M):
        bad.append("the `drive` job does not need `choose-runner`")
    if not re.search(r"^    runs-on:\s*\$\{\{\s*fromJSON\(needs\.choose-runner\.outputs\.runs-on\)\s*\}\}\s*$", drive, re.M):
        bad.append("the `drive` job's `runs-on` must be `fromJSON(needs.choose-runner.outputs.runs-on)`")
    if "inputs.runner-labels" in drive:
        bad.append("the `drive` job reads `inputs.runner-labels` itself instead of the choice of `choose-runner`")
    # The token that lists runners is read-only: no write permission may be requested in that job.
    if re.search(r"permission-[\w-]+:\s*write", choose):
        bad.append("the `choose-runner` job asks for a write permission; listing runners needs read only")
    if re.search(r"^    concurrency:", choose, re.M):
        bad.append("the `choose-runner` job must not set a concurrency group (the board's group belongs to `drive`)")
    return bad


def _successor_violations(text: str) -> list[str]:
    """The self re-dispatch of DarkFactory#15: a separate, minimal job, started only on the drive's say-so."""
    bad: list[str] = []
    successor = _job_block(text, "successor")
    drive = _job_block(text, "drive")
    if not successor:
        return ["has no `successor` job"]
    if not re.search(r"^    needs:\s*drive\s*$", successor, re.M):
        bad.append("the `successor` job does not need `drive`")
    if not re.search(r"^    if:\s*needs\.drive\.outputs\.dispatch == 'true'\s*$", successor, re.M):
        bad.append("the `successor` job must run only when `needs.drive.outputs.dispatch == 'true'`")
    if not re.search(r"^    permissions:\n      contents: read\n      actions: write(?=\n    \S)", successor, re.M):
        bad.append("the `successor` job must hold exactly `contents: read` and `actions: write`")
    if not re.search(r"^    runs-on:\s*ubuntu-latest\s*$", successor, re.M):
        bad.append("the `successor` job must run on a GitHub-hosted runner")
    if re.search(r"^    concurrency:", successor, re.M):
        bad.append("the `successor` job must not set a concurrency group (the board's group belongs to `drive`)")
    for secret in CODEX_AUTH_SECRETS.values():
        if secret in successor:
            bad.append(f"the `successor` job must not see {secret}")
    writes = re.findall(r"permission-([\w-]+):\s*write", successor)
    if writes != ["actions"]:
        bad.append(f"the `successor` token may ask for `actions: write` only, not {writes}")
    if re.search(r"actions:\s*write|permission-actions", drive):
        bad.append("the `drive` job, which runs the executor, must not hold `actions: write`")
    if "darkfactory.drive dispatch" not in successor:
        bad.append("the `successor` job does not run `python3 -m darkfactory.drive dispatch`")
    return bad


def check_workflow(text: str) -> list[str]:
    """Violations of the reusable workflow's invariants (empty list: none). Text checks only, no YAML parser needed."""
    bad = _common(text)
    if not re.search(r"^\s*workflow_call:\s*$", text, re.M):
        bad.append("is not a `workflow_call` workflow")
    groups = re.findall(r"^\s*group:\s*(.+)$", text, re.M)
    if len(re.findall(r"^\s*concurrency:", text, re.M)) != 1 or len(groups) != 1:
        bad.append("must have exactly one `concurrency:` with one `group:`")
    elif "inputs.board" not in groups[0]:
        bad.append("the concurrency group is not keyed by the board input")
    if not re.search(r"^\s*cancel-in-progress:\s*false\s*$", text, re.M):
        bad.append("concurrency must set `cancel-in-progress: false`")
    if re.search(r"^\s*cancel-in-progress:\s*(?!false\b)\S", text, re.M):
        bad.append("concurrency cancels runs in progress")
    bad += _runner_violations(text)
    bad += _successor_violations(text)
    if re.search(r"^\s+app-id:", text, re.M):
        bad.append("passes the deprecated `app-id` input to create-github-app-token; use `client-id` (DARK_FACTORY_APP_ID holds the App's client id)")
    head, steps = _steps(text)
    if not steps:
        bad.append("has no steps")
    for secret in CODEX_AUTH_SECRETS.values():
        env_value = f"secrets.{secret}"
        if secret == CODEX_AUTH_SECRETS["access-token"]:
            env_value = f"inputs.codex-auth == 'access-token' && {env_value} || ''"
        holders = [s for s in steps if secret in s]
        if len(holders) != 1:
            bad.append(f"{secret} must appear in exactly one step (found {len(holders)})")
        elif not re.search(r"^\s{8}id:\s*executor\s*$", holders[0], re.M):
            bad.append(f"{secret} appears in a step other than the one with `id: executor`")
        elif not re.search(rf"^\s{{10}}{secret}:\s*\$\{{\{{\s*{re.escape(env_value)}\s*\}}\}}\s*$", holders[0], re.M):
            bad.append(f"the executor step does not pass {secret} in its own `env:`")
        for line in head.splitlines():
            if secret in line and not re.match(rf"^\s{{6}}{secret}:\s*$", line):
                bad.append(f"{secret} is used outside the workflow_call declaration and the executor step: {line.strip()}")
    default = re.search(r"^      darkfactory-ref:\s*\n(?:        .*\n)*?        default:\s*(.*?)\s*$", text, re.M)
    if not default or default.group(1) not in ('""', "''"):
        bad.append("the `darkfactory-ref` input must default to an empty string (no branch default; preflight names the empty value)")
    return bad


def check_caller(text: str, allow_unpinned: bool = False) -> list[str]:
    """Violations of the caller template's invariants. A caller may map workflow credentials to differently named
    repository secrets or variables (``secret_mapping``); exactly those mapped names are allowed, nothing else. Every ``uses:`` must be
    a full commit SHA and the ``darkfactory-ref`` input must be the same ref as the reusable workflow's (DarkFactory#17);
    ``allow_unpinned`` (``adopt init --allow-unpinned``) lifts the SHA requirement only, never the match."""
    mapped = secret_mapping(text)
    bad = _common(text, tuple(n for k, n in mapped.values() if k == "secrets"), tuple(n for k, n in mapped.values() if k == "vars"), allow_unpinned)
    for needed in ("issues:", "schedule:", "workflow_dispatch:"):
        if not re.search(rf"^\s*{needed}", text, re.M):
            bad.append(f"has no `{needed}` trigger")
    for event in ("opened", "edited", "labeled", "reopened", "closed"):
        if not re.search(rf"\b{event}\b", text):
            bad.append(f"does not handle the issue event {event!r}")
    if not re.search(r"^\s*-\s*cron:\s*['\"]?\S", text, re.M):
        bad.append("has no cron schedule")
    if not re.search(r"uses:\s*\S*drive-board\.yml@\S+", text):
        bad.append("does not call drive-board.yml at a ref")
    else:
        called = re.search(r"uses:\s*\S*drive-board\.yml@([^\s#]+)", text).group(1)
        given = re.search(r"^\s+darkfactory-ref:\s*['\"]?([^\s#'\"]+)", text, re.M)
        if not given:
            bad.append("does not pass `darkfactory-ref:` (the reusable workflow has no default; it must be the same SHA as the `uses:` ref)")
        elif given.group(1) != called:
            bad.append(f"`darkfactory-ref: {given.group(1)}` differs from the reusable workflow ref `{called}`; they must be the same")
    if re.search(r"^\s*concurrency:", text, re.M):
        bad.append("sets its own `concurrency:` (the reusable workflow owns the one group per board; a second group of the "
                   "same name deadlocks)")
    if not re.search(r"^permissions:\n  contents: read\n  issues: write\n  actions: write\s*$", text, re.M):
        bad.append("must declare exactly `contents: read`, `issues: write` and `actions: write` (the last is for the successor dispatch)")
    for name in ("generation", "runner-mode", "dry-run"):
        if not re.search(rf"^      {name}:\s*$", text.split("jobs:", 1)[0], re.M):
            bad.append(f"the workflow_dispatch trigger must declare the input `{name}`, which a successor run is dispatched with")
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m darkfactory.actions", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pf = sub.add_parser("preflight", help="report missing tools, secrets, inputs and files by name")
    pf.add_argument("--stage", choices=STAGES, required=True)
    sub.add_parser("sandbox-selftest", help="try the bubblewrap command the Codex sandbox needs and print the exact result")
    ck = sub.add_parser("check", help="check a workflow file's invariants")
    ck.add_argument("file")
    ck.add_argument("--caller", action="store_true", help="the file is the caller template")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    if args.cmd == "preflight":
        rc = report(preflight(os.environ, stage=args.stage, sudo_works=_sudo_noninteractive), os.environ, stage=args.stage)
        if args.stage in ("tools", "executor"):
            for line in freehand_status(os.environ):
                print(f"::warning title=Dark Factory::{line}" if line.startswith("warning:") else line)
        return rc
    if args.cmd == "sandbox-selftest":
        result = sandbox_selftest()
        print(result.render())
        _append(os.environ.get("GITHUB_STEP_SUMMARY"), "## Codex sandbox self-test\n\n```text\n" + result.render() + "\n```\n")
        if result.ok:
            _append(os.environ.get("GITHUB_OUTPUT"), "ok=true\n")
            return 0
        if _truthy(os.environ.get("DF_DRY_RUN")):
            print("::warning title=Dark Factory::the sandbox self-test failed; this is a dry run, so it only reports it")
            return 0
        return report([selftest_problem(result)], os.environ, stage="sandbox")
    with open(args.file, encoding="utf-8") as fh:
        text = fh.read()
    violations = (check_caller if args.caller else check_workflow)(text)
    for v in violations:
        print(f"{args.file}: {v}")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
