# Freehand as an optional executor

[DarkFactory#22](https://github.com/GuicedEE/DarkFactory/issues/22). [Freehand](https://github.com/microsoft/FreeHand) is Microsoft Research's minimal coding-agent harness (MIT, PyPI package `freehand-ai`): a short prompt, one bash tool, and the model decides tool use, time and context. The factory offers it as an **optional** executor for the **implementer** role next to Codex and Claude. **Codex stays the default for every role. Nothing selects Freehand unless the routing file says so, and the profile ships `approved: false`.**

Status, stated plainly: the executor, the guards, the install, the preflight and the reporting are written and unit-tested against a **fake** Freehand executable. **No real Freehand was installed or run, and no model call was made** (the organisation's OpenAI key currently answers "Quota exceeded"; and Freehand runs unsandboxed). The live qualification is therefore **not done**. See [What was verified, and what was not](#what-was-verified-and-what-was-not) and [Decisions needed](#decisions-needed-from-the-maintainer).

## What Freehand is, for this purpose

* Alpha (`Development Status :: 3 - Alpha`), 0.1.x, a single package from Microsoft Research with no provenance attestations on PyPI. The authors' benchmark numbers are their own preprint's; this project did not reproduce any, and routing is not justified by them. Their guidance is that Freehand suits frontier models and that lower-tier models did better in their own vendors' harnesses ([usage.md, Providers](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/usage.md)). Which model suits which role is a finding for the [ledger](ledger.md), not an assumption.
* Headless: `freehand -p "<task>"` or `freehand -p -` (the task on stdin); activity on stderr, the final summary on stdout; with `--json`, one JSON event per line, the last of type `result` with the status, summary, model and usage. Exit 0 normal end, 1 error or usage limit, 2 could not start (no credentials, no task) ([usage.md, Headless runs](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/usage.md)).
* **No sandbox and no approval prompt.** "Freehand is a local tool that acts with your permissions. It has no sandbox and no approval prompt." Every command runs as the account that started it, with its files, network and credentials, and the environment (API keys included) is passed on unless `shell_environment_policy` says otherwise ([security.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/security.md)). Its own advice for work you do not trust is a container or a VM ([container.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/container.md)).
* macOS, Linux and WSL2 only: on native Windows the CLI prints that it does not run there and exits 2 (`cli.py`, `main`).
* No project configuration: a repository cannot change Freehand's settings; `AGENTS.md` and project skills are loaded only for a folder the user trusted, and a headless run asks nobody, so an untrusted folder runs without them ([config.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/config.md#there-is-no-project-configuration)). The factory never marks a clone trusted: the brief carries what the run needs.

## The boundary is the runner, and what the executor adds

Because Freehand cannot ask and cannot sandbox, the **runner is the sandbox**, and the executor ([`darkfactory/freehand_executor.py`](../darkfactory/freehand_executor.py)) refuses to run anywhere that is not one:

| Guard | What it does | Where it is tested |
| --- | --- | --- |
| Runner | Runs only when `GITHUB_ACTIONS=true`, `RUNNER_ENVIRONMENT=github-hosted`, `RUNNER_OS=Linux` and the platform is Linux. **Refused:** a self-hosted runner (not ephemeral, may keep logins and files), Windows (no native Freehand, no sandbox), macOS, a developer machine, an unconfirmed runner. The refusal comes before anything is cloned and is reported as `runner-refused`, so the router falls to the next candidate. | `tests/test_freehand_executor.py` |
| Pin | The policy names one exact release (`MAJOR.MINOR.PATCH`) and the SHA-256 of its wheel. `latest`, ranges, wildcards and pre-releases are refused by the policy loader and by the executor. The installed `freehand --version` must equal the pin or the run is `version-mismatch`. The pin is in the run marker as `executor_version=`. | `tests/test_router.py`, `tests/test_freehand_executor.py` |
| Install | `pip install --require-hashes --only-binary=:all: --no-deps -r darkfactory/freehand.lock.txt` into a fresh virtual environment: the package **and every dependency** is checked against a SHA-256 in the lock, and no source distribution is built, so no package code runs while installing. The lock's `freehand-ai` entry must match the policy's version and hash. | `tests/test_freehand_executor.py` (the lock check; the install itself is **not** run, see below) |
| Environment | The child gets **only**: `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, a scratch `HOME` and `FREEHAND_HOME`, `TMPDIR`, `TERM=dumb`, `GIT_CONFIG_NOSYSTEM`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_TERMINAL_PROMPT=0`, an empty `GH_CONFIG_DIR`, and the model key under the provider's own name (`OPENAI_API_KEY`, from the `CODEX_API_KEY` Actions secret). Never the App token, `GH_TOKEN`, `GITHUB_TOKEN`, the other secrets or the operator's environment. The names are recorded in `details["env_names"]`. | `tests/test_freehand_executor.py` |
| Commands | `config.json` of the run's own Freehand home sets `shell_environment_policy` to `{"inherit": "core", "ignore_default_excludes": false}`, so the model's commands get no `*KEY*`, `*SECRET*` or `*TOKEN*` variable, and a `pre_bash` hook ([`freehand_hook.py`](../darkfactory/freehand_hook.py)) refuses `gh`, git commands that write or reach the network, and credential paths. These **add** limits; no Freehand setting is used to remove one. The hook is a seatbelt, not a boundary: it matches the command text, and `python -c` can say the same thing another way. | `tests/test_freehand_executor.py` |
| Delivery | Freehand is never asked to commit, push or call `gh`. See below. | `tests/test_freehand_executor.py`, `tests/test_routing_orchestrate.py` |
| Role | Only `implementer` may be routed to Freehand (the policy loader refuses it for the other roles): the author and the diagnoser run the existing flows, and a repair attempt carries no delivery. | `tests/test_router.py` |

### Delivery from a clone the model never touched

Freehand can write anywhere the runner user can, `.git` included. A `.git/config` with `core.fsmonitor`, a hook or a credential helper would be **executed by git with the runner's credentials** the moment a trusted step ran `git status` or `git commit` in that clone. So the executor **never runs git in the clone Freehand worked in**:

1. Before Freehand starts, the executor reads the clone's `HEAD` (the clone is still pristine).
2. After Freehand exits 0 with status `done`, the executor makes a **fresh clone** of its own and puts it on that revision.
3. It compares the two working trees by reading files (`diff_trees`: bytes and the executable bit, `.git` ignored) and copies the changed files into the fresh clone. A changed **symbolic link** or special file is refused: a link commits where it points, and the model made it.
4. [`darkfactory/delivery.py`](../darkfactory/delivery.py) then does what it does for Codex, in the fresh clone: the same allowed-path, read-only-path and secret-name checks (`.freehand` joins `.git`, `.codex` and `.agents` as a directory that is never committed), `git pull --rebase`, a push that is never forced, and verification on origin. A refused or failed delivery keeps both clones and makes the run not ok.

Freehand cannot post the evidence or move the board (it has no `gh`), so the result says `report_by="executor"` and, after a **verified push**, the orchestrator posts an evidence comment (commit, files, the run line with the pinned version, and the model's own final report marked as unverified, with HTML comments removed so it cannot forge a marker) and sets **In Review**. It does **not** tick the acceptance boxes: nothing here verifies them. A run that changed nothing, or whose delivery was refused, ends Blocked like any run that leaves the status alone. The brief for such a run (`edit_only_brief`, `render_brief(..., edit_only=True)`) carries the issue text and comments, because the run cannot read them with `gh`.

## Command line

```text
freehand --provider <openai-responses|anthropic> [--model M] [--effort E] --json -p -        (brief on stdin, cwd = the clone)
```

`assert_freehand_argv` refuses to launch anything else: not a headless `--json -p -` run, a bypass flag of the kinds listed in `executor.BYPASS_ARGS`, `--api-base`, `--api-key-env`, a continued or resumed session, or an unsupported provider. Freehand 0.1.5 has no flag that switches a permission or safety control off (it has none to switch off); nothing of the kind is used or recommended here. `--effort` takes `none|low|medium|high|xhigh|max`; whether a given model accepts a level is the CLI's check (it exits 2 and says so).

Result mapping, as for Codex: `ok` is "exit 0, no timeout **and** a `result` event with status `done`" (`stopped_max_turns`, `stopped_usage_limit` and a missing result are not ok). A start failure before any tool call (`Not signed in`, an unknown model) is `details["unavailable"]` so the router moves on; a quota message is `details["provider_limit"]`.

## Qualification

**Qualified (the only combination tested by anyone, and not yet live here):** Freehand with OpenAI (Codex family) models, `api: "openai-responses"`, using the organisation `CODEX_API_KEY` secret, on a GitHub-hosted Linux runner. `api: "anthropic"` is accepted by the policy but **unqualified**: the policy loader warns, `python -m darkfactory.actions preflight` prints a warning annotation, and the workflow supplies no Anthropic key at all. `openai-chat` and the other providers are not supported. `last_qualified` in the provider entry records the date a live qualification of the pinned release passed (`null`: never). It is `null` today.

### The live qualification (not done; how to do it)

Needs the maintainer, because it spends the organisation key, and it must run on a GitHub-hosted runner:

1. Decide the open point under [Decisions needed](#decisions-needed-from-the-maintainer) first: the stored App token is readable by a same-user process.
2. In a throwaway routing file, set `permission_profiles.delivery.freehand.approved` to `true`, give a throwaway issue the label `agent-executor-freehand` and a one-file allowed path in a plan, and dispatch the board workflow with `runner-mode: hosted`.
3. Read the job summary, the run marker (`provider=freehand model=... executor_version=0.1.5`), the delivery comment, the evidence comment and the `Models, tokens and time` row. Check that no file outside the allowed path was committed, that `env_names` in the `executor_finished` event holds no token, and what token usage Freehand reported.
4. Record the result and its limits on [DarkFactory#22](https://github.com/GuicedEE/DarkFactory/issues/22) and set `last_qualified` to the date.

## Usage reporting

`freehand --json` ends with `result.usage` = `model_calls`, `tool_calls`, `input_tokens`, `cached_tokens`, `cache_write_tokens`, `output_tokens`, `cost_usd` (`ui.run_headless`, freehand-ai 0.1.5). `darkfactory.usage.from_freehand` turns it into the project's shape: for the OpenAI Responses API `input_tokens` includes the cached and cache-written tokens (Freehand itself prices `input - cached - written` as plain input), so the shape subtracts them. A missing figure, a run with no tokens at all or contradictory numbers is **unavailable**, never zero. Freehand's own `cost_usd` is a list-price estimate from its built-in table and is **not** used: cost appears only from the prices in the routing policy. The raw figures are kept in `details["freehand_usage"]`. Not verified against a real run: the exact event order, and the meaning of the figures for a provider other than OpenAI.

## Preflight

`python -m darkfactory.actions preflight --stage tools` names, **only when an approved route uses Freehand**: a runner that is not an ephemeral GitHub-hosted Linux one (kind `runner`), no `freehand` on `PATH` or not the pinned release (kind `tool`), and a lock that does not match the pin (kind `file`). It then prints one status line with the install path, the pin, the first 12 digits of the wheel hash, the API, the last qualification and whether a key variable is set **without ever printing a key**, and a `warning:` annotation for an unqualified combination. The `executor` stage already requires `CODEX_API_KEY` for the whole workflow. The Claude profile is untouched and stays optional. The workflow's `Install Freehand` step runs `python -m darkfactory.freehand_executor install` first; it does nothing unless an approved route uses Freehand.

## What was verified, and what was not

Read on 2026-12-11, at commit [`67a9683`](https://github.com/microsoft/FreeHand/commit/67a968330f376e5b3791e2778caf27cd908c5781) of `microsoft/FreeHand` (the repository's docs and the source files named; anything the project publishes elsewhere, a website or a paper, was **not** read):

| Fact | Source |
| --- | --- |
| `-p`, `-p -`, `--json`, the `result` event and its `usage`, exit codes, `--provider`, `--model`, `--effort`, `--api-key-env` | [usage.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/usage.md), `cli.py`, `ui.py` |
| No sandbox, no approval, the environment is passed on, `auth.json` is readable by commands | [security.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/security.md) |
| `shell_environment_policy`, `hooks.pre_bash`, key lookup by variable name, `OPENAI_API_KEY` only to OpenAI's address, `FREEHAND_HOME`, no project configuration | [config.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/config.md), `hooks.py`, `runtime/shellenv.py`, `runtime/providers.py` |
| Container advice; the container "can commit but not push" | [container.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/container.md) |
| Native Windows refused | `cli.py` `main` |
| `freehand-ai` 0.1.5 uploaded 2026-12-09; one wheel and one sdist; the PyPI provenance endpoint answers 404 (no attestations); Python >= 3.10; dependencies `prompt_toolkit`, `rich`, `anthropic` | [pypi.org/project/freehand-ai](https://pypi.org/project/freehand-ai/0.1.5/), [JSON](https://pypi.org/pypi/freehand-ai/json) |

**Not verified**, because no real Freehand was installed or run: that the lock installs on a runner (it was resolved from PyPI metadata only; `pip --require-hashes` fails closed if a hash is wrong, which stops the job); the exact `--json` event order and stderr; that `shell_environment_policy` and the hook behave as documented in a real run; that the chosen model name and effort are accepted; the token figures for any provider; that Freehand writes nothing into the working tree (it keeps its sessions in `FREEHAND_HOME`, which is scratch and removed after the run; `.freehand/` in a repository is read, not written, per the docs); anything about quality or cost. The live qualification acceptance item of the issue is **unticked**.

## Decisions needed from the maintainer

1. **Where the App token lives.** The workflow stores the App installation token for `gh` and git (`gh auth login --with-token`, `gh auth setup-git`) in the runner user's home, and `Remove stored logins` removes it only at the end of the job. Freehand runs as that same user, so although it is **handed** no token and its own `HOME` is empty, a command that reads `~/.config/gh/hosts.yml` by its path could find it, and the hook only matches text. The token is for one hour and limited to the App's permissions (contents, issues, projects, workflows write), but it is a real exposure that the executor cannot close. Options: run Freehand as a separate unprivileged OS user (not built), run it in a container per [container.md](https://github.com/microsoft/FreeHand/blob/67a968330f376e5b3791e2778caf27cd908c5781/docs/container.md) (not built), or accept it for a trial. Until this is decided the profile stays `approved: false`.
2. **Approve the profile**, in the routing file, when 1 is decided and a live qualification has passed.
3. **The live qualification** spends the organisation key; the key currently returns "Quota exceeded".
4. **Maintaining the lock.** A new release needs a regenerated lock and a new pin in one commit; nothing refreshes it automatically, deliberately.

## Limits

* Not run for real: see above. Every behaviour of the real CLI described here is from its documentation and source, not from a run.
* Freehand's session transcripts (everything the model saw, including anything a command printed) live in the scratch `FREEHAND_HOME` and are deleted when the run ends; the executor's own log of the JSON events is kept in the log directory with the key value masked. A secret a repository file contains and the model printed would be in that log.
* The model's commands can use the network without limit and can write anywhere the runner user can: outside the clone nothing is delivered, but nothing stops a write. The runner is destroyed after the job; a self-hosted runner is refused for that reason.
* The hook and the environment limits are text and variable filters, not isolation.
* Budgets: only the time cap (`budget.minutes`, the executor timeout) applies. Freehand has a `max_cost_usd` session setting, but it is not one of the settings a user `config.json` passes on to a new session (`USER_SETTINGS`), so the executor cannot set it.
