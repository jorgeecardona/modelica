"""Fixtures shared by the tests."""

from __future__ import annotations

import shutil
from typing import Literal, cast

import pytest

from modelica.sim import engine


@pytest.fixture(params=["python", "engine"])
def backend(request: pytest.FixtureRequest) -> Literal["python", "engine"]:
    """Each backend of `modelica.sim.simulate` in turn: SciPy, then the engine.

    The engine case is skipped where no engine is installed and no ``rustc`` can build one.
    """
    if request.param == "engine" and engine.installed() is None and shutil.which("rustc") is None:
        pytest.skip("no engine in this install and no rustc to build one")
    return cast("Literal['python', 'engine']", request.param)
