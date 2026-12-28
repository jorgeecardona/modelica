---
title: 17 electrical examples stop on an array shape that is not known at flatten
status: open
area: ir
owner: null
filed: 2026-12-29
needs:
  - MO-4
kind: bug
scope: M
verify: probe
---

## Measured
2026-12-29, 7308d63, `scripts/reach.py`, Modelica Standard Library 4.1.0. Two messages:
- 10 examples: "the shape of 'aD_Converter.y' must be known when the model is flattened: nothing in the environment answers 'aD_Converter.N'" (`Analog.Examples.AD_DA_conversion`).
- 7 examples: "the shape of 'booleanStep1.table' must be known when the model is flattened: array equations are not supported yet" (`Analog.Examples.CharacteristicThyristors`).
Neither message names a source line.

## Done
`scripts/reach.py` shows none of these 17 stopping on these messages, and any that still stops names the construct and its source line.