# Run Dark Factory

The Java 25 application starts GuicedEE in SPI mode and uses its Vert.x instance for REST, local events and the PostgreSQL client. Mutiny coordinates agent and issue completion. It runs independently of Python, gh and agent CLIs.

## Start

Use an existing PostgreSQL database with permission to create tables and indexes. Set `DARK_FACTORY_DATABASE_URL` to a PostgreSQL URI in the process environment. Supply `GITHUB_TOKEN` for private projects or authenticated rate limits. The application reads Projects and Issues. RUN teams with `updateGitHub` enabled also need write access to those resources. Anonymous requests are suitable for a single public scan. Each scan needs at least two REST calls per project.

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

The example monitors GuicedEE project 13. Omit `--once` to keep the application running. Startup reconciles the configured projects once. Enter `refresh` in the console or send a local Vert.x event to `darkfactory.refresh` to pick up external edits. Enter `stop` to drain work and exit. No periodic queries or inbound listeners are used. Supply a private `factory.json` for the no-argument launch. Restart to load changes. GuicedEE controls console and file logging. Set `GUICEDEE_LOG_LEVEL=INFO` to see project, run, issue, agent and state. The application keeps prompts, responses and credentials out of progress messages.

## Run agents

Add an orchestrator per project, each with a unique name and project number. Set `mode` to `RUN` and configure the exact existing UTF-8 files the team can read and replace for each issue. For example, set `workspaces` to `{"GuicedEE/Example":"C:/Java/Example"}` and use this value for `files` in a test project with the corresponding issue.

```json
{"GuicedEE/Example#42":["src/main/java/example/Service.java","src/test/java/example/ServiceTest.java"]}
```

Only open, unarchived Ready issues with the configured label and scope enter execution. Every native blocker must be Done on the project and closed as completed. The application reads existing local files under the mapped workspace root and fingerprints their content with SHA-256. The issue text and those files go to the configured model endpoints. Use endpoints authorized to receive that data. Protect database access because history includes generated code and review text.

Each agent specifies a name, role, model ID and instructions. Use the exact model ID served by the endpoint. Provider options are

| provider | Default endpoint | Credentials |
| --- | --- | --- |
| Local | http://localhost:8080/v1/chat/completions | Optional keyEnv |
| ChatGPT (default) | https://api.openai.com/v1/chat/completions | keyEnv names a bearer token variable |
| Claude | https://api.anthropic.com/v1/messages | keyEnv names an API key variable |

An explicit `endpoint` overrides the full URL. Remove the sample local URL when switching to a hosted provider. Use HTTPS outside loopback. For compatible chat models, `effort` accepts Low, Medium or High. Local endpoints must support JSON object output and non-streaming chat completions.

Advisors run together, one implementer uses their advice, and reviewers examine the resulting files concurrently. Every reviewer must approve for export. `maxIssues` and `maxAgents` apply across the process, with `concurrency` limiting issues per project. Each completion immediately releases capacity to queued work. PostgreSQL deduplicates claims by issue and GitHub updated_at across processes and restarts. A failed or interrupted claim remains recorded. Investigate the run before updating the issue to trigger a new revision.

## Inspect output

```sql
SELECT recorded_at, project, orchestrator, issue, run_id, agent, role, model, state
FROM factory_history ORDER BY recorded_at DESC LIMIT 50;
```

Inspect `detail` for the source fingerprint, results and reviewer feedback. Export a REVIEWED run by UUID to a new patch file in the working directory.

```powershell
.\target\darkfactory.exe factory.json --export $run
git apply --check "$run.patch"
```

Check the patch in the target repository against the original local files. Review and run the owning repository's tests before delivery. REVIEWED means model approval only. With `updateGitHub: true`, RUN posts progress comments and moves Ready work to In Progress, then In Review or Blocked. The example disables writes. The runtime never executes generated code, pushes changes or closes issues.

## Verify

Set `FACTORY_TEST_DB` to a disposable PostgreSQL URI for `mvn verify`. The integration test uses real PostgreSQL and loopback Vert.x HTTP fixtures for GitHub pagination, dependencies, concurrent model requests and duplicate suppression. Without that variable the database test is skipped.
