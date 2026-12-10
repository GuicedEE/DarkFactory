# GuicedEE Dark Factory

Tooling for delivering GuicedEE work with subagents: a fully labelled GitHub issue is the specification, one subagent works each Ready issue in an isolated clone, the result is pushed directly to the default branch, evidence is a comment on the issue and the agent moves the board status. The only checkpoints are protected actions such as release, publication, deployment, deletion and secrets.

The protocol and guardrails live with the rest of the suite documentation in DevelopmentSuite:

- [Delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md)
- [Direct-push authority and protected actions](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-GUARDRAILS.md)
- [Project board](https://github.com/orgs/GuicedEE/projects/13)

## Planned tooling

| Tool | Purpose | Issue |
| --- | --- | --- |
| Queue resolver | Read a Projects v2 board and print Ready issues in blocker order, grouped into parallel slices | [DarkFactory#2](https://github.com/GuicedEE/DarkFactory/issues/2) |
| Board validator | Fail any issue missing labels, estimates, forecast dates or matching blockers | [DarkFactory#3](https://github.com/GuicedEE/DarkFactory/issues/3) |
| Orchestrator | Work the next parallel slice with one subagent per issue | [DarkFactory#4](https://github.com/GuicedEE/DarkFactory/issues/4) |
| Board drive | Keep working until the board is complete, with stop conditions, a pause switch, a status comment and a self re-dispatch before the job limit | [DarkFactory#15](https://github.com/GuicedEE/DarkFactory/issues/15) |
| Run ledger | Record progress, cost and human interventions for each run | [DarkFactory#1](https://github.com/GuicedEE/DarkFactory/issues/1) |
| Adoption kit | `python -m darkfactory adopt init` writes the caller workflow, issue template and routing policy into a repository; `adopt check` reports what the repository still lacks | [DarkFactory#16](https://github.com/GuicedEE/DarkFactory/issues/16) |

## Running it from GitHub Actions

[docs/actions.md](docs/actions.md) describes the reusable workflow [.github/workflows/drive-board.yml](.github/workflows/drive-board.yml) and the caller template [templates/dark-factory-caller.yml](templates/dark-factory-caller.yml): issue events and a 15-minute board poll start the orchestrator as the GitHub App on an online self-hosted runner when there is one and on a GitHub-hosted runner otherwise (or whichever the maintainer forces), with the secrets and App permissions the maintainer must create listed there.

**Adopting a repository:** [docs/adopt.md](docs/adopt.md) covers `python -m darkfactory adopt init` and `adopt check`, the App installation, the secrets and variables, the ruleset bypass for the App (the deliberate exception, with its revert), runner labels, the pause switch and what stays protected. Each protected step is marked and has its revert.

## Layout and tests

Python 3.11+, standard library only, with the GitHub CLI (`gh`) for GitHub access. Everything reads or writes a board snapshot ([darkfactory/snapshot.py](darkfactory/snapshot.py)), so tests run on recorded fixtures.

```
python -m unittest discover -s tests -t .
```

## Status

Planning. Nothing here is released. Work is tracked on the project board above, and the issues above live in this repository.

## Licence

Apache License 2.0.
