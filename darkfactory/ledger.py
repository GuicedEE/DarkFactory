"""Run ledger: what an orchestrated run did, what it cost and how often a human had to step in.

The ledger is a *consumer* of the orchestrator's event stream (``--events FILE``, JSON lines). It never imports or
edits the orchestrator or the executor, so event types that other modules add later (for example repair attempts)
cannot break it: an event type the ledger does not know is preserved verbatim and counted.

    python -m darkfactory.ledger build --events FILE [--out PATH] [--project N] [--print-only] [--strict]
    python -m darkfactory.ledger intervene "<reason>" --events FILE [--kind routine|protected-action] [--issue KEY]

Nothing here guesses. A figure the events do not carry (tokens, cost, elapsed time) is printed as ``unavailable``,
and a figure that only some attempts carry is printed as partial. Building is a pure function of the event lines, so the
same input gives byte-identical output. The CLI never commits or pushes the ledger file.

Python 3.11+, standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

UNAVAILABLE = "unavailable"

ROUTINE = "routine"
PROTECTED = "protected-action"
KINDS = (ROUTINE, PROTECTED)

# Event types this module understands. Anything else is preserved and counted as unknown.
KNOWN_EVENTS = frozenset({
    "run_start", "validated", "pass_start", "promote", "dispatch", "held", "deferred", "interrupted",
    "foreign_in_progress", "executor_finished", "verified", "verify_error", "issue_finished", "pass_end",
    "refused", "run_end", "intervention",
    "route", "route_held",         # DarkFactory#12: the routing decision and the hold, see docs/routing.md
    "drive_stop", "drive_end",     # DarkFactory#15: why a run ended and which generation of a chain it was, see docs/ledger.md
})

# Event names (from other modules) that each count as ONE repair attempt of the issue in their ``issue`` field.
# Every other event whose name starts with "repair" is still preserved and counted as an unknown event type.
# The orchestrator (darkfactory/repair.py) emits repair_start when an attempt begins and repair_attempt when it ends.
# Counting both would double-count, so only the completed-attempt event counts. repair_start and repair_escalated are
# preserved and listed as other event types.
REPAIR_ATTEMPT_EVENTS = frozenset({"repair_attempt"})

OUTCOME_LABELS = {"review": "In Review", "done": "Done", "blocked": "Blocked", "failed": "failed"}
OUTCOME_ORDER = ("In Review", "Done", "Blocked", "failed", "held", "interrupted")

ISSUE_KEY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+$")
_SHA = re.compile(r"\b[0-9a-fA-F]{7,40}\b")
_USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


# ---------------------------------------------------------------------------------------------- parsing

@dataclass(frozen=True)
class Malformed:
    line: int
    reason: str
    text: str


def _parse_ts(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_events(raw: bytes | str) -> tuple[list[tuple[int, dict]], list[Malformed]]:
    """Split a JSON-lines event file into ``[(line number, event)]`` and the lines that are not events.

    Blank lines are ignored. Every other line that is not a JSON object with a string ``event`` is reported.
    """
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    events: list[tuple[int, dict]] = []
    bad: list[Malformed] = []
    for n, chunk in enumerate(data.split(b"\n"), start=1):
        chunk = chunk.rstrip(b"\r")
        if not chunk.strip():
            continue
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError:
            bad.append(Malformed(n, "not valid UTF-8", chunk.decode("utf-8", errors="replace")))
            continue
        try:
            obj = json.loads(text)
        except ValueError as exc:
            bad.append(Malformed(n, f"not JSON ({exc})", text))
            continue
        if not isinstance(obj, dict):
            bad.append(Malformed(n, f"JSON {type(obj).__name__}, not an object", text))
        elif not isinstance(obj.get("event"), str) or not obj["event"]:
            bad.append(Malformed(n, "no string 'event' field", text))
        else:
            events.append((n, obj))
    return events, bad


# ---------------------------------------------------------------------------------------------- model

@dataclass
class Attempt:
    issue: str
    attempt: int
    dispatched: bool = False
    dispatch_ts: str | None = None
    base_sha: str | None = None
    resume: bool = False
    finished: bool = False                 # an executor_finished event was seen
    ok: bool | None = None
    exit_code: int | None = None
    timed_out: bool = False
    error: str | None = None
    elapsed_s: float | None = None
    cost_usd: float | None = None
    est_cost: float | None = None          # DarkFactory#21: estimated from the routing policy's prices; None when none were configured
    usage: dict | None = None
    denials: int | None = None
    clone_kept: str | None = None
    commits: list[str] = field(default_factory=list)
    outcome: str | None = None             # display label from issue_finished, None when never reported
    detail: str = ""
    notes: list[str] = field(default_factory=list)
    provider: str | None = None            # routing (DarkFactory#12): from the dispatch event, when the run was routed
    model: str | None = None
    effort: str | None = None
    rule: str | None = None
    runner: str | None = None              # runner choice (DarkFactory#14): from the dispatch event, when it carried one
    runner_labels: list[str] = field(default_factory=list)
    runner_os: str | None = None
    runner_arch: str | None = None

    @property
    def runner_label(self) -> str | None:
        """``self-hosted [self-hosted, linux] Linux/X64``, or None when the dispatch event named no runner (older events)."""
        if not self.runner:
            return None
        bits = [self.runner]
        if self.runner_labels:
            bits.append("[" + ", ".join(self.runner_labels) + "]")
        where = "/".join(x for x in (self.runner_os, self.runner_arch) if x)
        if where:
            bits.append(where)
        return " ".join(bits)


@dataclass
class RoutedRun:
    """One routed run of any role, for the per-issue provider and model column and the routing table."""
    role: str                              # implementer | diagnoser | scenario_author
    provider: str
    model: str
    effort: str | None = None
    outcome: str | None = None             # implementer: the outcome label; diagnoser: fixed|failed|rejected; author: scenario|skip|failed|held
    elapsed_s: float | None = None
    cost_usd: float | None = None
    usage: dict | None = None              # DarkFactory#21: the project's token shape, None when the run reported none
    est_cost: float | None = None


@dataclass
class IssueRecord:
    key: str
    attempts: list[Attempt] = field(default_factory=list)
    state: str | None = None               # the outcome label of the last state-changing event (None: never attempted, held or interrupted)
    held_reasons: list[str] = field(default_factory=list)
    repairs: int = 0
    other_events: dict[str, int] = field(default_factory=dict)
    side_runs: list[RoutedRun] = field(default_factory=list)       # diagnoser and scenario-author runs that carried a route
    route_notes: list[str] = field(default_factory=list)           # skipped candidates and routing holds, from route events

    @property
    def dispatches(self) -> int:
        return sum(1 for a in self.attempts if a.dispatched)

    @property
    def commits(self) -> list[str]:
        return _merge_shas([c for a in self.attempts for c in a.commits])

    @property
    def runners(self) -> list[str]:
        """Where the issue's attempts ran (distinct, in attempt order); empty when no dispatch event named a runner."""
        out: list[str] = []
        for a in self.attempts:
            label = a.runner_label
            if a.dispatched and label and label not in out:
                out.append(label)
        return out

    @property
    def routed_runs(self) -> list[RoutedRun]:
        """Every routed run on the issue: implementer attempts (from dispatch) first, then the diagnoser and author runs."""
        own = [RoutedRun("implementer", a.provider, a.model or "default", a.effort, a.outcome, a.elapsed_s, a.cost_usd,
                         a.usage, a.est_cost)
               for a in self.attempts if a.dispatched and a.provider]
        return own + self.side_runs


