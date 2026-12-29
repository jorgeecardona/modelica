"""An electrical example simulates, or its refusal names the construct and the line (MO-4).

The Modelica Standard Library is not read here: ``scripts/reach.py`` does that. Each model
below has one construct of the Analog, Machines and PowerConverters examples. The first
group simulates and the value at the start is checked. The second group is refused, and
the message is checked for the construct and for ``file:line:column``. The third group is
not refused: the solver stops, and the message is checked for what stopped it, in words,
and for the equation with its ``file:line:column``.
"""

from __future__ import annotations

import math
import re
from typing import Literal

import pytest

from modelica.ir.causalize import CausalizationError, causalize
from modelica.ir.flatten import FlattenError, flatten
from modelica.lang import parse
from modelica.sim import SimulationError, simulate
from modelica.sim.emit import EmitError

# `aimc.is = zeros(3)` (`IMC_DOL`): the initial equation is on a variable that the model
# equations solve in one block with another unknown. a = (4 * x + 1) / 2 = 2 gives x = 0.75.
BLOCK = """\
model M
  Real x(start = 0);
  Real a;
  Real b;
initial equation
  a = 2;
equation
  der(x) = -x;
  a + b = x + 1;
  a - b = 3 * x;
end M;
"""

# `smee.is = zeros(3)` (`SMEE_DOL`): three initial equations for two states. The third
# follows from the other two, because the currents of a star sum to zero.
REDUNDANT = """\
model M
  Real i1(start = 1);
  Real i2(start = 1);
  Real i3;
initial equation
  i1 = 0;
  i2 = 0;
  i3 = 0;
equation
  der(i1) = -i1;
  der(i2) = -2 * i2;
  i3 = -(i1 + i2);
end M;
"""

# `der(aimc.idq_sr) = zeros(2)` (`IMC_Initialize`): the derivative of a variable that is
# not a state. der(y) = 2 * (1 - x) = 0 gives x = 1.
STEADY = """\
model M
  Real x(start = 0);
  Real y;
initial equation
  der(y) = 0;
equation
  der(x) = 1 - x;
  y = 2 * x;
end M;
"""

# `pre(rectifier.andCondition_p[1].y) = pre_u_start` (the thyristor bridges): `pre` of a
# Boolean that an equation computes.
PRE = """\
model M
  Real x(start = 0, fixed = true);
  Boolean b;
initial equation
  pre(b) = true;
equation
  der(x) = 1;
  b = x > 0.5 or pre(b);
end M;
"""

# `SaturatingInductor.Ipar`: a `fixed = false` parameter that an initial equation
# determines without being its left side. k ^ 3 + k = 2 gives k = 1.
PARAMETER = """\
model M
  parameter Real a = 2;
  parameter Real k(fixed = false, start = 0.5);
  Real x(start = 1, fixed = true);
initial equation
  k * k * k + k = a;
equation
  der(x) = -k * x;
end M;
"""

# `RealOutput i[2] = -spacePhasor_r.i_` (`DamperCage`): the binding of an array of signal
# connectors reads a member that is declared after it.
LATER = """\
connector Phasor
  Real v_[2];
  Real i_[2];
end Phasor;
connector RealOutput = output Real;
model Cage
  RealOutput i[2] = -phasor.i_;
  Phasor phasor;
equation
  der(phasor.i_) = {1, 2};
  phasor.v_ = {3, 4};
end Cage;
model M
  Cage cage;
end M;
"""

# `lesigma.L = 0` (`DCEE_Start`), `airGap.L[1, 2] = 0` (`SMPM_Braking`): a loop where one
# equation gives its unknown only through a parameter that is 0. der(i) = V / (L + Le) = 0.5.
ZERO_COEFFICIENT = """\
model M
  parameter Real L = 0;
  parameter Real Le = 2;
  parameter Real R = 1;
  parameter Real V = 1;
  Real i(start = 0, fixed = true);
  Real w;
  Real b;
equation
  w = -R * i + V - b;
  w = L * der(i);
  b = Le * der(i);
end M;
"""

# `eta = exp(-T / tau1) - exp(-T / tau2)` (`LightningImpulse`): an explicit value for a
# `fixed = false` parameter that another initial equation reads. b ^ 2 + 2 * b = 8 gives b = 2.
EXPLICIT = """\
model M
  parameter Real a(fixed = false, start = 1);
  parameter Real b(fixed = false, start = 1);
  Real x(start = 1, fixed = true);
initial equation
  a = 2 * b;
  b * b + a = 8;
equation
  der(x) = -a * x;
end M;
"""

