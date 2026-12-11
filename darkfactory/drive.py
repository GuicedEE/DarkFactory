"""Keep working until the board is complete (DarkFactory#15, docs/orchestrate.md#driving-a-board).

A thin layer over :class:`darkfactory.orchestrate.Orchestrator`. The orchestrator already re-reads the board after every
issue, promotes the Blocked issues whose native blockers are satisfied (its own rule, validated by ``ensure_valid``) and
starts the next slice, within one run. This module adds what a long board needs around that loop:

* a **gate** the orchestrator asks before every start: pause, failure budget, time budget. Nothing new starts once it
  says stop; the issue in flight finishes (:class:`Gate`);
* an explicit, structured **stop condition** with an exit code the workflow can use (:data:`EXIT_CODES`);
* the **pause switch** (:func:`make_pause_check`): the repository variable ``DARK_FACTORY_PAUSED`` is ``true``, or the board's
  tracking issue carries the label ``factory-paused``;
* the **successor decision** (:func:`decide_successor`): when to dispatch a fresh run of the caller workflow, and when never;
* one **board status comment** per run id on the tracking issue (or the step summary), and a completion comment when the
  board is complete (:func:`render_status`, :func:`post_status`);
* ``python -m darkfactory.drive dispatch``: the one ``gh workflow run`` that starts the successor.

State lives on the board and on the issues, never in the run, so a resume or a successor continues from the same place.
The drive never sets Done, never opens a pull request and never touches secrets, variables or labels: it reads them.
Python 3.11+, standard library only.

Command line (the same options as ``darkfactory.orchestrate`` plus the ones below)::

    python -m darkfactory.drive <project> [orchestrate options] [--time-budget-minutes M] [--failure-budget N]
        [--generation G] [--max-generation G] [--tracking-issue N] [--repository OWNER/REPO]
    python -m darkfactory.drive dispatch        dispatch the successor run (reads DF_* and GH_TOKEN from the environment)

Exit code of the run: 0 ``complete``, 10 ``waiting``, 11 ``paused``, 12 ``failure-budget``, 13 ``time-budget``, 14 ``no-ready``,
2 refused (invalid, incomplete or unreadable board, preflight failed, bad arguments), 130 interrupted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping

from darkfactory import orchestrate as orch_mod
from darkfactory.orchestrate import BLOCKED, DONE, IN_REVIEW, Orchestrator, Refused, history
from darkfactory.runners import MODES as RUNNER_MODES
from darkfactory.snapshot import Snapshot

COMPLETE, WAITING, PAUSED, FAILURE_BUDGET, TIME_BUDGET, NO_READY = (
    "complete", "waiting", "paused", "failure-budget", "time-budget", "no-ready")
STOPS = (COMPLETE, WAITING, PAUSED, FAILURE_BUDGET, TIME_BUDGET, NO_READY)
REFUSED = "refused"
EXIT_CODES = {COMPLETE: 0, WAITING: 10, PAUSED: 11, FAILURE_BUDGET: 12, TIME_BUDGET: 13, NO_READY: 14, REFUSED: 2}
INTERRUPTED_EXIT = 130

PAUSE_LABEL = "factory-paused"
PAUSE_VARIABLE = "DARK_FACTORY_PAUSED"
DEFAULT_TIME_BUDGET_MINUTES = 320        # 5 h 20 min: forty minutes of margin before GitHub's six-hour job limit
DEFAULT_FAILURE_BUDGET = 3
DEFAULT_MAX_GENERATION = 20
SAFETY_MARGIN_MINUTES = 5                # a derived budget stays this far inside the job timeout
STATUS_MARKER = "dark-factory:board-status"
_STATE = re.compile(rf"<!--\s*{STATUS_MARKER}-state\s+stop=(\S+)\s+digest=(\w+)\s*-->")
LIST_LIMIT = 15
_REF = re.compile(r"^refs/(?:heads|tags)/[A-Za-z0-9._/-]+$")
_WORKFLOW_FILE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]+\.ya?ml$")


def _truthy(value: object) -> bool:
    return str(value or "").strip().lower() == "true"


# ------------------------------------------------------------------------------------------------ configuration

@dataclass(frozen=True)
class DriveConfig:
    time_budget_s: float = DEFAULT_TIME_BUDGET_MINUTES * 60
    failure_budget: int = DEFAULT_FAILURE_BUDGET          # failed issues in one run; 0 turns the budget off
    generation: int = 1                                   # 1 for a run that no successor started
    max_generation: int = DEFAULT_MAX_GENERATION          # a chain of successors ends here
    repository: str = ""                                  # OWNER/REPO of the caller; holds the variable and the tracking issue
    tracking_issue: int | None = None
    paused_at_start: bool = False                         # the variable as the workflow read it when the job started
    run_id: str = ""
    run_url: str = ""
    runner_kind: str = ""

    def __post_init__(self):
        if self.time_budget_s <= 0:
            raise ValueError("the time budget must be positive")
        if self.failure_budget < 0 or self.generation < 1 or self.max_generation < 1:
            raise ValueError("failure budget, generation and max generation must not be negative or zero")


def resolve_time_budget(minutes: float | None, job_timeout_minutes: float | None) -> float:
    """Seconds. An explicit positive ``minutes`` wins. Otherwise 5 h 20 min, kept :data:`SAFETY_MARGIN_MINUTES` inside the job
    timeout when one is known (an installation token lasts an hour, so the workflow's default timeout is short)."""
    if minutes and minutes > 0:
        return minutes * 60
    budget = float(DEFAULT_TIME_BUDGET_MINUTES)
    if job_timeout_minutes and job_timeout_minutes > 0:
        budget = min(budget, max(1.0, job_timeout_minutes - SAFETY_MARGIN_MINUTES))
    return budget * 60


# ------------------------------------------------------------------------------------------------ pause and the gate

def make_pause_check(ops, repository: str = "", tracking_issue: int | None = None, *, paused_at_start: bool = False,
                     log: Callable[[str], None] = lambda s: None) -> Callable[[], str | None]:
    """A function returning why the board is paused, or None. It is read before every start, so a pause set while the
    run is in flight stops the next start.

    Paused when the repository variable ``DARK_FACTORY_PAUSED`` is ``true`` (the value the workflow read at the start of the
    job, or the live value when the identity can read it), or when the tracking issue carries the label ``factory-paused``.
    A variable that cannot be read live falls back to the value at the start. A label that cannot be read holds the starts
    (fails closed) and says so: a pause that is not honoured is worse than a run that ends early."""
    warned: set[str] = set()

    def warn(what: str, exc: Exception) -> None:
        if what not in warned:
            warned.add(what)
            log(f"warning: could not read {what} ({exc}); {'using the value at the start of the job' if what == 'the variable' else 'holding new starts'}")

    def check() -> str | None:
        live = None
        if repository and hasattr(ops, "repo_variable"):
            try:
                live = ops.repo_variable(repository, PAUSE_VARIABLE)
            except Exception as exc:
                warn("the variable", exc)
        if paused_at_start or _truthy(live):
            return f"the repository variable {PAUSE_VARIABLE} is true"
        if repository and tracking_issue and hasattr(ops, "issue_labels"):
            try:
                labels = ops.issue_labels(repository, tracking_issue)
            except Exception as exc:
                warn("the pause label", exc)
                return f"the label {PAUSE_LABEL} on {repository}#{tracking_issue} could not be read, so new starts are held"
            if PAUSE_LABEL in labels:
                return f"the label {PAUSE_LABEL} is on {repository}#{tracking_issue}"
        return None
    return check


class Gate:
    """Asked by the orchestrator before every start. Returns ``paused``, ``failure-budget`` or ``time-budget``, or None to go on."""

    def __init__(self, orch: Orchestrator, cfg: DriveConfig, pause_check: Callable[[], str | None],
                 clock: Callable[[], float] = time.monotonic):
        self.orch, self.cfg, self.pause_check, self.clock = orch, cfg, pause_check, clock
        self.started = clock()
        self.pause_reason: str | None = None

    def failed(self) -> int:
        return sum(1 for o in self.orch.report.outcomes.values() if o.outcome == "failed")

    def elapsed(self) -> float:
        return self.clock() - self.started

    def __call__(self) -> str | None:
        self.pause_reason = self.pause_check()
        if self.pause_reason:
            return PAUSED
        if self.cfg.failure_budget and self.failed() >= self.cfg.failure_budget:
            return FAILURE_BUDGET
        if self.elapsed() >= self.cfg.time_budget_s:
            return TIME_BUDGET
        return None


# ------------------------------------------------------------------------------------------------ the board at the end

@dataclass
class BoardState:
    finished: int = 0                                          # In Review, Done or closed
    unfinished: list[str] = field(default_factory=list)
    waiting: dict[str, str] = field(default_factory=dict)      # issue -> why it waits on the maintainer
    dispatchable: list[str] = field(default_factory=list)      # Ready, no unfinished blocker, and not held

    @property
    def total(self) -> int:
        return self.finished + len(self.unfinished)


def assess_board(snap: Snapshot, queue, ops, report, accept_in_review: bool = True) -> BoardState:
    """What is left, read from the snapshot and the run markers.

    An unfinished issue **waits on the maintainer** when it is Blocked after a run (it carries a run marker: a protected
    action, a decision, a missing secret or a failure), Blocked with no native blocker, held back by a blocker that is not on
    the board, or when any of its unfinished blockers waits. The board is ``waiting`` when every unfinished issue does."""
    items = snap.by_key()
    ext = {h["key"]: "; ".join(h["reasons"]) for h in queue.externally_blocked}
    entries = {e.key: e for e in queue.entries}
    unfinished = [*entries, *ext]
    finished = sum(1 for i in snap.items if not i.archived and i.status != "No Action"
                   and (i.state == "CLOSED" or i.status == DONE or (accept_in_review and i.status == IN_REVIEW)))
    state = BoardState(finished, unfinished)
    roots: dict[str, str] = dict(ext)
    for key, e in entries.items():
        it = items[key]
        if it.status != BLOCKED:
            continue
        markers = history(ops.comments(it.repo, it.number), key).markers
        outcome = report.outcomes.get(key)
        if markers:
            last = markers[-1]
            if outcome is not None and outcome.outcome in ("failed", "blocked"):
                roots[key] = (f"failed in this run ({outcome.detail[:120]}); see its Blocked comment" if outcome.outcome == "failed"
                              else "stopped at Blocked by its subagent: a decision, a protected action or a missing secret; see its comment")
            elif last.outcome == "failed":
                roots[key] = "its last run failed; see its Blocked comment"
            else:
                roots[key] = "Blocked after a run: a decision, a protected action or a missing secret; see its comment"
        elif not it.blocked_by:
            roots[key] = "Blocked with no native blockers: the maintainer returns it to Ready"
    stuck = dict(roots)
    changed = True
    while changed:
        changed = False
        for key in unfinished:
            if key in stuck:
                continue
            behind = [b for b in items[key].blocked_by if b in stuck]
            if behind:
                stuck[key] = "waits for " + ", ".join(behind)
                changed = True
    state.waiting = {k: stuck[k] for k in unfinished if k in stuck}
    state.dispatchable = [e.key for e in queue.entries if e.dispatchable and e.key not in report.held]
    return state


def classify(orch_stop: str | None, state: BoardState) -> str:
    """The stop condition. A gate that stopped the run decides, unless nothing is left at all."""
    if not state.unfinished:
        return COMPLETE
    if orch_stop:
        return orch_stop
    if all(k in state.waiting for k in state.unfinished):
        return WAITING
    return NO_READY


# ------------------------------------------------------------------------------------------------ successor

def decide_successor(stop: str, *, completed: int, generation: int, max_generation: int, dispatchable: int,
                     dry_run: bool = False, pause_check: Callable[[], str | None] | None = None) -> tuple[bool, str]:
    """(dispatch, reason). A successor run is dispatched only when this one stopped for time, or ran out of slices with
    dispatchable work left; never after ``complete``, ``waiting``, ``paused`` or ``failure-budget``; never when this run completed
    nothing (a chain that makes no progress ends); never past ``max_generation``; never when the board is paused now."""
    if dry_run:
        return False, "a dry run never dispatches"
    if stop in (COMPLETE, WAITING, PAUSED, FAILURE_BUDGET, REFUSED):
        return False, f"the run ended {stop}; nothing is dispatched after that"
    if stop == NO_READY and dispatchable == 0:
        return False, "nothing is dispatchable"
    if completed == 0:
        return False, "this run completed no issue, so a successor would make no progress"
    if generation >= max_generation:
        return False, f"generation {generation} reached the cap of {max_generation}"
    if pause_check is not None:
        why = pause_check()
        if why:
            return False, f"the board is paused now: {why}"
    return True, "time budget reached" if stop == TIME_BUDGET else f"{dispatchable} dispatchable issue(s) remain"


def dispatch_command(env: Mapping[str, str]) -> list[str]:
    """The ``gh workflow run`` that starts the successor of the caller workflow, from the ``DF_*`` environment.

    ``DF_WORKFLOW_REF`` is GitHub's ``github.workflow_ref``, which names the caller (``OWNER/REPO/.github/workflows/F.yml@refs/heads/B``)
    inside a reusable workflow. The inputs the caller must declare are ``generation``, ``runner-mode`` and ``dry-run``
    (always ``false``: a dry run never dispatches)."""
    ref_spec = (env.get("DF_WORKFLOW_REF") or "").strip()
    repo = (env.get("DF_REPOSITORY") or "").strip()
    generation = (env.get("DF_NEXT_GENERATION") or "").strip()
    mode = (env.get("DF_RUNNER_MODE") or "auto").strip()
    path, _, ref = ref_spec.partition("@")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError(f"DF_REPOSITORY must be OWNER/REPO, not {repo!r}")
    if not path.startswith(repo + "/") or not _WORKFLOW_FILE.match(path[len(repo) + 1:]):
        raise ValueError(f"DF_WORKFLOW_REF {ref_spec!r} does not name a workflow file of {repo}")
    if not _REF.match(ref):
        raise ValueError(f"DF_WORKFLOW_REF {ref_spec!r} has no branch or tag ref")
    if not generation.isdigit() or int(generation) < 2:
        raise ValueError(f"DF_NEXT_GENERATION must be a number of 2 or more, not {generation!r}")
    if mode not in RUNNER_MODES:
        raise ValueError(f"DF_RUNNER_MODE must be one of {', '.join(RUNNER_MODES)}, not {mode!r}")
    return ["gh", "workflow", "run", path[len(repo) + 1:], "--repo", repo, "--ref", ref.split("/", 2)[2],
            "-f", f"generation={int(generation)}", "-f", f"runner-mode={mode}", "-f", "dry-run=false"]


def dispatch(env: Mapping[str, str], run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run,
             out: Callable[[str], None] = print) -> int:
    try:
        argv = dispatch_command(env)
    except ValueError as exc:
        out(f"::error title=Dark Factory::cannot dispatch the successor: {exc}")
        return 2
    out("dispatching the successor: " + " ".join(argv))
    r = run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=120)
    if r.returncode:
        out(f"::error title=Dark Factory::the successor was not dispatched: {(r.stderr or r.stdout).strip()[:300]} "
            "(the caller must declare the inputs generation, runner-mode and dry-run, and the token needs actions: write)")
        return 1
    out("successor dispatched")
    return 0


