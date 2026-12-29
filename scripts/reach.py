"""How far each Modelica Standard Library example gets through what a user calls: `run`.

Each example is loaded with `modelica.lang.library.closure` (only the files its names
reach), then flattened, causalized and simulated on the default backend. One row per
example records the last stage reached, the first refusal, the load time and the backend
that ran it. The table at the end groups refusals by construct (`coverage.normalise`), most
examples blocked first, which is the order to fix them in.

    uv run python scripts/reach.py              # every example, 4 worker processes
    uv run python scripts/reach.py --limit 20   # a quick sample
    uv run python scripts/reach.py --workers 1  # on a box short of memory
    uv run python scripts/reach.py --electrical --output reach-electrical.json

``--electrical`` measures only Analog, Machines and PowerConverters of
``Modelica.Electrical`` (145 examples). It also prints how many of the examples that do not
simulate have a message with a source position (``file.mo:line:column``).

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
    backend: str = ""


def _first_line(error: BaseException) -> str:
    text = str(error).strip() or type(error).__name__
    return text.splitlines()[0]


def measure(qualified: str, stop: float, tolerance: float) -> Row:
    """Take one example as far as it goes; never raises."""
    from modelica.ir.causalize import causalize  # noqa: PLC0415 - imported in the worker
    from modelica.lang import parse  # noqa: PLC0415
    from modelica.lang.library import closure  # noqa: PLC0415
    from modelica.sim import flatten, simulate  # noqa: PLC0415

    row = Row(qualified)
    model = f"model ReachProbe\n  extends {qualified};\nend ReachProbe;\n"
    roots = [CACHE / "Modelica", CACHE / "ModelicaServices"]
    try:
        started = time.perf_counter()
        with deadline(FLATTEN_TIMEOUT):
            library = closure(roots, [model])
        row.load_seconds = round(time.perf_counter() - started, 2)
        row.stage = "load"
        with deadline(FLATTEN_TIMEOUT):
            flat = flatten([library, parse(model)], "ReachProbe")
        row.stage = "flatten"
        with deadline(FLATTEN_TIMEOUT):
            system = causalize(flat)
        row.stage = "causalize"
        with deadline(SIMULATE_TIMEOUT):
            result = simulate(system, stop=stop, tolerance=tolerance)
        row.stage = "simulate"
        row.backend = getattr(result, "backend", "")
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
    stopped = [r for r in rows if r.error]
    located = sum(1 for r in stopped if POSITION.search(r.error))
    print(f"  {len(stopped)} do not simulate; {located} of them name a source position")
    blockers = Counter(normalise(r.error.split("; read because")[0]) for r in stopped)
    print("blockers, most examples first:")
    for reason, count in blockers.most_common(15):
        print(f"  {count:4d}  {reason[:110]}")


if __name__ == "__main__":
    main()
