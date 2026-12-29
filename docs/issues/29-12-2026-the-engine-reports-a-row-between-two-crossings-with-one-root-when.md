---
title: The engine reports a row between two crossings with one root when the second indicator is exactly zero
status: open
area: sim
owner: null
filed: 2026-12-29
needs:
  - MO-9
kind: bug
scope: S
verify: test
---

## Measured
2026-12-29, engine built from `engine/src` after the event rules of the SciPy path were ported.

```modelica
model Pair
  Real s(start = 0, fixed = true);
  Real c(start = 1, fixed = true);
  Boolean a = sin(3 * s) > 0.5;
  Boolean b = 3 * sin(3 * s) > 1.5;
  Boolean d = sin(3 * s) * 7 > 3.5;
  Real x(start = 0, fixed = true);
equation
  der(s) = c;
  der(c) = -0.1 * s;
  der(x) = (if a then 1 else 0) + (if b then 1 else 0) + (if d then 1 else 0);
end Pair;
```

`simulate(system, stop=20.0, backend="engine")` has 139 rows and 36 events. 2 rows have `a` true
and `b`, `d` false. `backend="python"` has 137 rows and no such row.

The three relations have one root. The events of the first root on the engine:

| instant | event |
| ------- | ----- |
| 0.1746216522161783 | `sin(3.0 * s) > 0.5 changed` |
| 0.17462165227124796 | `7.0 * sin(3.0 * s) > 3.5 changed` |
| 0.17462165227124796 | `3.0 * sin(3.0 * s) > 1.5 changed` |

The second instant is 5.5e-11 s after the first. `MD_REARM` is 1e-9 and the slope of the
indicator of `d` is 18: 1e-9 / 18 = 5.5e-11.

## Inferred
At the instant of the first crossing the indicator of `d` is exactly 0.0. `md_hold_on_threshold`
(`src/modelica/sim/rust_radau.py`) reads that as a relation that starts on its zero and holds it
`MD_REARM` on its latch's side. The crossing is then found where the indicator passes 1e-9.
The rule "a crossing past its zero acts with the one that was located" needs a value above zero,
and the rule "a segment of no length has no rows" needs two instants at most 8 ULPs apart.
Neither applies.

SciPy has the same two rules and the same hold (`_hold_on_threshold` in
`src/modelica/sim/solve.py`). It has no such row here because its root search ends on another
floating-point number. Not measured: a model where SciPy has the row.

## Not done
No rule was changed. The 105 Standard Library examples that agree with the reference results do
not have this case, on either backend.

## Done
`Pair` has no row with `a` different from `b` or `d`, on the engine and on SciPy, and a test
asserts it. `Rectifier` (three relations that start on zero at `t = 0`) still simulates.