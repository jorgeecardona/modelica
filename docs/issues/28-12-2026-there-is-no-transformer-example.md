---
title: There is no transformer example
status: done
area: sim
owner: null
filed: 2026-12-28
fixed_in: 02d288285f1c320d182798b000102e7728cce7d3
needs:
  - MO-3
kind: story
scope: M
verify: test
---

## Measured
No model in `examples/models/` is a transformer, and `src/modelica/stdlib/Modelica.mo` has no transformer component. In `reach.json` (2026-11-15) 1 of 16 Standard Library transformer examples simulates (`Electrical.Analog.Examples.CompareTransformers`).

## Done
A shipped example has windings, a magnetic core and losses that heat a thermal mass. A test simulates it and checks the voltage ratio and the energy balance (input = output + stored + heat).