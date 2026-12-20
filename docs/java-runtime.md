# Run Dark Factory

The Java 25 entry point uses `GuiceApplication.run`. GuicedEE discovers the factory module, REST endpoint declarations, local event handlers and startup and shutdown hooks through JPMS and classpath service providers. Its Persistence PostgreSQL datasource supplies the named SQL client for atomic history claims. Mutiny coordinates model calls and process completion. The application runs Git and the configured test executable directly.

## Java packages

The root package `za.co.gedmarc` contains the entry point, GuicedEE module, lifecycle hooks and native registration. Its service provider names stay stable.

| Subpackage | Responsibility |
| --- | --- |
| `config` | JSON records, validation, model and harness selection |
| `orchestration` | Refresh events, issue dispatch and agent phases |
| `client` | GuicedEE REST clients, GitHub operations and model requests |
| `execution` | CLI harnesses, subprocesses, logging and concurrency limits |
| `delivery` | Workspace checks, edits, tests, commits and push verification |
| `history` | PostgreSQL events, call traces, usage and costs |
| `web` | Angular monitor, Web Awesome theme and local icons |

## Start

Use an existing PostgreSQL database with permission to create tables and indexes. GuicedEE `Environment` resolves the names configured by `databaseEnv`, `githubTokenEnv` and `keyEnv` from JVM system properties or environment variables. Set `DARK_FACTORY_DATABASE_URL` to a PostgreSQL URI. Supply `GITHUB_TOKEN` for private projects or authenticated rate limits. The application reads Projects and Issues. RUN teams with `updateGitHub` enabled also need write access to those resources. Anonymous requests are suitable for a single public scan. Each scan needs at least two REST calls per project.

From the repository root on Windows, run

```powershell
mvn verify
java --module-path "target/classes;target/dependency" -m darkfactory/za.co.gedmarc.Main factory.example.json --once
```

Use a colon between module paths on Unix. With GraalVM 25 and the native C++ toolchain, run

```powershell
mvn -Pnative native:compile
.\target\darkfactory.exe factory.example.json
```

For an executable SPI compiler test with translation export, applicationOnly and record models, follow the [native verification guide](../tools/native/README.md).

The example monitors GuicedEE project 13. Omit `--once` to keep the application running. Startup reconciles the configured projects once. Enter `refresh` in the console or send a local Vert.x event to `darkfactory.refresh` to pick up external edits. Enter `stop` to drain work and exit. Boards started from administration also wake on signed GitHub notifications and their own fallback timers. Supply a private `factory.json` for the no-argument launch. Restart to load changes. GuicedEE controls console and file logging. Set `GUICEDEE_LOG_LEVEL=INFO` to see project, run, issue, agent and state. The application keeps prompts, responses and credentials out of progress messages.

## Watch process output

GuicedEE logs process starts, working directories, stdout, stderr and exit codes. Follow the PID to separate concurrent processes. Test lines include the run and issue. Harness lines include the run, agent and harness. Console `refresh` and `stop` commands are logged when received.

Git and test output streams to the logger as lines arrive. Harness stdout reports structured event names and item types so generated files and prompts stay out of progress logs. Harness stderr carries diagnostics. Output lines are capped at 8,192 characters for logging. The logger masks provider keys passed to the harness and common credential patterns. Avoid printing sensitive data from custom commands.

## Run agents

Set `"harness": "Codex"` at the top level of `factory.json` for the factory default. Each orchestrator can set its own `harness`, and each agent can override its orchestrator. An omitted or null value inherits the next setting. If all three are unset, the agent uses direct REST. Harness names are case-sensitive.

For example, set the factory to `Codex`, one orchestrator to `Freehand` and its reviewer to `Claude` with a Claude model. The other agents in that orchestrator use Freehand. Other orchestrators inherit Codex unless overridden. The resolved harness is validated against the agent's provider and recorded in the start event and model call.

