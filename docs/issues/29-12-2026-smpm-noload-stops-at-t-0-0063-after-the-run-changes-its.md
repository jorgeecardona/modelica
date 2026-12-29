---
title: SMPM_NoLoad stops at t = 0.0063 after the run changes its states to smpm.idq_sr[1]
status: open
area: sim
owner: null
filed: 2026-12-29
needs:
  - MO-4
kind: bug
scope: M
verify: probe
---

## Measured
2026-12-29, engine. `Modelica.Electrical.Machines.Examples.SynchronousMachines.SMPM_NoLoad`
stops with "the run stopped at t = 0.0063386023076: ... (the run integrates 'smpm.idq_sr[1]'
there): no finite value is found for 'smpm.airGap.gamma', 'smpm.idq_sr[2]',
'smpm.airGap.RotationMatrix[1, 1]' and 3 more: see the 6 equations ...
`smpm.airGap.RotationMatrix[1, 1] = cos(smpm.airGap.gamma)` at PartialAirGap.mo:64:3".

The model has 1 state and 3 state selections. The events of the run are: "switch to
(smpm.airGap.RotationMatrix[1, 1])" at t = 0.001845, then "switch to (smpm.idq_sr[1])" at
t = 0.006339. The state before the second switch is `smpm.friction.phi = 0.408`. The row after
it has the state -0.0 and no finite observed value. On SciPy the same run stops with a singular
block in `indicators` after the event.

## Inferred
The stator is open in this example, so the currents `idq_sr` are 0 for the whole run. A
selection with `idq_sr[1]` as the state then has to compute the angle `gamma` from a current
that is 0, and that block is singular. The selection should not be offered, or not be entered
when its pivot is 0.

## Done
`SMPM_NoLoad` simulates on the engine to t = 0.32, and `scripts/agree.py --backend engine`
compares it with the reference result.