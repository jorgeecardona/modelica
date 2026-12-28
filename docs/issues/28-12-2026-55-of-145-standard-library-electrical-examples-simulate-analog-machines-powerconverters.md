---
title: 55 of 145 Standard Library electrical examples simulate (Analog, Machines, PowerConverters)
status: open
area: ir
owner: null
filed: 2026-12-28
needs:
  - MO-4
kind: story
scope: L
verify: probe
---

## Measured
`reach.json`, 2026-11-15: Analog 30 of 55, Machines 7 of 43, PowerConverters 18 of 47. Over all 430 examples the largest refusals are: a name not in scope (96), an array shape unknown at flatten (58 and 21), an if-equation or other condition unknown at flatten (23). These counts are not split by the three packages, and they are not re-measured on the current version.

## Done
The reach measurement is run again. Each refusal in the three packages names the construct and its source line. The simulate count goes up with each fix. Split this issue by refusal cause after the new measurement.