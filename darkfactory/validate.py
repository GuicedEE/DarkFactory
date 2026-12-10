"""Board validator: refuse to dispatch work from a board whose issues are not fully specified.

Library use::

    from darkfactory.validate import validate, ensure_valid
    findings = validate(snapshot, "dark-factory")   # list[Finding], errors and warnings
    ensure_valid(snapshot, "dark-factory")          # raises BoardInvalid when there is any error

Command line (exit 0 when there are no errors, 1 when there are, 2 when the board could not be read)::

    python -m darkfactory.validate 13 [--owner GuicedEE] [--snapshot snap.json]
        [--profile dark-factory|generic] [--include-closed] [--json]

See docs/validate.md for the rule list.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass, asdict
from datetime import date

from darkfactory.snapshot import Item, Snapshot
from darkfactory.workdays import add_workdays, non_workday_reason

ERROR = "error"
WARN = "warn"

STATUSES = ("Backlog", "Ready", "In Progress", "Blocked", "In Review", "Done", "No Action")
INACTIVE_STATUSES = ("Done", "No Action")
BOARD_KEY = "(board)"


@dataclass(frozen=True)
class Finding:
    item: str          # "owner/repo#number", or "(board)" for a finding about the snapshot itself
    rule: str          # stable rule id, see docs/validate.md
    severity: str      # "error" or "warn"
    message: str

    def __str__(self) -> str:
        return f"{self.severity.upper():5} {self.item} [{self.rule}] {self.message}"


@dataclass(frozen=True)
class Profile:
    name: str
    project_label: str | None = None   # label every item must carry
    require_category: bool = False     # exactly one `factory-*` label
    prerequisite_headings: tuple[str, ...] = ("prerequisites",)   # body headings that list dependency links


# `factory-*` labels that are state markers, not category labels (DarkFactory#19): `factory-paused` on the tracking issue
# pauses the board (docs/actions.md) and must not count as a second category.
NON_CATEGORY_LABELS = frozenset({"factory-paused"})

PROFILES = {
    "dark-factory": Profile("dark-factory", project_label="dark-factory", require_category=True),
    # Older boards (7, 10) used their own labels, so the dark-factory / factory-* rules are dropped.
    # Boards 7 and 10 titled the same section "Dependencies".
    "generic": Profile("generic", prerequisite_headings=("prerequisites", "dependencies")),
}


class SnapshotUnavailable(Exception):
    """The snapshot could not be loaded (CLI exit code 2)."""


class BoardInvalid(Exception):
    """Raised by ``ensure_valid``. ``findings`` holds every finding, errors and warnings."""

    def __init__(self, findings: list[Finding]):
        self.findings = findings
        errors = [f for f in findings if f.severity == ERROR]
        shown = "\n".join(f"  {f}" for f in errors[:20])
        more = f"\n  ... and {len(errors) - 20} more" if len(errors) > 20 else ""
        super().__init__(f"board is invalid: {len(errors)} error(s)\n{shown}{more}")

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == ERROR]


def is_active(item: Item) -> bool:
    """Open, not archived, and not Done or No Action: the items that are still to be worked."""
    return item.state == "OPEN" and not item.archived and item.status not in INACTIVE_STATUSES


def _resolve_profile(profile: Profile | str) -> Profile:
    if isinstance(profile, Profile):
        return profile
    try:
        return PROFILES[profile]
    except KeyError:
        raise ValueError(f"unknown profile {profile!r}; expected one of {', '.join(PROFILES)}") from None


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------- body parsing

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_MD_LINK = re.compile(r"\[[^\]]*\]\([^)]*\)")
_URL_REF = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)/(?:issues|pull)/(\d+)")
_SHORT_REF = re.compile(r"(?<![\w/.-])([\w.-]+/[\w.-]+)#(\d+)")
_LOCAL_REF = re.compile(r"(?<![\w/&])#(\d+)\b")
_CHECKBOX = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[[ xX]\][ \t]+\S", re.M)


def prerequisite_links(body: str, repo: str, headings: tuple[str, ...] = ("prerequisites",)) -> set[str] | None:
    """Issue keys linked under a "Prerequisites" heading, or None when the body has no such heading.

    Recognises issue URLs, ``owner/repo#n`` and bare ``#n`` (resolved against ``repo``)."""
    lines = body.replace("\r\n", "\n").split("\n")
    section: list[str] | None = None
    in_fence = False
    for line in lines:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            if section is not None:
                break
            if m.group(1).strip().lower().rstrip(":") in headings:
                section = []
            continue
        if section is not None:
            section.append(line)
    if section is None:
        return None
    text = "\n".join(section)
    keys = {f"{o}/{r}#{n}" for o, r, n in _URL_REF.findall(text)}
    text = _URL_REF.sub(" ", _MD_LINK.sub(" ", text))   # drop link text such as "[BOM #10](...)" so it is not read as a ref
    keys |= {f"{r}#{n}" for r, n in _SHORT_REF.findall(text)}
    text = _SHORT_REF.sub(" ", text)
    keys |= {f"{repo}#{n}" for n in _LOCAL_REF.findall(text)}
    return keys


