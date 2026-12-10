# Driving the board from GitHub Actions

[drive-board.yml](../.github/workflows/drive-board.yml) is a reusable workflow ([DarkFactory#13](https://github.com/GuicedEE/DarkFactory/issues/13)) that runs [`darkfactory.orchestrate`](orchestrate.md) on a GitHub-hosted runner, so a Ready issue is picked up and worked without anyone starting it. A repository adopts it by copying [templates/dark-factory-caller.yml](../templates/dark-factory-caller.yml). The workflow never opens a pull request: the subagent pushes directly to the default branch under the [delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md), and it acts as the GitHub App, never as a person.

Status: written and checked locally (unit tests and a text/YAML invariant check). It has **not** been run on a runner, `actionlint` was not available, and nothing here has been tested against a real App. See [What is verified](#what-is-verified).

## How issues drive it

| Start | Why |
| --- | --- |
| `issues`: opened, edited, labeled, reopened, closed | An issue that is created, labelled Ready-worthy, edited or closed is noticed at once. The caller only starts from an issue that carries the `dark-factory` label. |
| `schedule`, every 15 minutes | **A Projects v2 status change starts no workflow.** Moving an issue to Ready on the board raises no `issues` event, so only a poll notices it. The poll is the main path for a status move; the issue events are the fast path for the rest. Scheduled runs happen only on the default branch, are best-effort (GitHub may delay or drop them under load) and are disabled by GitHub after 60 days without repository activity. |
| `workflow_dispatch` | Manual start; its `dry-run` input defaults to true. |

Each run prints the queue (`python -m darkfactory.queue`, read-only) and then runs the orchestrator for one pass by default (`max-slices: 1`, `max-issues: 1`). The next event or poll continues; this keeps a run short and the installation token (valid for one hour) from expiring mid-run.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `board` | required | Project number. |
| `board-owner` | `GuicedEE` | Organisation or user that owns the board. |
| `routing-policy` | `factory/routing.json` | Path in the calling repository. The sandbox mode comes from this policy ([routing.md](routing.md)); there is no sandbox input. |
| `plan` | empty | Optional operator plan path in the calling repository ([orchestrate.md](orchestrate.md#the-plan-file)). Without allowed paths an issue is held. |
| `dry-run` | `false` | Print the queue and the chosen provider and model; change nothing. |
| `runner-labels` | `["ubuntu-latest"]` | JSON array for `runs-on`. |
| `max-issues` | `1` | `--max-parallel`. |
| `max-slices` | `1` | `--max-slices`. |
| `tracking-issue` | empty | Issue number in the calling repository that receives the Blocked comment. Empty: the step summary only. |
| `darkfactory-repository`, `darkfactory-ref` | `GuicedEE/DarkFactory`, `master` | Where the `darkfactory` package comes from. Pin a commit SHA in production. |
| `codex-version` | `latest` | npm version of `@openai/codex`. |
| `relax-userns-restriction` | `false` | Maintainer decision, see [the sandbox](#does-the-codex-sandbox-run-on-a-github-hosted-runner). |
| `timeout-minutes` | `55` | Job timeout. |

## What the maintainer must create

The workflow never creates a secret, variable, permission or ruleset. These are protected actions and stay with the maintainer.

| Name | Kind | Scope | Created by |
| --- | --- | --- | --- |
| `DARK_FACTORY_APP_ID` | Actions secret | the calling repository, or the organisation secret shared with it | maintainer |
| `DARK_FACTORY_APP_PRIVATE_KEY` | Actions secret (PEM, from the App settings) | same | maintainer |
| `CODEX_API_KEY` | Actions secret; the existing organisation secret | same | maintainer |

The caller passes each secret by name (`secrets:`), never `secrets: inherit`. To undo: delete the secret, or remove it from the caller. A repository without them gets a Blocked report, not a failing loop.

**The GitHub App** (`guiced-agent-automation`) must be installed on every repository the board covers, with these permissions: repository **Contents: read and write** (push to the default branch), **Issues: read and write** (evidence and Blocked comments), **Metadata: read**, and organisation **Projects: read and write** (status changes). It needs no pull-request, workflow, administration or secrets permission, and the workflow asks the token service for exactly those four (`permission-*` inputs), so the token is never broader than the list.

**Ruleset bypass.** The App must be on the bypass list of the default-branch ruleset of each repository, so its direct push is allowed where the ruleset otherwise requires a pull request. That is a ruleset change and is the maintainer's. Where a repository has no such ruleset nothing is needed. To undo, remove the App from the bypass list.

**Pinning.** The workflow uses `actions/create-github-app-token@v3.4.0`, `actions/checkout@v7.0.1`, `actions/setup-python@v7.1.0` and `actions/setup-node@v7.2.0` by version tag. An adopting repository should pin them to commit SHAs (the `create-github-app-token` v3.4.0 tag is `f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc`, looked up on 2026-12-10) and pin `darkfactory-ref` to a commit. `app-id` is a deprecated input of that action in v3 (it prefers `client-id`); it still works, and the secret is named `DARK_FACTORY_APP_ID` as the issue asks.

## Missing secrets: Blocked, not a loop

A preflight reports every missing tool, secret, input and file **by name** before anything else happens:

| Stage | Checks |
| --- | --- |
| `pre` (before the token) | `board`, `board-owner`, `DARK_FACTORY_APP_ID`, `DARK_FACTORY_APP_PRIVATE_KEY` (as presence flags, the values never reach the step), `git`, `gh`, `node`, `npm` |
| `tools` (after the installs) | `codex`, `bwrap`, the routing policy file and the plan file |
| `executor` (inside the one step that holds the key) | `CODEX_API_KEY` is set |

If something is missing the job ends **green** with an error annotation per problem and a step summary, skips every later step, and, when `tracking-issue` is set, posts one Blocked-style comment (Attempted, Stopped by, Needed) on that issue, once per set of problems (a hidden marker is compared, so the 15-minute poll does not repeat it). Before the App token exists the comment is posted with the workflow's own `GITHUB_TOKEN` (hence `issues: write` in the caller); afterwards as the App. A failed run every 15 minutes would send notifications forever; a green run with an annotation does not. The cost is that a misconfigured repository is quiet apart from the annotation, so set `tracking-issue`.

## The sandbox mode

`python -m darkfactory.orchestrate --routing <policy>` routes each run through the policy. The Codex entry of the permission profile names the sandbox (`read-only` or `workspace-write`), and the executor always writes `-s <mode> -c approval_policy=never`; `assert_codex_argv` refuses every bypass flag. The workflow adds no flag of its own. In the example policy the `delivery` profile for Codex is `approved: false` until the maintainer decides ([routing.md](routing.md)); until then Codex is skipped and the issue is held. Nothing in the workflow edits the policy.

## How Codex gets its key

The orchestrator withholds `CODEX_API_KEY` from every subagent. The `executor` step is the only step that has it in its environment: it runs `printenv CODEX_API_KEY | codex login --with-api-key` and then the orchestrator. The login stores the key in the runner user's Codex home. Consequences, stated plainly:

* On a GitHub-hosted runner the VM is destroyed after the job. A final always-run step runs `codex logout` and `gh auth logout`. On a self-hosted runner that step matters more.
* A subagent runs as the same user, so under `workspace-write` (which can read the filesystem) it could read that file. The sandbox limits writes and network access, not reads. This is weaker than the key-in-a-local-proxy design that `openai/codex-action` uses. It is **a maintainer decision** whether that is acceptable; the alternative is to adopt that action's proxy approach, which is not done here.
* The App token is stored the same way (`gh auth login --with-token`, then `gh auth setup-git`) rather than exported as `GH_TOKEN`, because Codex removes variables whose names contain `KEY`, `SECRET` or `TOKEN` from the commands it runs ([Codex configuration, `shell_environment_policy`](https://developers.openai.com/codex/config-advanced)) and `git push` and `gh` inside the sandbox would otherwise have no credential. The token is an installation token for one hour, limited to the four permissions above, and is revoked when the job ends. Whether `gh auth login --with-token` accepts an installation token has **not** been tried; the first dry-run dispatch will show it.
* Pushes carry the App's bot identity: `git config` sets `<slug>[bot]` and `<id>+<slug>[bot]@users.noreply.github.com`. There is no personal token anywhere.

## Concurrency

One group per board, `dark-factory-board-<owner>-<board>`, with `cancel-in-progress: false`, set once in the reusable workflow. A second run waits for the first. GitHub keeps at most one **pending** run per group and replaces an older pending run with a newer one, so a burst of issue events can drop some runs; the next event or the 15-minute poll recovers them, since every run reads the whole board. Two things hold the line against two runs working one issue: the group (one run at a time per board) and the orchestrator's own run marker, which makes a Ready issue with a started marker the next attempt and leaves an In Progress issue alone ([orchestrate.md](orchestrate.md#state-on-the-board)). Limits:

* Concurrency groups are per repository. Two repositories that both drive board 13 do not share a group. Drive each board from one repository only; the marker still protects an issue but is not a lock.
* The caller must not define a `concurrency:` of its own: a caller and a called workflow with the same group name deadlock. The template has none and the invariant test checks that.

## Dry run

`dry-run: true` (the default of a manual dispatch) prints the queue and runs `orchestrate --dry-run`, which validates, routes and shows what would be dispatched, the provider and model included, and writes nothing to the board. It still needs `CODEX_API_KEY` because the router checks that Codex is logged in before it will choose it. Local equivalents, with real output in the issue comment:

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
| Unit tests: preflight names missing tools and secrets, Blocked comment, report once, self-test records the exact failure | local, `python -m unittest discover -s tests -t .` |
| Invariants parsed from the workflow text and, when PyYAML is installed, from the parsed YAML: no `pull_request` trigger and no `gh pr create`, no bypass string, one concurrency group keyed by the board with `cancel-in-progress: false`, `CODEX_API_KEY` only in the `executor` step's env, permissions declared, actions pinned, only named secrets | local |
| `actionlint` | **not run**: the tool was not installed and nothing was downloaded |
| A run on a GitHub runner (dispatch, event, poll, App token, push as the App, sandbox self-test) | **not run** |

## What is protected

Creating the secrets, the App, its permissions or the ruleset bypass; approving the Codex `delivery` profile; deciding `relax-userns-restriction`; accepting that the Codex key sits in the runner's Codex home for the job. The workflow stops at a Blocked report for a missing secret and does none of these. It also never merges, tags, releases or deletes, never opens a pull request and never sets Done.
