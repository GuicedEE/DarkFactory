# Run ledger: project 13

`interventions: 1 routine / 1 protected | run 13: 5 issues (3 In Review, 1 Blocked, 1 held) | 5 subagents | 32m 54s | cost $4.7106 partial | 1 repair attempt`

## Headline

**Human interventions: 2** (1 routine, 1 protected-action). Routine interventions are the ones to drive towards zero; protected-action stops (release, publication, deployment, deletion, secrets, branch protection, history rewrite) are expected and are counted apart.

## Run

| Item | Value |
| --- | --- |
| Run segments | 2 |
| First event | 2026-12-10T08:00:00Z |
| Wall-clock time (first to last event of each segment) | 32m 54s |
| Passes | 2 |
| Segment 1 | ended; 21m 47s; passes 1 |
| Segment 2 | ended; 11m 07s; passes 1 |

## Totals

| Measure | Value |
| --- | --- |
| Issues in the ledger | 5 |
| Issues attempted (a subagent was started) | 4 |
| Outcomes | 3 In Review, 1 Blocked, 1 held |
| Subagents started | 5 |
| Repair attempts | 1 |
| Attempts in total (subagents plus repairs) | 6 |
| Subagent time (sum, executor-measured) | 38m 03s |
| Token usage | in 320100 / out 48100 / cache-read 1567000 (partial: 4 of 5 attempts report it) |
| Cost | $4.7106 (partial: 4 of 5 attempts report it) |
| Pushed commits reported | 4 |

## Issues

| Issue | Outcome | Subagents | Repairs | Elapsed | Tokens | Cost | Commits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| GuicedEE/DarkFactory#4 | held | 0 | 0 | unavailable | unavailable | unavailable | none reported |
| GuicedEE/DarkFactory#2 | In Review | 1 | 1 | 13m 25s | in 120300 / out 19800 / cache-read 655000 | $1.8432 | `3f9c2ab0d1`, `9e8d7c6` |
| GuicedEE/DarkFactory#3 | In Review | 1 | 0 | 8m 34s | in 88500 / out 12900 / cache-read 402000 | $1.2044 | `7c4e91a` |
| GuicedEE/Services#10 | Blocked | 1 | 0 | 5m 03s | in 41200 / out 6100 / cache-read 210000 | $0.6120 | none reported |
| GuicedEE/Services#11 | In Review | 2 | 0 | 11m 00s | in 70100 / out 9300 / cache-read 300000 (partial: 1 of 2 attempts report it) | $1.0510 (partial: 1 of 2 attempts report it) | `b0c1d2e3f4a5` |

Notes

- GuicedEE/DarkFactory#4 held: allowed paths are not declared
- GuicedEE/DarkFactory#2 attempt 1: 1 permission denial (a would-be approval prompt, refused automatically); verifier: VerifyResult(ok=True)
- GuicedEE/DarkFactory#2: 1 `budget_warning` event (preserved under Unknown event types)
- GuicedEE/DarkFactory#2: 1 `repair_attempt` event (counted as repair attempt)
- GuicedEE/Services#11 attempt 1: detail: exited 1 without reporting; exit code 1

## Human interventions

| # | When | Kind | Source | Issue | Reason |
| --- | --- | --- | --- | --- | --- |
| 1 | 2026-12-10T09:20:00Z | protected-action | recorded | GuicedEE/Services#10 | Published the Services release by hand after reviewing the Blocked comment |
| 2 | 2026-12-10T09:25:00Z | routine | recorded | GuicedEE/Services#11 | Returned Services#11 to Ready after re-authenticating the claude CLI |

Detected but not counted again, because an intervention was recorded for the same issue:

- GuicedEE/Services#11: an earlier attempt ended failed and the issue was dispatched again, so the maintainer returned it to Ready (covered by the record on line 29)

## Events

| Event | Count | Known |
| --- | --- | --- |
| dispatch | 5 | yes |
| executor_finished | 5 | yes |
| held | 1 | yes |
| intervention | 2 | yes |
| issue_finished | 5 | yes |
| pass_end | 2 | yes |
| pass_start | 2 | yes |
| run_end | 2 | yes |
| run_start | 2 | yes |
| validated | 1 | yes |
| verified | 1 | yes |
| budget_warning | 1 | no (preserved below) |
| repair_attempt | 1 | no (preserved below) |

### Unknown event types

Every event of a type this ledger does not know, in file order: the line number of the events file, then the event as JSON with sorted keys (nothing is dropped).

```json
14: {"attempt": 1, "event": "repair_attempt", "issue": "GuicedEE/DarkFactory#2", "pass": 1, "project": 13, "reason": "verify row 2 failed", "ts": "2026-12-10T08:15:00Z"}
19: {"cap_usd": 5.0, "event": "budget_warning", "issue": "GuicedEE/DarkFactory#2", "pass": 1, "project": 13, "spent_usd": 1.84, "ts": "2026-12-10T08:21:45Z"}
```

## Data quality

No malformed lines.

No warnings.
