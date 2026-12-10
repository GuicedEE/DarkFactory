# Scenario for GuicedEE/DarkFactory#9

- Issue: https://github.com/GuicedEE/DarkFactory/issues/9
- Author: Codex, scenario author subagent
- Base revision: 8e23a9778b1335f022357ab1add23c92c23e217d
- Issue body read: 2026-12-10 21:03:51 UTC

All commands run from the repository root. Run S3 in an environment permitted to create and push commits in temporary local repositories; the tests do this offline.

| # | Acceptance item (verbatim) | Command or inspection | Success observation | Negative observation |
| --- | --- | --- | --- | --- |
| S1 | After an original run and two repair attempts the log directory holds three distinct logs. | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python factory/scenarios/DarkFactory-9/fixtures/check_logs.py` | Exit 0; Claude and Codex each report three distinct brief paths and three distinct output paths, with all original contents preserved. Repair names identify the actual attempt numbers 5 and 6. | Exit nonzero if either executor overwrites, loses or reuses a path, or does not identify the repair attempt. |
| S2 | docs/repair.md no longer lists the overwrite limitation. | Inspect `docs/repair.md`; also run `rg -n -i 'overwrit\|replace the original\|original run.s attempt number' docs/repair.md`. | The document no longer claims repair logs overwrite the original; no equivalent limitation remains elsewhere in the document. | The old limitation or a paraphrase remains. An `rg` hit must be inspected in context, since it need not be a limitation. |
| S3 | All existing tests pass and the new behaviour has tests. | Run `PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -t .`; inspect `git diff 8e23a9778b1335f022357ab1add23c92c23e217d HEAD -- tests` and the changed tests. | Suite exits 0 without failures or errors; review confirms tests exercise the repair log preservation behaviour, including original and multiple repairs, and are run by the suite. | A failing or errored test, or missing/ineffective tests for the new behaviour, fails the row. Report skips and their reasons. |
| S4 | Record exact revisions, commands, actual results and limitations on this issue, distinguishing local from CI evidence. | `gh issue view 9 --repo GuicedEE/DarkFactory --json comments --jq '.comments[].body'`; inspect the implementation evidence comment. | The comment gives exact base and delivered revisions, commands and actual results, limitations, and identifies which evidence is local and which is CI (or explicitly says CI was not run). | Missing, ambiguous or invented revision, command, result, limitation, or local/CI attribution fails the row. |

## Fixtures

`fixtures/check_logs.py` runs the actual repair loop and both headless executor implementations with an offline Python subprocess in place of the external agent CLI. A simulated in-memory board contains a previous repair and escalation, so this cycle uses repair numbers 5 and 6, while the original run number is 37. The simulated branch tip stays unchanged, causing both repairs to fail without any Git operations. The script snapshots each brief and output immediately and compares them after both repairs; it leaves its temporary log directory under the system temporary directory for inspection. The fixture was authored for this scenario. No test file is committed outside the scenario directory.

## Result at the base revision

- S1: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python factory/scenarios/DarkFactory-9/fixtures/check_logs.py` exited 1. Claude used `Example-Tool-901-a37.brief.md` and `Example-Tool-901-a37.out.json` for all three runs; both the original and repair 5 contents were overwritten, and neither repair name identified its number. Codex produced separate original, `r5`, and `r6` brief and output paths and retained their contents; that provider already passed at the base and its pass alone does not prove the change. Logs were left in `/tmp/darkfactory-9-scenario-1pqiqeky`.
- S2: `rg -n -i 'overwrit|replace the original|original run.s attempt number' docs/repair.md` exited 0 and found the overwrite limitation on line 97; FAIL.
- S3: `git diff 8e23a9778b1335f022357ab1add23c92c23e217d HEAD -- tests` exited 0 with no output. Existing Codex tests already cover distinct repair paths; there is no issue-9 test change at the base. The full suite was not run; see Gaps.
- S4: `gh issue view 9 --repo GuicedEE/DarkFactory --json comments --jq '.comments[].body'` exited 0; only prerequisite promotion and scenario-author start comments were present, with no implementation evidence; FAIL at base as expected.

## Gaps

- S3: The full suite was not run at the base. It creates local Git repositories and invokes `git add`, `git commit` and `git push`; the author-run delivery rules prohibit those commands and writes to `.git`. Run the suite during verification where those operations on temporary repositories are allowed. The new-test inspection also requires the implementation revision.
- S1 uses a simulated agent and branch tip; it does not exercise a real provider account, real remote repository, or the routed fallback path. It checks both brief and output logs for two repairs after a prior escalation.
- S4 requires the implementer's eventual evidence comment; it cannot pass before that comment exists.
