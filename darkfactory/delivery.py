"""Trusted delivery for a run whose subagent cannot write ``.git`` (DarkFactory#19, docs/orchestrate.md).

The Codex ``workspace-write`` sandbox keeps ``.git`` read-only (the evidence is on DarkFactory#8): a Codex subagent can edit
files, run its checks and use ``gh``, but it cannot ``git add``, ``git commit`` or push. For such a run the executor does
the git work itself, after the subagent has exited and outside its sandbox. :func:`deliver` is that step:

1. list the changed and untracked files of the clone (``git status --porcelain -z``);
2. refuse the whole delivery, naming each file, when any of them is outside the issue's allowed paths, inside a read-only
   path, under ``.git``, ``.codex``, ``.agents`` or ``.freehand``, or has a secret-looking name. Nothing is staged then and the clone is kept;
3. otherwise stage exactly those files, commit them with the request's message and co-author line, ``git pull --rebase``,
   ``git push origin HEAD:<branch>`` (never forced, a rejected push is rebased and retried) and verify that
   ``origin/<branch>`` is the commit that was pushed.

The result is a :class:`Delivery`; the executor puts it in ``RunResult.details["delivery"]`` and the pushed commit in
``details["head_sha"]``. The Claude executor does not use this module: a Claude subagent commits and pushes itself.

Python 3.11+, standard library only.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

PUSHED, NO_CHANGE, REFUSED, FAILED = "pushed", "no-change", "refused", "failed"

# Directories that never reach a commit, at any depth: the repository itself and the agents' own state.
FORBIDDEN_DIRS = (".git", ".codex", ".agents", ".freehand")
# Directories whose contents look like credentials.
SECRET_DIRS = ("keys", ".ssh", ".aws", ".gnupg")
_SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*", "id_dsa*",
                 "id_ecdsa*", "id_ed25519*", ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials", "credentials",
                 "credentials.*", "*.secret", "*.secrets", "secrets.*", "auth.json", "*.tfvars", "*.kdbx")
_ENV_TEMPLATE = re.compile(r"^\.env\.(?:example|sample|template|dist)$", re.I)
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
PUSH_TRIES = 3
DEFAULT_IDENTITY = ("Dark Factory", "dark-factory@users.noreply.github.com")


@dataclass
class Delivery:
    status: str                       # pushed | no-change | refused | failed
    reason: str = ""                  # why it was refused or failed; names the files
    files: list[str] = field(default_factory=list)       # committed (pushed), or the offending files (refused)
    head_sha: str | None = None       # the pushed commit, verified on origin
    branch: str = ""
    base_sha: str = ""
    problems: list[dict] = field(default_factory=list)   # refused: [{"file": ..., "why": ...}]

    @property
    def ok(self) -> bool:
        return self.status in (PUSHED, NO_CHANGE)

    def to_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason, "files": list(self.files), "head_sha": self.head_sha,
                "branch": self.branch, "base_sha": self.base_sha, "problems": list(self.problems)}


# ----------------------------------------------------------------------------------------------- paths

def _norm(path: str) -> str:
    p = path.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p


def matches(path: str, patterns: list[str] | tuple[str, ...], root: str | None = None) -> bool:
    """True when ``path`` is covered by one of the allowed-path entries: a file, a directory (trailing ``/`` or, when ``root``
    is given and holds it, an existing directory) or a glob such as ``src/**``. The same ``fnmatch`` semantics as
    :func:`darkfactory.repair.is_protected`, where ``*`` also crosses ``/``."""
    p = _norm(path)
    for raw in patterns:
        g = _norm(raw)
        if not g:
            continue
        if g.endswith("/"):
            g += "**"
        if fnmatchcase(p, g) or (g.endswith("/**") and p == g[:-3]):
            return True
        if root and not any(ch in g for ch in "*?[") and os.path.isdir(os.path.join(root, g)) \
                and (p + "/").startswith(g.rstrip("/") + "/"):
            return True
    return False


def forbidden_reason(path: str) -> str | None:
    """Why this path never reaches a commit (agent state, the repository itself, a credential-looking name), else None."""
    p = _norm(path)
    parts = [x for x in p.split("/") if x]
    for part in parts:
        if part.lower() in FORBIDDEN_DIRS:
            return f"inside `{part}`, which is never committed"
    for part in parts[:-1]:
        if part.lower() in SECRET_DIRS:
            return f"inside `{part}/`, which holds credentials"
    name = parts[-1].lower() if parts else ""
    if _ENV_TEMPLATE.match(name):
        return None
    if any(fnmatchcase(name, pat) for pat in _SECRET_NAMES):
        return "has a secret-looking name"
    return None


def classify(files: list[str], allowed: list[str], read_only: list[str], root: str | None = None) -> list[dict]:
    """The files that may not be committed, each with the reason; empty when every file may."""
    bad: list[dict] = []
    for f in files:
        why = forbidden_reason(f)
        if why is None and matches(f, read_only, root):
            why = "inside a read-only path"
        elif why is None and not matches(f, allowed, root):
            why = "outside the allowed paths"
        if why:
            bad.append({"file": f, "why": why})
    return bad


# ----------------------------------------------------------------------------------------------- git

class _Git:
    def __init__(self, cwd: str, env: dict[str, str]):
        self.cwd, self.env = cwd, env

    def run(self, args: list[str], *, input: str | None = None, check: bool = True,
            config: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
        argv = ["git", "--literal-pathspecs"]
        for c in config:
            argv += ["-c", c]
        r = subprocess.run([*argv, *args], cwd=self.cwd, env=self.env, input=input, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=None if input is not None else subprocess.DEVNULL)
        if check and r.returncode:
            raise _GitFailed(f"git {' '.join(args[:2])} failed: {(r.stderr.strip() or r.stdout.strip())[:400]}")
        return r


class _GitFailed(RuntimeError):
    pass


def changed_files(git: _Git) -> list[str]:
    """Every changed, staged, deleted, renamed and untracked file (each path once, both names of a rename)."""
    out = git.run(["status", "--porcelain", "-z", "--untracked-files=all"]).stdout
    parts = out.split("\0")
    files: list[str] = []
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        files.append(path)
        if "R" in xy or "C" in xy:           # the next token is the original name
            if i < len(parts) and parts[i]:
                files.append(parts[i])
            i += 1
    return sorted(dict.fromkeys(files))


def _has_identity(git: _Git) -> bool:
    return bool(git.run(["config", "--get", "user.email"], check=False).stdout.strip()) and \
        bool(git.run(["config", "--get", "user.name"], check=False).stdout.strip())


def _remote_tip(git: _Git, branch: str) -> str:
    out = git.run(["ls-remote", "origin", f"refs/heads/{branch}"]).stdout.strip()
    return out.split()[0] if out else ""


def commit_text(message: str, co_author: str) -> str:
    text = message.strip()
    if co_author and f"Co-Authored-By: {co_author}" not in text:
        text += f"\n\nCo-Authored-By: {co_author}"
    return text + "\n"


def deliver(*, workdir: str, branch: str, allowed_paths: list[str], read_only_paths: list[str], message: str,
            co_author: str = "", env: dict[str, str] | None = None) -> Delivery:
    """Commit and push what the subagent left in ``workdir``, as described in the module docstring. Never raises for a
    refusal or a git failure: those are returned as a :class:`Delivery` with status ``refused`` or ``failed``."""
    d = Delivery(NO_CHANGE, branch=branch)
    if not _BRANCH.match(branch or "") or ".." in branch:
        return Delivery(FAILED, f"refusing the branch name {branch!r}", branch=branch)
    full_env = {**os.environ, **(env or {}), "GIT_TERMINAL_PROMPT": "0"}
    git = _Git(workdir, full_env)
    try:
        if git.run(["rev-parse", "--is-inside-work-tree"], check=False).stdout.strip() != "true":
            return Delivery(FAILED, f"{workdir} is not a git working tree", branch=branch)
        d.base_sha = git.run(["rev-parse", "HEAD"]).stdout.strip()
        files = changed_files(git)
        if not files:
            return d
        bad = classify(files, allowed_paths, read_only_paths, workdir)
        if bad:
            names = "; ".join(f"{b['file']} ({b['why']})" for b in bad)
            return Delivery(REFUSED, f"{len(bad)} changed file(s) may not be committed: {names}. Nothing was staged, "
                                     "committed or pushed.", files=[b["file"] for b in bad], branch=branch,
                            base_sha=d.base_sha, problems=bad)
        git.run(["add", "-A", "--", *files])
        config = () if _has_identity(git) else (f"user.name={DEFAULT_IDENTITY[0]}", f"user.email={DEFAULT_IDENTITY[1]}")
        git.run(["commit", "-F", "-"], input=commit_text(message, co_author), config=config)
        last = ""
        for _ in range(PUSH_TRIES):
            r = git.run(["pull", "--rebase", "origin", branch], check=False, config=config)
            if r.returncode:
                git.run(["rebase", "--abort"], check=False)
                return Delivery(FAILED, f"`git pull --rebase origin {branch}` failed (a conflict or an unreadable "
                                        f"remote); the commit is kept in the clone, nothing was pushed or forced: "
                                        f"{(r.stderr.strip() or r.stdout.strip())[:300]}", files=files, branch=branch,
                                base_sha=d.base_sha)
            p = git.run(["push", "origin", f"HEAD:{branch}"], check=False)
            if p.returncode == 0:
                break
            last = (p.stderr.strip() or p.stdout.strip())[:300]
        else:
            return Delivery(FAILED, f"`git push origin HEAD:{branch}` was rejected {PUSH_TRIES} times (not forced); the "
                                    f"commit is kept in the clone: {last}", files=files, branch=branch, base_sha=d.base_sha)
        sha = git.run(["rev-parse", "HEAD"]).stdout.strip()
        tip = _remote_tip(git, branch)
        if tip != sha:
            return Delivery(FAILED, f"pushed {sha} but origin/{branch} is {tip or 'not readable'}: not verified",
                            files=files, branch=branch, base_sha=d.base_sha)
        return Delivery(PUSHED, files=files, head_sha=sha, branch=branch, base_sha=d.base_sha)
    except (_GitFailed, OSError) as exc:
        return Delivery(FAILED, f"delivery failed: {exc}", branch=branch, base_sha=d.base_sha)


__all__ = ["Delivery", "PUSHED", "NO_CHANGE", "REFUSED", "FAILED", "classify", "commit_text", "deliver", "forbidden_reason",
           "matches"]
