"""The counters on a `Result`: why a run is slow."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.engine import installed
from modelica.sim.solve import simulate

_SOURCE = Path(__file__).resolve().parent.parent / "examples" / "models" / "BouncingBall.mo"
_ENGINE = pytest.mark.skipif(
    installed() is None and shutil.which("rustc") is None, reason="no engine"
)


@pytest.mark.parametrize("backend", ["python", pytest.param("engine", marks=_ENGINE)])
def test_a_result_counts_steps_jacobians_and_events(backend: Literal["python", "engine"]) -> None:
    """Six bounces in three seconds, all of one relation."""
    system = causalize(flatten([parse(_SOURCE.read_text())], "BouncingBall"))
    result = simulate(system, stop=3.0, backend=backend)
    stats = result.stats
    assert stats is not None
    assert stats.steps > len(result.events)  # at least one step between two bounces
    assert stats.jacobians >= len(result.events)  # each bounce restarts the integrator
    if backend == "engine":
        assert stats.rejected is not None
        assert stats.rejected >= 0
    else:
        assert stats.rejected is None  # SciPy does not report it
    assert list(result.event_counts.values()) == [6]
    assert sum(result.event_counts.values()) == len(result.events)
