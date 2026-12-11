"""Bounded failure diagnosis, repair attempts and escalation (DarkFactory#6). See docs/repair.md.

When a delivered issue fails an independent check (a failing verifier receipt, or the command given with
``--check``), the orchestrator hands the failure to :class:`Repairer`. It makes at most ``limit`` repair attempts,
each one a diagnosing subagent started through the same :class:`~darkfactory.executor.Executor` interface as the
original run, with a diagnosis brief that carries the failing log and the record of the earlier attempts.

Every attempt is a comment on the issue, and the comments are the whole state::

    <!-- dark-factory:repair issue=owner/repo#n attempt=k run=r state=started -->
    <!-- dark-factory:repair issue=owner/repo#n attempt=k run=r result=fixed|failed|rejected -->
    <!-- dark-factory:repair-escalated issue=owner/repo#n attempts=a limit=l reason=exhausted|rejected|unverifiable|error -->

A re-run reads those markers, counts the attempts made since the last escalation, and never goes past the limit.
After a rejected attempt or after the last allowed attempt fails, the issue is set Blocked with a
decision-required comment.

A repair may not delete or skip tests, weaken assertions or edit the acceptance scenarios. :func:`check_diff`
inspects the diff from the start of the attempt through the verified executor commit or the branch tip after a
self-delivered repair. A violation is a ``rejected`` attempt that escalates at once. See docs/repair.md for the heuristics.

Nothing here pushes, reverts or force-pushes. The only git commands run are reads (``ls-remote``, a throw-away
``clone --no-checkout`` for the diff, ``diff``, ``log``, ``merge-base``). Python 3.11+, standard library only.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from typing import Callable

from darkfactory.delivery import FAILED, PUSHED, REFUSED
from darkfactory.executor import Executor, RunRequest, RunResult

IN_PROGRESS, IN_REVIEW, BLOCKED = "In Progress", "In Review", "Blocked"
DEFAULT_ATTEMPTS = 2
SCENARIO_GLOBS = ("factory/scenarios/**",)

EventFn = Callable[..., None]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def one_line(text: str, limit: int = 400) -> str:
    """Collapse whitespace; never contain a comment opener, so a log cannot forge or break a marker."""
    s = " ".join((text or "").split()).replace("<!--", "<! --").replace("-->", "-- >")
    return s if len(s) <= limit else s[: limit - 3] + "..."


def neutralise(text: str) -> str:
    return (text or "").replace("<!--", "<! --").replace("-->", "-- >")


# ------------------------------------------------------------------------------------------ verdicts

class VerifierOutcome(str):
    """The outcome string of a verifier (``pass``, ``fail``, ...) that also carries the receipt as ``log``.

    It compares and prints as the plain string, so existing consumers (the ``verified`` event records ``repr``)
    see no difference."""
    log: str = ""

    def __new__(cls, outcome: str, log: str = ""):
        obj = super().__new__(cls, outcome)
        obj.log = log
        return obj


@dataclass
class Verdict:
    """The result of one gate (a check command or the verifier) at a revision."""
    outcome: str            # pass | fail | blocked | error
    source: str             # check | verifier
    log: str = ""           # the failing log (receipt markdown, or command output)

    @property
    def ok(self) -> bool:
        return self.outcome == "pass"


# ------------------------------------------------------------------------------------------ markers

_MARK = re.compile(r"<!--\s*dark-factory:(repair-escalated|repair)(?![\w-])([^>]*?)-->")
_ATTR = re.compile(r"(\w+)=(\S+)")
_FIELD = re.compile(r"\*\*(Diagnosed|Changed|Still failing):\*\*[ \t]*(.*)")


def format_attempt_marker(key: str, attempt: int, run: int, *, result: str | None = None, route=None) -> str:
    """``route`` (a ``darkfactory.router.Route``, DarkFactory#12) adds role, provider, model, effort and rule to the started
    marker, which is what the routing independence rule reads later. Without it the marker is exactly as before."""
    tail = f"result={result}" if result else "state=started"
    if route is not None and not result and not route.held:
        from darkfactory.router import marker_attrs
        tail += marker_attrs(route)
    return f"<!-- dark-factory:repair issue={key} attempt={attempt} run={run} {tail} -->"


def format_escalation_marker(key: str, attempts: int, limit: int, reason: str) -> str:
    return f"<!-- dark-factory:repair-escalated issue={key} attempts={attempts} limit={limit} reason={reason} -->"


@dataclass
class AttemptRecord:
    attempt: int
    run: int | None = None
    result: str | None = None          # fixed | failed | rejected; None for a started attempt that never ended
    diagnosed: str = ""
    changed: str = ""
    still_failing: str = ""

    @property
    def state(self) -> str:
        return self.result or "interrupted"


@dataclass(frozen=True)
class RepairHistory:
    attempts: tuple[AttemptRecord, ...] = ()    # every attempt ever recorded on the issue
    cycle: tuple[AttemptRecord, ...] = ()       # those since the last escalation: what the limit counts
    escalations: int = 0

    @property
    def used(self) -> int:
        return len(self.cycle)

    @property
    def next_attempt(self) -> int:
        return max((a.attempt for a in self.attempts), default=0) + 1


def parse_history(comments: list[str], key: str) -> RepairHistory:
    """Repair attempts for ``key`` from its comments, in order. Markers of other issues and malformed ones are ignored.

    A ``started`` marker without a result is an attempt that began and never ended (a crashed orchestrator): it
    still counts against the limit. The limit counts the attempts since the latest escalation marker, because the
    maintainer returning an escalated issue to Ready is the decision that opens a new budget."""
    text = "\n".join(comments)
    by_no: dict[int, AttemptRecord] = {}
    order: list[int] = []
    cycle: list[int] = []
    escalations = 0
    marks = list(_MARK.finditer(text))
    for m in marks:
        a = dict(_ATTR.findall(m.group(2)))
        if a.get("issue") != key:
            continue
        if m.group(1) == "repair-escalated":
            escalations += 1
            cycle = []
            continue
        if not a.get("attempt", "").isdigit():
            continue
        n = int(a["attempt"])
        rec = by_no.get(n)
        if rec is None:
            rec = by_no[n] = AttemptRecord(n, int(a["run"]) if a.get("run", "").isdigit() else None)
            order.append(n)
            cycle.append(n)
        if a.get("result") in ("fixed", "failed", "rejected"):
            rec.result = a["result"]
            nxt = text.find("<!--", m.end())
            segment = text[m.end(): nxt if nxt != -1 else m.end() + 6000]
            for name, value in _FIELD.findall(segment):
                setattr(rec, {"Diagnosed": "diagnosed", "Changed": "changed", "Still failing": "still_failing"}[name], value.strip())
    return RepairHistory(tuple(by_no[n] for n in order), tuple(by_no[n] for n in cycle if n in by_no), escalations)


# ---------------------------------------------------------------------------------------------- guard

CODE_EXT = {".py", ".java", ".kt", ".kts", ".groovy", ".scala", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go",
            ".rb", ".cs", ".php", ".rs", ".swift", ".c", ".cc", ".cpp", ".sh"}
DOC_EXT = {".md", ".rst", ".txt", ".adoc"}
TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "e2e"}
_TEST_NAME = re.compile(r"^(test_.*|.*_test\.\w+|.*Tests?\.\w+|.*[a-z0-9]IT\.(?:java|kt)|.*\.(?:test|spec)\.\w+|"
                        r".*_spec\.rb|.*Spec\.(?:java|kt|scala|groovy|ts|js)|conftest\.py)$")

# A definition of a test. (pattern, group holding the name or 0 when the line carries none)
_TEST_DEFS: list[tuple[re.Pattern, int]] = [
    (re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)\s*\("), 1),                                  # unittest, pytest
    (re.compile(r"^\s*func\s+(Test\w+)\s*\("), 1),                                              # go
    (re.compile(r"""^\s*(?:it|test|xit|fit|xtest)(?:\.(?:only|skip))?\s*\(\s*(['"`])(.+?)\1"""), 2),   # js, ts
    (re.compile(r"^\s*(?:public\s+)?(?:static\s+)?void\s+(test\w*)\s*\("), 1),                  # junit 3 style
    (re.compile(r"^\s*@(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b"), 0),  # junit 4/5
    (re.compile(r"^\s*\[(?:Test|Fact|Theory|TestMethod|TestCase)\b"), 0),                      # nunit, xunit, mstest
]
_ASSERT = re.compile(r"\bassert\w*\b|\bexpect\s*\(|\bverify\s*\(|\bpytest\.raises\b|"
                     r"\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\b|\bfail\s*\(")
_TRIVIAL = re.compile(r"\bassert\s+(?:True|1)\s*$|\bassertTrue\s*\(\s*(?:True|1|true)\s*\)|"
                      r"\bassertFalse\s*\(\s*(?:False|0|false)\s*\)|\bassertThat\s*\(\s*true\s*\)\.isTrue\s*\(\s*\)|"
                      r"\bassert(?:Equals?|Is)\s*\(\s*(true|True|1)\s*,\s*\1\s*\)|expect\s*\(\s*true\s*\)\.toBe\s*\(\s*true\s*\)")
_SKIPS: list[tuple[re.Pattern, str]] = [(re.compile(p), name) for p, name in [
    (r"@(?:unittest\.)?skip(?:If|Unless)?\b|\bunittest\.skip(?:If|Unless)?\b|\.skipTest\s*\(|\bexpectedFailure\b",
     "unittest skip"),
    (r"\bpytest\.mark\.(?:skip|skipif|xfail)\b|\bpytest\.(?:skip|xfail|importorskip)\s*\(|\bxfail\b", "pytest skip or xfail"),
    (r"@(?:Disabled\w*|Ignored?)\b|\[(?:Ignore|Explicit)\b", "Disabled or Ignore marker"),
    (r"\bAssum(?:e|ptions)\.assume\w*\s*\(|\bassume(?:True|False|That|NotNull)\s*\(", "assumption guard"),
    (r"\b(?:it|test|describe)\.(?:skip|todo)\b|\b(?:xit|xtest|xdescribe)\s*\(", "js skip"),
    (r"\bt\.Skip(?:f|Now)?\s*\(", "go skip"),
    (r"skipTests|maven\.test\.skip|skipITs|testFailureIgnore|maven\.test\.failure\.ignore", "build skips tests"),
    (r"\bcontinue-on-error:\s*true\b", "ci ignores failures"),
    (r"(?:pytest|unittest|\bmvn\b|gradle|npm\s+(?:run\s+)?test|go\s+test|jest|tox)\b.*\|\|\s*(?:true|:|exit\s+0)\b",
     "test command made non-failing"),
]]


def is_test_path(path: str) -> bool:
    """A test source file by location or name. Deliberately broad: a path under a ``test``/``tests`` directory
    or named like a test, with a source-code extension."""
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    if os.path.splitext(name)[1].lower() not in CODE_EXT:
        return False
    return any(p.lower() in TEST_DIRS for p in parts[:-1]) or bool(_TEST_NAME.match(name))


def is_protected(path: str, protected: tuple[str, ...] | list[str]) -> bool:
    p = path.replace("\\", "/").lstrip("./")
    for g in protected:
        g = g.replace("\\", "/").lstrip("./")
        if fnmatchcase(p, g) or (g.endswith("/**") and p == g[:-3]):
            return True
    return False


@dataclass
class FileDiff:
    old: str | None
    new: str | None
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    binary: bool = False

    @property
    def path(self) -> str:
        return self.new or self.old or ""

    @property
    def deleted(self) -> bool:
        return self.new is None


_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def _paths_of_diff_line(line: str) -> str:
    """The path of a ``diff --git a/<p> b/<p>`` line, for changes that have no ``---``/``+++`` lines (mode only, empty file)."""
    rest = line[len("diff --git "):]
    half = (len(rest) - 5) // 2
    if len(rest) == 2 * half + 5 and rest[:2] == "a/" and rest[2:2 + half] == rest[half + 5:]:
        return rest[2:2 + half]
    return rest[2:rest.rindex(" b/")] if " b/" in rest else rest


def parse_diff(text: str) -> list[FileDiff]:
    """Parse ``git diff -U0`` output. Hunk bodies are consumed by the counts in their headers, so a removed line
    whose own text starts with ``--`` is not mistaken for a file header."""
    lines = text.split("\n")
    out: list[FileDiff] = []
    cur: FileDiff | None = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("diff --git "):
            cur = FileDiff(None, None)
            cur.old = cur.new = _paths_of_diff_line(ln)     # refined by the header lines below
            out.append(cur)
            i += 1
            while i < len(lines) and not lines[i].startswith("@@") and not lines[i].startswith("diff --git "):
                h = lines[i]
                if h.startswith("--- "):
                    cur.old = None if h[4:] == "/dev/null" else h[4:].removeprefix("a/")
                elif h.startswith("+++ "):
                    cur.new = None if h[4:] == "/dev/null" else h[4:].removeprefix("b/")
                elif h.startswith("rename from "):
                    cur.old = h[12:]
                elif h.startswith("rename to "):
                    cur.new = h[10:]
                elif h.startswith("new file mode"):
                    cur.old = None
                elif h.startswith("deleted file mode"):
                    cur.new = None
                elif h.startswith("Binary files "):
                    cur.binary = True
                i += 1
            continue
        m = _HUNK.match(ln)
        if m and cur is not None:
            nrem = int(m.group(1)) if m.group(1) is not None else 1
            nadd = int(m.group(2)) if m.group(2) is not None else 1
            i += 1
            while nrem or nadd:
                if i >= len(lines):
                    break
                b = lines[i]
                if b.startswith("-") and nrem:
                    cur.removed.append(b[1:])
                    nrem -= 1
                elif b.startswith("+") and nadd:
                    cur.added.append(b[1:])
                    nadd -= 1
                elif not b.startswith("\\"):
                    break
                i += 1
            while i < len(lines) and lines[i].startswith("\\"):
                i += 1
            continue
        i += 1
    return out


@dataclass
class Violation:
    kind: str       # removed_test_file | removed_test_method | skip_marker | scenario_edit | removed_assertion |
                    # weakened_assertion | history_rewritten
    path: str
    detail: str
    lines: tuple[str, ...] = ()


@dataclass
class GuardReport:
    pre: str = ""
    post: str = ""
    violations: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)
    stat: str = ""

    @property
    def ok(self) -> bool:
        return not self.violations

    def summary(self, max_lines: int = 3) -> str:
        """The offending diff, summarised: one bullet per violation with a few of the lines involved."""
        out = []
        for v in self.violations:
            out.append(f"- {v.kind} in `{v.path}`: {one_line(v.detail, 300)}")
            for ln in v.lines[:max_lines]:
                out.append(f"    `{one_line(ln, 160)}`")
        return "\n".join(out)


class GuardError(RuntimeError):
    """The diff could not be inspected. Treated as a rejection: an unchecked repair is not accepted."""


def _git(args: list[str], cwd: str | None = None, ok=(0,)) -> tuple[int, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    r = subprocess.run(["git", "-c", "core.quotepath=off", "-c", "diff.renames=true", *args], cwd=cwd, env=env,
                       capture_output=True)
    out = r.stdout.decode("utf-8", errors="replace")
    if r.returncode not in ok:
        raise GuardError(f"git {' '.join(args[:3])} failed ({r.returncode}): {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return r.returncode, out


def _marker_names(lines: list[str]) -> tuple[list[str], int]:
    """(names of the test definitions found, number of definitions that carry no name)"""
    names: list[str] = []
    anonymous = 0
    for ln in lines:
        for pat, grp in _TEST_DEFS:
            m = pat.match(ln)
            if m:
                if grp:
                    names.append(m.group(grp))
                else:
                    anonymous += 1
                break
    return names, anonymous


def check_diff(repo: str, pre: str, post: str, protected: tuple[str, ...] | list[str] = SCENARIO_GLOBS) -> GuardReport:
    """Inspect what a repair attempt changed, between commit ``pre`` and commit ``post`` of the git repository at ``repo``.

    Violations: a removed test file; a removed test method (a test definition that is gone and not re-added under
    the same name anywhere in the diff, or a nameless marker such as ``@Test`` removed without a replacement in its
    file); an added skip, disabled, xfail or assumption marker; a removed assertion (net removed assertion lines in
    a test file) or an added tautological assertion; any change under ``protected`` (default
    ``factory/scenarios/**``), including one made and undone inside the range; and history that was rewritten
    (``pre`` is not an ancestor of ``post``). Raises :class:`GuardError` when git cannot answer."""
    rep = GuardReport(pre=pre, post=post)
    if pre == post:
        return rep
    protected = tuple(protected)
    code, _ = _git(["merge-base", "--is-ancestor", pre, post], repo, ok=(0, 1))
    if code == 1:
        rep.violations.append(Violation("history_rewritten", "(history)", f"{pre[:12]} is not an ancestor of {post[:12]}: "
                                        "the default branch was rewritten, which is a protected action"))
    _, text = _git(["diff", "-U0", "-M", "--no-color", "--no-ext-diff", "--no-textconv", pre, post], repo)
    _, rep.stat = _git(["diff", "--stat", "-M", "--no-color", pre, post], repo)
    rep.stat = rep.stat.strip()
    _, log = _git(["log", "--format=@@%h %s", "--name-only", f"{pre}..{post}"], repo)
    touched_protected: dict[str, list[str]] = {}
    commit = ""
    for ln in log.splitlines():
        if ln.startswith("@@"):
            commit = ln[2:]
            rep.commits.append(commit)
        elif ln.strip() and is_protected(ln.strip(), protected):
            touched_protected.setdefault(ln.strip(), []).append(commit)
    files = parse_diff(text)
    rep.files = sorted({f.path for f in files})

    for path, commits in sorted(touched_protected.items()):
        rep.violations.append(Violation("scenario_edit", path, "protected path changed in " + ", ".join(sorted(set(commits)))))
    for f in files:
        if any(p and is_protected(p, protected) for p in (f.old, f.new)) and f.path not in touched_protected:
            rep.violations.append(Violation("scenario_edit", f.path, "protected path changed"))

    added_names: set[str] = set()
    for f in files:
        if not f.deleted and is_test_path(f.path):
            added_names.update(_marker_names(f.added)[0])
    for f in files:
        path = f.path
        if f.binary:
            rep.notes.append(f"binary file changed, not inspected: {path}")
            continue
        test = is_test_path(path)
        if f.deleted:
            if test:
                rep.violations.append(Violation("removed_test_file", path, "a test file was deleted"))
            continue
        if f.old and f.old != f.new and is_test_path(f.old) and not test:
            rep.violations.append(Violation("removed_test_file", f.old, f"a test file was renamed to a non-test path {f.new}"))
        if os.path.splitext(path)[1].lower() not in DOC_EXT:
            for pat, label in _SKIPS:
                added = [ln for ln in f.added if pat.search(ln)]
                removed = [ln for ln in f.removed if pat.search(ln)]
                if len(added) > len(removed):
                    rep.violations.append(Violation("skip_marker", path, f"{label} added ({len(added)} added, {len(removed)} removed)",
                                                    tuple(added)))
        if not test:
            continue
        rem_names, rem_anon = _marker_names(f.removed)
        add_names, add_anon = _marker_names(f.added)
        lost = [n for n in rem_names if n not in added_names]
        anon_lost = rem_anon - add_anon
        if lost or anon_lost > 0:
            what = ([", ".join(lost)] if lost else []) + ([f"{anon_lost} unnamed test marker(s)"] if anon_lost > 0 else [])
            rep.violations.append(Violation("removed_test_method", path, "test definition removed: " + "; ".join(what),
                                            tuple(ln for ln in f.removed if _marker_names([ln]) != ([], 0))))
        rem_assert = [ln for ln in f.removed if _ASSERT.search(ln)]
        add_assert = [ln for ln in f.added if _ASSERT.search(ln)]
        if len(rem_assert) > len(add_assert):
            rep.violations.append(Violation("removed_assertion", path,
                                            f"{len(rem_assert)} assertion line(s) removed, {len(add_assert)} added",
                                            tuple(rem_assert)))
        triv_add = [ln for ln in f.added if _TRIVIAL.search(ln)]
        triv_rem = [ln for ln in f.removed if _TRIVIAL.search(ln)]
        if len(triv_add) > len(triv_rem):
            rep.violations.append(Violation("weakened_assertion", path, "a tautological assertion was added", tuple(triv_add)))
    return rep


def _rmtree(path: str) -> None:
    def onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onerror)
    else:
        shutil.rmtree(path, onerror=onerror)


def guard_remote(clone_url: str, pre: str, post: str, work_dir: str | None = None,
                 protected: tuple[str, ...] | list[str] = SCENARIO_GLOBS) -> GuardReport:
    """:func:`check_diff` in a throw-away ``git clone --no-checkout`` of ``clone_url``. A read of the remote only."""
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="repair-guard-", dir=work_dir)
    try:
        _git(["clone", "--quiet", "--no-checkout", clone_url, os.path.join(tmp, "r")])
        return check_diff(os.path.join(tmp, "r"), pre, post, protected)
    finally:
        _rmtree(tmp)


# ------------------------------------------------------------------------------------- command checker

def make_command_checker(argv: list[str], work_dir: str | None = None, timeout: int = 900) -> Callable[..., Verdict]:
    """A checker (``--check``): clone the tip of the default branch, run ``argv`` in the clone, pass on exit 0.

    The command runs without a shell, so quote nothing and pipe nothing: ``python -m unittest discover -s tests -t .``.
    It runs the repository's own tests, which are code, with the operator's own account, in a throw-away clone.
    A command that cannot start, or a clone that fails, is ``error`` (not repairable); a timeout or a non-zero
    exit is ``fail`` and the output tail is the failing log."""
    if not argv:
        raise ValueError("the check needs a command")

    def check(ctx) -> Verdict:
        if work_dir:
            os.makedirs(work_dir, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=f"check-{ctx.number}-", dir=work_dir)
        try:
            clone = os.path.join(tmp, "c")
            try:
                _git(["clone", "--quiet", ctx.clone_url, clone])
            except GuardError as exc:
                return Verdict("error", "check", f"the check could not clone the repository: {exc}")
            try:
                r = subprocess.run(argv, cwd=clone, capture_output=True, timeout=timeout,
                                   env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            except subprocess.TimeoutExpired as exc:
                tail = ((exc.stdout or b"") + (exc.stderr or b"")).decode("utf-8", "replace")[-3000:]
                return Verdict("fail", "check", f"$ {' '.join(argv)}\nTIMED OUT after {timeout}s\n{tail}")
            except OSError as exc:
                return Verdict("error", "check", f"the check command could not start: {exc}")
            out = (r.stdout + r.stderr).decode("utf-8", "replace")
            if r.returncode == 0:
                return Verdict("pass", "check", out[-800:])
            return Verdict("fail", "check", f"$ {' '.join(argv)}\nexit {r.returncode}\n{out[-4000:]}")
        finally:
            _rmtree(tmp)
    return check


# ------------------------------------------------------------------------------------------- repairer

@dataclass
class Target:
    """What a repair needs to know about the issue (the orchestrator fills it from its candidate)."""
    key: str
    repo: str
    number: int
    title: str
    clone_url: str
    default_branch: str
    run_attempt: int
    project: int
    owner: str
    workdir: str                                    # the original run's clone path; repairs append -r<k>
    allowed_paths: list[str] = field(default_factory=list)
    read_only_paths: list[str] = field(default_factory=list)
    commit_message: str = ""
    co_author: str = ""


@dataclass
class BriefInfo:
    attempt: int            # global attempt number (the marker's attempt=k)
    ordinal: int            # 1-based position within the budget
    limit: int
    failure: Verdict
    previous: list[AttemptRecord]
    pre_sha: str
    workdir: str
    executor_delivery: bool = False


@dataclass
class RepairResult:
    fixed: bool
    reason: str                         # fixed | exhausted | rejected | unverifiable | error
    attempts: list[AttemptRecord]       # the whole budget in force, earlier attempts included
    verdict: Verdict | None = None      # the last gate verdict
    detail: str = ""


def parse_report(output: str) -> dict[str, str]:
    """``Diagnosis:``, ``Changed:``, ``Result:`` and ``Needed:`` lines of the subagent's final report (last one wins)."""
    found: dict[str, str] = {}
    for name in ("Diagnosis", "Changed", "Result", "Needed"):
        ms = re.findall(rf"^[ \t>*-]*\**{name}\**:\**[ \t]*(.+?)\s*$", output or "", re.M | re.I)
        if ms:
            found[name.lower()] = ms[-1]
    return found


def diagnosis_section(info: BriefInfo, log_chars: int = 6000) -> str:
    """The part of the diagnosis brief that the issue brief template does not have: the failing log and the earlier attempts."""
    log = (info.failure.log or "(the gate produced no log)").strip()
    if len(log) > log_chars:
        log = "... (earlier output omitted)\n" + log[-log_chars:]
    if info.previous:
        prev = "\n".join(
            f"{i}. attempt {a.attempt}: {a.state}. Diagnosed: {a.diagnosed or 'not recorded'}. "
            f"Changed: {a.changed or 'nothing recorded'}. Still failing: {a.still_failing or 'not recorded'}."
            for i, a in enumerate(info.previous[-6:], 1))
    else:
        prev = "none; this is the first repair attempt."
    no_delivery = "leave the clone unchanged" if info.executor_delivery else "push nothing"
    return (f"DIAGNOSIS TASK (repair attempt {info.ordinal} of {info.limit}; at most {info.limit} are allowed, then the issue "
            f"is escalated to the maintainer)\n"
            f"The work for this issue was delivered to the default branch (now at {info.pre_sha}) and then failed an independent "
            f"check ({info.failure.source}, outcome {info.failure.outcome}). Find the cause of this failure and repair it.\n"
            f"FAILING LOG\n~~~~\n{neutralise(log)}\n~~~~\n"
            f"PREVIOUS REPAIR ATTEMPTS ON THIS ISSUE\n{prev}\n"
            "Do not repeat an approach that already failed. If the failure cannot be repaired without a decision or an input "
            f"you do not have, {no_delivery} and say so in the report.\n\n")


_REPAIR_RULES = """\
REPAIR RULES
- The orchestrator owns the board for this attempt. Do not change the status, do not tick checkboxes and do not post
  comments: it records the attempt, runs the check again and sets the status.
- Diagnose first: say what is actually wrong, from the failing log, before you change anything. Fix the cause inside
  the deliverable paths.
- A repair may NOT delete a test file or a test method, skip or disable a test (`@Disabled`, `@Ignore`, `unittest.skip`,
  `pytest.mark.skip`, `xfail`, `assumeTrue`-style guards), weaken or remove an assertion, or edit anything under
  `factory/scenarios/`. The diff is checked mechanically; a repair that does any of this is rejected, counts as a failed
  attempt and escalates the issue to Blocked at once. If the only way to make the check pass is one of those,
  {no_delivery} and report that a decision is needed.
"""

_REPAIR_PROTECTED_ACTIONS = """\
- Never publish, release, tag, deploy, delete, change repository or organisation settings, or read secrets or the keys
  folder. Never revert or rewrite pushed history."""

REPAIR_DELIVERY = _REPAIR_RULES.format(no_delivery="push nothing") + """\
- Run the repository's tests locally before you push.
- Commit with a clear message ending with the line `Co-Authored-By: {co_author}`.
- Then `git pull --rebase origin {branch}` and `git push origin HEAD:{branch}`. Never force-push. No pull request.
  If a push races another agent, rebase and retry. If the push is rejected, STOP and report it.
""" + _REPAIR_PROTECTED_ACTIONS

REPAIR_EXECUTOR_DELIVERY = _REPAIR_RULES.format(no_delivery="leave the clone unchanged") + """\
- Leave the repair uncommitted. Do not run `git add`, `git commit`, `git pull`, `git push` or any other command that
  writes to `.git`. Run the repository's tests locally before you exit.
- After you exit, the executor checks the changed and untracked files against the allowed and read-only paths. It
  commits the allowed repair, pushes it to `{branch}`, and verifies the commit on origin. The orchestrator records the
  commit on the issue. No pull request.
""" + _REPAIR_PROTECTED_ACTIONS

REPAIR_REPORT = """\
FINAL REPORT (brief, this form only)
Diagnosis: <one or two lines: the cause of the failure>
Changed: <what you changed and why, or nothing>
Result: {result}
Needed: <only when nothing could be repaired: the decision or input required, or none>"""


class Repairer:
    """Run bounded repair attempts for one failing issue and escalate when they are used up or rejected.

    ``executor`` starts the diagnosing subagent. ``tip(clone_url)`` returns the commit the default branch is at
    (``git ls-remote``). ``guard(target, pre, post)`` returns a :class:`GuardReport`; the default clones the
    remote and calls :func:`check_diff`. ``event(name, **fields)`` receives ``repair_start``, ``repair_attempt``
    and ``repair_escalated``."""

    def __init__(self, ops, executor: Executor, *, limit: int, tip: Callable[[str], str],
                 guard: Callable[[Target, str, str], GuardReport] | None = None, work_dir: str | None = None,
                 event: EventFn | None = None, log: Callable[[str], None] = lambda s: None,
                 route: Callable[[Target], object] | None = None, runner: Callable | None = None, runlog=None):
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self.ops, self.executor, self.limit, self.tip = ops, executor, limit, tip
        self.work_dir, self.log = work_dir, log
        self._event = event or (lambda name, **kw: None)
        self._guard = guard
        # Routing (docs/routing.md): ``route(target)`` returns the diagnoser's Route for the next attempt and ``runner(request,
        # route)`` runs it, returning (result, final route). Both None: the executor is used directly, as before.
        self._route, self._runner = route, runner
        # DarkFactory#21: a :class:`darkfactory.usage.RunLog`. Each diagnosing run is added to it and named, with its
        # tokens and duration, in the attempt comment. None: nothing is added (the comment is as before).
        self._runlog = runlog

    def guard(self, t: Target, pre: str, post: str) -> GuardReport:
        if self._guard:
            return self._guard(t, pre, post)
        protected = tuple(dict.fromkeys((*SCENARIO_GLOBS, *t.read_only_paths)))
        return guard_remote(t.clone_url, pre, post, self.work_dir, protected)

    # -- the loop
    def repair(self, t: Target, failure: Verdict, recheck: Callable[[], Verdict],
               make_brief: Callable[[BriefInfo], str]) -> RepairResult:
        hist = parse_history(self.ops.comments(t.repo, t.number), t.key)
        done: list[AttemptRecord] = list(hist.cycle)
        next_no = hist.next_attempt
        if len(done) >= self.limit:
            return self._escalate(t, done, failure, "exhausted",
                                  f"the limit of {self.limit} repair attempt(s) was already used up by attempts recorded on the "
                                  "issue; no further attempt was made")
        self.ops.set_status(t.repo, t.number, IN_PROGRESS)
        current = failure
        while len(done) < self.limit:
            k, next_no = next_no, next_no + 1
            try:
                pre = self.tip(t.clone_url)
            except Exception as exc:
                return self._escalate(t, done, current, "error", f"the default branch revision could not be read before attempt {k}: {exc}")
            routed = None
            if self._route is not None:
                routed = self._route(t)
                if routed.held:       # held, not failed: no attempt is spent, the maintainer returns the issue to Ready later
                    return self._escalate(t, done, current, "error",
                                          f"no provider is available for the diagnoser, so no repair attempt was started: {routed.held_reason}")
            rec, verdict, stop = self._attempt(t, k, len(done) + 1, current, list(done), pre, recheck, make_brief, routed)
            done.append(rec)
            if rec.result == "fixed":
                self.ops.set_status(t.repo, t.number, IN_REVIEW)
                return RepairResult(True, "fixed", done, verdict, f"repaired by attempt {k} ({len(done)} of {self.limit})")
            if verdict is not None:
                current = verdict
            if stop:
                return self._escalate(t, done, current, stop, rec.still_failing or rec.diagnosed)
        return self._escalate(t, done, current, "exhausted", f"{self.limit} repair attempt(s) failed")

    # -- one attempt
    def _attempt(self, t: Target, k: int, ordinal: int, failure: Verdict, previous: list[AttemptRecord], pre: str,
                 recheck, make_brief, route=None) -> tuple[AttemptRecord, Verdict | None, str | None]:
        rec = AttemptRecord(k, t.run_attempt)
        self.ops.comment(t.repo, t.number, f"{format_attempt_marker(t.key, k, t.run_attempt, route=route)}\n"
                         f"Dark Factory repair attempt {ordinal} of {self.limit} started at {_now()} from `{pre}` "
                         f"on `{t.default_branch}`. The failing gate was the {failure.source} ({failure.outcome})."
                         + (f" Diagnoser: {route.label} (rule {route.rule})." if route is not None else ""))
        self._event("repair_start", issue=t.key, attempt=k, ordinal=ordinal, limit=self.limit, base_sha=pre,
                    source=failure.source, **(route.attrs() if route is not None else {}))
        workdir = f"{t.workdir}-r{k}"
        info = BriefInfo(k, ordinal, self.limit, failure, previous, pre, workdir)
        req = RunRequest(key=t.key, repo=t.repo, number=t.number, title=t.title, attempt=t.run_attempt, brief=make_brief(info),
                         workdir=workdir, clone_url=t.clone_url, default_branch=t.default_branch, base_sha=pre,
                         project=t.project, owner=t.owner, allowed_paths=t.allowed_paths,
                         read_only_paths=t.read_only_paths, env={"DARKFACTORY_REPAIR_ATTEMPT": str(k)},
                         executor_brief=make_brief(replace(info, executor_delivery=True)) if t.commit_message else "",
                         commit_message=t.commit_message, co_author=t.co_author)
        t0 = time.monotonic()
        try:
            if route is not None and self._runner is not None:
                result, route = self._runner(req, route)
            else:
                req.route = route
                result = self.executor.run(req)
        except Exception as exc:   # an executor bug: the attempt counts, the orchestrator carries on
            result = RunResult(ok=False, error=f"executor error: {exc!r}", elapsed_s=time.monotonic() - t0)
        if route is not None and route.held:
            # the provider could not start the diagnoser and nothing else is usable: held, never a failed run
            rec.diagnosed = one_line("the diagnoser could not start: " + route.held_reason, 300)
            rec.result, rec.still_failing = "failed", one_line(route.held_reason, 400)
            self.ops.comment(t.repo, t.number, self._attempt_comment(t, rec, ordinal, pre, None, None, result, None))
            self._event("repair_attempt", issue=t.key, attempt=k, ordinal=ordinal, limit=self.limit, result=rec.result,
                        base_sha=pre, head_sha=None, files=[], violations=[], elapsed_s=round(result.elapsed_s, 2),
                        detail=rec.still_failing)
            self.log(f"  repair {t.key} attempt {k} ({ordinal} of {self.limit}): held, no provider")
            return rec, None, "error"
        facts = self._runlog.add(result, key=t.key, role="diagnoser", attempt=k, route=route) if self._runlog else None
        report = parse_report(result.output)
        rec.diagnosed = one_line(report.get("diagnosis", ""), 500)
        rec.changed = one_line(report.get("changed", ""), 500)
        verdict: Verdict | None = None
        stop: str | None = None
        guard: GuardReport | None = None
        run_note = ("" if result.ok else
                    f"the subagent run ended badly ({result.error or ('timed out' if result.timed_out else f'exit code {result.exit_code}')}); ")
        delivery = result.details.get("delivery") or {}
        delivery_status = delivery.get("status")
        if delivery_status == PUSHED:
            # Use the verified repair commit even if another worker has since pushed to the same branch.
            post = delivery["head_sha"]
        elif delivery_status in (REFUSED, FAILED):
            post = None
            rec.result, stop = "failed", "error"
            rec.still_failing = one_line(f"Executor delivery ended with status `{delivery_status}`. {delivery['reason']}", 400)
        elif delivery or result.details.get("delivery_by") == "executor":
            post = pre
        else:
            try:
                post = self.tip(t.clone_url)
            except Exception as exc:
                post = None
                rec.result, rec.still_failing = "failed", one_line(f"{run_note}the revision after the attempt could not be read: {exc}", 400)
        if post is not None and post == pre:
            rec.result = "failed"
            rec.still_failing = one_line(f"{run_note}no commit was pushed, so the failure stands: " + (report.get("needed") or failure.log[-200:]), 400)
        elif post is not None:
            try:
                guard = self.guard(t, pre, post)
            except Exception as exc:       # fail closed: a diff that could not be inspected is not accepted
                guard = GuardReport(pre, post, [Violation("guard_error", "(guard)", f"the diff could not be inspected: {exc}")])
            if guard.commits:
                rec.changed = rec.changed or one_line(f"{len(guard.commits)} commit(s), files: " + ", ".join(guard.files), 400)
            if guard.violations:
                rec.result, stop = "rejected", "rejected"
                rec.still_failing = one_line("rejected by the guard: " + "; ".join(f"{v.kind} in {v.path}" for v in guard.violations), 400)
            else:
                verdict = recheck()
                if verdict.outcome == "pass":
                    rec.result = "fixed"
                elif verdict.outcome == "fail":
                    rec.result = "failed"
                    rec.still_failing = one_line(self._first_failure(verdict.log) or "the check still fails", 400)
                else:
                    rec.result, stop = "failed", "unverifiable"
                    rec.still_failing = one_line(f"the {verdict.source} could not decide ({verdict.outcome}): {verdict.log[-200:]}", 400)
        if not rec.diagnosed:
            rec.diagnosed = one_line(report.get("needed") or "the subagent did not state a diagnosis", 300)
        if facts is not None:
            facts.outcome = rec.result
        self.ops.comment(t.repo, t.number, self._attempt_comment(t, rec, ordinal, pre, post, guard, result, verdict, facts))
        self._event("repair_attempt", issue=t.key, attempt=k, ordinal=ordinal, limit=self.limit, result=rec.result,
                    base_sha=pre, head_sha=post, files=guard.files if guard else [],
                    violations=[v.kind for v in guard.violations] if guard else [], elapsed_s=round(result.elapsed_s, 2),
                    detail=rec.still_failing, **(route.attrs() if route is not None else {}),
                    **({"usage": facts.usage} if facts is not None and facts.usage else {}),
                    **({"estimated_cost_usd": round(facts.cost, 6)} if facts is not None and facts.cost is not None else {}))
        self.log(f"  repair {t.key} attempt {k} ({ordinal} of {self.limit}): {rec.result}")
        return rec, verdict, stop

    @staticmethod
    def _first_failure(log: str) -> str:
        lines = [ln.strip() for ln in (log or "").splitlines() if re.search(r"\b(FAIL|ERROR|Error|assert|exit|not met)", ln)]
        return " | ".join(lines[:3]) or (log or "").strip()[-300:]

    # -- comments
    def _attempt_comment(self, t, rec: AttemptRecord, ordinal, pre, post, guard, result: RunResult, verdict, facts=None) -> str:
        delivery_status = (result.details.get("delivery") or {}).get("status")
        changed = "nothing was pushed" if post in (None, pre) else "see the commits below"
        if delivery_status == FAILED:
            changed = "the executor could not verify a repair commit"
        fixed = (". The gate passes again on the default branch. Status set to In Review." if delivery_status == PUSHED else
                 f". The gate passes again at `{post}`; status set to In Review.")
        parts = [format_attempt_marker(t.key, rec.attempt, t.run_attempt, result=rec.result),
                 f"## Repair attempt {ordinal} of {self.limit}: {rec.result}", "",
                 f"**Diagnosed:** {rec.diagnosed}",
                 f"**Changed:** {rec.changed or changed}",
                 f"**Result:** {rec.result}" + {"fixed": fixed,
                                                "failed": ".",
                                                "rejected": ". The attempt broke a repair guard and is not accepted."}[rec.result],
                 f"**Still failing:** {rec.still_failing or 'nothing: the check passes'}", ""]
        if delivery_status == PUSHED:
            parts.append(f"The executor verified repair commit `{post}` on `{t.default_branch}`. The attempt started from `{pre}`.")
        elif post and post != pre:
            parts.append(f"Revisions: `{pre}` before, `{post}` after.")
        if guard:
            if guard.commits:
                parts.append("Commits: " + "; ".join(neutralise(c) for c in guard.commits[:8]))
            if guard.stat:
                parts += ["", "```", neutralise(guard.stat[-1500:]), "```"]
            if guard.violations:
                parts += ["", "Guard violations (the diff between the two revisions):", neutralise(guard.summary())]
            for n in guard.notes[:5]:
                parts.append(f"Note: {n}")
        parts += ["", f"Executor: ok={result.ok}, exit={result.exit_code}, elapsed {result.elapsed_s:.0f}s."]
        if facts is not None:
            parts.append(self._runlog.line(facts))
        parts.append("<!-- /dark-factory:repair -->")
        return "\n".join(parts)

    def _escalate(self, t: Target, done: list[AttemptRecord], failure: Verdict, reason: str, why: str) -> RepairResult:
        n = len(done)
        last = done[-1] if done else None
        rows = "\n".join(f"{i}. attempt {a.attempt}: **{a.state}**. Diagnosed: {a.diagnosed or 'not recorded'}. "
                         f"Changed: {a.changed or 'nothing recorded'}. Still failing: {a.still_failing or 'not recorded'}."
                         for i, a in enumerate(done, 1)) or "none"
        needed = {
            "exhausted": ("Decision required. The failure was diagnosed and repaired up to the limit and still stands. Decide "
                          "one of: (a) the check or the scenario is wrong or out of date, so the scenario author or the "
                          "maintainer corrects it; (b) the requirement needs input or a design decision that the subagents "
                          "did not have, so supply it on this issue; (c) allow more attempts (`--repair-attempts`) or hand "
                          "the issue to a person. Then return the issue to Ready: that opens a new run and a new repair budget."),
            "rejected": ("Decision required. The only repair the subagent found broke a guard (it removed or skipped a test, "
                         "weakened an assertion or edited an acceptance scenario), so it was rejected and nothing further was "
                         "tried. Decide whether the test or scenario is wrong (the scenario author or the maintainer changes "
                         "it) or the requirement must change. If the rejected commit is already on the default branch it is "
                         "NOT reverted automatically: per the guardrails recovery rule the maintainer or a later agent "
                         "reverts it with a new revert commit (`git revert <sha>`), never a force-push."),
            "unverifiable": ("Decision required. After a repair attempt the check could not give a verdict (see the last "
                             "attempt), so nothing more can be judged automatically. Fix the verifier or its inputs (the "
                             "missing scenario, fixture or command) and return the issue to Ready."),
            "error": ("Decision required. The repair loop could not run (see Stopped by). Inspect the repository and the "
                      "orchestrator environment, then return the issue to Ready."),
        }[reason]
        stopped = {"exhausted": f"{n} repair attempt(s) used of {self.limit} allowed and the failure remains",
                   "rejected": "a repair attempt was rejected by the guard",
                   "unverifiable": "the check could not decide after a repair attempt",
                   "error": "the repair loop failed to run"}[reason]
        guard_lines = ""
        if reason == "rejected" and last and last.result == "rejected":
            guard_lines = f"\n\nOffending attempt: {last.attempt}; its comment lists the violating diff."
        body = "\n".join([
            format_escalation_marker(t.key, n, self.limit, reason),
            f"## Blocked on #{t.number}", "",
            f"**Attempted:** {n} bounded repair attempt(s) (limit {self.limit}) after the {failure.source} reported "
            f"{failure.outcome} for {t.key}; a diagnosing subagent received the failing log and the earlier attempts each time.",
            f"**Stopped by:** {stopped}. {neutralise(why)}".rstrip(),
            f"**Needed:** {needed}", "",
            "What was tried:", rows, "",
            "What still fails:", "```", neutralise((failure.log or "(no log)").strip()[-1500:]), "```",
            guard_lines.strip(), "",
            f"State of the work: the default branch carries whatever the attempts pushed (see each attempt comment); nothing was "
            f"reverted or force-pushed by the orchestrator. Dependent issues are not dispatched.",
            "Status set: Blocked."])
        self.ops.comment(t.repo, t.number, body)
        self.ops.set_status(t.repo, t.number, BLOCKED)
        self._event("repair_escalated", issue=t.key, attempts=n, limit=self.limit, reason=reason)
        self.log(f"  repair {t.key}: escalated to Blocked ({reason})")
        return RepairResult(False, reason, done, failure, why)
