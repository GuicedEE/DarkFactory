## Resume an interrupted run exactly once

Resuming an interrupted run lets it finish the work that was left pending. Resuming it more than once can repeat work and produce duplicate side effects, so only one worker should resume the run.
