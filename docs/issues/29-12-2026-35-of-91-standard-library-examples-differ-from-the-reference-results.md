---
title: "35 of 91 Standard Library examples differ from the reference results"
status: open
area: sim
owner: null
filed: 2026-12-29
needs:
  - MO-5
kind: bug
scope: L
verify: probe
---

## Measured
`uv run python scripts/agree.py` on 2026-12-29: 56 of 91 compared examples agree within 0.002 of
the signal's range. 35 differ: 23 in Electrical.Analog (16 of them in OpAmps), 4 in
Electrical.Machines, 3 in Electrical.PowerConverters, 3 in Magnetic.FluxTubes, 2 in
Mechanics.Translational. `docs/ideas/coverage.md` has the table with the worst signal of each.

One cause is read: in `CharacteristicIdealDiodes`, `Ideal.v` is 0 for the whole run and goes to
-9.5 in the reference.

## Done
Each of the 35 examples has a named cause. The examples whose cause is an error of this toolchain
agree after the fix, and `docs/ideas/coverage.md` shows the new count.
