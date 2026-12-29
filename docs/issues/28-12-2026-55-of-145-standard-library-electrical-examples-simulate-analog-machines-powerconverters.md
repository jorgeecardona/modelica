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

Measured again 2026-12-29, 7308d63: Analog 38 of 55, Machines 9 of 43, PowerConverters 21 of 47,
68 of 145 in all (104 of 430 over the whole library). The largest causes have their own issues,
filed 29-12-2026: array subscript (19), condition (14), array shape (17). The messages name no
source line. `scripts/reach.py` needs the library cache from `scripts/coverage.py`, and writes an
empty result with exit 0 when the cache is absent.

Measured again 2026-12-29, 5708eee: Analog 38 of 55, Machines 12 of 43, PowerConverters 29 of 47,
79 of 145 in all. The subscript and condition issues are closed. A shape, a condition, a subscript
and a `size` binding that cannot be evaluated name the source line. What stops the other 66, most
examples first: an initial equation that is not an explicit value for one state (24, own issue),
no crossing located at an event (7), `TransferFunction` arrays (6, own issue), the 120 s limit (5),
a when-condition that is not a relation (4), an algorithm section with `when` or `return` (4).
Causes with 1 or 2 examples are not listed. The measurement of the three packages alone is not in
`scripts/reach.py`: it measures all 430 examples.

## Done
The reach measurement is run again. Each refusal in the three packages names the construct and its source line. The simulate count goes up with each fix. Split this issue by refusal cause after the new measurement.