# ------------------------------------------------------------------------------------------------ result and comment

@dataclass
class DriveResult:
    stop: str
    exit_code: int
    generation: int = 1
    completed: list[str] = field(default_factory=list)       # In Review or Done at the end of their run
    failed: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)         # stopped at Blocked by their subagent
    waiting: dict[str, str] = field(default_factory=dict)
    dispatchable: list[str] = field(default_factory=list)
    held: dict[str, list[str]] = field(default_factory=dict)
    finished: int = 0
    total: int = 0
    elapsed_s: float = 0.0
    pause_reason: str | None = None
    refused: str | None = None
    successor: bool = False
    successor_reason: str = ""
    board: str = ""
    runlog: object = None          # DarkFactory#21: the run's :class:`darkfactory.usage.RunLog` (models, tokens, time); None: not reported

    @property
    def next_generation(self) -> int:
        return self.generation + 1

    def digest(self) -> str:
        """What the board looks like to the maintainer. A run that completed nothing and ends in the same digest as the last
        status comment says nothing new, so it posts nothing."""
        basis = json.dumps([self.stop, sorted(self.waiting.items()), sorted(self.failed), self.refused or ""])
        return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> dict:
        return {"stop": self.stop, "exit_code": self.exit_code, "generation": self.generation, "completed": self.completed,
                "failed": self.failed, "blocked": self.blocked, "waiting": self.waiting, "dispatchable": self.dispatchable,
                "held": self.held, "finished": self.finished, "total": self.total, "elapsed_s": round(self.elapsed_s, 1),
                "pause_reason": self.pause_reason, "refused": self.refused, "successor": self.successor,
                "successor_reason": self.successor_reason}