@dataclass
class Intervention:
    ts: str | None
    kind: str
    source: str                            # "recorded" (the intervene command) or "detected" (from the events)
    reason: str
    issue: str | None = None
    line: int | None = None
    superseded_by: int | None = None       # line of the recorded intervention that covers this detected one
    code: str = ""                         # detected: the rule that fired


@dataclass
class Segment:
    index: int
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    started: bool = False
    ended: bool = False
    resume_interrupted: bool = False
    dry_run: bool = False
    refused: str | None = None
    passes: int = 0
    generation: int | None = None          # DarkFactory#15: run_start of a driven run; None for an earlier event stream
    stop: str | None = None                # DarkFactory#15: the drive_end stop condition (complete, waiting, paused, ...)

    def seconds(self) -> float | None:
        if self.first_ts is None or self.last_ts is None:
            return None
        return max(0.0, (self.last_ts - self.first_ts).total_seconds())


@dataclass
class Ledger:
    project: int | None
    issues: dict[str, IssueRecord]
    interventions: list[Intervention]
    segments: list[Segment]
    event_counts: dict[str, int]
    unknown: list[tuple[int, dict]]
    malformed: list[Malformed]
    warnings: list[str]
    subagents_started: int
    repair_attempts: int
    first_ts: str | None
    run_date: str | None

    # -- derived numbers
    @property
    def counted(self) -> list[Intervention]:
        return [i for i in self.interventions if i.superseded_by is None]

    def intervention_counts(self) -> tuple[int, int]:
        c = self.counted
        return sum(1 for i in c if i.kind == ROUTINE), sum(1 for i in c if i.kind == PROTECTED)

    def outcome_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for rec in self.issues.values():
            out[rec.state] = out.get(rec.state, 0) + 1
        return out

    @property
    def attempted(self) -> list[IssueRecord]:
        return [r for r in self.issues.values() if r.dispatches]

    @property
    def wall_seconds(self) -> float | None:
        parts = [s.seconds() for s in self.segments if s.started]
        if not parts or any(p is None for p in parts):
            return None
        return sum(parts)

    @property
    def all_commits(self) -> list[str]:
        return _merge_shas([c for r in self.issues.values() for c in r.commits])

    def _attempts(self) -> list[Attempt]:
        return [a for r in self.issues.values() for a in r.attempts if a.dispatched]

    def subagent_seconds(self) -> tuple[float | None, int, int]:
        """Sum of executor-measured elapsed time: (total or None, attempts reporting, attempts started)."""
        att = self._attempts()
        got = [a.elapsed_s for a in att if a.elapsed_s is not None]
        return (round(sum(got), 2) if got else None), len(got), len(att)

    def cost(self) -> tuple[float | None, int, int]:
        att = self._attempts()
        got = [a.cost_usd for a in att if a.cost_usd is not None]
        return (round(sum(got), 6) if got else None), len(got), len(att)

    def estimated_cost(self) -> tuple[float | None, int, int]:
        """Sum of the estimates of every run that has one (all roles): (total or None, runs with one, runs that report tokens
        or an estimate). ``None`` when no price was configured: nothing is shown then."""
        runs = [x for r in self.issues.values() for x in r.routed_runs]
        got = [x.est_cost for x in runs if x.est_cost is not None]
        return (round(sum(got), 6) if got else None), len(got), len(runs)

    def tokens(self) -> tuple[dict | None, int, int]:
        att = self._attempts()
        got = [a.usage for a in att if a.usage]
        if not got:
            return None, 0, len(att)
        total: dict[str, int] = {}
        for u in got:
            for k, v in u.items():
                total[k] = total.get(k, 0) + v
        return total, len(got), len(att)


