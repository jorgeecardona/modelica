"""A plug: a connector that holds an array of pins, and what the polyphase library does with it.

``Modelica.Electrical.Polyphase`` builds every component out of ``Pin pin[m]`` inside a
``Plug`` and an array of single-phase components between two plugs. 19 of the Analog,
Machines and PowerConverters examples stopped at ``ac.pin[:].v`` (need MO-4). The tests
below are one for each construct those examples needed to get from load to a result.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest

from modelica import ir
from modelica.ir.flatten import FlattenError, flatten
from modelica.lang import parse
from modelica.sim import causalize, simulate

if TYPE_CHECKING:
    from modelica.ir.flat import FlatModel

LIB = """\
connector Pin
  Real v;
  flow Real i;
end Pin;
connector Plug
  parameter Integer m = 3;
  Pin pin[m];
end Plug;
model Resistor
  parameter Real R = 1;
  parameter Real T = 300;
  Pin p;
  Pin n;
  Real loss;
equation
  p.v - n.v = R * p.i;
  p.i + n.i = 0;
  loss = (p.v - n.v) * p.i;
end Resistor;
model Source
  parameter Real V = 1;
  Pin p;
equation
  p.v = V;
end Source;
model Ground
  Pin p;
equation
  p.v = 0;
end Ground;
"""


def _flat(body: str, name: str = "M") -> FlatModel:
    return flatten(parse(LIB + body), name)


def _binding(flat: FlatModel, name: str) -> ir.Expr | None:
    """What ``name`` is bound to: its binding, or the equation the binding became."""
    declared = next(v.binding for v in flat.variables if v.name == name)
    if declared is not None:
        return declared
    return next((e.rhs for e in flat.equations if e.lhs == ir.Ref((name,))), None)


def test_a_colon_on_a_pin_array_gives_each_element_its_own_pin() -> None:
    flat = _flat(
        "model M\n  parameter Integer m = 3;\n  Plug ac(m = m);\n"
        "  Real vAC[m] = ac.pin[:].v;\nend M;\n"
    )
    for k in (1, 2, 3):
        assert _binding(flat, f"vAC[{k}]") == ir.Ref(("ac", f"pin[{k}]", "v"))


def test_a_difference_of_two_pin_arrays_is_taken_pin_by_pin() -> None:
    flat = _flat(
        "model M\n  parameter Integer m = 2;\n  Plug a(m = m);\n  Plug b(m = m);\n"
        "  Real v[m] = a.pin[:].v - b.pin[:].v;\nend M;\n"
    )
    assert _binding(flat, "v[2]") == ir.Binary(
        "-", ir.Ref(("a", "pin[2]", "v")), ir.Ref(("b", "pin[2]", "v"))
    )


def test_a_range_on_a_pin_array_gives_the_pins_of_the_range() -> None:
    flat = _flat("model M\n  Plug ac;\n  Real v[2];\nequation\n  v = ac.pin[2:3].v;\nend M;\n")
    assert ir.Equal(ir.Ref(("v[1]",)), ir.Ref(("ac", "pin[2]", "v"))) in flat.equations
    assert ir.Equal(ir.Ref(("v[2]",)), ir.Ref(("ac", "pin[3]", "v"))) in flat.equations


def test_a_colon_on_a_name_that_is_not_an_array_names_the_name() -> None:
    with pytest.raises(FlattenError, match=r"the subscript of 'p' in 'r\.p\.v'.*':' needs"):
        _flat("model M\n  Resistor r;\n  Real v[1] = r.p[:].v;\nend M;\n")


def test_connecting_two_plugs_writes_no_equation_for_their_parameter() -> None:
    flat = _flat("model M\n  Plug a;\n  Plug b;\nequation\n  connect(a, b);\nend M;\n")
    assert not [e for e in flat.equations if "'m')" in repr(e)]
    assert ir.Equal(ir.Ref(("a", "pin[2]", "v")), ir.Ref(("b", "pin[2]", "v"))) in flat.equations


def test_an_unconnected_plug_has_zero_current_in_every_pin() -> None:
    flat = _flat("model M\n  Plug a(m = 2);\nend M;\n")
    for k in (1, 2):
        assert ir.Equal(ir.Ref(("a", f"pin[{k}]", "i")), ir.RealLiteral(0.0)) in flat.equations


def test_an_array_of_components_takes_one_element_of_an_array_parameter_each() -> None:
    flat = _flat(
        "model M\n  parameter Integer m = 2;\n  parameter Real R[m] = {10, 20};\n"
        "  Resistor resistor[m](final R = R);\nend M;\n"
    )
    assert _binding(flat, "resistor[1].R") == ir.Ref(("R[1]",))
    assert _binding(flat, "resistor[2].R") == ir.Ref(("R[2]",))


BASE = """\
model Phases
  parameter Integer m = 2;