| Harness | Executable | Model provider |
| --- | --- | --- |
| Codex | `codex` | ChatGPT |
| Freehand | `freehand` | ChatGPT or Claude |
| Claude | `claude` | Claude |

On Windows, install and authenticate the selected CLI in the default WSL distribution. The factory runs `wsl.exe --shell-type login --` followed by the harness command. Other operating systems run the CLI directly from PATH. The factory starts the process in the assigned checkout, passes the prompt on stdin and reads the JSON response from stdout. Git and project test commands continue to run on the host. Harness failures block delivery without switching to another harness.

The CLI receives the full model name and maps `Light`, `Medium` and `High` to `low`, `medium` and `high`. When `keyEnv` resolves to a value, the factory passes it to the CLI as `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` according to the provider. Otherwise the CLI uses its own authentication. CLI sessions use their own endpoint settings. Use trusted harnesses and workspaces, as the CLI runs with the worker account's permissions.

Set `organization` and `project` on each orchestrator. Use the GitHub organization login, for example `"organization": "Example-Org"`. The same project number can appear in different organizations. Only issues from repositories owned by the configured organization are eligible. Use the same organization spelling in the keys of `workspaces`, `tests` and `files`.

For direct delivery, set `mode` to `RUN` and `updateGitHub` to true. The example defaults to MONITOR. Merge these fields into an orchestrator for a Windows Maven project.

```json
{
  "organization": "Example-Org",
  "mode": "RUN",
  "updateGitHub": true,
  "workspaces": {"Example-Org/Example":"C:/Java/Example"},
  "tests": {
    "Example-Org/Example": {
      "command":["cmd.exe","/d","/c","mvn","-B","verify"],
      "timeoutSeconds":900
    }
  },
  "files": {
    "Example-Org/Example#42":["src/main/java/example/Service.java","src/test/java/example/ServiceTest.java"],
    "Example-Org/Example#43":["src/main/java/example/Parser.java","src/test/java/example/ParserTest.java"]
  }
}
```

On Unix, use `["mvn","-B","verify"]`. Supply Git credentials through the local Git credential helper and configure a Git author. The REST token must support project updates and issue comments. Commands come from trusted JSON and run under the application account in the working directory. Tests can execute changed code. Use a worker account with appropriate permissions and keep credentials out of the configured arguments and test output.

Every agent uses the same existing checkout and current branch. Assign disjoint paths to issues. Each writer can change the listed UTF-8 files or create a listed missing file. Git tracks the edits in place. No clones, worktrees or branch switches are made. Changes outside an issue's scope stay out of its commit. Concurrent tests see the same working directory, so use separate build outputs where needed.

The team picks up open, unarchived Ready issues with the configured label and scope when all native blockers are Done and closed as completed. The issue and scoped source content go to the configured model endpoints. Protect access to those endpoints and PostgreSQL, which stores generated code, review feedback and test output.

Each agent specifies a name, role and instructions. Use the exact Java enum names for `model`, `provider` and `effort`. Omitting the model and effort selects `Astra63` and `Light`. The provider follows the selected model. A conflicting provider or unknown enum value fails configuration loading.

| Model | Provider | Full model name sent to the endpoint |
| --- | --- | --- |
| Astra63 | ChatGPT | gpt-6.3-astra |
| Sol62 | ChatGPT | gpt-6.2-sol |
| Terra62 | ChatGPT | gpt-6.2-terra |
| Claude55 | Claude | claude-opus-5-5 |
| Sonnet55 | Claude | claude-sonnet-5-5 |
| Local | Local | local |

Monitor mode does not launch a harness or call a model. For direct REST calls the following defaults apply.

| provider | Default endpoint | Credentials |
| --- | --- | --- |
| Local | http://localhost:8080/v1/chat/completions | Optional keyEnv |
| ChatGPT | https://api.openai.com/v1/chat/completions | keyEnv names a bearer token variable |
| Claude | https://api.anthropic.com/v1/messages | keyEnv names an API key variable |