_HEADLINE = {
    COMPLETE: "the board is complete",
    WAITING: "waiting on the maintainer",
    PAUSED: "paused",
    FAILURE_BUDGET: "the failure budget is used up",
    TIME_BUDGET: "the time budget is used up",
    NO_READY: "nothing is dispatchable",
    REFUSED: "the board was refused",
}


def _bullets(rows: list[str]) -> list[str]:
    out = [f"- {r}" for r in rows[:LIST_LIMIT]]
    if len(rows) > LIST_LIMIT:
        out.append(f"- and {len(rows) - LIST_LIMIT} more")
    return out


def render_status(r: DriveResult, cfg: DriveConfig) -> str:
    """The board status comment: short, one per run id. The first line is the marker that makes a re-run update it."""
    run = f"[run {cfg.run_id}]({cfg.run_url})" if cfg.run_url else (f"run {cfg.run_id}" if cfg.run_id else "this run")
    where = f", {cfg.runner_kind} runner" if cfg.runner_kind else ""
    lines = [f"<!-- {STATUS_MARKER} run={cfg.run_id or 'local'} -->",
             f"<!-- {STATUS_MARKER}-state stop={r.stop} digest={r.digest()} -->",
             f"## Dark Factory: {_HEADLINE.get(r.stop, r.stop)}" + (f" (board {r.board})" if r.board else ""), "",
             f"**Stop condition:** `{r.stop}`. {run}, generation {r.generation}{where}, {int(r.elapsed_s // 60)} min.", ""]
    if r.stop == COMPLETE:
        lines += [f"**Complete:** all {r.total} issue(s) are In Review or Done. Nothing is left to dispatch, and no further run is started.", ""]
    else:
        lines += [f"**Complete:** {r.finished} of {r.total} issue(s) are In Review or Done.", ""]
    if r.completed:
        lines += [f"**Finished this run ({len(r.completed)}):** " + ", ".join(f"`{k}`" for k in r.completed[:LIST_LIMIT])
                  + (f" and {len(r.completed) - LIST_LIMIT} more" if len(r.completed) > LIST_LIMIT else ""), ""]
    if r.failed:
        lines += [f"**Failed this run ({len(r.failed)}):** " + ", ".join(f"`{k}`" for k in r.failed[:LIST_LIMIT])
                  + ". Each is Blocked with a comment and is not retried.", ""]
    if r.waiting:
        lines += [f"**Waiting on the maintainer ({len(r.waiting)}):**"] + _bullets([f"`{k}`: {v}" for k, v in r.waiting.items()]) + [""]
    if r.held:
        lines += [f"**Held ({len(r.held)}):**"] + _bullets([f"`{k}`: {'; '.join(v)}" for k, v in r.held.items()]) + [""]
    if r.refused:
        lines += [f"**Refused:** {r.refused[:300]}", ""]
    next_ = {
        COMPLETE: "No action needed.",
        WAITING: "Nothing runs until you act. Answer the decision, do the protected action or add the missing secret, then set the issue to Ready; "
                 "the next event or poll continues from there.",
        PAUSED: f"{(r.pause_reason or 'paused').capitalize()}. The issue in flight finished and no new issue started. "
                f"To resume, remove the label {PAUSE_LABEL} or set {PAUSE_VARIABLE} to false; the next event or poll continues from the same place.",
        FAILURE_BUDGET: "Read the Blocked comment of each failed issue, then return it to Ready or give another direction; "
                        "the next event or poll continues with the remaining Ready issues.",
        TIME_BUDGET: (f"A successor run (generation {r.next_generation}) was dispatched." if r.successor
                      else f"No successor run was dispatched: {r.successor_reason}. The next event or poll continues."),
        NO_READY: (f"A successor run (generation {r.next_generation}) was dispatched." if r.successor
                   else "Nothing can start until the held or unfinished issues above are fixed; the next event or poll looks again."),
        REFUSED: "Fix the board or the setup named above; nothing was started.",
    }[r.stop]
    if r.runlog is not None:
        lines += [r.runlog.totals_line(), ""]
    lines += [f"**Next:** {next_}"]
    return "\n".join(lines)


