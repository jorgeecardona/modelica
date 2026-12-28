"""A run with more events than the engine's first event buffer."""

from __future__ import annotations

import shutil

import numpy as np
import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.engine import installed
from modelica.sim.solve import simulate

# ``sample`` fires 5000 times in one second, more than the 4096 the buffer starts with.
_SOURCE = """
model Ticks
  Real x(start = 0, fixed = true);
  discrete Real count(start = 0, fixed = true);
equation
  der(x) = 1;
  when sample(0.0001, 0.0002) then
    count = pre(count) + 1;
  end when;
end Ticks;
"""


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
def test_the_engine_keeps_every_event() -> None:
    """Every event is on the result, whatever the output grid."""
    system = causalize(flatten([parse(_SOURCE)], "Ticks"))
    result = simulate(system, stop=1.0, points=11, backend="engine")
    assert result["count"][-1] == 5000
    assert len(result.events) == 5000


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
def test_rows_past_the_first_buffer_are_complete() -> None:
    """10,000 event rows do not fit the first buffer of 4096; none is lost or out of order."""
    system = causalize(flatten([parse(_SOURCE)], "Ticks"))
    result = simulate(system, stop=1.0, points=11, backend="engine")
    assert len(result.time) == 11 + 2 * 5000
    assert np.all(np.diff(result.time) >= 0)
    assert result.time[-1] == 1.0
    np.testing.assert_allclose(result["x"], result.time, rtol=0, atol=1e-9)
