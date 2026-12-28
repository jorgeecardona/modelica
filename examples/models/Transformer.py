"""The Python twin of ``Transformer.mo``."""

import sys
from pathlib import Path

# The examples are not an installed package, so point Python at the library next door.
sys.path.append(str(Path(__file__).resolve().parent.parent / "library"))

import Electrical
import Magnetic
import Thermal

from modelica.build import Model, connect, mod, place, to_modelica


class Transformer(Model):
    """A loaded 10:1 transformer whose copper and core losses warm it"""

    source = Electrical.SineVoltage(
        V=325, f=50, annotation=place([(-300, -10), (-280, 10)], rotation=270)
    )
    primary_copper = Electrical.HeatingResistor(
        R_ref=5, alpha=0.0039, T_ref=293.15, annotation=place([(-210, 60), (-190, 80)])
    )
    primary = Magnetic.Winding(N=500, annotation=place([(-110, -10), (-90, 10)]))
    secondary = Magnetic.Winding(N=50, annotation=place([(90, -10), (110, 10)], rotation=180))
    core = Magnetic.LossyCore(
        R=50000,
        Ke=25,
        Phi=mod(start=-0.00207, fixed=True),
        annotation=place([(20, -100), (40, -80)], rotation=180),
    )
    secondary_copper = Electrical.HeatingResistor(
        R_ref=0.05, alpha=0.0039, T_ref=293.15, annotation=place([(190, 60), (210, 80)])
    )
    load = Electrical.Resistor(R=5, annotation=place([(280, -10), (300, 10)], rotation=270))
    ground = Electrical.Ground(annotation=place([(-230, -110), (-210, -90)]))
    secondary_ground = Electrical.Ground(annotation=place([(210, -110), (230, -90)]))
    magnetic_ground = Magnetic.Ground(annotation=place([(-10, -190), (10, -170)]))
    iron = Thermal.HeatCapacitor(
        C=500, T=mod(start=293.15, fixed=True), annotation=place([(-10, 150), (10, 170)])
    )
    to_ambient = Thermal.ThermalConductor(G=1, annotation=place([(110, 150), (130, 170)]))
    ambient = Thermal.FixedTemperature(T=293.15, annotation=place([(230, 150), (250, 170)]))

    def equations(self):
        yield connect(self.source.p, self.primary_copper.p)
        yield connect(self.primary_copper.n, self.primary.p)
        yield connect(self.primary.n, self.source.n)
        yield connect(self.source.n, self.ground.p)
        yield connect(self.secondary.p, self.secondary_copper.p)
        yield connect(self.secondary_copper.n, self.load.p)
        yield connect(self.load.n, self.secondary.n)
        yield connect(self.secondary.n, self.secondary_ground.p)
        yield connect(self.primary.port_n, self.secondary.port_p)
        yield connect(self.secondary.port_n, self.core.port_p)
        yield connect(self.core.port_n, self.primary.port_p)
        yield connect(self.primary.port_p, self.magnetic_ground.port)
        yield connect(self.primary_copper.heat_port, self.iron.port)
        yield connect(self.secondary_copper.heat_port, self.iron.port)
        yield connect(self.core.heat_port, self.iron.port)
        yield connect(self.iron.port, self.to_ambient.port_a)
        yield connect(self.to_ambient.port_b, self.ambient.port)


if __name__ == "__main__":
    print(to_modelica(Transformer), end="")
