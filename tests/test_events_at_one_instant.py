"""Several events at one instant act together, in an order that leaves no stale value.

Each model is a part of a `Modelica.Electrical.PowerConverters` example, where a pulse
width modulator compares a held signal with a sawtooth or a triangle, and a ``Timer`` starts
when a source crosses zero.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate
from modelica.sim.kernel import build
from modelica.sim.solve import _Run  # pyright: ignore[reportPrivateUsage]

if TYPE_CHECKING:
    from modelica.sim.result import Event

Backend = Literal["python", "engine"]

# The sawtooth reaches the held signal (1.0) at the instant its ``when`` restarts it.
SAW = """
model Saw
  parameter Real period = 0.1;
  discrete Real T_start(start = 0, fixed = true);
  discrete Integer count(start = 0, fixed = true);
  Real saw = (time - T_start) / period;
  Boolean on = 1.0 >= saw;
  Real x(start = 0, fixed = true);
equation
  when time >= (pre(count) + 1) * period then
    count = pre(count) + 1;
    T_start = time;
  end when;
  der(x) = if on then 1 else 0;
end Saw;
"""

# Two relations with one root, as two phases with the same duty cycle have.
TWO = """
model Two
  parameter Real period = 0.1;
  discrete Real T1(start = 0, fixed = true);
  discrete Real T2(start = 0, fixed = true);
  discrete Integer count(start = 0, fixed = true);
  Real saw1 = (time - T1) / period;
  Real saw2 = (time - T2) / period;
  Boolean a = 0.75 >= saw1;
  Boolean b = 0.75 >= saw2;
  Real x(start = 0, fixed = true);
equation
  when time >= (pre(count) + 1) * period then
    count = pre(count) + 1;
    T1 = time;
    T2 = time;
  end when;
  der(x) = (if a then 1 else 0) + (if b then 1 else 0);
end Two;
"""

# `Modelica.Blocks.Logical.Timer`: a ``when`` on a Boolean, and the relation that sets it.
TIMER = """
model Timer
  Real s(start = 0, fixed = true);
  Boolean u = s > 0.5;
  discrete Real entry(start = -1, fixed = true);
  Real y = if u then time - entry else 0.0;
equation
  der(s) = 1;
  when u then
    entry = time;
  end when;
end Timer;
"""


def _system(source: str, name: str) -> Any:
    return causalize(flatten([parse(source)], name))


def test_a_relation_is_decided_again_after_a_when_moved_its_input(backend: Backend) -> None:
    """``on`` goes false as the sawtooth reaches 1.0, and true again as the ``when`` restarts it.

    Both are at one instant, so no row has ``on`` false. Decided once only, ``on`` stayed
    false after the restart.
    """
    result = simulate(_system(SAW, "Saw"), stop=1.0, backend=backend)
    assert result["count"][-1] >= 9
    assert np.all(result["on"] == 1.0)
    assert abs(result["x"][-1] - 1.0) < 1e-9


def test_two_crossings_with_one_root_leave_no_row_between_them(backend: Backend) -> None:
    """No row has ``a`` different from ``b``: that state lasts for no time."""
    result = simulate(_system(TWO, "Two"), stop=1.0, backend=backend)
    assert {0.0, 1.0} == set(result["a"])
    assert np.all(result["a"] == result["b"])
    assert abs(result["x"][-1] - 1.5) < 1e-6


def test_a_crossing_past_its_zero_at_the_instant_of_another_acts_with_it() -> None:
    """The ``when u`` of a timer fires with the relation ``u``, whichever one SciPy reports.

    SciPy reports the first crossing of a step. The other one has the same root, and
    rounding can leave it past its zero at the instant, where the next segment does not
    report it. Here the step goes from 0.4 to one rounding past 0.5 and the relation is the
    one reported.
    """
    kernel = build(_system(TIMER, "Timer"), observed_jacobian=False)
    causes = [str(trigger) for trigger in kernel.code.events]
    relation, branch = causes.index("s > 0.5 changed"), causes.index("when s > 0.5")
    p, _, w = kernel.start(0.0)
    run = _Run(kernel, p, w, 1e-6, 1e-6, "Radau")
    at = 0.5 + 1e-12
    segment: Any = SimpleNamespace(t=np.array([0.4, at]), y=np.array([[0.4, at]]))

    together = run._crossed_too(segment, relation, at, segment.y[:, -1])  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    assert together == [branch]

    events: list[Event] = []
    run._settle(at, segment.y[:, -1], relation, events, together)  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    assert sorted(event.cause for event in events) == ["s > 0.5 changed", "when s > 0.5"]
    names = list(kernel.code.observed)
    assert w[names.index("entry")] == at


# Two thresholds 3 ULPs apart: the sawtooth passes the second one a few ULPs of time after the
# first. ``abs`` keeps the relations from being events on time, so each is located as a root.
NEAR = """
model Near
  parameter Real period = 0.1;
  parameter Real h1 = 0.75;
  parameter Real h2 = 0.7500000000000003;
  discrete Real T(start = 0, fixed = true);
  discrete Integer count(start = 0, fixed = true);
  Real saw = abs(time - T) / period;
  Boolean a = h1 >= saw;
  Boolean b = h2 >= saw;
  Real x(start = 0, fixed = true);
equation
  when time >= (pre(count) + 1) * period then
    count = pre(count) + 1;
    T = time;
  end when;
  der(x) = (if a then 1 else 0) + (if b then 1 else 0);
end Near;
"""


def test_two_crossings_a_few_ulps_apart_leave_no_row_between_them(backend: Backend) -> None:
    """The second crossing is located in the next step, and that step has no rows.

    The engine reported 2 rows with ``a`` false and ``b`` true before it had this rule, as
    `Modelica.Electrical.PowerConverters.Examples.DCAC.PolyphaseTwoLevel.PolyphaseTwoLevel_R`
    had a row with one phase switched and the next one not.
    """
    result = simulate(_system(NEAR, "Near"), stop=1.0, backend=backend)
    assert {0.0, 1.0} == set(result["a"])
    assert np.all(result["a"] == result["b"])
    assert abs(result["x"][-1] - 1.5) < 1e-6


def test_a_timer_starts_when_its_input_becomes_true(backend: Backend) -> None:
    """``when u`` fires with the relation ``u``: ``entry`` is 0.5, not its start value -1."""
    result = simulate(_system(TIMER, "Timer"), stop=1.0, backend=backend)
    assert sorted(event.cause for event in result.events) == ["s > 0.5 changed", "when s > 0.5"]
    assert abs(result["entry"][-1] - 0.5) < 1e-9
    assert abs(result["y"][-1] - 0.5) < 1e-9
