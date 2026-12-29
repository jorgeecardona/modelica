"""Measure the error and the CPU time of each integrator on four stiff models, for each tolerance.

Run it with ``moon run :bench``, or directly. It prints one table for each model and, with
``--out``, writes the same numbers as JSON.

The methods are the engine (Radau on the precompiled Rust engine) and SciPy's Radau, BDF and
LSODA. The engine rows are left out when no engine is installed and ``rustc`` cannot build one.

**The error is counted in tolerances.** A run at ``tolerance`` and ``absolute`` asks the
integrator to keep the error of each state ``y`` below ``absolute + tolerance * |y|``. The
column ``x tol`` is the largest error divided by that number, over every state and every output
instant. ``absolute`` is equal to ``tolerance`` unless the model sets it (E5 does).

**The reference is computed here.** It is Radau at ``REFERENCE`` tolerance. LSODA at the same
tolerance is the witness: the column ``ref`` is the distance between the two, in the same unit.
The error against the true solution is at most ``x tol`` plus ``ref`` when one of the two is
exact to that distance. This measures agreement between two methods. It is not a comparison
with the published solutions of the Bari test set.

``tests/test_tolerance.py`` asserts ``x tol + ref <= 20`` for the engine. It asserts no time.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from modelica.ir.causalize import causalize
from modelica.lang import parse
from modelica.sim import engine, flatten
from modelica.sim.solve import simulate

if TYPE_CHECKING:
    from modelica.ir.system import System

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

#: The tolerance of the reference solution, and the two methods that compute it. The first is
#: the reference. The second is the witness.
REFERENCE = 1e-12
WITNESSES = ("Radau", "LSODA")

#: The name of the engine row. It is Radau with ``backend="engine"``.
ENGINE = "engine"
SCIPY = ("Radau", "BDF", "LSODA")

TOLERANCES = (1e-4, 1e-5, 1e-6, 1e-7, 1e-8)


@dataclass(frozen=True)
class Problem:
    """One model of the sweep: how far it runs, and where its error is measured."""

    stop: float
    absolute: float | None = None
    """The absolute tolerance of every run. ``None`` makes it equal to the tolerance."""

    spacing: Literal["linear", "log"] = "linear"
    """How the output instants are spread over ``0 .. stop``."""

    tolerances: tuple[float, ...] = TOLERANCES

    def grid(self, points: int) -> np.ndarray:
        """The output instants: ``points`` of them, ``0`` and ``stop`` included."""
        if self.spacing == "linear":
            return np.linspace(0.0, self.stop, points)
        # A log grid cannot hold 0. It starts 18 decades below `stop`.
        decades = np.geomspace(self.stop * 1e-18, self.stop, points - 1)
        return np.concatenate(([0.0], decades))

    def floor(self, tolerance: float) -> float:
        """The absolute tolerance of a run at ``tolerance``."""
        return tolerance if self.absolute is None else self.absolute


#: The four models of need MO-7.
#:
#: `Robertson` runs to 1e4, not to the 1e11 of the Bari test set: the transient ends long before.
#:
#: `VanDerPol` (mu = 1000) runs to 20, not to the 3000 of its `.toml`. The period is about 1600,
#: and SciPy's Radau needs 118 s for 3000 at tolerance 1e-4. At 20 the solution has passed its
#: first sharp corner.
#:
#: `HIRES` runs to 321.8122, the end point of the Bari test set.
#:
#: `E5` runs to 1e13 with ``absolute = 1.7e-24``, the values of the Bari test set. Its states
#: span 1e-3 to 1e-291, so one number cannot be both tolerances. Its instants are log-spaced
#: because the solution moves over 18 decades of time.
PROBLEMS: dict[str, Problem] = {
    "HIRES": Problem(stop=321.8122),
    "E5": Problem(stop=1.0e13, absolute=1.7e-24, spacing="log"),
    "Robertson": Problem(stop=1.0e4),
    "VanDerPol": Problem(stop=20.0),
}


def system(stem: str) -> System:
    """The model ``examples/models/<stem>.mo``, flattened and causalized."""
    model = EXAMPLES / "models" / f"{stem}.mo"
    spec = tomllib.loads(model.with_suffix(".toml").read_text(encoding="utf-8"))
    sources = [
        parse((EXAMPLES / "library" / f"{name}.mo").read_text(encoding="utf-8"))
        for name in spec["requires"]
    ]
    sources.append(parse(model.read_text(encoding="utf-8")))
    return causalize(flatten(sources, stem))


def methods() -> tuple[str, ...]:
    """The rows of each table: the engine first when one can run, then the SciPy methods."""
    if engine.installed() is None and shutil.which("rustc") is None:
        return SCIPY
    return (ENGINE, *SCIPY)


def sampled(result: Any, model: System, grid: np.ndarray) -> np.ndarray:
    """The states at the requested instants, as one array, in `System.states` order."""
    at = np.searchsorted(result.time, grid)
    return np.stack([result[name][at] for name in model.states])


def once(
    model: System, problem: Problem, grid: np.ndarray, method: str, tolerance: float
) -> tuple[Any, int]:
    """Run ``model`` once and return the result and the number of steps.

    ``method`` is `ENGINE` or a SciPy name. A SciPy name always runs on SciPy. The step count
    of the engine is exact. For SciPy it is the number of rows of the result, which also holds
    the output instants.
    """
    on_engine = method == ENGINE
    result = simulate(
        model,
        stop=problem.stop,
        times=grid,
        tolerance=tolerance,
        absolute=problem.floor(tolerance),
        method="Radau" if on_engine else method,
        backend="engine" if on_engine else "python",
    )
    steps = result.stats.steps if result.stats is not None else len(result.time)
    return result, steps


def reference(model: System, problem: Problem, grid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The reference states and the witness states, both at `REFERENCE` tolerance.

    The reference runs on the engine when one is installed, else on SciPy.
    """
    first, second = (
        simulate(
            model,
            stop=problem.stop,
            times=grid,
            tolerance=REFERENCE,
            absolute=problem.floor(REFERENCE),
            method=method,
        )
        for method in WITNESSES
    )
    return sampled(first, model, grid), sampled(second, model, grid)


