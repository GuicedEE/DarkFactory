# Board validator

`darkfactory.validate` checks that every open issue on a GitHub Projects v2 board carries what the finished boards always carried, so the queue resolver and the orchestrator can trust the board. It reads a [`Snapshot`](../darkfactory/snapshot.py), never the network, so it runs on recorded fixtures. Python 3.11+, standard library only.

## Library

```python
from darkfactory.validate import validate, ensure_valid, BoardInvalid

findings = validate(snapshot, "dark-factory")      # -> list[Finding]; errors and warnings
ensure_valid(snapshot, "dark-factory")             # raises BoardInvalid if there is any error
```

- `validate(snapshot, profile="dark-factory", include_closed=False) -> list[Finding]`. `Finding` has `item` (`owner/repo#number`, or `(board)`), `rule` (the stable id below), `severity` (`"error"` or `"warn"`) and `message`.
- `ensure_valid(snapshot, profile="dark-factory", include_closed=False) -> list[Finding]` returns the findings (warnings only) when the board has no errors and raises `BoardInvalid` otherwise. `BoardInvalid.findings` holds everything, `.errors` the errors. The orchestrator ([DarkFactory#4](https://github.com/GuicedEE/DarkFactory/issues/4)) calls it before it dispatches, so it refuses to work from an invalid board. Warnings never refuse dispatch.
- An incomplete snapshot (`complete` is false) is itself an error (`snapshot-incomplete` against `(board)`), because a page or blocker that could not be read may hide failures.
- `profile` is a name (`dark-factory`, `generic`) or a `Profile` object.

## Command line

```
python -m darkfactory.validate <project> [--owner GuicedEE] [--snapshot f.json]
                               [--profile dark-factory|generic] [--include-closed] [--json]
```

- Without `--snapshot` it imports `darkfactory.board.fetch_snapshot(owner, project)` lazily and reads the live board, read-only. If that module is not available it stops with a clear message and exit code 2. `--snapshot FILE` reads a recorded snapshot JSON and needs no project number.
- Exit code 0: no errors (warnings may be printed). 1: at least one error. 2: the board could not be loaded.
- `--json` prints `{owner, project, profile, include_closed, ok, errors, warnings, findings: [{item, rule, severity, message}]}`.
- `--include-closed` also checks Done, No Action, closed and archived items, which are skipped by default.

Example:

```
$ python -m darkfactory.validate 13 --snapshot tests/fixtures/validate/weekend-date.json
Board GuicedEE/13: profile dark-factory, 2 item(s) checked of 2 (open, active only)
ERROR GuicedEE/DarkFactory#101 [forecast-nonworkday] Forecast start 2026-12-12 is not a South African working day (a Saturday)
ERROR GuicedEE/DarkFactory#101 [forecast-nonworkday] Forecast finish 2026-12-12 is not a South African working day (a Saturday)
By rule: forecast-nonworkday x2
FAIL: 2 error(s), 0 warning(s); 1 item(s) with errors
```

## What is checked

An item is checked when it is open, not archived and its Status is not Done or No Action. Every other item is skipped unless `--include-closed` is given.

| Rule id | Severity | Fails when |
| --- | --- | --- |
| `label-project` | error | the item lacks the profile's project label (`dark-factory`) |
| `label-category` | error | the item does not carry exactly one `factory-*` category label (`factory-paused`, the pause switch of the board, is not a category and is not counted) |
| `label-kind` | error / warn | no `kind:` label (error); more than one (warn) |
| `status-missing`, `status-unknown` | error | no Status, or one that is not Backlog, Ready, In Progress, Blocked, In Review, Done or No Action |
| `workstream-missing`, `priority-missing` | error | the board field is empty |
| `estimate-missing`, `estimate-invalid` | error | no Estimate (days), or it is not positive |
| `repository-missing` | error | the item has no `owner/repo` and issue number |
| `forecast-start-missing`, `forecast-finish-missing` | error | the forecast date is empty |
| `forecast-start-invalid`, `forecast-finish-invalid` | error | the value is not an ISO date |
| `forecast-nonworkday` | error | a forecast date is a Saturday, Sunday or South African public holiday |
| `forecast-too-short` | error | forecast finish is earlier than start plus `ceil(estimate) - 1` working days (a finish before the start is the same failure). A later finish is allowed |
| `forecast-before-blocker` | error | forecast start is not strictly after the forecast finish of a native blocker that is on the board and has one |
| `acceptance-checkboxes` | error | the body has no `- [ ]` or `- [x]` checkbox line |
| `blockers-mismatch` | error | the issue links listed under a **Prerequisites** heading differ from the native blocked-by links, in either direction. Skipped when the body has no Prerequisites heading. "None. ..." means an empty set |
| `status-blocked-unblocked` | warn | Status is Blocked but no native blocker is open (none, or all known blockers are closed) |
| `status-ready-blocked` | warn | Status is Ready while a native blocker is open |
| `snapshot-incomplete` | error | the snapshot says it is incomplete |

Notes:

- **Native links decide.** The body is compared to the native blockers, never the other way round. Prerequisite links are read as issue or pull request URLs, `owner/repo#n` and bare `#n` (same repository). The text of a markdown link such as `[BOM #10](url)` is ignored.
- **Blocker state.** A blocker is open when its state is not `CLOSED`. The state comes from `Item.blocker_states` (filled by `darkfactory.board.fetch_snapshot` for every blocker, including those off the board), else from the blocker's own item on the board. A blocker whose state is unknown proves nothing for the two status warnings. A blocker that is not on the board has no forecast, so `forecast-before-blocker` cannot compare with it.
- **Estimates** may be fractional and are rounded up to whole working days, with a minimum of one.
- **Closed blockers** with a forecast finish are still compared with `forecast-before-blocker`.

## Profiles

| Profile | Dropped or changed rules |
| --- | --- |
| `dark-factory` (default) | None. Requires the `dark-factory` label and exactly one `factory-*` label. Reads the **Prerequisites** heading. |
| `generic` | Drops `label-project` and `label-category`, for older boards that used their own labels (boards 7 and 10). `label-kind` stays. Also reads a **Dependencies** heading, which those boards used for the same section. |

## South African working days

[`darkfactory/workdays.py`](../darkfactory/workdays.py) computes public holidays for any year from the Public Holidays Act (Act 36 of 1994): the ten fixed-date holidays, Good Friday and Family Day from the Gregorian Easter computus, and the Monday after any holiday that falls on a Sunday (a Saturday holiday has no substitute). The result matches the official list at <https://www.gov.za/about-sa/public-holidays> for 2026 and 2027 (`tests/test_workdays.py`). 16 December (Day of Reconciliation) is a holiday, as boards 7 and 10 assumed.

Functions: `public_holidays(year)`, `is_holiday`, `is_workday`, `non_workday_reason`, `next_workday`, `add_workdays(start, n)` and `workdays_between(start, end)`.

Limitations:

- Holidays proclaimed for one occasion cannot be derived. `PROCLAIMED` lists the well known ones since 2019 (election days in 2019, 2021 and 2024, the 2022 day of mourning and 27 December 2022). It is not exhaustive and a future proclamation needs an entry.
- The gov.za page lists no observed Monday for Sunday 26 December 2027. The Act and this module make Monday 27 December 2027 a holiday.

## Tests and fixtures

```
python -m unittest discover -s tests -t .
```

Fixtures live in `tests/fixtures/validate/`: `valid.json` passes; `missing-label.json`, `missing-estimate.json`, `weekend-date.json` (Saturday 12 December 2026), `holiday-date.json` (16 December 2026), `blocker-order.json` and `incomplete.json` each fail on exactly one rule; `board13-2026-12-10.json` is a recording of board 13 that must pass with zero errors.
