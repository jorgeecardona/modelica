"""An algebraic loop with several solutions stays on the solution the trajectory is on.

``Schmitt`` is `Modelica.Electrical.Analog.Examples.OpAmps.Multivibrator` reduced to one
state. ``y`` is ``k * (0.5 * y - x)`` limited to ``[-1, 1]``, with positive feedback, so for
``x`` between -0.5 and 0.5 the loop has three solutions: -1, 1 and one between them.
``homotopy`` names -1 as the start. ``x`` then falls until the solution -1 ends at
``x = -0.5 + 1 / k``, the loop moves to 1, and ``x`` rises to ``0.5 - 1 / k``.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate
from modelica.sim.emit import iterated
from modelica.sim.kernel import build

Backend = Literal["python", "engine"]

SCHMITT = """
model Schmitt
  parameter Real k = 15000;
  Real x(start = 0, fixed = true);
  Real y;
equation
  y = homotopy(smooth(0, noEvent(if k * (0.5 * y - x) > 1 then 1 else if k * (0.5 * y - x) < -1 then -1 else k * (0.5 * y - x))), -1);
  der(x) = y;
end Schmitt;
"""

EDGE = 0.5 - 1.0 / 15000


def _system() -> Any:
    return causalize(flatten([parse(SCHMITT)], "Schmitt"))


def test_the_loop_is_iterated_and_its_guess_has_a_slot() -> None:
    """Without a Newton block the tests below would not reach the guess."""
    system = _system()
    assert [block.unknowns for block in system.blocks if iterated(block)] == [("y",)]
    code = build(system).code
    assert [code.observed[slot] for slot in code.guesses] == ["y"]


def test_the_start_is_the_solution_homotopy_names(backend: Backend) -> None:
    """With a guess of 0 the start is the solution between the limits, and nothing moves."""
    result = simulate(_system(), stop=0.1, backend=backend)
    assert result["y"][0] == -1.0


def test_the_output_switches_where_its_solution_ends(backend: Backend) -> None:
    """``x`` turns at ``0.5 - 1 / k`` on both sides, not where a trial step went."""
    result = simulate(_system(), stop=2.5, backend=backend)
    x = result["x"]
    assert set(np.round(result["y"], 9)) == {-1.0, 1.0}
    assert abs(x.min() + EDGE) < 1e-6
    assert abs(x.max() - EDGE) < 1e-6


def test_the_reported_output_is_the_one_the_integration_used(backend: Backend) -> None:
    """Between two rows with the same ``y``, ``x`` moves by ``y`` times the time between them."""
    for grid in (None, 26):
        result = simulate(_system(), stop=2.5, points=grid, backend=backend)
        x, y, time = result["x"], result["y"], result.time
        step = np.diff(time)
        same = (y[1:] == y[:-1]) & (step > 0.0)
        if grid is not None:
            # A row pair with a switch between them has the same ``y`` at both ends only
            # when two switches are between them; the grid is finer than that.
            assert step.max() < 2 * EDGE
        slope = np.diff(x)[same] / step[same]
        turning = np.abs(np.abs(x[1:][same]) - EDGE) < 1e-3
        assert np.max(np.abs(slope - y[1:][same])[~turning]) < 1e-6


@pytest.mark.parametrize("method", ["Radau", "BDF", "RK45", "LSODA"])
def test_every_method_follows_the_accepted_steps(method: str) -> None:
    """The guess follows the steps of each SciPy method, not of Radau only."""
    result = simulate(_system(), stop=1.2, backend="python", method=method)
    assert set(np.round(result["y"], 9)) == {-1.0, 1.0}
    assert abs(result["x"].min() + EDGE) < 1e-4