def in_tolerances(got: np.ndarray, truth: np.ndarray, problem: Problem, tolerance: float) -> float:
    """The largest error of ``got``, divided by ``absolute + tolerance * |truth|``."""
    allowed = problem.floor(tolerance) + tolerance * np.abs(truth)
    return float((np.abs(got - truth) / allowed).max())


def measure(
    model: System,
    problem: Problem,
    grid: np.ndarray,
    method: str,
    tolerance: float,
    truth: np.ndarray,
    witness: np.ndarray,
    repeats: int = 1,
) -> dict[str, float]:
    """One row of a table: the error of one method at one tolerance, and its best time.

    ``seconds`` is the smallest of ``repeats`` runs, because other work on the machine only
    makes a run slower. ``times_tolerance`` and ``reference_spread`` are the columns ``x tol``
    and ``ref`` of the module docstring.
    """
    times: list[float] = []
    started = time.perf_counter()
    answer, steps = once(model, problem, grid, method, tolerance)
    times.append(time.perf_counter() - started)
    for _ in range(repeats - 1):
        started = time.perf_counter()
        once(model, problem, grid, method, tolerance)
        times.append(time.perf_counter() - started)
    got = sampled(answer, model, grid)
    scale = np.maximum(np.abs(truth), 1e-30)
    return {
        "tolerance": tolerance,
        "absolute": problem.floor(tolerance),
        "seconds": min(times),
        "times_tolerance": in_tolerances(got, truth, problem, tolerance),
        "reference_spread": in_tolerances(witness, truth, problem, tolerance),
        "relative_error": float(np.abs((got - truth) / scale).max()),
        "absolute_error": float(np.abs(got - truth).max()),
        "steps": steps,
    }


def run(repeats: int, points: int) -> dict[str, Any]:
    """Print the table of every model and return the numbers."""
    machine = {
        "processor": platform.processor() or platform.machine(),
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    rows = methods()
    print(f"machine   {machine['processor']}, python {machine['python']}")
    print(
        f"reference {WITNESSES[0]} at rtol = {REFERENCE:.0e}, computed here."
        f" Witness: {WITNESSES[1]} at the same tolerance."
    )
    print(f"timing    best of {repeats}")
    if ENGINE not in rows:
        print("engine    not installed and no rustc to build it: no engine rows")
    print()

    collected: dict[str, Any] = {"machine": machine, "reference": REFERENCE, "problems": {}}
    for stem, problem in PROBLEMS.items():
        model = system(stem)
        grid = problem.grid(points)
        truth, witness = reference(model, problem, grid)
        print(f"{stem}, to t = {problem.stop:g}, {len(model.states)} states")
        print(
            f"  {'method':8s} {'rtol':>8s} {'atol':>8s} {'seconds':>10s}"
            f" {'x tol':>9s} {'ref':>9s} {'steps':>7s}"
        )
        collected["problems"][stem] = {"stop": problem.stop, "curves": {}}
        for method in rows:
            curve = [
                measure(model, problem, grid, method, tolerance, truth, witness, repeats)
                for tolerance in problem.tolerances
            ]
            for point in curve:
                print(
                    f"  {method:8s} {point['tolerance']:8.0e} {point['absolute']:8.0e}"
                    f" {point['seconds']:9.4f}s {point['times_tolerance']:9.3g}"
                    f" {point['reference_spread']:9.2g} {point['steps']:7.0f}"
                )
            collected["problems"][stem]["curves"][method] = curve
        print()
    return collected


def main() -> None:
    """Parse the command line, run the sweep and write the JSON file when asked."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--points", type=int, default=51)
    parser.add_argument("--out", type=Path, default=None)
    arguments = parser.parse_args()
    collected = run(arguments.repeats, arguments.points)
    if arguments.out:
        arguments.out.write_text(json.dumps(collected, indent=2) + "\n", encoding="utf-8")
        print(f"written to {arguments.out}")


if __name__ == "__main__":
    main()
