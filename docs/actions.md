# Driving the board from GitHub Actions

[drive-board.yml](../.github/workflows/drive-board.yml) is a reusable workflow ([DarkFactory#13](https://github.com/GuicedEE/DarkFactory/issues/13)) that runs [`darkfactory.drive`](orchestrate.md#driving-a-board) (the orchestrator plus stop conditions, a pause switch and a status comment) on a self-hosted runner when one is online and on a GitHub-hosted runner otherwise ([DarkFactory#14](https://github.com/GuicedEE/DarkFactory/issues/14), [Choosing the runner](#choosing-the-runner)), so a Ready issue is picked up and worked without anyone starting it. A repository adopts it with `python -m darkfactory adopt init` ([adopt.md](adopt.md), [DarkFactory#16](https://github.com/GuicedEE/DarkFactory/issues/16)), which fills in [templates/dark-factory-caller.yml](../templates/dark-factory-caller.yml), or by copying that file by hand. The workflow never opens a pull request: the subagent pushes directly to the default branch under the [delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md), and it acts as the GitHub App, never as a person.

Status: written and checked locally (unit tests and a text/YAML invariant check). It has **not** been run on a runner (neither kind), no real runner list was ever requested, `actionlint` was not available, and nothing here has been tested against a real App. See [What is verified](#what-is-verified).

## How issues drive it

| Start | Why |
| --- | --- |
| `issues`: opened, edited, labeled, reopened, closed | An issue that is created, labelled Ready-worthy, edited or closed is noticed at once. The caller only starts from an issue that carries the `dark-factory` label. |
| `schedule`, every 15 minutes | **A Projects v2 status change starts no workflow.** Moving an issue to Ready on the board raises no `issues` event, so only a poll notices it. The poll is the main path for a status move; the issue events are the fast path for the rest. Scheduled runs happen only on the default branch, are best-effort (GitHub may delay or drop them under load) and are disabled by GitHub after 60 days without repository activity. |
| `workflow_dispatch` | Manual start; its `dry-run` input defaults to true. |

Each run prints the queue (`python -m darkfactory.queue`, read-only) and then **keeps working the board** until it reaches a stop condition ([Keeping the board moving](#keeping-the-board-moving), DarkFactory#15): the next Ready issue starts when one finishes, issues that were waiting on it are promoted and worked, and the run ends only when the board is complete, only issues that wait on the maintainer are left, the board is paused, the failure budget is used up or the time budget is. Set `max-slices` to a positive number to cap the passes of a run instead.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `board` | required | Project number. |
| `board-owner` | `GuicedEE` | Organisation or user that owns the board. |
| `routing-policy` | `factory/routing.json` | Path in the calling repository. The sandbox mode comes from this policy ([routing.md](routing.md)); there is no sandbox input. |
| `plan` | empty | Optional operator plan path in the calling repository ([orchestrate.md](orchestrate.md#the-plan-file)). Without allowed paths an issue is held. |
| `dry-run` | `false` | Print the queue and the chosen provider and model; change nothing. |
| `runner-mode` | `auto` | `auto`, `self-hosted` or `hosted`; see [Choosing the runner](#choosing-the-runner). |
| `runner-labels` | `[]` | The preferred **self-hosted** runner labels, a JSON array such as `["self-hosted","linux","x64"]`. Empty: the `DARK_FACTORY_RUNNER_LABELS` variable; without that, GitHub-hosted only. |
| `assume-online` | `false` | When the runner list cannot be read, use `runner-labels` anyway instead of falling back to hosted. |
| `max-issues` | `1` | `--max-parallel`. |
| `max-slices` | `0` | `0`: work the board until a stop condition. A positive number caps the passes (`--max-slices`); a run that stops there with dispatchable work left dispatches a successor. (Before DarkFactory#15 the default was `1`; a caller that still says `max-slices: 1` keeps one pass per run and now chains successors.) |
| `scenario-author-attempts` | `2` | `--scenario-author-attempts`. Scenario-author runs allowed per issue before it is held for the maintainer (docs/orchestrate.md). Raise it in the caller to allow a further attempt after a fix. |
| `time-budget-minutes` | `0` | Stop starting issues after this long, finish the one in flight and end with `time-budget`. `0`: 320 minutes (5 h 20 min), but never more than `timeout-minutes` minus 5, so with the default timeout the budget is 50 minutes. |
| `failure-budget` | `3` | Failed issues in one run before it ends with `failure-budget`. `0` turns the budget off. |
| `generation` | `1` | Position of the run in a chain of self-dispatched runs. A successor is dispatched with the previous value plus one. |
| `max-generation` | `20` | A run of this generation dispatches no successor. |
| `tracking-issue` | empty | Issue number in the calling repository. It receives the Blocked comment, the [board status comment](#the-board-status-comment) when a run ends, and its label `factory-paused` pauses the board. Empty: the step summary only, and no label pause. |
| `darkfactory-repository`, `darkfactory-ref` | `GuicedEE/DarkFactory`, none | Where the `darkfactory` package comes from. `darkfactory-ref` is required: the full commit SHA the caller pins the workflow at; empty stops the run at preflight ([Refreshing the pins](#refreshing-the-pins)). |
| `codex-version` | `latest` | npm version of `@openai/codex`. |
| `relax-userns-restriction` | `false` | Maintainer decision, see [the sandbox](#does-the-codex-sandbox-run-on-a-github-hosted-runner). |
| `timeout-minutes` | `55` | Job timeout. An App installation token lasts one hour, which is why the default is short; see [the time budget](#the-time-budget-and-the-token). |

## What the maintainer must create

The workflow never creates a secret, variable, permission or ruleset. These are protected actions and stay with the maintainer.

| Name | Kind | Scope | Created by |
| --- | --- | --- | --- |
| `DARK_FACTORY_APP_ID` | Actions secret (its value is the App's **client id**) | the calling repository, or the organisation secret shared with it | maintainer |
| `DARK_FACTORY_APP_PRIVATE_KEY` | Actions secret (PEM, from the App settings) | same | maintainer |
| `CODEX_API_KEY` | Actions secret; the existing organisation secret | same | maintainer |
| `CODEX_ACCESS_TOKEN` | Optional Actions secret assigned to the calling repository | same | workspace token administrator |

The caller passes each secret by name (`secrets:`), never `secrets: inherit`. To undo: delete the secret, or remove it from the caller. A repository without them gets a Blocked report, not a failing loop.

**The GitHub App** (`guiced-agent-automation`) must be installed on every repository the board covers, with these permissions: repository **Contents: read and write** (push to the default branch), **Issues: read and write** (evidence and Blocked comments), **Metadata: read**, and organisation **Projects: read and write** (status changes). Plus repository **Workflows: read and write**, which the maintainer granted on 11 Dec 2026 so an implementer can deliver changes to `.github/workflows` files (without it GitHub rejects the push); a prompt-injected agent with it could alter CI, so treat workflow-file issues as reviewed work. It needs no pull-request, administration or secrets permission, and the workflow asks the token service for exactly those five (`permission-*` inputs), so the token is never broader than the list.

**Ruleset bypass.** The App must be on the bypass list of the default-branch ruleset of each repository, so its direct push is allowed where the ruleset otherwise requires a pull request. That is a ruleset change and is the maintainer's, and a deliberate exception to the suite's advice to keep the App out of bypass lists; the exact steps and the revert are in [adopt.md](adopt.md#23-protected-let-the-app-push-to-the-default-branch-the-ruleset-bypass), and `python -m darkfactory adopt check` reads the result back. Where a repository has no such ruleset nothing is needed. To undo, remove the App from the bypass list.

**Pinning** ([DarkFactory#17](https://github.com/GuicedEE/DarkFactory/issues/17)). Every `uses:` in `drive-board.yml`, `sandbox-qualification.yml` and the caller template is a full 40-character commit SHA, with the tag in a trailing comment, so an organisation that requires SHA pinning can run the factory; the table and the procedure to refresh them are in [Refreshing the pins](#refreshing-the-pins). `darkfactory.actions check` fails any other `uses:`. The workflow passes the App's client id to the `client-id` input of `create-github-app-token` ([DarkFactory#18](https://github.com/GuicedEE/DarkFactory/issues/18); `app-id` is deprecated in v3, and `darkfactory.actions check` fails a workflow that uses it). The secret keeps the name `DARK_FACTORY_APP_ID` as [DarkFactory#17](https://github.com/GuicedEE/DarkFactory/issues/17) asks, but its value must be the client id, not the numeric App id.

## Refreshing the pins

Every `uses:` is a full 40-character commit SHA with the tag it was resolved from as a trailing comment (`uses: actions/checkout@<sha> # v7.0.1`). `python -m darkfactory.actions check FILE` and `check FILE --caller` fail a `uses:` that is a tag (`@v4`), a branch (`@master`), a short SHA or has no `@ref`. Exempt, with the reason: a local `./` path (it is part of the commit that is running) and a `docker://` reference (an image, not a repository ref). Resolved on 2026-12-10 with the public GitHub API (read-only):

| Action | Tag | Commit SHA |
| --- | --- | --- |
| `actions/checkout` | `v7.0.1` | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-python` | `v7.1.0` | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` |
| `actions/setup-node` | `v7.2.0` | `8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` |
| `actions/create-github-app-token` | `v3.4.0` | `f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc` |

To move a pin, resolve the new tag, check the SHA exists, edit every `uses:` of that action in `.github/workflows/*.yml` and update the table:

```sh
# 1. the object the tag points at (a lightweight tag is a commit; an annotated tag is a tag object)
gh api repos/actions/checkout/git/ref/tags/v7.0.1 --jq '.object.type + " " + .object.sha'
# 2. only when the type above is "tag": dereference it to the commit
gh api repos/actions/checkout/git/tags/<sha-from-step-1> --jq '.object.type + " " + .object.sha'
# 3. confirm the commit exists and print its full SHA (this is the value to pin)
gh api repos/actions/checkout/commits/<commit-sha> --jq .sha
```

Then run `python -m darkfactory.actions check .github/workflows/drive-board.yml`. Never pin a SHA that step 3 did not confirm.

**The DarkFactory ref.** The caller names one DarkFactory commit twice: in `uses: GuicedEE/DarkFactory/.github/workflows/drive-board.yml@<sha>` and in the `darkfactory-ref:` input (the checkout of the `darkfactory` package). `check --caller` fails when either is not a full SHA or when they differ. The input has **no default**: an empty `darkfactory-ref` stops the run at the first preflight with the named problem `input darkfactory-ref` (reported as a Blocked comment when a tracking issue is set), rather than silently running whatever `master` is. The template is pinned at a commit whose `drive-board.yml` already pins its actions; to move it, set both lines to the new SHA (`git rev-parse <commit>`, then confirm with `gh api repos/GuicedEE/DarkFactory/commits/<sha> --jq .sha`), or re-run `python -m darkfactory adopt init ... --darkfactory-ref <sha> --force`. `adopt init` writes only a full SHA; `--allow-unpinned` accepts a branch or tag with a warning, for a repository whose organisation does not require pinning.

## Keeping the board moving

[DarkFactory#15](https://github.com/GuicedEE/DarkFactory/issues/15). The logic is [`darkfactory/drive.py`](../darkfactory/drive.py) (unit-tested with a fixture board, `MemoryOps` and an injected clock in `tests/test_drive.py`); the workflow wires it. The orchestrator itself already re-reads the board after every issue, promotes the Blocked issues whose native blockers are satisfied (an issue In Review counts as satisfied) and starts the next slice; the drive adds the stops, the pause and the successor around that. Never retried: an issue that is truly Blocked (a decision, a protected action, a missing secret, a failure) carries a run marker and the orchestrator never promotes or dispatches it; the run goes on with the others.

**Stop conditions and exit codes.** The `executor` step maps the exit code of `python -m darkfactory.drive`; only a refusal fails the job. The drive also writes `stop`, `exit-code`, `completed`, `dispatch` and `next-generation` to `GITHUB_OUTPUT`, and the `drive` job exposes `stop`, `dispatch` and `next-generation`.

| Stop | Exit | Meaning | Successor run |
| --- | --- | --- | --- |
| `complete` | 0 | Nothing is open or active: every issue is In Review, Done or closed (parked items do not count). The completion comment is posted. | never |
| `waiting` | 10 | Only issues that wait on the maintainer remain (Blocked after a run, Blocked with no native blocker, held by an open off-board blocker, or waiting on one of those). They are listed with the reason. | never |
| `paused` | 11 | The pause switch is on. The issue in flight finished; nothing new started. | never |
| `failure-budget` | 12 | `failure-budget` issues failed in this run. Failed issues are Blocked with a comment and not retried. | never |
| `time-budget` | 13 | The time budget is used up; the issue in flight finished. | yes, under the rules below |
| `no-ready` | 14 | Nothing is dispatchable but the board is not complete or waiting (held issues, an interrupted run, Backlog, or the `max-slices` cap with work left). | only when dispatchable work is left (the slice cap) |
| refused | 2 | Invalid, incomplete or unreadable board, failed preflight, bad arguments. Nothing started. | never |

**Pause and resume.** A pause is on when the repository variable `DARK_FACTORY_PAUSED` is `true`, **or** the tracking issue (`tracking-issue`) carries the label `factory-paused`. Both are read before every start, including before a scenario-author run, so a pause stops the next start and lets the issue in flight finish; the run ends `paused` and says so in the status comment. Resume by removing the label or setting the variable to anything but `true` (or deleting it): the next event or poll continues from the same place, because the state is the board's Status field and the run markers on the issues, never the run. Two limits, stated plainly. The label is read live with the App's issue permission. The variable is read live only when the identity running the drive may read repository variables (a local operator can; the workflow's App token does not request that permission); inside the workflow its value **at the start of the job** is read from `vars.DARK_FACTORY_PAUSED`, so setting the variable pauses the next run and any successor, and the label is the way to pause a run that is already working. A label that cannot be read (an API error) holds the starts rather than ignoring the pause.

**Giving alternative directions.** At any time: pause (label or variable); change an issue's board Status (Ready to start it, Blocked to hold it, Backlog or No Action to take it out); add or remove the `dark-factory` label; answer the Blocked comment and set the issue Ready; or edit the issue. The next start reads the board again. The drive never moves an issue the maintainer holds.

**The time budget and the token.** When `time-budget-minutes` have passed, the drive starts nothing new, lets the issue in flight finish and ends with `time-budget`. The default is 5 h 20 min so that a six-hour job limit leaves 40 minutes for an issue in flight and the closing steps, **but** an App installation token lasts one hour and the workflow mints it once per job. That is why `timeout-minutes` defaults to 55 and a budget of `0` is derived as the timeout minus 5 minutes (50 minutes): every run then fits one token, and the chain of successors carries the board further. Raising `timeout-minutes` towards 350 gives the 5 h 20 min budget but needs the token refreshed during the job, which this workflow does not do; with a longer job, calls made after the first hour would fail. Choose the budget to leave room for the longest issue: an issue that is still running when the job timeout hits is cut off (it stays In Progress with a started marker and is reported as interrupted).

**The successor run.** The `successor` job runs after `drive` when `drive.outputs.dispatch` is `true`, and starts one new run of the **calling** workflow (`gh workflow run <caller file> --ref <the caller's ref> -f generation=N+1 -f runner-mode=<same> -f dry-run=false`). The drive decides, and a successor is dispatched only when all hold: the stop is `time-budget`, or `no-ready` with dispatchable work left; this run **completed at least one issue** (a chain that makes no progress ends); `generation` is below `max-generation` (default 20, so a chain is at most 20 runs); the board is not paused now; and the run was not a dry run. Never after `complete`, `waiting`, `paused` or `failure-budget`. The successor continues without repeating finished work because it reads the board and the run markers, exactly like a poll would; the concurrency group serialises it behind the run that dispatched it (the `successor` job starts after `drive` has released the group).

| Needed | Where | Why |
| --- | --- | --- |
| `workflow_dispatch` inputs `generation`, `runner-mode`, `dry-run` | the caller (the template declares them) | `gh workflow run -f` is refused for an input the workflow does not declare |
| `actions: write` in the caller's `permissions:` | the caller (the template declares it) | a called workflow can be granted at most what the caller grants; only the `successor` job asks for it. The `drive` job, which runs the Codex executor, never holds `actions: write` |
| a token that may dispatch workflows | the `successor` job | it first mints a **separate** App installation token for the calling repository with `permission-actions: write` (and metadata read) and falls back to the job's own `GITHUB_TOKEN` (which `actions: write` allows) when the App was not granted the Actions permission. Dispatching a workflow with either token starts a run, which is the documented exception to "events caused by `GITHUB_TOKEN` start no workflow" |

Maintainer actions, none done by the workflow: to dispatch as the App rather than as `github-actions[bot]`, grant the App the repository permission **Actions: read and write** (an organisation owner approves it); to undo, remove it, and the fallback token is used. To stop a chain by hand, label the tracking issue `factory-paused` (a successor is not dispatched while it is on) or cancel the queued run. The caller must keep `generation`, `runner-mode` and `dry-run` declared. The name of the caller file and its ref come from `github.workflow_ref`, which names the **caller** inside a reusable workflow; that was not exercised on a real runner.

### The board status comment

When a run ends the drive posts one comment on the tracking issue (and always writes the same text to the step summary; with no tracking issue the summary is all there is). It names the stop condition and what it means, the run, its generation and the runner kind, what finished and failed in this run, how much of the board is In Review or Done, what waits on the maintainer and why, what is held, and what to do next. The first line is `<!-- dark-factory:board-status run=<run id> -->`: a re-run of the same run id **updates** that comment instead of adding one. A run that finished nothing and ends in the same state as the newest status comment (same stop, same waiting list, same failures) posts nothing, so the 15-minute poll does not repeat a completion or a waiting notice. When the board is complete the comment is the completion comment: "no further run is started". A dry run posts nothing. A failure to comment is a warning, not an error.

### The job summary

The step summary of a drive run (written by `darkfactory.drive` at the end, with the status text above) ends with a table headed `Models, tokens and time`: one row per subagent run (issue, role, provider, model, effort, attempt, input, cached input, output, duration, runner kind, outcome), then a totals row. Input is the input that was not served from the prompt cache; cached input is the part that was; a figure the CLI did not report is `unavailable`, never 0, and a total over runs of which only some reported it says how many did. An `Estimated cost` column exists only when the routing policy has [prices](routing.md#pricing-optional). A run in which no subagent ran (a dry run, nothing dispatchable) still has the table, with a row saying so. The board status comment carries the same run totals as one line, and each delivery and run-end comment on an issue carries its own run line ([orchestrate.md](orchestrate.md#what-each-run-reports-darkfactory21)).

## Caching: measured, and what is not cached

DarkFactory#21 asked to cache what saves real time. The step timings of hosted runs of the `drive` job (from the run logs, `GuicedEE/DevelopmentSuite`):

| Step | run 48666653647 | run 48663604982 | run 48751345654 |
| --- | --- | --- | --- |
| Install the Codex CLI (`npm install --global @openai/codex`) | 6 s | 6 s | 6 s |
| Set up Node (`actions/setup-node`) | 1 s | 1 s | 0 s |
| Check out DarkFactory, Python, App token, `gh` identity, checkout of the calling repository, bubblewrap, preflight, self-test, queue (each) | 0 to 2 s | 0 to 2 s | 0 to 2 s |
| Run the orchestrator | 39 s | 327 s | 15 s |
| Whole `drive` job | 59 s | 349 s | 33 s |

The orchestrator step is the work itself (model time); everything else is one to two seconds a step, and **the Codex CLI install is the only step that is both a download and long enough to matter (6 s of the 18 to 22 s the job spends outside the orchestrator step)**. It downloads a 171 MB npm cache entry (the Linux binary package; 419 MB unpacked). Measured with npm 11.20.0 on a Windows development machine, with `--os=linux --cpu=x64` so that the Linux package is the one installed, installing `@openai/codex@0.177.1` into a fresh prefix took 4.0 s with an empty npm cache and 2.8 s and 2.9 s with a warm one: the download is about a quarter to a third of the step, **about 1 to 2 s on the hosted runner**. Restoring the cache means `actions/cache` downloads and unpacks the same 171 MB (already compressed, so it does not shrink) and, on a miss, packs and uploads it again at the end of the job. That restore is of the same order as the 1 to 2 s it would save, and the first run after a new Codex release would pay both.

**Decision: nothing is cached.** The one candidate saves at most about 2 s a run against a restore of the same order, and the real saving could not be demonstrated in a hosted run (the workflow can only be exercised from a calling repository, and the key currently returns "Quota exceeded"), so a cache would add an action to pin, a key to maintain and a place a stale or poisoned entry could live for no measured gain. If a later measurement says otherwise, the safe design is: `actions/cache` pinned to a full commit SHA, `path` only a dedicated directory that `npm install --cache` is pointed at (never `~/.npm`, `~/.codex`, `~/.config/gh` or git credentials), the key `codex-npm-<runner.os>-<codex-version input>` and a restore only, no `restore-keys`. The cache would hold npm's content-addressed tarballs, never a credential, an auth file, the Codex home or the App token, and a `latest` input would need the resolved version in the key.

## Choosing the runner

A job named `choose-runner` runs first, always on `ubuntu-latest`, and outputs the `runs-on` labels that the `drive` job then uses (`runs-on: ${{ fromJSON(needs.choose-runner.outputs.runs-on) }}`). The logic is [`darkfactory/runners.py`](../darkfactory/runners.py) (unit-tested against a fake API in `tests/test_runners.py`); the YAML only wires it.

| `runner-mode` | Result |
| --- | --- |
| `auto` (default) | The preferred labels when an **online** self-hosted runner that carries **all** of them exists, otherwise `["ubuntu-latest"]`. With no labels configured it is hosted and the API is not asked. |
| `self-hosted` | Always the labels (`["self-hosted"]` when none are configured). It never falls back. If no online runner is found, or the list cannot be read, the job still goes ahead and waits in GitHub's queue for one, and the step prints a warning saying so. |
| `hosted` | Always `["ubuntu-latest"]`. The API is not asked and no token is minted. |

**Preferred labels.** The input `runner-labels` wins when it names labels; otherwise the repository or organisation **Actions variable** `DARK_FACTORY_RUNNER_LABELS` (a JSON array or a comma list); otherwise none. The `self-hosted` label is added when it is left out, because every self-hosted runner carries it. Label matching ignores case and is a subset test: a runner with more labels than wanted matches. Invalid labels fall back to hosted in `auto` and fail the job in a forced mode. Whether a called workflow sees the caller's `vars` was **not verified on a runner**; if it does not, set the input instead.

**How the list is read.** `GET /repos/{owner}/{repo}/actions/runners` and `GET /orgs/{owner}/actions/runners`, 100 per page, following the pages (response fields `total_count`, `runners[].id/status/busy/labels[].name`, from the [REST documentation](https://docs.github.com/en/rest/actions/self-hosted-runners)). A runner counts when `status` is `online` and it carries every label; a runner found at both scopes counts once. **Busy runners count as available**: the job queues behind the current one, and one board is driven by one run at a time anyway (the concurrency group). The decision reports how many matched, idle and busy.

**When the list cannot be read.** Listing runners needs administration rights. The maintainer's own `gh` login has no `admin:org`, so the organisation endpoint answers 403 for it, and the workflow's `GITHUB_TOKEN` cannot list runners at all. The `choose-runner` job therefore mints its **own read-only token** from the GitHub App, asking for exactly two permissions, and only when the mode is not `hosted`:

| Permission | Level | Why |
| --- | --- | --- |
| Organization **Self-hosted runners** (API name `organization_self_hosted_runners`, input `permission-organization-self-hosted-runners`) | read | `GET /orgs/{org}/actions/runners` |
| Repository **Administration** (`permission-administration`) | read | `GET /repos/{owner}/{repo}/actions/runners` |

Those two are **not** among the four the App has today (see [What the maintainer must create](#what-the-maintainer-must-create)); adding them is an App change that the organisation owner must approve for the installation. The permission names above follow the naming rule of `actions/create-github-app-token` and the endpoints' requirements; **neither was exercised against a real App.** Without them the token request fails ("Setting a permission that the installation does not have will result in an error"), the step is `continue-on-error`, and the decision degrades: in `auto` it falls back to hosted and says why (annotation, step summary and the `reason` output), unless `assume-online: true` is set, in which case the configured labels are used as if a runner were online. A runner list that is readable at one scope but not the other still counts a match from the readable one; a "none found" with one scope unreadable is treated as unreadable, not as "none". For an account that is not an organisation the organisation endpoint answers 404 and the same rules apply. The token is never printed (only whether `GH_TOKEN` is set is tested) and is revoked when the job ends.

**Force either kind.** Set `runner-mode: self-hosted` or `runner-mode: hosted` in the caller's `with:`, or pick it when starting the caller by hand (the template's `workflow_dispatch` has a `runner-mode` choice). To undo, set it back to `auto`.

**Where each run ran.** The drive job passes the decision (`DF_RUNNER_KIND`, `DF_RUNNER_LABELS`) to the orchestrator, which also reads the runner's own `RUNNER_ENVIRONMENT`, `RUNNER_OS` and `RUNNER_ARCH` (the runner's answer wins over the decision). The started run marker gains `runner=<self-hosted|github-hosted> runner_labels=a,b runner_os=Linux runner_arch=X64`, the `dispatch` event gains `runner`, `runner_labels`, `runner_os` and `runner_arch`, and the [ledger](ledger.md#runner) shows a Runner column. A local run has none of these and writes the marker exactly as before.

### The toolchain a self-hosted runner needs

| Tool | Needed for | Checked |
| --- | --- | --- |
| `git` | clone, commit, push | `pre` |
| `gh` | board reads and writes, the App login | `pre` |
| Python 3.11 or later | `darkfactory` itself | `pre` (the interpreter running the preflight; `setup-python` installs 3.12 into the runner's tool cache) |
| `node` and `npm` | the Codex CLI | `pre` (`setup-node` installs Node 22) |
| `codex` | the executor; installed by the workflow with `npm install --global @openai/codex`, which needs a writable npm prefix on a self-hosted runner | `tools` |
| `bwrap` (bubblewrap) | the Codex sandbox; installed with `sudo apt-get install bubblewrap` when missing, so install it on the runner image to avoid sudo | `tools` |
| `sudo` (passwordless) | **only** when `bwrap` is not installed yet or `relax-userns-restriction` is true | `pre` (`sudo -n true`) |

A missing tool is **named** by the preflight (kind `tool`, the tool's name) before the App token exists and before any issue is touched, with the same Blocked report as a missing secret, so a runner that lacks something produces one annotation and (with `tracking-issue`) one comment instead of a failed run. Limits: the checkout and `setup-*` steps come before the `pre` preflight and bring their own prerequisites; whether `actions/checkout` copes with a runner that has no `git` was not tried, and such a runner may fail in that step rather than in the preflight. A runner also needs outbound network access to github.com, the npm registry and the Codex provider. Use **ephemeral** runners where possible: the key and the App token are stored in the runner user's home for the job, and the final `Remove stored logins` step is what removes them (see [How Codex gets its key](#how-codex-gets-its-key)). The runner must be a Linux machine; the sandbox behaviour on a self-hosted kernel is unverified.

### Open decision for the maintainer: runner labels

Nothing in the workflow picks the labels; they are the maintainer's to choose:

1. Which labels identify the factory's runners, for example `["self-hosted","linux","x64"]`, or a dedicated label such as `dark-factory` so no other job lands on that machine.
2. Where to set them: the `runner-labels` input in each caller, or one `DARK_FACTORY_RUNNER_LABELS` variable on the organisation (so every repository follows it).
3. Whether to grant the App the two read permissions above (then `auto` really checks), or to keep them off and rely on `assume-online: true` (then a runner that is down leaves the job queued instead of falling back), or to force a mode.
4. Whether the shared-host exposure of the Codex key and App token on a self-hosted runner is acceptable, and whether the runners are ephemeral.

Until labels are set the default is GitHub-hosted only, exactly as before DarkFactory#14.

## Missing secrets: Blocked, not a loop

A dry run reports missing inputs in the run summary and skips execution without posting or looking up a tracking comment.

A preflight reports every missing tool, secret, input and file **by name** before anything else happens:

| Stage | Checks |
| --- | --- |
| `pre` (before the token) | `board`, `board-owner`, `DARK_FACTORY_APP_ID`, `DARK_FACTORY_APP_PRIVATE_KEY` (as presence flags, the values never reach the step), `git`, `gh`, `node`, `npm`, `python` (3.11 or later), and `sudo` only when needed |
| `tools` (after the installs) | `codex`, `bwrap`, the routing policy file and the plan file |
| `executor` (inside the step that holds the credentials) | The secret required by `codex-auth` is set |

If something is missing the job ends **green** with an error annotation per problem and a step summary, skips every later step, and, when `tracking-issue` is set, posts one Blocked-style comment (Attempted, Stopped by, Needed) on that issue, once per set of problems (a hidden marker is compared, so the 15-minute poll does not repeat it). Before the App token exists the comment is posted with the workflow's own `GITHUB_TOKEN` (hence `issues: write` in the caller); afterwards as the App. A failed run every 15 minutes would send notifications forever; a green run with an annotation does not. The cost is that a misconfigured repository is quiet apart from the annotation, so set `tracking-issue`.

## The sandbox mode

`python -m darkfactory.orchestrate --routing <policy>` routes each run through the policy. The Codex entry of the permission profile names the sandbox (`read-only` or `workspace-write`), and the executor always writes `-s <mode> -c approval_policy=never`; `assert_codex_argv` refuses every bypass flag. The workflow adds no flag of its own. In the example policy the `delivery` profile for Codex is `approved: false` until the maintainer decides ([routing.md](routing.md)); until then Codex is skipped and the issue is held. Nothing in the workflow edits the policy.

## How Codex gets its key

The reusable workflow defaults to `codex-auth: api-key` and uses `CODEX_API_KEY`. A caller can select `codex-auth: access-token` and pass a dedicated [ChatGPT workspace Codex access token](https://learn.chatgpt.com/docs/enterprise/access-tokens) as `CODEX_ACCESS_TOKEN`. Access-token login uses a temporary Codex home for the executor step. The workflow deletes that home when the step exits. A missing or rejected credential stops the selected mode. The executor starts coding subprocesses without the raw credential environment variables.

Callers can opt into `auth-check: true` for a read-only model request on GitHub-hosted Linux. This skips the board, the App installation token and the caller repository checkout. The job succeeds only if Codex returns the expected response. DevelopmentSuite's **auth-check** dispatch tests the dedicated access token. Regular runs read `DARK_FACTORY_CODEX_AUTH`, with `api-key` as the default. Set that repository variable to `access-token` after the dedicated token passes.

The API-key login stores the key in the runner user's Codex home. Consequences:

* On a GitHub-hosted runner the VM is destroyed after the job. A final always-run step runs `codex logout` and `gh auth logout`. On a self-hosted runner that step matters more.
* A subagent runs as the same user, so under `workspace-write` (which can read the filesystem) it could read that file. The sandbox limits writes and network access, not reads. This is weaker than the key-in-a-local-proxy design that `openai/codex-action` uses. It is **a maintainer decision** whether that is acceptable; the alternative is to adopt that action's proxy approach, which is not done here.
* The App token is stored the same way (`gh auth login --with-token`, then `gh auth setup-git`) rather than exported as `GH_TOKEN`, because Codex removes variables whose names contain `KEY`, `SECRET` or `TOKEN` from the commands it runs ([Codex configuration, `shell_environment_policy`](https://developers.openai.com/codex/config-advanced)) and `git push` and `gh` inside the sandbox would otherwise have no credential. The token is an installation token for one hour, limited to the four permissions above, and is revoked when the job ends. Whether `gh auth login --with-token` accepts an installation token has **not** been tried; the first dry-run dispatch will show it.
* Pushes carry the App's bot identity: `git config` sets `<slug>[bot]` and `<id>+<slug>[bot]@users.noreply.github.com`. There is no personal token anywhere.

## Freehand (optional executor, DarkFactory#22)

Off unless the routing policy selects it and its profile is approved (it ships `approved: false`), so a workflow run without that changes nothing. When an approved route uses it: the `Install Freehand` step, which holds no secret and runs before the `tools` preflight, installs the pinned release into a virtual environment from `darkfactory/freehand.lock.txt` with `pip install --require-hashes --only-binary=:all: --no-deps` (every package, the dependencies included, is checked against a SHA-256 and no source distribution is built) and exports `DARKFACTORY_FREEHAND`; it refuses (exit 3) on anything but an ephemeral GitHub-hosted Linux runner. The `tools` preflight then names a runner that is not one (kind `runner`), a missing or different version (kind `tool`) and a lock that does not match the pin (kind `file`), and prints one status line with the pin, the API, the last live qualification and whether the key variable is set, never a key value, with a `warning:` for an unqualified provider. The key is the same `CODEX_API_KEY`, in the same `executor` step only; the executor hands Freehand a minimal environment. The App token stays in the runner user's home as described below, which a process of the same user can read: that is the open decision in [freehand.md](freehand.md#decisions-needed-from-the-maintainer). The Claude profile is not affected.

## Concurrency

One group per board, `dark-factory-board-<owner>-<board>`, with `cancel-in-progress: false`, set once in the reusable workflow. A second run waits for the first. GitHub keeps at most one **pending** run per group and replaces an older pending run with a newer one, so a burst of issue events can drop some runs; the next event or the 15-minute poll recovers them, since every run reads the whole board. Two things hold the line against two runs working one issue: the group (one run at a time per board) and the orchestrator's own run marker, which makes a Ready issue with a started marker the next attempt and leaves an In Progress issue alone ([orchestrate.md](orchestrate.md#state-on-the-board)). Limits:

* Concurrency groups are per repository. Two repositories that both drive board 13 do not share a group. Drive each board from one repository only; the marker still protects an issue but is not a lock.
* The caller must not define a `concurrency:` of its own: a caller and a called workflow with the same group name deadlock. The template has none and the invariant test checks that.

## Dry run

`dry-run: true` (the default of a manual dispatch) prints the queue and runs `orchestrate --dry-run`, which validates, routes and shows what would be dispatched, the provider and model included, and writes nothing to the board. It still needs the credential selected by `codex-auth` because the router checks that Codex is logged in before it will choose it. Local equivalents, with real output in the issue comment:

```text
python -m darkfactory.queue 13
python -m darkfactory.orchestrate 13 --routing docs/routing.example.json --dry-run --max-slices 1
python -m darkfactory.actions check .github/workflows/drive-board.yml
python -m darkfactory.actions check templates/dark-factory-caller.yml --caller
```

## Does the Codex sandbox run on a GitHub-hosted runner?

The [manual qualification](first-qualification.md) passed on
[GitHub-hosted Ubuntu](https://github.com/GuicedEE/DarkFactory/actions/runs/48562072594)
at commit `072bb5b9a30ee964553b2724f704528aa217872b`. The runner reported
Ubuntu 26.04.1, kernel 7.0.0-1020-azure, and
`kernel.apparmor_restrict_unprivileged_userns=1`. The bubblewrap namespace
command exited 0 without a sysctl change. This was not a Codex model call,
credential-boundary test, or run of the board workflow.

**Not established by a run.** What is known, from the documentation and issue trackers, and what is not:

* Codex on Linux runs commands in a bubblewrap sandbox. The Codex documentation says to install `bubblewrap` first, that Codex uses the first `bwrap` on `PATH`, and that on **Ubuntu 24.04** it may still warn that it cannot create the needed user namespace after `bubblewrap` is installed. It gives an AppArmor profile (`apparmor-profiles` plus `/usr/share/apparmor/extra-profiles/bwrap-userns-restrict` loaded with `apparmor_parser -r`) and, as a broader fallback, `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` ([Codex sandboxing](https://learn.chatgpt.com/docs/sandboxing.md), read 2026-12-10).
* Ubuntu 24.04 enables that AppArmor restriction by default ([Ubuntu discourse: AppArmor user namespace restriction](https://discourse.ubuntu.com/t/understanding-apparmor-user-namespace-restriction/58007)).
* The first-party `openai/codex-action` README says that on GitHub-hosted Linux runners it enables unprivileged user namespaces and clears Ubuntu's AppArmor gate during setup, "to avoid the `bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted` failure seen on newer hosted images" ([README, Safety strategy](https://github.com/openai/codex-action#safety-strategy)). An open issue reports exactly that error on `ubuntu-latest` ([openai/codex-action#88](https://github.com/openai/codex-action/issues/88)). That is the strongest evidence that a plain hosted runner **can fail**, and that the failure is fixable by relaxing the restriction.
* `ubuntu-latest` was scheduled to move to Ubuntu 26.04 between 2026-10-19 and 2026-11-19 ([actions/runner-images#14748](https://github.com/actions/runner-images/issues/14748), open when read). Whether 26.04 hosted images allow bubblewrap by default was **not** found in a source and is not claimed.

What the workflow does about it, and what it records:

1. It installs `bubblewrap` if `bwrap` is missing.
2. It runs a **sandbox self-test** (`python -m darkfactory.actions sandbox-selftest`) that executes `bwrap --unshare-user --unshare-pid --unshare-net --ro-bind / / --dev /dev --proc /proc true` and logs the exact command, the exit code, the output, the OS, the kernel and the value of `kernel.apparmor_restrict_unprivileged_userns` to the log and the step summary. This is the recorded evidence for the question, produced by the first dry-run dispatch.
3. If it fails in a real run, the factory does **not** start work. It reports a Blocked problem naming the decision: set the `relax-userns-restriction: true` input (which runs `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` on the ephemeral runner, the same thing `openai/codex-action` does) or use a runner image that allows unprivileged user namespaces. The default is `false` because loosening a kernel restriction, even on a throw-away VM, is the maintainer's call. In a dry run a failure is only reported.

Remaining uncertainty: the self-test is a proxy. Codex's own bubblewrap invocation uses more options (and a seccomp filter), so a pass is necessary evidence, not proof; the first real run that exits `workspace-write` commands is the proof. Also unverified: the behaviour on a self-hosted runner, and `network_access` inside the sandbox for `git push` and `gh` on Linux ([routing.md](routing.md) records the same gap).

## What is verified

| Check | Result |
| --- | --- |
| Unit tests: preflight names missing tools (one case per tool of the toolchain) and secrets, Blocked comment, report once, self-test records the exact failure | local, `python -m unittest discover -s tests -t .` |
| Unit tests of the runner decision against a fake API: self-hosted when an online runner matches, hosted when none does, each forced mode, lookup failure and `assume-online`, paging, subset label matching, busy runners, one-scope failure, token never printed | local |
| The run marker, the events and the ledger carry the runner kind, labels, OS and architecture; older events still read | local |
| Invariants parsed from the workflow text and, when PyYAML is installed, from the parsed YAML: no `pull_request` trigger and no `gh pr create`, no bypass string, one concurrency group keyed by the board with `cancel-in-progress: false`, Codex credentials scoped to the `executor` step's env, permissions declared, every `uses:` a full commit SHA (a tag, a branch or a short SHA fails), `darkfactory-ref` empty by default, only named secrets | local |
| `tests/test_drive.py`: a chain of blocked issues worked in blocker order to `complete` with a status comment; a `time-budget` run that dispatches (decides) a successor which continues without repeating finished work; the pause label and variable, the pause read before every start, resume; a decision-blocked issue left Blocked while the run continues; the failure budget; no successor after `complete`, `waiting`, `paused` or `failure-budget`; the generation cap; one status comment per run id; a completed board that posts one completion comment and repeats nothing | local, fixture board, `MemoryOps`, injected clock: no network |
| The `successor` job and the caller template: minimal permissions, `needs`/`if`, no concurrency group, no Codex key, the inputs a successor needs | local, text and YAML invariants |
| `darkfactory.usage` and the Codex event reader against fixtures built from the documented `codex exec --json` schema: the documented usage, unknown lines and fields, no usage, contradictory usage, several turns; cost with and without prices; the table, the totals row, `unavailable` and partial totals; the run line | local, `tests/test_usage.py`, `tests/test_codex_executor.py` |
| The job summary table, the run line in the delivery, run-end, Blocked, scenario-author and repair comments, the totals in the board status comment, the ledger's tokens and estimate, with and without prices | local, `tests/test_run_reporting.py`, fake executors |
| The Freehand executor, its refusals (self-hosted, Windows, unpinned or different version), the minimal environment, the hash lock against the policy's pin, the install command line (with a fake `run`), the preflight and the delivery of edits from a fresh clone, against a fake Freehand executable; also on Linux under WSL2 Ubuntu with the symlink and executable-bit cases | local, `tests/test_freehand_executor.py`; the real package was never installed or run |
| The real output of `freehand --json`, that the lock installs on a runner, and the live qualification | **not verified**: no real Freehand was run and no model call was made |
| The real output of `codex exec --json` (event order, whether `output_tokens` includes reasoning, stderr under `--json`) and a real run's job summary on a runner | **not verified**: no model call was made (the organisation key returns "Quota exceeded") |
| `actionlint` | **not run**: the tool was not installed and nothing was downloaded |
| A run on a GitHub runner (dispatch, event, poll, App token, push as the App, sandbox self-test), a real `gh workflow run` of a successor, `github.workflow_ref` inside a reusable workflow, the live pause read with the App token | **not run** |
| A run on a **self-hosted** runner, and `choose-runner` against the real runner API (the maintainer's token lacks `admin:org` and answers 403; none was requested) | **not run** |
| The App permissions `organization_self_hosted_runners` and `administration` (read), and that `vars` reaches a called workflow | **not verified** |

## What is protected

Creating the secrets, the `DARK_FACTORY_RUNNER_LABELS` or `DARK_FACTORY_PAUSED` variable or the `factory-paused` label (setting or removing them is how the maintainer pauses and resumes), granting the App the Actions permission, registering or removing a runner, the App, its permissions (including the two read permissions that list runners) or the ruleset bypass; approving the Codex `delivery` profile; approving the Freehand `delivery` profile or running its live qualification; deciding `relax-userns-restriction`; accepting that the Codex key sits in the runner's Codex home for the job. The workflow stops at a Blocked report for a missing secret and does none of these. It also never merges, tags, releases or deletes, never opens a pull request and never sets Done.
