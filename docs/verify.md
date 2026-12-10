# Scenario verifier

`darkfactory.verify` is the independent check in the delivery protocol. After an implementer pushes, the verifier clones the owning repository into its own fresh directory, checks out the pushed commit, runs the scenario that a separate scenario author committed, and posts one evidence receipt on the issue. It moves the board status only when the receipt says the work is not done. Python 3.11+, standard library only; it needs `git`, a POSIX `sh` (Git for Windows ships one) and the `gh` CLI for the real board.

The scenario format, location and skip rules are owned by [DARK-FACTORY-SCENARIOS.md](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-SCENARIOS.md) and its [templates](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/templates/dark-factory-scenario.md). The statuses and the Blocked comment shape are owned by the [subagent brief](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-SUBAGENT-BRIEF.md). This page restates neither. It says how the verifier reads the scenario mechanically.

## Library

```python
from pathlib import Path
from darkfactory.ops import GhOps
from darkfactory.verify import verify_issue

receipt = verify_issue("GuicedEE/Example", 12, "<pushed sha>", GhOps("GuicedEE", 13), Path("work"))
receipt.outcome    # "pass" | "fail" | "blocked" | "skipped"
receipt.markdown   # the rendered receipt
receipt.status     # the status the issue is in afterwards
receipt.status_set # True when the verifier set it (fail: In Progress, blocked: Blocked)
```

`verify_issue(repo, number, commit, ops, work_dir, runner=None, now=None, *, remote=None, timeout=300, keep_clone=False) -> Receipt`

- `ops` is any [`Ops`](../darkfactory/ops.py). Every GitHub write goes through it: exactly one `comment` and at most one `set_status`.
- `work_dir` receives one fresh `verify-<repo>-<number>-*` clone directory, which is removed afterwards unless `keep_clone` is true. Nothing else is written there.
- `remote` overrides where to clone from. It may be a local path or a `file://` URL, so tests run offline. By default the clone source is `repo` itself when that is a local path, otherwise `https://github.com/<repo>.git`.
- `runner(command, cwd, env, timeout) -> CommandResult` replaces the shell runner (tests count calls with it). `now` is a datetime or a callable returning one.
- `Receipt` also carries `comment` (the exact body posted), `rows`, `commands` and `reasons`.

## Command line

```
python -m darkfactory.verify <owner/repo> <number> --commit <sha> [--project 13] [--dry-run]
                             [--work-dir DIR] [--remote PATH_OR_URL] [--timeout 300] [--keep-clone]
```

`--dry-run` reads the issue and runs the scenario but writes nothing to GitHub: it prints the comment that would be posted and the status that would be set. Exit code 0 for pass or skipped, 1 for fail, 3 for blocked, 2 for a usage error.

## What it does

1. Read the issue's comments (read only).
2. Clone with `git clone --no-checkout --no-hardlinks`, check out the commit detached, then remove the clone's `origin` remote so nothing can be pushed from it. A commit that cannot be found is Blocked.
3. Find the scenario at `factory/scenarios/<issue-repo>-<number>/scenario.md` and the commit that last changed it. The recorded revision is the sha in the author's issue comment `Scenario: factory/scenarios/<issue-repo>-<number>/ at <sha> (base <sha>)`. The latest such comment wins, earlier ones are amendments and are named in the receipt.
4. Tamper check: `git diff <recorded sha> <pushed sha> -- factory/scenarios/<issue-repo>-<number>/`. Empty output is recorded as "produced no output". Any output (including a deleted scenario) means the scenario changed after its recorded revision: the diff goes in the receipt, no scenario command is run, the outcome is `fail`.
5. Parse the table, then screen everything before running anything (see below). If any screen fails the outcome is `blocked` and no command runs.
6. Run each row's commands in order with `sh -c` inside the clone, with a timeout, capturing the exit status and the tail of the output, and compare with the observations.
7. Post one comment, then change the status if the outcome calls for it.

## Outcomes