SIMULATES = {
    "an initial equation on a variable a block solves": (BLOCK, {"x": 0.75, "a": 2.0}),
    "an initial equation that follows from the others": (REDUNDANT, {"i1": 0.0, "i2": 0.0}),
    "the derivative of a variable that is not a state": (STEADY, {"x": 1.0, "y": 2.0}),
    "pre of a Boolean that an equation computes": (PRE, {"b": 1.0}),
    "a fixed = false parameter in an implicit equation": (PARAMETER, {"k": 1.0}),
    "an array binding that reads a later member": (LATER, {"cage.i[2]": 0.0}),
    "a loop with a parameter coefficient that is 0": (
        ZERO_COEFFICIENT,
        {"der_i": 0.5, "w": 0.0, "b": 1.0},
    ),
    "an explicit fixed = false parameter that another one reads": (
        EXPLICIT,
        {"a": 4.0, "b": 2.0},
    ),
}

WHEN_IN_ALGORITHM = """\
model M
  Real x(start = 0, fixed = true);
  discrete Real y(start = 0);
algorithm
  when x > 0.5 then
    y := 1;
  end when;
equation
  der(x) = 1;
end M;
"""

FUNCTION = """\
function f
  input Real u;
  output Real y;
BODY
end f;
model M
  Real x(start = 0, fixed = true);
equation
  der(x) = f(x);
end M;
"""

DELAY = """\
model M
  Real x(start = 1, fixed = true);
  Real y;
  Real z;
equation
  der(x) = -y;
  y = delay(z, 0.1) + x;
  z = y * y + delay(y, 0.1);
end M;
"""

SEMILINEAR = """\
model M
  Real x(start = 1, fixed = true);
  Real y;
equation
  der(x) = -y;
  x = semiLinear(y, 2, 3);
end M;
"""

TOO_MANY = """\
model M
  Real x(start = 1, fixed = true);
  Real y;
initial equation
  y = 5;
equation
  der(x) = -x;
  y = 2 * x;
end M;
"""

SHAPE = """\
model M
  parameter Integer n(fixed = false);
  Real x[n];
equation
  x = fill(1.0, n);
end M;
"""

REFUSED = {
    "a when in an algorithm section": (WHEN_IN_ALGORITHM, FlattenError, "uses a 'when'", 5),
    "a return in a function": (
        FUNCTION.replace("BODY", "algorithm\n  y := u;\n  return;"),
        FlattenError,
        "function 'f' uses 'return'",
        2,
    ),
    "an external function": (
        FUNCTION.replace("BODY", '  external "C" y = cf(u);'),
        FlattenError,
        "function 'f' has no algorithm section",
        2,
    ),
    "an output that is never assigned": (
        FUNCTION.replace("BODY", "protected\n  Real z;\nalgorithm\n  z := u;"),
        FlattenError,
        "never assigns its output 'y'",
        3,
    ),
    "delay in an algebraic loop": (DELAY, EmitError, "no derivative rule for 'delay'", 7),
    "semiLinear solved for its argument": (
        SEMILINEAR,
        CausalizationError,
        "no derivative rule for 'semiLinear'",
        6,
    ),
    "more initial equations than unknowns": (
        TOO_MANY,
        EmitError,
        "does not follow from the others: y = 5",
        5,
    ),
    "an array shape that is not known": (SHAPE, FlattenError, "the shape of 'x'", 3),
}


# `C1.C = CapVal = 0` (`HeatingNPN_NORGate`): the derivative of a state has the coefficient 0.
NO_CAPACITANCE = """\
model M
  parameter Real C = 0;
  Real v(start = 0, fixed = true);
  Real i;
equation
  C * der(v) = i;
  i = 1 - v;
end M;
"""

# The same in a loop of three equations: with C = 0 the first and the third give i = j twice.
SINGULAR_LOOP = """\
model M
  parameter Real C = 0;
  Real v(start = 0, fixed = true);
  Real i;
  Real j;
equation
  C * der(v) + j = i;
  i + j = 1 - v;
  i - j = C * der(v);
end M;
"""

# `DemonstrateLightning`: the Newton iteration on the initial equations of the `fixed = false`
# parameters does not converge. Here no real k and m satisfy them.
NO_START = """\
model M
  parameter Real k(fixed = false, start = 1);
  parameter Real m(fixed = false, start = 1);
  Real x(start = 1, fixed = true);
initial equation
  exp(k) + m * m = -1;
  m = k * k * k;
equation
  der(x) = -k * x;
end M;
"""

# x = 1 / (1 - t): no equation is wrong, and the state has no value at t = 1.
BLOWS_UP = """\
model M
  Real x(start = 1, fixed = true);
equation
  der(x) = x * x;
end M;
"""

