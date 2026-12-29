---
title: 35 of 91 Standard Library examples differ from the reference results
status: done
area: sim
owner: null
filed: 2026-12-29
fixed_in: 2bfb451
needs:
  - MO-9
kind: bug
scope: L
verify: probe
---

## Measured
`uv run python scripts/agree.py` on 2026-12-29: 56 of 91 compared examples agree within 0.002 of
the signal's range. 35 differ: 23 in Electrical.Analog (16 of them in OpAmps), 4 in
Electrical.Machines, 3 in Electrical.PowerConverters, 3 in Magnetic.FluxTubes, 2 in
Mechanics.Translational.

Second run on 2026-12-29, after the first three changes below: 9 of the 35 still differ.
119 examples simulate now, 107 have a reference, 96 agree and 11 differ. The 2 new ones that
differ are `PolyphaseTwoLevel_R` and `ThyristorCenterTapmPulse_RLV`.

Third run on 2026-12-29, after all the changes below: 105 of 107 agree and 2 differ. No example
that agreed in the second run differs.

## Causes

Fixed, 35 examples. Each cause has a test.

| cause | examples | test |
| ----- | -------: | ---- |
| A `redeclare` dropped the modifiers of the declaration it replaces. `TrapezoidVoltage` lost `offset` and `startTime`. | 16 | `tests/test_redeclare.py` |
| The Newton iteration of an algebraic loop through a limiter jumped between the two limits and its last value was used (`IdealizedOpAmpLimited` with feedback). | 6 | `tests/test_newton_bisection.py` |
| A `fixed = true` start on a variable that is not a state was dropped (`wMechanical` of a DC machine, `s_rel` of a spring). | 4 | `tests/test_fixed_start_not_a_state.py` |
| The instant of a relation on time was searched inside a step that had passed it. MEASURED on `Differentiator`: the state was 0.7 % off at a corner. INFERRED for `ChopperStepDown_R` and `ChopperStepUp_R`: the corner of the pulse was found 1e-12 s after the period started, and the switch was on for that time. | 3 | `tests/test_time_event_instant.py` |
| `NandGate` agrees after the changes of this table. Which one moved it is not isolated. | 1 | none of its own |
| At one instant, a relation was decided before the relations on time that make its input. `HBridge_TrianglePWM_RL`: the triangle is 2 between the `when` that restarts it and its own relations, so `dutyCycle > triangle` went false at the start of each period. | 1 | `tests/test_time_event_instant.py` |
| A relation acted once at an instant, also when a later `when` of that instant moved its input. `PolyphaseTwoLevel_R`: the sawtooth reaches the duty cycle of 1 at the instant it restarts. Two crossings with one root also left a row between them. | 1 | `tests/test_events_at_one_instant.py` |
| A `when u` was lost when the relation `u` was the crossing that SciPy reported. `ThyristorCenterTapmPulse_RLV`: the `Timer` kept `entryTime = 0`, so the thyristor fired with no delay. | 1 | `tests/test_events_at_one_instant.py` |
| A loop with three solutions was reported from the guess of the end of the run, and started between the limits. `SignalGenerator`. `Multivibrator` has the same cause and one more, below. | 1 | `tests/test_schmitt_trigger.py` |
| A Newton loop of 3 unknowns ended in a cycle of two points, one on each supply limit. `DifferentialAmplifier`: `v_out` was -118.18 where the solution is -149.19. | 1 | `tests/test_newton_line_search.py` |

Not an error of this toolchain, 2 examples. They differ in `scripts/agree.py`.

| example | cause | state |
| ------- | ----- | ----- |
| `OpAmps.Multivibrator` | MEASURED: the output switches at `c.v` = 7.499, the threshold of the model, and `c.v` differs by 0.0041. The reference has one sample every 0.5 ms and none at the turn. Read at the reference instants, the deviation is 0.0006. | [issue](29-12-2026-2-examples-differ-from-the-reference-because-the-reference-has-no-sample.md) |
| `Translational.Examples.PreLoad` | MEASURED: the reference has no sample between 1.75e-7 s and 7.7335e-4 s, where `friction.v_rel` goes to -0.0144 and back. At 7.7335e-4 s both have -5.3095e-3. | [issue](29-12-2026-2-examples-differ-from-the-reference-because-the-reference-has-no-sample.md) |

The changes are on SciPy, which is what `scripts/agree.py` runs in a checkout. The engine does
not have them:
[issue](29-12-2026-the-engine-lacks-the-event-and-newton-rules-that-made-9-examples.md).

## Not done
The tolerance is not changed: 0.002 of the range, 0.002 of the time span.

## Done
Each of the 35 examples has a named cause. The examples whose cause is an error of this toolchain
agree after the fix, and `docs/ideas/coverage.md` shows the new count.
