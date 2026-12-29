"""The dual active bridge example: the power set by the phase shift and the energy balance."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Literal

import numpy as np
import pytest

from modelica.lang import parse
from modelica.sim import causalize, flatten
from modelica.sim.solve import simulate

if TYPE_CHECKING:
    import numpy.typing as npt

_EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
_FILES = [
    _EXAMPLES / "library" / f"{name}.mo" for name in ("Electrical", "Thermal", "Magnetic", "Blocks")
] + [_EXAMPLES / "models" / "DualActiveBridge.mo"]


@pytest.mark.parametrize("d", [0.25, 0.5])
def test_the_power_follows_the_phase_shift_and_the_losses_heat_the_transformer(
    d: float, backend: Literal["python", "engine"]
) -> None:
    """Power is within 1 % of ``V1*V2*d*(1-d)/(2*f*L)``, and input = output + stored + heat.

    The run is 100 switching periods. The power is the mean over the last 50.
    """
    shifted = f"model Shifted extends DualActiveBridge(d = {d}); end Shifted;"
    system = causalize(
        flatten([*(parse(f.read_text()) for f in _FILES), parse(shifted)], "Shifted")
    )
    period = 1e-5
    run = simulate(
        system,
        stop=100 * period,
        tolerance=1e-9,
        times=np.linspace(0, 100 * period, 10001),
        backend=backend,
    )

    def energy(power: npt.NDArray[np.float64], since: float = 0.0) -> float:
        keep = run.time >= since - 1e-12
        t, p = run.time[keep], power[keep]
        return float(np.sum((p[1:] + p[:-1]) / 2 * np.diff(t)))

    source = -run["source.v"] * run["source.i"]
    sink = run["sink.v"] * run["sink.i"]
    ideal = 400 * 400 * d * (1 - d) / (2 * 1e5 * 2e-5)
    for power in (source, sink):
        np.testing.assert_allclose(energy(power, 50 * period) / (50 * period), ideal, rtol=0.01)

    current, flux, temperature = run["leakage.i"], run["core.Phi"], run["transformer.T"]
    stored = 2e-5 * (current[-1] ** 2 - current[0] ** 2) / 2
    stored += 128000 * (flux[-1] ** 2 - flux[0] ** 2) / 2
    heat = 200 * (temperature[-1] - temperature[0]) + energy(2 * (temperature - 293.15))
    assert heat > 0.03  # J: the losses warm the transformer
    np.testing.assert_allclose(energy(source), energy(sink) + stored + heat, rtol=1e-5)
