"""CPU time of one simulated second of ``tests/data/VocalTract180.mo`` on the engine (MO-6).

Run it on one core: ``taskset -c 2 uv run python scripts/bench_events.py``.
"""

from __future__ import annotations

import datetime
import platform
import subprocess
import time
from pathlib import Path

from modelica.lang import parse
from modelica.sim import causalize, flatten, simulate

_ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    """Print one line for each output grid: time, machine, date and commit."""
    source = (_ROOT / "tests" / "data" / "VocalTract180.mo").read_text()
    system = causalize(flatten([parse(source)], "VocalTract"))
    sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607 - git from PATH
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    for points in (8001, 44101):
        started = time.process_time()
        result = simulate(system, stop=1.0, points=points, backend="engine")
        spent = time.process_time() - started
        print(
            f"{points} points: {spent:.1f} s CPU, {len(result.events)} events, "
            f"{platform.processor() or platform.machine()} {platform.node()}, "
            f"{datetime.datetime.now(tz=datetime.UTC).date()}, {sha}"
        )


if __name__ == "__main__":
    main()
