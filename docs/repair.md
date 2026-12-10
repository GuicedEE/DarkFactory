# Bounded failure repair

`darkfactory.repair` gives a failing issue a diagnosis and a bounded number of repair attempts, then escalates with a decision request. It is part of the orchestrator ([orchestrate.md](orchestrate.md)); it adds no service and no state outside the issue's comments. Python 3.11+, standard library only.

It follows the [delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md): a failure the agent cannot fix ends at Blocked, a check is never weakened to make it pass, and a bad push is fixed by a new revert commit, never a force-push ([guardrails section 3](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-GUARDRAILS.md)).

## What triggers a repair

An issue that reached In Review is checked by two optional gates, in this order:

1. `--check COMMAND` (`Orchestrator(checker=...)`): the command runs in a fresh clone of the tip of the default branch, without a shell (`python -m unittest discover -s tests -t .`; use forward slashes on Windows). Exit 0 passes, a non-zero exit or a timeout is `fail`, a command that cannot start or a clone that fails is `error`. It runs the repository's tests, which are code, with the operator's own account, in a throw-away clone.
2. The verifier (`--verify`, [verify.md](verify.md)). Only an explicit `fail` outcome (a failing receipt; the verifier has already moved the issue to In Progress) is repaired. `blocked` (the verifier could not decide) and a verifier that raises keep their old meaning: Blocked, no repair.

A failing gate goes to repair when `--repair-attempts N` is above zero. With `--repair-attempts 0` a failing verifier behaves exactly as before (the orchestrator sets Blocked with its Blocked comment), and a failing `--check` is a Blocked issue too, with no repair. The command line default is 2. The library default (`Orchestrator(repair_attempts=...)`) is 0, so code that does not ask for repair is unchanged.

## One attempt

For attempt k (numbered per issue, never reused):

1. Read the tip of the default branch with `git ls-remote` (`pre`). Post the started marker. Set the issue In Progress (once per repair).
2. Build the **diagnosis brief**: the issue brief of [orchestrate.md](orchestrate.md) (same repository, push mode, allowed paths, read-only scenarios, isolation), with a different opening line, a `DIAGNOSIS TASK` section (attempt k of N, the failing log, the record of the previous attempts), repair-specific delivery rules and a Diagnosis / Changed / Result / Needed report form. The brief says the orchestrator owns the board for the attempt, so the subagent does not set the status, tick boxes or comment, and it names the guard rules below.
3. Run it through the same `Executor` as the original run, in a fresh isolated clone (`<original clone>-r<k>`). `DARKFACTORY_REPAIR_ATTEMPT=<k>` is in the environment. An executor that raises, times out or exits badly is a failed attempt; it still counts.
4. Read the tip again (`post`).
   * `post == pre`: nothing was pushed. Result `failed`.
   * Otherwise the diff between the two commits goes through the **guard**. A violation, or a guard that cannot inspect the diff (fail closed), is `rejected` and escalates at once. The failing gate is not rerun.
   * Otherwise the gates run again at the new tip. Pass: `fixed`, the issue is set In Review and counted as a success (its dependants become dispatchable). Fail: `failed`, with the new failing log for the next attempt. Blocked or error from the gate ("cannot decide"): `failed` and escalates at once (`unverifiable`), because further attempts cannot be judged.
5. Post the attempt comment (below).

After `N` attempts without a `fixed`, the issue is escalated.

With `--log-dir`, each repair's brief and output filenames include the issue's repair attempt number `k` after the run attempt number. Claude uses `<repo>-<n>-a<run>-r<k>.brief.md` and `.out.json`. Codex uses `<repo>-<n>-a<run>-r<k>-codex.brief.md` and `.out.txt`. Each repair has its own files alongside the original run's logs. The issue comment summarises the repair, and Claude keeps its repair clone when it is dirty or has unpushed commits.

## What is recorded, and how a re-run counts it

Everything is a comment on the issue; nothing else is stored.

```text
<!-- dark-factory:repair issue=owner/repo#n attempt=k run=r state=started -->
<!-- dark-factory:repair issue=owner/repo#n attempt=k run=r result=fixed|failed|rejected -->
<!-- dark-factory:repair-escalated issue=owner/repo#n attempts=a limit=l reason=exhausted|rejected|unverifiable|error -->
```

`run` is the orchestrator's run attempt (the `attempt` of the `dark-factory:run` markers). The finished comment carries `**Diagnosed:**`, `**Changed:**`, `**Result:**` and `**Still failing:**` lines, the revisions before and after, the commits, a diff stat and, for a rejection, the offending diff summary, closed by `<!-- /dark-factory:repair -->`. The next attempt's brief is built from these lines. Log text copied into a comment has comment openers neutralised, so a log cannot forge a marker.

