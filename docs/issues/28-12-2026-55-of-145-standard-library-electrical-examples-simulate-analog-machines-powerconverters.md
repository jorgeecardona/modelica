---
title: 55 of 145 Standard Library electrical examples simulate (Analog, Machines, PowerConverters)
status: done
area: ir
owner: null
filed: 2026-12-28
fixed_in: 3606f97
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

Measured again 2026-12-29, after the initial equations are solved with the model equations:
Analog 42 of 55, Machines 22 of 43, PowerConverters 35 of 47, 99 of 145 in all (83 on the same
machine before the change). `scripts/reach.py --electrical` measures the three packages alone.
Of the 46 that do not simulate, 26 are refused with the construct and `file.mo:line:column`:
a `size` of a value with no dimension (6, the `TransferFunction` issue), `delay` in an algebraic
loop (4), a `when` condition that is not a relation such as `edge(off)` (4), a `when` in an
algorithm (3), an external function (2), an array shape that is not known (2), 6 causes with one
example each.

The other 20 stop in the solver, and their messages name no source line: no crossing is located
at an event at t = 0 (7), a stage takes more than 120 s on SciPy (7), a block of equations is
singular at the start (4: `SMEE_DOL`, `DemonstrateLightning`, `HeatingNPN_NORGate`,
`HeatingPNP_NORGate`), a linear block is singular during the run (1: `SMPM_NoLoad`, a raw
"Singular matrix"), 102 events at one instant (1). These are not unsupported constructs, so
there is no line to name. They are what is open for MO-4.

Measured again 2026-12-29 on the engine, the default backend of an installed wheel
(`scripts/reach.py --electrical --backend engine`): 106 of 145 simulate before this change and
113 after: Analog 43 of 55, Machines 31 of 43, PowerConverters 39 of 47. On the engine 13
examples stopped with no source line: 10 with "the Newton iteration did not converge", 1 with a
step size that is too small, 2 at a time limit of the measurement.

- 7 simulate now (`DCEE_Start`, `SMEE_DOL`, `SMEE_Generator`, `SMPM_Braking`, `SMPM_Inverter`,
  `SMR_DOL`, `SMR_Inverter`): an algebraic loop was solved by a division by a parameter with
  the value 0.
- 4 stop with a message that says what stopped the solver and names the equations with
  `file.mo:line:column`: `DemonstrateLightning`, `HeatingNPN_NORGate`, `HeatingPNP_NORGate`,
  `SMPM_NoLoad`.
- 2 only reach a time limit: `Rectifier12pulse` simulates in 328.5 s with no limit, and
  `LightningSegmentedTransmissionLine` takes 86.2 s to causalize (limit 60 s).

All 30 examples that stop now name a source position. `tests/test_electrical_examples.py` has a
model for each fix and for each kind of solver stop. `docs/ideas/coverage.md` has the tables.

## Done
The reach measurement is run again. Each refusal in the three packages names the construct and its source line. The simulate count goes up with each fix. Split this issue by refusal cause after the new measurement.