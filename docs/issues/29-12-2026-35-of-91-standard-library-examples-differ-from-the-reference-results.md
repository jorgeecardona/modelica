---
title: "35 of 91 Standard Library examples differ from the reference results"
status: open
area: sim
owner: null
filed: 2026-12-29
kind: bug
scope: L
verify: probe
needs: [MO-9]
---

## Measured
`uv run python scripts/agree.py` on 2026-12-29: 56 of 91 compared examples agree within 0.002 of
the signal's range. 35 differ: 23 in Electrical.Analog (16 of them in OpAmps), 4 in
Electrical.Machines, 3 in Electrical.PowerConverters, 3 in Magnetic.FluxTubes, 2 in
Mechanics.Translational.

Second run on 2026-12-29, after the three changes below: 9 of the 35 still differ.
119 examples simulate now, 107 have a reference, 96 agree and 11 differ. The 2 new ones that
differ are `PolyphaseTwoLevel_R` and `ThyristorCenterTapmPulse_RLV`; their causes are not read.

## Causes

Fixed, 26 examples. Each one has a test.

| cause | examples | test |
| ----- | -------: | ---- |
| A `redeclare` dropped the modifiers of the declaration it replaces. `TrapezoidVoltage` lost `offset` and `startTime`. | 16 | `tests/test_redeclare.py` |
| The Newton iteration of an algebraic loop through a limiter jumped between the two limits and its last value was used (`IdealizedOpAmpLimited` with feedback). | 6 | `tests/test_newton_bisection.py` |
| A `fixed = true` start on a variable that is not a state was dropped (`wMechanical` of a DC machine, `s_rel` of a spring). | 4 | `tests/test_fixed_start_not_a_state.py` |

Open, 9 examples.

| example | cause | state |
| ------- | ----- | ----- |
| `OpAmps.Multivibrator`, `OpAmps.SignalGenerator` | The loop has three solutions (Schmitt trigger). | [issue](29-12-2026-an-algebraic-loop-with-several-solutions-is-reported-from-the-guess.md) |
| `OpAmps.Differentiator` | The state at a time event is 0.7 % off, and the gain of 15000 turns it into the full range for 36 microseconds. | [issue](29-12-2026-the-state-at-a-time-event-is-interpolated-inside-a-step-that.md) |
| `PowerConverters...ChopperStepDown_R`, `ChopperStepUp_R` | MEASURED: the switch is on from 0.025 s to 0.025000000001 s, and the reference has no pulse there. Every other row agrees. Cause not read. | open |
| `PowerConverters...HBridge_TrianglePWM_RL` | MEASURED: `hbridge.vDC2` is -100 where the reference is 100 in 270 of 1951 rows, and `meanCurrent.y` reaches 0.009 where the reference reaches 0.2. Cause not read. | open |
| `OpAmps.DifferentialAmplifier` | MEASURED: `opAmp.v_out` has an amplitude of 135 where the reference has 170. INFERRED: the loop has 3 unknowns, and the bisection covers one unknown only. | open |
| `Analog.Examples.NandGate` | MEASURED: `Nand.C7.v` reaches 2.19 where the reference reaches 1.25. Cause not read. | open |
| `Translational.Examples.PreLoad` | MEASURED: `friction.v_rel` reaches 0.08 where the reference stays below 0.0005, in the first millisecond. Cause not read. | open |

## Not done
The tolerance is not changed: 0.002 of the range, 0.002 of the time span.

## Done
Each of the 35 examples has a named cause. The examples whose cause is an error of this toolchain
agree after the fix, and `docs/ideas/coverage.md` shows the new count.
