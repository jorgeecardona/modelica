---
title: "DemonstrateLightning stops at the start: Newton does not converge on the 5 initial equations of LightningImpulse"
status: open
area: sim
owner: null
filed: 2026-12-29
needs:
  - MO-4
kind: story
scope: M
verify: probe
---

## Measured
2026-12-29, engine, `scripts/reach.py --electrical --backend engine`.
`Modelica.Electrical.Analog.Examples.DemonstrateLightning` stops with "the equations cannot be
solved at the start, t = 0. The initial equations are not solved: no finite value is found for
'lightning1.signalSource.T', ... see the 5 equations ... at LightningImpulse.mo:32:5".
`Analog.Examples.Lines.LightningSegmentedTransmissionLine` stops the same way, after 86.2 s in
causalize.

`Modelica/Electrical/Analog/Sources/LightningImpulse.mo:28-53` has 5 initial equations for the
`fixed = false` parameters `T`, `tau1`, `tau2`, `T10`, `eta`. A plain Newton iteration from the
`start` values goes to `tau1 = tau2`, `eta = 0` for the double exponential, and to NaN after 9
iterations for the Heidler function. The block Jacobian has a condition number of 1e9 at the
start values.

## Inferred
A damped Newton iteration (a line search on the residual), or scaling by `nominal`, may reach
the solution. This is not tried.

## Done
`DemonstrateLightning` simulates on the engine, and `lightning1.signalSource.eta` is within
1e-6 of the value OpenModelica gives. The model `NO_START` in
`tests/test_electrical_examples.py` still stops, because it has no solution.