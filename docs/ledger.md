# Run ledger

`darkfactory.ledger` turns the event stream of one orchestrated run into a Markdown ledger and a one-line summary. It answers three questions: what ran, what it cost, and how often a human had to step in. The count of human interventions is the headline number.

It is a **consumer** of the orchestrator's events (`--events FILE`, JSON lines, see [orchestrate.md](orchestrate.md)). It does not import or change the orchestrator or the executor, so event types that other modules add later cannot break it. Python 3.11+, standard library only, no network, no `git`, no `gh`.

## Usage

```text
python -m darkfactory.orchestrate 13 --events run-13.jsonl ...        # the run writes the events
python -m darkfactory.ledger intervene "<reason>" --events run-13.jsonl [--kind routine|protected-action] [--issue owner/repo#n]
python -m darkfactory.ledger build --events run-13.jsonl [--out PATH] [--project N] [--print-only] [--strict]
```

`build` writes the ledger (default `docs/runs/<UTC date of the first run_start>-<project>.md`, relative to the current directory, parent folders created) and prints one summary line on stdout. `--print-only` writes no file and prints the summary line, a blank line and the ledger. `--project` overrides the project number found in the events. Exit code `0` on success; `1` only with `--strict` when the file has malformed lines or warnings; `2` when the events file cannot be read, holds no events, or the ledger cannot be written.

**The ledger is never committed or pushed by this tool.** The CLI has no git code. Whether the file is added to the repository, in which commit and when, is the operator's (or the orchestrating session's) decision, made after reading it.

One events file is one ledger. The orchestrator appends, so a file that holds several runs is read as several *run segments* (each `run_start` opens one): counts add up, wall-clock time is the sum of the segments, and the gaps between them are not counted. Use a new file per run when you want a ledger per run.

## The summary line

```text
interventions: 1 routine / 1 protected | run 13: 5 issues (3 In Review, 1 Blocked, 1 held) | 5 subagents | 32m 54s | cost $4.7106 partial | 1 repair attempt
```

Intervention count first, then the project, issues with their outcomes, subagents started, wall-clock time and cost. `cost unavailable` when no attempt reported one, `partial` when only some did. `N repair attempts` and `N malformed lines` appear only when non-zero. Plain ASCII, one line.

## What the ledger records, and where each figure comes from

