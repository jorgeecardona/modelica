"""The Python twin of ``DualActiveBridge.mo``."""

import sys
from pathlib import Path

# The examples are not an installed package, so point Python at the library next door.
sys.path.append(str(Path(__file__).resolve().parent.parent / "library"))

import Electrical
import Magnetic
import Thermal

from modelica.build import Model, Real, connect, minimum, mod, parameter, place, ref, to_modelica


class DualActiveBridge(Model):
    """A dual active bridge: two H-bridges, a 100 kHz transformer with leakage and losses, phase-shift control"""

    V1 = parameter(Real, 400, unit="V", doc="Primary DC voltage")
    V2 = parameter(Real, 400, unit="V", doc="Secondary DC voltage")
    f = parameter(Real, 100000, unit="Hz", doc="Switching frequency")
    L = parameter(Real, 2e-5, unit="H", doc="Leakage inductance")
    N = parameter(Real, 16, doc="Turns of each winding")
    d = parameter(Real, 0.25, doc="Phase shift of the secondary bridge divided by pi")
    source = Electrical.ConstantVoltage(
        V=ref("V1"), annotation=place([(-310, -10), (-290, 10)], rotation=270)
    )
    bridge1 = Electrical.HBridge(f=ref("f"), annotation=place([(-210, -10), (-190, 10)]))
    leakage = Electrical.Inductor(
        L=ref("L"),
        i=mod(
            start=ref("V2") * minimum(ref("d"), 1 - ref("d")) / (2 * ref("f") * ref("L")),
            fixed=True,
        ),
        annotation=place([(-190, 90), (-170, 110)]),
    )
    primary_copper = Electrical.HeatingResistor(
        R_ref=0.02, alpha=0.0039, T_ref=293.15, annotation=place([(-130, 90), (-110, 110)])
    )
    primary = Magnetic.Winding(N=ref("N"), annotation=place([(-80, -10), (-60, 10)]))
    secondary = Magnetic.Winding(N=ref("N"), annotation=place([(60, -10), (80, 10)], rotation=180))
    core = Magnetic.LossyCore(
        R=128000,
        Ke=0.048,
        Phi=mod(
            start=-ref("V2") * minimum(ref("d"), 1 - ref("d")) / (2 * ref("f") * ref("N")),
            fixed=True,
        ),
        annotation=place([(20, -100), (40, -80)], rotation=180),
    )
    secondary_copper = Electrical.HeatingResistor(
        R_ref=0.02, alpha=0.0039, T_ref=293.15, annotation=place([(110, 90), (130, 110)])
    )
    bridge2 = Electrical.HBridge(f=ref("f"), d=ref("d"), annotation=place([(210, -10), (190, 10)]))
    sink = Electrical.ConstantVoltage(
        V=ref("V2"), annotation=place([(290, -10), (310, 10)], rotation=270)
    )
    ground1 = Electrical.Ground(annotation=place([(-260, -130), (-240, -110)]))
    ac_ground1 = Electrical.Ground(annotation=place([(-145, -130), (-125, -110)]))
    ac_ground2 = Electrical.Ground(annotation=place([(125, -130), (145, -110)]))
    ground2 = Electrical.Ground(annotation=place([(240, -130), (260, -110)]))
    magnetic_ground = Magnetic.Ground(annotation=place([(-40, -190), (-20, -170)]))
    transformer = Thermal.HeatCapacitor(
        C=200, T=mod(start=293.15, fixed=True), annotation=place([(-10, 170), (10, 190)])
    )
    to_ambient = Thermal.ThermalConductor(G=2, annotation=place([(90, 170), (110, 190)]))
    ambient = Thermal.FixedTemperature(T=293.15, annotation=place([(200, 170), (220, 190)]))

    def equations(self):
        yield connect(self.source.p, self.bridge1.p)
        yield connect(self.source.n, self.bridge1.n)
        yield connect(self.source.n, self.ground1.p)
        yield connect(self.bridge1.a, self.leakage.p)
        yield connect(self.leakage.n, self.primary_copper.p)
        yield connect(self.primary_copper.n, self.primary.p)
        yield connect(self.primary.n, self.bridge1.b)
        yield connect(self.bridge1.b, self.ac_ground1.p)
        yield connect(self.secondary.p, self.secondary_copper.p)
        yield connect(self.secondary_copper.n, self.bridge2.a)
        yield connect(self.secondary.n, self.bridge2.b)
        yield connect(self.bridge2.b, self.ac_ground2.p)
        yield connect(self.bridge2.p, self.sink.p)
        yield connect(self.bridge2.n, self.sink.n)
        yield connect(self.sink.n, self.ground2.p)
        yield connect(self.primary.port_n, self.secondary.port_p)
        yield connect(self.secondary.port_n, self.core.port_p)
        yield connect(self.core.port_n, self.primary.port_p)
        yield connect(self.primary.port_p, self.magnetic_ground.port)
        yield connect(self.primary_copper.heat_port, self.transformer.port)
        yield connect(self.secondary_copper.heat_port, self.transformer.port)
        yield connect(self.core.heat_port, self.transformer.port)
        yield connect(self.transformer.port, self.to_ambient.port_a)
        yield connect(self.to_ambient.port_b, self.ambient.port)


if __name__ == "__main__":
    print(to_modelica(DualActiveBridge), end="")