end Phases;
model Heat
  parameter Integer mh = 1;
  parameter Real T[mh] = fill(293.15, mh);
end Heat;
"""


def test_an_extends_clause_that_fills_an_array_gives_each_element_a_number() -> None:
    flat = _flat(
        BASE + "model M\n  extends Phases;\n"
        "  extends Heat(final mh = m, final T = fill(280.0, m));\nend M;\n"
    )
    assert _binding(flat, "T[1]") == ir.RealLiteral(280.0)
    assert _binding(flat, "T[2]") == ir.RealLiteral(280.0)


def test_an_array_bound_to_an_array_declared_after_it_is_read_element_by_element() -> None:
    flat = _flat(
        BASE + "model M\n  extends Phases;\n  extends Heat(final mh = m, T = T_ref);\n"
        "  parameter Real T_ref[m] = {300, 310};\nend M;\n"
    )
    assert _binding(flat, "T[1]") == ir.Ref(("T_ref[1]",))
    assert _binding(flat, "T[2]") == ir.Ref(("T_ref[2]",))


def test_a_sum_over_a_member_of_an_array_of_components_adds_every_element() -> None:
    flat = _flat(
        "model Bank\n  parameter Integer m = 2;\n  Resistor resistor[m];\nend Bank;\n"
        "model M\n  Bank bank;\n  Real loss;\nequation\n"
        "  loss = sum(bank.resistor.loss);\nend M;\n"
    )
    total = ir.Binary(
        "+", ir.Ref(("bank", "resistor[1]", "loss")), ir.Ref(("bank", "resistor[2]", "loss"))
    )
    assert ir.Equal(ir.Ref(("loss",)), total) in flat.equations


THREE_PHASE = """\
model StarSource
  parameter Integer m = 3;
  parameter Real V[m] = {1, 2, 3};
  Plug plug(m = m);
  Source source[m](final V = V);
equation
  for k in 1:m loop
    connect(source[k].p, plug.pin[k]);
  end for;
end StarSource;
model StarLoad
  parameter Integer m = 3;
  parameter Real R[m] = fill(2, m);
  Plug plug(m = m);
  Resistor resistor[m](final R = R);
  Ground ground;
  Real v[m] = plug.pin[:].v;
  Real loss = sum(resistor.loss);
equation
  for k in 1:m loop
    connect(resistor[k].p, plug.pin[k]);
    connect(resistor[k].n, ground.p);
  end for;
end StarLoad;
model M
  StarSource supply;
  StarLoad load;
equation
  connect(supply.plug, load.plug);
end M;
"""


def test_three_phases_through_two_plugs_simulate_to_the_values_of_ohms_law() -> None:
    result = simulate(causalize(_flat(THREE_PHASE)), stop=1.0)
    assert [result[f"load.v[{k}]"][-1] for k in (1, 2, 3)] == pytest.approx([1.0, 2.0, 3.0])
    # Each phase dissipates V^2 / R: (1 + 4 + 9) / 2.
    assert result["load.loss"][-1] == pytest.approx(7.0)


def test_a_shape_that_reads_a_parameter_declared_below_it_waits_for_that_parameter() -> None:
    flat = _flat(
        "model Many\n  parameter Integer nin = 1;\n  Real u[nin];\nend Many;\n"
        "model M\n  extends Many(final nin = m);\n  parameter Integer m = 3;\n"
        "equation\n  u = fill(1.0, m);\nend M;\n"
    )
    assert [v.name for v in flat.variables if v.name.startswith("u[")] == ["u[1]", "u[2]", "u[3]"]


def test_a_shape_that_nothing_answers_names_the_array_and_its_line() -> None:
    with pytest.raises(
        FlattenError, match=r"the shape of 'u' must be known.*'n' at <modelica>:\d+"
    ):
        flatten(parse("model M\n  Real n;\n  Real u[n];\nend M;\n"), "M")


BOX = """\
model Box
  parameter String terminalConnection(start = "Y");
  Ground star if terminalConnection <> "D";
  Source delta if terminalConnection == "D";
