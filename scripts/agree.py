"""How many simulating Modelica Standard Library examples agree with the reference results.

The reference results are the CSV files the Modelica Association publishes for its own
regression test: https://github.com/modelica/MAP-LIB_ReferenceResults, branch ``v4.1.0``,
pinned here to one commit. Each example has one CSV with the signals to compare, written by
Dymola with DASSL.

    uv run python scripts/reach.py     # first: writes reach.json, the examples that simulate
    uv run python scripts/agree.py     # then: compares each of them, writes agree.json

One example agrees when, for every reference signal, every sample of this toolchain's
trajectory is inside a tube around the reference: `TIME_TOLERANCE` of the time span to each
side and `VALUE_TOLERANCE` of the signal's range above and below. `deviation` has the exact
rule.

An example that does not agree is "reference sampled too rarely" when every reference sample is
inside the same tube around this toolchain's trajectory (`at_reference`): the two differ only
between two reference samples, where the reference is a straight line. It is counted apart
from "agrees" and from "differs", and `agree.json` has the evidence in ``detail``.

The reference repository has no licence file, so the files are not committed. They are
downloaded on demand into ``.cache/msl-reference/`` and only read as numbers.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

sys.path.insert(0, str(Path(__file__).resolve().parent))

from coverage import CACHE, FLATTEN_TIMEOUT, SIMULATE_TIMEOUT, deadline, enumerate_examples

REPO = Path(__file__).resolve().parent.parent
REACH = REPO / "reach.json"
OUTPUT = REPO / "agree.json"
WORKERS = 4

#: The head of branch ``v4.1.0`` of the reference repository, the same version as the library.
REFERENCE_COMMIT = "dac67829004dd99d00778c995a00363df6088de1"
REFERENCE_URL = (
    f"https://raw.githubusercontent.com/modelica/MAP-LIB_ReferenceResults/{REFERENCE_COMMIT}"
)
REFERENCE_CACHE = REPO / ".cache" / "msl-reference" / REFERENCE_COMMIT
#: A reference file larger than this is refused. The largest one a simulating example needs
#: is a few megabytes.
MAX_BYTES = 64 << 20
DOWNLOAD_TIMEOUT = 60

#: Half the width of the tube in time, as a fraction of the reference time span.
TIME_TOLERANCE = 0.002
#: Half the height of the tube, as a fraction of the reference signal's range.
VALUE_TOLERANCE = 0.002
#: A signal whose range is below this fraction of its largest magnitude counts as constant.
CONSTANT = 1e-6

Series = NDArray[np.float64]


def scale(reference: Series) -> float:
    """What a deviation of one signal is divided by.

    The range of the reference signal. For a constant signal the range is zero, so its
    magnitude is used, and 1.0 when the signal is zero everywhere.
    """
    magnitude = float(np.max(np.abs(reference)))
    spread = float(np.max(reference) - np.min(reference))
    if spread > CONSTANT * magnitude:
        return spread
    return magnitude or 1.0


def deviation(
    reference_time: Series,
    reference: Series,
    time: Series,
    values: Series,
    *,
    time_tolerance: float = TIME_TOLERANCE,
) -> float:
    """The largest distance from one of our samples to the reference signal, over `scale`.

    For our sample at time ``t`` the reference is read on the window ``[t - w, t + w]``,
    where ``w`` is ``time_tolerance`` times the reference time span. The distance is zero
    when our value lies between the smallest and the largest reference value on the window,
    and the gap to the nearer of the two otherwise. The window lets an event happen slightly
    earlier or later without counting the jump as an error.

    Our samples are the solver's own steps, so no value of ours is interpolated. The
    reference is interpolated linearly at the two ends of the window only.
    ``reference_time`` must not decrease. Two rows at one instant (both sides of an event)
    are both read.
    """
    window = time_tolerance * float(reference_time[-1] - reference_time[0])
    left, right = time - window, time + window
    first = np.searchsorted(reference_time, left, side="left")
    last = np.searchsorted(reference_time, right, side="right")
    at_left = np.interp(left, reference_time, reference)
    at_right = np.interp(right, reference_time, reference)
    low, high = np.minimum(at_left, at_right), np.maximum(at_left, at_right)
    worst = 0.0
    for i, ours in enumerate(values):
        inside = reference[first[i] : last[i]]
        lowest, highest = float(low[i]), float(high[i])
        if inside.size:
            lowest = min(lowest, float(inside.min()))
            highest = max(highest, float(inside.max()))
        worst = max(worst, lowest - float(ours), float(ours) - highest)
    return max(worst, 0.0) / scale(reference)


def at_reference(reference_time: Series, reference: Series, time: Series, values: Series) -> float:
    """The largest distance from one reference sample to our trajectory, over `scale`.

    `deviation` with the two trajectories exchanged: each reference sample is read against
    our steps on the same time window, with a straight line between two steps of ours. The
    distance is divided by the range of the reference signal, as in `deviation`.
    """
    ours = deviation(time, values, reference_time, reference)
    return ours * scale(values) / scale(reference)


def between(reference_time: Series, reference: Series, time: Series, values: Series) -> str:
    """Where our sample that is farthest from the reference lies between two reference samples."""
    window = TIME_TOLERANCE * float(reference_time[-1] - reference_time[0])
    worst, at = 0.0, 0
    for k in range(len(time)):
        distance = deviation(reference_time, reference, time[k : k + 1], values[k : k + 1])
        if distance > worst:
            worst, at = distance, k
    instant = float(time[at])
    after = int(np.searchsorted(reference_time, instant, side="right"))
    left = float(reference_time[max(after - 1, 0)])
    right = float(reference_time[min(after, len(reference_time) - 1)])
    turns = int(np.count_nonzero(np.diff(np.sign(np.diff(values))) != 0))
    return (
        f"our step at t = {instant:.6g} is {worst:.3g} of the range from the reference, between"
        f" the reference samples at {left:.6g} and {right:.6g} (the window is {window:.3g});"
        f" the reference has {len(reference_time)} samples and our signal turns {turns} times"
    )


def read_reference(path: Path) -> dict[str, Series]:
    """The columns of one reference CSV by name. The first column is the time.

    Every cell is parsed as a number; a file with anything else raises ``ValueError``.
    """
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = csv.reader(handle)
        names = [name.strip() for name in next(rows)]
        table = np.array([[float(cell) for cell in row] for row in rows if row])
    if table.ndim != 2 or table.shape[1] != len(names):  # noqa: PLR2004 - rows by columns
        raise ValueError(f"{path.name}: the rows do not match the {len(names)} column names")
    return {name: table[:, column] for column, name in enumerate(names)}


def fetch(qualified: str) -> Path | None:
    """The cached reference CSV of one example; None when the repository has none."""
    parts = qualified.split(".")
    relative = "/".join([*parts, f"{parts[-1]}.csv"])
    target = REFERENCE_CACHE / relative
    if target.exists():
        return target
    try:
        with urllib.request.urlopen(  # noqa: S310 - a fixed https URL
            f"{REFERENCE_URL}/{relative}", timeout=DOWNLOAD_TIMEOUT
        ) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:  # noqa: PLR2004 - not found
            return None
        raise
    if len(body) > MAX_BYTES:
        raise ValueError(f"{relative} is larger than {MAX_BYTES} bytes")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return target


@dataclass
class Row:
    """One example's comparison."""

    example: str
    verdict: str = ""
    """"agrees", "differs", "reference sampled too rarely", "signal missing", "no reference"
    or "does not simulate"."""
    signals: int = 0
    worst_signal: str = ""
    worst: float = 0.0
    """The largest `deviation` over the signals; it agrees when at most `VALUE_TOLERANCE`."""
    at_reference: float = 0.0
    """The largest `at_reference` over the signals, for an example that does not agree."""
    detail: str = ""


