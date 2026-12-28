"""180 states and 17,000 state events per simulated second: the work and the accuracy.

No wall time is asserted: ``scripts/bench_events.py`` measures that.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.engine import installed
from modelica.sim.solve import simulate

if TYPE_CHECKING:
    from modelica.sim.result import Result

_SOURCE = Path(__file__).resolve().parent / "data" / "VocalTract180.mo"


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
def test_a_tenth_of_a_second_keeps_its_work_and_its_accuracy() -> None:
    """Steps and Jacobians stay bounded, and 1e-6 agrees with 1e-8 (MO-6)."""
    system = causalize(flatten([parse(_SOURCE.read_text())], "VocalTract"))
    grid = np.linspace(0.0, 0.1, 4411)

    def run(tolerance: float) -> Result:
        return simulate(system, stop=0.1, tolerance=tolerance, times=grid, backend="engine")

    def on_grid(result: Result, name: str) -> np.ndarray:
        kept = np.concatenate(([True], np.diff(result.time) > 0))
        return np.interp(grid, result.time[kept], result[name][kept])

    loose, tight = run(1e-6), run(1e-8)
    assert loose.stats is not None
    assert len(loose.events) > 1500
    assert loose.stats.steps < 30_000  # 25,229 on 2026-12-29
    assert loose.stats.jacobians < 2_200  # 1,700 on 2026-12-29
    limits = {"pRad": 1e-3}
    limits |= {f"{name}[{i}]": 3e-4 for name in "p" for i in range(1, 91)}
    limits |= {f"u[{i}]": 1e-4 for i in range(1, 91)}
    for name, limit in limits.items():
        reference = on_grid(tight, name)
        error = np.abs(on_grid(loose, name) - reference).max() / np.abs(reference).max()
        assert error <= limit, f"{name}: {error:.2g}"
