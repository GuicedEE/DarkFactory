# Ready queue and parallel slices

`darkfactory.queue` reads a GitHub Projects v2 board, or a recorded snapshot, and prints the unfinished issues in
blocker order, grouped into slices that can run in parallel. Native blocked-by links are the only ordering input.
Python 3.11+, standard library only; live reads use the `gh` CLI, so `gh auth status` must succeed.

## Usage

```text
python -m darkfactory.queue <project> [--owner GuicedEE] [--snapshot file.json] [--json]
                                      [--ignore-status] [--serialize-repos]
```

| Option | Effect |
| --- | --- |
| `<project>` | Org project number, for example `13`. |
| `--owner` | Organisation login. Default `GuicedEE`. |
| `--snapshot FILE` | Use a recorded snapshot (see `darkfactory/snapshot.py`) instead of the live board. Owner and project must match. |
| `--json` | Print JSON for the orchestrator instead of the table. |
| `--ignore-status` | Treat every item except archived and `No Action` as unfinished, including `Done` and closed ones. Use it to check a fully Done board. |
| `--serialize-repos` | Never put two issues of the same repository in one slice. Default off; the orchestrator decides. |

Exit code 0 with the queue on stdout, or exit code 2 with a message on stderr and nothing on stdout.

## Rules

* Never queued: archived issues, status `No Action`, and (unless `--ignore-status`) closed issues and status `Done`.
* Slice 1 holds unfinished issues with no unfinished blocker. Slice N holds issues whose unfinished blockers are all
  in earlier slices, in the earliest slice that allows. A blocker that is finished or parked no longer blocks.
* Order inside a slice: priority (P0 first), forecast start, repository, number.
* `ready` marks items whose board status is `Ready`. `dispatchable` is `Ready` with no unfinished blocker, which is
  what an orchestrator may start now. A Ready item in slice 2 or later is an inconsistency worth a look.
* A blocker that is not on the board is satisfied when it is closed. When it is open it holds its dependants back:
  they are not sliced and are listed under `externally_blocked` (JSON) or "Held back" (table). Board 10 has one
  such item, `MicroProfile-TCK#10`, blocked by open issues of board 7.

## Aborts (no queue is printed)

* Any page, item, field-value page or blocker that cannot be read: `darkfactory.board.fetch_snapshot` raises
  `BoardReadError` (GraphQL `errors`, null nodes, a blocker count that does not match, a non-issue item, an
  item total that does not match). `gh` failures are retried three times, then the run aborts.
* A snapshot with `complete: false`.
* A blocker that is neither on the board nor has a recorded state (inaccessible or unknown).
* A dependency cycle among unfinished items, reported as `a -> b -> c -> a`.

## JSON shape

```json
{"owner": "GuicedEE", "project": 13, "fetched_at": "...", "ignore_status": false, "serialize_repos": false,
 "counts": {"slices": 5, "queued": 10, "ready": 0, "dispatchable": 0, "externally_blocked": 0},
 "slices": [{"slice": 1, "items": [{"key": "GuicedEE/DarkFactory#2", "repo": "...", "number": 2, "title": "...",
   "status": "Ready", "priority": "P1", "workstream": "...", "estimate": 3.0, "forecast_start": "2026-12-14",
   "forecast_finish": "2026-12-17", "ready": true, "dispatchable": true, "blocked_by": []}]}],
 "ready": ["GuicedEE/DarkFactory#2"], "dispatchable": ["GuicedEE/DarkFactory#2"], "externally_blocked": []}
```

`blocked_by` lists only the unfinished blockers on the board.

## Reading a board from code

```python
from darkfactory.board import fetch_snapshot      # raises BoardReadError, never returns a partial snapshot
from darkfactory.queue import build_queue
queue = build_queue(fetch_snapshot("GuicedEE", 13), serialize_repos=False)
```

`fetch_snapshot` records the state (`OPEN`/`CLOSED`) of every blocker in `Item.blocker_states`, including blockers
outside the board. It does not read sub-issue links, which the snapshot contract has no field for.

## Tests and fixtures

Run all tests, with no network access, from the repository root:

```text
python -m unittest discover -s tests -t .
```

`tests/fixtures/queue/` holds `board10-live.json` (recorded live on 2026-12-10, unmodified) and
`board13-live-bodies-stripped.json` (recorded live the same day, issue bodies emptied to keep it small), plus
small hand-made snapshots for the abort and filter cases (`cycle`, `self-cycle`, `incomplete`,
`inaccessible-blocker`, `parked`). To record a new fixture:

```text
python -c "from darkfactory.board import fetch_snapshot; open('snap.json','w',encoding='utf-8').write(fetch_snapshot('GuicedEE', 10).to_json())"
```
