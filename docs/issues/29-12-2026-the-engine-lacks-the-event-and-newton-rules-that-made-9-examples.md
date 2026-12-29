---
title: The engine lacks the event and Newton rules that made 9 examples agree on SciPy
status: done
area: sim
owner: null
filed: 2026-12-29
fixed_in: 5702a3d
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

## Result
Measured 2026-12-29 with `uv run python scripts/agree.py --backend engine` (22 s, 4 workers).

| engine | agrees | differs | reference sampled too rarely |
| ------ | -----: | ------: | ---------------------------: |
| before | 99 | 8 | not a class yet |
| after | 105 | 0 | 2 |

The 8 were `PreLoad`, `Multivibrator`, `DifferentialAmplifier`, `HBridge_TrianglePWM_RL`,
`NandGate`, `PolyphaseTwoLevel_R`, `SignalGenerator` and `Differentiator`. SciPy has the same
105, and the same 2 in the last class (`PreLoad`, `Multivibrator`).

Where each rule is on the engine:

| rule | where |
| ---- | ----- |
| A step ends at the instant of an event on time | `Program.rates` in `vm.py`; `timed` in `md_integrate` (`rust_radau.py`) |
| The relations on time are decided first; a relation acts again | `md_stale` |
| A crossing past its zero acts with the one that was located | `queued` in `md_integrate` |
| A segment of no length has no rows | `md_unrow` |
| The Newton guess is the solution of the last accepted step | `Program.guesses`; `MdGuess` and the `md_anchor_*` functions |
| The start solves the blocks with `homotopy` as its `simplified` | `_Lowering.latch` in `vm.py` |
| The two Newton searches | `Program::newton_scalar` and `newton_system` in `engine/src/lib.rs`; `_Machine.reach` and `line` in `vm.py` |

The tests of the table above take a `backend` fixture (`tests/conftest.py`) and run on SciPy and
on the engine. The `_crossed_too` test reads SciPy internals, so its engine twin is
`test_a_timer_starts_when_its_input_becomes_true`. `test_every_method_follows_the_accepted_steps`
is for the SciPy methods only. One test is new:
`test_two_crossings_a_few_ulps_apart_leave_no_row_between_them` fails on the engine of `9fda978`
(2 rows with one relation switched and the other not) and passes now.

Found and not fixed:
[the engine reports a row between two crossings with one root when the second indicator is exactly zero](29-12-2026-the-engine-reports-a-row-between-two-crossings-with-one-root-when.md).

## Done
Each test in the table has a twin that runs with `backend="engine"` and passes.
`scripts/agree.py` run on the engine reports the same count as on SciPy.
