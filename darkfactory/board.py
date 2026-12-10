"""Read a GitHub Projects v2 board into a :class:`~darkfactory.snapshot.Snapshot`.

Uses only the ``gh`` CLI (``gh api graphql``) and the standard library.

The read fails closed. Any transport failure, GraphQL ``errors`` entry, unreadable item, missing page or
inaccessible blocker raises :class:`BoardReadError`; a snapshot returned by :func:`fetch_snapshot` is always
complete (``complete=True``). Nothing is silently dropped.

Every connection that GitHub caps (board items, item field values, issue labels, issue blockers) is paged to
exhaustion. For blockers outside the board the state of the blocking issue is recorded in
``Item.blocker_states`` so consumers can tell a satisfied (closed) off-board blocker from an open one.

Not read: sub-issue (parent/child) links, because the snapshot contract has no field for them. Only native
blocked-by links express ordering.
"""
from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timezone
from typing import Callable

from darkfactory.snapshot import Item, Snapshot

Runner = Callable[[str, dict], dict]

PAGE = 50
NESTED = 100
RETRIES = 3

FIELD_MAP = {
    "Status": "status",
    "Priority": "priority",
    "Workstream": "workstream",
    "Estimate (days)": "estimate",
    "Forecast start": "forecast_start",
    "Forecast finish": "forecast_finish",
    "Planned start": "planned_start",
    "Planned finish": "planned_finish",
}

_FIELD_VALUES = """
fieldValues(first: %(n)d%(after)s) {
  pageInfo { hasNextPage endCursor }
  nodes {
    __typename
    ... on ProjectV2ItemFieldSingleSelectValue { name field { ... on ProjectV2FieldCommon { name } } }
    ... on ProjectV2ItemFieldNumberValue { number field { ... on ProjectV2FieldCommon { name } } }
    ... on ProjectV2ItemFieldDateValue { date field { ... on ProjectV2FieldCommon { name } } }
  }
}
"""

_BLOCKERS = """
blockedBy(first: %(n)d%(after)s) {
  totalCount
  pageInfo { hasNextPage endCursor }
  nodes { number state repository { nameWithOwner } }
}
"""

_LABELS = """
labels(first: %(n)d%(after)s) {
  pageInfo { hasNextPage endCursor }
  nodes { name }
}
"""


def _frag(template: str, n: int, after: bool = False) -> str:
    return template % {"n": n, "after": ", after: $after" if after else ""}


ITEMS_QUERY = """
query($owner: String!, $project: Int!, $after: String) {
  organization(login: $owner) {
    projectV2(number: $project) {
      items(first: %(page)d, after: $after) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isArchived
          %(fields)s
          content {
            __typename
            ... on Issue {
              id number title state body
              repository { nameWithOwner }
              %(labels)s
              %(blockers)s
            }
          }
        }
      }
    }
  }
}
""" % {"page": PAGE, "fields": _frag(_FIELD_VALUES, NESTED), "labels": _frag(_LABELS, NESTED),
       "blockers": _frag(_BLOCKERS, NESTED)}

FIELDS_MORE = """
query($id: ID!, $after: String) {
  node(id: $id) { ... on ProjectV2Item { %s } }
}
""" % _frag(_FIELD_VALUES, NESTED, True)

BLOCKERS_MORE = """
query($id: ID!, $after: String) {
  node(id: $id) { ... on Issue { %s } }
}
""" % _frag(_BLOCKERS, NESTED, True)

LABELS_MORE = """
query($id: ID!, $after: String) {
  node(id: $id) { ... on Issue { %s } }
}
""" % _frag(_LABELS, NESTED, True)


class BoardReadError(RuntimeError):
    """The board could not be read completely. No snapshot is produced."""


