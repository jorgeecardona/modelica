"""The engine's error on HIRES, E5, Robertson and VanDerPol is at most 20 tolerances (MO-7).

No wall time is asserted: ``scripts/bench.py`` measures that.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from modelica.sim.engine import installed

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench.py"

#: What need MO-7 promises: the error is at most this many times the tolerance.
LIMIT = 20.0


def _bench() -> Any:
    spec = importlib.util.spec_from_file_location("bench", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench"] = module  # a dataclass looks its module up here
    spec.loader.exec_module(module)
    return module


def test_the_sweep_covers_the_four_models_from_1e_4_to_1e_8() -> None:
    """Each model of the need is measured at 1e-4 and at 1e-8."""
    bench = _bench()
    assert set(bench.PROBLEMS) == {"HIRES", "E5", "Robertson", "VanDerPol"}
    for problem in bench.PROBLEMS.values():
        assert max(problem.tolerances) == 1e-4
        assert min(problem.tolerances) == 1e-8


@pytest.mark.skipif(installed() is None and shutil.which("rustc") is None, reason="no engine")
@pytest.mark.parametrize("stem", ["HIRES", "E5", "Robertson", "VanDerPol"])
def test_the_engine_error_is_at_most_20_tolerances(stem: str) -> None:
    """The error and the distance between the two references sum to at most 20 tolerances.

    The error of a state ``y`` is counted in units of ``absolute + tolerance * |y|``. The
    largest sum was 4.4 on 2026-12-29 (E5 at 1e-8).
    """
    bench = _bench()
    problem = bench.PROBLEMS[stem]
    model = bench.system(stem)
    grid = problem.grid(51)
    truth, witness = bench.reference(model, problem, grid)
    for tolerance in problem.tolerances:
        point = bench.measure(model, problem, grid, bench.ENGINE, tolerance, truth, witness)
        bound = point["times_tolerance"] + point["reference_spread"]
        assert bound <= LIMIT, f"{stem} at {tolerance:.0e}: {bound:.3g} tolerances"
