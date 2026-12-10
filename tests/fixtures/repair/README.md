# repair fixtures

`base/` is a small repository with an injected defect (`app.py` subtracts). `fixed/app.py` is the repair.
The java and javascript files exist so the guard tests can exercise language-specific markers; they are never run.
`base/factory/scenarios/DarkFactory-101/` stands in for an acceptance scenario that a repair must not edit.
