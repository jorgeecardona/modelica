"""A ``fixed = true`` start on a variable that is not a state is an initial equation.

``gap = b - a`` has ``gap(start = 1, fixed = true)``. The states are ``a`` and ``b``, and only
``a`` has a fixed start. The initial value of ``b`` is the one that makes ``gap`` equal 1.
`Modelica.Electrical.Machines` examples write ``wMechanical(fixed = true, start = wNominal)``
the same way: the state is the ``w`` of the rotor inertia.
"""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate
from modelica.sim.engine import installed

GAP = """
model Gap
  Real a(start = 2, fixed = true);
  Real b;
  Real gap(start = 1, fixed = true);
equation
  gap = b - a;
  der(a) = 0;
  der(b) = -b;
end Gap;
"""

CHAIN = """
model Chain
  Real a;
  Real b;
  Real sum(start = 5, fixed = true);
  Real twice(start = 4, fixed = true);
equation
  sum = a + b;
  twice = 2 * a;
  der(a) = 0;
  der(b) = 0;
end Chain;
"""


def _system(source: str, name: str) -> Any:
    return causalize(flatten([parse(source, f"{name}.mo")], name))


def test_the_states_are_the_two_integrated_variables() -> None:
    """Otherwise ``gap`` would hold its own start and the tests below would prove nothing."""
    assert set(_system(GAP, "Gap").states) == {"a", "b"}


def test_scipy_starts_the_free_state_where_the_fixed_start_holds() -> None:
    result = simulate(_system(GAP, "Gap"), stop=1.0, points=3, backend="python")
    assert result["b"][0] == pytest.approx(3.0)
    assert result["gap"][0] == pytest.approx(1.0)


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
def test_the_engine_starts_the_free_state_where_the_fixed_start_holds() -> None:
    result = simulate(_system(GAP, "Gap"), stop=1.0, points=3, backend="engine")
    assert result["b"][0] == pytest.approx(3.0)


def test_a_fixed_start_that_reads_two_free_states_waits_for_the_other_one() -> None:
    """``sum`` reads ``a`` and ``b``; ``twice`` gives ``a = 2`` first, then ``b = 3``."""
    result = simulate(_system(CHAIN, "Chain"), stop=1.0, points=3, backend="python")
    assert result["a"][0] == pytest.approx(2.0)
    assert result["b"][0] == pytest.approx(3.0)
