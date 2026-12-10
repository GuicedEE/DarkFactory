"""Independent scenario verification: run an issue's scenario in a separate clone and record an evidence receipt.

``verify_issue`` clones the owning repository into a fresh directory under ``work_dir``, checks out the pushed
commit, reads ``factory/scenarios/<issue-repo>-<number>/scenario.md``, checks the scenario was not changed after
the revision recorded on the issue, runs every scenario command inside that clone only (with a timeout), compares
the results with the stated observations (success and negative) and posts ONE receipt comment on the issue.

Outcomes (see docs/verify.md):

* ``pass``     every observation met. Receipt posted, status left alone (it is already In Review).
* ``fail``     an observation not met, a command timed out, or the scenario was changed after its recorded
               revision. Receipt posted, status set to In Progress.
* ``blocked``  no scenario and no valid skip, a missing fixture, a denied (protected) command, an observation that
               cannot be checked mechanically, or a clone that cannot be made. Blocked comment plus receipt
               posted, status set to Blocked. Never a pass; no scenario command is run.
* ``skipped``  a valid recorded skip. Its directly-checked items are run; receipt posted marked skipped, status
               left alone.

The verifier writes nothing outside its own clone except the one comment and at most one status change, both
through :class:`darkfactory.ops.Ops`. It never pushes, publishes, deploys or reads secrets. The deny-list in
:func:`check_command` screens scenario commands before anything runs; it is a screen, not a sandbox (see
docs/verify.md for what it does not cover).
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from darkfactory.ops import Ops

DEFAULT_TIMEOUT = 300
TAIL_LINES = 20
TAIL_CHARS = 3000
OUTPUT_CAP = 2_000_000
COMMENT_CAP = 60_000
ALLOWED_VARS = ("SCENARIO_DIR", "CLONE_DIR", "VERIFY_COMMIT")

IN_PROGRESS = "In Progress"
IN_REVIEW = "In Review"
BLOCKED = "Blocked"


# --------------------------------------------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------------------------------------------

@dataclass
class CommandResult:
    exit: int | None
    output: str
    timed_out: bool = False
    error: str = ""


Runner = Callable[[str, Path, dict, int], CommandResult]


@dataclass
class Expect:
    kind: str          # exit | contains | not-contains | matches | not-matches | file-exists | file-missing
    arg: str
    raw: str


@dataclass
class Step:
    """A cell's commands (run in order) and the expectations evaluated on the last command's result."""
    commands: list[str] = field(default_factory=list)
    expects: list[Expect] = field(default_factory=list)
    cwd: str = ""
    none_applicable: bool = False


@dataclass
class Row:
    id: str
    item: str
    main: Step
    negative: Step


@dataclass
class Scenario:
    header: dict[str, str] = field(default_factory=dict)
    rows: list[Row] = field(default_factory=list)
    fixtures: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class Skip:
    rule: str
    items: list[tuple[str, Step]]
    problems: list[str] = field(default_factory=list)


@dataclass
class CmdRecord:
    row: str
    command: str
    exit_text: str
    counts: str
    tail: str


@dataclass
class RowResult:
    id: str
    result: str                     # PASS | FAIL | NOT RUN | N/A
    success: str
    negative: str


@dataclass
class Receipt:
    """What ``verify_issue`` returns. ``markdown`` is the receipt; ``comment`` is the body actually posted (the
    receipt, preceded by the Blocked comment for a blocked outcome). ``status`` is the status the issue is in
    after verification: the one the verifier set when ``status_set`` is true, otherwise the one it left alone."""
    outcome: str                    # pass | fail | blocked | skipped
    markdown: str
    status: str
    status_set: bool = False
    comment: str = ""
    rows: list[RowResult] = field(default_factory=list)
    commands: list[CmdRecord] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    clone: Path | None = None


# --------------------------------------------------------------------------------------------------------------
# Command screening (the protected-command deny-list)
# --------------------------------------------------------------------------------------------------------------

_DELETERS = {"rm", "rmdir", "unlink", "shred", "del", "erase", "rd", "remove-item", "ri", "rimraf", "trash"}
_BUILD_TOOLS = {"mvn", "mvnw", "mvnd", "gradle", "gradlew", "ant", "sbt", "npm", "npx", "yarn", "pnpm", "pip",
                "pip3", "twine", "docker", "podman", "cargo", "dotnet", "nuget", "helm", "terraform", "az", "aws",
                "gcloud", "flyctl", "vercel", "netlify", "firebase", "heroku", "gem", "poetry", "flit", "hatch"}
_PUBLISH_WORDS = {"deploy", "publish", "push", "upload", "login", "logout", "release", "adduser", "promote",
                  "apply", "destroy", "signin"}
_REMOTE_TOOLS = {"ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat", "telnet", "ftp", "tftp"}
_WRAPPERS = {"env", "nohup", "time", "timeout", "nice", "command", "stdbuf", "watch", "ionice", "setsid"}
_NEVER = {"eval", "exec", "sudo", "su", "doas", "runas", "xargs", "source", ".", "powershell", "pwsh", "cmd",
          "wscript", "cscript", "mshta", "printenv"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_GH_READ = {("issue", "view"), ("issue", "list"), ("issue", "status"), ("pr", "view"), ("pr", "list"),
            ("pr", "status"), ("pr", "checks"), ("pr", "diff"), ("repo", "view"), ("repo", "list"),
            ("project", "view"), ("project", "list"), ("project", "field-list"), ("project", "item-list"),
            ("run", "view"), ("run", "list"), ("workflow", "view"), ("workflow", "list")}

_GIT_DENY = re.compile(
    r"\bgit(?:\.exe)?\b[^\n]*?\b(push|send-pack|filter-branch|filter-repo|update-ref|"
    r"remote\s+(?:add|set-url|set-head|rename|remove|rm)|branch\s+(?:-d|-D|--delete)|tag\s+(?:-d|--delete))\b")
_GH_DENY = re.compile(
    r"\bgh(?:\.exe)?\s+(release|auth|secret|variable|ssh-key|gpg-key|codespace|extension|alias|config|label|"
    r"ruleset|cache|"
    r"repo\s+(?:create|delete|edit|archive|unarchive|rename|fork|sync|deploy-key)|"
    r"(?:issue|pr)\s+(?:create|comment|edit|close|reopen|merge|delete|transfer|lock|unlock|review|ready|develop)|"
    r"project\s+(?!view\b|list\b|field-list\b|item-list\b)\w+|"
    r"workflow\s+(?:run|enable|disable)|run\s+(?:rerun|cancel|delete)|"
    r"api\b[^\n]*?(?:\s-X\b|\s--method\b|\s-f\b|\s-F\b|\s--field\b|\s--raw-field\b|\s--input\b))", re.I)
_SECRET = re.compile(
    r"(?i)(\bkeys[/\\]|\.ssh\b|\.gnupg\b|\.aws\b|\.kube\b|\.netrc|\.pgpass|\.npmrc|\.pypirc|\.m2[/\\]settings|"
    r"settings-security\.xml|\.docker[/\\]config|\bid_(?:rsa|ed25519|ecdsa|dsa)\b|\.pem\b|\.p12\b|\.pfx\b|\.jks\b|"
    r"\.keystore\b|\.gpg\b|(?<![\w])\.env\b|credential|\bsecrets?\b|\btokens?\b|passw(?:or)?d|"
    r"private[-_ ]?key|api[-_]?key|GH_TOKEN|GITHUB_TOKEN)")
_PATHLIKE = re.compile(r"^[\w.\-/\\:~+@%$]+$")
_SAFE_DEV = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/stdin", "NUL", "nul"}
_SCRIPT_NAME = re.compile(r"^(deploy|publish|dockerhub-login|push-[\w.-]*website)[\w.-]*$", re.I)
_SCRIPT_EXT = {".ps1", ".sh", ".bat", ".cmd", ".py", ".js", ".rb", ".pl"}
_GOAL = re.compile(r"^(?:[\w.-]+:)?(?:deploy|publish|release|upload|promote)(?::[\w-]+)?$", re.I)


def _split_segments(cmd: str) -> tuple[list[str], list[str], list[str]]:
    """Quote-aware split on ``; & | newline``. Returns (segments, variable names used, problems)."""
    segs: list[str] = []
    cur: list[str] = []
    names: list[str] = []
    problems: list[str] = []
    sq = dq = False
    i, n = 0, len(cmd)

    def dollar(at: int) -> None:
        if cmd.startswith("$(", at):
            problems.append("command substitution `$(...)` cannot be screened")
        else:
            m = re.match(r"\$\{?(\w+)", cmd[at:])
            if m:
                names.append(m.group(1))

    while i < n:
        c = cmd[i]
        if sq:
            cur.append(c)
            sq = c != "'"
        elif c == "\\" and i + 1 < n:
            cur.append(c)
            cur.append(cmd[i + 1])
            i += 1
        elif dq:
            if c == '"':
                dq = False
            elif c == "`":
                problems.append("backtick command substitution cannot be screened")
            elif c == "$":
                dollar(i)
            cur.append(c)
        elif c == "'":
            sq = True
            cur.append(c)
        elif c == '"':
            dq = True
            cur.append(c)
        elif c == "`":
            problems.append("backtick command substitution cannot be screened")
            cur.append(c)
        elif c == "$":
            dollar(i)
            cur.append(c)
        elif c in "<>" and cmd.startswith("(", i + 1):
            problems.append("process substitution cannot be screened")
            cur.append(c)
        elif c in ";\n|" or (c == "&" and (cur[-1:] or [""])[0] not in "<>" and cmd[i + 1:i + 2] != ">"):
            segs.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return [s for s in (x.strip() for x in segs) if s], names, problems


def _inside(clone: Path, token: str) -> bool:
    """Whether a path-like token stays inside the clone (or is a harmless device)."""
    if token in _SAFE_DEV:
        return True
    t = token
    m = re.match(r"^/([A-Za-z])/(.*)$", t)
    if m and os.name == "nt":                       # MSYS style /c/Users/...
        t = f"{m.group(1)}:/{m.group(2)}"
    if t.startswith(("~", "\\\\")):
        return False
    if t.startswith("$"):                            # $SCENARIO_DIR etc. were screened separately
        return ".." not in re.split(r"[\\/]", t)
    base = os.path.normpath(os.path.join(str(clone), t)) if not os.path.isabs(t) and not re.match(r"^[A-Za-z]:[\\/]", t) \
        else os.path.normpath(t)
    root = os.path.normcase(os.path.normpath(str(clone)))
    base = os.path.normcase(base)
    return base == root or base.startswith(root + os.sep)


def _path_candidates(token: str) -> list[str]:
    out = [token]
    if "=" in token:
        out.append(token.split("=", 1)[1])
    return [c for c in out if c and _PATHLIKE.match(c)
            and (c.startswith(("/", "~", "\\", "$")) or re.match(r"^[A-Za-z]:[\\/]", c) or ".." in re.split(r"[\\/]", c))]


def _strip_redirects(tokens: list[str]) -> tuple[list[str], list[str]]:
    kept: list[str] = []
    targets: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        m = re.match(r"^(?:\d*|&)(>>?|<|>\|)(.*)$", t)
        if m:
            rest = m.group(2)
            if rest.startswith("&"):                  # 2>&1
                pass
            elif rest:
                targets.append(rest)
            elif i + 1 < len(tokens):
                targets.append(tokens[i + 1])
                i += 1
        else:
            kept.append(t)
        i += 1
    return kept, targets


def _effective(tokens: list[str]) -> list[str]:
    toks = list(tokens)
    while toks:
        if re.match(r"^[A-Za-z_]\w*=", toks[0]):
            toks = toks[1:]
            continue
        prog = _prog(toks[0])
        if prog in _WRAPPERS:
            toks = toks[1:]
            while toks and (toks[0].startswith("-") or re.match(r"^[A-Za-z_]\w*=", toks[0])
                            or re.match(r"^\d+(\.\d+)?[smhd]?$", toks[0])):
                toks = toks[1:]
            continue
        break
    return toks


def _prog(token: str) -> str:
    name = re.split(r"[\\/]", token)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat)$", "", name)


def check_command(command: str, clone: Path, cwd: str = "", _depth: int = 0) -> list[str]:
    """Reasons ``command`` must not be run, or an empty list. Screens for protected actions: git push and history
    rewrites, gh writes and releases, deploy and publish goals and scripts, force flags, deletion or any path
    outside the clone, reading keys or secrets, and constructs that hide a command from the screen."""
    reasons: list[str] = []

    def deny(msg: str) -> None:
        if msg not in reasons:
            reasons.append(msg)

    if _depth > 3:
        return ["nested shell invocations too deep to screen"]
    if cwd and not _inside(clone, cwd):
        deny(f"working directory {cwd!r} is outside the clone")
    segs, names, problems = _split_segments(command)
    for p in problems:
        deny(p)
    for nm in names:
        if nm not in ALLOWED_VARS and not nm.isdigit():
            deny(f"expansion of ${nm} is not allowed (only {', '.join('$' + v for v in ALLOWED_VARS)})")
    if _SECRET.search(command):
        deny("references keys, credentials, tokens or secrets")
    for seg in segs:
        if _GIT_DENY.search(seg):
            deny(f"protected git action in `{seg}` (push, history rewrite, remote or branch deletion)")
        m = _GH_DENY.search(seg)
        if m:
            deny(f"protected gh action `gh {m.group(1).split()[0]}...` in `{seg}`")
        try:
            tokens = shlex.split(seg, posix=True)
        except ValueError as e:
            deny(f"cannot parse `{seg}`: {e}")
            continue
        tokens, targets = _strip_redirects(tokens)
        for tg in targets:
            if not _inside(clone, tg):
                deny(f"redirection to {tg!r} outside the clone")
        eff = _effective(tokens)
        if not eff:
            if tokens and _prog(tokens[0]) == "env":
                deny("`env` with no command dumps the environment")
            continue
        prog = _prog(eff[0])
        args = eff[1:]
        for t in tokens:
            if re.match(r"^--force(-with-lease|-if-includes)?(=.*)?$", t):
                deny(f"force flag {t} in `{seg}`")
            if t.lower().startswith("file:"):
                deny(f"file: URL {t!r} is not allowed")
            for cand in _path_candidates(t):
                if not _inside(clone, cand):
                    deny(f"path {cand!r} is outside the clone")
        if prog in _NEVER:
            deny(f"`{prog}` cannot be screened or reads the environment")
        if prog == "env" and not args:
            deny("`env` with no command dumps the environment")
        if prog in _REMOTE_TOOLS:
            deny(f"`{prog}` reaches a remote host")
        if prog in ("curl", "wget") and any(re.match(r"^(-X|--request|-d|--data.*|-T|--upload-file|-F|--form|--post.*)$", a)
                                           or a.upper() in ("POST", "PUT", "DELETE", "PATCH") for a in args):
            deny(f"`{prog}` sending data to a remote host")
        if prog == "git" and any(re.match(r"^-[a-zA-Z]*f[a-zA-Z]*$", a) for a in args):
            deny(f"force flag in `{seg}`")
        if prog in _DELETERS:
            for a in args:
                if not a.startswith("-") and (not _inside(clone, a) or "$" in a):
                    deny(f"deletion of {a!r} outside the clone")
        if prog == "find" and "-delete" in args:
            deny("`find -delete` is not allowed")
        if prog == "find" and any(a in ("-exec", "-execdir", "-ok") for a in args):
            for j, a in enumerate(args):
                if a in ("-exec", "-execdir", "-ok") and j + 1 < len(args) and _prog(args[j + 1]) in _DELETERS:
                    deny("`find -exec` deleting files")
        if prog == "gh":
            _check_gh(args, deny)
        if prog in _SHELLS or prog == "script":
            for j, a in enumerate(args):
                if re.match(r"^-[a-z]*c[a-z]*$", a) and j + 1 < len(args):
                    for r in check_command(args[j + 1], clone, "", _depth + 1):
                        deny(f"inside `{prog} -c`: {r}")
        if _SCRIPT_NAME.match(_prog(eff[0])) and Path(eff[0]).suffix.lower() in _SCRIPT_EXT | {""}:
            deny(f"deploy or publish script `{eff[0]}`")
        for t in tokens:
            base = re.split(r"[\\/]", t)[-1]
            if _SCRIPT_NAME.match(base) and Path(base).suffix.lower() in _SCRIPT_EXT:
                deny(f"deploy or publish script `{t}`")
        if prog in _BUILD_TOOLS:
            for a in args:
                if a.lower() in _PUBLISH_WORDS or _GOAL.match(a) or a.startswith("-DaltDeploymentRepository"):
                    deny(f"deploy or publish goal `{a}` for `{prog}`")
    return reasons


def _check_gh(args: list[str], deny: Callable[[str], None]) -> None:
    words = [a for a in args if not a.startswith("-")]
    if args == ["--version"] or args == ["version"]:
        return
    if words[:1] == ["api"]:
        flags = [a for a in args if a.startswith("-")]
        bad = [f for f in flags if re.match(r"^(-X|--method|-f|-F|--field|--raw-field|--input)", f)]
        if bad:
            deny(f"`gh api` with {bad[0]} may write")
        return
    if tuple(words[:2]) not in _GH_READ:
        deny(f"`gh {' '.join(words[:2])}` is not on the read-only allow-list")


# --------------------------------------------------------------------------------------------------------------
# Scenario and skip parsing
# --------------------------------------------------------------------------------------------------------------

_SPAN = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")
_ROW_ID = re.compile(r"^[A-Za-z]+\d+$")


def _spans(text: str) -> list[str]:
    out = []
    for m in _SPAN.finditer(text):
        s = m.group(2)
        out.append(s.strip() if len(m.group(1)) > 1 else s)
    return out


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return s


def parse_expect(body: str) -> Expect | None:
    b = body.strip()
    m = re.fullmatch(r"exit(?:\s+status)?\s+(-?\d+)", b, re.I)
    if m:
        return Expect("exit", m.group(1), body)
    m = re.fullmatch(r"output\s+(contains|not\s+contains|does\s+not\s+contain)\s+(.+)", b, re.I | re.S)
    if m:
        return Expect("contains" if m.group(1).lower() == "contains" else "not-contains", _unquote(m.group(2)), body)
    m = re.fullmatch(r"output\s+(matches|not\s+matches)\s+/(.*)/", b, re.I | re.S)
    if m:
        try:
            re.compile(m.group(2))
        except re.error:
            return None
        return Expect("matches" if m.group(1).lower() == "matches" else "not-matches", m.group(2), body)
    m = re.fullmatch(r"file\s+(exists|missing)\s+(.+)", b, re.I)
    if m:
        return Expect("file-exists" if m.group(1).lower() == "exists" else "file-missing", _unquote(m.group(2)), body)
    return None


def parse_cell(cell: str, problems: list[str], where: str, bare_expect: bool = False) -> Step:
    step = Step()
    text = cell
    m = re.search(r"cwd\s*[:=]\s*(`[^`]+`|[^\s,;)]+)", text, re.I)
    if m:
        step.cwd = m.group(1).strip("`")
        text = text[:m.start()] + text[m.end():]
    if re.fullmatch(r"\s*(none applicable|n/a|none)[\s.]*", text, re.I):
        step.none_applicable = True
        return step
    for span in _spans(text):
        em = re.match(r"^expect\s+(.*)$", span, re.I | re.S)
        if em:
            exp = parse_expect(em.group(1))
            if exp is None:
                problems.append(f"{where}: cannot interpret observation `{span}`")
            else:
                step.expects.append(exp)
        elif bare_expect:
            exp = parse_expect(span)
            if exp is not None:
                step.expects.append(exp)
        else:
            step.commands.append(span)
    return step


def parse_scenario(text: str) -> Scenario:
    sc = Scenario()
    for m in re.finditer(r"^-\s*(Issue|Author|Base revision|Issue body read):\s*(.*?)\s*$", text, re.M):
        sc.header[m.group(1)] = m.group(2)
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = _split_row(s)
        if not cells or not _ROW_ID.match(cells[0]):
            continue
        rid = cells[0]
        if len(cells) < 5:
            sc.problems.append(f"{rid}: row has {len(cells)} columns, expected 5")
            continue
        main = parse_cell(cells[2], sc.problems, f"{rid} command")
        succ = parse_cell(cells[3], sc.problems, f"{rid} success observation", bare_expect=True)
        main.expects = succ.expects
        if not main.commands:
            sc.problems.append(f"{rid}: no command in backticks, so the item cannot be observed mechanically (NOT RUN)")
        if not main.expects:
            sc.problems.append(f"{rid}: no `expect ...` observation in the success cell (NOT RUN)")
        neg = parse_cell(cells[4], sc.problems, f"{rid} negative observation")
        if not neg.none_applicable and not neg.expects:
            sc.problems.append(f"{rid}: negative observation has no `expect ...` and is not 'none applicable' (NOT RUN)")
        sc.rows.append(Row(rid, cells[1], main, neg))
    if not sc.rows and not sc.problems:
        sc.problems.append("no scenario rows found (expected a table whose first column holds S1, S2, ...)")
    sc.fixtures = _fixtures_section(text)
    sc.gaps = _gaps_section(text)
    return sc


def _section(text: str, name: str) -> str:
    m = re.search(rf"^##\s+{name}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S | re.I)
    return m.group(1).strip() if m else ""


def _fixtures_section(text: str) -> list[str]:
    body = _section(text, "Fixtures")
    return [s for s in _spans(body) if s and not re.search(r"\s", s)]


def _gaps_section(text: str) -> list[str]:
    body = _section(text, "Gaps")
    if not body or re.fullmatch(r"none\.?", body.strip(), re.I):
        return []
    return [re.sub(r"^[-*]\s*", "", ln).strip() for ln in body.splitlines() if ln.strip()]


def find_skip(comments_text: str) -> Skip | None:
    """The last recorded skip comment (template form 2), or None."""
    lines = comments_text.splitlines()
    starts = [i for i, ln in enumerate(lines) if re.match(r"^\s*Scenario:\s*skipped\.?\s*$", ln, re.I)]
    if not starts:
        return None
    block = lines[starts[-1]:]
    end = next((i for i, ln in enumerate(block) if re.match(r"^\s*Recorded by:", ln, re.I)), None)
    problems: list[str] = []
    if end is None:
        problems.append("no 'Recorded by:' line")
        block = block[:40]
    else:
        block = block[:end + 1]
    joined = "\n".join(block)
    rm = re.search(r"^\s*Rule:\s*(documentation-only|evidence-only)\b", joined, re.M | re.I)
    if not rm:
        problems.append("'Rule:' is missing or is neither documentation-only nor evidence-only")
    if not re.search(r"^\s*Reason:\s*\S", joined, re.M | re.I):
        problems.append("'Reason:' is missing")
    items: list[tuple[str, Step]] = []
    in_items = False
    for ln in block:
        if re.match(r"^\s*Acceptance items checked directly", ln, re.I):
            in_items = True
            continue
        if in_items:
            if re.match(r"^\s*Recorded by:", ln, re.I):
                break
            bm = re.match(r"^\s*[-*]\s+(.*\S)\s*$", ln)
            if bm:
                step = parse_cell(bm.group(1), problems, f"item {len(items) + 1}")
                step.none_applicable = False
                if step.commands and not step.expects:
                    step.expects.append(Expect("exit", "0", "exit 0"))
                items.append((bm.group(1), step))
    if not items:
        problems.append("lists no acceptance items to check directly")
    return Skip(rm.group(1).lower() if rm else "", items, problems)


# --------------------------------------------------------------------------------------------------------------
# Running commands
# --------------------------------------------------------------------------------------------------------------

_SECRET_ENV = re.compile(r"(?i)(token|secret|passw|credential|api[_-]?key|private|^gh_|^github_|^ssh_|^aws_|^azure_|"
                         r"^gpg|ossrh|sonatype|signing|^npm_config)")


def _git_dirs() -> list[Path]:
    git = shutil.which("git")
    if not git:
        return []
    root = Path(git).resolve().parent.parent
    return [p for p in (root / "usr" / "bin", root / "bin") if p.is_dir()]


def _find_shell() -> str | None:
    found = shutil.which("sh") or shutil.which("bash")
    if found:
        return found
    for d in _git_dirs():
        for name in ("sh.exe", "sh"):
            if (d / name).exists():
                return str(d / name)
    return None


def scrubbed_env(clone: Path, scenario_dir: Path, commit: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    tmp = clone / ".git" / "verify-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env.update({"TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp), "GIT_TERMINAL_PROMPT": "0",
                "SCENARIO_DIR": scenario_dir.as_posix(), "CLONE_DIR": clone.as_posix(), "VERIFY_COMMIT": commit,
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    if os.name == "nt":
        extra = os.pathsep.join(str(d) for d in _git_dirs())
        if extra:
            env["PATH"] = env.get("PATH", "") + os.pathsep + extra
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        proc.kill()


def run_command(command: str, cwd: Path, env: dict, timeout: int) -> CommandResult:
    """Run ``command`` with ``sh -c`` in ``cwd``, stderr merged into stdout, killing the process tree on timeout."""
    shell = _find_shell()
    if not shell:
        return CommandResult(None, "", error="no POSIX shell (sh) found to run the scenario command")
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen([shell, "-c", command], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    try:
        out, _ = proc.communicate(timeout=timeout)
        timed = False
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out = b""
        timed = True
    text = (out or b"")[:OUTPUT_CAP].decode("utf-8", "replace").replace("\r\n", "\n")
    return CommandResult(None if timed else proc.returncode, text, timed)


def extract_counts(output: str) -> str:
    """Verbatim count lines from tool output (unittest, pytest, Maven), or 'not applicable'. Never computed."""
    found: list[str] = []
    lines = output.splitlines()
    for i, ln in enumerate(lines):
        s = ln.strip()
        if re.match(r"^Ran \d+ tests? in\b", s):
            nxt = next((x.strip() for x in lines[i + 1:i + 6] if re.match(r"^(OK|FAILED)\b", x.strip())), "")
            found = [s + ("; " + nxt if nxt else "")]
        elif re.match(r"^=+ .*\b(passed|failed|error|errors|skipped)\b.* =+$", s):
            found = [s.strip("= ").strip()]
        elif re.search(r"Tests run: \d+, Failures: \d+", s):
            found = [re.sub(r"^\[\w+\]\s*", "", s)]
    return found[0] if found else "not applicable"


def _tail(output: str) -> str:
    lines = output.rstrip("\n").splitlines()[-TAIL_LINES:]
    text = "\n".join(l[:300] for l in lines)
    return text[-TAIL_CHARS:]


# --------------------------------------------------------------------------------------------------------------
# git helpers
# --------------------------------------------------------------------------------------------------------------

class GitError(RuntimeError):
    pass


def _git(args: list[str], cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run(["git", "-c", "core.longpaths=true", "-c", "core.autocrlf=false", *args],
                       cwd=str(cwd) if cwd else None, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if check and r.returncode:
        raise GitError(f"git {' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def clone_source(repo: str, remote: str | None) -> str:
    """The URL or path to clone: an explicit ``remote`` (a local path or file URL works offline), the repo itself
    when it is an existing local path or file URL, otherwise the GitHub URL."""
    if remote:
        return remote
    if repo.startswith(("file://", "/")) or Path(repo).is_dir() or re.match(r"^[A-Za-z]:[\\/]", repo):
        return repo
    return f"https://github.com/{repo}.git"


def _rmtree(path: Path) -> None:
    def onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=onerror)


# --------------------------------------------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------------------------------------------

@dataclass
class _Report:
    repo: str
    number: int
    commit: str
    scenario_line: str = "none found"
    base: str = "not recorded"
    tamper: str = "not applicable (no scenario commit)."
    where: str = ""
    records: list[CmdRecord] = field(default_factory=list)
    rows: list[RowResult] = field(default_factory=list)
    skips: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    outcome_line: str = ""
    tamper_diff: str = ""


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _code(text: str) -> str:
    fence = "`"
    while fence in text:
        fence += "`"
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def render_receipt(r: _Report) -> str:
    out = [f"## Receipt: {r.repo}#{r.number}", "",
           f"Scenario: {r.scenario_line}",
           f"Base revision: {r.base}. Source revision(s): `{r.commit}`.",
           f"Tamper check: {r.tamper}"]
    if r.tamper_diff:
        out += ["", "```diff", r.tamper_diff, "```"]
    out += [f"Where: {r.where}", ""]
    out += ["| Command | Exit | Counts (run / failed / errors / skipped) |", "| --- | --- | --- |"]
    if r.records:
        for c in r.records:
            out.append(f"| {_cell(_code(c.command))} ({c.row}) | {_cell(c.exit_text)} | {_cell(c.counts)} |")
    else:
        out.append("| (no command was run) | not applicable | not applicable |")
    out += ["", "| # | Result | Success observation | Negative observation |", "| --- | --- | --- | --- |"]
    if r.rows:
        for w in r.rows:
            out.append(f"| {w.id} | {w.result} | {_cell(w.success)} | {_cell(w.negative)} |")
    else:
        out.append("| (none) | NOT RUN | no scenario row was evaluated | none applicable |")
    out += ["", "Skips and missing fixtures:"]
    out += [f"- {s}" for s in r.skips] or ["- None"]
    out += ["", "Limitations: " + " ".join(r.limitations), f"Outcome: {r.outcome_line}"]
    tails = [c for c in r.records if c.tail]
    if tails:
        out += ["", "<details><summary>Output tails (last lines of each command)</summary>", ""]
        for c in tails:
            out += [f"{c.row} {_code(c.command)}", "", "```text", c.tail.replace("```", "'''"), "```", ""]
        out.append("</details>")
    return "\n".join(out) + "\n"


def _where(clone_name: str, ts: str, versions: str) -> str:
    run = ""
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_RUN_ID"):
        run = (f"hosted CI, run https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/"
               f"{os.environ['GITHUB_RUN_ID']}")
    return (f"{run or 'local'}, verified {ts}. Clone: `{clone_name}` (verifier's own, removed after the run unless kept). "
            f"Commands see $SCENARIO_DIR, $CLONE_DIR and $VERIFY_COMMIT. "
            f"OS and tool versions that affect the result: {versions}.")


def _versions() -> str:
    try:
        g = _git(["--version"], check=False).strip().replace("git version ", "git ")
    except OSError:
        g = "git (not found)"
    return f"{platform.system()} {platform.release()}, Python {platform.python_version()}, {g}"


STANDARD_LIMITATIONS = (
    "Local results are not CI results.",
    "Commands ran in a fresh clone of the pushed commit with its origin remote removed and secret-like environment "
    "variables dropped; the deny-list is a screen, not a sandbox, and tool caches outside the clone (for example "
    "~/.m2) are not isolated.",
    "Only observations stated mechanically in the scenario are checked; anything described only in prose is NOT RUN.",
)


def _evaluate(exp: Expect, res: CommandResult, clone: Path) -> tuple[bool, str]:
    out = res.output
    if exp.kind == "exit":
        want = int(exp.arg)
        if res.timed_out:
            return False, f"NOT MET: expected exit {want}, command timed out"
        if res.exit is None:
            return False, f"NOT MET: expected exit {want}, command did not run ({res.error})"
        ok = res.exit == want
        return ok, f"exit {res.exit}" if ok else f"NOT MET: expected exit {want}, got exit {res.exit}"
    if exp.kind in ("contains", "not-contains"):
        has = exp.arg in out
        ok = has if exp.kind == "contains" else not has
        word = "contains" if exp.kind == "contains" else "does not contain"
        return ok, f'output {word} "{exp.arg}"' if ok else f'NOT MET: output {"does not contain" if exp.kind == "contains" else "contains"} "{exp.arg}"'
    if exp.kind in ("matches", "not-matches"):
        has = re.search(exp.arg, out, re.M) is not None
        ok = has if exp.kind == "matches" else not has
        word = "matches" if exp.kind == "matches" else "does not match"
        return ok, f"output {word} /{exp.arg}/" if ok else f"NOT MET: output {'does not match' if exp.kind == 'matches' else 'matches'} /{exp.arg}/"
    exists = (clone / exp.arg).exists()
    ok = exists if exp.kind == "file-exists" else not exists
    word = "exists" if exp.kind == "file-exists" else "is missing"
    return ok, f"file {exp.arg} {word}" if ok else f"NOT MET: file {exp.arg} {'is missing' if exp.kind == 'file-exists' else 'exists'}"


class _Ctx:
    def __init__(self, clone: Path, env: dict, runner: Runner, timeout: int, report: _Report):
        self.clone, self.env, self.runner, self.timeout, self.report = clone, env, runner, timeout, report

    def run(self, row_id: str, command: str, cwd_rel: str) -> CommandResult:
        cwd = (self.clone / cwd_rel) if cwd_rel else self.clone
        res = self.runner(command, cwd, self.env, self.timeout)
        if res.timed_out:
            exit_text = f"timeout after {self.timeout}s (killed)"
        elif res.exit is None:
            exit_text = f"not run: {res.error}"
        else:
            exit_text = str(res.exit)
        self.report.records.append(CmdRecord(row_id, command, exit_text, extract_counts(res.output), _tail(res.output)))
        return res

    def step(self, row_id: str, step: Step, fallback: CommandResult | None) -> tuple[bool, str, CommandResult | None]:
        """Run a step's commands; evaluate its expectations on the last command's result (or ``fallback``)."""
        last = fallback
        notes: list[str] = []
        for i, cmd in enumerate(step.commands):
            last = self.run(row_id, cmd, step.cwd)
            if i < len(step.commands) - 1 and last.exit != 0:
                why = "timed out" if last.timed_out else f"exited {last.exit}"
                return False, f"NOT MET: setup command {_code(cmd)} {why}", last
        ok = True
        if last is None:
            return False, "NOT MET: no command result to observe", None
        for exp in step.expects:
            good, text = _evaluate(exp, last, self.clone)
            ok = ok and good
            notes.append(text)
        return ok, "; ".join(notes), last


def _blocked_comment(number: int, attempted: str, stopped: str, needed: str, state: str) -> str:
    return (f"## Blocked on #{number}\n\n**Attempted:** {attempted}\n**Stopped by:** {stopped}\n"
            f"**Needed:** {needed}\n\nState of the work: {state}\nStatus set: Blocked.\n")


def _now(now) -> datetime:
    v = now() if callable(now) else now
    v = v or datetime.now(timezone.utc)
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def verify_issue(repo: str, number: int, commit: str, ops: Ops, work_dir: Path, runner: Runner | None = None,
                 now=None, *, remote: str | None = None, timeout: int = DEFAULT_TIMEOUT,
                 keep_clone: bool = False) -> Receipt:
    """Verify issue ``repo``#``number`` at pushed ``commit`` and post the receipt. See the module docstring.

    ``remote`` overrides where to clone from (a local path or file URL works offline); by default the clone source
    is ``repo`` itself when that is a local path, else its GitHub URL. ``runner(command, cwd, env, timeout)``
    replaces the default shell runner (tests inject one). ``now`` is a datetime or a callable returning one."""
    runner = runner or run_command
    ts = _now(now).strftime("%Y-%m-%dT%H:%M:%SZ")
    name = repo.rstrip("/").split("/")[-1]
    scen_dir = f"factory/scenarios/{name}-{number}"
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    clone = Path(tempfile.mkdtemp(prefix=f"verify-{name}-{number}-", dir=work_dir))
    rep = _Report(repo, number, commit, limitations=list(STANDARD_LIMITATIONS))
    rep.where = _where(clone.name, ts, _versions())
    comments_text = "\n".join(ops.comments(repo, number))
    try:
        verdict = _verify_in_clone(rep, clone, repo, number, commit, scen_dir, comments_text, runner, timeout, remote)
    finally:
        if not keep_clone:
            _rmtree(clone)
    outcome, reasons, attempted = verdict
    rep.outcome_line = {
        "pass": f"all rows PASS; status left as {IN_REVIEW}.",
        "skipped": f"scenario skipped under a recorded rule and its directly-checked items were run; status left as {IN_REVIEW}.",
        "fail": f"{IN_PROGRESS}: " + ("; ".join(reasons) or "an observation was not met") + ".",
        "blocked": f"{BLOCKED}: " + ("; ".join(reasons) or "verification was not possible") + ".",
    }[outcome]
    receipt_md = render_receipt(rep)
    body = receipt_md
    if outcome == "blocked":
        body = _blocked_comment(
            number, attempted, "; ".join(reasons),
            "The scenario author or maintainer must supply the missing scenario, fixture or a compliant command; "
            "the verifier then runs again at the pushed commit.",
            f"commit `{commit}` verified in a separate clone, no scenario command was run for the blocked reason; "
            "no acceptance item is recorded as passed.") + "\n" + receipt_md
    if len(body) > COMMENT_CAP:
        rep.records = [CmdRecord(c.row, c.command, c.exit_text, c.counts, "") for c in rep.records]
        receipt_md = render_receipt(rep)
        body = body[:body.index("## Receipt:")] + receipt_md if outcome == "blocked" else receipt_md
        body = body[:COMMENT_CAP]
    ops.comment(repo, number, body)
    status, status_set = IN_REVIEW, False
    if outcome == "fail":
        ops.set_status(repo, number, IN_PROGRESS)
        status, status_set = IN_PROGRESS, True
    elif outcome == "blocked":
        ops.set_status(repo, number, BLOCKED)
        status, status_set = BLOCKED, True
    return Receipt(outcome, receipt_md, status, status_set, body, rep.rows, rep.records, reasons,
                   clone if keep_clone else None)


def _verify_in_clone(rep: _Report, clone: Path, repo: str, number: int, commit: str, scen_dir: str,
                     comments_text: str, runner: Runner, timeout: int, remote: str | None):
    """Returns (outcome, reasons, attempted-text). Fills ``rep``."""
    src = clone_source(repo, remote)
    attempted = f"verifier cloned the owning repository and checked out `{commit}` to run `{scen_dir}/scenario.md`"
    try:
        _git(["clone", "--no-checkout", "--no-hardlinks", "--quiet", src, str(clone)])
        full = _git(["rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"], clone).strip()
        if not full:
            raise GitError(f"commit {commit} not found in the clone")
        _git(["checkout", "--quiet", "--detach", full], clone)
        _git(["remote", "remove", "origin"], clone)
    except GitError as e:
        rep.skips.append(f"Clone or checkout failed: {e}")
        return "blocked", [f"could not clone and check out the pushed commit ({e})"], attempted
    except OSError as e:
        rep.skips.append(f"Clone or checkout failed: {e}")
        return "blocked", [f"could not run git ({e})"], attempted
    rep.commit = full
    sdir = clone / scen_dir
    recorded = _recorded_revisions(comments_text, scen_dir)
    resolved: list[str] = []
    for sha in recorded:
        f = _git(["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"], clone, check=False).strip()
        if not f:
            rep.skips.append(f"Recorded scenario revision {sha} is not in the clone.")
            return "blocked", [f"the scenario revision `{sha}` recorded on the issue is not in the repository"], attempted
        resolved.append(f)
    has_scenario = (sdir / "scenario.md").is_file()

    if not resolved and not has_scenario:
        skip = find_skip(comments_text)
        if skip is None:
            rep.skips.append(f"No scenario at `{scen_dir}/` in `{full}`, no `Scenario:` comment recording one, and no recorded skip comment.")
            return "blocked", ["scenario missing: no scenario directory and no recorded valid skip"], attempted
        return _verify_skip(rep, clone, skip, full, runner, timeout, attempted)

    last_changed = _git(["log", "-1", "--format=%H", full, "--", scen_dir], clone, check=False).strip()
    if not resolved:
        rep.scenario_line = f"`{scen_dir}/scenario.md` last changed by `{last_changed}`; no `Scenario:` comment records its revision."
        rep.tamper = "not possible: the issue records no scenario revision to compare against."
        rep.skips.append("The scenario exists but no `Scenario: ... at <sha>` comment records its revision, so it cannot be shown unchanged.")
        return "blocked", ["scenario revision is not recorded on the issue, so the tamper check cannot be made"], attempted

    latest = resolved[-1]
    amend = f"; amendment(s) `{'`, `'.join(resolved[1:])}`" if len(resolved) > 1 else ""
    rep.scenario_line = (f"`{scen_dir}/scenario.md` at `{resolved[0]}`{amend}; last commit changing it at the pushed "
                         f"commit: `{last_changed or 'none'}`.")
    cmd_text = f"git diff {latest} {full} -- {scen_dir}/"
    diff = _git(["diff", latest, full, "--", f"{scen_dir}/"], clone, check=False)
    if diff.strip():
        lines = diff.splitlines()
        rep.tamper = (f"`{cmd_text}` produced the following output, which is not an amendment recorded on the issue, "
                      f"so the scenario was changed after its recorded revision:")
        rep.tamper_diff = "\n".join(lines[:30]) + (f"\n... ({len(lines) - 30} more lines)" if len(lines) > 30 else "")
        rep.skips.append("Scenario changed after its recorded revision; no scenario command was run.")
        return "fail", [f"scenario `{scen_dir}/` differs from its recorded revision `{latest}` (tampering or an unrecorded amendment)"], attempted
    rep.tamper = f"`{cmd_text}` produced no output."
    if not has_scenario:
        rep.skips.append("scenario.md is missing.")
        return "blocked", ["scenario.md is missing at the recorded revision"], attempted

    text = (sdir / "scenario.md").read_text(encoding="utf-8", errors="replace")
    sc = parse_scenario(text)
    rep.base = f"`{sc.header['Base revision']}`" if sc.header.get("Base revision") else "not recorded"
    reasons = _precheck_scenario(sc, clone, sdir, rep)
    if reasons:
        for r in sc.rows:
            rep.rows.append(RowResult(r.id, "NOT RUN", "not run", "not run"))
        return "blocked", reasons, attempted
    env = scrubbed_env(clone, sdir, full)
    ctx = _Ctx(clone, env, runner, timeout, rep)
    failed: list[str] = []
    for row in sc.rows:
        main_ok, succ, res = ctx.step(row.id, row.main, None)
        if row.negative.none_applicable:
            neg_ok, neg = True, "none applicable"
        else:
            neg_ok, neg, _ = ctx.step(row.id, row.negative, res)
        ok = main_ok and neg_ok
        rep.rows.append(RowResult(row.id, "PASS" if ok else "FAIL", succ, neg))
        if not ok:
            failed.append(row.id)
    for g in sc.gaps:
        rep.skips.append(f"Scenario gap (recorded by its author): {g}")
    if failed:
        return "fail", [f"row(s) {', '.join(failed)} not met"], attempted
    return "pass", [], attempted


def _recorded_revisions(comments_text: str, scen_dir: str) -> list[str]:
    pat = re.compile(rf"Scenario:\s*`?{re.escape(scen_dir)}/?`?\s+at\s+`?([0-9a-fA-F]{{7,40}})\b")
    out: list[str] = []
    for m in pat.finditer(comments_text):
        if m.group(1).lower() not in out:
            out.append(m.group(1).lower())
    return out


def _precheck_scenario(sc: Scenario, clone: Path, sdir: Path, rep: _Report) -> list[str]:
    reasons: list[str] = []
    for p in sc.problems:
        reasons.append(f"scenario cannot be observed mechanically: {p}")
        rep.skips.append(f"NOT RUN: {p}")
    for row in sc.rows:
        for step in (row.main, row.negative):
            for cmd in step.commands:
                for why in check_command(cmd, clone, step.cwd):
                    reasons.append(f"{row.id}: protected or unsafe command `{cmd}` denied ({why})")
                    rep.skips.append(f"Denied, not run: {row.id} `{cmd}`: {why}")
                for fx in _command_fixtures(cmd, clone, sdir):
                    _note_fixture(fx, clone, reasons, rep, row.id)
            for exp in step.expects:
                if exp.kind.startswith("file-") and not _inside(clone, exp.arg):
                    reasons.append(f"{row.id}: `expect {exp.raw}` names a path outside the clone")
    for fx in sc.fixtures:
        if not ((sdir / fx).exists() or (clone / fx).exists()):
            reasons.append(f"missing fixture `{fx}` (looked in `{sdir.relative_to(clone).as_posix()}/` and the repository root)")
            rep.skips.append(f"Missing fixture `{fx}`: not found under `{sdir.relative_to(clone).as_posix()}/` or at the repository root.")
    return list(dict.fromkeys(reasons))


def _command_fixtures(cmd: str, clone: Path, sdir: Path) -> list[Path]:
    out = []
    for tok in re.findall(r"[^\s'\"]+", cmd):
        t = tok.replace("${SCENARIO_DIR}", sdir.as_posix()).replace("$SCENARIO_DIR", sdir.as_posix())
        t = t.replace("${CLONE_DIR}", clone.as_posix()).replace("$CLONE_DIR", clone.as_posix())
        if "/fixtures/" in t or t.startswith("fixtures/"):
            p = Path(t)
            out.append(p if p.is_absolute() else sdir / t)
    return out


def _note_fixture(path: Path, clone: Path, reasons: list[str], rep: _Report, row_id: str) -> None:
    if not path.exists():
        try:
            shown = path.relative_to(clone).as_posix()
        except ValueError:
            shown = str(path)
        reasons.append(f"{row_id}: missing fixture `{shown}` referenced by a command")
        rep.skips.append(f"Missing fixture `{shown}` (referenced by {row_id}).")


def _verify_skip(rep: _Report, clone: Path, skip: Skip, full: str, runner: Runner, timeout: int, attempted: str):
    rep.scenario_line = f"skipped (Rule: {skip.rule or 'invalid'}); see the skip comment recorded on the issue."
    rep.tamper = "not applicable (no scenario commit)."
    if skip.problems:
        for p in skip.problems:
            rep.skips.append(f"Skip comment is not valid: {p}.")
        return "blocked", ["the recorded skip comment is not valid: " + "; ".join(skip.problems)], attempted
    reasons: list[str] = []
    for label, step in skip.items:
        for cmd in step.commands:
            for why in check_command(cmd, clone, step.cwd):
                reasons.append(f"protected or unsafe command `{cmd}` denied ({why})")
                rep.skips.append(f"Denied, not run: `{cmd}`: {why}")
    if reasons:
        return "blocked", reasons, attempted
    env = scrubbed_env(clone, clone / "factory", full)
    ctx = _Ctx(clone, env, runner, timeout, rep)
    failed: list[str] = []
    for i, (label, step) in enumerate(skip.items, 1):
        rid = f"A{i}"
        if not step.commands:
            rep.rows.append(RowResult(rid, "NOT RUN", "inspection only: no command in the skip comment", "none applicable"))
            rep.skips.append(f"{rid} NOT RUN: no command to run for `{label[:100]}`; the maintainer inspects it.")
            continue
        ok, obs, _ = ctx.step(rid, step, None)
        rep.rows.append(RowResult(rid, "PASS" if ok else "FAIL", obs, "none applicable"))
        if not ok:
            failed.append(rid)
    rep.skips.append("Skipped scenario: the skip rule itself (no code, build, test, workflow or script change) is not "
                     "re-derived by the verifier; the maintainer reads the diff.")
    if failed:
        return "fail", [f"directly-checked item(s) {', '.join(failed)} not met"], attempted
    return "skipped", [], attempted


# --------------------------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------------------------

class DryRunOps:
    """Reads through to ``inner``; records writes instead of making them."""

    def __init__(self, inner: Ops):
        self.inner, self.log = inner, []

    def set_status(self, repo, number, status):
        self.log.append(("status", repo, number, status))

    def comment(self, repo, number, body):
        self.log.append(("comment", repo, number, body))

    def comments(self, repo, number):
        return self.inner.comments(repo, number)

    def issue_body(self, repo, number):
        return self.inner.issue_body(repo, number)


def main(argv: list[str] | None = None, ops: Ops | None = None, runner: Runner | None = None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="python -m darkfactory.verify",
                                 description="Run an issue's scenario in a separate clone and post a receipt.")
    ap.add_argument("repo", help="owner/repo that owns the issue (a local path or file URL also works offline)")
    ap.add_argument("number", type=int)
    ap.add_argument("--commit", required=True, help="the pushed commit to verify")
    ap.add_argument("--project", type=int, default=13, help="org project board whose status is changed (default 13)")
    ap.add_argument("--dry-run", action="store_true", help="read and run, but only print the comment and status")
    ap.add_argument("--work-dir", help="directory for the verifier clone (default: a darkfactory-verify folder in the temp dir)")
    ap.add_argument("--remote", help="clone from this path or URL instead of GitHub")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds allowed per scenario command")
    ap.add_argument("--keep-clone", action="store_true")
    a = ap.parse_args(argv)
    owner = a.repo.split("/")[0] if "/" in a.repo and not Path(a.repo).exists() else "GuicedEE"
    base: Ops
    if ops is None:
        from darkfactory.ops import GhOps
        base = GhOps(owner, a.project)
    else:
        base = ops
    live = DryRunOps(base) if a.dry_run else base
    work = Path(a.work_dir) if a.work_dir else Path(tempfile.gettempdir()) / "darkfactory-verify"
    receipt = verify_issue(a.repo, a.number, a.commit, live, work, runner, remote=a.remote, timeout=a.timeout,
                           keep_clone=a.keep_clone)
    if a.dry_run:
        out.write("--- dry run: this comment would be posted ---\n")
        out.write(receipt.comment + "\n")
        out.write(f"--- dry run: status would {'be set to ' + receipt.status if receipt.status_set else 'be left unchanged'} ---\n")
    out.write(f"outcome: {receipt.outcome}; status: {receipt.status}{' (set)' if receipt.status_set else ' (unchanged)'}\n")
    return {"pass": 0, "skipped": 0, "fail": 1, "blocked": 3}[receipt.outcome]


if __name__ == "__main__":
    sys.exit(main())
