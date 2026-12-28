"""The lumped tube of GitLab issue 3: array variables, ``for`` equations and array bindings."""

from __future__ import annotations

import numpy as np

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.solve import simulate

_TUBE = """
model Tube
  parameter Integer N = 5;
  parameter Real C[N] = {1e-3 for i in 1:N};
  parameter Real L[N] = {1e-2 for i in 1:N};
  Real p[N](each start = 0, each fixed = true);
  Real u[N](each start = 0, each fixed = true);
equation
  u[1] = sin(time);
  for i in 2:N loop
    L[i] * der(u[i]) = p[i - 1] - p[i];
  end for;
  for i in 1:N - 1 loop
    C[i] * der(p[i]) = u[i] - u[i + 1];
  end for;
  C[N] * der(p[N]) = u[N] - p[N];
end Tube;
"""

_SCALAR = """
model Scalar
  Real p1(start = 0, fixed = true);
  Real p2(start = 0, fixed = true);
  Real p3(start = 0, fixed = true);
  Real p4(start = 0, fixed = true);
  Real p5(start = 0, fixed = true);
  Real u1;
  Real u2(start = 0, fixed = true);
  Real u3(start = 0, fixed = true);
  Real u4(start = 0, fixed = true);
  Real u5(start = 0, fixed = true);
equation
  u1 = sin(time);
  1e-2 * der(u2) = p1 - p2;
  1e-2 * der(u3) = p2 - p3;
  1e-2 * der(u4) = p3 - p4;
  1e-2 * der(u5) = p4 - p5;
  1e-3 * der(p1) = u1 - u2;
  1e-3 * der(p2) = u2 - u3;
  1e-3 * der(p3) = u3 - u4;
  1e-3 * der(p4) = u4 - u5;
  1e-3 * der(p5) = u5 - p5;
end Scalar;
"""


def test_the_tube_with_arrays_simulates_like_the_scalar_model() -> None:
    """Every ``p[i]`` and ``u[i]`` follows the hand-written ``p1`` ... ``u5``."""
    times = np.linspace(0.0, 0.2, 201)
    tube, scalar = (
        simulate(
            causalize(flatten([parse(source)], name)),
            stop=0.2,
            tolerance=1e-8,
            times=times,
        )
        for source, name in ((_TUBE, "Tube"), (_SCALAR, "Scalar"))
    )
    for name in ("p", "u"):
        for i in range(1, 6):
            expected = np.interp(times, scalar.time, scalar[f"{name}{i}"])
            actual = np.interp(times, tube.time, tube[f"{name}[{i}]"])
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-6, err_msg=f"{name}[{i}]")
    assert np.ptp(tube["p[5]"]) > 1e-2  # the wave reaches the last cell
