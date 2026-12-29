---
title: 2 examples differ from the reference because the reference has no sample where the signal turns
status: done
area: verify
owner: null
filed: 2026-12-29
fixed_in: 5702a3d
needs:
  - MO-9
kind: bug
scope: S
verify: probe
---

## Measured
`scripts/agree.py` on SciPy, 2026-12-29. It compares every solver step of this toolchain with the
reference, read on a window of 0.002 of the time span. Between two reference samples the
reference is a straight line.

`Modelica.Electrical.Analog.Examples.OpAmps.Multivibrator`, `c.v`, deviation 0.0041.
The reference has one sample every 0.5 ms. `c.v` turns at 7.499 (the threshold of the model:
`7.5 - Vps / V0`), 10 times in 1 s. The largest reference sample is 7.4886 at the first turn and
7.452 at the eleventh, because the turn moves between two samples. This toolchain has a step at
each turn, with 7.499. Read at the 2001 reference instants only, the deviation is 0.0006.

`Modelica.Mechanics.Translational.Examples.PreLoad`, `friction.v_rel`, deviation 13.8.
The reference has 2016 samples in 100 s, and none between 1.75e-7 s and 7.7335e-4 s. In that time
`friction.v_rel` goes to -0.0144 and back to -0.0053 (a contact of 1e6 N/m on a mass of 0.01 kg).
At 7.7335e-4 s the reference has -5.30945e-3 and this toolchain has -5.30953e-3. Read at the
reference instants, 5 of the 6 signals are within 0.0007 of their range and `friction.v_rel` is
within 0.0033, with no time window.

## Inferred
Both runs are right and the rule is too strict for a reference that is sampled less often than
the signal turns. Not measured: the same comparison with this toolchain's run read at the
reference instants for all 107 examples. `simulate(times=...)` with the reference instants does
not finish for `PreLoad` in 250 s: the smallest spacing of the instants (1.75e-7 s) becomes the
largest step. See
[simulate with 20000 output times](29-12-2026-simulate-with-20000-output-times-does-not-finish-in-200-s-on.md).

## Not done
The tolerance and the rule are not changed. Changing what is compared is a decision for the
owner of need MO-9.

## Decision
2026-12-29, the owner of need MO-9: the comparison rule and the tolerance do not change. The two
examples are reported in a class of their own, "reference sampled too rarely", with the
evidence, and they stay out of the count of examples that agree.

`scripts/agree.py` puts an example in that class when it does not agree by the rule and every
reference sample is inside the same tube around this toolchain's trajectory (`at_reference`).
Measured on the engine: 0.00044 for `PreLoad` and 0 for `Multivibrator`, against the tolerance of
0.002. `docs/ideas/coverage.md` has the table, and `tests/test_agree.py` has a test of the class
with no download.

## Done
A decision is recorded: either the comparison reads this toolchain at the reference instants
(and both examples agree), or the two examples are listed as "differs, the reference is sampled
too rarely" in `docs/ideas/coverage.md`.
