"""The comparison with the Standard Library reference results states its tolerance (MO-5).

No reference file is downloaded here: ``scripts/agree.py`` does that. These tests prove the
rule it applies, on a model whose exact solution is known.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "agree.py"

DECAY = """
model Decay
  Real x(start = 1, fixed = true);
equation
  der(x) = -x;
end Decay;
"""


@pytest.fixture(scope="module")
def agree() -> Any:
    spec = importlib.util.spec_from_file_location("agree", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["agree"] = module  # a dataclass looks its module up here
    spec.loader.exec_module(module)
    return module


def test_a_simulated_result_agrees_with_its_reference_within_the_stated_tolerance(
    agree: Any, tmp_path: Path
) -> None:
    """A run of ``der(x) = -x`` is within 0.002 of the range of a reference CSV of exp(-t)."""
    reference_time = np.linspace(0.0, 5.0, 101)
    path = tmp_path / "Decay.csv"
    lines = ['"time","x"', *(f"{t!r},{float(np.exp(-t))!r}" for t in reference_time.tolist())]
    path.write_text("\n".join(lines) + "\n")
    columns = agree.read_reference(path)
    assert list(columns) == ["time", "x"]

    result = simulate(causalize(flatten(parse(DECAY), "Decay")), stop=5.0)
    distance = agree.deviation(columns["time"], columns["x"], result.time, result["x"])

    assert agree.VALUE_TOLERANCE == 0.002
    assert agree.TIME_TOLERANCE == 0.002
    assert distance <= agree.VALUE_TOLERANCE


def test_a_result_that_is_one_percent_off_differs(agree: Any) -> None:
    """A trajectory 1 % of the range above the reference is 5 times outside the tolerance."""
    time = np.linspace(0.0, 1.0, 1001)
    reference = np.sin(2 * np.pi * time)
    spread = float(reference.max() - reference.min())
    # No time window: on a slope the window would absorb part of a vertical offset.
    distance = agree.deviation(time, reference, time, reference + 0.01 * spread, time_tolerance=0)
    assert distance == pytest.approx(0.01)
    assert distance > agree.VALUE_TOLERANCE


def test_an_event_inside_the_time_window_is_no_error(agree: Any) -> None:
    """A step 0.1 % of the span later than the reference agrees; 1 % later differs."""
    reference_time = np.linspace(0.0, 1.0, 1001)
    reference = np.where(reference_time < 0.5, 0.0, 1.0)

    def step_at(instant: float) -> tuple[Any, Any]:
        time = np.array([0.0, instant, instant, 1.0])
        return time, np.array([0.0, 0.0, 1.0, 1.0])

    assert agree.deviation(reference_time, reference, *step_at(0.501)) == 0.0
    assert agree.deviation(reference_time, reference, *step_at(0.51)) == pytest.approx(1.0)


def test_a_constant_signal_is_scaled_by_its_magnitude(agree: Any) -> None:
    """A constant has no range: the error is divided by its magnitude, or by 1 at zero."""
    time = np.linspace(0.0, 1.0, 11)
    assert agree.scale(np.full(11, 50.0)) == 50.0
    assert agree.scale(np.zeros(11)) == 1.0
    assert agree.deviation(time, np.full(11, 50.0), time, np.full(11, 50.05)) == pytest.approx(
        0.001
    )


def test_a_reference_cell_that_is_not_a_number_is_refused(agree: Any, tmp_path: Path) -> None:
    """A downloaded file is read as numbers only."""
    path = tmp_path / "Bad.csv"
    path.write_text('"time","x"\n0,1\n1,__import__\n')
    with pytest.raises(ValueError, match="could not convert"):
        agree.read_reference(path)


def _spike(time: Any) -> Any:
    """A ramp with a turn of height 0.5 between 0.54 and 0.56."""
    return time + 0.5 * np.clip(1.0 - np.abs(time - 0.55) / 0.01, 0.0, None)


def test_a_turn_between_two_reference_samples_is_its_own_class(agree: Any) -> None:
    """The run does not agree, and the count says why: no reference sample is on the turn.

    The reference has one sample every 0.1 and the time window is 0.002, so the turn at 0.55
    is outside the tube. Every reference sample is on our trajectory.
    """
    reference_time = np.linspace(0.0, 1.0, 11)
    time = np.linspace(0.0, 1.0, 1001)
    row = agree.Row("Spike")
    agree.judge(row, reference_time, {"x": reference_time.copy()}, time, {"x": _spike(time)})

    assert row.verdict == "reference sampled too rarely"
    assert row.worst == pytest.approx(0.5, abs=0.01)
    assert row.at_reference <= agree.VALUE_TOLERANCE
    assert "between the reference samples at 0.5 and 0.6" in row.detail


def test_a_result_off_at_the_reference_samples_differs(agree: Any) -> None:
    """One percent off at every reference sample is "differs", with or without a turn."""
    reference_time = np.linspace(0.0, 1.0, 11)
    time = np.linspace(0.0, 1.0, 1001)
    row = agree.Row("Off")
    agree.judge(row, reference_time, {"x": reference_time.copy()}, time, {"x": _spike(time) + 0.01})

    assert row.verdict == "differs"
    assert row.at_reference > agree.VALUE_TOLERANCE


def test_a_result_inside_the_tube_agrees(agree: Any) -> None:
    reference_time = np.linspace(0.0, 1.0, 11)
    time = np.linspace(0.0, 1.0, 1001)
    row = agree.Row("Ramp")
    agree.judge(row, reference_time, {"x": reference_time.copy()}, time, {"x": time.copy()})

    assert row.verdict == "agrees"
    assert row.at_reference == 0.0