def last_status(comments: list[str]) -> tuple[str, str] | None:
    """(stop, digest) of the newest board status comment among ``comments``, or None."""
    found = None
    for text in comments:
        for m in _STATE.finditer(text):
            found = (m.group(1), m.group(2))
    return found


def post_status(ops, cfg: DriveConfig, r: DriveResult, *, dry_run: bool = False, summary_path: str | None = None,
                out: Callable[[str], None] = print) -> str:
    """Write the status to the step summary and, when a tracking issue is configured, post or update the one comment of this
    run id. Returns what happened: ``created``, ``updated``, ``unchanged`` (same state as the last status and nothing completed),
    ``summary`` (no tracking issue or a dry run) or ``failed``. A failure to comment is reported, never raised."""
    body = render_status(r, cfg)
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(l for l in body.splitlines() if not l.startswith("<!--")) + "\n")
                if r.runlog is not None:       # the per-run table: one row per subagent run, a totals row (DarkFactory#21)
                    fh.write("\n" + r.runlog.summary())
        except OSError as exc:
            out(f"warning: could not write the step summary ({exc})")
    if dry_run or not (cfg.repository and cfg.tracking_issue):
        out("board status: " + ("dry run, nothing posted" if dry_run else "no tracking issue; see the step summary"))
        return "summary"
    try:
        existing = ops.comments(cfg.repository, cfg.tracking_issue)
        previous = last_status(existing)
        marker = body.split("\n", 1)[0]
        if previous and previous[1] == r.digest() and not r.completed and not any(marker in c for c in existing):
            out(f"board status: unchanged since the last status comment ({r.stop}); nothing posted")
            return "unchanged"
        what = ops.upsert_comment(cfg.repository, cfg.tracking_issue, marker, body)
        out(f"board status: {what} on {cfg.repository}#{cfg.tracking_issue}")
        return what
    except Exception as exc:
        out(f"::warning title=Dark Factory::could not post the board status on {cfg.repository}#{cfg.tracking_issue}: {exc}")
        return "failed"


