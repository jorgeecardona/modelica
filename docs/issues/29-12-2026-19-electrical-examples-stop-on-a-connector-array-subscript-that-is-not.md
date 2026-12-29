---
title: 19 electrical examples stop on a connector-array subscript that is not known at flatten
status: done
area: ir
owner: null
filed: 2026-12-29
fixed_in: db413b2
needs:
  - MO-4
kind: bug
scope: M
verify: probe
---

## Measured
2026-12-29, 7308d63, `scripts/reach.py`, Modelica Standard Library 4.1.0. 19 Analog, Machines and PowerConverters examples stop at load with "the subscript of 'pin' in 'ac.pin.v' must be known when the model is flattened: array equations are not supported yet". One is `PowerConverters.Examples.ACDC.RectifierBridge2mPulse.DiodeBridge2mPulse`. The message names no source line.

## Done
`scripts/reach.py` shows none of these 19 stopping on this message, and any that still stops names the construct and its source line.