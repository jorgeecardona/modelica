"""A step ends at the instant of an event on time, and the state there is not interpolated.

``Follower`` is `Modelica.Electrical.Analog.Examples.OpAmps.Differentiator` reduced to one
state: ``x`` follows a trapezoid ``u`` through a limiter with a gain of 15000. The corners of
the trapezoid are relations that read only ``time`` and the discrete ``T_start``. Located as a
crossing inside a step, the corner at the end of the flat top had ``x`` 2.4e-5 below 5, and
the gain turned that into a wrong output for the next steps.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate
from modelica.sim.kernel import build

Backend = Literal["python", "engine"]

FOLLOWER = """
model Follower
  parameter Real k = 15000;
  parameter Real period = 0.1;
  discrete Real T_start(start = 0, fixed = true);
  discrete Integer count(start = 0, fixed = true);
  Real u = -5 + (if time < T_start + 0.02 then 10 * (time - T_start) / 0.02
    else if time < T_start + 0.05 then 10
    else if time < T_start + 0.07 then 10 * (T_start + 0.07 - time) / 0.02 else 0);
  Real out = smooth(0, noEvent(if k * (u - x) > 15 then 15 else if k * (u - x) < -15 then -15 else k * (u - x)));
  Real x(start = -5, fixed = true);
equation
  when time >= (pre(count) + 1) * period then
    count = pre(count) + 1;
    T_start = time;
  end when;
  der(x) = out / 0.02;
end Follower;
"""

TRIANGLE = """
model Triangle
  parameter Real period = 0.1;
  discrete Real T_start(start = 0, fixed = true);
  discrete Integer count(start = 0, fixed = true);
  Real y = if time < T_start + 0.05 then (time - T_start) / 0.05
    else if time < T_start + 0.1 then (T_start + 0.1 - time) / 0.05 else 0;
  Boolean fire = 0.6 > y;
  Real x(start = 0, fixed = true);
equation
  when time >= (pre(count) + 1) * period then
    count = pre(count) + 1;
    T_start = time;
  end when;
  der(x) = if fire then 1 else 0;
end Triangle;
"""


def _system(source: str, name: str) -> Any:
    return causalize(flatten([parse(source)], name))


def test_a_relation_on_time_and_discrete_variables_has_a_rate() -> None:
    """The corners and the ``when`` are events on time; the relation on ``y`` is not."""
    events = build(_system(TRIANGLE, "Triangle")).code.events
    rates = {event.condition: event.rate for event in events}
    assert rates["time >= (pre(count) + 1) * period"] == 1.0
    assert rates["time < T_start + 0.05"] == -1.0
    assert rates["time < T_start + 0.1"] == -1.0
    assert rates["fire"] is None


def test_a_stiff_state_is_continuous_over_a_corner_of_its_input(backend: Backend) -> None:
    """At the end of the flat top ``x`` is on ``u``, and every corner is at its instant."""
    result = simulate(_system(FOLLOWER, "Follower"), stop=0.3, backend=backend)
    corners = np.array([0.02, 0.05, 0.07, 0.1, 0.12, 0.15, 0.17, 0.2, 0.22, 0.25, 0.27])
    found = np.unique([event.time for event in result.events])
    assert len(found) == len(corners)
    assert np.max(np.abs(found - corners)) < 1e-12
    for end_of_top in (0.05, 0.15, 0.25):
        rows = np.abs(result.time - end_of_top) < 1e-12
        assert rows.sum() == 2
        assert np.max(np.abs(result["x"][rows] - 5.0)) < 1e-9


def test_a_when_one_rounding_after_a_relation_fires_at_the_same_instant(backend: Backend) -> None:
    """``6 * 0.1`` is one ULP above ``0.5 + 0.1``; the period still restarts there.

    ``fire`` is true while the triangle is below 0.6, which is 0.6 of every period.
    """
    result = simulate(_system(TRIANGLE, "Triangle"), stop=1.0, backend=backend)
    assert result["count"][-1] == 10
    assert abs(result["x"][-1] - 0.6) < 1e-9


WRAP = """
model Wrap
  Boolean b = mod(time, 1.0) < 0.3;
  Real x(start = 0, fixed = true);
equation
  der(x) = if b then 1 else 0;
end Wrap;
"""


def test_a_relation_on_a_function_of_time_is_not_an_event_on_time(backend: Backend) -> None:
    """``mod(time, 1.0) < 0.3`` jumps at each wrap, so its instant is searched as before."""
    system = _system(WRAP, "Wrap")
    assert [event.rate for event in build(system).code.events] == [None]
    result = simulate(system, stop=3.0, backend=backend)
    assert abs(result["x"][-1] - 0.9) < 1e-6