# ------------------------------------------------------------------------------------------------ the drive

def drive(orch: Orchestrator, cfg: DriveConfig, *, pause_check: Callable[[], str | None] | None = None,
          clock: Callable[[], float] = time.monotonic, summary_path: str | None = None,
          out: Callable[[str], None] = print) -> DriveResult:
    """Run ``orch`` to a stop condition and report it. Never raises for a refusal: the result says ``refused``."""
    pause = pause_check or make_pause_check(orch.ops, cfg.repository, cfg.tracking_issue,
                                            paused_at_start=cfg.paused_at_start, log=orch.log)
    gate = Gate(orch, cfg, pause, clock)
    orch.gate = gate
    orch.start_fields = {"generation": cfg.generation, "time_budget_s": cfg.time_budget_s, "failure_budget": cfg.failure_budget}
    report = orch.run()
    outcomes = report.outcomes
    result = DriveResult(stop=REFUSED, exit_code=EXIT_CODES[REFUSED], generation=cfg.generation, board=str(orch.project),
                         completed=[k for k, o in outcomes.items() if o.outcome in ("review", "done")],
                         failed=[k for k, o in outcomes.items() if o.outcome == "failed"],
                         blocked=[k for k, o in outcomes.items() if o.outcome == "blocked"],
                         held=dict(report.held), elapsed_s=gate.elapsed(), pause_reason=gate.pause_reason,
                         runlog=getattr(orch, "runlog", None))
    state = BoardState()
    refused = report.refused
    if not refused:
        try:
            snap = orch._fetch()
            state = assess_board(snap, orch._queue(snap), orch.ops, report, orch.accept_in_review)
        except Refused as exc:
            refused = str(exc)
    if refused:
        result.refused = refused
    else:
        result.stop = classify(orch.stop_reason, state)
        result.exit_code = EXIT_CODES[result.stop]
        result.waiting, result.dispatchable = state.waiting, state.dispatchable
        result.finished, result.total = state.finished, state.total
        if result.stop != PAUSED:
            result.pause_reason = None
    result.successor, result.successor_reason = decide_successor(
        result.stop, completed=len(result.completed), generation=cfg.generation, max_generation=cfg.max_generation,
        dispatchable=len(result.dispatchable), dry_run=orch.dry_run, pause_check=pause)
    post_status(orch.ops, cfg, result, dry_run=orch.dry_run, summary_path=summary_path, out=out)
    orch._event("drive_end", stop=result.stop, exit_code=result.exit_code, generation=cfg.generation,
                completed=result.completed, failed=result.failed, waiting=sorted(result.waiting),
                dispatchable=result.dispatchable, successor=result.successor, successor_reason=result.successor_reason,
                pause_reason=result.pause_reason, elapsed_s=round(result.elapsed_s, 1), refused=result.refused)
    return result


