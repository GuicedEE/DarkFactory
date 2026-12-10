# Orchestrator

`darkfactory.orchestrate` works the ready queue of a GitHub Projects v2 board with one headless subagent per issue. It runs on the operator's machine. There is no service, no lease and no credential store: the state is the board's Status field plus one comment marker per run. Python 3.11+, standard library only; live use needs the `gh` CLI and, for the real executor, the `claude` CLI.

It implements the [delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md): it starts Ready issues, never sets Done, never closes an issue, and never opens a pull request or pushes. Pushing is the subagent's job under its brief. The `Executor` interface (`preflight`, `run`) has no way to open a pull request, and the orchestrator's only git call is the read-only `git ls-remote --symref <url> HEAD`. With bounded repair ([repair.md](repair.md)) it also reads the remote with a throw-away `git clone` (for the repair guard and for `--check`); it still never pushes, reverts or force-pushes.

## Usage

```text
python -m darkfactory.orchestrate <project> [--owner GuicedEE] [--plan plan.json]
        [--max-parallel 4] [--max-slices N] [--resume-interrupted] [--strict-done]
        [--dry-run] [--show-briefs] [--verify] [--repair-attempts N] [--check COMMAND] [--json] [--events FILE] [--profile dark-factory|generic]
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
5. **Brief**: resolve the base revision with `git ls-remote --symref` and render the brief from `docs/templates/dark-factory-subagent-brief.md` (every field below). An issue whose brief cannot be completed is **held**: it is reported with the reason, left Ready, and nothing is written to the board for it.
6. **Start**: post the run marker, then set In Progress. The marker comes first so that a crash between the two leaves a Ready issue with a started marker, which is safe to dispatch again as the next attempt.
7. **Run** each brief through the executor, in parallel threads. When one finishes, read the board again and decide from its Status:

   | Board status after the run | Outcome | Action |
   | --- | --- | --- |
   | In Review (then the verifier hook, if given) | `review` | success; dependants become dispatchable |
   | Done | `done` | success (the maintainer was faster) |
   | Blocked | `blocked` | stop for this issue; its dependants are never dispatched |
   | anything else (the run crashed, timed out, exited non-zero or exited 0 without reporting) | `failed` | the orchestrator posts a Blocked comment (Attempted, Stopped by, Needed) and sets Blocked; dependants are not dispatched |

   The board decides, not the exit code: a run that set In Review and then exited 3 is a `review` with the exit code in the detail. A finished marker with the outcome is posted every time.
8. After each issue finishes the board is refetched and revalidated and newly unblocked issues are promoted, so the next pass sees them. The loop ends when a pass dispatches nothing, or after `--max-slices` passes. The final report says why every unfinished issue was not dispatched.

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
| Scenario | Plan `scenario`, else the latest issue comment line `Scenario: factory/scenarios/...` or `Scenario: skipped...`. `factory/scenarios/**` is then added to the read-only paths. |
| Concurrent briefs | The other issues of the same repository in the same batch (and In Progress ones with declared paths). |
| Isolated clone | `<clone_root>/<owner>-<repo>-<n>-a<attempt>`, created by the executor and removed by it when clean and fully pushed. |
| Delivery rules, final report | The template's text, with the push mode, branch and co-author line filled in, and one added line saying the orchestrator already set In Progress and recorded the run. The plan keys `read_first` and `delivery_rules` replace the text for offline rehearsals only. |

An issue is **held** (not started, not written to) when: allowed paths are not declared, there is no scenario or skip comment, the push mode is missing, Read-only (archived) or Unverified, PR required without the maintainer's authorisation, there is no check date, `agents_md` or `skills` is missing, or the base revision cannot be read. This follows the brief contract (an incomplete brief is not dispatched) without writing Blocked on an issue whose only problem is operator input.

## Hooks

* **Verifier** (DarkFactory#5): `Orchestrator(..., verifier=callable)` or `orchestrate.main(..., verifier=callable)`. It is called once per issue that is In Review after the run, with a `VerifyContext` (`key`, `repo`, `number`, `attempt`, `base_sha`, `default_branch`, `result`, `ops`). The board is read again afterwards, so a verifier that sets Blocked stops the issue and its dependants. A verifier that raises sets Blocked with a comment, and one that sends the issue back to In Progress (what `darkfactory.verify` does on a failed row) ends as `failed`: the orchestrator sets Blocked, because an unattended run has nobody to rework it. `darkfactory.verify` is not imported by the orchestrator unless `--verify` is given. `--verify` (or `orchestrate.make_verifier(work_dir, timeout)`) adapts `verify_issue` from DarkFactory#5: it verifies the tip of the default branch, read with `git ls-remote` when the run ended, in a separate clone.
* **Repair** (DarkFactory#6, [repair.md](repair.md)): `--repair-attempts N` (default 2 on the command line, 0 disables, library default 0) and `--check COMMAND`. When the verifier returns a failing receipt (`fail`, with the issue sent back to In Progress), or the `--check` command fails in a clone of the tip of the default branch, a diagnosing subagent makes up to N recorded repair attempts through the same executor, the gates run again after each, and after the last failure (or at once for a rejected attempt: a removed or skipped test, a weakened assertion, an edited scenario) the issue is set Blocked with a decision-required comment. A repaired issue ends `review`. With `--repair-attempts 0` a failing verifier is Blocked as described above. The comment markers are `dark-factory:repair` and `dark-factory:repair-escalated`; the budget is derived from them, so a re-run never exceeds the limit.
* **Events** (DarkFactory#1): `on_event(dict)` receives `run_start`, `validated`, `pass_start`, `promote`, `dispatch`, `held`, `deferred`, `interrupted`, `foreign_in_progress`, `executor_finished`, `verified`, `verify_error`, `issue_finished`, `pass_end`, `refused` and `run_end`, each with `ts`, `project` and `pass`. Bounded repair adds `check`, `repair_start`, `repair_attempt` and `repair_escalated` (fields in [repair.md](repair.md#events)); none of the events above changed. `--events FILE` appends them as JSON lines. A callback that raises is reported once and then ignored; it never stops the run.

## Executors

| Executor | Use |
| --- | --- |
| `ClaudeExecutor` (`--executor claude`, default) | A headless `claude -p` per issue in an isolated clone, with the permission rules below. |
| `CommandExecutor` (`--executor command --command ...`) | Any command. The brief is on stdin and in `{brief_file}`; placeholders `{key} {repo} {number} {attempt} {workdir} {brief_file} {base_sha} {branch}` and `DARKFACTORY_*` environment variables are provided. |
| `FakeExecutor` | Tests and `--snapshot` rehearsals. Moves a memory board the way a subagent would: In Review, Blocked, silent failure, raise, crash. |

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

`tests/fixtures/orchestrate/five-issues.json` is a hand-built board of five dependent issues in two repositories (`DarkFactory#101` and `Services#201` are roots; `#102` and `#103` need `#101`; `Services#202` needs `#102` and `#201`) that passes the validator, with `plan.json` for it. All orchestration tests run on `MemoryOps` and `FakeExecutor`, and none touches GitHub or the network. `stub_claude.py` stands in for the `claude` CLI to test the executor with real processes, a local bare remote and real clones.

A real-subagent smoke test is gated behind `DARKFACTORY_LIVE=1` (and `DARKFACTORY_CLAUDE` or `claude` on `PATH`). It uses a throw-away local repository with a local bare remote and `MemoryOps`, writes nothing to GitHub, runs one tiny task once, and records the elapsed time. Because the subagent cannot reach a board there, the test records In Review on the memory board itself when the commit arrives on the remote. It skips, naming the reason, when the CLI is not authenticated.

A live end-to-end run on a real board is qualification work for [DevelopmentSuite#307](https://github.com/GuicedEE/DevelopmentSuite/issues/307), not part of this issue.
