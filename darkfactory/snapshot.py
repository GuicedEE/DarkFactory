"""The board snapshot contract shared by the queue resolver, validator, orchestrator and ledger.

A snapshot is a complete, point-in-time read of one GitHub Projects v2 board. Readers produce it,
everything else consumes it, so tests can run on recorded fixtures without network access.

JSON shape (``Snapshot.to_json`` / ``Snapshot.from_json``)::

    {"owner": "GuicedEE", "project": 13, "fetched_at": "2026-12-10T12:00:00Z", "complete": true,
     "items": [{"repo": "GuicedEE/DevelopmentSuite", "number": 290, "title": "...", "state": "OPEN",
                "archived": false, "status": "Ready", "labels": ["dark-factory"],
                "priority": "P1", "workstream": "Verification", "estimate": 1,
                "forecast_start": "2026-12-14", "forecast_finish": "2026-12-14",
                "planned_start": null, "planned_finish": null,
                "blocked_by": ["GuicedEE/DevelopmentSuite#286"],
                "blocker_states": {"GuicedEE/DevelopmentSuite#286": "CLOSED"}, "body": "..."}]}

``blocker_states`` (optional, defaults to empty) records the issue state of every blocker, including blockers that
are not on the board, so consumers can tell a satisfied (closed) off-board blocker from an open one.

``complete`` is false when any page, blocker or item could not be read. Consumers must refuse to act on an
incomplete snapshot.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict


@dataclass
class Item:
    repo: str
    number: int
    title: str = ""
    state: str = "OPEN"            # OPEN or CLOSED
    archived: bool = False
    status: str | None = None       # Backlog, Ready, In Progress, Blocked, In Review, Done, No Action
    labels: list[str] = field(default_factory=list)
    priority: str | None = None
    workstream: str | None = None
    estimate: float | None = None
    forecast_start: str | None = None   # ISO date
    forecast_finish: str | None = None
    planned_start: str | None = None
    planned_finish: str | None = None
    blocked_by: list[str] = field(default_factory=list)   # "owner/repo#number"
    body: str = ""
    blocker_states: dict[str, str] = field(default_factory=dict)   # "owner/repo#number" -> OPEN or CLOSED, for every blocker

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass
class Snapshot:
    owner: str
    project: int
    items: list[Item]
    fetched_at: str = ""
    complete: bool = True

    def by_key(self) -> dict[str, Item]:
        return {i.key: i for i in self.items}

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "Snapshot":
        d = json.loads(text)
        return cls(owner=d["owner"], project=d["project"], fetched_at=d.get("fetched_at", ""),
                   complete=d.get("complete", True), items=[Item(**i) for i in d["items"]])
