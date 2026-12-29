---
title: 14 electrical examples stop on a condition that is not known at flatten
status: done
area: ir
owner: null
filed: 2026-12-29
fixed_in: 5708eee
needs:
  - MO-4
kind: bug
scope: M
verify: probe
---

## Measured
2026-12-29, 7308d63, `scripts/reach.py`, Modelica Standard Library 4.1.0. 14 examples stop at load with "the condition on 'terminalBox.star' must be known when the model is flattened: nothing in the environment answers 'terminalBox.terminalConnection'". One is `Machines.Examples.InductionMachines.IMC_DCBraking`. The message names no source line.

## Done
`scripts/reach.py` shows none of these 14 stopping on this message, and any that still stops names the construct and its source line.