#: The model, the words of the message, the line it names, and whether SciPy names it too.
STOPPED = {
    "a state derivative with the coefficient 0": (
        NO_CAPACITANCE,
        "divides by the coefficient of the unknown, which is 0",
        6,
        False,
    ),
    "a loop that is singular": (
        SINGULAR_LOOP,
        "These equations do not fix their unknowns",
        7,
        False,
    ),
    "initial equations with no solution": (
        NO_START,
        "The initial equations are not solved",
        6,
        True,
    ),
    "a state that grows without limit": (
        BLOWS_UP,
        "the state that changes fastest there is 'x'",
        4,
        False,
    ),
}


@pytest.mark.parametrize("form", [*SIMULATES, *REFUSED, *STOPPED])
def test_an_example_simulates_or_its_refusal_names_the_construct_and_the_line(
    form: str, backend: Literal["python", "engine"]
) -> None:
    """Each construct simulates with the right start, or its error names what and where."""
    if form in STOPPED:
        source, words, line, on_scipy = STOPPED[form]
        system = causalize(flatten(parse(source, "example.mo"), "M"))
        with pytest.raises(SimulationError) as stop:
            simulate(system, stop=2.0, backend=backend)
        message = str(stop.value)
        assert "Singular matrix" not in message
        if backend == "python" and not on_scipy:
            # SciPy stops inside its own step, with no values to examine the blocks at.
            return
        assert words in message
        position = re.search(r" at example\.mo:(\d+):\d+", message)
        assert position is not None, message
        assert int(position.group(1)) == line
        return
    if form in SIMULATES:
        source, start = SIMULATES[form]
        system = causalize(flatten(parse(source, "example.mo"), "M"))
        result = simulate(system, stop=1.0, backend=backend)
        for name, value in start.items():
            assert float(result[name][0]) == pytest.approx(value, abs=1e-9), name
        return
    source, error, construct, line = REFUSED[form]
    with pytest.raises(error) as refusal:
        simulate(causalize(flatten(parse(source, "example.mo"), "M")), stop=1.0, backend=backend)
    message = str(refusal.value)
    assert construct in message
    position = re.search(r" at example\.mo:(\d+):\d+", message)
    assert position is not None, message
    assert int(position.group(1)) == line


def test_the_solved_start_is_the_start_of_the_run(backend: Literal["python", "engine"]) -> None:
    """The parameter the initial equation gives is the one the run integrates with."""
    result = simulate(causalize(flatten(parse(PARAMETER), "M")), stop=1.0, backend=backend)
    assert float(result["x"][-1]) == pytest.approx(math.exp(-1.0), abs=1e-5)


def test_the_steady_start_stays_steady(backend: Literal["python", "engine"]) -> None:
    """A start with ``der(y) = 0`` is a point where nothing moves."""
    result = simulate(causalize(flatten(parse(STEADY), "M")), stop=1.0, backend=backend)
    assert float(result["x"][-1]) == pytest.approx(1.0, abs=1e-6)
    assert float(result["der_y"][0]) == pytest.approx(0.0, abs=1e-9)


def test_a_pre_start_holds_the_boolean(backend: Literal["python", "engine"]) -> None:
    """``pre(b) = true`` at the start keeps ``b = x > 0.5 or pre(b)`` true from t = 0."""
    result = simulate(causalize(flatten(parse(PRE), "M")), stop=1.0, backend=backend)
    assert float(result["b"][0]) == 1.0
    assert float(result["b"][-1]) == 1.0


def test_a_later_member_is_read_element_by_element(backend: Literal["python", "engine"]) -> None:
    """``i[2] = -phasor.i_`` gives ``i[k] = -phasor.i_[k]``, with ``der(i_) = {1, 2}``."""
    result = simulate(causalize(flatten(parse(LATER), "M")), stop=1.0, backend=backend)
    assert float(result["cage.i[1]"][-1]) == pytest.approx(-1.0, abs=1e-6)
    assert float(result["cage.i[2]"][-1]) == pytest.approx(-2.0, abs=1e-6)


TORN = """\
model M
  Real s(start = 0, fixed = true);
  Real b;
  Real p;
equation
  der(s) = 1;
  s * p + b = 1;
  p + b + b * b * b = 5;
end M;
"""


def test_a_block_is_not_torn_on_a_coefficient_that_reads_a_variable(
    backend: Literal["python", "engine"],
) -> None:
    """``s * p + b = 1`` is not solved for ``p``: its coefficient ``s`` is 0 at the start."""
    result = simulate(causalize(flatten(parse(TORN), "M")), stop=1.0, backend=backend)
    # At s = 0: b = 1 and p = 5 - 1 - 1 = 3.
    assert float(result["b"][0]) == pytest.approx(1.0, abs=1e-9)
    assert float(result["p"][0]) == pytest.approx(3.0, abs=1e-9)
    assert all(math.isfinite(float(v)) for v in result["p"])