end Box;
"""


def test_a_condition_that_compares_a_string_parameter_keeps_the_right_component() -> None:
    delta = {
        v.name
        for v in _flat(BOX + 'model M\n  Box box(terminalConnection = "D");\nend M;\n').variables
    }
    assert "box.delta.p.v" in delta
    assert "box.star.p.v" not in delta
    star = {v.name for v in _flat(BOX + "model M\n  Box box;\nend M;\n").variables}
    assert "box.star.p.v" in star
    assert "box.delta.p.v" not in star


def test_a_binding_that_reads_a_plug_declared_below_it_is_read_pin_by_pin() -> None:
    flat = _flat(
        "model M\n  parameter Integer m = 2;\n  Real v[m] = a.pin.v - b.pin.v;\n"
        "  Plug a(m = m);\n  Plug b(m = m);\nend M;\n"
    )
    for k in (1, 2):
        difference = ir.Binary(
            "-", ir.Ref(("a", f"pin[{k}]", "v")), ir.Ref(("b", f"pin[{k}]", "v"))
        )
        assert ir.Equal(ir.Ref((f"v[{k}]",)), difference) in flat.equations


def test_a_matrix_written_as_two_comprehensions_under_a_factor_has_scalar_elements() -> None:
    flat = _flat(
        "model Inner\n  constant Integer m = 3;\n"
        "  parameter Real T[2, m] = 2 / m * {{cos(k) for k in 1:m}, {sin(k) for k in 1:m}};\n"
        "end Inner;\nmodel M\n  Inner part;\nend M;\n"
    )
    factor = ir.Binary("/", ir.IntLiteral(2), ir.Ref(("part", "m")))
    assert _binding(flat, "part.T[2, 3]") == ir.Binary(
        "*", factor, ir.Call("sin", (ir.IntLiteral(3),))
    )


def test_a_minus_on_a_function_that_returns_an_array_is_taken_element_by_element() -> None:
    flat = _flat(
        "function ramp\n  input Integer m;\n  output Real y[m];\nalgorithm\n"
        "  y := {k / m for k in 1:m};\nend ramp;\n"
        "model Inner\n  parameter Integer m = 2;\n  parameter Real phase[m] = -ramp(m);\n"
        "end Inner;\nmodel M\n  Inner part;\nend M;\n"
    )
    assert _binding(flat, "part.phase[2]") == ir.Unary(
        "-", ir.Binary("/", ir.IntLiteral(2), ir.Ref(("part", "m")))
    )


PORTS = """\
model Ports
  parameter Boolean useCage(start = true);
  Ground cage if useCage;
end Ports;
model Machine
  Ports ports;
end Machine;
"""


def test_a_component_reads_a_parameter_that_the_extending_class_declares_below_it() -> None:
    body = (
        "model M\n  extends Machine(ports(final useCage = useCage));\n"
        "  parameter Boolean useCage = false;\nend M;\n"
    )
    assert "ports.cage.p.v" not in {v.name for v in _flat(PORTS + body).variables}
    kept = body.replace("useCage = false", "useCage = true")
    assert "ports.cage.p.v" in {v.name for v in _flat(PORTS + kept).variables}


def test_a_condition_that_nothing_answers_names_the_component_and_its_line() -> None:
    source = LIB + "model M\n  Real open;\n  Ground cage if open > 0;\nend M;\n"
    with pytest.raises(
        FlattenError, match=r"the condition on 'cage' must be known.*'open' at <modelica>:\d+:\d+"
    ):
        flatten(parse(source), "M")


PHASOR = """\
function orientation
  input Integer m;
  output Real y[m];
algorithm
  y := {(k - 1) * 2 / m for k in 1:m};
end orientation;
function toPhasor
  input Real x[:];
  output Real y[2];
  output Real y0;
protected
  Integer m = size(x, 1);
  Real phi[m] = orientation(m);
  Real T[2, m] = 2 / m * {+cos(+phi), +sin(+phi)};
algorithm
  y := T * x;
  y0 := 1 / m * sum(x);
end toPhasor;
model Sensor
  parameter Integer m = 3;
  Plug plug(m = m);
  Real v[2];
equation
  v = toPhasor(plug.pin.v);
end Sensor;
model M
  Sensor sensor;
equation
  sensor.plug.pin[1].v = 1;
  sensor.plug.pin[2].v = 2;
  sensor.plug.pin[3].v = 3;
