"""How far each Modelica Standard Library example gets through what a user calls: `run`.

Each example is loaded with `modelica.lang.library.closure` (only the files its names
reach), then flattened, causalized and simulated on the backend ``--backend`` names. One row per
example records the last stage reached, the first refusal, the load time and the backend
that ran it. The table at the end groups refusals by construct (`coverage.normalise`), most
examples blocked first, which is the order to fix them in.

    uv run python scripts/reach.py              # every example, 4 worker processes
    uv run python scripts/reach.py --limit 20   # a quick sample
    uv run python scripts/reach.py --workers 1  # on a box short of memory
    uv run python scripts/reach.py --electrical --output reach-electrical.json

``--electrical`` measures only Analog, Machines and PowerConverters of
``Modelica.Electrical`` (145 examples). ``--backend engine`` measures on the engine: in a
checkout the default, ``auto``, is SciPy, because the engine is in the platform wheel.

The summary counts the examples that do not simulate, and how many of their messages have a
source position (``file.mo:line:column``). An example that reaches a time limit of the
measurement (60 s to load, flatten or causalize, 120 s to simulate) is listed apart, with
the seconds the stage ran: it is slow, not refused.

The MSL is the cached 4.1.0 tree that ``scripts/coverage.py`` downloads. Output:
``reach.json`` beside this script's repository root, or the file ``--output`` names.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from coverage import (
    CACHE,
    FLATTEN_TIMEOUT,
    SIMULATE_TIMEOUT,
    StageTimeoutError,
    deadline,
    enumerate_examples,
    normalise,
)

REPO = Path(__file__).resolve().parent.parent
OUTPUT = REPO / "reach.json"
WORKERS = 4
#: The three packages of need MO-4.
ELECTRICAL = tuple(
    f"Modelica.Electrical.{package}." for package in ("Analog", "Machines", "PowerConverters")
)
#: A source position in a message: ``Lines.mo:22:3``.
POSITION = re.compile(r"\.mo:\d+:\d+")


@dataclass
class Row:
    """One example's outcome."""

    example: str
    stage: str = ""
    """The last stage that succeeded: "load", "flatten", "causalize" or "simulate"."""
    error: str = ""
    load_seconds: float = 0.0
    simulate_seconds: float = 0.0
    """How long the simulate stage ran, also when it failed or reached the time limit."""
    backend: str = ""
    """The ``--backend`` the example was measured with."""
    over_limit: float = 0.0
    """Seconds the stage ran when it reached the time limit of the measurement, else 0."""


def _first_line(error: BaseException) -> str:
    text = str(error).strip() or type(error).__name__
    return text.splitlines()[0]


def measure(qualified: str, stop: float, tolerance: float, backend: str = "auto") -> Row:
    """Take one example as far as it goes; never raises."""
    from modelica.ir.causalize import causalize  # noqa: PLC0415 - imported in the worker
    from modelica.lang import parse  # noqa: PLC0415
    from modelica.lang.library import closure  # noqa: PLC0415
    from modelica.sim import flatten, simulate  # noqa: PLC0415

    row = Row(qualified, backend=backend)
    model = f"model ReachProbe\n  extends {qualified};\nend ReachProbe;\n"
    roots = [CACHE / "Modelica", CACHE / "ModelicaServices"]
    stage, limit, started = "load", FLATTEN_TIMEOUT, time.perf_counter()
    try:
        with deadline(limit):
            library = closure(roots, [model])
        row.load_seconds = round(time.perf_counter() - started, 2)
        row.stage = "load"
        stage, started = "flatten", time.perf_counter()
        with deadline(limit):
            flat = flatten([library, parse(model)], "ReachProbe")
        row.stage = "flatten"
        stage, started = "causalize", time.perf_counter()
        with deadline(limit):
            system = causalize(flat)
        row.stage = "causalize"
        stage, limit, started = "simulate", SIMULATE_TIMEOUT, time.perf_counter()
        try:
            with deadline(limit):
                simulate(
                    system,
                    stop=stop,
                    tolerance=tolerance,
                    backend=backend,  # pyright: ignore[reportArgumentType] - checked by argparse
                )
        finally:
            row.simulate_seconds = round(time.perf_counter() - started, 2)
        row.stage = "simulate"
    except StageTimeoutError:
        # The engine does not return to Python inside a run, so the alarm is seen when the
        # run ends: the measured time can be more than the limit.
        row.over_limit = round(time.perf_counter() - started, 2)
        row.error = f"the {stage} stage took more than the {limit} s limit of this measurement"
    except BaseException as error:  # noqa: BLE001 - every refusal is a row, not a crash
        row.error = _first_line(error)
    return row


def main() -> None:
    """Measure, write the rows, print the stage counts and the blockers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="measure only the first N examples")
    parser.add_argument("--workers", type=int, default=WORKERS, help="worker processes")
    parser.add_argument(
        "--electrical",
        action="store_true",
        help="only Analog, Machines and PowerConverters of Modelica.Electrical",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "python", "engine"),
        default="auto",
        help="auto is the engine in an installed wheel and SciPy in a checkout",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT, help="where the rows are written")
    args = parser.parse_args()
    examples = [
        example
        for example in enumerate_examples(CACHE)
        if not args.electrical or example.qualified.startswith(ELECTRICAL)
    ][: args.limit]
    if not examples:
        sys.exit(
            f"no examples under {CACHE}: run scripts/coverage.py first, it downloads the library"
        )
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(
            pool.map(
                measure,
                [e.qualified for e in examples],
                [e.stop for e in examples],
                [e.tolerance for e in examples],
                [args.backend] * len(examples),
            )
        )
    args.output.write_text(json.dumps([asdict(r) for r in rows], indent=1))
    stages = Counter(r.stage or "none" for r in rows)
    print(f"{len(rows)} examples")
    for stage in ("none", "load", "flatten", "causalize", "simulate"):
        print(f"  last stage {stage:10s} {stages.get(stage, 0)}")
    loads = sorted(r.load_seconds for r in rows if r.stage)
    if loads:
        print(f"  median load {loads[len(loads) // 2]:.2f} s")
    print(f"  backends {dict(Counter(r.backend for r in rows if r.backend))}")
    slow = [r for r in rows if r.over_limit]
    stopped = [r for r in rows if r.error and not r.over_limit]
    located = sum(1 for r in stopped if POSITION.search(r.error))
    print(f"  {len(stopped)} do not simulate; {located} of them name a source position")
    for r in stopped:
        if not POSITION.search(r.error):
            print(f"    no position: {r.example}: {r.error[:160]}")
    print(f"  {len(slow)} reach a time limit of the measurement")
    for r in slow:
        print(f"    {r.example}: {r.error} (stopped after {r.over_limit} s)")
    blockers = Counter(normalise(r.error.split("; read because")[0]) for r in stopped)
    print("blockers, most examples first:")
    for reason, count in blockers.most_common(15):
        print(f"  {count:4d}  {reason[:110]}")


if __name__ == "__main__":
    main()
