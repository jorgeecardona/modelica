"""The Python twin of ``Electrical.mo``.

Same package, written with :mod:`modelica.build` instead of Modelica syntax. Import it and
the module *is* the package -- ``Electrical.Resistor(R=100)`` reads exactly like the
Modelica it stands for.
"""

import sys
from pathlib import Path

# `HeatingResistor` dissipates into a thermal port and `SignalVoltage` is driven by a signal, so
# the electrical domain reaches into the thermal and the block domains that sit beside it.
sys.path.append(str(Path(__file__).resolve().parent))

import Blocks
import Thermal

from modelica.build import (
    Connector,
    Model,
    Real,
    alias,
    connect,
    cos,
    der,
    flow,
    icon,
    if_,
    mod,
    package,
    parameter,
    place,
    replaceable,
    shape,
    sin,
    time,
    to_modelica,
)

PIN = [(-94.0, 4.0), (-86.0, -4.0)]
SOLID = "FillPattern.Solid"
NAME = [(-100.0, 62.0), (100.0, 40.0)]
PIN_LEFT = place([(-94.0, -4.0), (-86.0, 4.0)])
PIN_RIGHT = place([(86.0, -4.0), (94.0, 4.0)])
PIN_TOP = place([(-4.0, 86.0), (4.0, 94.0)])


Voltage = alias("Voltage", Real, unit="V")
Current = alias("Current", Real, unit="A")
Resistance = alias("Resistance", Real, unit="Ohm")
Capacitance = alias("Capacitance", Real, unit="F")
Inductance = alias("Inductance", Real, unit="H")


class Pin(Connector):
    """Electrical pin: voltage is shared, current sums to zero"""

    v = Voltage("Potential at the pin")
    i = flow(Current("Current flowing into the pin"))


class OnePort(Model, partial=True):
    """A component with two pins carrying the same current"""

    p = Pin("Positive pin", annotation=PIN_LEFT)
    n = Pin("Negative pin", annotation=PIN_RIGHT)
    v = Voltage("Voltage drop from p to n")
    i = Current("Current flowing from p to n")

    def equations(self):
        yield self.v == self.p.v - self.n.v
        yield self.i == self.p.i
        yield self.p.i + self.n.i == 0


class Resistor(OnePort):
    """Ohm's law: v = R*i"""

    R = parameter(Resistance, 1, doc="Resistance")

    ICON = icon(
        shape("Line", points=[(-90, 0), (-60, 0)]),
        shape("Rectangle", extent=[(-60, 20), (60, -20)]),
        shape("Line", points=[(60, 0), (90, 0)]),
        shape("Text", extent=NAME, textString="%name"),
    )

    def equations(self):
        yield self.v == self.R * self.i


class HeatingResistor(OnePort):
    """A resistor whose resistance rises with its port temperature, losing v*i as heat"""

    R_ref = parameter(Resistance, 1, doc="Resistance at the reference temperature")
    alpha = parameter(Real, 0, unit="1/K", doc="Temperature coefficient of resistance")
    T_ref = parameter(Real, 293.15, unit="K", doc="Reference temperature")
    R_actual = Resistance("Resistance at the port temperature")
    heat_port = Thermal.HeatPort("Where the ohmic loss goes")

    ICON = icon(
        shape("Line", points=[(-90, 0), (-60, 0)]),
        shape("Rectangle", extent=[(-60, 20), (60, -20)]),
        shape("Line", points=[(60, 0), (90, 0)]),
        shape("Line", points=[(0, -20), (0, -58)]),
        shape("Text", extent=NAME, textString="%name"),
    )

    def equations(self):
        yield self.R_actual == self.R_ref * (1 + self.alpha * (self.heat_port.T - self.T_ref))
        yield self.v == self.R_actual * self.i
        yield self.heat_port.Q_flow == -self.v * self.i


class Capacitor(OnePort):
    """i = C*der(v) -- introduces one state, v"""

    C = parameter(Capacitance, 1, doc="Capacitance")

    ICON = icon(
        shape("Line", points=[(-90, 0), (-12, 0)]),
        shape("Line", points=[(12, 0), (90, 0)]),
        shape("Line", points=[(-12, 34), (-12, -34)]),
        shape("Line", points=[(12, 34), (12, -34)]),
        shape("Text", extent=NAME, textString="%name"),
    )

    def equations(self):
        yield self.i == self.C * der(self.v)


