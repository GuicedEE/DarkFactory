# Orchestrator

`darkfactory.orchestrate` works the ready queue of a GitHub Projects v2 board with one headless subagent per issue. It runs on the operator's machine. There is no service, no lease and no credential store: the state is the board's Status field plus one comment marker per run. Python 3.11+, standard library only; live use needs the `gh` CLI and the CLI selected by the routing policy.

It implements the [delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md): it starts Ready issues, never sets Done, never closes an issue, and never opens a pull request or pushes. Pushing is the subagent's job under its brief. The `Executor` interface (`preflight`, `run`) has no way to open a pull request, and the orchestrator's only git call is the read-only `git ls-remote --symref <url> HEAD`. With bounded repair ([repair.md](repair.md)) it also reads the remote with a throw-away `git clone` (for the repair guard and for `--check`); it still never pushes, reverts or force-pushes.

## Enrolling an existing worker

Check the [operator guide](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-OPERATOR.md#existing-metatron-board-worker) for the writer assigned to a board before starting a driver. Moving an issue to Ready only makes it eligible. It does not register the project with a worker. Extend the current supervisor when it owns the queue. Never enable a second writer for the same project.

On Metatron, select an enrolled board with the [watch commands](https://github.com/GuicedEE/DarkFactoryController/blob/master/README.md#watch-projects-on-metatron). Each worker checks only selected projects against the open project list before polling their items. Unwatching persists across restarts. Reopening a still-selected board enables pickup again.

For [GuicedEE Project 18](https://github.com/orgs/GuicedEE/projects/18), the Metatron board worker calls the installed engine with `--max-slices 1 --max-parallel 4 --strict-done` on each eligible poll. Its plan separates coverage and findings with overlapping test paths to serialize changes in each repository. All other issues must finish before CDI coverage, then CDI findings. Keep native dependencies intact. In Review alone cannot release the next issue.

Validate the live board, inspect the dry-run candidates, then verify real scenario author markers and implementation starts in the worker event log and issue comments. Scenario authoring can leave Status at Ready. Check the remote default-branch SHA, CI and SonarCloud result before accepting a delivery. A rejected push leaves work Blocked. Do not open a PR.

### Reconciling executor delivery

Set `controller_reports` to true in the plan defaults for Codex workers that receive their issue text from the controller and cannot update GitHub. The agent reports its issue key, status, checks and gaps. The executor delivers the changes. If the open issue remains In Progress, the orchestrator can post the report and move it to In Review only for an explicit matching review handoff and a successful verified push on the expected branch and base. Missing, conflicting, failed and no-change reports do not qualify. In Review is not acceptance. Check CI and any external gates separately.

## Usage

```text
python -m darkfactory.orchestrate <project> [--owner GuicedEE] [--plan plan.json]
        [--max-parallel 4] [--max-slices N] [--resume-interrupted] [--strict-done]
        [--dry-run] [--show-briefs] [--verify] [--repair-attempts N] [--check COMMAND] [--json] [--events FILE] [--profile dark-factory|generic]
        [--no-scenario-author] [--scenario-author-attempts N]
        [--routing FILE] [--codex CMD]
        [--executor claude|command|fake] [--claude CMD] [--model M] [--max-budget-usd 5]
        [--timeout-minutes 90] [--tools git,gh,python] [--allow-rule RULE] [--keep-clones]
        [--log-dir DIR] [--snapshot FILE] [--command ARGV...]
```

Exit code: `0` everything dispatched ended In Review (or nothing was dispatchable and nothing is stuck), `1` the run completed but something needs the maintainer (an issue ended Blocked or failed, an interrupted issue was reported, an issue was held), `2` refused (invalid or incomplete board, unreadable board, executor preflight failed, bad arguments), `130` interrupted by the operator.

`--snapshot FILE` rehearses on a recorded snapshot with an in-memory board and requires `--executor fake`. Nothing is written to GitHub. The fixture board runs like this:

```text
python -m darkfactory.orchestrate 99 --snapshot tests/fixtures/orchestrate/five-issues.json --executor fake --plan tests/fixtures/orchestrate/plan.json
```

## One pass (a "slice")

1. Fetch a fresh snapshot (`darkfactory.board.fetch_snapshot`, which fails closed) and call `darkfactory.validate.ensure_valid` on it. A board with errors, or a snapshot that is incomplete, is **refused**: no subagent starts, nothing is written to the board, exit code 2. This is repeated on every pass, so a board that turns invalid mid-run stops further dispatch (what already finished stays finished).
2. Resolve the slices with `darkfactory.queue.build_queue`. For scheduling, an issue at **In Review** counts as satisfied: its work is on the default branch, and waiting for the maintainer to set Done would stop a five-issue chain after one slice. `--strict-done` restores the strict reading (dependants wait for Done or a closed issue).
3. **Promote**: an issue that is Blocked, has native blockers that are all satisfied now, and has never carried a run marker is set to Ready, with a comment. Backlog is never promoted. An issue Blocked by a run (a protected action or a failure) carries a marker and is never promoted by the tool; the maintainer returns it to Ready. An issue Blocked with no native blockers is not promoted.
4. **Select** from the first slice: Ready issues with no unfinished blocker. At most `--max-parallel` run together. Two issues of one repository run together only when both declare allowed paths and the paths are disjoint (a shared file is not disjoint). An issue of the same repository that is already In Progress counts the same way. Deferred issues run in a later pass. Issues in different repositories run together.
5. **Scenario author** (DarkFactory#7, [below](#the-scenario-author)): a selected issue that has neither a scenario nor a recorded skip first gets a scenario-author run, before any implementer exists. Issues that already have one skip this step.
6. **Brief**: resolve the base revision with `git ls-remote --symref` (after the author step, so the base includes the scenario commit) and render the brief from `docs/templates/dark-factory-subagent-brief.md` (every field below). An issue whose brief cannot be completed is **held**: it is reported with the reason, left Ready, and nothing is written to the board for it.
7. **Start**: post the run marker, then set In Progress. The marker comes first so that a crash between the two leaves a Ready issue with a started marker, which is safe to dispatch again as the next attempt.
8. **Run** each brief through the executor, in parallel threads. When one finishes, read the board again and decide from its Status:

   | Board status after the run | Outcome | Action |
   | --- | --- | --- |
   | In Review (then the verifier hook, if given) | `review` | success; dependants become dispatchable |
   | Done | `done` | success (the maintainer was faster) |
   | Blocked | `blocked` | stop for this issue; its dependants are never dispatched |
   | anything else (the run crashed, timed out, exited non-zero or exited 0 without reporting) | `failed` | the orchestrator posts a Blocked comment (Attempted, Stopped by, Needed) and sets Blocked; dependants are not dispatched |

   The board decides, not the exit code: a run that set In Review and then exited 3 is a `review` with the exit code in the detail. A finished marker with the outcome is posted every time.
9. After each issue finishes the board is refetched and revalidated and newly unblocked issues are promoted, so the next pass sees them. The loop ends when a pass dispatches nothing, or after `--max-slices` passes. The final report says why every unfinished issue was not dispatched.

## Driving a board

`python -m darkfactory.drive` ([DarkFactory#15](https://github.com/GuicedEE/DarkFactory/issues/15)) wraps the orchestrator so it keeps working until the board is complete or the maintainer says otherwise. It takes every option of `darkfactory.orchestrate` and adds the ones below. The orchestrator is unchanged in behaviour; it gained a `gate` it asks **before every start** (and before a scenario-author run), and `orchestrate.build` and `build_parser` so the drive builds it the same way. Everything else already existed: after each issue finishes the board is re-read and revalidated (`ensure_valid`), the Blocked issues whose native blockers are satisfied are promoted (an issue In Review counts as satisfied) and the next slice starts, within one run. An issue that is truly Blocked (a run marker: a decision, a protected action, a missing secret, a failure) is never retried or promoted by the tool; the run goes on with the others.

```text
python -m darkfactory.drive <project> [orchestrate options] [--time-budget-minutes M] [--failure-budget N]
        [--generation G] [--max-generation G] [--tracking-issue N] [--repository OWNER/REPO]
python -m darkfactory.drive dispatch        # the successor run, from the DF_* environment (docs/actions.md)
```

Each default also comes from an environment variable: `DF_TIME_BUDGET_MINUTES` (0 or unset: 320, kept 5 minutes inside `DF_JOB_TIMEOUT_MINUTES` when that is set), `DF_FAILURE_BUDGET` (3), `DF_GENERATION` (1), `DF_MAX_GENERATION` (20), `DF_TRACKING_ISSUE`, `DF_REPOSITORY`, `DF_PAUSED_VAR` (the value of `DARK_FACTORY_PAUSED` at the start of the job), `DF_RUN_ID` and `DF_RUN_URL`. `--max-slices 0` means unlimited. It rehearses like the orchestrator: `python -m darkfactory.drive 99 --snapshot tests/fixtures/orchestrate/five-issues.json --executor fake --plan tests/fixtures/orchestrate/plan.json`.

**Stop conditions.** The run ends with exactly one, returned as a structured result (`DriveResult`, printed with `--json` under `drive`), an exit code, and the status comment:

| Stop | Exit | When |
| --- | --- | --- |
| `complete` | 0 | No unfinished issue is left: all are In Review, Done, closed or parked. |
| `waiting` | 10 | Every unfinished issue waits on the maintainer: Blocked after a run (protected action, decision, missing secret, failure), Blocked with no native blocker, held by an open off-board blocker, or waiting on one of those. Listed with the reason. |
| `paused` | 11 | The pause switch is on (below). The issue in flight finished. |
| `failure-budget` | 12 | `--failure-budget` issues ended `failed` in this run (default 3; 0 turns it off). An issue the subagent itself left Blocked is not a failure. |
| `time-budget` | 13 | `--time-budget-minutes` have passed. The issue in flight finished. |
| `no-ready` | 14 | Nothing is dispatchable and the board is neither complete nor waiting (held issues, interrupted runs, Backlog, or the `--max-slices` cap with Ready work left). |
| refused | 2 | The board is invalid, incomplete or unreadable, preflight failed, or the arguments are bad. `130`: interrupted. |

Order of precedence when the gate stops the run: `paused`, then `failure-budget`, then `time-budget`; a board with nothing left is `complete` whatever the gate said. The orchestrator's own exit codes (0, 1, 2, 130) are unchanged for `darkfactory.orchestrate`.

**Pause.** The pause check is an injectable function, `make_pause_check(ops, repository, tracking_issue, paused_at_start=...)`, returning why the board is paused or `None`. It reads the repository variable `DARK_FACTORY_PAUSED` (`true`, any case) and the label `factory-paused` on the tracking issue through `Ops.repo_variable` and `Ops.issue_labels` (both `GhOps` and `MemoryOps` implement them), before every start. No new start after it says paused; what is in flight finishes; resume is removing the switch, and the next run continues because the state is the board and the run markers. An unreadable label holds the starts; an unreadable variable falls back to its value at the start of the job. `docs/actions.md#keeping-the-board-moving` has the details and limits.

**Successor.** `decide_successor` says whether to dispatch a fresh run: only after `time-budget`, or `no-ready` with dispatchable work left; only when this run completed at least one issue; only below `--max-generation`; never when paused now, in a dry run, or after `complete`, `waiting`, `paused` or `failure-budget`. The workflow's `successor` job performs the `gh workflow run`.

**Status comment.** `post_status` writes one comment per run id on the tracking issue through `Ops.upsert_comment` (the first line is its marker, so a re-run updates it) and the same text to the step summary; a run that completed nothing and ends in the same state as the newest status comment posts nothing. See [actions.md](actions.md#the-board-status-comment). Events: `run_start` gains `generation`; `drive_stop` and `drive_end` are new ([ledger.md](ledger.md#why-a-run-ended-and-which-generation-it-was)).

## The scenario author

[DARK-FACTORY-SCENARIOS.md](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-SCENARIOS.md) separates the party that checks the work from the party that does it. The brief contract starts an implementer only when the issue has a scenario or a skip, so without this step an issue with neither would be held for want of one. By default the orchestrator now produces it. `--no-scenario-author` (library: `scenario_author=False`) restores the earlier behaviour: such an issue is held with "no scenario" and nothing runs.

**When it runs.** For each issue selected in a pass that has no scenario and no skip: no plan `scenario`, and no `Scenario: factory/scenarios/...` or `Scenario: skipped...` comment. The issue must otherwise have a complete brief (allowed paths, push mode and check date, AGENTS.md, skills). An issue that already has a scenario or a recorded skip gets no extra run and no extra event.

**What runs.** One subagent through the same `Executor`, with a brief built in `darkfactory/scenario.py` from the scenario template and the brief contract. It carries the issue (read via `gh issue view`), the owning repository at its base revision, the push mode (and the issue authorisation for PR-required repositories), the scenario form, the skip form with the two skip rules, and the delivery rules for the author: write `factory/scenarios/<issue-repo>-<number>/scenario.md` (and fixtures only where needed), run it once against the base revision and record the observed result in it, commit with `Scenario for <issue-repo>#<number>`, `git pull --rebase` and `git push origin HEAD:<branch>` (no force, no pull request), verify the commit on `origin/<branch>`, then comment `Scenario: factory/scenarios/<issue-repo>-<number>/ at <sha> (base <base-sha>)`. (On Codex the executor does the commit and push, and the orchestrator posts that comment: see [Delivery by the executor](#delivery-by-the-executor-codex-darkfactory19).) For a documentation-only or evidence-only issue it instead pushes nothing and records the skip comment (rule and reason). It does not change the board status. Its allowed paths are the scenario directory and the plan's `scenario_test_paths` (test files that must live in the build's test tree), nothing else. The request is marked `env = {DARKFACTORY_ROLE: scenario-author, DARKFACTORY_SCENARIO_DIR: <dir>}`; an implementer request has no `DARKFACTORY_ROLE`. Its clone is `<clone_root>/<owner>-<repo>-<n>-s<k>` and its `attempt` is `1000 + k`, so executor logs and clones never collide with the implementer's `a<attempt>`.

**Independence.** The author runs first, while the issue is still Ready and carries no run marker, so no implementer branch, commit, plan or diff exists for it to see. Its brief contains none of the implementer's allowed paths, plan `context` or workdir. An issue that already has a run marker (an earlier implementer attempt, or an interrupted run) and still has no scenario is **held** instead: an implementer may have pushed, so an independent scenario can no longer be authored automatically; record a `Scenario:` or skip comment by hand or set the plan's `scenario`.

**After the run** the board is read again (full validation) and each author run is judged from the issue and the default branch, not from the exit code:

| Observed | Result |
| --- | --- |
| A `Scenario:` comment naming this issue's directory and a commit (`at <sha>`), and the default branch has moved since the author's base | `scenario` |
| A skip comment (`Scenario: skipped.`) with `Rule: documentation-only` or `evidence-only` and a `Reason:` | `skip` |
| Neither; a scenario comment for another directory or without a commit; a scenario comment but nothing pushed (the default branch is still at the author's base); a skip without a valid rule or reason; the status no longer Ready; the run crashed, timed out or raised | `failed` |

On `scenario` or `skip` the issue is considered afresh: the implementer's brief carries the scenario location, `factory/scenarios/**` (and the plan's `scenario_test_paths`) are read-only for it, its base revision is the new tip and so includes the scenario commit. On `failed` the issue is **held** with the reason, stays Ready, the orchestrator posts a "Scenario author stopped" comment and a `finished ... outcome=failed` marker, and no implementer starts. It is not run again in the same orchestrator run. A later run tries again, up to `--scenario-author-attempts N` author runs per issue (default 2, counted from the markers); after that the issue is held without a run until the maintainer records a scenario or skip or raises the limit.

**Allowed paths.** An issue whose plan `allowed_paths` overlap its scenario directory (for example `**` or `factory/**`) is held: the implementer must be unable to write the scenario, and an allow rule broad enough to include it is refused rather than overridden by a deny rule. A `Scenario:` or skip comment found on the issue is also checked for form (this issue's directory and a commit; a skip's rule and reason): a malformed one is reported as a hold reason instead of being trusted.

**Push authority.** The author pushes under the same guardrails as an implementer, so the existing checks decide whether it may run at all: a PR-required repository without the issue-level authorisation in the plan, an archived or unverified repository, or a missing check date holds the issue before any author run, with nothing written to the board.

Markers (distinct from the run markers, which they never affect):

```text
<!-- dark-factory:scenario-author issue=owner/repo#n attempt=k state=started -->
<!-- dark-factory:scenario-author issue=owner/repo#n attempt=k state=finished outcome=scenario|skip|failed -->
```

Limits, stated plainly: the orchestrator reads the default branch with `git ls-remote` only, so it can tell that something was pushed but not what; it does not open the scenario or check that it covers the acceptance items (the verifier, [DarkFactory#5](https://github.com/GuicedEE/DarkFactory/issues/5), runs it at the pushed commit). A `Scenario:` comment that names a commit that was never pushed is caught in the run that produced it (the branch did not move) but is not caught if it is found on a later invocation. These tests drive a fake executor; the `claude` CLI on the development machine was not authenticated, so no real author subagent has been run.

## State on the board

Two comment markers per attempt, posted by the orchestrator:

```text
<!-- dark-factory:run issue=owner/repo#n attempt=k state=started -->
<!-- dark-factory:run issue=owner/repo#n attempt=k state=finished outcome=review|blocked|failed -->
```

| Board state | Meaning to the orchestrator |
| --- | --- |
| Done or closed | Finished. Never dispatched. |
| In Review | Finished for scheduling. Never dispatched. |
| In Progress, latest marker `started` | **Interrupted**: a run that never reported an end and has no live run in this process. Reported, **not started again**. With `--resume-interrupted` it is dispatched as attempt k+1 with a note in the brief to read the issue comments and `git log` and not repeat pushed work. |
| In Progress, no marker | Started by something else (a person or another tool). Left alone, even with `--resume-interrupted`. |
| Ready, latest marker `started` | A crash between the marker and In Progress, or the maintainer returned an interrupted issue to Ready. Dispatched as attempt k+1. |
| Blocked with a marker | Stopped by a run. Not promoted, not dispatched. The maintainer returns it to Ready. |

Limits, stated plainly: with no lease there is no way to tell a live run on another machine from a dead one. One operator runs one orchestrator per board at a time, and `--resume-interrupted` is the operator's statement that nothing is still running. The marker proves that an attempt began, not what it changed; the subagent's own evidence comment and the repository history say that.

## The plan file

The board cannot carry everything the brief contract requires, so the operator supplies it in a JSON plan (`--plan`). A field is looked up on the issue, then its repository, then `defaults`.

```json
{"clone_root": "C:/work/clones", "co_author": "Claude <noreply@anthropic.com>", "maintainer_checkout": "C:/Java/DevSuite",
 "defaults": {"agents_md": "AGENTS.md", "skills": "none"},
 "repos": {"GuicedEE/DarkFactory": {"push_mode": "Direct push", "push_checked": "2026-12-10"},
           "GuicedEE/BOM": {"push_mode": "PR required (operator bypass)", "push_checked": "2026-12-10",
                            "push_authorisation": "Direct push is authorised for this issue (comment <URL>)"}},
 "issues": {"GuicedEE/DarkFactory#4": {"allowed_paths": ["darkfactory/orchestrate.py"], "context": "Builds on #2 and #3.",
                                       "scenario": "factory/scenarios/DarkFactory-4/ at commit <sha>"}}}
```

How each required brief field is filled:

| Brief field | Source |
| --- | --- |
| Goal and issue, board | The snapshot item and the project number. |
| Context | Generated (attempt, prerequisites with their status, resume note) plus the plan's `context`. |
| Repository, branch, base revision | `git ls-remote --symref <clone_url> HEAD`. `clone_url` defaults to `https://github.com/<repo>.git`. |
| Push mode | Plan `push_mode` and `push_checked` (copy them from the guardrails table). |
| AGENTS.md, skills | Plan `agents_md` and `skills` (`none` is a valid value). |
| Allowed paths | Plan `allowed_paths`. |
| Scenario | Plan `scenario`, else the latest issue comment line `Scenario: factory/scenarios/...` or `Scenario: skipped...` (recorded by the scenario author when the issue had neither). `factory/scenarios/**` is then added to the read-only paths, with the plan's `scenario_test_paths`. |
| Concurrent briefs | The other issues of the same repository in the same batch (and In Progress ones with declared paths). |
| Isolated clone | `<clone_root>/<owner>-<repo>-<n>-a<attempt>`, created by the executor and removed by it when clean and fully pushed. |
| Delivery rules, final report | The template's text, with the push mode, branch and co-author line filled in, and one added line saying the orchestrator already set In Progress and recorded the run. The plan keys `read_first` and `delivery_rules` replace the text for offline rehearsals only. |

An issue is **held** (not started, not written to) when: allowed paths are not declared, there is no scenario or skip comment and the scenario author cannot or may not run (see above; with `--no-scenario-author`, whenever there is none), its allowed paths include the scenario directory, a scenario comment is malformed, the push mode is missing, Read-only (archived) or Unverified, PR required without the maintainer's authorisation, there is no check date, `agents_md` or `skills` is missing, or the base revision cannot be read. This follows the brief contract (an incomplete brief is not dispatched) without writing Blocked on an issue whose only problem is operator input.

## Hooks

* **Verifier** (DarkFactory#5): `Orchestrator(..., verifier=callable)` or `orchestrate.main(..., verifier=callable)`. It is called once per issue that is In Review after the run, with a `VerifyContext` (`key`, `repo`, `number`, `attempt`, `base_sha`, `default_branch`, `result`, `ops`). The board is read again afterwards, so a verifier that sets Blocked stops the issue and its dependants. A verifier that raises sets Blocked with a comment, and one that sends the issue back to In Progress (what `darkfactory.verify` does on a failed row) ends as `failed`: the orchestrator sets Blocked, because an unattended run has nobody to rework it. `darkfactory.verify` is not imported by the orchestrator unless `--verify` is given. `--verify` (or `orchestrate.make_verifier(work_dir, timeout)`) adapts `verify_issue` from DarkFactory#5: it verifies the tip of the default branch, read with `git ls-remote` when the run ended, in a separate clone.
* **Repair** (DarkFactory#6, [repair.md](repair.md)): `--repair-attempts N` (default 2 on the command line, 0 disables, library default 0) and `--check COMMAND`. When the verifier returns a failing receipt (`fail`, with the issue sent back to In Progress), or the `--check` command fails in a clone of the tip of the default branch, a diagnosing subagent makes up to N recorded repair attempts through the same executor, the gates run again after each, and after the last failure (or at once for a rejected attempt: a removed or skipped test, a weakened assertion, an edited scenario) the issue is set Blocked with a decision-required comment. A repaired issue ends `review`. With `--repair-attempts 0` a failing verifier is Blocked as described above. The comment markers are `dark-factory:repair` and `dark-factory:repair-escalated`; the budget is derived from them, so a re-run never exceeds the limit.
* **Events** (DarkFactory#1): `on_event(dict)` receives `run_start`, `validated`, `pass_start`, `promote`, `dispatch`, `held`, `deferred`, `interrupted`, `foreign_in_progress`, `executor_finished`, `verified`, `verify_error`, `issue_finished`, `pass_end`, `refused` and `run_end`, each with `ts`, `project` and `pass`. Bounded repair adds `check`, `repair_start`, `repair_attempt` and `repair_escalated` (fields in [repair.md](repair.md#events)). With `--routing`, `route` and `route_held` are added and routed runs carry `provider`, `model`, `effort` and `rule` (see [Routing](#routing)). The scenario author adds two, only for an issue that needed one: `scenario_author_start` (`issue`, `attempt`, `base_sha`, `branch`, `scenario_dir`, `allowed_paths`, `workdir`) and `scenario_author_done` (`issue`, `attempt`, `outcome` = `scenario|skip|failed`, `reason`, `ok`, `exit_code`, `timed_out`, `error`, `elapsed_s`, `base_sha`, `head_sha` = the default-branch tip after the run, `scenario_sha`, `skip_rule`, `details`, `clone_kept`, `output_tail`). A failed author run is also reported with the existing `held` event. None of the earlier events changed. The ledger ([ledger.md](ledger.md)) does not count author runs as implementer runs and preserves the two new events as unknown event types. `--events FILE` appends them as JSON lines. A callback that raises is reported once and then ignored; it never stops the run.

## Routing

`--routing FILE` (library: `Orchestrator(..., router=Router)`) routes every run to a provider, model, effort, budget and permission profile from the policy in [routing.md](routing.md) (DarkFactory#12). Without it nothing here applies: no route is computed, no marker attribute or event field is added, and `--executor` decides as before.

* **Roles.** The scenario author, the implementer and each repair attempt's diagnoser are routed separately, each at its own moment: the author before it starts, the implementer after the author phase (so the independence rule reads what the author actually used), the diagnoser before every repair attempt. `Orchestrator.route_for(item, "verifier")` routes a model-backed verifier the same way; `darkfactory.verify` is deterministic and uses no model.
* **Attempt number.** One more than the started run markers plus started repair markers on the issue, never reset. The first run is attempt 1, the first repair at least attempt 2, so an escalation rule with `attempt_min` fires on a returned issue and on a repair without any extra machinery.
* **Held, not failed.** When no candidate passes (disabled, no approved profile entry, CLI missing, not logged in, model not accessible, quota, independence) the issue is **held**: reported with every skip reason, left Ready, no marker, no comment, no board write. Events: `route_held` (reasons per candidate) and the existing `held`. The exit code is 1, as for any held issue. A hold never downgrades the permission profile and never moves to a provider without an approved entry in the route's profile.
* **Start failures.** An executor that cannot start a run (a model the account cannot use, no login) says so in `details["unavailable"]`. The router remembers it for the rest of the run, picks the next candidate and runs it inside the same attempt; a `dark-factory:route ... fallback_from=...` comment marker records where the attempt went. If nothing is left the issue is set back to Ready with a `finished ... outcome=held` marker. A quota message from a run that had started is recorded and stops later routing to that provider; the run stays an ordinary failed run.
* **Preflight.** At the first routing decision each provider is checked once: the CLI is present and has the flags the executor needs, and for Codex `codex login status` says logged in. The `claude` login is not probed; see [routing.md](routing.md#differences-from-the-design-text-above). A policy that does not validate is refused before anything runs (exit 2, every problem listed).
* **Flags with `--routing`.** `--codex CMD` names the Codex executable (default `DARKFACTORY_CODEX`, else `PATH`; the launcher prefix is in the policy). `--freehand CMD` names the Freehand executable (default `DARKFACTORY_FREEHAND`, which the workflow's install step sets, else `PATH`). `--model` is refused, `--executor command` is refused, `--max-budget-usd`, `--timeout-minutes` and `--tools` no longer apply (each route carries its budget and profile). `--claude` and `--allow-rule` still do. With `--snapshot` every provider is assumed available, so a rehearsal shows the routes: `python -m darkfactory.orchestrate 99 --snapshot tests/fixtures/orchestrate/five-issues.json --executor fake --plan tests/fixtures/orchestrate/plan.json --routing docs/routing.example.json`.

Recorded:

```text
<!-- dark-factory:run issue=owner/repo#n attempt=k state=started role=implementer provider=codex model=gpt-6.2-sol effort=medium rule=default:implementer -->
<!-- dark-factory:route issue=owner/repo#n attempt=k role=scenario_author provider=claude model=opus effort=medium rule=default:scenario_author -->
<!-- dark-factory:route issue=owner/repo#n attempt=k role=implementer provider=claude model=sonnet ... fallback_from=codex/gpt-6.2-sol -->
```

The first goes on the started run marker (and `dark-factory:repair ... state=started` carries the same attributes for each repair attempt), the second is posted with the scenario-author started marker, the third when a start failure moved the attempt to another candidate. A run routed to Freehand adds `executor_version=<pinned release>` to the same markers and to the route events (`Marker.executor_version`; absent for Claude and Codex). A reader that does not know the attributes ignores them (`parse_markers` returns them as `Marker.role`, `provider`, `model`, `effort`, `rule`, all `None` on an older marker). The runner choice ([actions.md](actions.md#choosing-the-runner), DarkFactory#14) adds `runner`, `runner_labels`, `runner_os` and `runner_arch` to the started run marker and the `dispatch` event when the environment names a runner (`RUNNER_ENVIRONMENT`, or `DF_RUNNER_KIND` from the workflow); `parse_markers` returns them as `Marker.runner` and so on, `None` on an older marker. Events, all additive: `route` and `route_held` (fields in [routing.md](routing.md#recording)), and `provider`, `model`, `effort` and `rule` on `dispatch`, `executor_finished`, `scenario_author_start`, `repair_start` and `repair_attempt` for a routed run. The report JSON gains `routes` (issue to `provider/model`) only when routing was in force. The [ledger](ledger.md#routing) shows provider and model per issue.

### What each run reports (DarkFactory#21)

The orchestrator keeps a [`RunLog`](../darkfactory/usage.py) of every subagent run of the process: implementer, scenario author and diagnosing (repair) attempts, each with provider, model (the one the CLI reports, else the routed one), effort, attempt, runner kind, duration, tokens (input, cached input, output) and outcome. Three places show it. The **job summary** of a drive run gets a `Models, tokens and time` table with one row per run and a totals row ([actions.md](actions.md#the-job-summary)). The comments the orchestrator already posts gain one line, `**Run:** <role> <provider>/<model>, effort <e>, attempt <n>, tokens: input <n>, cached input <n>, output <n>, duration <t>[, estimated cost <c>]`: the executor-delivery comment, the run-end (`finished`) marker comment, the Blocked comment, the scenario author's finished and failure comments and each repair attempt comment; the board status comment carries the run totals. A figure the CLI did not report is `unavailable`, never 0; a total over runs of which only some reported says `(k of n runs report it)`. Cost appears only with [prices in the routing policy](routing.md#pricing-optional). Without `--routing` the provider and model are unknown and read `executor without a routing policy`.

## Executors

| Executor | Use |
| --- | --- |
| `ClaudeExecutor` (`--executor claude`, default) | A headless `claude -p` per issue in an isolated clone, with the permission rules below. |
| `CodexExecutor` (only through `--routing`) | A headless `codex exec` per run with an explicit sandbox, never the bypass flag. See [Routing](#routing) and [routing.md](routing.md#implementation-notes). |
| `FreehandExecutor` (only through `--routing`, optional) | A headless `freehand -p` per implementer run, only on an ephemeral GitHub-hosted Linux runner and only at the pinned release, with a minimal environment. Off unless the routing file selects it and the profile is approved. See [freehand.md](freehand.md) and [Delivery for a run with no GitHub access](#delivery-for-a-run-with-no-github-access-freehand-darkfactory22). |
| `RoutedExecutor` (what `--routing` installs) | Runs each request on the executor its route names, `claude`, `codex` or `freehand`, with the route's profile, model, effort and time cap. |
| `CommandExecutor` (`--executor command --command ...`) | Any command. The brief is on stdin and in `{brief_file}`; placeholders `{key} {repo} {number} {attempt} {workdir} {brief_file} {base_sha} {branch}` and `DARKFACTORY_*` environment variables are provided. |
| `FakeExecutor` | Tests and `--snapshot` rehearsals. Moves a memory board the way a subagent would: In Review, Blocked, silent failure, raise, crash. |

### Delivery by the executor (Codex, DarkFactory#19)

The Codex `workspace-write` sandbox keeps `.git` read-only: a Codex subagent can edit files, run its checks and use `gh`, but `git add`, `git commit` and `git push` fail (the scenario author of DarkFactory#8 reported `.git/index.lock: Read-only file system`). So for a Codex run the executor does the git work itself, outside the sandbox, after the subagent exits 0 (`darkfactory/delivery.py`):

1. The subagent is briefed with the executor variant of the brief (`RunRequest.executor_brief`): it must not run `git add`, `git commit`, `git pull` or `git push`, leaves its edits uncommitted, and keeps `gh` and its local test commands. The Claude brief (`RunRequest.brief`) is unchanged and a Claude subagent still commits and pushes itself.
2. `git status --porcelain -z --untracked-files=all` lists every changed, deleted, renamed and untracked file. If **any** file is outside the allowed paths, inside a read-only path (`factory/scenarios/**`, the plan's `read_only_paths` and `scenario_test_paths` for an implementer), under `.git`, `.codex` or `.agents`, or has a secret-looking name (`.env`, `*.pem`, `*.key`, `id_rsa*`, `credentials.*`, a `keys/` or `.ssh/` directory, and so on), the whole delivery is refused: nothing is staged, committed or pushed, `RunResult.ok` is false, `error` reads `delivery refused: N changed file(s) may not be committed: <file> (<why>); ...`, `details["delivery"]` carries the same with a `problems` list, and the clone is kept.
3. Otherwise exactly those files are staged and committed with the message the brief names (the issue title and `(<repo>#<n>)` for an implementer, `Scenario for <issue-repo>#<n>` for the author) and the plan's co-author line. `git pull --rebase origin <branch>` follows, then `git push origin HEAD:<branch>`, never forced. A rejected push is rebased and retried (3 tries); a rebase conflict is aborted and reported. Either way the result is `failed` (`error: delivery failed: ...`), the commit stays in the kept clone and nothing is forced.
4. The pushed commit is verified with `git ls-remote origin refs/heads/<branch>`. The result then carries `details["delivery"] = {status: pushed, head_sha, files, base_sha, branch}` and `details["head_sha"]`.
5. No file changes means no commit: `details["delivery"]["status"]` is `no-change` and the run is as before. A run that failed or timed out is not delivered.

What the orchestrator does with the result. For a **scenario author**, when the executor pushed the files and the author left no `Scenario:` or skip comment, the orchestrator posts `Scenario: factory/scenarios/<issue-repo>-<n>/ at <sha> (base <base-sha>)` itself (a `scenario_comment_posted` event), only when the pushed files include this issue's `scenario.md`; the author is told not to post one and posts only a skip. An author that makes no file changes and records no skip is `failed`, as before, and a refused delivery is `failed` with the files named in the "Scenario author stopped" comment. For an **implementer**, a pushed delivery is recorded on the issue (`<!-- dark-factory:delivery ... sha=<sha> -->`); a refused or failed delivery sets the issue to Blocked with the reason, even when the subagent had already set In Review, because that report was made before the commit existed. A repair attempt (`docs/repair.md`) is not delivered by the executor yet: its request carries no commit message.

### Delivery for a run with no GitHub access (Freehand, DarkFactory#22)

Freehand has no sandbox, so it is given no credential at all: no `gh`, no git login, no board. Its request carries `edit_only_brief` (the `executor_brief` variant with the issue text and comments inside, because it cannot run `gh issue view`, and with no instruction to tick, comment or set a status). The executor delivers as above, with one difference: it never runs git in the clone the model worked in (the model can rewrite `.git/config` and hooks, which git would run with the runner's credentials). It compares the working tree with the revision it cloned at by reading files, copies the changed files into a fresh clone of its own and runs `darkfactory/delivery.py` there, with the same allowed-path, read-only-path and secret-name checks; a changed symbolic link is refused. Because the model cannot report, the result says `report_by="executor"` and, after a **verified push**, the orchestrator posts the evidence comment (commit, files, run line with the pinned version, the model's own report marked as unverified, HTML comments removed) and sets **In Review** (an `executor_reported` event). It does not tick the acceptance boxes. A run that pushed nothing, or whose delivery was refused, is not reported as a success.

### The claude command line and why

```text
claude -p --output-format json --permission-mode dontAsk --permission-prompts none
       --no-session-persistence --strict-mcp-config --tools Bash,Read,Edit,Write,Glob,Grep
       --max-budget-usd 5 [--model M]
       --allowedTools <explicit rules...> --disallowedTools <deny rules...>      (brief on stdin, cwd = the clone)
```

| Flag | Why |
| --- | --- |
| `-p`, brief on stdin | Print mode: one non-interactive run. The brief never appears on the command line. |
| `--output-format json` | One result object: final text, `is_error`, turns, cost, session id and `permission_denials`, which are logged and put in the `executor_finished` event. |
| `--permission-mode dontAsk` | Anything not on the allow-list is denied automatically. Not `acceptEdits` (it would approve every edit in the clone) and never `bypassPermissions`. |
| `--permission-prompts none` | Nothing can wait for a person; a would-be prompt is a denial. An unattended run cannot hang. |
| `--tools Bash,Read,Edit,Write,Glob,Grep` | The only built-in tools. No web, no PowerShell, no subagents, no notebook tools. |
| `--strict-mcp-config` | No MCP servers, so no connector can act. |
| `--no-session-persistence` | No transcript is left behind to resume. |
| `--max-budget-usd` | A spend cap per issue. |

Never passed: `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`, any `bypassPermissions` mode. `assert_no_bypass` refuses to launch if any argument contains them, and no free-form claude arguments are accepted. User and project settings files still load; they can only add what the operator already chose.

Allow-list (default profiles `git,gh,python`, set by `--tools`):

* `Read`, `Glob`, `Grep`.
* `Edit(<path>)` for each allowed path of the brief only. These rules govern `Write` as well. `Edit(factory/scenarios/**)`, `Edit(.git/**)`, `Edit(**/keys/**)` are denied.
* git: `status`, `diff`, `log`, `show`, `rev-parse`, `ls-files`, `remote get-url`, `fetch origin`, `add`, `commit`, `pull --rebase origin`, `push origin HEAD:*`.
* gh: `issue view|comment|edit`, `project view|field-list|item-list|item-edit`. These are the commands in the brief's delivery rules.
* python: `-m unittest`, `-m compileall`, `-m py_compile`, `--version`. Not `python -c` and not `python -m darkfactory.*`, so a subagent cannot start a nested orchestrator. Profile `maven` adds `mvn|./mvnw` `test|verify|package|clean` forms and denies `*deploy*`, `*release*` and `*publish*`.

Deny rules (they win over allow rules): `git push` with `--force`, `-f`, `+refspec`, `--delete`, `--tags`, `refs/tags`, `--mirror`; `git tag|reset|rebase|filter-repo|filter-branch|clean|config|update-ref`, `git branch -d|-D`, `git remote add|set-url`; `gh pr|release|repo|api|secret|variable|workflow|run|auth|label|ruleset`, `gh issue close|delete|transfer|lock`, `gh project` create/edit/delete/add/archive commands; reads of `**/keys/**`, `**/.env*`, `~/.ssh`, `~/.aws`, `~/.config/gh`.

`--allow-rule 'Bash(npm test:*)'` adds an explicit rule; blanket rules (`Bash`, `Bash(*)`, `Edit`, `*`, ...) are refused. These rules are prefix and wildcard matches made by the CLI, not a sandbox: a command that matches an allowed prefix runs with the operator's own `git` and `gh` authentication, and `python -m unittest` runs the repository's tests, which are code. They narrow what an unattended run can do and make it fail closed; they do not replace review of the evidence.

### What is checked before the first run

`preflight` runs `claude --help` and refuses to start (exit 2, board untouched) unless the CLI lists every flag above and the `dontAsk` mode. The executable comes from `--claude`, then `DARKFACTORY_CLAUDE`, then `PATH`.

### Decision needed for unattended use

Unattended runs need the `claude` CLI on this machine to be authenticated for non-interactive use (`claude auth login`, or `claude setup-token`, or an API key in the environment). That is an operator action; the orchestrator never reads or stores credentials. A CLI that is not authenticated exits 1 with "Not logged in", which the orchestrator records as a failed run (Blocked with a comment). No broader permission decision is needed: the allow-list above is enough for a brief that follows the delivery protocol, and nothing here weakens a permission setting.

## Clones

The executor clones `clone_url` to the isolated path (a read of the remote) and runs the subagent there. After the run it removes the clone when `git status` is clean and `git log origin/<branch>..HEAD` is empty; otherwise, and after any failed run, it keeps it and reports the path (`clone_kept` in the event, and in the Blocked comment). `--keep-clones` keeps every clone. Briefs and the subagent's output are logged under `<clone_root>/logs` (or `--log-dir`).

## Tests

```text
python -m unittest discover -s tests -t .
```

`tests/test_drive.py` covers the drive on the same fixture board with an injected clock: a chain worked in blocker order to `complete`, a time-budget run and its successor, pause and resume, a decision-blocked issue, the failure budget, the successor rules, the generation cap, the status comment and the completion comment.

`tests/test_scenario.py` covers the scenario author on the same fixture board with the plan's scenarios removed (`tests/fixtures/orchestrate/plan-no-scenarios.json`, also usable for a rehearsal: `python -m darkfactory.orchestrate 99 --snapshot tests/fixtures/orchestrate/five-issues.json --executor fake --plan tests/fixtures/orchestrate/plan-no-scenarios.json`): ordering, the author's brief, held and failed cases, the push-authority hold, events, and one test against local bare git repositories. The fake executor that also plays the author is `darkfactory.scenario.FakeScenarioExecutor`.

`tests/test_router.py` (policy validation, precedence, escalation, independence, unavailability, markers), `tests/test_codex_executor.py` (the command line and its refusals, runs against `tests/fixtures/orchestrate/stub_codex.py`, preflight, a launcher) and `tests/test_routing_orchestrate.py` (two tickets routed differently, a repair escalating by rule, holds, fallbacks, independence of author and implementer, markers, events, the CLI) cover DarkFactory#12 offline with fake providers.

`tests/fixtures/orchestrate/five-issues.json` is a hand-built board of five dependent issues in two repositories (`DarkFactory#101` and `Services#201` are roots; `#102` and `#103` need `#101`; `Services#202` needs `#102` and `#201`) that passes the validator, with `plan.json` for it. All orchestration tests run on `MemoryOps` and `FakeExecutor`, and none touches GitHub or the network. `stub_claude.py` stands in for the `claude` CLI to test the executor with real processes, a local bare remote and real clones.

`tests/test_freehand_executor.py` covers DarkFactory#22 offline against a fake Freehand executable (`tests/fixtures/orchestrate/stub_freehand.py`): the real package is never installed or run and no model is called. See [freehand.md](freehand.md).

A Codex smoke test (`tests.test_codex_executor.LiveSmoke`) is gated behind `DARKFACTORY_LIVE=1`: one tiny prompt ("reply with one word") through `CodexExecutor` with the read-only sandbox, in a throw-away directory, nothing written to GitHub. It prints and, with `DARKFACTORY_LIVE_OUT=FILE`, saves the elapsed time and outcome.

A real-subagent smoke test is gated behind `DARKFACTORY_LIVE=1` (and `DARKFACTORY_CLAUDE` or `claude` on `PATH`). It uses a throw-away local repository with a local bare remote and `MemoryOps`, writes nothing to GitHub, runs one tiny task once, and records the elapsed time. Because the subagent cannot reach a board there, the test records In Review on the memory board itself when the commit arrives on the remote. It skips, naming the reason, when the CLI is not authenticated.

A live end-to-end run on a real board is qualification work for [DevelopmentSuite#307](https://github.com/GuicedEE/DevelopmentSuite/issues/307), not part of this issue.