def gh_graphql(query: str, variables: dict) -> dict:
    """Run one GraphQL request through the gh CLI and return its ``data`` object."""
    cmd = ["gh", "api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        if v is None:
            continue
        cmd += ["-F" if isinstance(v, int) and not isinstance(v, bool) else "-f", f"{k}={v}"]
    last = ""
    for attempt in range(RETRIES):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        except OSError as exc:
            raise BoardReadError(f"cannot run gh: {exc}") from exc
        if proc.returncode == 0:
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                raise BoardReadError(f"gh returned invalid JSON: {exc}") from exc
            if payload.get("errors"):
                msgs = "; ".join(str(e.get("message", e)) for e in payload["errors"])
                raise BoardReadError(f"GraphQL errors: {msgs}")
            if payload.get("data") is None:
                raise BoardReadError("GraphQL response has no data")
            return payload["data"]
        last = (proc.stderr or proc.stdout).strip()
        time.sleep(1 + attempt)
    raise BoardReadError(f"gh api graphql failed after {RETRIES} attempts: {last}")


def _page_all(runner: Runner, query: str, node_id: str, first_page: dict, path: str, what: str) -> list[dict]:
    """Return all nodes of a nested connection, fetching further pages when the first one was cut."""
    nodes = list(first_page.get("nodes") or [])
    info = first_page.get("pageInfo") or {}
    guard = 0
    while info.get("hasNextPage"):
        cursor = info.get("endCursor")
        guard += 1
        if not cursor or guard > 1000:
            raise BoardReadError(f"cannot page {what} of {node_id}: no usable cursor")
        data = runner(query, {"id": node_id, "after": cursor})
        node = data.get("node")
        if not node or not node.get(path):
            raise BoardReadError(f"cannot read further {what} of {node_id}")
        page = node[path]
        nodes.extend(page.get("nodes") or [])
        info = page.get("pageInfo") or {}
    return nodes


def _parse_item(raw: dict, runner: Runner) -> Item:
    item_id = raw.get("id", "?")
    content = raw.get("content")
    if not content:
        raise BoardReadError(f"board item {item_id} has no readable content (inaccessible or deleted)")
    kind = content.get("__typename")
    if kind != "Issue" or "number" not in content:
        raise BoardReadError(f"board item {item_id} is a {kind or 'unknown content type'}, not an issue; "
                             "the board must contain issues only")
    repo = (content.get("repository") or {}).get("nameWithOwner")
    if not repo:
        raise BoardReadError(f"issue {content.get('number')} on item {item_id} has no readable repository")
    key = f"{repo}#{content['number']}"

    values = _page_all(runner, FIELDS_MORE, item_id, raw.get("fieldValues") or {}, "fieldValues",
                       f"field values of {key}")
    fields: dict = {}
    for v in values:
        name = ((v or {}).get("field") or {}).get("name")
        attr = FIELD_MAP.get(name)
        if not attr:
            continue
        typ = v.get("__typename")
        if typ == "ProjectV2ItemFieldSingleSelectValue":
            fields[attr] = v.get("name")
        elif typ == "ProjectV2ItemFieldNumberValue":
            fields[attr] = v.get("number")
        elif typ == "ProjectV2ItemFieldDateValue":
            fields[attr] = v.get("date")

    labels = [n["name"] for n in _page_all(runner, LABELS_MORE, content["id"], content.get("labels") or {},
                                           "labels", f"labels of {key}")]
    blockers = content.get("blockedBy")
    if blockers is None:
        raise BoardReadError(f"blockers of {key} were not returned")
    blocker_nodes = _page_all(runner, BLOCKERS_MORE, content["id"], blockers, "blockedBy", f"blockers of {key}")
    if blockers.get("totalCount") is not None and blockers["totalCount"] != len(blocker_nodes):
        raise BoardReadError(f"{key}: GitHub reports {blockers['totalCount']} blockers but {len(blocker_nodes)} "
                             "were readable (inaccessible blocker)")
    blocked_by: list[str] = []
    states: dict[str, str] = {}
    for b in blocker_nodes:
        brepo = ((b or {}).get("repository") or {}).get("nameWithOwner")
        if not b or not brepo or b.get("number") is None or not b.get("state"):
            raise BoardReadError(f"{key}: a blocker is inaccessible or unreadable")
        bkey = f"{brepo}#{b['number']}"
        if bkey not in states:
            blocked_by.append(bkey)
            states[bkey] = b["state"]

    return Item(repo=repo, number=content["number"], title=content.get("title") or "",
                state=content.get("state") or "OPEN", archived=bool(raw.get("isArchived")),
                status=fields.get("status"), labels=labels, priority=fields.get("priority"),
                workstream=fields.get("workstream"), estimate=fields.get("estimate"),
                forecast_start=fields.get("forecast_start"), forecast_finish=fields.get("forecast_finish"),
                planned_start=fields.get("planned_start"), planned_finish=fields.get("planned_finish"),
                blocked_by=blocked_by, blocker_states=states, body=content.get("body") or "")


def fetch_snapshot(owner: str, project: int, runner: Runner | None = None) -> Snapshot:
    """Read every item of org project ``project`` into a complete Snapshot, or raise BoardReadError."""
    run = runner or gh_graphql
    items: list[Item] = []
    seen: set[str] = set()
    after = None
    total = None
    pages = 0
    while True:
        pages += 1
        if pages > 1000:
            raise BoardReadError("item paging did not terminate")
        data = run(ITEMS_QUERY, {"owner": owner, "project": project, "after": after})
        org = data.get("organization")
        board = (org or {}).get("projectV2")
        if not board:
            raise BoardReadError(f"project {project} of {owner} was not found or is not accessible")
        page = board.get("items")
        if not page or page.get("nodes") is None:
            raise BoardReadError("board items page was not returned")
        total = page.get("totalCount")
        for raw in page["nodes"]:
            if raw is None:
                raise BoardReadError("a board item is inaccessible (null node)")
            item = _parse_item(raw, run)
            if item.key in seen:
                raise BoardReadError(f"{item.key} appears twice on the board")
            seen.add(item.key)
            items.append(item)
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            break
        after = info.get("endCursor")
        if not after:
            raise BoardReadError("board has another page but GitHub gave no cursor")
    if total is not None and total != len(items):
        raise BoardReadError(f"GitHub reports {total} board items but {len(items)} were read")
    return Snapshot(owner=owner, project=project, items=items, complete=True,
                    fetched_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
