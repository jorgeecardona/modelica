---
title: The engine lacks the event and Newton rules that made 9 examples agree on SciPy
status: open
area: sim
owner: null
filed: 2026-12-29
needs:
  - MO-9
kind: bug
scope: L
verify: test
---

## Measured
`scripts/agree.py` runs in a checkout, where no engine is installed, so `simulate` runs on SciPy.
On 2026-12-29 the rules below were added to the SciPy path only (`src/modelica/sim/solve.py`, and
the Python emitter `src/modelica/sim/emit.py`). The engine (`engine/src/`, `src/modelica/sim/vm.py`,
`src/modelica/sim/rust_radau.py`) was not changed. A platform wheel from PyPI runs on the engine
by default.

The new tests call `simulate(..., backend="python")`. None of them runs on the engine.

| rule on SciPy | where | test |
| ------------- | ----- | ---- |
| A step ends at the instant of a relation or a `when` that reads only `time`, parameters and discrete variables (`Trigger.rate`). | `_Run._next_time` | `tests/test_time_event_instant.py` |
| At one instant the relations on time are decided first. | `_Run._stale` | `tests/test_time_event_instant.py` |
| A relation that acted at an instant acts again when a later event of that instant moved its input. | `_Run._stale` | `tests/test_events_at_one_instant.py` |
| A crossing that is past its zero at the instant of another crossing acts with it. | `_Run._crossed_too` | `tests/test_events_at_one_instant.py` |
| A segment of no length between two crossings has no rows. | `_Run.run` | `tests/test_events_at_one_instant.py` |
| The Newton guess of a block is the solution of the last accepted step. | `_Run._follow`, `Code.guesses` | `tests/test_schmitt_trigger.py` |
| The start solves the blocks with `homotopy` as its `simplified` first. | `Emitter.simplified_start` | `tests/test_schmitt_trigger.py` |
| A scalar Newton block with residuals of one sign searches outward for a sign change. | `Emitter.iteration` | `tests/test_newton_line_search.py` |
| A Newton block of two or more unknowns in a cycle of two points is searched on the line between them. | `Emitter.iteration` | `tests/test_newton_line_search.py` |

## Inferred
Not measured: how many of the 107 compared examples agree on the engine. `scripts/agree.py` has
no option for the backend.

## Done
Each test in the table has a twin that runs with `backend="engine"` and passes.
`scripts/agree.py` run on the engine reports the same count as on SciPy.