class Inductor(OnePort):
    """v = L*der(i) -- introduces one state, i"""

    L = parameter(Inductance, 1, doc="Inductance")

    ICON = icon(
        shape("Line", points=[(-90, 0), (-60, 0)]),
        shape("Line", points=[(-60, 0), (-60, 14), (-45, 22), (-30, 14), (-30, 0)]),
        shape("Line", points=[(-30, 0), (-30, 14), (-15, 22), (0, 14), (0, 0)]),
        shape("Line", points=[(0, 0), (0, 14), (15, 22), (30, 14), (30, 0)]),
        shape("Line", points=[(30, 0), (30, 14), (45, 22), (60, 14), (60, 0)]),
        shape("Line", points=[(60, 0), (90, 0)]),
        shape("Text", extent=NAME, textString="%name"),
    )

    def equations(self):
        yield self.v == self.L * der(self.i)


class ConstantVoltage(OnePort):
    """Ideal source holding a fixed voltage"""

    V = parameter(Voltage, 1, doc="Source voltage")

    ICON = icon(
        shape("Line", points=[(-90, 0), (90, 0)]),
        shape("Ellipse", extent=[(-30, 30), (30, -30)]),
        shape("Text", extent=[(-24, 22), (-8, 6)], textString="+"),
        shape("Text", extent=NAME, textString="%name"),
    )

    def equations(self):
        yield self.v == self.V


class SineVoltage(OnePort):
    """A sinusoidal source: v = V*sin(2*pi*f*time)"""

    V = parameter(Voltage, 1, doc="Amplitude")
    f = parameter(Real, 50, unit="Hz", doc="Frequency")

    ICON = icon(
        shape("Line", points=[(-90, 0), (90, 0)]),
        shape("Ellipse", extent=[(-30, 30), (30, -30)]),
        shape("Text", extent=NAME, textString="%name"),
    )

    def equations(self):
        yield self.v == self.V * sin(6.283185307179586 * self.f * time)


class SignalVoltage(OnePort):
    """A voltage source driven by a signal: the actuator a controller moves the circuit through"""

    v_signal = Blocks.InPort("Commanded voltage")

    def equations(self):
        yield self.v == self.v_signal.signal


class HBridge(Model):
    """An ideal H-bridge switched at frequency f: v_ac is +v_dc or -v_dc, with no loss; on at t = 0 for |d| < 0.5"""

    p = Pin("DC positive", annotation=place([(-94, 36), (-86, 44)]))
    n = Pin("DC negative", annotation=place([(-94, -44), (-86, -36)]))
    a = Pin("AC terminal a", annotation=place([(86, 36), (94, 44)]))
    b = Pin("AC terminal b", annotation=place([(86, -44), (94, -36)]))
    f = parameter(Real, 1000, unit="Hz", doc="Switching frequency")
    d = parameter(Real, 0, doc="Phase lag, as a fraction of half a period")
    s = Real("Switch state: 1 or -1")
    v_dc = Voltage("DC voltage, from p to n")
    v_ac = Voltage("AC voltage, from a to b")

    ICON = icon(
        shape("Rectangle", extent=[(-86, 60), (86, -60)]),
        shape("Text", extent=[(-60, 20), (60, -20)], textString="H"),
        shape("Text", extent=[(-100.0, 82.0), (100.0, 62.0)], textString="%name"),
    )

    def equations(self):
        phase = 6.283185307179586 * self.f * time - 3.141592653589793 * self.d
        yield self.s == if_(cos(phase) >= 0, 1, -1)
        yield self.v_dc == self.p.v - self.n.v
        yield self.v_ac == self.a.v - self.b.v
        yield self.v_ac == self.s * self.v_dc
        yield self.p.i == -self.s * self.a.i
        yield self.p.i + self.n.i == 0
        yield self.a.i + self.b.i == 0


class Ground(Model):
    """Reference potential; every circuit needs exactly one"""

    p = Pin(annotation=PIN_TOP)

    ICON = icon(
        shape("Line", points=[(0, 90), (0, 20)]),
        shape("Line", points=[(-46, 20), (46, 20)]),
        shape("Line", points=[(-28, 2), (28, 2)]),
        shape("Line", points=[(-11, -16), (11, -16)]),
        shape("Text", extent=[(-100, -30), (100, -52)], textString="%name"),
    )

    def equations(self):
        yield self.p.v == 0


class Probe(Model):
    """A 1 V source charging a capacitor through one swappable element"""

    element = replaceable(Resistor(R=100, doc="The component under test"), constrainedby=OnePort)
    source = ConstantVoltage(V=1)
    c = Capacitor(C=0.01, v=mod(start=0, fixed=True))
    ground = Ground()

    def equations(self):
        yield connect(self.source.p, self.element.p)
        yield connect(self.element.n, self.c.p)
        yield connect(self.c.n, self.source.n)
        yield connect(self.source.n, self.ground.p)


PACKAGE = package(
    "Electrical", __name__, "Minimal analog electrical components, after Modelica.Electrical.Analog"
)

if __name__ == "__main__":
    print(to_modelica(PACKAGE), end="")