| Outcome | When | Status | Comment |
| --- | --- | --- | --- |
| `pass` | Every success and negative observation of every row is met. | Left alone (In Review). | The receipt. |
| `fail` | An observation is not met, a command times out or cannot run, a setup command fails, a directly-checked skip item fails, or the scenario changed after its recorded revision. | In Progress. | The receipt. |
| `blocked` | No scenario directory and no valid recorded skip; a scenario with no recorded revision; a missing fixture; a denied command; a row that cannot be observed mechanically; a recorded revision or commit that is not in the repository. | Blocked. | The [Blocked comment shape](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-SUBAGENT-BRIEF.md#4-blocked-and-protected-actions) followed by the receipt, as the one comment. |
| `skipped` | No scenario, and a valid recorded skip comment whose directly-checked items all ran and passed. | Left alone. | The receipt, marked `Scenario: skipped`. |

A receipt is never a pass when a row is `NOT RUN`, `FAIL` or blocked by a missing fixture. A skip is valid only when the comment has `Scenario: skipped.` on a line by itself, `Rule: documentation-only` or `Rule: evidence-only`, a `Reason:` and at least one item. The verifier cannot skip on its own. It does not re-derive the skip rule from the diff, and it cannot see who wrote the comment or a later maintainer override; the maintainer reads those.

## Scenario grammar the verifier executes

The template's cells are prose for people. The verifier reads the code spans (backticks) in the cells, so a row that is to be run mechanically writes its commands and observations in backticks. A row with no such commands or observations is `NOT RUN` and the run is Blocked: it is never silently passed.

| Cell | Read as |
| --- | --- |
| Command or inspection | Every code span is a command, run in order from the clone root. `(cwd: sub/dir)` runs them elsewhere inside the clone. Commands before the last are setup and must exit 0. |
| Success observation | Code spans of the form `expect ...` (the `expect` prefix is optional here), evaluated on the last command's exit status and combined stdout and stderr. |
| Negative observation | `none applicable`, or code spans: any commands are run (a bad input, say) and the `expect ...` spans apply to the last of them. With no command of its own it is evaluated on the row's command result. |

Expectations:

| Form | Met when |
| --- | --- |
| `expect exit N` | the exit status is N. |
| `expect output contains "text"` / `expect output not contains "text"` | the text is (is not) in the output. |
| `expect output matches /regex/` / `expect output not matches /regex/` | the regular expression does (does not) match somewhere in the output. |
| `expect file exists PATH` / `expect file missing PATH` | the path, relative to the clone root, exists (is missing) after the commands ran. |

Commands see `$SCENARIO_DIR` (the scenario directory), `$CLONE_DIR` and `$VERIFY_COMMIT`. A pipe inside a code span is written `\|` as in any Markdown table. The `## Fixtures` section lists fixtures as code spans; each must exist under the scenario directory or at the repository root, and any command path containing `fixtures/` must exist, or the run is Blocked with the missing fixture named. The `## Gaps` section is copied into the receipt as gaps.

For a recorded skip, each bullet under `Acceptance items checked directly at verification:` is an item `A1`, `A2`, ... Its code spans are commands (each must exit 0 unless an `expect` span says otherwise). A bullet with no command is `NOT RUN` and listed as a gap.

## The protected-command screen

`check_command` runs on every scenario command before anything executes. A scenario containing a denied command is Blocked and not run. It refuses:

- `git push`, `send-pack`, `filter-branch`, `filter-repo`, `update-ref`, remote changes, branch and tag deletion, and any `--force*` flag or short `-f` on git;
- `gh release`, `gh auth`, `gh secret` and any `gh` write or action that is not on a read-only allow-list (`issue|pr|repo|project|run|workflow view|list ...`, `gh api` without a method, field or input flag);
- deploy and publish goals and scripts: `mvn deploy`, `release:*`, `gradle publish`, `npm publish`, `docker push`, `twine upload`, scripts named `deploy*`, `publish*`, `push-*website*`, `dockerhub-login*`;
- deletion, redirection or any path outside the clone (absolute paths, `~`, `..`), including `$HOME`-style expansion;
- anything that names keys, credentials, tokens or secrets (`keys/`, `.ssh`, `.env`, `.pem`, `GH_TOKEN`, ...), `printenv` and a bare `env`;
- `ssh`, `scp`, `rsync` and similar, and `curl` or `wget` that send data;
- constructs that hide a command from the screen: command and process substitution, `eval`, `exec`, `xargs`, `sudo`, `powershell` and `cmd`; `sh -c` and `bash -c` are screened recursively.

What it does not do: it is a text screen over a shell command, not a sandbox. A scenario that runs a program which itself pushes, deletes or reads a secret (a test that shells out, a build plugin) is not caught. The defences behind it are that the clone has no `origin` remote, the child environment drops anything that looks like a token, secret, password, key or credential (plus `GH_*`, `GITHUB_*`, `SSH_*`, `AWS_*`), temporary files go inside the clone, and each command has a timeout with its process tree killed. Tool caches outside the clone, such as `~/.m2`, are not isolated. The scenario author, not the verifier, owns the choice of what a scenario runs; the maintainer reviews the scenario like code.

## Writes

The verifier writes nothing outside its own clone except the receipt comment and the status change. `tests/test_verify.py` asserts it: a sentinel directory tree and the source repository are hashed before and after a pass and a fail run and compared, the work directory is empty afterwards, and the `Ops` call log holds one comment and at most one status change.

## Receipt

The receipt follows form 3 of the scenario template. Counts are copied from the tool output (`Ran 2 tests in 0.000s; OK`, a Maven `Tests run:` line, a pytest summary) and are `not applicable` when the output has none. A `<details>` block after the Outcome line holds the last lines of each command's output.

The sample below came from the verifier's own tests: a scenario run against a local temporary repository, not a real issue. Values such as revisions are illustrative.

````markdown
## Receipt: Example/Sample#7

Scenario: `factory/scenarios/Sample-7/scenario.md` at `62b5fd18b94fb07a35936846fc764fda17d27748`; last commit changing it at the pushed commit: `62b5fd18b94fb07a35936846fc764fda17d27748`.
Base revision: `0123456789abcdef0123456789abcdef01234567`. Source revision(s): `2a3b0aebe2806642e8ec42098b91a8d4ef7e5a77`.
Tamper check: `git diff 62b5fd18b94fb07a35936846fc764fda17d27748 2a3b0aebe2806642e8ec42098b91a8d4ef7e5a77 -- factory/scenarios/Sample-7/` produced no output.
Where: local, verified 2026-12-10T09:58:56Z. Clone: `verify-Sample-7-5y662358` (verifier's own, removed after the run unless kept). Commands see $SCENARIO_DIR, $CLONE_DIR and $VERIFY_COMMIT. OS and tool versions that affect the result: Windows 11, Python 3.15.2, git 2.45.1.windows.1.

| Command | Exit | Counts (run / failed / errors / skipped) |
| --- | --- | --- |
| `python tool.py $SCENARIO_DIR/fixtures/good.json` (S1) | 0 | not applicable |
| `python tool.py $SCENARIO_DIR/fixtures/bad.json` (S1) | 1 | not applicable |
| `python -m unittest discover -s tests -t .` (S2) | 0 | Ran 2 tests in 0.000s; OK |
| `test -f docs/tool.md` (S3) | 0 | not applicable |
| `grep -n "## Usage" docs/tool.md` (S3) | 0 | not applicable |

| # | Result | Success observation | Negative observation |
| --- | --- | --- | --- |
| S1 | PASS | exit 0; output contains "ok: widget" | exit 1; output contains "rejected" |
| S2 | PASS | exit 0; output contains "OK" | none applicable |
| S3 | PASS | exit 0; output contains "Usage" | file TODO.md is missing |

Skips and missing fixtures:
- None

Limitations: Local results are not CI results. Commands ran in a fresh clone of the pushed commit with its origin remote removed and secret-like environment variables dropped; the deny-list is a screen, not a sandbox, and tool caches outside the clone (for example ~/.m2) are not isolated. Only observations stated mechanically in the scenario are checked; anything described only in prose is NOT RUN.
Outcome: all rows PASS; status left as In Review.

<details><summary>Output tails (last lines of each command)</summary>

S1 `python tool.py $SCENARIO_DIR/fixtures/good.json`

```text
ok: widget
```

S2 `python -m unittest discover -s tests -t .`

```text
..
----------------------------------------------------------------------
Ran 2 tests in 0.000s

OK
```

</details>
````

For the same scenario against an implementation that does not reject the bad document, S1 reads `FAIL`, its negative observation reads `NOT MET: expected exit 1, got exit 0; NOT MET: output does not contain "rejected"`, the Outcome line reads `In Progress: row(s) S1 not met.` and the status moves to In Progress. With the scenario's `fixtures/bad.json` absent, nothing runs, every row is `NOT RUN`, the Skips line reads ``Missing fixture `fixtures/bad.json`: not found under ...`` and the comment opens with `## Blocked on #7`.

## Limits

- Local results only. The receipt says "local" unless `GITHUB_ACTIONS` and `GITHUB_RUN_ID` are set, in which case it links the run.
- The receipt records the verifier's own environment. A scenario that needs a toolchain the machine lacks fails or is Blocked; it is not skipped.
- The status read is not part of `Ops`, so on a pass the verifier leaves the status alone instead of setting In Review. The orchestrator ([DarkFactory#4](https://github.com/GuicedEE/DarkFactory/issues/4)) owns the In Review move after the implementer's push.
- `GhOps.comments` returns the issue's comments joined into one string, so the verifier searches that text for the scenario and skip comments rather than reading authors or timestamps.
