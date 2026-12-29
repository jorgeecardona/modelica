---
title: The state at a time event is interpolated inside a step that crossed the event
status: done
area: sim
owner: null
filed: 2026-12-29
fixed_in: 2bfb451
needs:
  - MO-9
kind: bug
scope: M
verify: test
---

## Measured
`Modelica.Electrical.Analog.Examples.OpAmps.Differentiator` on SciPy, 2026-12-29, stop 1 s.
The input is a trapezoid with a corner every 0.02 s or 0.03 s. Before the corner at 0.015 s the
state `der_.c.v` is 5.00000. The two rows at 0.015 s have 4.96465. The reference has 5.

The op amp has a gain of 15000, so `der_.opAmp.out.v` is -15 for the next 36 microseconds, where
the reference goes from 0 to 15. 87 of 849 rows are outside the tolerance, about 8 in each period of the input.
The same happens at 0.115 s (4.88988) and at 0.215 s (4.99304).

## Inferred
From reading `_segment` in `src/modelica/sim/solve.py`: `time < T_start + T_width` is located as
a crossing after the step, and the state at the event is the dense output of that step. The step
is up to 0.01 s long (`max_step` is 1/100 of the span) and the model is stiff, so the dense
output inside the step is not accurate. The instant of this event is known before the step:
it reads only `time`, parameters and discrete variables.

## Done
A step ends at the instant of an event whose condition compares `time` with parameters and
discrete variables. `Differentiator` agrees in `scripts/agree.py`, and a test asserts that a stiff
state is continuous over a corner of its input.

## Result
Measured on SciPy, 2026-12-29, after the fix: `Differentiator` agrees, with a worst deviation of
1.3e-9. `ChopperStepDown_R`, `ChopperStepUp_R` and `NandGate` agree too.

`Trigger.rate` is the derivative of an indicator with respect to `time`, set when the condition
reads only `time`, parameters and discrete variables. `_Run._next_time` ends the segment where
such an indicator reaches zero. `tests/test_time_event_instant.py` has the tests.

The engine does not have this:
[issue](29-12-2026-the-engine-lacks-the-event-and-newton-rules-that-made-9-examples.md).
