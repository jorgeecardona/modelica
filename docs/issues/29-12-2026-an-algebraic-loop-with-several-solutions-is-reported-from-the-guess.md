---
title: "An algebraic loop with several solutions is reported from the guess of the end of the run"
status: open
area: sim
owner: null
filed: 2026-12-29
kind: bug
scope: L
verify: test
needs: [MO-9]
---

## Measured
`Modelica.Electrical.Analog.Examples.OpAmps.Multivibrator` on SciPy, 2026-12-29, stop 1 s.
`opAmp.out.v` is -15 in every row of the result. In the same rows `c.v` moves between -7.05 and
7.05, which needs an output that switches between -15 and 15. The reference switches at
`c.v` = -7.5 and 7.5.

`OpAmps.SignalGenerator`: every signal is 0 for the whole run. The reference starts at -15.

Both models are a Schmitt trigger: `v_out` is `V0 * v_in` limited to the supply, with positive
feedback. The loop has three solutions, -15, 15 and one between them.

## Inferred
Three causes, from reading `src/modelica/sim/solve.py` and `emit.py`, not measured one by one.

- The solution the Newton iteration finds depends on its starting guess, kept in `w`. `observe`
  runs after the integration, with the `w` of the last step, so every row gets the solution of
  the end of the run.
- A rejected step and a Jacobian evaluation write their guess to `w` too. The output then switches
  where a trial step went, not where the accepted trajectory is (at 7.05, not 7.5).
- `homotopy(actual, simplified)` is read as `actual`. The models set `homotopyType = LowerLimit`
  so that the start is the solution at -15. With a guess of 0 the start is the solution between
  the limits.

## Done
`Multivibrator` and `SignalGenerator` agree in `scripts/agree.py`. A test with a Schmitt trigger
asserts that the reported output is the one the integration used, and that it starts at the
solution `homotopy` names.