An explicit `endpoint` overrides the full URL. Use HTTPS outside loopback. The `effort` options are `Light`, `Medium` and `High`. The factory maps them to `low`, `medium` and `high` for chat completions (`reasoning_effort`) and Claude Messages (`output_config.effort`). Local endpoints must support JSON object output and non-streaming chat completions.

Advisors run together, one implementer uses their advice, and reviewers examine the resulting files concurrently. After every reviewer approves, the application writes the files and runs the test command. `maxIssues` and `maxAgents` apply across the process, with `concurrency` limiting issues per project. Each completion immediately releases capacity to queued work. PostgreSQL deduplicates claims by issue and GitHub updated_at across processes and restarts. A failed or interrupted claim remains recorded. Investigate the run before updating the issue to trigger a new revision.

## Inspect output

Use `factory_issue_trace` to follow an issue across revisions. Each `EVENT` comes from `factory_history`. The other rows come from `factory_call`. Each application call gets a UUID and a start row before execution. An unfinished row may indicate an interrupted run. The `CLAIMED` event's `input->>'scan'` identifies the parent project scan, including board requests shared by multiple issues.

```sql
SELECT started_at, finished_at, run_id, id, kind, state, agent, model,
       result_code, error, usage, cost_usd, cost_source, input, output, stderr
FROM factory_issue_trace
WHERE issue = 'Example-Org/Example#42'
ORDER BY started_at, id;

SELECT run_id, count(*) AS model_calls, sum(cost_usd) AS known_usd,
       count(*) FILTER (WHERE cost_usd IS NULL) AS unpriced_calls
FROM factory_call
WHERE issue = 'Example-Org/Example#42' AND kind = 'MODEL'
GROUP BY run_id;
```

Each model row stores the REST request body or CLI prompt and command, the raw response or JSON event stream, provider, harness and effort. A harness invocation may contain several internal turns. Codex usage is summed over completed turns. The original usage figures are in `usage.raw`. The normalized input count excludes cache reads. A reported zero is distinct from a missing cost. `REPORTED` uses an explicit USD amount, `HARNESS_ESTIMATE` identifies Freehand's estimate, and `CONFIGURED_RATES` uses the agent's optional `usdPerMillion` rates when no cost was reported. Missing usage or a missing applicable price leaves the cost null. Supply rates for the selected model in USD per million tokens. These example values are illustrative.

```json
{"usdPerMillion":{"input":1.00,"cached":0.10,"cacheWrite":1.25,"output":5.00}}
```

Restrict database and backup access. The trace contains private issue text, source files, prompts, test output and model responses. Request headers and process environments are excluded. Git and test streams retain their last 65,536 characters each. Harness stdout has an 8 MiB character limit. NUL separators in text are escaped. Historical runs before this change retain their original event data.

```sql
SELECT recorded_at, organization, project, orchestrator, issue, run_id, agent, role, model, state
FROM factory_history ORDER BY recorded_at DESC LIMIT 50;
```

Inspect `detail` for file paths, test arguments, exit code, output tail and revisions. The application serializes commit and push operations per checkout. It commits only the issue paths, pushes that commit directly to `origin` on `master`, and verifies the remote SHA. It comments with evidence before setting In Review. Acceptance and closure remain independent.

Test failures, changed inputs, rejected pushes and remote mismatches produce a Blocked report. The application leaves failed work in place for inspection. It never force-pushes. The checkout's HEAD must match remote master before committing so an unrelated local commit cannot be pushed accidentally.

## Verify

Set `FACTORY_TEST_DB` to a disposable PostgreSQL URI for `mvn verify`. The integration test uses real PostgreSQL and loopback Vert.x HTTP fixtures for GitHub pagination, dependencies, concurrent model requests, issue comments and project updates. It runs actual test processes and pushes to a temporary local Git remote, including rejection and failure scenarios. Without that setting the three database tests are skipped.