def compare(qualified: str, tolerance: float, backend: str = "auto") -> Row:
    """Simulate one example over the reference time span and compare it; never raises."""
    from modelica.ir.causalize import causalize  # noqa: PLC0415 - imported in the worker
    from modelica.lang import parse  # noqa: PLC0415
    from modelica.lang.library import closure  # noqa: PLC0415
    from modelica.sim import flatten, simulate  # noqa: PLC0415

    row = Row(qualified)
    try:
        path = fetch(qualified)
        if path is None:
            row.verdict = "no reference"
            return row
        columns = read_reference(path)
    except (OSError, ValueError, StopIteration) as error:
        row.verdict, row.detail = "no reference", str(error).splitlines()[0]
        return row
    time_name = next(iter(columns))
    reference_time = columns.pop(time_name)
    row.signals = len(columns)
    model = f"model AgreeProbe\n  extends {qualified};\nend AgreeProbe;\n"
    try:
        with deadline(FLATTEN_TIMEOUT):
            library = closure([CACHE / "Modelica", CACHE / "ModelicaServices"], [model])
            system = causalize(flatten([library, parse(model)], "AgreeProbe"))
        with deadline(SIMULATE_TIMEOUT):
            result = simulate(
                system,
                start=float(reference_time[0]),
                stop=float(reference_time[-1]),
                tolerance=tolerance,
                backend=backend,  # pyright: ignore[reportArgumentType] - checked by argparse
            )
    except BaseException as error:  # noqa: BLE001 - every refusal is a row, not a crash
        row.verdict = "does not simulate"
        row.detail = (str(error).strip() or type(error).__name__).splitlines()[0]
        return row
    missing = [name for name in columns if name not in result]
    if missing:
        row.verdict = "signal missing"
        row.detail = ", ".join(missing[:5])
        return row
    judge(row, reference_time, columns, result.time, {name: result[name] for name in columns})
    return row