def has_acceptance_checkboxes(body: str) -> bool:
    return bool(_CHECKBOX.search(body.replace("\r\n", "\n")))


# --------------------------------------------------------------------------------------------------- the rules

def _label_findings(item: Item, profile: Profile) -> list[Finding]:
    out: list[Finding] = []
    labels = item.labels
    if profile.project_label and profile.project_label not in labels:
        out.append(Finding(item.key, "label-project", ERROR, f"missing the `{profile.project_label}` label"))
    if profile.require_category:
        cats = sorted(l for l in labels if l.lower().startswith("factory-") and l.lower() not in NON_CATEGORY_LABELS)
        if not cats:
            out.append(Finding(item.key, "label-category", ERROR, "missing a `factory-*` category label"))
        elif len(cats) > 1:
            out.append(Finding(item.key, "label-category", ERROR,
                               f"expected exactly one `factory-*` category label, found {len(cats)}: {', '.join(cats)}"))
    kinds = sorted(l for l in labels if l.lower().startswith("kind:"))
    if not kinds:
        out.append(Finding(item.key, "label-kind", ERROR, "missing a `kind:` label"))
    elif len(kinds) > 1:
        out.append(Finding(item.key, "label-kind", WARN, f"more than one `kind:` label: {', '.join(kinds)}"))
    return out


def _field_findings(item: Item) -> list[Finding]:
    out: list[Finding] = []
    if not item.status:
        out.append(Finding(item.key, "status-missing", ERROR, "no Status on the board"))
    elif item.status not in STATUSES:
        out.append(Finding(item.key, "status-unknown", ERROR,
                           f"Status {item.status!r} is not one of {', '.join(STATUSES)}"))
    if not item.workstream:
        out.append(Finding(item.key, "workstream-missing", ERROR, "no Workstream on the board"))
    if not item.priority:
        out.append(Finding(item.key, "priority-missing", ERROR, "no Priority on the board"))
    if item.estimate is None:
        out.append(Finding(item.key, "estimate-missing", ERROR, "no Estimate (days) on the board"))
    elif not item.estimate > 0:
        out.append(Finding(item.key, "estimate-invalid", ERROR, f"Estimate (days) must be positive, found {item.estimate}"))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", item.repo or "") or item.number <= 0:
        out.append(Finding(item.key, "repository-missing", ERROR, "no owning repository (expected owner/repo and an issue number)"))
    return out