## Web Awesome monitor

Use the JWebMP Angular 2.0.3-SNAPSHOT containing SPI compiler support. Both JVM and native launches use GuicedEE SPI discovery. Generation is opt-in. With the database configured and the Java build complete, run from the repository root on Windows.

```powershell
$env:JWEBMP_PROCESS_ANGULAR_TS = 'true'
java --module-path "target/classes;target/dependency" -m darkfactory/za.co.gedmarc.Main factory.example.json --once
$env:JWEBMP_PROCESS_ANGULAR_TS = 'false'
Push-Location webroot/webroot/darkfactory
npm install --legacy-peer-deps
npm run build-prod -- --delete-output-path=false
Pop-Location
./setup-junctions.ps1
```

The junctions expose the local UWE installation under `public` and `dist/jwebmp/browser`. Run the script again after rebuilding. Override `-InstallParts` for another location. On Unix link `webawesome` and `fontawesome` in both directories to the Web Awesome distribution and Font Awesome SVG directory respectively. Keep licensed assets outside Git. Angular may warn about external theme styles during CSS inlining. The browser loads them from the local links.

### Hosted kits

For a hosted build, set `FACTORY_WEB_AWESOME_KIT` to the Web Awesome browser kit code before generating Angular. Link the Font Awesome kit in the Web Awesome kit settings. The generated page loads that single kit, which supplies the theme and icon library. Skip the local junctions and build in a separate output directory without linked licensed assets. The kit code is visible to browsers. Never supply a package token or private key.

Use `localhost` for local kit previews. The linked Font Awesome service returned 403 for the numeric loopback origin during verification. Check that the intended hostname is allowed by both kits before going live. To return to local assets, unset the variable, regenerate and rebuild.

### Running the monitor

Start the application without `--once` and open the configured HTTP port. The dashboard reads `GET /api/monitor/history` on load and on Refresh. This does not trigger a reconciliation. History access defaults to HTTP 403. For local use set `FACTORY_MONITOR_ENABLED=true` and bind to `127.0.0.1`. The API checks for a same-origin loopback browser request. Keep this installation off forwarding proxies and public hosts.

#### Live activity and administration

Live activity refreshes every ten seconds, separately from the historical date filters. The counters represent board scans, active issue jobs and model workers on this process. The chart includes the current hour and 23 preceding hours. The expanded feed shows up to 50 recent events and calls from PostgreSQL. Guest and member responses contain only timestamps and states for these events. Administrator responses also include active issue titles, board identifiers, agents and models.

Local **Administration** requires both `"administrator": true` and a wildcard organization grant in the server account file. The dashboard cannot grant this permission. Other accounts with full repository access cannot use the administration endpoints.

- **Users** creates accounts, resets passwords and edits private organization grants. Choose the repository owners, then save. Leave the password blank to keep it when editing. Saving changes replaces the local file atomically. The dashboard never returns password hashes. Keep a terminal available to bootstrap the first administrator.
- **Project boards** stores selection and polling in `factory_board_selection` across restarts. **Select** includes a board in full scans. **Start** selects it, queues an immediate scan and repeats until **Stop**, even if you close the browser. Existing selected boards keep polling off until started. **Stop** cancels the timer and queued scans, deselects the board and prevents waiting issues from starting. Active issues finish, including any approved push. The board can show **Finishing** during this time.
- **Configure → Fallback interval (minutes)** accepts 1–1440 whole minutes and defaults to 30. Existing saved intervals are retained. Each interval begins when the previous batch finishes, including after failures. Changing the interval while waiting restarts the timer. The next poll time appears in the browser's local time. Full scans reset the timers for polling boards. Service restarts restore polling, while one-shot runs perform only their usual single scan.
- Starts wait for the current batch to finish. Repeated queued starts for one board share a scan. **Scan selected boards** and console refresh request a full scan, which also covers queued boards. A selected board stays eligible after its scan. Monitor mode only checks eligibility. RUN can dispatch scoped work.
- **Requests** accepts a target, title and Markdown request. Review the destination before confirming creation on GitHub. An issue can be attached to a board. A project receives the request as its README. If the second operation fails, the result links to the created object and reports the incomplete step. New boards can be selected by owner and number before the next import. Creating an issue does not authorize delivery or populate the local archive.