# ---------------------------------------------------------------------------------------------- extraction

def _merge_shas(shas: list[str]) -> list[str]:
    """Unique SHAs in order of first appearance; a short SHA that is a prefix of a longer one is dropped."""
    out: list[str] = []
    for s in shas:
        s = s.lower()
        if any(o.startswith(s) for o in out):
            continue
        out = [o for o in out if not s.startswith(o)]
        out.append(s)
    return out


def _tail_shas(text: str, exclude: set[str]) -> list[str]:
    found = []
    for m in _SHA.finditer(text):
        s = m.group(0).lower()
        if not (any(c.isdigit() for c in s) and any(c in "abcdef" for c in s)):
            continue            # an all-digit or all-letter run is a number or a word, not a revision
        if any(e.startswith(s) or s.startswith(e) for e in exclude if e):
            continue
        found.append(s)
    return found


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _usage(details: dict) -> dict | None:
    src = details.get("usage") if isinstance(details.get("usage"), dict) else details
    out = {}
    for k in _USAGE_KEYS:
        v = src.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[k] = v
    return out or None


def _str(ev: dict, name: str) -> str | None:
    v = ev.get(name)
    return v if isinstance(v, str) and v else None


def _int(ev: dict, name: str, default: int) -> int:
    v = ev.get(name)
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _flat(text: str, limit: int = 240) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


# ---------------------------------------------------------------------------------------------- build