**The budget is the number of distinct attempts recorded since the latest escalation marker.** A started marker with no result (an orchestrator that died mid-attempt) counts. So a re-run on a board with one earlier attempt makes at most one more; with the budget used up it makes none and escalates; lowering `--repair-attempts` never causes extra attempts. An escalated issue is Blocked with a run marker, which the orchestrator never dispatches or promotes, so running it again does nothing until the maintainer returns the issue to Ready. That is the maintainer's decision, so it opens a new budget: attempts before the last escalation stay on the issue and in the briefs but no longer count against the limit.

## Escalation

When the budget is used up, an attempt is rejected, or the gates cannot decide, the orchestrator posts one comment and sets Blocked:

```text
<!-- dark-factory:repair-escalated ... -->
## Blocked on #n
**Attempted:** ...   **Stopped by:** ...   **Needed:** Decision required. ...
What was tried:      (one line per attempt: result, diagnosis, change, what still failed)
What still fails:    (the last failing log)
State of the work: ...   Status set: Blocked.
```

It is the Blocked comment shape of the [subagent brief](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-SUBAGENT-BRIEF.md#4-blocked-and-protected-actions) with the decision spelled out: for `exhausted`, whether the check or scenario is wrong, whether input is missing, or whether to allow more attempts; for `rejected`, the offending diff and the recovery rule. The issue's outcome in the run report is `blocked` (exit code 1) and its dependants are never dispatched.

**The orchestrator never pushes, reverts or force-pushes.** Its git use is read-only: `ls-remote`, and a throw-away `clone --no-checkout` for the guard or `clone` for `--check`. Where a rejected commit is already on the default branch it stays there; the escalation comment names it and recommends the guardrails recovery rule (a revert commit by the maintainer or a later agent, then a normal push).

## The guard

`check_diff(repo, pre, post, protected=("factory/scenarios/**",))` inspects `git diff -U0 -M pre post` and `git log --name-only pre..post`. A violation rejects the attempt. The paths in the brief's read-only list are protected too.

| Violation | Rule |
| --- | --- |
| `removed_test_file` | A test file is deleted, or renamed to a path that is not a test path. A pure rename that stays a test path is fine. |
| `removed_test_method` | A removed test definition whose name is not defined again in any test file of the diff (a renamed test counts as removed, on purpose); or, for markers that carry no name (`@Test`, `[Fact]`), more removed than added in the same file. Definitions recognised: Python `def test*`, Go `func Test*`, `it`/`test('name'` in JS and TS, JUnit `@Test`/`@ParameterizedTest`/`@RepeatedTest`/`@TestFactory`/`@TestTemplate` and `void test*`, C# `[Test]`/`[Fact]`/`[Theory]`/`[TestMethod]`/`[TestCase]`. |
| `skip_marker` | More lines in a file match a skip pattern after the attempt than before: `unittest.skip*`/`skipTest`/`expectedFailure`, `pytest.mark.skip|skipif|xfail`, `pytest.skip`/`xfail`/`importorskip`, `@Disabled*`/`@Ignore`, `[Ignore]`, JUnit `assume*` and `Assumptions.assume*`, `it.skip`/`xit`/`describe.skip`/`.todo`, Go `t.Skip*`, `skipTests`/`maven.test.skip`/`testFailureIgnore`, `continue-on-error: true`, and a test command made non-failing with `|| true`. Documentation files are not scanned. |
| `removed_assertion` | In a test file, more assertion lines are removed than added (`assert*`, `expect(`, `verify(`, `pytest.raises`, Go `t.Error*`/`t.Fatal*`, `fail(`). Changing the expected value of an assertion is one line out and one in, so it is not a removal. |
| `weakened_assertion` | A tautological assertion is added (`assert True`, `assertTrue(True)`, `assertEquals(1, 1)`, `expect(true).toBe(true)` and the like). |
| `scenario_edit` | Any path under `factory/scenarios/` (or another protected path) is added, changed, deleted or renamed, **including a change made and undone inside the range**, which the net diff would hide. |
| `history_rewritten` | `pre` is not an ancestor of `post`. A repair never rewrites history. |

A test file is a source file (extension of a common language) under a `test`, `tests`, `spec`, `specs`, `e2e` or `__tests__` directory, or named `test_*`, `*_test.*`, `*Test(s).*`, `*IT.java`, `*.test.*`, `*.spec.*`, `*_spec.rb`, `*Spec.*` or `conftest.py`.

### Limits, stated honestly

The guard is a mechanical heuristic over text, not a proof. It catches the five forbidden moves in their ordinary forms. It does **not** catch:

* a weakened assertion that is not tautological: a loosened comparison, a looser matcher, a changed expected value that now matches the bug, an assertion wrapped in a broad `try`/`except`, a test body reduced to `pass`;
* a skip by logic (`if os.environ.get(...): return`, an early `return`, an `if False:`) rather than by a marker, or a changed test selection (`pytest.ini`, `testpaths`, `-k`, a Maven or Gradle `exclude`, a CI matrix change), except the build and CI patterns listed above;
* production code that detects the test run and behaves differently;
* a removed Java or C# test replaced by another test in the same file (nameless markers are compared by count per file);
* removed test data or fixtures (only test source files are checked; binary files are noted, not inspected);
* tests in files that do not look like tests by the rules above, and code under a `test` directory that is really production code (that is flagged, a false positive);
* edits made through other branches or another repository.

It can also misattribute: the diff is everything on the default branch between the two tips. Another agent that pushed to the same repository in the same window (issues of one repository run together only with disjoint allowed paths, but they can still overlap in time) is in that range, so its commits are judged too. A violation found that way is reported with its commits listed so the maintainer can tell. A rename of a test is reported as a removal, so the maintainer decides. Each of those costs a Blocked issue, not a silent pass; the guard is meant to err towards escalating.

The guard rejects, it does not undo. If the subagent pushed a violating commit, it is on the default branch until the maintainer or a later agent reverts it.

## Other limits

* Repairs run one at a time on the orchestrator's main thread. Other subagents already started keep running in their own threads, but their results are processed after the repair ends.
* `--repair-attempts` applies to gates that exist. With neither `--verify` nor `--check` there is nothing to fail and nothing to repair.
* A repair brief has the same allowed paths as the original, so a failure whose cause is outside them cannot be repaired and ends escalated.
* A real subagent run has not been made: the local `claude` CLI is not logged in. The diagnosing subagent is exercised through the `Executor` interface with a fake that clones, commits and pushes to a local bare repository, as a real one would.

## Events

New event types, each with the usual `ts`, `project` and `pass` fields; the existing events are unchanged.

| Event | Fields |
| --- | --- |
| `check` | `issue`, `outcome` (`pass`, `fail`, `error`): the `--check` gate ran. |
| `repair_start` | `issue`, `attempt`, `ordinal`, `limit`, `base_sha`, `source` (`check` or `verifier`). |
| `repair_attempt` | `issue`, `attempt`, `ordinal`, `limit`, `result` (`fixed`, `failed`, `rejected`), `base_sha`, `head_sha`, `files`, `violations` (kinds), `elapsed_s`, `detail`. |
| `repair_escalated` | `issue`, `attempts`, `limit`, `reason`. |

With `--routing` ([routing.md](routing.md)) the diagnoser of every attempt is routed as role `diagnoser` (attempt number: started runs plus started repairs plus one, so the first repair is at least attempt 2 and an `attempt_min` rule escalates it). The `started` repair marker then also carries `role=diagnoser provider=... model=... effort=... rule=...`, and `repair_start` and `repair_attempt` carry `provider`, `model`, `effort` and `rule`. If no candidate can be used the repair loop does not start an attempt (none is spent): it escalates with `reason=error` and a comment that names every skip reason, and emits `route_held`. A provider that cannot start the diagnoser mid-attempt is replaced inside the attempt; if none is left the attempt is recorded as `failed` and escalates the same way. `Repairer(..., route=callable, runner=callable)` is the hook; without them the executor is used directly as before.

After a repair, `issue_finished` is the existing event: outcome `review` with a detail such as `repaired by attempt 2 (2 of 2)`, or `blocked` with `repair exhausted: ...`. The `verified` event is not repeated for rechecks; each `repair_attempt` is the record of its recheck.

## Library

```python
from darkfactory.orchestrate import Orchestrator, make_verifier
from darkfactory.repair import make_command_checker, check_diff

Orchestrator(..., verifier=make_verifier(), repair_attempts=2,
             checker=make_command_checker(["python", "-m", "unittest", "discover", "-s", "tests", "-t", "."]))
check_diff("path/to/clone", pre_sha, post_sha)      # GuardReport: .ok, .violations, .summary()
```

`darkfactory.repair.parse_history(comments, key)` returns the recorded attempts and what the limit has counted. `make_verifier` now returns a `VerifierOutcome`: a `str` that equals the outcome (`"fail"`) and also carries the receipt as `.log`, which is the failing log of a repair brief. A custom verifier may return the same, any object with `log` or `markdown`, or a plain string (the repair brief then carries the tail of the issue's comments).

## Tests

`tests/test_repair.py` runs offline: a local bare repository, a fake diagnosing subagent that clones, commits and pushes to it, `MemoryOps`, and one case with the real `darkfactory.verify` against the sample scenario. `tests/fixtures/repair/` holds the injected-defect repository and its repair.
