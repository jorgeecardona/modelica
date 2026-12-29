---
title: 24 electrical examples stop on an initial equation that is not an explicit value for one state
status: done
area: sim
owner: null
filed: 2026-12-29
fixed_in: 0a99df9
needs:
  - MO-4
kind: story
scope: L
verify: probe
---

## Measured
2026-12-29, 5708eee, reach over Analog, Machines and PowerConverters of the Modelica Standard Library 4.1.0 (145 examples, 79 simulate). 24 examples flatten and causalize, then stop in `Emitter._at_start` (`src/modelica/sim/emit.py`). Two messages:

- 16 examples: "this initial equation is not an explicit value for a state or a discrete variable, and it does not solve for exactly one free state". Three forms:
  - `smee.is[1] = 0.0 (free states it reads: smee.spacePhasorS.i[2], smee.spacePhasorS.i[3])` (`Machines.Examples.SynchronousMachines.SMEE_DOL`). The machine writes `is = zeros(3)`: three equations for two free states, one of them redundant because the currents of a star sum to zero.
  - `pre(rectifier.andCondition_p[1].y) = rectifier.pre_p[1].pre_u_start` (5 thyristor bridges, `PowerConverters.Examples.ACDC.RectifierBridge2mPulse.ThyristorBridge2mPulse_R`). The `pre` of a Boolean that an equation computes, not a `when`.
  - An equation between parameters with `fixed = false` (`Analog.Examples.ShowSaturatingInductor`, `Lines.LightningLosslessTransmissionLine`) and `currentController.add3.y = currentController.y_start` (2 controlled DC drives).
- 8 examples: "an initial equation reads 'aimc.spacePhasorS.i[1]', which the model equations solve together with other unknowns, and solving that at the start is not implemented" (`Machines.Examples.InductionMachines.IMC_DOL`).

Inferred, not measured: one numeric solve of the initial equations together with the model equations at the start time covers the machine forms. The `pre` form and the `fixed = false` parameter form are separate rules.

Measured 2026-12-29 after the fix: none of the 24 stops on these two messages. 14 of them
simulate. The initial equations are solved together with the model equations
(`modelica.ir.causalize.start_blocks`, `Emitter.start`), on SciPy and on the engine. The form
`pre(b) = start` of a Boolean is stored in the slot that `pre(b)` reads. A `fixed = false`
parameter that an initial equation reads is an unknown of the initial equations. `der(v)` of a
variable that is not a state gets the differentiated equations of the block that computes `v`.

The 10 others stop later: a block that is singular at the start (`SMEE_DOL`), no crossing
located at t = 0 (`SMEE_Generator`, `SMR_DOL`, `SMR_Inverter`, `SMPM_Inverter`, `SMPM_Braking`),
`delay` in an algebraic loop (`LightningLosslessTransmissionLine`, refused with its line), and
the 120 s limit (`IMC_Transformer` in two packages, `ThyristorBridge2mPulse_RLV_Characteristic`).
The parent issue lists them.

## Done
The reach measurement shows none of these 24 stopping on these two messages, and any that still stops names the equation and the states it reads.