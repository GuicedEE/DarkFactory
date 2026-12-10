# Scenario for GuicedEE/DarkFactory#8

- Issue: https://github.com/GuicedEE/DarkFactory/issues/8
- Author: Codex (scenario-author subagent)
- Base revision: 75c00f6eddc63923093a28737d3b7e4f24150dca
- Issue body read: 2026-12-10 20:49:27 UTC

All commands run from the owning repository root. S1 and S2 use the same command; inspect the named test's result separately.

| # | Acceptance item (verbatim) | Command or inspection | Success observation | Negative observation |
| --- | --- | --- | --- | --- |
| S1 | A stubbed provider output that contains usage yields recorded token counts in the executor result and in the ledger. | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python factory/scenarios/DarkFactory-8/fixtures/check_usage.py` | `test_reported_counts_reach_result_and_ledger` passes: all, zero, and partial usage appear exactly in result details, ledger data, totals, and the issue row. | Missing, altered, or invented counts, or `unavailable` for reported usage, fail the corresponding subcheck. |
| S2 | Output with no usage leaves tokens 'unavailable' and never invents a number. | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python factory/scenarios/DarkFactory-8/fixtures/check_usage.py` | `test_missing_usage_stays_unavailable` passes: result details contain no usage or token fields, and both ledger totals and issue row say `unavailable`. | Any invented count or non-unavailable ledger token value fails. |
| S3 | All existing tests pass and the new behaviour has tests. | Run `PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -t .`; inspect `git diff 75c00f6eddc63923093a28737d3b7e4f24150dca HEAD -- tests` and the changed test files. | Suite exits 0; implementation-owned tests cover reported usage and absent usage. The independent scenario fixture alone does not satisfy the new-tests requirement. | Suite fails, or inspection finds no implementation-owned tests for the new behavior. |
| S4 | Record exact revisions, commands, actual results and limitations on this issue, distinguishing local from CI evidence. | `gh issue view 8 --repo GuicedEE/DarkFactory --comments` | Implementation delivery evidence on this issue names exact revisions and commands, actual results, limitations, and distinguishes local from CI evidence (including if CI was not run). | Evidence is absent, incomplete, or presents local results as CI results. |

## Fixtures

`fixtures/check_usage.py` is a hand-authored offline executable check. It runs itself as a stub Claude provider, emits specified JSON for all four token counts, zero counts, partial counts, or no usage, then sends the real executor result's details through synthetic orchestrator-shaped events into the ledger. It requires Python 3.11+ and no provider or network. No test file is added outside the scenario directory.

## Result at the base revision

At `75c00f6eddc63923093a28737d3b7e4f24150dca`, from the repository root, `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python factory/scenarios/DarkFactory-8/fixtures/check_usage.py` exited 1: two tests ran; the no-usage test passed, and the reported-usage test had 12 failing subchecks (result, ledger data, totals, and issue row for each of all, zero, and partial counts). The executor supplied no usage and the ledger showed `unavailable`. The passing no-usage case describes behavior already present at the base and alone proves no new behavior.

An earlier invocation of the same command failed both tests because the fixture's stub argument guard did not allow the executor's appended CLI arguments. The guard was corrected before the result above; that earlier failure was a fixture defect, not evidence about the implementation.

`git diff 75c00f6eddc63923093a28737d3b7e4f24150dca HEAD -- tests` exited 0 with no output. `rg -n 'usage|input_tokens|output_tokens|cache_creation_input_tokens|cache_read_input_tokens' tests/test_executor.py tests/test_ledger.py` exited 0 and found ledger tests using hand-built usage, but no executor usage test. S3's full suite was not run, as explained below. `gh issue view 8 --repo GuicedEE/DarkFactory --comments` exited 0; the comments contain no implementation delivery evidence, so S4 is not met at the base. No CI was run by this author.

## Gaps

- S3 cannot be fully run in this author session: the existing suite invokes `git add`, `git commit`, and other Git writes in temporary test repositories, which this run's delivery rules prohibit. The implementer or verifier must run the full suite and inspect implementation-owned new tests.
- S4 requires the implementer's future delivery evidence; the verifier must inspect that issue comment after implementation.
- S1 and S2 use a stub provider and synthetic event stream, not a live provider or a complete orchestrator run. They do not verify provider-specific output outside the supplied JSON cases.
