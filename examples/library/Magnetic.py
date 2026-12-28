"""The Python twin of ``Magnetic.mo``."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))

import Electrical
import Thermal

from modelica.build import Connector, Model, Real, der, flow, package, parameter, place, to_modelica


class MagneticPort(Connector):
    """Magnetic port: potential is shared, flux sums to zero"""

    Vm = Real("Magnetic potential", unit="A")
    Phi = flow(Real("Flux flowing into the port", unit="Wb"))


class Ground(Model):
    """Magnetic reference potential; every magnetic circuit needs exactly one"""

    port = MagneticPort(annotation=place([(-4, 86), (4, 94)]))

    def equations(self):
        yield self.port.Vm == 0


class Winding(Model):
    """An ideal coil of N turns: v = N*der(Phi) and Vm = -N*i"""

    p = Electrical.Pin(annotation=place([(-94, 36), (-86, 44)]))
    n = Electrical.Pin(annotation=place([(-94, -44), (-86, -36)]))
    port_p = MagneticPort(annotation=place([(86, 36), (94, 44)]))
    port_n = MagneticPort(annotation=place([(86, -44), (94, -36)]))
    N = parameter(Real, 1, doc="Number of turns")
    v = Real("Voltage from p to n", unit="V")
    i = Real("Current from p to n", unit="A")
    Phi = Real("Flux through the coil", unit="Wb")

    def equations(self):
        yield self.v == self.p.v - self.n.v
        yield self.i == self.p.i
        yield self.p.i + self.n.i == 0
        yield self.Phi == self.port_p.Phi
        yield self.port_p.Phi + self.port_n.Phi == 0
        yield self.v == self.N * der(self.Phi)
        yield self.port_p.Vm - self.port_n.Vm == -self.N * self.i


class LossyCore(Model):
    """A linear core with eddy current loss: Vm = R*Phi + Ke*der(Phi)"""

    port_p = MagneticPort(annotation=place([(-94, -4), (-86, 4)]))
    port_n = MagneticPort(annotation=place([(86, -4), (94, 4)]))
    heat_port = Thermal.HeatPort("Where the core loss goes")
    R = parameter(Real, 1, unit="A/Wb", doc="Reluctance")
    Ke = parameter(Real, 0, unit="A.s/Wb", doc="Eddy current loss coefficient")
    Phi = Real("Flux through the core", unit="Wb", start=0, fixed=True)

    def equations(self):
        yield self.Phi == self.port_p.Phi
        yield self.port_p.Phi + self.port_n.Phi == 0
        yield self.port_p.Vm - self.port_n.Vm == self.R * self.Phi + self.Ke * der(self.Phi)
        yield self.heat_port.Q_flow == -self.Ke * der(self.Phi) ** 2


PACKAGE = package("Magnetic", __name__, "Lumped magnetic circuits: magnetomotive force and flux")

if __name__ == "__main__":
    print(to_modelica(PACKAGE), end="")
