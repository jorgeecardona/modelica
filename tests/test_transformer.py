"""The transformer example: the voltage ratio and the energy balance."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.solve import simulate

_EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
_FILES = [
    _EXAMPLES / "library" / f"{name}.mo" for name in ("Electrical", "Thermal", "Magnetic", "Blocks")
] + [_EXAMPLES / "models" / "Transformer.mo"]


def test_the_transformer_keeps_its_ratio_and_its_energy() -> None:
    """Input energy = load + stored in the core + stored as heat + lost to ambient."""
    system = causalize(flatten([parse(f.read_text()) for f in _FILES], "Transformer"))
    times = np.linspace(0.0, 1.0, 20001)
    run = simulate(system, stop=1.0, tolerance=1e-10, times=times)

    def at(name: str) -> np.ndarray:
        return np.interp(times, run.time, run[name])

    np.testing.assert_allclose(at("secondary.v"), at("primary.v") / 10, rtol=0, atol=1e-6)

    # An ideal 10:1 ratio behind the two winding resistances, referred to the secondary.
    expected = 325 / 10 * 5 / (5 + 0.05 + 5 / 10**2)
    np.testing.assert_allclose(np.abs(at("load.v")[-400:]).max(), expected, rtol=0.01)

    def energy(power: np.ndarray) -> float:
        return float(np.sum((power[1:] + power[:-1]) / 2 * np.diff(times)))

    source = energy(-at("source.v") * at("source.i"))
    load = energy(at("load.v") * at("load.i"))
    flux = at("core.Phi")
    stored = 50000 * (flux[-1] ** 2 - flux[0] ** 2) / 2
    heat = 500 * (at("iron.T")[-1] - at("iron.T")[0])
    ambient = energy(1 * (at("iron.T") - 293.15))
    assert heat > 1.0  # the losses warm the iron
    np.testing.assert_allclose(source, load + stored + heat + ambient, rtol=1e-5)