end M;
"""


def test_a_function_whose_locals_are_sized_by_its_argument_is_read_at_the_call() -> None:
    result = simulate(causalize(_flat(PHASOR)), stop=1.0)
    angles = [0.0, 2 / 3, 4 / 3]
    real = 2 / 3 * sum(math.cos(a) * (k + 1) for k, a in enumerate(angles))
    imaginary = 2 / 3 * sum(math.sin(a) * (k + 1) for k, a in enumerate(angles))
    assert result["sensor.v[1]"][-1] == pytest.approx(real)
    assert result["sensor.v[2]"][-1] == pytest.approx(imaginary)


def test_an_extends_clause_decides_a_parameter_that_a_component_above_reads() -> None:
    body = (
        "model Middle\n  extends Machine(ports(final useCage = useCage));\n"
        "  parameter Boolean useCage = true;\nend Middle;\n"
        "model M\n  extends Middle(useCage = false);\nend M;\n"
    )
    assert "ports.cage.p.v" not in {v.name for v in _flat(PORTS + body).variables}


def test_a_component_reads_a_parameter_of_a_record_declared_below_it() -> None:
    body = (
        "record Data\n  parameter Boolean useCage = true;\nend Data;\n"
        "model M\n  Ports ports(useCage = data.useCage);\n  Data data(useCage = false);\nend M;\n"
    )
    assert "ports.cage.p.v" not in {v.name for v in _flat(PORTS + body).variables}
    kept = body.replace("data(useCage = false)", "data")
    assert "ports.cage.p.v" in {v.name for v in _flat(PORTS + kept).variables}


POWER = """\
function activePower
  input Real v[m];
  input Real i[m];
  output Real p;
protected
  constant Integer m = 3;
  Real v_[2];
  Real i_[2];
algorithm
  v_ := zeros(2);
  i_ := zeros(2);
  for k in 1:m loop
    v_ := v_ + 2 / m * {+cos(k - 1), +sin(k - 1)} * v[k];
    i_ := i_ + 2 / m * {+cos(k - 1), +sin(k - 1)} * i[k];
  end for;
  p := m / 2 * (+v_[1] * i_[1] + v_[2] * i_[2]);
end activePower;
model M
  Real v[3] = {1, 2, 3};
  Real i[3] = {3, 2, 1};
  Real p = activePower(v, i);
end M;
"""


def test_a_function_that_adds_to_an_array_in_a_loop_gives_its_elements() -> None:
    result = simulate(causalize(flatten(parse(POWER), "M")), stop=1.0)
    v, i = [1.0, 2.0, 3.0], [3.0, 2.0, 1.0]
    phasor = [
        [2 / 3 * sum(f(k) * x[k] for k in range(3)) for f in (math.cos, math.sin)] for x in (v, i)
    ]
    expected = 1.5 * (phasor[0][0] * phasor[1][0] + phasor[0][1] * phasor[1][1])
    assert result["p"][-1] == pytest.approx(expected)


def test_a_modification_that_sums_over_components_declared_below_it_adds_every_element() -> None:
    flat = _flat(
        "record Balance\n  Real loss;\nend Balance;\n"
        "model M\n  Balance balance(loss = sum(resistor.loss));\n  Resistor resistor[2];\nend M;\n"
    )
    total = ir.Binary("+", ir.Ref(("resistor[1]", "loss")), ir.Ref(("resistor[2]", "loss")))
    assert ir.Equal(ir.Ref(("balance", "loss")), total) in flat.equations


def test_connecting_two_connectors_skips_a_part_that_its_condition_removed() -> None:
    flat = _flat(
        "connector Port\n  parameter Boolean useCage = true;\n  Pin stator;\n"
        "  Pin cage if useCage;\nend Port;\n"
        "model M\n  Port a(useCage = false);\n  Port b(useCage = false);\n"
        "equation\n  connect(a, b);\nend M;\n"
    )
    assert not [e for e in flat.equations if "cage" in repr(e)]
    assert ir.Equal(ir.Ref(("a", "stator", "v")), ir.Ref(("b", "stator", "v"))) in flat.equations


def test_an_extends_clause_that_binds_to_a_component_declared_below_is_read_as_an_equation() -> (
    None
):
    flat = _flat(
        "model Gap\n  Real i[2];\nequation\n  i = {time, 2 * time};\nend Gap;\n"
        "model Base\n  Real idq[2];\nend Base;\n"
        "model M\n  extends Base(final idq = gap.i);\n  Gap gap;\nend M;\n"
    )
    for k in (1, 2):
        assert ir.Equal(ir.Ref((f"idq[{k}]",)), ir.Ref(("gap", f"i[{k}]"))) in flat.equations