def _forecast_findings(item: Item, by_key: dict[str, Item]) -> list[Finding]:
    out: list[Finding] = []
    dates: dict[str, date] = {}
    for label, rule, raw in (("start", "forecast-start", item.forecast_start), ("finish", "forecast-finish", item.forecast_finish)):
        if not raw:
            out.append(Finding(item.key, f"{rule}-missing", ERROR, f"no Forecast {label} on the board"))
            continue
        parsed = _parse_date(raw)
        if parsed is None:
            out.append(Finding(item.key, f"{rule}-invalid", ERROR, f"Forecast {label} {raw!r} is not an ISO date"))
            continue
        dates[label] = parsed
        why = non_workday_reason(parsed)
        if why:
            out.append(Finding(item.key, "forecast-nonworkday", ERROR,
                               f"Forecast {label} {raw} is not a South African working day ({why})"))
    start, finish = dates.get("start"), dates.get("finish")
    if start and finish and item.estimate and item.estimate > 0:
        days = max(1, math.ceil(item.estimate))
        earliest = add_workdays(start, days - 1)
        if finish < earliest:
            out.append(Finding(item.key, "forecast-too-short", ERROR,
                               f"Forecast finish {finish} is before {earliest}, which is start {start} plus "
                               f"{days - 1} working day(s) for an estimate of {item.estimate:g} day(s)"))
    elif start and finish and finish < start:
        out.append(Finding(item.key, "forecast-too-short", ERROR, f"Forecast finish {finish} is before start {start}"))
    if start:
        for bkey in item.blocked_by:
            blocker = by_key.get(bkey)
            bfinish = _parse_date(blocker.forecast_finish) if blocker and blocker.forecast_finish else None
            if bfinish and start <= bfinish:
                out.append(Finding(item.key, "forecast-before-blocker", ERROR,
                                   f"Forecast start {start} is not after the forecast finish {bfinish} of blocker {bkey}"))
    return out


def _body_findings(item: Item, profile: Profile) -> list[Finding]:
    out: list[Finding] = []
    if not has_acceptance_checkboxes(item.body):
        out.append(Finding(item.key, "acceptance-checkboxes", ERROR, "the body has no acceptance checkboxes (`- [ ] ...`)"))
    listed = prerequisite_links(item.body, item.repo, profile.prerequisite_headings)
    if listed is not None:
        native = set(item.blocked_by)
        for key in sorted(listed - native):
            out.append(Finding(item.key, "blockers-mismatch", ERROR,
                               f"Prerequisites lists {key} but it is not a native blocked-by link"))
        for key in sorted(native - listed):
            out.append(Finding(item.key, "blockers-mismatch", ERROR,
                               f"native blocker {key} is not listed under Prerequisites"))
    return out


def _blocker_state(item: Item, key: str, by_key: dict[str, Item]) -> str | None:
    """OPEN or CLOSED for a native blocker, or None when the snapshot does not say (an off-board blocker read
    by a producer that does not fill ``blocker_states``)."""
    state = item.blocker_states.get(key)
    if state is None and key in by_key:
        state = by_key[key].state
    return state


def _status_findings(item: Item, by_key: dict[str, Item]) -> list[Finding]:
    """Warnings only. A blocker whose state is unknown neither proves nor disproves that the item is blocked."""
    states = {k: _blocker_state(item, k, by_key) for k in item.blocked_by}
    open_blockers = [k for k, st in states.items() if st is not None and st != "CLOSED"]
    unknown = [k for k, st in states.items() if st is None]
    out: list[Finding] = []
    if item.status == "Blocked" and not open_blockers and not unknown:
        why = "has no native blocker" if not item.blocked_by else "has only closed native blockers"
        out.append(Finding(item.key, "status-blocked-unblocked", WARN, f"Status is Blocked but the issue {why}"))
    if item.status == "Ready" and open_blockers:
        out.append(Finding(item.key, "status-ready-blocked", WARN,
                           f"Status is Ready but native blocker(s) are still open: {', '.join(open_blockers)}"))
    return out


