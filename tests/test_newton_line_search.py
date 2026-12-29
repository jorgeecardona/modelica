"""Newton loops through a limiter that end without a solution, and what finds it.

Two cases, both from `Modelica.Electrical.Analog.Ideal.IdealizedOpAmpLimited`.

``Floating`` has a loop of two unknowns: the limits of ``y`` move with ``g``, as the supply of
the op amp in ``OpAmps.DifferentialAmplifier`` moves with a ground that is not connected.
Newton jumps between a point on each limit. The solution is on the line between the two
points, on the linear part: ``y = k * u / (1 + k)``.

``Latch`` has one unknown and positive feedback. For ``u`` above ``0.5 + 1 / k`` every residual
Newton reads from the lower limit has one sign, and the only solution is the upper limit.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate
from modelica.sim.emit import iterated

FLOATING = """
model Floating
  parameter Real k = 15000;
  Real u = 0.5 * cos(6 * time);
  Real y;
  Real g;
  Real x(start = 0, fixed = true);
equation
  y = smooth(0, noEvent(if k * (u - y) > g + 1 then g + 1 else if k * (u - y) < g - 1 then g - 1 else k * (u - y)));
  g + 0.01 * sin(g + y) = 0.3 * y;
  der(x) = y;
end Floating;
"""

LATCH = """
model Latch
  parameter Real k = 15000;
  Real u = time;
  Real y(start = -1);
  Real x(start = 0, fixed = true);
equation
  y = smooth(0, noEvent(if k * (0.5 * y + u) > 1 then 1 else if k * (0.5 * y + u) < -1 then -1 else k * (0.5 * y + u)));
  der(x) = y;
end Latch;
"""


def _system(source: str, name: str) -> Any:
    return causalize(flatten([parse(source)], name))


def test_the_floating_limiter_is_a_loop_of_two_unknowns() -> None:
    """A loop of one unknown is bisected, and would not reach the search on the line."""
    blocks = [block for block in _system(FLOATING, "Floating").blocks if iterated(block)]
    assert [len(block.unknowns) for block in blocks] == [2]


def test_a_loop_of_two_unknowns_through_a_limiter_is_solved() -> None:
    result = simulate(_system(FLOATING, "Floating"), stop=2.0, points=41, backend="python")
    expected = 15000 * 0.5 * np.cos(6 * result.time) / 15001
    assert np.max(np.abs(result["y"] - expected)) < 1e-9


def test_a_loop_whose_solution_ended_moves_to_the_one_that_is_left() -> None:
    """``y`` is -1 until ``u`` passes ``0.5 + 1 / k``, and 1 after it."""
    result = simulate(_system(LATCH, "Latch"), stop=1.0, backend="python")
    y, u = result["y"], result["u"]
    edge = 0.5 + 1.0 / 15000
    assert np.all(y[u < edge - 1e-3] == -1.0)
    assert np.all(y[u > edge + 1e-3] == 1.0)
    assert abs(result["x"][-1] - (1.0 - 2 * edge)) < 1e-3