| Field | Source in the event stream | When the stream does not carry it |
| --- | --- | --- |
| Issues attempted | distinct `issue` of `dispatch` events | - |
| Subagents started | number of `dispatch` events (one per attempt) | - |
| Attempts | `dispatch` events per issue, plus repair attempts | - |
| Repair attempts | `repair_attempt` events with an `issue`, one per finished attempt as emitted by `darkfactory/repair.py` (constant `REPAIR_ATTEMPT_EVENTS`; `repair_start` and `repair_escalated` are preserved, not counted, so an attempt is never counted twice); every `repair*` event is also preserved verbatim | `0 (no repair events in the stream)` |
| Elapsed time per issue | sum of `elapsed_s` of its `executor_finished` events (measured by the executor), else of `issue_finished` | `unavailable` |
| Elapsed time in total | wall clock between the first and last event of each run segment, plus the sum of subagent time | `unavailable` |
| Token usage | `details.usage` of `executor_finished` (`input_tokens`, `output_tokens`, `cache_*`), recorded by the Claude executor (DarkFactory#8) and, from the `codex exec --json` events, by the Codex executor (DarkFactory#21); input is the uncached input | `unavailable` |
| Estimated cost | `estimated_cost_usd` of `executor_finished`, `repair_attempt` and `scenario_author_done`, written only when the routing policy has prices | the row and the columns are absent |
| Cost | `details.total_cost_usd` of `executor_finished` (what `claude -p --output-format json` reports) | `unavailable` |
| Pushed commits | `commits` lists if an executor provides them, else revisions found in the `output_tail` of `executor_finished` (the final 500 characters of the subagent's report), minus the base revision | `none reported` |
| Outcome per issue | the last state event of the issue: `issue_finished` (`review` is **In Review**, `done` **Done**, `blocked` **Blocked**, `failed` **failed**), `held`, `interrupted`, or a `dispatch` that was never finished (**interrupted**) | - |
| Human interventions | see below | - |

Nothing is estimated. A figure that only some attempts report is printed with `(partial: k of n attempts report it)`. Two limits to know about today:

* A run whose CLI reported no usage (an older Codex CLI, a stream without `turn.completed`, a run that failed before the model was called) has `unavailable` tokens, never zero.
* Pushed commits are what the subagent *reported*. The ledger cannot see the remote. A report longer than 500 characters may have lost its revisions off the front: `none reported` means "none found in the report", and `git log` is the authority. Words and numbers are not mistaken for revisions: a candidate needs 7 to 40 hex digits with at least one digit and one letter.

`permission_denials` in the executor details are shown per attempt as would-be approval prompts that the unattended run refused automatically. They are signals, not interventions: no human was involved.

## Human interventions

A **human intervention** is an act by a person that the run needed, or that changed what it did, after it started. Each one is counted once and has a kind.

| Kind | Meaning |
| --- | --- |
| `routine` | The run needed help it should not need: an unblock, a restart, a fix to input or environment, a manual status change. The number to drive towards zero. |
| `protected-action` | A stop that is expected by design: release, publication, deployment, deletion, secrets, branch protection or history rewrite is the maintainer's. The run stops at Blocked and the maintainer does it. Counted separately so that expected stops do not hide routine ones. |

**Detected automatically** (always `routine`, source `detected`):

| Rule | Evidence in the events |
| --- | --- |
| `resume-interrupted` | `run_start` with `resume_interrupted: true`. The flag is the operator's statement that no earlier run is still live. One per run segment. |
| `foreign-in-progress` | `foreign_in_progress`: an issue was In Progress without a run marker, so a person or another tool changed the board and the run left it alone. One per issue per run segment. |
| `returned-to-ready` | An issue whose earlier attempt ended Blocked or failed is dispatched again. The orchestrator never promotes an issue it blocked, so a person returned it to Ready. |
| `held-resolved` | An issue held in an earlier run segment is dispatched in a later one: the operator fixed what held it (plan, labels, push mode). A hold resolved inside one run is not counted. |

**Recorded explicitly** (source `recorded`) with the command below. Use it for everything the events cannot show: a comment or status change you made on the board during the run, an approval you gave, a protected action you carried out, a credential you refreshed.

```text
python -m darkfactory.ledger intervene "Returned Services#11 to Ready after re-authenticating the claude CLI" --events run-13.jsonl --issue GuicedEE/Services#11
python -m darkfactory.ledger intervene "Published the release by hand" --events run-13.jsonl --kind protected-action --issue GuicedEE/Services#10
```

It appends one line, creating the file if needed and never rewriting earlier lines:

```json
{"event": "intervention", "ts": "2026-12-10T09:25:00Z", "project": 13, "kind": "routine", "reason": "Returned Services#11 to Ready after re-authenticating the claude CLI", "issue": "GuicedEE/Services#11", "source": "ledger-cli"}
```

Options: `--kind` (default `routine`), `--issue owner/repo#n`, `--project N`, `--at TS` (UTC, default now), `--events FILE` (required). The reason is flattened to one line and must not be empty.

**No double counting.** When a recorded intervention names the same issue as a detected `returned-to-ready` or `held-resolved` one, the detected row is shown as covered and not counted: one human act is one intervention, with the kind you chose. A recorded intervention with an unknown `kind` is counted as routine and flagged.

**Not interventions:** the orchestrator promoting a Blocked issue whose prerequisites are done; a would-be permission prompt refused automatically; the maintainer's normal review of an In Review issue and setting Done; a run that ended without `run_end` (it is reported as a warning, because a crash and an operator's Ctrl-C cannot be told apart; record it with `intervene` if it was yours).

Ambiguous cases are not guessed: an interrupted issue that is dispatched again without `--resume-interrupted` could be a human returning it to Ready or a crash between two writes, so it is not counted automatically. Record it if it was a person.

## Token usage and estimated cost

Tokens read as `in <uncached input> / out <output> / cache-read <cached input>` (and `cache-write` for Claude). Codex reports input *including* the cached part; the executor subtracts it, so the three figures mean the same for both providers. When the routing policy has [prices](routing.md#pricing-optional) the orchestrator writes `estimated_cost_usd` into the events and the ledger adds an `Estimated cost` row to **Totals** (all roles), an `Estimated cost` column to **Issues** and to **Routing**, plus a `Tokens` column to **Routing** whenever any routed run reported tokens. The cost a provider reports (`Cost`, Claude only) and the estimate are different columns and are never added together. Without prices there is no estimate and nothing changes in the layout.

## Routing

A run that used `--routing` ([routing.md](routing.md), DarkFactory#12) adds fields to the events, and the ledger shows them (additive: a stream without them renders exactly as before, with no new column or section):

* The **Issues** table gains a `Provider / model` column listing every routed run of the issue as `role provider/model (effort)`: implementer attempts (from `dispatch`), diagnoser attempts (from `repair_attempt`) and the scenario author (from `scenario_author_start`).
* A **Routing** section aggregates runs by role, provider and model: runs, implementer attempts that ended In Review, repairs that fixed the failure (`Repaired`), Blocked, failed (including rejected repairs), elapsed time and cost. Cost stays `unavailable` for a provider that does not report it (a ChatGPT login reports none), and partial figures are marked partial. Nothing is estimated.
* **Notes** list, per issue, the candidates a route skipped and why (`route`, from `skipped`) and routing holds (`route_held`). `route` and `route_held` are known event types; `scenario_author_*` and `repair_*` events stay preserved as unknown types, with the fields above read from them.

## Runner

A run driven by the reusable workflow ([actions.md](actions.md#choosing-the-runner), DarkFactory#14) records where each issue ran. The orchestrator adds four fields to the `dispatch` event and the same four attributes to the started run marker (`runner=`, `runner_labels=`, `runner_os=`, `runner_arch=`): the kind (`self-hosted` or `github-hosted`, as the runner itself reports it through `RUNNER_ENVIRONMENT`), its labels, `RUNNER_OS` and `RUNNER_ARCH`. The **Issues** table gains a `Runner` column (after `Provider / model` when both are present) with one entry per distinct place the issue's attempts ran, for example `self-hosted [self-hosted, linux, x64] Linux/X64`. It is additive: a stream with no `runner` field renders exactly as before, with no column, and in a mixed stream an attempt without the field shows `-`. Nothing is guessed from the board or the machine the ledger is built on. A local run, with no runner variables, writes none of these fields.

## Why a run ended and which generation it was

A run driven by [`darkfactory.drive`](orchestrate.md#driving-a-board) (DarkFactory#15) adds fields and two events, all additive:

* `run_start` gains `generation` (1 for a run no successor started, then 2, 3, ... along a chain of self-dispatched runs), `time_budget_s` and `failure_budget`.
* `drive_stop` (`reason`: `paused`, `failure-budget` or `time-budget`) is emitted by the orchestrator when the gate refuses a start. `drive_end` is emitted after `run_end` with `stop` (`complete`, `waiting`, `paused`, `failure-budget`, `time-budget`, `no-ready` or `refused`), `exit_code`, `generation`, `completed`, `failed`, `waiting` (the issue keys), `dispatchable`, `successor` (whether a successor run was dispatched), `successor_reason`, `pause_reason`, `elapsed_s` and `refused`. Both are known event types.
* The **Run** table's segment row gains `; generation N` and `; stopped: <stop>` when those fields are present, for example `ended; 38m 02s; passes 6; generation 2; stopped: time-budget`. A stream without them renders exactly as before (the golden files are unchanged and a test builds both). `drive_end` also fills the generation when `run_start` had none.

## Unknown events and malformed lines

* An event whose type the ledger does not know is **kept**: every one is counted in the Events table (`no (preserved below)`), attributed to its issue in the notes when it has an `issue`, and listed in full in the *Unknown event types* section with its line number. Repair events from DarkFactory#6 therefore appear whatever they are called; the ones named in `REPAIR_ATTEMPT_EVENTS` are additionally counted as repair attempts.
* A line that is not an event (invalid JSON, invalid UTF-8, JSON that is not an object, or no string `event`) is **reported**: counted in the summary line, listed with its line number and the problem under *Data quality*, and written to stderr. It is never used and never silently dropped. Blank lines are ignored. A file with no usable event at all is refused.
* An event with no readable `ts` is accepted and a warning says that it adds nothing to elapsed time.

## Determinism

The ledger is a pure function of the event lines: no clock, no environment, no ordering by hash. Issues appear in order of first mention, interventions in time order (then file order), event types sorted by name, files are written with `\n` line endings and UTF-8. The same events give a byte-identical ledger, and the tests check it.

## Sample

This is the ledger generated from `tests/fixtures/ledger/session.jsonl` with `python -m darkfactory.ledger build --events tests/fixtures/ledger/session.jsonl --out tests/fixtures/ledger/session.expected.md`. That event file is **hand-built** (two run segments, a failed attempt returned to Ready, a protected stop, a repair event, an event type the ledger does not know) and its two interventions were added with the `intervene` command. A test requires this sample to equal the generated file.

The ledger of the recorded rehearsal (`tests/fixtures/ledger/rehearsal.jsonl`, written by `python -m darkfactory.orchestrate 99 --snapshot tests/fixtures/orchestrate/five-issues.json --executor fake --plan tests/fixtures/orchestrate/plan.json --events ...`) is in `tests/fixtures/ledger/rehearsal.expected.md`. Its summary line is `interventions: 0 routine / 0 protected | run 99: 5 issues (5 In Review) | 5 subagents | 0s | cost unavailable`. The fake executor takes no time, costs nothing and pushes nothing, so every such field says so and none is invented.

`````markdown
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
`````

## Tests

```text
python -m unittest discover -s tests -t .
```

`tests/test_ledger.py` runs on recorded and hand-built event files only (no network, no GitHub, no `claude`). It builds the ledger from the orchestrator's own rehearsal events, checks the golden files byte for byte, the interventions (detected, recorded, covered, by kind), `unavailable` and partial figures, commit extraction, unknown event types, malformed lines, determinism and the CLI. No real subagent was run for this issue: the local `claude` CLI is not logged in, so token and cost figures from a real `claude -p` run are covered by the documented field names and a hand-built fixture, not by a live run.
