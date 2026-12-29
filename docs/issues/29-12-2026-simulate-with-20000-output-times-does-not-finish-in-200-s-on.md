---
title: "simulate with 20000 output times does not finish in 200 s on a model that takes 1.8 s without them"
status: open
area: sim
owner: null
filed: 2026-12-29
kind: bug
scope: M
verify: test
---

## Measured
`Modelica.Electrical.Analog.Examples.Rectifier` on SciPy, 2026-12-29, stop 0.1 s, 88 events.
With no grid `simulate` takes 1.8 s and returns 1610 rows. With `times=` set to the 20126 instants
of the reference CSV it is stopped after 200 s. `scripts/agree.py` compares the solver's own steps
for this reason.

## Inferred
From reading `simulate` in `src/modelica/sim/solve.py`, not measured: `max_step` is set to the
smallest distance between two output times. The reference CSV has both sides of each event at one
instant, so the smallest distance is 0, and a step of that length never advances. With the
duplicates removed the smallest distance is 5 microseconds, which is 20000 steps for 0.1 s.

## Done
The run with the 20126 output times takes at most 10 times the work of the run with no grid,
measured in steps and right-hand-side evaluations, and a test asserts it.
