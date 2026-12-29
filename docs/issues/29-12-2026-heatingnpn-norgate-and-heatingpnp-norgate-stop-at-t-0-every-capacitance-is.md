---
title: "HeatingNPN_NORGate and HeatingPNP_NORGate stop at t = 0: every capacitance is 0, so der(C.v) has the coefficient 0"
status: open
area: ir
owner: null
filed: 2026-12-29
needs:
  - MO-4
kind: story
scope: M
verify: probe
---

## Measured
2026-12-29, engine. `Modelica.Electrical.Analog.Examples.HeatingNPN_NORGate` and
`HeatingPNP_NORGate` stop with "the run stopped at t = 0: ... no finite value is found for
'der_C2.v', 'der_C1.v', 'der_C3.v' and 11 more: see the 14 equations ... `C1.i = C1.C *
der_C1.v` at Capacitor.mo:7:3 ... These equations do not fix their unknowns there".

`Modelica/Electrical/Analog/Examples/HeatingNPN_NORGate.mo:4` declares
`parameter SI.Capacitance CapVal = 0 annotation(Evaluate = true)`. Lines 68 to 98 give it to
`C1.C`, `C2.C`, `C3.C` and to `Ccs`, `Cje`, `Cjc` of both transistors. The values at t = 0 are
`C1.C = 0`, `T1.cbc = 0`, `T1.cbe = 0`. The 3 by 3 Jacobian of the torn block is all zeros.

## Inferred
`Evaluate = true` asks the tool to use the value 0 when it selects the states. With
`0 * der(v) = i` the equation is `i = 0`, and `C1.v` is not a state. Causalization here keeps
`C1.v`, `C2.v` and `C3.v` as states.

## Done
Both examples simulate on the engine. A model with `parameter Real C = 0 annotation(Evaluate =
true)` and `C * der(v) = i` simulates with `v` computed from the other equations. The model
`NO_CAPACITANCE` in `tests/test_electrical_examples.py`, which has no `Evaluate`, still stops
with its message.