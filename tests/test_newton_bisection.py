"""A scalar algebraic loop through a limiter: Newton does not converge, bisection does.

``y`` is ``k * (u - y)`` limited to ``[-1, 1]``. Where the limiter is active its slope is
zero, so Newton started there jumps between -1 and 1. The solution is on the linear part:
``y = k * u / (1 + k)``. `Modelica.Electrical.Analog.Ideal.IdealizedOpAmpLimited` with a
feedback connection is this equation.
"""

from __future__ import annotations

import shutil
from typing import Any

import numpy as np
import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate
from modelica.sim.emit import iterated
from modelica.sim.engine import installed

FOLLOWER = """
model Follower
  parameter Real k = 15000;
  Real u = 0.5 * cos(6 * time);
  Real y;
  Real x(start = 0, fixed = true);
equation
  y = smooth(0, noEvent(if k * (u - y) > 1 then 1 else if k * (u - y) < -1 then -1 else k * (u - y)));
  der(x) = y;
end Follower;
"""


def _system() -> Any:
    return causalize(flatten([parse(FOLLOWER, "Follower.mo")], "Follower"))


def _check(backend: str) -> None:
    result = simulate(_system(), stop=2.0, points=41, backend=backend)  # pyright: ignore[reportArgumentType]
    expected = 15000 * 0.5 * np.cos(6 * result.time) / 15001
    assert np.max(np.abs(result["y"] - expected)) < 1e-9


def test_the_model_has_a_block_that_is_iterated() -> None:
    """Without one the two tests below would not reach the Newton loop."""
    assert any(iterated(block) for block in _system().blocks)


def test_scipy_follows_the_input_through_the_limiter() -> None:
    _check("python")


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
def test_the_engine_follows_the_input_through_the_limiter() -> None:
    _check("engine")
