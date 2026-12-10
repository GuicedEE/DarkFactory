# GuicedEE Dark Factory

Tooling for delivering GuicedEE work with subagents: a fully labelled GitHub issue is the specification, one subagent works each Ready issue in an isolated clone, the result is pushed directly to the default branch, evidence is a comment on the issue and the agent moves the board status. The only checkpoints are protected actions such as release, publication, deployment, deletion and secrets.

The protocol and guardrails live with the rest of the suite documentation in DevelopmentSuite:

- [Delivery protocol](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-AGENTIC-STANDARDS.md)
- [Direct-push authority and protected actions](https://github.com/GuicedEE/DevelopmentSuite/blob/master/docs/DARK-FACTORY-GUARDRAILS.md)
- [Project board](https://github.com/orgs/GuicedEE/projects/13)

## Planned tooling

| Tool | Purpose | Issue |
| --- | --- | --- |
| Queue resolver | Read a Projects v2 board and print Ready issues in blocker order, grouped into parallel slices | [DevelopmentSuite#289](https://github.com/GuicedEE/DevelopmentSuite/issues/289) |
| Board validator | Fail any issue missing labels, estimates, forecast dates or matching blockers | [DevelopmentSuite#303](https://github.com/GuicedEE/DevelopmentSuite/issues/303) |
| Orchestrator | Work the next parallel slice with one subagent per issue | [DevelopmentSuite#291](https://github.com/GuicedEE/DevelopmentSuite/issues/291) |
| Run ledger | Record progress, cost and human interventions for each run | [DevelopmentSuite#306](https://github.com/GuicedEE/DevelopmentSuite/issues/306) |

## Status

Planning. Nothing here is released. Work is tracked on the project board above, and the issues above move into this repository as they are scheduled.

## Licence

Apache License 2.0.