def build_ledger(raw: bytes | str, project: int | None = None) -> Ledger:
    events, malformed = parse_events(raw)
    warnings: list[str] = []
    issues: dict[str, IssueRecord] = {}
    interventions: list[Intervention] = []
    segments: list[Segment] = [Segment(1)]
    counts: dict[str, int] = {}
    unknown: list[tuple[int, dict]] = []
    open_attempts: dict[tuple[str, int], Attempt] = {}
    held_segment: dict[str, int] = {}
    foreign_seen: set[tuple[int, str]] = set()
    detected: list[Intervention] = []
    author_started: dict[str, dict] = {}
    subagents = repairs = 0
    projects: list[int] = []
    first_ts: str | None = None
    run_date: str | None = None

    def rec(key: str) -> IssueRecord:
        return issues.setdefault(key, IssueRecord(key))

    def attempt_for(key: str, n: int) -> Attempt:
        a = open_attempts.get((key, n))
        if a is None:
            a = Attempt(key, n)
            rec(key).attempts.append(a)
            open_attempts[(key, n)] = a
        return a

    for line, ev in events:
        name = ev["event"]
        counts[name] = counts.get(name, 0) + 1
        ts = _str(ev, "ts")
        dt = _parse_ts(ts)
        if ts is None or dt is None:
            warnings.append(f"line {line}: {name} event has no readable ts; it adds nothing to elapsed time")
        if first_ts is None and ts and dt:
            first_ts = ts
        p = ev.get("project")
        if isinstance(p, int) and not isinstance(p, bool):
            projects.append(p)
        seg = segments[-1]
        if name == "run_start":
            if seg.started:
                segments.append(Segment(len(segments) + 1))
            seg = segments[-1]
            seg.started = True
            seg.resume_interrupted = ev.get("resume_interrupted") is True
            seg.dry_run = ev.get("dry_run") is True
            gen = ev.get("generation")
            seg.generation = gen if isinstance(gen, int) and not isinstance(gen, bool) else None
            if run_date is None and dt:
                run_date = dt.strftime("%Y-%m-%d")
            if seg.resume_interrupted:
                detected.append(Intervention(ts, ROUTINE, "detected", "run started with --resume-interrupted (the operator "
                                             "stated that no earlier run is still live)", None, line, code="resume-interrupted"))
        if name != "intervention" and dt and seg.started:
            seg.first_ts = seg.first_ts or dt
            if not seg.ended:
                seg.last_ts = dt if seg.last_ts is None or dt > seg.last_ts else seg.last_ts

        issue = _str(ev, "issue")

        if name == "dispatch":
            if issue is None:
                warnings.append(f"line {line}: dispatch event without an issue; not attributed to any issue")
            else:
                subagents += 1
                r = rec(issue)
                n = _int(ev, "attempt", 1)
                if (issue, n) in open_attempts and open_attempts[(issue, n)].dispatched:
                    del open_attempts[(issue, n)]          # the same attempt number dispatched again: a new record
                if r.state in ("Blocked", "failed"):
                    detected.append(Intervention(ts, ROUTINE, "detected", f"an earlier attempt ended {r.state} and the issue was "
                                                 "dispatched again, so the maintainer returned it to Ready", issue, line,
                                                 code="returned-to-ready"))
                if held_segment.get(issue, seg.index) < seg.index:
                    detected.append(Intervention(ts, ROUTINE, "detected", "held by an earlier run and dispatched now, so the "
                                                 "operator resolved what held it", issue, line,
                                                 code="held-resolved"))
                held_segment.pop(issue, None)
                a = attempt_for(issue, n)
                a.dispatched, a.dispatch_ts = True, ts
                a.base_sha = _str(ev, "base_sha")
                a.resume = ev.get("resume") is True
                a.provider, a.model, a.effort, a.rule = (_str(ev, "provider"), _str(ev, "model"), _str(ev, "effort"),
                                                         _str(ev, "rule"))
                a.runner, a.runner_os, a.runner_arch = _str(ev, "runner"), _str(ev, "runner_os"), _str(ev, "runner_arch")
                labels = ev.get("runner_labels")
                a.runner_labels = ([x for x in labels if isinstance(x, str)] if isinstance(labels, list)
                                   else [x for x in labels.split(",") if x] if isinstance(labels, str) else [])
                r.state = "interrupted"
        elif name == "executor_finished" and issue:
            a = attempt_for(issue, _int(ev, "attempt", 1))
            a.finished = True
            a.ok = ev.get("ok") if isinstance(ev.get("ok"), bool) else None
            a.exit_code = ev.get("exit_code") if isinstance(ev.get("exit_code"), int) else None
            a.timed_out = ev.get("timed_out") is True
            a.error = _str(ev, "error")
            a.elapsed_s = _num(ev.get("elapsed_s"))
            a.clone_kept = _str(ev, "clone_kept")
            details = ev.get("details") if isinstance(ev.get("details"), dict) else {}
            a.cost_usd = _num(details.get("total_cost_usd"))
            a.est_cost = _num(ev.get("estimated_cost_usd"))
            a.usage = _usage(details)
            if isinstance(details.get("permission_denials"), list):
                a.denials = len(details["permission_denials"])
            reported: list[str] = []
            for src in (ev.get("commits"), details.get("commits")):
                if isinstance(src, list):
                    reported += [c for c in src if isinstance(c, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", c)]
            tail = ev.get("output_tail")
            exclude = {a.base_sha} if a.base_sha else set()
            reported += _tail_shas(tail, exclude) if isinstance(tail, str) else []
            a.commits = _merge_shas(reported)
        elif name == "issue_finished" and issue:
            a = attempt_for(issue, _int(ev, "attempt", 1))
            raw_outcome = ev.get("outcome")
            label = OUTCOME_LABELS.get(raw_outcome, str(raw_outcome)) if isinstance(raw_outcome, str) else "unreported"
            a.outcome = label
            a.detail = _flat(ev.get("detail") or "")
            if a.elapsed_s is None:
                a.elapsed_s = _num(ev.get("elapsed_s"))
            rec(issue).state = label
            open_attempts.pop((issue, a.attempt), None)
        elif name == "held" and issue:
            r = rec(issue)
            r.state = "held"
            reasons = ev.get("reasons")
            r.held_reasons = [str(x) for x in reasons] if isinstance(reasons, list) else []
            held_segment[issue] = seg.index
        elif name == "interrupted" and issue:
            rec(issue).state = "interrupted"
        elif name == "foreign_in_progress" and issue:
            if (seg.index, issue) not in foreign_seen:
                foreign_seen.add((seg.index, issue))
                detected.append(Intervention(ts, ROUTINE, "detected", "In Progress without a run marker: a person or "
                                             "another tool started it, and the run left it alone", issue, line,
                                             code="foreign-in-progress"))
        elif name == "verified" and issue:
            for a in reversed(rec(issue).attempts):
                if a.dispatched:
                    a.notes.append("verifier: " + _flat(ev.get("result", ""), 120))
                    break
        elif name == "verify_error" and issue:
            for a in reversed(rec(issue).attempts):
                if a.dispatched:
                    a.notes.append("verifier raised: " + _flat(ev.get("error", ""), 120))
                    break
        elif name == "route" and issue:
            skipped = ev.get("skipped")
            if isinstance(skipped, list) and skipped:
                what = ", ".join(f"{x.get('provider')}/{x.get('model') or 'default'} {x.get('reason')}" for x in skipped
                                 if isinstance(x, dict))
                rec(issue).route_notes.append(f"{ev.get('role')} attempt {ev.get('attempt')} routed to {ev.get('provider')}/"
                                              f"{ev.get('model')} by {ev.get('rule')}; skipped: {_flat(what, 200)}")
        elif name == "route_held" and issue:
            rec(issue).route_notes.append(f"{ev.get('role')} attempt {ev.get('attempt')} held by routing: "
                                          f"{_flat(ev.get('reason') or '', 300)}")
        elif name == "scenario_author_start" and issue:
            author_started[issue] = ev
        elif name == "scenario_author_done" and issue:
            st = author_started.pop(issue, {})
            if _str(st, "provider") and _str(st, "model"):
                details = ev.get("details") if isinstance(ev.get("details"), dict) else {}
                rec(issue).side_runs.append(RoutedRun("scenario_author", st["provider"], st["model"], _str(st, "effort"),
                                                      _str(ev, "outcome"), _num(ev.get("elapsed_s")), None, _usage(details),
                                                      _num(ev.get("estimated_cost_usd"))))
        elif name == "pass_start":
            seg.passes += 1
        elif name == "refused":
            seg.refused = _str(ev, "kind") or "refused"
        elif name == "run_end":
            seg.ended = True
        elif name == "drive_end":
            seg.stop = _str(ev, "stop")
            gen = ev.get("generation")
            if seg.generation is None and isinstance(gen, int) and not isinstance(gen, bool):
                seg.generation = gen
        elif name == "intervention":
            kind = ev.get("kind")
            reason = ev.get("reason")
            if kind not in KINDS:
                warnings.append(f"line {line}: intervention has kind {kind!r}, not one of {', '.join(KINDS)}; counted as routine")
                kind = ROUTINE
            if not isinstance(reason, str) or not reason.strip():
                warnings.append(f"line {line}: intervention has no reason")
                reason = "(no reason recorded)"
            interventions.append(Intervention(ts, kind, "recorded", _flat(reason, 400), issue, line))
        if name not in KNOWN_EVENTS:
            unknown.append((line, ev))
            if issue:
                r = rec(issue)
                r.other_events[name] = r.other_events.get(name, 0) + 1
        if name in REPAIR_ATTEMPT_EVENTS and issue:
            repairs += 1
            rec(issue).repairs += 1
            if _str(ev, "provider") and _str(ev, "model"):
                rec(issue).side_runs.append(RoutedRun("diagnoser", ev["provider"], ev["model"], _str(ev, "effort"),
                                                      _str(ev, "result"), _num(ev.get("elapsed_s")), None,
                                                      _usage({"usage": ev["usage"]}) if isinstance(ev.get("usage"), dict) else None,
                                                      _num(ev.get("estimated_cost_usd"))))

    # detected unblock interventions are superseded by an explicit record for the same issue
    recorded_for: dict[str, int] = {}
    for i in interventions:
        if i.issue and i.line is not None:
            recorded_for.setdefault(i.issue, i.line)
    for d in detected:
        if d.code in ("returned-to-ready", "held-resolved") and d.issue in recorded_for:
            d.superseded_by = recorded_for[d.issue]
    far = datetime.max.replace(tzinfo=timezone.utc)
    merged = sorted(interventions + detected, key=lambda i: (_parse_ts(i.ts) or far, i.line or 0))

    if project is None and projects:
        project = projects[0]
        if len(set(projects)) > 1:
            warnings.append(f"events name several projects ({', '.join(str(x) for x in sorted(set(projects)))}); "
                            f"the ledger is headed project {project}")
    issues = {k: r for k, r in issues.items() if r.state is not None}   # an issue only mentioned by other events has no outcome
    segs = [s for s in segments if s.started]
    for s in segs:
        if not s.ended and not s.refused:
            warnings.append(f"run segment {s.index} has no run_end event: the run was killed, interrupted or is still running; "
                            "attempts without issue_finished are reported as interrupted")
    return Ledger(project, issues, merged, segs or segments[:1], counts, unknown, malformed, warnings, subagents, repairs,
                  first_ts, run_date)


# ---------------------------------------------------------------------------------------------- formatting

def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return UNAVAILABLE
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def fmt_cost(value: float | None) -> str:
    return UNAVAILABLE if value is None else f"${value:.4f}"


def fmt_tokens(u: dict | None) -> str:
    if not u:
        return UNAVAILABLE
    short = {"input_tokens": "in", "output_tokens": "out", "cache_creation_input_tokens": "cache-write",
             "cache_read_input_tokens": "cache-read"}
    return " / ".join(f"{short[k]} {u[k]}" for k in _USAGE_KEYS if k in u)


def _partial(text: str, got: int, total: int) -> str:
    if text == UNAVAILABLE or got == total:
        return text
    return f"{text} (partial: {got} of {total} attempts report it)"


def _outcome_phrase(ledger: Ledger) -> str:
    counts = ledger.outcome_counts()
    order = [k for k in OUTCOME_ORDER if k in counts] + sorted(k for k in counts if k not in OUTCOME_ORDER)
    return ", ".join(f"{counts[k]} {k}" for k in order)


def summary_line(ledger: Ledger) -> str:
    routine, protected = ledger.intervention_counts()
    head = f"interventions: {routine} routine / {protected} protected"
    proj = f"run {ledger.project}" if ledger.project is not None else "run"
    n = len(ledger.issues)
    body = f"{n} issue{'s' if n != 1 else ''}"
    phrase = _outcome_phrase(ledger)
    if phrase:
        body += f" ({phrase})"
    refused = [s.refused for s in ledger.segments if s.refused]
    if refused:
        body += f", refused ({refused[0]})"
    cost, got, total = ledger.cost()
    cost_txt = fmt_cost(cost) + (" partial" if cost is not None and got < total else "")
    extras = ""
    if ledger.repair_attempts:
        extras += f" | {ledger.repair_attempts} repair attempt{'s' if ledger.repair_attempts != 1 else ''}"
    if ledger.malformed:
        extras += f" | {len(ledger.malformed)} malformed line{'s' if len(ledger.malformed) != 1 else ''}"
    return (f"{head} | {proj}: {body} | {ledger.subagents_started} subagent{'s' if ledger.subagents_started != 1 else ''} | "
            f"{fmt_duration(ledger.wall_seconds)} | cost {cost_txt}{extras}")


def _cell(value) -> str:
    return _flat(value, 300).replace("|", "\\|") if value not in (None, "") else "-"


def _table(head: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out


def _issue_elapsed(r: IssueRecord) -> str:
    att = [a for a in r.attempts if a.dispatched]
    got = [a.elapsed_s for a in att if a.elapsed_s is not None]
    if not got:
        return UNAVAILABLE
    return _partial(fmt_duration(sum(got)), len(got), len(att))


def _issue_cost(r: IssueRecord) -> str:
    att = [a for a in r.attempts if a.dispatched]
    got = [a.cost_usd for a in att if a.cost_usd is not None]
    return _partial(fmt_cost(round(sum(got), 6)) if got else UNAVAILABLE, len(got), len(att))


def _issue_tokens(r: IssueRecord) -> str:
    att = [a for a in r.attempts if a.dispatched]
    got = [a.usage for a in att if a.usage]
    if not got:
        return UNAVAILABLE
    total: dict[str, int] = {}
    for u in got:
        for k, v in u.items():
            total[k] = total.get(k, 0) + v
    return _partial(fmt_tokens(total), len(got), len(att))


def _issue_est_cost(r: IssueRecord) -> str:
    runs = r.routed_runs
    got = [x.est_cost for x in runs if x.est_cost is not None]
    return _partial(fmt_cost(round(sum(got), 6)) if got else UNAVAILABLE, len(got), len(runs))


def _run_label(x: RoutedRun) -> str:
    return f"{x.role} {x.provider}/{x.model}" + (f" ({x.effort})" if x.effort else "")


def _routing_section(ledger: Ledger) -> list[str]:
    """Runs by role, provider and model (docs/routing.md, Recording). Figures a provider does not report stay unavailable."""
    groups: dict[tuple[str, str, str], list[RoutedRun]] = {}
    for r in ledger.issues.values():
        for x in r.routed_runs:
            groups.setdefault((x.role, x.provider, x.model), []).append(x)
    rows = []
    with_tokens = any(x.usage for runs in groups.values() for x in runs)         # DarkFactory#21: the columns exist only when a
    with_estimate = any(x.est_cost is not None for runs in groups.values() for x in runs)     # run reported them
    for (role, prov, model), runs in sorted(groups.items()):
        got = [x.elapsed_s for x in runs if x.elapsed_s is not None]
        costs = [x.cost_usd for x in runs if x.cost_usd is not None]
        count = lambda *names: sum(1 for x in runs if x.outcome in names)   # noqa: E731
        row = [role, prov, model, len(runs), count("In Review", "Done"), count("fixed"), count("Blocked"),
               count("failed", "rejected"),
               _partial(fmt_duration(sum(got)), len(got), len(runs)) if got else UNAVAILABLE,
               _partial(fmt_cost(round(sum(costs), 6)), len(costs), len(runs)) if costs else UNAVAILABLE]
        if with_tokens:
            used = [x.usage for x in runs if x.usage]
            total: dict[str, int] = {}
            for u in used:
                for k, v in u.items():
                    total[k] = total.get(k, 0) + v
            row.append(_partial(fmt_tokens(total), len(used), len(runs)) if used else UNAVAILABLE)
        if with_estimate:
            est = [x.est_cost for x in runs if x.est_cost is not None]
            row.append(_partial(fmt_cost(round(sum(est), 6)), len(est), len(runs)) if est else UNAVAILABLE)
        rows.append(row)
    return (["## Routing", "",
             "Runs by role, provider and model. In Review counts implementer attempts, Repaired counts diagnoser attempts that "
             "fixed the failure, Failed includes rejected repairs. Cost is `unavailable` for a provider that does not report it "
             "and is never estimated.", ""]
            + _table(["Role", "Provider", "Model", "Runs", "In Review", "Repaired", "Blocked", "Failed", "Elapsed", "Cost"]
                     + (["Tokens"] if with_tokens else []) + (["Estimated cost"] if with_estimate else []), rows)
            + [""])


def render_markdown(ledger: Ledger) -> str:
    L: list[str] = []
    routine, protected = ledger.intervention_counts()
    title = f"Run ledger: project {ledger.project}" if ledger.project is not None else "Run ledger"
    L += [f"# {title}", "", f"`{summary_line(ledger)}`", ""]
    L += ["## Headline", "",
          f"**Human interventions: {routine + protected}** ({routine} routine, {protected} protected-action). "
          "Routine interventions are the ones to drive towards zero; protected-action stops (release, publication, "
          "deployment, deletion, secrets, branch protection, history rewrite) are expected and are counted apart.", ""]

    L += ["## Run", ""]
    segs = ledger.segments
    rows = [["Run segments", len(segs)],
            ["First event", ledger.first_ts or UNAVAILABLE],
            ["Wall-clock time (first to last event of each segment)", fmt_duration(ledger.wall_seconds)],
            ["Passes", sum(s.passes for s in segs)]]
    for s in segs:
        if s.started:
            state = "refused" if s.refused else ("ended" if s.ended else "no run_end event")
            flags = [f for f, on in (("--resume-interrupted", s.resume_interrupted), ("--dry-run", s.dry_run)) if on]
            rows.append([f"Segment {s.index}", f"{state}; {fmt_duration(s.seconds())}; passes {s.passes}"
                         + (f"; {' '.join(flags)}" if flags else "") + (f"; refused: {s.refused}" if s.refused else "")
                         + (f"; generation {s.generation}" if s.generation is not None else "")
                         + (f"; stopped: {s.stop}" if s.stop else "")])
    L += _table(["Item", "Value"], rows) + [""]

    sub_s, sub_got, sub_n = ledger.subagent_seconds()
    cost, cost_got, cost_n = ledger.cost()
    tok, tok_got, tok_n = ledger.tokens()
    est, est_got, est_n = ledger.estimated_cost()
    commits = ledger.all_commits
    L += ["## Totals", ""]
    L += _table(["Measure", "Value"], [
        ["Issues in the ledger", len(ledger.issues)],
        ["Issues attempted (a subagent was started)", len(ledger.attempted)],
        ["Outcomes", _outcome_phrase(ledger) or "none"],
        ["Subagents started", ledger.subagents_started],
        ["Repair attempts", ledger.repair_attempts if ledger.repair_attempts else "0 (no repair events in the stream)"],
        ["Attempts in total (subagents plus repairs)", ledger.subagents_started + ledger.repair_attempts],
        ["Subagent time (sum, executor-measured)", _partial(fmt_duration(sub_s), sub_got, sub_n)],
        ["Token usage", _partial(fmt_tokens(tok), tok_got, tok_n)],
        ["Cost", _partial(fmt_cost(cost), cost_got, cost_n)],
    ] + ([["Estimated cost (all roles, from the routing policy's prices)", _partial(fmt_cost(est), est_got, est_n)]] if est is not None else [])
        + [
        ["Pushed commits reported", f"{len(commits)}" if commits else "none reported"],
    ]) + [""]
    if tok is None or cost is None or sub_s is None:
        L += ["`unavailable` means the event stream does not carry the figure (the executor in use did not report it). "
              "It is never estimated.", ""]

    L += ["## Issues", ""]
    rows = []
    routed = any(r.routed_runs for r in ledger.issues.values())
    on_runners = any(r.runners for r in ledger.issues.values())
    with_est = est is not None
    for r in ledger.issues.values():
        row = [r.key, r.state, r.dispatches or "0", r.repairs, _issue_elapsed(r), _issue_tokens(r), _issue_cost(r),
               ", ".join(f"`{c[:12]}`" for c in r.commits) or "none reported"]
        if with_est:        # only when a run carried an estimate (prices configured, DarkFactory#21), so earlier ledgers read the same
            row.insert(7, _issue_est_cost(r))
        if on_runners:      # only when a dispatch event named the runner (DarkFactory#14), so earlier ledgers read the same
            row.insert(2, "; ".join(f"`{x}`" for x in r.runners) or "-")
        if routed:          # the column exists only for a run that used --routing, so earlier ledgers read the same
            row.insert(2, "; ".join(_run_label(x) for x in r.routed_runs) or "-")
        rows.append(row)
    head = ["Issue", "Outcome", "Subagents", "Repairs", "Elapsed", "Tokens", "Cost", "Commits"]
    if with_est:
        head.insert(7, "Estimated cost")
    if on_runners:
        head.insert(2, "Runner")
    if routed:
        head.insert(2, "Provider / model")
    L += _table(head, rows) if rows else ["No issue was attempted, held or interrupted."]
    L += [""]
    notes: list[str] = []
    for r in ledger.issues.values():
        for a in r.attempts:
            bits = []
            if a.resume:
                bits.append("resumed an interrupted attempt")
            if a.detail:
                bits.append(f"detail: {a.detail}")
            if a.error:
                bits.append(f"executor error: {_flat(a.error, 160)}")
            if a.timed_out:
                bits.append("timed out")
            if a.exit_code not in (None, 0):
                bits.append(f"exit code {a.exit_code}")
            if a.denials:
                bits.append(f"{a.denials} permission denial{'s' if a.denials != 1 else ''} (a would-be approval prompt, "
                            "refused automatically)")
            if a.clone_kept:
                bits.append(f"clone kept at {a.clone_kept}")
            if a.dispatched and a.outcome is None:
                bits.append("no issue_finished event: interrupted")
            bits += a.notes
            if bits:
                notes.append(f"- {r.key} attempt {a.attempt}: " + "; ".join(bits))
        if r.state == "held" and r.held_reasons:
            notes.append(f"- {r.key} held: " + "; ".join(_flat(x, 160) for x in r.held_reasons))
        for n in r.route_notes:
            notes.append(f"- {r.key} routing: {n}")
        for k in sorted(r.other_events):
            what = "counted as repair attempt" if k in REPAIR_ATTEMPT_EVENTS else "preserved under Unknown event types"
            notes.append(f"- {r.key}: {r.other_events[k]} `{k}` event{'s' if r.other_events[k] != 1 else ''} ({what})")
    if notes:
        L += ["Notes", ""] + notes + [""]

    if routed:
        L += _routing_section(ledger)
    L += ["## Human interventions", ""]
    live = ledger.counted
    if live:
        rows = [[n, i.ts or UNAVAILABLE, i.kind, i.source, i.issue, i.reason] for n, i in enumerate(live, start=1)]
        L += _table(["#", "When", "Kind", "Source", "Issue", "Reason"], rows)
    else:
        L += [f"None: {routine} routine / {protected} protected-action."]
    L += [""]
    sup = [i for i in ledger.interventions if i.superseded_by is not None]
    if sup:
        L += ["Detected but not counted again, because an intervention was recorded for the same issue:", ""]
        L += [f"- {i.issue}: {i.reason} (covered by the record on line {i.superseded_by})" for i in sup] + [""]

    L += ["## Events", ""]
    known = sorted(k for k in ledger.event_counts if k in KNOWN_EVENTS)
    unk = sorted(k for k in ledger.event_counts if k not in KNOWN_EVENTS)
    L += _table(["Event", "Count", "Known"], [[k, ledger.event_counts[k], "yes"] for k in known]
                + [[k, ledger.event_counts[k], "no (preserved below)"] for k in unk]) + [""]
    L += ["### Unknown event types", ""]
    if ledger.unknown:
        L += ["Every event of a type this ledger does not know, in file order: the line number of the events file, then the event as JSON with sorted keys (nothing is dropped).", "",
              "```json"]
        L += [f"{ln}: " + json.dumps(ev, sort_keys=True, ensure_ascii=False, default=str) for ln, ev in ledger.unknown]
        L += ["```", ""]
    else:
        L += ["None: every event in the stream is of a type this ledger knows.", ""]

    L += ["## Data quality", ""]
    if ledger.malformed:
        L += [f"**{len(ledger.malformed)} malformed line{'s' if len(ledger.malformed) != 1 else ''}** in the events file "
              "(not events; reported, not used):", ""]
        L += _table(["Line", "Problem", "Text"], [[m.line, m.reason, _flat(m.text, 100)] for m in ledger.malformed]) + [""]
    else:
        L += ["No malformed lines."] + [""]
    if ledger.warnings:
        L += ["Warnings:", ""] + [f"- {w}" for w in ledger.warnings] + [""]
    else:
        L += ["No warnings.", ""]
    return "\n".join(L).rstrip("\n") + "\n"


# ---------------------------------------------------------------------------------------------- CLI

def default_out_path(ledger: Ledger) -> Path:
    date = ledger.run_date or (ledger.first_ts or "")[:10] or "unknown-date"
    proj = ledger.project if ledger.project is not None else "unknown"
    return Path("docs") / "runs" / f"{date}-{proj}.md"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_build(args) -> int:
    try:
        raw = Path(args.events).read_bytes()
    except OSError as exc:
        print(f"error: cannot read {args.events}: {exc}", file=sys.stderr)
        return 2
    ledger = build_ledger(raw, args.project)
    for m in ledger.malformed:
        print(f"warning: {args.events} line {m.line}: {m.reason}", file=sys.stderr)
    if not ledger.event_counts:
        print(f"error: {args.events} holds no events" + (f" ({len(ledger.malformed)} malformed line(s))" if ledger.malformed else ""),
              file=sys.stderr)
        return 2
    text = render_markdown(ledger)
    line = summary_line(ledger)
    if args.print_only:
        sys.stdout.write(line + "\n\n" + text)
    else:
        out = Path(args.out) if args.out else default_out_path(ledger)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        except OSError as exc:
            print(f"error: cannot write {out}: {exc}", file=sys.stderr)
            return 2
        print(line)
        print(f"ledger written to {out} (not committed: add and push it yourself)", file=sys.stderr)
    return 1 if (args.strict and (ledger.malformed or ledger.warnings)) else 0


def cmd_intervene(args) -> int:
    reason = " ".join(args.reason.split())
    if not reason:
        print("error: an intervention needs a reason", file=sys.stderr)
        return 2
    if args.issue and not ISSUE_KEY.match(args.issue):
        print(f"error: --issue must look like owner/repo#123, got {args.issue!r}", file=sys.stderr)
        return 2
    ts = args.at or _utc_now()
    if _parse_ts(ts) is None:
        print(f"error: --at must be an ISO 8601 UTC time such as 2026-12-10T10:00:00Z, got {ts!r}", file=sys.stderr)
        return 2
    ev: dict = {"event": "intervention", "ts": ts}
    if args.project is not None:
        ev["project"] = args.project
    ev["kind"] = args.kind
    ev["reason"] = reason
    if args.issue:
        ev["issue"] = args.issue
    ev["source"] = "ledger-cli"
    path = Path(args.events)
    try:
        needs_break = path.exists() and path.stat().st_size > 0 and not path.read_bytes().endswith(b"\n")
        with open(path, "ab") as fh:
            fh.write((b"\n" if needs_break else b"") + (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
    except OSError as exc:
        print(f"error: cannot append to {path}: {exc}", file=sys.stderr)
        return 2
    print(f"recorded {args.kind} intervention in {path}: {reason}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m darkfactory.ledger", description="Run ledger built from the orchestrator's events.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the Markdown ledger and print a one-line summary")
    b.add_argument("--events", required=True, metavar="FILE", help="JSON-lines event file written by orchestrate --events")
    b.add_argument("--out", metavar="PATH", help="ledger file to write (default docs/runs/<UTC date>-<project>.md)")
    b.add_argument("--project", type=int, help="project number (default: from the events)")
    b.add_argument("--print-only", action="store_true", help="write no file; print the summary line, a blank line and the ledger")
    b.add_argument("--strict", action="store_true", help="exit 1 when the events file has malformed lines or warnings")
    b.set_defaults(fn=cmd_build)
    i = sub.add_parser("intervene", help="append a human-intervention event to an events file")
    i.add_argument("reason", help="why a human stepped in, in one line")
    i.add_argument("--events", required=True, metavar="FILE")
    i.add_argument("--kind", choices=KINDS, default=ROUTINE, help="routine (default) or protected-action (an expected stop)")
    i.add_argument("--issue", metavar="KEY", help="the issue it concerned, owner/repo#n")
    i.add_argument("--project", type=int)
    i.add_argument("--at", metavar="TS", help="UTC time of the intervention (default: now), e.g. 2026-12-10T10:00:00Z")
    i.set_defaults(fn=cmd_intervene)
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