def format_result(r: DriveResult, report_text: str = "") -> str:
    lines = [report_text] if report_text else []
    lines.append(f"stop: {r.stop} (exit {r.exit_code}); generation {r.generation}; finished this run: {len(r.completed)}; "
                 f"failed: {len(r.failed)}; waiting on the maintainer: {len(r.waiting)}")
    if r.pause_reason:
        lines.append(f"paused: {r.pause_reason}")
    lines.append(("successor: dispatch generation " + str(r.next_generation)) if r.successor else f"successor: none ({r.successor_reason})")
    return "\n".join(lines)


def _write_outputs(path: str | None, r: DriveResult) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"stop={r.stop}\nexit-code={r.exit_code}\ncompleted={len(r.completed)}\n"
                 f"dispatch={'true' if r.successor else 'false'}\nnext-generation={r.next_generation}\n")


def _int(value: str | None, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _float(value: str | None, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def build_parser(env: Mapping[str, str]) -> argparse.ArgumentParser:
    ap = orch_mod.build_parser(prog="python -m darkfactory.drive",
                               description="Work a board until it is complete, waiting, paused or out of budget.")
    g = ap.add_argument_group("drive (DarkFactory#15); each default comes from the DF_* variable named")
    g.add_argument("--time-budget-minutes", type=float, default=_float(env.get("DF_TIME_BUDGET_MINUTES"), 0), metavar="M",
                   help="stop starting issues after M minutes and end with time-budget (DF_TIME_BUDGET_MINUTES; 0 or unset: "
                        f"{DEFAULT_TIME_BUDGET_MINUTES} minutes, kept {SAFETY_MARGIN_MINUTES} minutes inside DF_JOB_TIMEOUT_MINUTES when that is set)")
    g.add_argument("--failure-budget", type=int, default=_int(env.get("DF_FAILURE_BUDGET"), DEFAULT_FAILURE_BUDGET), metavar="N",
                   help=f"failed issues in one run before it stops with failure-budget (DF_FAILURE_BUDGET, default {DEFAULT_FAILURE_BUDGET}; 0 turns it off)")
    g.add_argument("--generation", type=int, default=_int(env.get("DF_GENERATION"), 1), metavar="G",
                   help="1 for a run no successor started; a successor carries the previous value plus one (DF_GENERATION)")
    g.add_argument("--max-generation", type=int, default=_int(env.get("DF_MAX_GENERATION"), DEFAULT_MAX_GENERATION), metavar="G",
                   help=f"no successor is dispatched from this generation on (DF_MAX_GENERATION, default {DEFAULT_MAX_GENERATION})")
    g.add_argument("--tracking-issue", default=env.get("DF_TRACKING_ISSUE", ""), metavar="N",
                   help="issue number in --repository that carries the pause label and receives the status comment (DF_TRACKING_ISSUE)")
    g.add_argument("--repository", default=env.get("DF_REPOSITORY", ""), metavar="OWNER/REPO",
                   help="repository of the calling workflow: the variable and the tracking issue live there (DF_REPOSITORY)")
    return ap


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None, ops=None, snapshot_fn=None, executor=None,
         verifier=None, on_event=None, pause_check=None, clock: Callable[[], float] = time.monotonic) -> int:
    env = os.environ if env is None else env
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["dispatch"]:
        orch_mod.utf8_streams()
        return dispatch(env)
    ap = build_parser(env)
    args = ap.parse_args(argv)
    orch_mod.utf8_streams()
    try:
        tracking = args.tracking_issue.strip() if isinstance(args.tracking_issue, str) else args.tracking_issue
        cfg = DriveConfig(
            time_budget_s=resolve_time_budget(args.time_budget_minutes, _float(env.get("DF_JOB_TIMEOUT_MINUTES"), 0)),
            failure_budget=args.failure_budget, generation=args.generation, max_generation=args.max_generation,
            repository=args.repository.strip(), tracking_issue=int(tracking) if str(tracking).isdigit() else None,
            paused_at_start=_truthy(env.get("DF_PAUSED_VAR")), run_id=env.get("DF_RUN_ID", ""), run_url=env.get("DF_RUN_URL", ""),
            runner_kind=env.get("DF_RUNNER_KIND", ""))
        if args.max_slices == 0:
            args.max_slices = None
        orch = orch_mod.build(args, ops=ops, snapshot_fn=snapshot_fn, executor=executor, verifier=verifier, on_event=on_event)
    except (Refused, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        result = drive(orch, cfg, pause_check=pause_check, clock=clock, summary_path=env.get("GITHUB_STEP_SUMMARY"),
                       out=(lambda s: print(s, file=sys.stderr, flush=True)) if args.json else (lambda s: print(s, flush=True)))
    except KeyboardInterrupt:
        print("interrupted: the board is left as it is; the next run continues from it", file=sys.stderr)
        return INTERRUPTED_EXIT
    _write_outputs(env.get("GITHUB_OUTPUT"), result)
    if args.json:
        print(json.dumps({"report": orch.report.to_dict(), "drive": result.to_dict()}, indent=2), flush=True)
    else:
        print(format_result(result, orch_mod.format_report(orch.report)), flush=True)
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
