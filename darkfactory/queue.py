"""Resolve the ready queue and parallel slices of a board from its native blocked-by links.

``build_queue`` is pure: it takes a complete Snapshot and returns a :class:`Queue`. The CLI reads a board (or a
recorded snapshot file) and prints the queue. See docs/queue.md.

Rules
-----
* Parked items never appear: archived items and items with status ``No Action``.
* Finished items never appear: closed issues and status ``Done`` (unless ``ignore_status``, which treats every
  non-parked item as unfinished so a fully Done board can still be checked).
* Slice 1 holds unfinished items with no unfinished blocker. Slice N holds items whose unfinished blockers are
  all in earlier slices (the earliest slice that rule allows). Issues in one slice can run in parallel.
* ``serialize_repos`` additionally keeps two issues of one repository out of the same slice.
* A blocker that is not on the board is satisfied when it is closed, and holds its dependants back
  (``externally_blocked``, not sliced) when it is open. A blocker with no recorded state is an error.
* Dependency cycles, unknown blockers and incomplete snapshots raise :class:`QueueError`; no queue is produced.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field

from darkfactory.snapshot import Item, Snapshot

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
PARKED_STATUS = "No Action"
DONE_STATUS = "Done"
READY_STATUS = "Ready"


class QueueError(RuntimeError):
    """The queue cannot be resolved safely. No queue is produced."""


@dataclass
class Entry:
    key: str
    repo: str
    number: int
    title: str
    status: str | None
    priority: str | None
    workstream: str | None
    estimate: float | None
    forecast_start: str | None
    forecast_finish: str | None
    ready: bool                 # the board status is Ready
    dispatchable: bool          # Ready and no unfinished blocker (slice 1)
    blocked_by: list[str]       # unfinished blockers on the board
    slice: int = 0


@dataclass
class Queue:
    owner: str
    project: int
    fetched_at: str
    ignore_status: bool
    serialize_repos: bool
    slices: list[list[Entry]] = field(default_factory=list)
    externally_blocked: list[dict] = field(default_factory=list)   # {"key", "reasons": [...]}

    @property
    def entries(self) -> list[Entry]:
        return [e for s in self.slices for e in s]

    @property
    def ready(self) -> list[Entry]:
        return [e for e in self.entries if e.ready]

    def to_dict(self) -> dict:
        def ent(e: Entry) -> dict:
            return {k: getattr(e, k) for k in ("key", "repo", "number", "title", "status", "priority", "workstream",
                                               "estimate", "forecast_start", "forecast_finish", "ready",
                                               "dispatchable", "blocked_by")}
        return {
            "owner": self.owner, "project": self.project, "fetched_at": self.fetched_at,
            "ignore_status": self.ignore_status, "serialize_repos": self.serialize_repos,
            "counts": {"slices": len(self.slices), "queued": len(self.entries), "ready": len(self.ready),
                       "dispatchable": sum(e.dispatchable for e in self.entries),
                       "externally_blocked": len(self.externally_blocked)},
            "slices": [{"slice": n, "items": [ent(e) for e in s]} for n, s in enumerate(self.slices, 1)],
            "ready": [e.key for e in self.ready],
            "dispatchable": [e.key for e in self.entries if e.dispatchable],
            "externally_blocked": self.externally_blocked,
        }


def _is_parked(i: Item) -> bool:
    return i.archived or i.status == PARKED_STATUS


def _is_finished(i: Item, ignore_status: bool) -> bool:
    if _is_parked(i):
        return True
    if ignore_status:
        return False
    return i.state == "CLOSED" or i.status == DONE_STATUS


def _sort_key(i: Item):
    return (PRIORITY_RANK.get(i.priority or "", 9), i.forecast_start or "9999-99-99", i.repo.lower(), i.number)


def _find_cycle(edges: dict[str, list[str]], nodes: set[str]) -> list[str]:
    """Return one dependency cycle (as a list of keys, first == last) within ``nodes``."""
    color: dict[str, int] = {}
    stack: list[str] = []

    def visit(start: str) -> list[str] | None:
        work = [(start, iter(edges[start]))]
        color[start] = 1
        stack.append(start)
        while work:
            node, it = work[-1]
            for nxt in it:
                if nxt not in nodes:
                    continue
                if color.get(nxt, 0) == 1:
                    return stack[stack.index(nxt):] + [nxt]
                if color.get(nxt, 0) == 0:
                    color[nxt] = 1
                    stack.append(nxt)
                    work.append((nxt, iter(edges[nxt])))
                    break
            else:
                color[node] = 2
                stack.pop()
                work.pop()
        return None

    for n in sorted(nodes):
        if color.get(n, 0) == 0:
            found = visit(n)
            if found:
                return found
    return []


def build_queue(snap: Snapshot, ignore_status: bool = False, serialize_repos: bool = False) -> Queue:
    if not snap.complete:
        raise QueueError("the snapshot is incomplete (a page, item or blocker could not be read); refusing to "
                         "build a queue")
    items: dict[str, Item] = {}
    for i in snap.items:
        if i.key in items:
            raise QueueError(f"{i.key} appears more than once in the snapshot")
        items[i.key] = i

    unfinished = {k for k, i in items.items() if not _is_finished(i, ignore_status)}

    edges: dict[str, list[str]] = {}          # item -> unfinished on-board blockers
    external: dict[str, list[str]] = {}       # item -> open off-board blockers
    missing: list[str] = []
    for k in sorted(unfinished):
        edges[k], ext = [], []
        for b in items[k].blocked_by:
            if b in items:
                if b in unfinished:
                    edges[k].append(b)
            else:
                state = items[k].blocker_states.get(b)
                if state is None:
                    missing.append(f"{k} is blocked by {b}, which is not on the board and has no recorded state")
                elif state != "CLOSED":
                    ext.append(b)
        if ext:
            external[k] = ext
    if missing:
        raise QueueError("blockers missing from the snapshot:\n  " + "\n  ".join(missing))

    cycle = _find_cycle(edges, unfinished)
    if cycle:
        raise QueueError("dependency cycle: " + " -> ".join(cycle))

    # Items held back, directly or transitively, by an open blocker outside the board are not sliced.
    held: dict[str, list[str]] = {k: [f"open blocker outside the board: {b}" for b in v] for k, v in external.items()}
    changed = True
    while changed:
        changed = False
        for k in sorted(unfinished):
            if k in held:
                continue
            via = [b for b in edges[k] if b in held]
            if via:
                held[k] = [f"blocked by {b}, which is held back" for b in via]
                changed = True

    queue = Queue(snap.owner, snap.project, snap.fetched_at, ignore_status, serialize_repos)
    queue.externally_blocked = [{"key": k, "reasons": held[k]} for k in sorted(held)]

    pending = unfinished - set(held)
    placed: dict[str, int] = {}
    n = 0
    while pending:
        n += 1
        candidates = sorted((items[k] for k in pending if all(b in placed for b in edges[k] if b not in held)),
                            key=_sort_key)
        if not candidates:  # cannot happen after the cycle check; fail rather than loop
            raise QueueError("internal error: no schedulable items remain: " + ", ".join(sorted(pending)))
        chosen: list[Item] = []
        repos: set[str] = set()
        for c in candidates:
            if serialize_repos and c.repo in repos:
                continue
            repos.add(c.repo)
            chosen.append(c)
        for c in chosen:
            placed[c.key] = n
            pending.discard(c.key)
        queue.slices.append([
            Entry(key=c.key, repo=c.repo, number=c.number, title=c.title, status=c.status, priority=c.priority,
                  workstream=c.workstream, estimate=c.estimate, forecast_start=c.forecast_start,
                  forecast_finish=c.forecast_finish, ready=c.status == READY_STATUS,
                  dispatchable=c.status == READY_STATUS and not edges[c.key], blocked_by=list(edges[c.key]),
                  slice=n)
            for c in chosen])
    return queue


def render_table(q: Queue) -> str:
    lines = [f"Project {q.owner}/{q.project}  fetched {q.fetched_at or 'n/a'}"
             f"{'  (status ignored)' if q.ignore_status else ''}"
             f"{'  (one issue per repository per slice)' if q.serialize_repos else ''}"]
    rows = [("SLICE", "READY", "ITEM", "STATUS", "PRI", "FORECAST START", "UNFINISHED BLOCKERS", "TITLE")]

    def blockers(e: Entry) -> str:
        if not e.blocked_by:
            return "-"
        head = ", ".join(e.blocked_by[:2])
        return head if len(e.blocked_by) <= 2 else f"{head} (+{len(e.blocked_by) - 2} more)"

    def title(t: str) -> str:
        return t if len(t) <= 60 else t[:57] + "..."

    for s in q.slices:
        for e in s:
            rows.append((str(e.slice), "yes" if e.ready else "", e.key, e.status or "-", e.priority or "-",
                         e.forecast_start or "-", blockers(e), title(e.title)))
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]) - 1)]
    for r in rows:
        lines.append("  ".join(r[c].ljust(widths[c]) for c in range(len(widths))) + "  " + r[-1])
    if len(rows) == 1:
        lines.append("(no unfinished items)")
    d = q.to_dict()["counts"]
    lines.append("")
    if any(len(e.blocked_by) > 2 for e in q.entries):
        lines.append("Full blocker lists: use --json.")
    lines.append(f"{d['queued']} queued in {d['slices']} slice(s); {d['ready']} Ready, "
                 f"{d['dispatchable']} dispatchable now (Ready with no unfinished blocker); "
                 f"{d['externally_blocked']} held back by blockers outside the board")
    if q.externally_blocked:
        lines.append("Held back (not sliced):")
        for h in q.externally_blocked:
            lines.append(f"  {h['key']}: " + "; ".join(h["reasons"]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m darkfactory.queue",
                                 description="Print the unfinished items of a Projects v2 board in blocker order, "
                                             "grouped into slices that can run in parallel.")
    ap.add_argument("project", type=int, help="project number")
    ap.add_argument("--owner", default="GuicedEE")
    ap.add_argument("--snapshot", metavar="FILE", help="read a recorded snapshot JSON instead of the live board")
    ap.add_argument("--json", action="store_true", help="print JSON for the orchestrator instead of a table")
    ap.add_argument("--ignore-status", action="store_true",
                    help="treat every item except archived and No Action as unfinished, even Done and closed")
    ap.add_argument("--serialize-repos", action="store_true",
                    help="keep two issues of the same repository out of the same slice")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    try:
        if args.snapshot:
            try:
                with open(args.snapshot, encoding="utf-8") as fh:
                    snap = Snapshot.from_json(fh.read())
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise QueueError(f"cannot read snapshot {args.snapshot}: {exc}") from exc
            if snap.project != args.project or snap.owner.lower() != args.owner.lower():
                raise QueueError(f"snapshot is for {snap.owner}/{snap.project}, not {args.owner}/{args.project}")
        else:
            from darkfactory.board import fetch_snapshot
            snap = fetch_snapshot(args.owner, args.project)
        queue = build_queue(snap, ignore_status=args.ignore_status, serialize_repos=args.serialize_repos)
    except QueueError as exc:
        print(f"error: {exc}\nno queue produced", file=sys.stderr)
        return 2
    except RuntimeError as exc:   # BoardReadError
        print(f"error: board read failed: {exc}\nno queue produced", file=sys.stderr)
        return 2
    print(json.dumps(queue.to_dict(), indent=2) if args.json else render_table(queue))
    return 0


if __name__ == "__main__":
    sys.exit(main())
