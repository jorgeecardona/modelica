---
title: A simulation result has no step, rejection, Jacobian or event counts
status: done
area: sim
owner: null
filed: 2026-12-28
fixed_in: 68c2ca2
needs:
  - MO-8
kind: story
scope: S
verify: test
---

## Measured
`Run` in `src/modelica/sim/runner.py:58` holds `rejected` and `jacobians` (filled at line 205). `Result` in `src/modelica/sim/result.py:44` has no counters, so `simulate()` cannot tell the modeller why a run is slow.

## Done
`Result` gives the counts of steps, rejected steps, Jacobians and events, and the event count per relation, on the engine and on SciPy. A test reads them for `BouncingBall`.