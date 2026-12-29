# The precompiled engine

`simulate()` runs a model in a precompiled Rust engine when the engine is installed. No compiler
runs on your machine. This page says when the engine runs, how to check, and how to turn it off.

## When the engine runs

`simulate(..., backend="auto")` is the default. It uses the engine when all of these are true:

- The engine is installed: a platform wheel of `modelica` carries it as `modelica/_engine.*`.
- The model is a `System`, not a `Code` or `Kernel`.
- `method="Radau"` (the default).

In every other case it uses SciPy. `backend="python"` always uses SciPy. `backend="engine"`
raises a `SimulationError` when the engine cannot run the call.

When the engine is installed but cannot lower the model (an `EmitError`), `"auto"` issues an
`EngineFallbackWarning` and runs on SciPy. To make it an error:

```python
import warnings

from modelica.sim import EngineFallbackWarning

warnings.simplefilter("error", EngineFallbackWarning)
```

Platform wheels exist for Linux x86_64, Linux aarch64, Windows x86_64 and macOS arm64. On other
platforms, `pip install modelica` installs the pure wheel, and `simulate()` uses SciPy.

## Which backend to use

- Keep `backend="auto"` (the default) and install a platform wheel. This is the choice for a
  large or stiff model. Check that `result.backend == "engine"`.
- For a stiff model of about 80 states with thousands of events, use the engine. The
  [vocal tract model](https://gitlab.com/cardona-oss/modelica/-/blob/main/tests/data/VocalTract.mo)
  (80 states, 1562 events) takes 3 s of CPU for 1 simulated second at tolerance 1e-6
  (one core, 2026-12-28).
- Pass `backend="engine"` in tests and batch jobs. A call that the engine cannot run raises
  an error, where `"auto"` would run it on SciPy.
- Pass `backend="python"` to compare the two backends, or to debug the emitted Python.
- Pass `method="BDF"`, `"LSODA"` or `"RK45"` to use that SciPy integrator. These always run
  on SciPy, and `result.backend` is `"python"`. With `backend="engine"` they raise a
  `SimulationError`.

A model of 180 states with 17,600 state events per simulated second
([source](https://gitlab.com/cardona-oss/modelica/-/blob/main/tests/data/VocalTract180.mo)) takes
12 to 13 s of CPU for 1 simulated second (one core of an Intel Core Ultra 9 386H, 2026-12-28,
41f4bfa).

## What `tolerance` promises

On the four stiff benchmark models, the error of the engine is at most 4.4 tolerances. The
promise is 20, and `tests/test_tolerance.py` asserts it.

One tolerance is `absolute + tolerance * |y|` for a state `y`. This is the error that
`simulate(tolerance=..., absolute=...)` asks the integrator to keep. `absolute` defaults to
`tolerance`.

| Model | 1e-4 | 1e-5 | 1e-6 | 1e-7 | 1e-8 | Reference distance at 1e-8 |
| --- | --- | --- | --- | --- | --- | --- |
| HIRES, to t = 321.8122 | 0.083 | 0.14 | 0.49 | 0.64 | 0.29 | 0.0065 |
| E5, to t = 1e13, `absolute=1.7e-24` | 0.48 | 0.30 | 0.35 | 0.25 | 0.57 | 3.8 |
| Robertson, to t = 1e4 | 0.076 | 0.095 | 0.12 | 0.15 | 0.16 | 0.0034 |
| VanDerPol (mu = 1000), to t = 20 | 2.9 | 3.4 | 1.6 | 1.2 | 0.48 | 1.3 |

Measured on 2026-12-29 with `moon run :bench` (`scripts/bench.py`), which also prints the CPU
time and the SciPy methods. How to read the table:

- Each number is the largest error in tolerances, over every state and 51 output instants.
  The instants are evenly spaced. For E5 they are log-spaced from 1e-5 to 1e13.
- The reference is Radau at tolerance 1e-12, computed by this project. It is not the published
  solution of the Bari test set.
- The reference distance is how far LSODA at tolerance 1e-12 is from that reference. It is
  largest at 1e-8. Add it to the error for a bound: 0.57 + 3.8 = 4.4 for E5.

The promise is about `absolute + tolerance * |y|`, not about the relative error. A state smaller
than `absolute` can have a large relative error:

- HIRES has states near 5e-5. With `absolute` equal to `tolerance`, the largest relative error
  is 60 to 400 times `tolerance`.
- With `absolute = 1e-6 * tolerance`, the largest relative error of HIRES is 0.44 to 14 times
  `tolerance`. The run takes about 3 times the steps (700 in place of 240 at 1e-8).
- At the published end point of HIRES (Bari test set, t = 321.8122), the relative error with the
  default `absolute` is 0.77 to 12 times `tolerance`.

Set `absolute` below the smallest state that you read.

## Why a run is slow

`Result.stats` holds the integrator's counters, and `Result.event_counts` says which relation
fired most:

```python
from pathlib import Path

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate

source = Path("examples/models/BouncingBall.mo").read_text()
system = causalize(flatten([parse(source)], "BouncingBall"))
result = simulate(system, stop=3.0, backend="engine")
print(result.stats)
print(result.event_counts)
```

```text
Stats(steps=109, jacobians=7, rejected=0)
{'when h <= 0': 6}
```

On SciPy `rejected` is `None`, because SciPy does not report it. A result read from a `.mat`
file has no `stats`.

## Check which one ran

`Result.backend` is `"engine"` or `"python"`:

```python
from pathlib import Path

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate

source = Path("examples/models/BouncingBall.mo").read_text()
system = causalize(flatten([parse(source)], "BouncingBall"))
result = simulate(system, stop=3.0, points=7, backend="engine")
print(result.backend, len(result.time), len(result.events))
print(result.time.round(3))
```

```text
engine 19 6
[0.    0.452 0.452 0.5   1.    1.174 1.174 1.5   1.752 1.752 2.    2.214
 2.214 2.5   2.584 2.584 2.88  2.88  3.   ]
```

## What comes back

The engine returns the same rows as SciPy:

- With `times` or `points`: the grid instants, the start and stop instants, and each event
  instant twice (the value before and after the event).
- With no grid: every accepted step, and each event instant twice.

A sweep (`modelica.sim.sweep.sweep`) loads the model into the engine once and runs every point
on it.

## How it works

`modelica.sim.vm` lowers the model to a register tape, and the engine (`engine/src/lib.rs`) runs
the tape inside a Radau IIA integrator and event loop (`engine/src/radau.rs`).
The tape format, the lowering passes and the run-time caches are in
[The engine's virtual machine](vm/index.md).

VanDerPol takes 0.21 s on the engine against 79.8 s on SciPy, and RLCCircuit 0.01 s against
0.41 s (version 0.0.231, one core). Several parameter vectors run in parallel, by default one
thread per core.

## From a source checkout

A source checkout has no installed engine, so `backend="auto"` uses SciPy. `backend="engine"`
builds the engine once with `rustc` from `engine/src` and keeps it in the cache directory.
