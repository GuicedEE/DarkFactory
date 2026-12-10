Scenario: skipped.
Rule: documentation-only
Reason: The issue adds one document with stated content. No code, build file, test, workflow, script or generated output is touched.
Acceptance items checked directly at verification:
- The document exists: `test -f docs/Thing.md`
- It has a Purpose heading: `grep -n "## Purpose" docs/Thing.md`
Recorded by: scenario subagent at 2026-12-10 08:00 UTC. The maintainer may override by comment.
