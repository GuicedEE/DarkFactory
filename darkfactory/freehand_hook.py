"""The ``pre_bash`` hook of a Freehand run (DarkFactory#22, docs/freehand.md). Standard library only; run as a script.

Freehand has no sandbox and asks nothing before a command runs, but it does show every command to a ``pre_bash`` hook in the
user's ``config.json`` first, and a non-zero exit refuses the command and hands the printed reason back to the model. The
executor (:mod:`darkfactory.freehand_executor`) installs this file as that hook, so the refusals below hold for the whole run.

What it refuses: ``gh``, the git commands that write or reach the network (the trusted delivery step commits and pushes, the
run is never asked to), and the paths where credentials sit (the GitHub CLI's and git's stored logins, SSH and cloud keys,
Freehand's own ``auth.json`` and the environment of other processes).

What it is not: a boundary. It matches the text of the command, so a model that is determined (or steered by a hostile
issue or file) can write the same thing another way, for example through ``python -c``. It stops a well-meaning run from
doing what its brief forbids, and it leaves a clear refusal in the transcript. The boundary is the runner (an ephemeral
GitHub-hosted VM) and the minimal environment the executor starts Freehand with.

Run it with ``python -I`` so the script's own directory (which holds modules named like the standard library's) is not on the
import path.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

GIT_BLOCKED = frozenset({"commit", "push", "pull", "fetch", "clone", "remote", "config", "credential", "tag", "update-ref",
                         "am", "cherry-pick", "rebase", "merge", "submodule", "worktree", "filter-branch", "send-pack"})
_BOUNDARY = frozenset({";", "&&", "||", "|", "&", "(", ")", "\n"})
_GH = re.compile(r"(?:^|[;&|(){}`\s])(?:\S*/)?gh(?:\.exe)?(?=\s|$)")
_CREDENTIAL_PATHS = re.compile(
    r"\.config/gh\b|hosts\.ya?ml\b|\.git-credentials|(?:^|[/\s'\"=])\.netrc\b|(?:^|[/\s'\"=])_netrc\b|\.ssh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)\b"
    r"|\bauth\.json\b|\.aws\b|\.gnupg\b|\.npmrc\b|\.pypirc\b|/proc/(?:self|thread-self|\d+|\*)/(?:environ|mem|maps)\b",
    re.I)


def _tokens(command: str) -> list[str]:
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:                      # unbalanced quotes: fall back to a plain split rather than let a command through
        return command.split()


def blocked_reason(command: str) -> str | None:
    """Why this command is refused, or ``None`` when it may run."""
    if _GH.search(command):
        return ("refused: this run has no GitHub access. Do not run `gh`; leave your edits in the working tree. The executor "
                "delivers the files and the orchestrator reports on the issue.")
    tokens = _tokens(command)
    for i, tok in enumerate(tokens):
        if os.path.basename(tok) not in ("git", "git.exe"):
            continue
        for nxt in tokens[i + 1:i + 8]:
            if nxt in _BOUNDARY:
                break
            if nxt in GIT_BLOCKED:
                return (f"refused: `git {nxt}` is not available to this run. Do not commit, push, pull, fetch or change git "
                        "configuration; leave your edits uncommitted in the working tree, the executor delivers them.")
    if _CREDENTIAL_PATHS.search(command):
        return ("refused: this command names a place where credentials are kept (stored logins, SSH or cloud keys, an auth "
                "file or another process's environment). This run has no credentials to use; do not look for any.")
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        command = event.get("command") if isinstance(event, dict) else None
    except (ValueError, OSError):
        print("refused: the hook could not read the command, so it did not let it run", file=sys.stderr)
        return 2
    if not isinstance(command, str):
        print("refused: the hook was given no command, so it did not let anything run", file=sys.stderr)
        return 2
    reason = blocked_reason(command)
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
