---
title: An algebraic loop with several solutions is reported from the guess of the end of the run
status: done
area: sim
owner: null
filed: 2026-12-29
fixed_in: 2bfb451
needs:
  - MO-9
kind: bug
scope: L
verify: test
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

## Result
Measured on SciPy, 2026-12-29, after the fix.

- `SignalGenerator` agrees: the worst deviation is 0.00017.
- `Multivibrator`: `opAmp.out.v` agrees (deviation 0). The output switches at `c.v` = -7.499 and
  7.499, at 0.034478 s and then every 0.049992 s. `c.v` differs by 0.0041 because the reference
  has no sample at the turn:
  [issue](29-12-2026-2-examples-differ-from-the-reference-because-the-reference-has-no-sample.md).
- `tests/test_schmitt_trigger.py` asserts the start that `homotopy` names, the switch at the
  threshold, and that each row reports the output the integration used.

What changed, in `src/modelica/sim/solve.py` and `emit.py`:

- `Code.guesses` lists the workspace slots of the Newton guesses. `_Run.anchor` holds their
  values at the last accepted step. Every derivative, Jacobian and root search starts from it.
- `_Run._follow` moves the anchor along each accepted step, through two points inside it.
- `_Run._observe` starts each row from the guesses of the last accepted step before it.
- `Emitter.simplified_start` solves the blocks with `homotopy` as its `simplified` first.
- A scalar Newton block whose residuals all have one sign searches outward for a sign change.

The engine does not have this:
[issue](29-12-2026-the-engine-lacks-the-event-and-newton-rules-that-made-9-examples.md).