def judge(
    row: Row,
    reference_time: Series,
    columns: dict[str, Series],
    time: Series,
    values: dict[str, Series],
) -> None:
    """Fill the verdict of ``row`` from the reference signals and our trajectory of each."""
    for name, reference in columns.items():
        distance = deviation(reference_time, reference, time, values[name])
        if distance >= row.worst:
            row.worst, row.worst_signal = distance, name
    if row.worst <= VALUE_TOLERANCE:
        row.verdict = "agrees"
        return
    row.at_reference = max(
        at_reference(reference_time, reference, time, values[name])
        for name, reference in columns.items()
    )
    if row.at_reference > VALUE_TOLERANCE:
        row.verdict = "differs"
        return
    row.verdict = "reference sampled too rarely"
    worst = row.worst_signal
    row.detail = f"{worst}: " + between(reference_time, columns[worst], time, values[worst])


def main() -> None:
    """Compare the examples that ``reach.json`` says simulate, write ``agree.json``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="compare only the first N examples")
    parser.add_argument("--workers", type=int, default=WORKERS, help="worker processes")
    parser.add_argument(
        "--backend",
        choices=("auto", "python", "engine"),
        default="auto",
        help="who integrates; in a checkout 'auto' is SciPy, and 'engine' builds engine/src",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT, help="where the rows are written")
    args = parser.parse_args()
    if not REACH.exists():
        sys.exit(f"no {REACH.name}: run scripts/reach.py first, it lists the simulating examples")
    simulating = {r["example"] for r in json.loads(REACH.read_text()) if r["stage"] == "simulate"}
    examples = [e for e in enumerate_examples(CACHE) if e.qualified in simulating][: args.limit]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(
            pool.map(
                compare,
                [e.qualified for e in examples],
                [e.tolerance for e in examples],
                [args.backend] * len(examples),
            )
        )
    args.output.write_text(json.dumps([asdict(r) for r in rows], indent=1))
    verdicts = Counter(r.verdict for r in rows)
    compared = verdicts["agrees"] + verdicts["differs"] + verdicts["reference sampled too rarely"]
    print(f"{len(rows)} simulating examples, {compared} compared")
    print(
        f"  agrees {verdicts['agrees']} of {compared}: every signal within "
        f"{VALUE_TOLERANCE:g} of its range, in a time window of {TIME_TOLERANCE:g} of the span"
    )
    for verdict in (
        "differs",
        "reference sampled too rarely",
        "signal missing",
        "no reference",
        "does not simulate",
    ):
        print(f"  {verdict:28s} {verdicts[verdict]}")
    for row in sorted(rows, key=lambda r: -r.worst):
        if row.verdict in {"differs", "reference sampled too rarely"}:
            print(f"  {row.worst:10.3g}  {row.verdict}: {row.example}  {row.worst_signal}")
            print(f"              at the reference instants {row.at_reference:.3g}. {row.detail}")


if __name__ == "__main__":
    main()