def validate(snapshot: Snapshot, profile: Profile | str = "dark-factory", include_closed: bool = False) -> list[Finding]:
    """Check every open, unarchived item that is not Done or No Action (all items with ``include_closed``).

    Returns every finding, errors and warnings, ordered by item then rule. An incomplete snapshot yields an
    error against ``(board)`` because a missing page or blocker could hide failures."""
    prof = _resolve_profile(profile)
    by_key = snapshot.by_key()
    findings: list[Finding] = []
    if not snapshot.complete:
        findings.append(Finding(BOARD_KEY, "snapshot-incomplete", ERROR,
                                "the snapshot is incomplete (a page, item or blocker could not be read); "
                                "refusing to treat the board as valid"))
    for item in snapshot.items:
        if not include_closed and not is_active(item):
            continue
        findings += _label_findings(item, prof)
        findings += _field_findings(item)
        findings += _forecast_findings(item, by_key)
        findings += _body_findings(item, prof)
        findings += _status_findings(item, by_key)
    return findings


def errors_of(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == ERROR]


def ensure_valid(snapshot: Snapshot, profile: Profile | str = "dark-factory", include_closed: bool = False) -> list[Finding]:
    """Raise ``BoardInvalid`` when ``validate`` reports any error; otherwise return the findings (warnings only)."""
    findings = validate(snapshot, profile, include_closed)
    if errors_of(findings):
        raise BoardInvalid(findings)
    return findings


# -------------------------------------------------------------------------------------------------------- CLI

def _load_snapshot(args: argparse.Namespace) -> Snapshot:
    if args.snapshot:
        with open(args.snapshot, encoding="utf-8") as fh:
            return Snapshot.from_json(fh.read())
    if args.project is None:
        raise SnapshotUnavailable("give a project number, or --snapshot FILE")
    try:
        from darkfactory.board import fetch_snapshot  # imported lazily: board.py is not needed to validate a snapshot
    except ImportError as exc:
        raise SnapshotUnavailable(f"cannot read the live board because darkfactory.board.fetch_snapshot is not "
                                  f"available ({exc}); pass --snapshot FILE instead") from None
    return fetch_snapshot(args.owner, args.project)


def _report_text(snapshot: Snapshot, findings: list[Finding], profile: str, include_closed: bool) -> str:
    items = [i for i in snapshot.items if include_closed or is_active(i)]
    failing = {f.item for f in errors_of(findings)}
    lines = [f"Board {snapshot.owner}/{snapshot.project}: profile {profile}, {len(items)} item(s) checked "
             f"of {len(snapshot.items)}" + ("" if include_closed else " (open, active only)")]
    for f in findings:
        lines.append(str(f))
    errs = len(errors_of(findings))
    warns = len(findings) - errs
    by_rule: dict[str, int] = {}
    for f in findings:
        by_rule[f.rule] = by_rule.get(f.rule, 0) + 1
    if by_rule:
        lines.append("By rule: " + ", ".join(f"{r} x{n}" for r, n in sorted(by_rule.items())))
    lines.append(f"{'FAIL' if errs else 'PASS'}: {errs} error(s), {warns} warning(s); "
                 f"{len(failing - {BOARD_KEY})} item(s) with errors")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m darkfactory.validate",
                                description="Validate that every open issue on a GitHub Projects v2 board is fully specified.")
    p.add_argument("project", nargs="?", type=int, help="project number (optional with --snapshot)")
    p.add_argument("--owner", default="GuicedEE", help="organisation that owns the project (default GuicedEE)")
    p.add_argument("--snapshot", metavar="FILE", help="read a recorded snapshot JSON instead of the live board")
    p.add_argument("--profile", choices=sorted(PROFILES), default="dark-factory")
    p.add_argument("--include-closed", action="store_true", help="also check Done, No Action, closed and archived items")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = p.parse_args(argv)
    try:
        snapshot = _load_snapshot(args)
        findings = validate(snapshot, args.profile, args.include_closed)
    except (SnapshotUnavailable, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    errs = len(errors_of(findings))
    if args.json:
        print(json.dumps({"owner": snapshot.owner, "project": snapshot.project, "profile": args.profile,
                          "include_closed": args.include_closed, "ok": errs == 0, "errors": errs,
                          "warnings": len(findings) - errs, "findings": [asdict(f) for f in findings]}, indent=2))
    else:
        print(_report_text(snapshot, findings, args.profile, args.include_closed))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
