"""The 80-state vocal tract of GitLab issues 3 and 4: stiff, with state and time events."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.engine import installed
from modelica.sim.solve import simulate

_SOURCE = Path(__file__).resolve().parent / "data" / "VocalTract.mo"


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
def test_one_simulated_second_of_the_vocal_tract_takes_under_a_minute() -> None:
    """One thread, so the CPU time is the time on one core. It was 3 s on 2026-12-28."""
    system = causalize(flatten([parse(_SOURCE.read_text())], "VocalTract"))
    started = time.process_time()
    result = simulate(system, stop=1.0, tolerance=1e-6, points=8001, backend="engine")
    assert time.process_time() - started < 60.0  # the limit of MO-2
    assert len(system.states) == 80  # the size MO-2 names
    assert any(event.cause == "u[30] > 0 changed" for event in result.events)  # a state event
