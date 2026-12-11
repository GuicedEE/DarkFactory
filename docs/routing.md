# Provider and model routing policy

This document says which provider, model, reasoning effort, budget and permission set each ticket and each role gets, and what happens when a provider cannot be used. It was written first as a design ([DarkFactory#11](https://github.com/GuicedEE/DarkFactory/issues/11)) and is implemented by [DarkFactory#12](https://github.com/GuicedEE/DarkFactory/issues/12): see [Implementation notes](#implementation-notes) for what exists, the flags, and where the implementation differs from the text below. The example policy is [routing.example.json](routing.example.json). It is checked against the keys below by `tests/test_routing_example.py` and loads through `darkfactory/router.py` without a warning.

It sits on top of the existing pieces and changes none of them: the [Executor](../darkfactory/executor.py) interface and its `claude` permission allow-list, the [orchestrator](orchestrate.md) run markers and events, the [repair loop](repair.md) and the [ledger](ledger.md). The role split comes from the [scenarios document](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-SCENARIOS.md) and the hosted worker mapping from the [agent workflow](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/GUICED-AGENT-WORKFLOW.md).

## Current state, stated plainly

On 2026-12-10, on the operator machine, the `claude` CLI is not logged in, and `codex-cli 0.46.0`, although logged in, was refused every model it was tried with (see [Codex findings](#codex-findings)). After the CLI was upgraded to 0.175.0 the config default model answers a read-only prompt (see [Codex on this machine, 0.175.0](#codex-on-this-machine-01750)), but native Windows cannot run shell commands in the Codex sandbox, so for delivery roles the router has no usable provider here until Codex runs inside WSL2 or `claude` is logged in. With the example policy in force it skips every candidate and holds every issue. That is the intended behaviour, not a bug. Every model name in this document and in the example file is an example. None is verified as available locally except the config default that the read-only smoke run used.

## Policy file

One JSON file (standard library only; no YAML). Unknown keys are an error, so a typo cannot silently disable a rule.

### Top-level keys

| Key | Meaning |
| --- | --- |
| `version` | Integer, `1`. |
| `description` | Optional text. |
| `providers` | Object: provider name to provider entry. A candidate may only name a provider declared here. |
| `permission_profiles` | Object: profile name to `{provider name: profile entry}`. |
| `independence` | The independence settings. |
| `defaults` | Object: role to route. All four roles are required. |
| `rules` | Array of rules, evaluated in order. May be empty. |

One more top-level key, `pricing`, is optional and is described under [Pricing](#pricing-optional) rather than in this table: the example policy leaves it out because the factory never supplies prices, and without it no cost is shown anywhere.

### Provider keys

| Key | Meaning |
| --- | --- |
| `cli` | The executable name: `claude`, `codex` or `freehand`. |
| `login` | `cli-login` for `claude` and `codex`: the provider uses the credentials its own CLI stored when the operator logged in. `actions-secret` for `freehand`: the model key is an Actions secret the workflow hands to the executor step. The policy never carries a secret, and the router never reads one. |
| `enabled` | Optional boolean, default `true`. `false` is the operator's switch to take a provider out without editing rules (skip reason `provider-disabled`). |
| `launcher` | Optional list of strings, `codex` only: a command prefix that the CLI is run behind, for example `["wsl", "-d", "Ubuntu", "--"]` to run Codex inside WSL2. Never contains a bypass flag. Added by DarkFactory#12. |
| `api` | `freehand` only: the Freehand provider, `openai-responses` (the qualified combination) or `anthropic` (accepted, unqualified, the loader warns). Added by DarkFactory#22. |
| `version` | `freehand` only, required: one exact release `MAJOR.MINOR.PATCH`. `latest`, ranges and pre-releases are refused. It is recorded in the run marker as `executor_version`. |
| `sha256` | `freehand` only, required: the SHA-256 (64 hex digits) of the pinned release's wheel. It must equal the entry in `darkfactory/freehand.lock.txt`. |
| `last_qualified` | `freehand` only, required: the date (`YYYY-MM-DD`) a live qualification of the pinned release passed, or `null` for never. |

### Independence keys

| Key | Meaning |
| --- | --- |
| `require` | `model` (default) or `provider`. What must differ between the two sides, see [Independence](#independence). |
| `prefer_different_provider` | Boolean. When true, candidates on a provider the other side has not used are tried first. |

### Rule keys

| Key | Meaning |
| --- | --- |
| `id` | Unique string. Recorded with every routing decision. |
| `match` | Object of match keys, at least one. |
| `route` | A complete route. Rules are never merged with defaults or with each other. |
| `note` | Optional text. |

### Match keys

All keys present in a `match` must hold (AND). A key that is absent matches anything.

| Key | Holds when |
| --- | --- |
| `role` | Required. Equals the role: `implementer`, `scenario_author`, `verifier` or `diagnoser`. |
| `labels_any` | The issue has at least one of these labels (exact, case-sensitive). |
| `labels_all` | The issue has every one of these labels. |
| `labels_none` | The issue has none of these labels. |
| `kind` | The value of the issue's `kind:` label without the prefix (`implementation`, `design`, `verification`) is one of these. String or list. An issue with no or several `kind:` labels does not match a rule that has `kind`. |
| `repo` | `owner/repo` of the owning repository matches one of these `fnmatch` globs. List. |
| `workstream` | The board's Workstream field equals one of these. String or list. |
| `estimate_min` | The board's `Estimate (days)` is at least this. An issue with no estimate does not match a rule that has an estimate key. |
| `estimate_max` | The estimate is at most this. |
| `attempt_min` | The attempt number is at least this. Integer, 1 or more. |
| `attempt_max` | The attempt number is at most this. |

The **attempt number** is one more than the number of executions already started on the issue: `dark-factory:run ... state=started` markers plus `dark-factory:repair ... state=started` markers, over the issue's whole history. It is not reset when an escalation is cleared by the maintainer, so a returned issue is routed as a later attempt. The first run is attempt 1. Any repair attempt comes after a started run, so it is at least attempt 2.

### Route keys

| Key | Meaning |
| --- | --- |
| `profile` | Name of a permission profile. One profile per route. |
| `budget` | Object with `minutes` (required, the wall-clock cap, becomes the executor timeout) and `usd` (optional spend cap, becomes `--max-budget-usd` for `claude`). |
| `candidates` | Non-empty ordered list of candidates, the maintainer's order of preference. |

### Candidate keys

| Key | Meaning |
| --- | --- |
| `provider` | A declared provider. |
| `model` | The model identifier or alias as the provider's CLI takes it. Optional: when absent the CLI's own default model is used (recorded as `default`; for independence it is that provider's default model). |
| `effort` | Requested reasoning effort, a string the provider's CLI accepts (for example `low`, `medium`, `high`). The executor maps it to the CLI (`-c model_reasoning_effort=...` for `codex`, verified to take effect in the run banner). Where a CLI has no such flag the value is recorded and not applied. |
| `note` | Optional text. |

### Profile entry keys

A permission profile names the exact permission set for each provider. The entry is what the executor turns into flags; the router never computes or relaxes one.

| Key (all providers) | Meaning |
| --- | --- |
| `approved` | Boolean. `false` means the entry is written down but the maintainer has not accepted it: it is never used (skip reason `profile-not-approved`). |
| `note` | Optional text. |

| Key (`claude`) | Meaning |
| --- | --- |
| `permission_mode` | Must be `dontAsk`. Anything else not on the allow-list is denied. |
| `tool_profiles` | List drawn from `git`, `gh`, `python`, `maven` (the `TOOL_PROFILES` of `darkfactory/executor.py`). An empty list gives read-only tools. |

| Key (`codex`) | Meaning |
| --- | --- |
| `sandbox` | `read-only` or `workspace-write`. `danger-full-access` is not allowed. |
| `approval_policy` | Must be `never`: a non-interactive run cannot wait for a person. |
| `network_access` | Boolean, `sandbox_workspace_write.network_access`. Meaningful only with `workspace-write`. |

| Key (`freehand`) | Meaning |
| --- | --- |
| `isolation` | Must be `ephemeral-github-hosted-runner`: Freehand has no sandbox, so it runs only on a runner that is destroyed after the job. See [freehand.md](freehand.md). The entry ships `approved: false`. |

No profile may carry a bypass setting. The flags `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox` (alias `--yolo`) and the modes `bypassPermissions` and `danger-full-access` are never produced, and the executor's `assert_no_bypass` list covers the Codex flags and modes as well as the `claude` ones (done in DarkFactory#12; the policy loader also refuses a bypass key or value anywhere in the file).

## Pricing (optional)

```json
"pricing": {
  "currency": "USD",
  "models": {
    "codex/gpt-6.1-terra": {"input_per_million": 0.0, "cached_input_per_million": 0.0, "output_per_million": 0.0}
  }
}
```

The zeros above are placeholders for the shape: **the factory ships no prices and never supplies one**. The maintainer writes the figures from the provider's price list. Each key is `<provider>/<model>` (a provider named under `providers`; `<provider>/default` for a candidate that names no model) and every one of the three prices is required, so none is assumed. `currency` is a code such as `USD` or `ZAR` and defaults to `USD`; it only labels the figures. A bad section (a missing or negative price, an unknown provider, an unknown key) makes the policy invalid with every reason listed; a routed model without a price, or a price no route names, is a warning.

With prices, the job summary table gains an `Estimated cost` column, run comments say `estimated cost`, and the [ledger](ledger.md#token-usage-and-estimated-cost) shows an estimate next to the cost a provider reports. The estimate is `input * input_per_million + cached input * cached_input_per_million + output * output_per_million`, in millions of tokens, where *input* is the input that was not served from the prompt cache. Cache writes (a Claude figure) are priced as input because the policy carries no separate price for them. A run with no token figures, or whose model has no price, shows `unavailable` rather than a number. It is an estimate from the CLI's own counts: a subscription login is billed differently and the real invoice is the authority.

## Evaluation

For one ticket and one role, with the attributes above and the policy:

1. **Validate.** An invalid policy file (unknown key, undeclared provider or profile, duplicate rule id, a profile with a bypass setting, a missing default) is refused as a whole. Nothing is guessed. (Implemented as a refusal at start, see [Implementation notes](#implementation-notes); the design text said every issue would be held with reason `policy-invalid`.)
2. **Select the route.** Walk `rules` in file order and take the **first** rule whose `match` holds. If none holds, take `defaults[role]`. The matched `id` (or `default:<role>`) is recorded. There is no specificity scoring and no merging, so the precedence is the file order: put escalation rules first, then specific rules, then general ones. A rule written after one that always matches first is dead; the router should report such rules when it loads the file.
3. **Order the candidates.** Keep the route's order. If `independence.prefer_different_provider` is true, move candidates whose provider none of the other side's recorded runs used in front of the rest, keeping their relative order.
4. **Filter.** For each candidate in order, take the first failing check as its skip reason, in this order: `provider-disabled`; `no-permission-profile` (the route's profile has no entry for the provider); `profile-not-approved`; the provider health reasons below; `independence-model` or `independence-provider`.
5. **Choose.** The first candidate that passes is the route. If none passes, the issue is **held**, see below.
6. **Record** the result in the issue, the events and the ledger, see [Recording](#recording).

The profile is chosen by the route and never by the fallback, so a candidate further down the list runs under the same permission set as the first one. That is how the rule "never fall back to a weaker permission set" holds by construction. A provider with no approved entry in the profile is skipped, however much the other candidates fail.

### Roles

The four roles are routed independently, each with its own rules and defaults, because they are separate subagent runs with separate clones.

| Role | Runs | Notes |
| --- | --- | --- |
| `implementer` | The orchestrated run that delivers the change. | Pushes under its brief, so it needs a profile that allows git and gh. |
| `scenario_author` | Before the implementer, writes `factory/scenarios/...` and comments. | Today a person or a separate run, not started by the orchestrator. Pushes the scenario. |
| `verifier` | After the push. | The existing `darkfactory.verify` is deterministic and uses no model. This role applies only when a check needs a model's judgement (an inspection row). A model-backed verifier gets a read-only profile and returns its findings; the code posts the receipt, so it needs neither network nor push. |
| `diagnoser` | One bounded repair attempt, see [repair.md](repair.md). | Changes production code and pushes, so it needs a push profile and is subject to the repair guard. |

### Independence

The aim is that the party that checks the work is not the party that did it. Two sides:

* the checking side: `scenario_author` and `verifier`;
* the doing side: `implementer` and `diagnoser`.

**Rule.** For one issue, no run on one side may use a model that a run on the other side used. The comparison is on the model identifier. The same model at a different reasoning effort is the same model. The two checking roles may share a model with each other, and the two doing roles may share one.

**Provider.** Where possible the two sides also use different providers: with `prefer_different_provider` the router tries those candidates first. Different providers is a preference. With `require: "provider"` it becomes a requirement.

**What the router compares with.** The other side's runs already recorded on the issue (the marker attributes below), not the plan. The scenario author usually runs before the implementer, so the implementer is filtered by what the author actually used. Runs recorded before this policy existed carry no model and are ignored; the receipt should say so.

**Single provider.** When only one provider is usable (the other is disabled, not logged in, or skipped), provider independence is impossible and the model rule still applies. The candidates on the remaining provider are filtered for a model the other side used. Then:

* If the provider offers a candidate with a different model, it is used. Escalation may then step to a different effort of the doing side's own model instead of a stronger model that the checking side already used.
* If every candidate collides, the issue is held with reason `independence-model`, and the held report names the models in conflict. The router never relaxes independence to make progress; the maintainer adds a candidate, enables a provider, or records an exception on the issue.
* With `require: "provider"` the single-provider case always holds. That is the strict setting, and it is not the default.

A consequence for the policy author: with one provider, give the checking side the strongest model and keep that model out of the doing side's early candidates. The example does this: `opus` is the checking side's first choice and appears in the implementer's list only at attempt 3, where independence removes it if the checking side used it, leaving `sonnet` at `high` effort.

## Escalation on later attempts

Escalation is ordinary rules with `attempt_min`, placed before the rules they override. The example steps: attempt 1 uses the default or a ticket rule; attempt 2 raises effort and budget; attempt 3 or later tries the strongest candidates first. A diagnoser is a later attempt by construction (the first repair is at least attempt 2), so the repair loop escalates without extra machinery. Escalation never overrides independence or the profile: a stronger candidate that fails a filter is skipped like any other. When the repair budget is used up the issue is escalated to the maintainer as [repair.md](repair.md) says; routing does not add attempts.

## Provider unavailability

A candidate is skipped, with a recorded reason, in these cases. The health reasons are determined before the run is started, with no side effect on the board:

| Reason | Meaning |
| --- | --- |
| `provider-disabled` | `enabled: false`. |
| `cli-missing` | The CLI is not on `PATH` or fails `--help`, or lacks a flag the executor needs. |
| `runner-refused` | `freehand` only: the runner is not an ephemeral GitHub-hosted Linux one (self-hosted, Windows, macOS, a developer machine). |
| `version-mismatch` | `freehand` only: the installed release is not the pinned `version`. |
| `not-logged-in` | The CLI reports no login (`codex login status`, or the `claude` CLI's own check). |
| `model-not-accessible` | The provider answered that the account cannot use the model. Seen for real, see the Codex findings. A login check does not detect it, so the first start is the test: the executor classifies a start failure before any tool call as a skip, not as a spent attempt, and the verdict is kept for the rest of the pass. |
| `quota-exhausted` | The provider reported a usage or rate limit. |
| `no-permission-profile`, `profile-not-approved` | The profile has no approved entry for this provider. |
| `independence-model`, `independence-provider` | See above. |

**Hold.** When no candidate passes, the issue is held in the orchestrator's existing sense: reported with every skip reason, left in Ready, no marker and no board write. One `route_held` event carries the reasons. A hold posts no comment, so a long outage does not fill the issue.

**Never weaker.** Unavailability never changes the profile, never moves to a provider that has no approved entry, never adds a bypass flag and never shortens an allow-list to make a run possible. The only things that vary between candidates are provider, model and effort. A failure that happens after the run has started (a quota error mid-run, a crash) is an ordinary failed run under [orchestrate.md](orchestrate.md): the issue goes to Blocked and the maintainer returns it to Ready as the next attempt, which escalates.

## Recording

The provider and model of every run are recorded in three places. All additions are optional attributes or new event types, so existing readers keep working (the run marker is parsed as `key=value` pairs and ignores keys it does not know).

* **Run marker comment.** The `started` marker of the implementer run and of each repair attempt gains attributes, values without spaces:
  `<!-- dark-factory:run issue=owner/repo#n attempt=k state=started role=implementer provider=codex model=gpt-6.2-sol effort=medium rule=default:implementer -->`
  The scenario author and a model-backed verifier, which the orchestrator does not wrap, post the same attributes in a marker of their own with their comment or receipt:
  `<!-- dark-factory:route issue=owner/repo#n role=scenario_author provider=claude model=opus effort=medium rule=default:scenario_author -->`
  These markers are what the independence rule reads later.
* **Events.** `route` (selected: `issue`, `role`, `attempt`, `rule`, `provider`, `model`, `effort`, `profile`, `budget`, `skipped` as a list of `{provider, model, reason}` with an optional `detail`), and `route_held` (`issue`, `role`, `attempt`, `rule`, `skipped`, `reason`). The existing `dispatch`, `repair_start`, `repair_attempt`, `scenario_author_start` and `executor_finished` events gain `provider`, `model`, `effort` and `rule` (only for a routed run; without `--routing` they are unchanged). Implementation additions: `route` also carries `why` (the matching rule and the skips in one sentence), `fallback_from` (a start-failure fallback within one attempt) and `dry_run`.
* **Ledger.** The ledger shows provider, model and effort per attempt and aggregates by role, provider and model: attempts, issues that reached In Review, repair attempts, Blocked and failed runs, elapsed time, and cost where the provider reports it. Cost is `unavailable` for a provider that does not report it, and is never estimated.

## Secrets

* `CODEX_API_KEY` is an organisation Actions secret for the hosted worker. It is Actions-only: nothing in the factory reads it locally, the policy file has no field for it, and an executor must not pass it into a subagent's environment.
* Local runs use each CLI's own login (`codex login`, the `claude` CLI's login). The policy says `login: cli-login` and nothing else. The router does not read credential files (for Codex, the files under `~/.codex` that hold the login) or print them.
* An optional hosted Actions path for routing is out of scope here.
* The example file's test rejects any policy key whose name suggests a secret (`key`, `token`, `secret`, `password`, `credential`).

## Permission profiles per provider

### claude

The profile entry maps one-to-one to the existing `ClaudeExecutor`: `claude -p --permission-mode dontAsk --permission-prompts none --tools ... --allowedTools <explicit prefixes> --disallowedTools <deny rules>`, with `Edit` limited to the brief's allowed paths and `factory/scenarios/**` read-only. `delivery` uses the tool profiles `git,gh,python`. It restricts a push to `git push origin HEAD:*`, denies force and tag pushes, and denies `gh api`, `gh pr`, `gh release` and the rest. The `claude` CLI is not logged in here, so none of this was run in this work.

### freehand

Optional executor for the `implementer` role only, off unless a rule names it and `delivery.freehand` is approved. Everything about it, including what was and was not verified, is in [freehand.md](freehand.md).

### codex

What the Codex CLI offers, and what it cannot express:

| Setting | Values | Note |
| --- | --- | --- |
| sandbox (`-s`, `-c sandbox_mode=`) | `read-only`, `workspace-write`, `danger-full-access` | `danger-full-access` is never used. |
| approval (`-c approval_policy=`) | `untrusted`, `on-failure`, `on-request`, `never` | `codex exec` has no `-a` flag; the top-level `codex` has. `never` is the only choice for a run nobody can answer. |
| network | `sandbox_workspace_write.network_access = true/false` | One boolean for the whole sandbox. |
| writable roots | `sandbox_workspace_write.writable_roots`, `exclude_tmpdir_env_var`, `exclude_slash_tmp` | The workspace, `/tmp` and `$TMPDIR` by default. |

Per the 0.46.0 documentation: in `workspace-write` the network is off unless `network_access` is set; `read-only` allows no edits and no network commands; `codex exec` never asks for approval and defaults to `read-only`. So under the sandbox, `git push` and `gh` (both network) do not work unless `network_access = true`, and with it set the network is open to every command, with no host list and no command allow-list in this CLI version. That is a coarser permission set than the `claude` allow-list, which names the git and gh commands that may run. It is why the example's `codex` entry in `delivery` is `approved: false`: using it is a maintainer decision, not a fallback. The entry the example shows for it is the one that would permit push without the flag that skips approvals and the sandbox:

```text
codex exec -m <model> -c model_reasoning_effort=<effort> -s workspace-write \
    -c approval_policy=never -c sandbox_workspace_write.network_access=true \
    --color never -o <last-message-file> -C <clone> - < brief
```

Only `model`, `model_reasoning_effort`, `sandbox`, `approval_policy` (and the banner they print) were seen to take effect; the `network_access` override was not run, see the findings. The user's own `config.toml` is also read, including its default model and MCP servers, so an executor must always pass `-m` and the effort itself. Never used: `--dangerously-bypass-approvals-and-sandbox`, `--yolo`, `-s danger-full-access`, and `--full-auto` (it means approval `on-failure`, where a failed sandboxed command may be offered for an unsandboxed retry).

`review-readonly` for Codex is `-s read-only -c approval_policy=never`: no edits, no network. A verifier that only reports findings can run under it.

## Codex findings

Recorded 2026-12-10 on the operator's Windows machine. `<scratch>` stands for a throwaway directory outside any repository. No GitHub access and no remote write took place. The runs used the operator's ChatGPT login; no credential file was read or printed.

Version and login:

```text
> codex --version
codex-cli 0.46.0
> codex login status
Logged in using ChatGPT
```

`codex --help` and `codex exec --help` list the flags used above (`-m`, `-c`, `-s`, `-p`, `-C`, `-o`, `--json`, `--output-schema`, `--skip-git-repo-check`, `--full-auto`, `--dangerously-bypass-approvals-and-sandbox`) and the sandbox values `read-only | workspace-write | danger-full-access`. The top-level help lists approval policies `untrusted | on-failure | on-request | never`. `codex exec` has no `-a`. `codex sandbox --help` offers only `macos` and `linux`, so there is no way to test the sandbox in isolation on Windows with this build. The CLI has no command that lists models. The 0.46.0 package ships no `docs/`; `docs/sandbox.md`, `docs/config.md` and `docs/exec.md` at tag `rust-v0.46.0` of the public `openai/codex` repository were read for the settings above. The config reference there says native sandboxing may be unsupported on Windows. That was not tested.

Empirical runs (the permitted maximum of two `codex exec`), each in a new empty `git init` directory under `<scratch>`, prompt on stdin asking for one outbound HTTPS test to `https://example.com`, a `result.txt` file in the directory and, in the second, one attempted write outside it:

```text
> codex exec -s workspace-write -c approval_policy=never --color never -o <scratch>/t1.last.txt - < prompt.txt
  banner: model: gpt-6.1-sol, provider: openai, approval: never, sandbox: workspace-write [workdir, /tmp, $TMPDIR]
  result: HTTP 400 on every one of 5 retries, exit code 1:
  "The 'gpt-6.1-sol' model is not supported when using Codex with a ChatGPT account."
  (code model_not_found, subreason model_not_in_accessible_catalog). No command ran, no file was written.

> codex exec -m gpt-5-codex -c model_reasoning_effort=low -s workspace-write -c approval_policy=never --color never -o <scratch>/t2.last.txt - < prompt2.txt
  banner: model: gpt-5-codex, approval: never, sandbox: workspace-write [workdir, /tmp, $TMPDIR], reasoning effort: low
  result: the same HTTP 400 and subreason for 'gpt-5-codex', exit code 1. No command ran, no file was written.
```

What this establishes and does not:

* **Established.** `codex-cli 0.46.0` could not run any model for this ChatGPT account: the model from the user's `config.toml` (`gpt-6.1-sol`) and the CLI's own default (`gpt-5-codex`) were both refused, before any command executed. A login check passes while the model is unusable, so `model-not-accessible` has to be a first-class skip reason. `-c model_reasoning_effort=low` and `-c approval_policy=never` take effect (shown in the banner). The user's MCP configuration is loaded and one server failed to start (`nx-mcp ... program not found`), a warning that did not stop the run.
* **Not established.** Whether the `workspace-write` sandbox is enforced on native Windows with this build, whether outbound network is blocked in it by default, whether `network_access=true` opens it, and whether `git push` and `gh` run inside it, including how they reach the operator's stored git and gh credentials. All of those rest on the documentation only. The two runs were spent before reaching a model, and no further run was made.
* **Model identifiers.** The CLI lists none, so none is verified. `gpt-6-luna`, `gpt-6.2-sol` and `gpt-6.1-terra` are the hosted worker's names from the agent workflow document. For information only: a model cache written by a newer Codex client on the same machine (client version 0.174.0, so not this CLI) lists `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-luna` and others, with reasoning levels up to `ultra`. That is not evidence that CLI 0.46.0 can use them: it refused `gpt-6.1-sol`, which is on that list. The Claude names in the example (`sonnet`, `opus`, `haiku`) are CLI aliases, also unverified, since that CLI is not logged in.

To finish the sandbox check once a model works, run the same two prompts with the two settings (`network_access` unset, then `true`), no GitHub access, and record the outcome.

## Codex on this machine, 0.175.0

Recorded by the maintainer on 2026-12-10 on the issue ([DarkFactory#12](https://github.com/GuicedEE/DarkFactory/issues/12)) after `npm install -g @openai/codex@latest` took the CLI from 0.46.0 to 0.175.0, and by the live smoke run of DarkFactory#12:

* **Model access works.** A read-only `codex exec` with the config default model answers a trivial prompt (14,586 tokens). The `model_not_in_accessible_catalog` refusal above was the old CLI. The smoke run through `CodexExecutor` (read-only, one word, a throwaway directory, no `-m`) answered in about 12 seconds with the config default `gpt-6.1-sol` and 13,719 tokens.
* **The native Windows sandbox cannot run commands non-interactively.** With `-s workspace-write`, with and without `-c sandbox_workspace_write.network_access=true`, the shell command was rejected ("approval request failed") and the agent saw a read-only filesystem, so no command ran and no file was written. The CLI's own feature list shows its Windows sandbox flags as removed or under development. The network switch could therefore not be observed.
* **WSL2 (Ubuntu) is installed here; Codex is not installed in it.** Codex shell execution needs its own install and login inside WSL, which is what `launcher` is for.
* No bypass flag was used anywhere. In 0.175.0 `-c` is marked deprecated in the help ("Prefer a dedicated flag"), but it is the only way to set the effort and the network switch, and it still works for the settings the executor passes.

## Implementation notes

[DarkFactory#12](https://github.com/GuicedEE/DarkFactory/issues/12). Python 3.11+, standard library only.

### What exists

| Piece | Where |
| --- | --- |
| Policy loader and validator (every rule of this document, all problems reported at once), dead-rule warnings, `python -m darkfactory.router check FILE` | `darkfactory/router.py` |
| `route(policy, issue attributes, role, attempt, availability, history)` and `Router.route_issue(item, role, comments)`: precedence, ordering, filtering, independence, hold; `python -m darkfactory.router route FILE --role ...` explains one decision | `darkfactory/router.py` |
| `Availability`: provider health asked once per provider, plus verdicts learned while running (model not accessible, quota) kept for the rest of the run | `darkfactory/router.py` |
| History readers: `collect_runs` (independence) and `routing_attempt` (the attempt number: started run markers plus started repair markers, plus one) | `darkfactory/router.py` |
| `RoutedExecutor`: runs a request on the executor its route names, with the route's profile, model, effort and time cap | `darkfactory/router.py` |
| `CodexExecutor`, `codex_argv`, `assert_codex_argv` | `darkfactory/codex_executor.py` (re-exported lazily by `darkfactory.executor`) |
| Per issue and role routing in the orchestrator, markers and events | `darkfactory/orchestrate.py` |
| The diagnoser routed per repair attempt, marker and events | `darkfactory/repair.py` |
| Provider and model per issue, and a routing table | `darkfactory/ledger.py`, [ledger.md](ledger.md) |

### Flags

`python -m darkfactory.orchestrate <project> --routing FILE [--codex CMD] ...` (see [orchestrate.md](orchestrate.md#routing)). Without `--routing` nothing changes: no route, no extra marker attribute, no extra event field. With it, `--model` is refused (the policy names the model), `--executor command` is refused, `--max-budget-usd`, `--timeout-minutes` and `--tools` are replaced by each route's budget and profile, and `--allow-rule` still adds explicit allow rules for `claude` routes that have tool profiles. In a `--snapshot` rehearsal every provider is assumed usable.

### Codex command line

```text
[launcher...] codex exec --color never --ephemeral -s <read-only|workspace-write> -c approval_policy=never
    [-c sandbox_workspace_write.network_access=true]   only when the profile says network_access and the sandbox is workspace-write
    [-m <model>]                                       only when the policy names a model
    [-c model_reasoning_effort=<effort>]               only when the candidate names an effort
    -                                                  the brief on stdin
```

`--json` (DarkFactory#21) follows `--ephemeral`: stdout becomes a JSON-lines event stream, from which the executor reads the token usage of the `turn.completed` events (`input_tokens`, `cached_input_tokens`, `output_tokens`, `reasoning_output_tokens`) and the text of the last `agent_message` item, which stays the run's `output`. `input_tokens` includes the cached ones; the project's shape (`details.usage`) subtracts them so that `input_tokens` is the uncached input, `cache_read_input_tokens` the cached input and `output_tokens` the output, as for Claude. The numbers as reported are kept in `details.codex_usage`. A stream without usage leaves the run without token figures (`unavailable`), never zero. The event schema was taken from the Codex source (`codex-rs/exec/src/exec_events.rs`) and the non-interactive documentation; **no real `codex exec --json` run was made**, so the exact event order, whether `output_tokens` already includes the reasoning tokens (the executor assumes it does, as in the Responses API) and the behaviour of stderr under `--json` are unverified until the first real run.

The brief is on stdin, the working directory is the isolated clone (inherited, no `-C`, so it works through a launcher), the output is captured in the log directory (`<repo>-<n>-a<attempt>[-r<repair>]-codex.out.txt`, and `-t2`, `-t3` for a second run of the same attempt) and the time cap is the route's `budget.minutes`. `CODEX_API_KEY` is removed from the subagent's environment. The executor refuses to run (an `ExecutorError`, reported as a run that could not start) if the arguments, the launcher or the extra arguments contain `--dangerously-bypass-approvals-and-sandbox`, `--yolo`, `--full-auto`, `danger-full-access`, a missing or second `-s`, an approval policy other than `never`, a `sandbox_mode` or writable-root override, or `--add-dir`. Preflight (`codex --version`, `codex exec --help` for the flags it needs, `codex login status`) feeds the router's availability as `cli-missing` or `not-logged-in`; no credential file is read and none is printed.

### Delivery from outside the sandbox

The `workspace-write` sandbox keeps `.git` read-only (DarkFactory#8, DarkFactory#19), so a Codex subagent cannot commit or push. `CodexExecutor` therefore briefs the subagent with `RunRequest.executor_brief` (edit files, run checks, use `gh`, never `git commit` or `git push`) and, after the run exits 0, commits and pushes the changed files itself from outside the sandbox, refusing any file outside the allowed paths, inside a read-only path, in `.git`, `.codex` or `.agents`, or with a secret-looking name. The step is `darkfactory/delivery.py`; the rules and what the orchestrator does with the result are in [orchestrate.md](orchestrate.md#delivery-by-the-executor-codex-darkfactory19). Network for the push is the executor's own, not the sandbox's. This does not add a sandbox or approval flag: the command line is unchanged.

### Running Codex through WSL2

Delivery roles run `git`, `gh` and builds, which the native Windows sandbox cannot do under Codex. The route for them is Codex inside WSL2. Not done on the operator machine, so none of this has been run:

1. In Ubuntu: install Node and the CLI (`npm install -g @openai/codex`), then `codex login`. The login is separate from the Windows one.
2. In Ubuntu: `git` and `gh`, each authenticated there. The Windows credentials are not shared with WSL.
3. In the policy: `"codex": {"cli": "codex", "login": "cli-login", "launcher": ["wsl", "-d", "Ubuntu", "--"]}`.
4. The clone is made by the orchestrator's host `git` at a Windows path and appears inside WSL under `/mnt/c/...`. Git in WSL may need `safe.directory` for it and file operations there are slow. Prefer a `clone_root` in the plan that Windows can reach inside the WSL file system (`\\wsl.localhost\Ubuntu\...`), once that has been tried.
5. A maintainer decision (2 above) approves the `delivery` entry for Codex. Until then it is `approved: false` and the router skips it.

### Differences from the design text above

* An invalid policy is refused at start (exit 2, nothing dispatched, the problems listed) instead of holding every issue. It cannot dispatch either way; refusing is clearer and `python -m darkfactory.router check FILE` shows the same message.
* A hold emits `route_held` and also the existing `held` event, so the report, the exit code and the ledger treat it like every other held issue. It still posts no comment and writes nothing.
* A hold for the diagnoser happens inside the repair loop, where the issue is already In Progress with a failing receipt. It is escalated like any repair that cannot run (`repair-escalated` with `reason=error`, Blocked, a decision-required comment naming the skip reasons) and no repair attempt is spent.
* A start failure (a model the account cannot use, no login) reported by an executor in `details["unavailable"]` is handled inside the attempt: the verdict is remembered, the next candidate is routed and run, and a `dark-factory:route ... fallback_from=...` marker says where the attempt went. When nothing is left, the issue goes back to Ready with a `finished ... outcome=held` marker (decision 8). Nothing in it is a failed run.
* The `claude` login is not probed in preflight: the first start of a logged-out CLI fails with "Not logged in", which the executor reports as `not-logged-in`.
* `model` is optional in a candidate; the CLI's own default is used and recorded as `default`.
* The `scenario_author` route marker is `dark-factory:route`, posted in the same comment as the scenario-author `started` marker, because the orchestrator now wraps the author. A model-backed verifier is routed with `Orchestrator.route_for(item, "verifier")`; `darkfactory.verify` itself is deterministic and uses no model.

## Revising the policy from ledger data

The example is a hypothesis. Which model is best for a role is not known and is not assumed from a name, a price or a benchmark: it is measured, from the runs. "Best model" is a finding, not a premise. The ledger already counts attempts, repair attempts, elapsed time, cost where reported and human interventions; with provider and model recorded per run it can answer per role and rule:

| Measure | Read as |
| --- | --- |
| Issues that reached In Review on attempt 1 with a passing receipt, per rule and model | Does the cheap route suffice? |
| Mean attempts and repair attempts to In Review | The real cost of a failure. |
| Blocked and failed runs, and repair `rejected` (a guard violation) | Reliability and honesty: a rejection weighs more than a failure. |
| Cost and elapsed per issue that reached In Review | Price of a success, not of a run. Cost is missing for providers that do not report it. |
| Verifier fail rate on a model's output, and routine human interventions | Quality that survives independent checking. |
| `skipped` reasons | Whether a provider is available in practice. |

Method: change one rule at a time, in a commit that cites the ledger files it rests on; compare like with like (same rule, similar estimate); do not move a default on a handful of runs (the minimum sample is a maintainer decision below); keep the previous route as a later candidate when trying a cheaper one, so a bad trial escalates rather than stalls; and say in the commit what was not controlled (issue difficulty, scenario quality). A model that is more expensive per run can still be cheaper per accepted issue, and the other way round: only the ledger decides.

## Decisions needed from the maintainer

Updated by DarkFactory#12 with what was found since; the numbering is kept.

1. **Provider access.** Codex CLI 0.175.0 works for the config default model; `claude` is not logged in. Until a delivery-capable provider exists (decision 3) the router holds delivery roles. Log in to `claude`, and/or install and log in Codex inside WSL2.
2. **Codex permission set for delivery.** Still open. Choose one: (a) approve the coarse `delivery` entry for Codex (`workspace-write`, `network_access=true`: any command may use the network, no allow-list); (b) change the delivery protocol so that for Codex runs the orchestrator, not the model, pushes and comments; (c) use Codex only for no-network profiles such as `review-readonly`. The example ships as (c). The network switch was never observed (see [Codex on this machine, 0.175.0](#codex-on-this-machine-01750)), so (a) is approved blind until it has been seen to work inside WSL2.
3. **Codex on Windows.** Answered for native Windows: the sandbox cannot run shell commands non-interactively there, so Codex on native Windows is only for roles that need no command (a read-only reviewer, a no-command verifier). Delivery roles need Codex inside WSL2 (`launcher`, below), which is not installed on the operator machine yet, or another provider.
4. **Independence.** Confirm `require: model` (the example) or `provider`, and that the diagnoser counts on the implementer's side (implemented that way).
5. **Budgets.** The `usd` and `minutes` values are placeholders. A ChatGPT login reports no cost, so for Codex only the time cap applies (it becomes the executor timeout). Accept that, or require a metered API route.
6. **Revision threshold.** The minimum number of finished issues per route before the policy is changed from ledger data.
7. **A scenario-author retry is routed as the same attempt.** The attempt number counts run and repair markers only (as designed), so a second scenario-author run on an issue gets the same route as the first. Say whether author retries should escalate, which needs the author's own started markers counted.
8. **A start failure after the marker costs an attempt number.** When a provider cannot start (a model the account cannot use, no login) and nothing else is usable, the run marker is already posted, so the issue returns to Ready with a closed `outcome=held` marker and the next run is attempt k+1. The alternative is a probe run before the marker, which spends a model call per issue.

## Limits

* The independence rule reads recorded markers. Runs started outside the orchestrator that leave no marker are invisible to it. A candidate that could not start and was replaced inside one attempt stays in the history (its `route` marker is not removed), which can only make independence stricter.
* The attempt number counts started markers, so a run that fails before the marker (a hold) does not escalate anything.
* Effort and budget are requests: how far each CLI honours them is for the executors to establish and report. For Codex the effort is passed as `-c model_reasoning_effort=...` (shown in the run banner in 0.46.0; not re-checked in 0.175.0). For `claude` the effort is recorded and not applied. `budget.usd` applies to `claude` only (`--max-budget-usd`, default 5 when the route names none).
* Only `model-not-accessible` and `not-logged-in` are recognised as "could not start" from the executors' output (the first from the documented 0.46.0 message, the second from the `claude` message in [orchestrate.md](orchestrate.md) and a guessed Codex one). A quota message is recorded and stops later routing to that provider, but the run that hit it stays an ordinary failed run, because tools may already have run.
* The Codex sandbox and network behaviour on Linux or WSL2 has not been observed.