GitHub submissions require `FACTORY_GH_CLI=true` and an authenticated `gh` executable on the service account's PATH. This also enables paginated GitHub reads when no token is configured. With both `FACTORY_GH_CLI=true` and `FACTORY_GH_EXECUTION_CLI=true`, execution uses the CLI account in preference to the configured API token for GitHub reads, comments and board updates. The factory uses `gh auth git-credential` for GitHub HTTPS remote checks and pushes, scoped to those Git processes. SSH remotes retain their existing SSH authentication. Verify the service account with `gh api user --jq .login` before starting work. Provider authentication is separate.

#### Configuring a board

Sign in as a configured administrator and open **Administration → Project boards → Configure**. The administrator can specify executable commands, so restrict this account to the trusted operator of the factory host.

1. Choose **Monitor only** or **Run scoped issues**, a required issue label, concurrency and a default runner. Global limits still apply. In **Agents**, choose one implementer, at least one reviewer and any advisors. Set each agent's instructions, model, effort and optional runner override. REST overrides an inherited CLI runner. Switching providers may require a different runner.
2. In **Workspaces**, add repositories owned by the board organization. Supply an existing checkout on the factory host. Enter the test executable and each argument on separate lines, then a timeout in seconds. Assign each issue number its own list of relative files, one per line. RUN requires a scoped issue and tests. Avoid overlapping paths across issues and boards.
3. Check **Review** before saving. PostgreSQL stores a versioned override for this board. If another session saves first, reload administration before editing again. **Restore defaults** removes the override. Both actions preserve the selection. A newly configured board outside the startup configuration stays paused until selected.
4. Select the board when ready. Changes apply at the next scan, including scheduled scans. Saving starts no work and running jobs keep their original settings. Scanning a selected RUN board can update GitHub, send scoped files to agents, run tests and push approved changes.

Provider endpoints and credentials stay on the server. An agent with the same name and provider as its startup template inherits its endpoint and key configuration. Custom prices also require a matching model. New REST agents use provider defaults and the service environment variables `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` for hosted providers. Verify service-side runner authentication, GitHub access and checkout availability before selecting RUN.

#### Hybrid board pickup

**Start** arms webhook pickup and the fallback timer for a board. **Stop** disarms both without affecting other boards. The organization subscription stays registered. **Select** alone enables full scans only. The local Project boards screen shows whether a signing key is configured, the most recent authenticated delivery at page load and the next scheduled scan. Without a signing key the board uses polling alone.

Configure an organization webhook for `projects_v2_item`, `issues` and `issue_dependencies`. Send JSON to `https://factory.guiced.net/api/github/webhook` with TLS verification and a random signing secret. Point `FACTORY_WEBHOOK_SECRET_FILE` to the corresponding restricted UTF-8 file on the factory host. Both the site and factory check the signature against the original bytes. Item notifications are matched by organization and project node ID. Issue notifications match explicitly scoped repository issue numbers. The factory queues a normal scan and repeats all eligibility checks before dispatch. Changes to unrelated issues may only be noticed during the fallback scan.

The optional [native site service](../tools/site/README.md) keeps the execution host off the public network. Set `FACTORY_WEBHOOK_INBOX_KEY_FILE` to its separate inbox access key to subscribe over outbound HTTPS. `FACTORY_WEBHOOK_INBOX_HOST` can override the connection address when necessary. TLS still verifies factory.guiced.net. The webhook inbox receives only aggregate activity counts and state. Run one subscriber per inbox. In-memory notifications can be lost during an outage. The fallback scan covers these gaps.

