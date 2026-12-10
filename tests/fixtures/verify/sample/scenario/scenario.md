# Scenario for Example/Sample#7

- Issue: https://github.com/Example/Sample/issues/7
- Author: scenario subagent
- Base revision: 0123456789abcdef0123456789abcdef01234567
- Issue body read: 2026-12-10 08:00 UTC

| # | Acceptance item (verbatim) | Command or inspection | Success observation | Negative observation |
| --- | --- | --- | --- | --- |
| S1 | The tool accepts a valid document and prints its name, and rejects a document with no name. | `python tool.py $SCENARIO_DIR/fixtures/good.json` | `expect exit 0` and `expect output contains "ok: widget"` | `python tool.py $SCENARIO_DIR/fixtures/bad.json` then `expect exit 1` and `expect output contains "rejected"` |
| S2 | The tool's unit tests pass. | `python -m unittest discover -s tests -t .` | `expect exit 0` and `expect output contains "OK"` | none applicable |
| S3 | The tool is documented under a Usage heading and leaves no TODO file behind. | `test -f docs/tool.md` and `grep -n "## Usage" docs/tool.md` | `expect exit 0` and `expect output contains "Usage"` | `expect file missing TODO.md` |

## Fixtures

- `fixtures/good.json` a document with a name, written by hand.
- `fixtures/bad.json` a document without a name, written by hand.

## Result at the base revision

S1 fail: tool.py not found. S2 fail: no tests directory. S3 fail: docs/tool.md not found.

## Gaps

None
