# Surveying an organisation for adoption

How to record what every repository of an organisation lacks before the [adoption kit](adopt.md) is used on it, and what the first survey found. The survey is read-only: it issues `GET` requests only, lists secrets and variables by name only and changes nothing in any repository.

**The per-repository table is not committed here.** This repository is public and an organisation's repository and workflow names can be private. The full table (names, workflow file names, each requirement) is written to a local file by whoever runs the survey; what is committed is the method and the findings **by count**.

## Method

```
gh api --paginate orgs/ORG/repos --jq '.[].full_name' > repos.txt
while read -r r; do python -m darkfactory adopt check "$r" --json > "survey/${r//\//_}.json"; done < repos.txt   # exit 1 or 2 is expected
gh api orgs/ORG/installations                      # which Apps, with which permissions and repository selection
gh api orgs/ORG/actions/permissions                # enabled_repositories, allowed_actions, sha_pinning_required
gh api orgs/ORG/actions/runner-groups              # runner groups and the repositories they serve
gh api orgs/ORG/actions/runners                    # registered organisation runners
```

The table has one row per repository with these columns, each a PASS, a FAIL or an UNKNOWN taken from `adopt check`:

| Column | Source |
| --- | --- |
| default branch, visibility, archived | `GET /repos/{r}` |
| Actions, SHA pinning | `actions-enabled`, `sha-pinning` |
| rulesets, classic protection | `ruleset-bypass`, `classic-protection` (the number of rulesets comes from `GET /repos/{r}/rulesets`) |
| existing workflows | the file names in `.github/workflows` (names only) |
| caller | `caller-workflow` |
| App installed, App permissions | `app-installed`, `app-permissions` |
| App id, App key, Codex key | `app-id`, `app-private-key`, `codex-key` (secret or variable present **by name**, organisation visibility honoured) |
| runner | `runner` |
| lacks | the requirements that are not PASS, which map one to one to the steps in [adopt.md](adopt.md) |

## First survey: a private organisation with 46 repositories (10 December 2026)

Run with the maintainer's own `gh` login (organisation owner on the repositories). Nothing was changed.

| Finding | Count |
| --- | --- |
| repositories (all private, none archived, default branch `main`) | 46 |
| Actions enabled for the repository | 1 of 46 (the organisation policy is `enabled_repositories: selected`) |
| organisation requires actions to be pinned to a full commit SHA | yes, so `sha-pinning` fails for 46 of 46 while DarkFactory's `drive-board.yml` pins by version tag |
| classic branch protection on the default branch | 0 of 46 |
| repositories with a ruleset | 5 of 46, each blocking only deletion and non-fast-forward (plus Copilot review): none blocks a direct push, **no ruleset bypass is needed anywhere** |
| repositories with existing workflows | 2 of 46 (44 have none) |
| caller workflow on the default branch | 0 of 46 |
| the `guiced-agent-automation` App installed | 46 of 46 (installation selection `all`) |
| installation has Organization Projects **write** | 0 of 46: the installation has **read**, and the workflow requests write for board status changes |
| `DARK_FACTORY_APP_ID` and `DARK_FACTORY_APP_PRIVATE_KEY` found by name | 0 of 46 |
| `CODEX_API_KEY` reaches the repository (organisation secret, visibility private) | 46 of 46 |
| self-hosted runners | 0 registered; one runner group is limited to a single repository and has no runner; the factory would run GitHub-hosted |
| read errors (UNKNOWN) | 0: the maintainer's login could read rulesets, protection, secrets, installations and runners |

So the first adoption steps for that organisation are organisation-wide rather than per repository: allow Actions for the repositories (selected-repositories policy), settle the SHA-pinning policy (switch it off, or pin `drive-board.yml` to SHAs and use that commit as the ref), raise the App's Projects permission to read and write and approve it, and create the App key and id once at organisation level. Each is a protected maintainer action with its revert in [adopt.md](adopt.md).
