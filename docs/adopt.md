# Adopting the dark factory in a repository

[DarkFactory#16](https://github.com/GuicedEE/DarkFactory/issues/16). A repository adopts the factory by running one command locally and then letting its maintainer do a short list of **protected** steps. After that GitHub Actions is the repository's default runtime: [the reusable workflow](actions.md) drives the board on issue events and a 15-minute poll, acts as the GitHub App and pushes directly to the default branch under the [delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md).

Two commands, both in [`darkfactory/adopt.py`](../darkfactory/adopt.py), standard library only:

| Command | What it does | Writes |
| --- | --- | --- |
| `python -m darkfactory adopt init TARGET_DIR` | writes the adoption files into a checkout of the adopting repository | files below `TARGET_DIR` only. It never runs git, never pushes, never calls the API |
| `python -m darkfactory adopt check OWNER/REPO` | reports each requirement as PASS, FAIL (with the exact fix) or UNKNOWN | nothing: it only issues `GET` requests |

`python -m darkfactory init` and `check` (without the word `adopt`) are the same commands, and `pyproject.toml` declares a `darkfactory` console script for them. The commands read `templates/` and `docs/routing.example.json` from the DarkFactory checkout, so run them from a checkout (`python -m darkfactory ...`, or `pip install -e .` there); a copy of the package alone cannot find them. The console script was **not installed or run** while writing this; the module form was.

**Nothing in this document is done by the kit.** Every step marked **PROTECTED** installs, creates or changes something in the adopting repository or its organisation, is the maintainer's, and has its revert beside it. The factory stops at a Blocked report instead of doing any of them.

## 1. Write the files (local, safe)

```
git clone https://github.com/OWNER/REPO.git            # your own checkout of the adopting repository
python -m darkfactory adopt init REPO --board 7 --board-owner OWNER --tracking-issue 1 \
    --darkfactory-ref <commit SHA of DarkFactory> --repo OWNER/REPO [--secret-convention guiced-agent]
```

| Written | Purpose |
| --- | --- |
| `.github/workflows/dark-factory.yml` | the caller ([templates/dark-factory-caller.yml](../templates/dark-factory-caller.yml)) with `board`, `board-owner`, `tracking-issue`, the pinned `uses: ...@REF` and `darkfactory-ref`, `runner-labels` and the secret mapping filled in |
| `.github/ISSUE_TEMPLATE/dark-factory.md` | an issue template with the sections the [board validator](validate.md) and the subagent expect |
| `factory/routing.json` | starter [routing policy](routing.md) built from [routing.example.json](routing.example.json): Claude is unavailable (`providers.claude.enabled: false`), every role routes to Codex models, and the Codex `delivery` profile is `approved: false` |
| `factory/plan.json` | an empty [operator plan](orchestrate.md#the-plan-file); an issue is held until the plan gives it allowed paths and a push mode |
| `factory/README.md` | the board variables, the names the workflow gets, the pause switch and what the maintainer still does |
| `factory/.adopt-manifest.json` | the SHA-256 of each generated file as written, so a re-run can tell an edited file from an untouched one |

Options: `--board N` (project number; without it the caller says `board: 0`, which the drive refuses), `--board-owner O` (default: the owner of `--repo`), `--tracking-issue N`, `--darkfactory-ref SHA` (a full 40-character commit SHA of DarkFactory, written to both `uses:` and `darkfactory-ref:`; default: the SHA the shipped template is pinned at; init refuses anything else unless `--allow-unpinned` is given, which accepts a branch or tag with a warning because an organisation that requires SHA pinning will refuse it), `--allow-unpinned`, `--darkfactory-repo`, `--runner-labels a,b,c`, `--repo OWNER/REPO` (wording only), `--secret-convention`, `--secret-map`, `--force`, `--dry-run`.

- **Idempotent.** Run it again with the same options and every file is `unchanged`; nothing is written and no timestamp moves. Line endings are normalised, so a CRLF checkout still counts as unchanged.
- **An edited file is never overwritten.** A file that differs from what init would write and from the hash it recorded (so someone edited it, or init never wrote it) is reported `skipped` and kept. `--force` replaces it. A file that is exactly as generated but whose options changed (a new `--board`) is `updated`.
- **`--dry-run`** prints `would create`, `would update`, `would skip` or `unchanged` for each file and writes nothing.
- The generated caller is checked with `python -m darkfactory.actions check --caller` before it is written. The check accepts the secret and variable names you map and nothing else.

Review the diff, then commit and push the files yourself (init never runs git). The caller only starts scheduled runs from the **default branch**, so it must be merged there.

### Secret and variable names

The reusable workflow takes three inputs. A repository maps each to whatever name it really has:

| Workflow input | Default source | `--secret-convention guiced-agent` (DevelopmentSuite) |
| --- | --- | --- |
| `DARK_FACTORY_APP_ID` | `secrets.DARK_FACTORY_APP_ID` | `vars.GUICED_AGENT_APP_ID` (a variable; the client id is not secret) |
| `DARK_FACTORY_APP_PRIVATE_KEY` | `secrets.DARK_FACTORY_APP_PRIVATE_KEY` | `secrets.GUICED_AGENT_APP_PRIVATE_KEY` |
| `CODEX_API_KEY` | `secrets.CODEX_API_KEY` | `secrets.CODEX_API_KEY` |

`DARK_FACTORY_APP_ID` keeps its name, but its value is the GitHub App's **client id** (`Iv...`, shown on the App's settings page), not the numeric App id: the workflow hands it to the `client-id` input of `actions/create-github-app-token` (the `app-id` input is deprecated). DevelopmentSuite's variable `GUICED_AGENT_APP_ID` already holds a client id.

Override one input with `--secret-map NAME=secrets.X`, `NAME=vars.X` or `NAME=X` (a bare name is a secret); it is repeatable and applies on top of the convention. The caller then reads, for example, `DARK_FACTORY_APP_ID: ${{ vars.GUICED_AGENT_APP_ID }}`. The adoption check reads that mapping from the caller on the default branch and looks for those names.

## 2. The protected steps

Do them in this order; each can be undone as shown. `python -m darkfactory adopt check OWNER/REPO` shows which are still open. Nothing here is done by the kit or the factory.

### 2.1 PROTECTED: install the GitHub App

The App is `guiced-agent-automation` (id `6007437`), owned by the GuicedEE organisation. An **organisation owner** installs it:

1. Open `https://github.com/apps/guiced-agent-automation` and choose Install (or, for an organisation that has it, Organisation settings > GitHub Apps > guiced-agent-automation > Configure).
2. Choose the organisation, then **All repositories** or **Only select repositories** and add the adopting repository.
3. The installation needs these permissions, which the workflow also asks for explicitly (`permission-*` inputs), so the token is never broader:

| Permission | Level | Used for |
| --- | --- | --- |
| Repository Contents | read and write | the direct push to the default branch |
| Repository Issues | read and write | evidence comments, Blocked comments, the status comment |
| Repository Metadata | read | mandatory |
| Organisation Projects | **read and write** | board status changes |
| Repository Actions | read and write (optional) | the successor run is dispatched as the App; without it `github-actions[bot]` dispatches |
| Repository Administration read and organisation Self-hosted runners read (optional) | read | `runner-mode: auto` can see whether a self-hosted runner is online; without them it falls back to GitHub-hosted |

It needs no pull-request, workflow, administration-write or secrets permission. Changing the App's permissions is a change to the App, then an owner approves the new permissions on the installation.

Revert: Organisation settings > GitHub Apps > Configure > remove the repository from the list, or Uninstall. The factory then reports Blocked for the missing token and starts nothing.

If the App is not installable on the target organisation (a private App can only be installed on its owner's account), making it public or creating a second App is a maintainer decision this kit does not take.

### 2.2 PROTECTED: create the secrets and the App client id variable

| Name (default convention) | Kind | Where it comes from |
| --- | --- | --- |
| `DARK_FACTORY_APP_ID` | variable or secret | the App's **client id**, from the App's settings page |
| `DARK_FACTORY_APP_PRIVATE_KEY` | secret | a private key generated in the App's settings (a `.pem`) |
| `CODEX_API_KEY` | secret | the existing organisation secret, shared with the repository |

```
gh secret set DARK_FACTORY_APP_PRIVATE_KEY --repo OWNER/REPO < path/to/private-key.pem
gh variable set GUICED_AGENT_APP_ID --repo OWNER/REPO --body <the App's client id>      # only where the caller maps the id to a variable
# the organisation's CODEX_API_KEY, when its visibility is "selected": add the repository without touching the value
gh api -X PUT /orgs/OWNER/actions/secrets/CODEX_API_KEY/repositories/$(gh api repos/OWNER/REPO --jq .id)
```

An organisation secret whose visibility is `private` reaches private repositories only; `selected` only the repositories listed. The checker treats an organisation secret that excludes the repository as **not visible**.

Revert: `gh secret delete NAME --repo OWNER/REPO`, `gh variable delete NAME --repo OWNER/REPO`, and `gh api -X DELETE /orgs/OWNER/actions/secrets/CODEX_API_KEY/repositories/<repository id>` for a shared organisation secret. A repository without them gets a Blocked report, not a failing loop.

### 2.3 PROTECTED: let the App push to the default branch (the ruleset bypass)

**This is a deliberate exception.** The suite's [guardrails](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-GUARDRAILS.md) advise keeping the App out of ruleset bypass lists. The factory's delivery is a direct push to the default branch, so where a ruleset requires a pull request (or checks) the App needs an explicit way through. Where the default branch has **no** protection nothing is needed.

Precedent: in DevelopmentSuite on 10 December 2026 the maintainer added the App (actor id `6007437`, type Integration) as a bypass actor, mode **Always**, to the two rulesets that require pull requests (`28472905`, `28468537`) and left ruleset `10006890` (it blocks only deletion and non-fast-forward) with **no** bypass. `python -m darkfactory adopt check GuicedEE/DevelopmentSuite` reads exactly that back.

By hand, for each ruleset that applies to the default branch and contains `pull_request`, `required_status_checks`, `update`, `required_signatures`, `merge_queue`, `required_deployments`, `code_scanning` or `workflows`:

1. `https://github.com/OWNER/REPO/settings/rules` > the ruleset > **Bypass list** > **Add bypass** > choose the `guiced-agent-automation` App > mode **Always allow**. (Mode "For pull requests only" does not let a direct push through, and the checker fails it.)
2. Save. Do **not** add the App to a ruleset that only blocks deletion or force pushes: those stay unbypassable.

An organisation-level ruleset is changed in the organisation's settings and covers every repository it targets; weigh that before using it.

API form (not exercised by this issue; the web form is the documented path). `bypass_actors` replaces the whole list, so read it first and send the existing actors too, and keep the saved copy for the revert:

```
gh api repos/OWNER/REPO/rulesets/ID --jq .bypass_actors > bypass-before.json        # the revert state
# then PUT .../rulesets/ID with {"bypass_actors": [ ...the existing actors..., {"actor_id": 6007437, "actor_type": "Integration", "bypass_mode": "always"} ]}
```

**Revert:** remove the App from the bypass list (UI), or PUT the saved `bypass-before.json` back as `bypass_actors`. The next push by the factory is then refused by the ruleset and the issue is reported Blocked.

Classic branch protection: in the protection rule, add the App under "Allow specified actors to bypass required pull requests" (or the push allow list). Required status checks cannot be bypassed by a direct push; move that rule to a ruleset with the App as bypass actor. Revert: remove the App from that list.

### 2.4 PROTECTED: Actions enabled and allowed

Repository Settings > Actions > General: Actions must be allowed, and when allowed actions are restricted to a list it must include `actions/checkout`, `actions/setup-python`, `actions/setup-node`, `actions/create-github-app-token` and the DarkFactory reusable workflow (the checker notes this; it does not check the list).

An organisation policy can override the repository: with `enabled_repositories: selected` only the listed repositories may run Actions at all (Organisation settings > Actions > General > Policies), and a repository that is not listed shows `enabled: false`. Add the repository there. Separately, **`Require actions to be pinned to a full-length commit SHA`** (`sha_pinning_required`) makes every `uses:` that is not a 40-character SHA fail. DarkFactory's `drive-board.yml` pins its four actions to commit SHAs ([DarkFactory#17](https://github.com/GuicedEE/DarkFactory/issues/17), [Refreshing the pins](actions.md#refreshing-the-pins)), so the factory can run under that policy when the caller's `uses:` and `darkfactory-ref` are a DarkFactory commit SHA at or after that change; an older `--darkfactory-ref` still fails the `sha-pinning` check. Whether GitHub applies the policy to the actions inside a called reusable workflow was not exercised. Revert: put the settings back.

### 2.5 PROTECTED: approve the Codex delivery profile

`factory/routing.json` ships with the Codex `delivery` profile `approved: false` because Codex has no command allow-list and its network access is all or nothing ([routing.md](routing.md)). Until a maintainer sets it to `true` in a commit, every delivery route is skipped and the factory reports Blocked. Revert: set it back to `false`.

### 2.6 Runners (optional, PROTECTED)

By default the job runs on `ubuntu-latest`. To use your own machine:

1. Register a self-hosted runner (Settings > Actions > Runners > New self-hosted runner, or an organisation runner group that includes the repository). Put the [toolchain](actions.md#the-toolchain-a-self-hosted-runner-needs) on it. Prefer ephemeral runners.
2. Choose its labels, for example `["self-hosted","linux","x64"]`, or a dedicated label such as `dark-factory`, and set them either as `--runner-labels` in the caller or as the organisation or repository variable `DARK_FACTORY_RUNNER_LABELS`.
3. `runner-mode: auto` (default) uses it when an online runner carries every label and otherwise falls back to GitHub-hosted; `self-hosted` never falls back; `hosted` never uses it. See [Choosing the runner](actions.md#choosing-the-runner).

An organisation runner group limited to other repositories does not serve this one; add the repository to the group.

Revert: remove the labels, set `runner-mode: hosted`, or remove the runner. With no runner registered the factory is "GitHub-hosted only", which the checker reports as a pass with a note.

### 2.7 Merge the caller

Commit the files from step 1 to the default branch yourself. Revert: delete `.github/workflows/dark-factory.yml` (or disable the workflow in the Actions tab). No further event or poll then starts anything.

## 3. Check it

```
python -m darkfactory adopt check OWNER/REPO [--json] [--secret-convention guiced-agent] [--runner-labels self-hosted,linux] [--require-self-hosted]
python -m darkfactory adopt check path/to/checkout --repo OWNER/REPO
```

Exit code **0** when everything passes, **1** when any requirement fails, **2** when nothing fails but something could not be decided (UNKNOWN). `--json` prints `{target, repository, default_branch, ok, exit_code, counts, checks: [{id, status, detail, fix?, note?}]}`. Only `GET` requests are made. Secrets and variables are listed by **name**; a variable's value is dropped at once and no secret value is ever requested.

| Check id | PASS means | FAIL (named, with the exact fix) | UNKNOWN |
| --- | --- | --- | --- |
| `default-branch` | the repository is readable, not archived and has a default branch | archived, or no default branch | the repository cannot be read by this token |
| `actions-enabled` | `GET /repos/{r}/actions/permissions` says enabled | Actions is disabled (the fix names the organisation policy when it is `selected` or `none`) | the setting cannot be read |
| `sha-pinning` | the repository does not require actions to be pinned to a full commit SHA, or it does and the caller's `uses:` ref and every `uses:` in `drive-board.yml` at that ref are full SHAs | pinning is required and the caller ref or an action in `drive-board.yml` is not a full SHA | the Actions settings, or `drive-board.yml` at the ref, cannot be read |
| `caller-workflow` | `.github/workflows/dark-factory.yml` is on the default branch, calls `drive-board.yml` and passes the caller invariants | missing, not calling the drive, or breaking an invariant | the file cannot be read; a local-only file (a directory target without `--repo`) is never a pass |
| `ruleset-bypass` | no active ruleset that applies to the default branch blocks a direct push, or every one that does lists the App (`6007437`, Integration) as bypass actor `always` | a blocking ruleset without that actor, named with its id | **the token cannot read rulesets** (or their bypass lists): "unknown: needs permission", never a pass |
| `classic-protection` | no classic protection, or none that blocks the App | required reviews without an App bypass, required status checks, a push restriction without the App, a locked branch | protection cannot be read |
| `app-installed` | the App is installed on the organisation (all repositories, or the repository is selected) and not suspended | not installed, suspended, or selected repositories without this one | `GET /orgs/{o}/installations` is not readable (an organisation owner can), or a selected-repositories installation cannot be listed by this token |
| `app-permissions` | the installation has Contents write, Issues write, Metadata read, Organization Projects write | a permission is lower than needed | permissions not reported |
| `app-id`, `app-private-key`, `codex-key` | the name exists as a repository secret or variable, or as an organisation one whose visibility reaches the repository | not found, or the organisation one excludes the repository | the lists cannot be read |
| `runner` | an online runner carries the labels, or no runner is registered ("GitHub-hosted only": passes with a note), or runners exist but `auto` falls back to hosted | only with `--require-self-hosted` and no online runner carries the labels | neither the repository nor the organisation runner list can be read |

The lists the checker needs and the permission each takes: rulesets, branch protection, Actions settings, secrets and variables and runners need repository **Administration: read** (or admin access); the organisation installations need an organisation owner; the caller file needs Contents: read. A token without them yields UNKNOWN for that requirement, not a pass.

## 4. The pause switch

Pause the board at any time: set the repository variable `DARK_FACTORY_PAUSED` to `true`, **or** label the tracking issue `factory-paused`. The issue in flight finishes, nothing new starts, and the run ends `paused` ([Keeping the board moving](actions.md#keeping-the-board-moving)). Resume by removing the label or setting the variable to anything but `true`. These are maintainer actions; setting or removing them is the whole interface. To stop entirely, disable the workflow in the Actions tab or revert step 2.7.

## 5. What stays protected

The factory never does, and stops at a Blocked report for: release, publication, deployment, deletion, secrets, branch protection and rulesets, history rewrite, installing or changing the App and its permissions, registering or removing runners, creating variables or labels, approving the Codex `delivery` profile, the Actions policies and accepting terms. The bypass only lets the App make an ordinary fast-forward push to the default branch; force pushes and deletion stay blocked wherever a ruleset blocks them without a bypass, and the factory's own checks refuse bypass flags and `gh pr create` in every workflow file.

## 6. Taking a repository out again

In reverse order: delete the caller (2.7), remove the runner labels (2.6), remove the App from the ruleset bypass lists (2.3), delete the secrets and variables (2.2), remove the repository from the App installation (2.1). The generated `factory/` files and the issue template are ordinary files and can be deleted.

## What is verified

| Check | Result |
| --- | --- |
| `init` on a scratch directory writes the six files; a second run changes nothing (bytes and timestamps); edited and foreign files are kept without `--force`; `--force`; `--dry-run`; both secret conventions and `--secret-map`; CRLF checkouts; no process is started | local, `python -m unittest discover -s tests -t .` |
| The generated routing policy loads through `darkfactory.router.load_policy`; the generated caller passes `check_caller` | local |
| The checker on fixtures: every requirement as PASS, FAIL and UNKNOWN, rulesets with and without the App (modes, actor types, conditions, enforcement), no ruleset permission, classic protection cases, organisation secret visibility, variables, runners, exit codes, JSON, no value in the report | local, fake client, no network |
| The checker against a real repository | run read-only against `GuicedEE/DevelopmentSuite`; the output is on the issue |
| The ruleset API form, the console script, a run of the generated caller on a runner, `GET /orgs/{o}/installations` for a selected-repositories installation | **not exercised** |

Surveying an organisation is documented in [adoption-example.md](adoption-example.md).