#### Hosted board administration

Set `FACTORY_SITE_BOARDS=true` on the execution host to enable the [hosted board controls](../tools/site/README.md#board-administration). This uses the existing site access key and a separate HTTPS synchronization endpoint. The hosted Angular dashboard shows **Administration** to the account configured in the hosted login file. The site waits for the execution host to confirm each save, start or stop. Use **Refresh boards** after a timeout. An offline host cannot accept changes.

Use the hosted editor for polling intervals, concurrency, model selection within a provider and effort. The local editor retains control over execution mode, providers, agent definitions, workspaces, commands and issue scope. Board state is shared across the two views. Archive content on the hosted site remains a snapshot.

#### Monitor accounts

Guests see every archived public repository. A signed-in member also sees private repositories whose owner is in their `organizations` list. Matching uses the first component of `owner/repository`, ignoring case. A grant for a project board's organization never grants other owners' repositories. Issues without a visible project appear in **Other repositories** without disclosing private board metadata. Only full-access users can see private boards, cross-repository timeline links and runtime logs.

The service reads `~/.darkfactory/users.json` (override with `FACTORY_USERS_FILE`). Each key under `users` is a case-sensitive username. A null password hash disables login. An empty organization list grants public access only. The wildcard grants full access, including factory logs. Treat the file as sensitive and keep it outside the checkout and web root with service-account-only permissions.

```json
{
  "users": {
    "operator": {"administrator": true, "passwordHash": null, "organizations": ["*"]},
    "reader": {"passwordHash": null, "organizations": ["GuicedEE", "JWebMP"]}
  }
}
```

Run these examples as the account running the monitor. The helper prompts privately for new passwords and stores a salted PBKDF2-SHA256 verifier. A previous standalone owner verifier is no longer used. Set the password once in the new file.

```powershell
# Set up an administrator or migrate an existing full-access account without resetting its password
python tools/setup_owner.py operator --administrator --organizations '*'
# Revoke administration while retaining full repository access
python tools/setup_owner.py operator --no-administrator
# Add a member, or update the grants of an existing member
python tools/setup_owner.py reader --organizations GuicedEE JWebMP
# Rotate an existing password
python tools/setup_owner.py reader --password
# Revoke all private repository grants
python tools/setup_owner.py reader --organizations
```

Choose **Sign in** and enter the username and password. Guiced REST handles sign-in and sign-out. The server checks the account file on authenticated requests. Editing the account or removing it invalidates its previous session on the next request. Sessions expire after 30 minutes of inactivity or server restart.

Repository and project visibility reflect the last import. Run `python tools/import_github.py --visibility-only` to refresh access metadata for archived records after GitHub visibility changes, then refresh the dashboard. The monitor does not check GitHub on each request.

The scorecards cover the latest 500 events and 500 calls independently across configured projects. Counts and timelines may omit older activity. Known cost combines priced calls, including estimates. Inspect a call for its cost source, token counts, timing and result. Raw prompts, outputs, standard error, event detail and provider usage documents stay in PostgreSQL.

Use Issues to see each issue’s latest workflow event, falling back to the latest call for issues seen only during a scan. Select a legend entry for calls of that kind. Poll audits show completed and failed board scans, including item and eligibility counts when available. Each scan links its calls and claims by run ID. Search accepts issue keys, project numbers, agents, models and run IDs. Times use the browser’s local zone.

### Local GitHub project history

Use an authenticated GitHub CLI with read access to the intended GuicedEE projects, including private ones. Run `python tools/import_github.py` from this checkout. It uses psql on 127.0.0.1 port 5432 with database `darkfactory_ide`, PGUSER (default `postgres`) and existing local PostgreSQL authentication. Select a role with permission to create the archive tables. Do not run the import against a shared installation. Issue descriptions and comments can contain private data.

The importer reads open and closed projects, issues, comments, closure and reopening events, commit references and linked work. It skips non-issue board items and unavailable content. One transaction upserts four `factory_github_*` tables using GitHub node IDs. Previous records remain if later absent from GitHub. This is an archive, not a live mirror. Repeat the import to pick up edits. No dispatch, model calls, synthetic usage or changes to GitHub occur during import.

For local viewing only, set `HTTP_HOST=127.0.0.1`, `FACTORY_MONITOR_ENABLED=true` and `FACTORY_GITHUB_HISTORY=true` with the same database. Serve a self-hosted build on localhost without a forwarding proxy. The project endpoint requires a same-origin browser request over IPv4 loopback. Keep the archive disabled for hosted environments. Refresh rereads PostgreSQL.

Projects lists one card per imported board, including empty boards. Open and closed project counts use the imported board state. Select a card for its charts and recent issues, then choose View issues to browse the matching list. Issue descriptions use Web Awesome Markdown with embedded HTML and images disabled. Source shows the original text. Group by organization or repository. A project spanning several repositories appears in each corresponding group with just that repository’s counts. The scorecards count each board or issue once. Project state and issue state filters are independent. Runs, Calls and Poll audits use recorded runtime data. State filters exclude runtime records without a matching imported entity. Polls have no issue state.

Use the sidebar to filter cards, trends and lists. Velocity counts creations and closures, including repeat closures. The archive combines structured GitHub run reports with factory records. It counts identical run receipts on the same issue once and groups failed factory records by run ID. Agent time sums reported durations and model call time, so parallel work can exceed elapsed wall time. Tokens include cache activity.

The factory records numeric `ai_credits` or `aic` supplied at the top level or inside `usage` when every contributing event reports credits. USD comes from reported costs, harness estimates or configured rates. The dashboard totals known values independently. A dash means no measurement was available. Runs and Calls use the latest 500 events and 500 calls, while project charts use all matching history.

#### Historical estimates

The monitor fills gaps at display time, preserving the original records and any supplied amount (including zero). **Est.** marks a total containing any estimates, including configured or harness prices. Estimates use a 2026-12-20 snapshot of the [OpenAI standard Codex credit rates](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) and [standard short-context API prices](https://developers.openai.com/api/docs/pricing?context-length=short&latest-pricing=standard). Each triple gives uncached input, cached input and output per million tokens.

| Model | Codex AIC | API USD |
| --- | --- | --- |
| GPT-6.1 Terra | 25 / 1.25 / 125 | 1 / 0.05 / 5 |
| GPT-6.2 Sol | 50 / 2.5 / 250 | 2 / 0.10 / 10 |
| GPT-6.3 Astra | 200 / 10 / 1000 | 8 / 0.40 / 40 |

Each estimate sums the three token counts multiplied by their corresponding rates and divides by one million. The monitor requires all three counts and an exact model match. It skips separate cache writes and only estimates credits for Codex. USD is an API-equivalent comparison. The archive cannot establish individual context lengths, speed tiers, negotiated pricing or actual billed amounts. The two units describe the same work and should never be added together.

The initial period runs from three calendar months ago through today, inclusive in local time. Select a preset, enter dates, drag across the chart to select a range, drag the highlighted area to move it, or resize its edges. Zoom keeps a range ending today anchored to today. The chart shows days with issue activity or runtime records, grouped into bins on a logarithmic scale. An issue counts when it was created, updated, closed, or has recorded work in the period. Active only hides boards without matching activity. The filters use the latest imported state, not a reconstruction of states on earlier dates.

Run `python tools/check_monitor.py` with Playwright and Edge against the running local dashboard on port 8080. The browser substitutes synthetic API responses to exercise empty boards, shared issues, grouping, independent filters, month boundaries and dragging without changing PostgreSQL.
