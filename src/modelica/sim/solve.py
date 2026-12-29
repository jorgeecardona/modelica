"""Integrating a causalized model, events and all.

The loop here is short because everything hard happened upstream: causalization already
decided what the states are and in what order to compute the rest, and the emitter already
turned that into straight-line arithmetic. What is left is to hand the derivative function
to SciPy, stop when a ``when``-condition crosses zero, apply the discontinuity, and start
again from the other side.

Restarting is not an optimisation, it is the only correct thing to do. An integrator
carries an implicit assumption that the function it is integrating is smooth over the step
it is taking; a bouncing ball violates that assumption exactly once per bounce, and a
solver that is not told about it will either smear the discontinuity over a step or cut the
step size to nothing trying to resolve it.

SciPy is behind the ``sim`` extra, so this module is not imported by :mod:`modelica.sim`
until someone actually calls :func:`simulate`.
"""

from __future__ import annotations

import math
import warnings
from collections import Counter
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast

import numpy as np
import scipy.integrate  # pyright: ignore[reportMissingTypeStubs]
from scipy.integrate import (  # pyright: ignore[reportMissingTypeStubs]
    solve_ivp,  # pyright: ignore[reportUnknownVariableType]
)

from modelica import ir
from modelica.ir.evaluate import EvaluationError, evaluate
from modelica.sim.diagnose import declared, iterated_at_start, start_failure, unsolved
from modelica.sim.emit import HELD, EmitError
from modelica.sim.kernel import Kernel, build
from modelica.sim.result import Event, Result, Stats

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from collections.abc import Set as AbstractSet

    from numpy.typing import NDArray

    from modelica.ir.system import Block, System
    from modelica.sim.emit import Code, Trigger

__all__ = ["EngineFallbackWarning", "SimulationError", "simulate"]

_IMPLICIT = frozenset({"Radau", "BDF", "LSODA"})
"""The methods that solve with a Jacobian, and so are the ones worth handing an exact one."""

_CHATTER = 100
"""Consecutive zero-length segments before we call it a Zeno point and give up."""

_STANDSTILL = 1e-4
"""How far `_CHATTER` consecutive events must carry the run, relative to where it is.

A *span*, not a segment length, and that is the whole of the fix in `13-08-2026`. The test
used to ask whether each segment on its own was shorter than ``1e-12 * max(1, |t|)``, and no
segment of a chattering run ever is: a relay with no hysteresis advances by `_REARM` per
event, because the nudge that keeps a fired crossing off zero is what decides where the next
root lands. `_REARM` is ``1e-9``, a thousand times the old threshold, so every segment read as
progress and the counter reset on every one of them. Measured on the relay in
`tests/test_chattering.py`: 24,273 events, 45 seconds, ``t`` reached 1.00004854 of a
5-second horizon, and the counter never got past 0 of 100.

Asking about the span instead needs no knowledge of the indicator's slope, which is what an
absolute floor tied to `_REARM` would have needed -- the nudge is a distance in *indicator*
units and becomes a distance in time only after dividing by ``d indicator / dt``, which is
the model's business and not this loop's.

``1e-4`` is chosen with both sides measured, over the corpus and over the relay, in exactly
the units the test computes:

    tightest 100-event span, corpus     7.9e-1   (Pendulum; Thermostat 9.9e-1)
    the relay                           2.0e-7

Six and a half orders of magnitude of daylight, and ``1e-4`` sits near the middle of it on a
log scale: 500x clear of the relay, 7,900x clear of the tightest real model. No corpus model
has more than 33 events in its entire run, so none of them comes close to needing 100 inside
any window at all.
"""

_ITERATIONS = 100
"""Events allowed to act at one instant before the iteration is called non-convergent."""

_NODES: Final = (0.1550510257216822, 0.6449489742783178)
"""Where `_Run._follow` solves the blocks inside an accepted step, as fractions of the step.

The two inner collocation points of Radau IIA of order 5, the default method. The end of the
step is the third.
"""

_CLEAR = 1e-6
"""How far from zero an indicator is read as a decision, at an instant where it already acted."""

_AGAIN = 2
"""How many more times a relation acts at one instant, after the first (`_Run._stale`)."""

_REARM = 1e-9
"""How far a crossing that just fired is held off zero while the run leaves it behind.

A segment restarts exactly on the root the previous one located, so the fired indicator
reads as zero give or take noise -- and SciPy, asked for crossings in either direction,
is entitled to report that noise as a fresh event at the same instant, forever. A ball's
``when`` moves the state off the root by reinitialising it and a mode switch carries its
own hysteresis margin, but a relation crossed in passing -- beans rising through boiling,
a gas schedule reaching its cut -- leaves nothing behind to step over. So the crossing
that fired is nudged to the side its latch says it is on, for the segment that follows,
and the nudge is money: it moves the *next* root of that relation by ``_REARM`` over the
indicator's slope, which is orders below the tolerance any spec asserts an event time to.
"""


class SimulationError(Exception):
    """The integration did not reach the end, and why."""


def check_start(name: str, states: Sequence[str], y: NDArray[np.float64], t: float) -> None:
    """Refuse a start where a state is not a finite number.

    The initial equations and the model equations are solved at the start time. A block
    that is singular there leaves NaN or infinity in a state, and no step can start from it.

    Raises:
        SimulationError: Names the states that are not finite, five at most.
    """
    bad = [
        state for state, value in zip(states, y.tolist(), strict=True) if not math.isfinite(value)
    ]
    if bad:
        listed = ", ".join(bad[:5]) + (f" and {len(bad) - 5} more" if len(bad) > 5 else "")  # noqa: PLR2004
        message = (
            f"{name}: the equations cannot be solved at the start, t = {t:g}: a block of"
            f" equations is singular there, and these states have no finite value: {listed}"
        )
        raise SimulationError(message)


class EngineFallbackWarning(RuntimeWarning):
    """``backend="auto"`` ran on SciPy because the installed engine cannot run this model."""


def warn_fallback(name: str, error: Exception) -> None:
    """Warn that ``name`` runs on SciPy, slower, because the engine refused it with ``error``."""
    message = f"{name}: the engine cannot run this model ({error}); running on SciPy instead"
    warnings.warn(message, EngineFallbackWarning, stacklevel=4)


class _Solution(Protocol):
    """What :func:`scipy.integrate.solve_ivp` hands back, spelled out.

    SciPy returns an untyped bunch, so without this every array that comes out of it is
    unknown to the type checker and every NumPy call downstream of it goes unchecked.
    Naming the attributes we actually read is cheaper than an ignore on each of them, and
    it states what this module depends on: if a SciPy release changes any of it, the
    failure lands here rather than somewhere in the middle of the loop.
    """

    success: bool
    message: str
    status: int
    t: NDArray[np.float64]
    """The steps the integrator took, ends included."""

    y: NDArray[np.float64]
    """The state at each of them, one row per state."""

    njev: int
    """How many times the Jacobian was evaluated."""

    t_events: list[NDArray[np.float64]] | None
    """The crossings, or `None` when ``events=`` was not passed at all.

    `None` rather than an empty list, which is a SciPy detail worth writing down here rather
    than rediscovering: a model with nothing to watch comes back with no list to read. This
    module always passes events, so it never sees the `None`; `modelica.sim.sensitivity`
    integrates event-free models through the same protocol and does.
    """

    y_events: list[NDArray[np.float64]] | None

    def sol(self, t: NDArray[np.float64], /) -> NDArray[np.float64]:
        """The dense interpolant, evaluated wherever we ask."""
        ...


def simulate(  # noqa: PLR0913 - a solver has knobs
    model: System | Code | Kernel,
    *,
    stop: float,
    start: float = 0.0,
    tolerance: float = 1e-6,
    absolute: float | None = None,
    times: Sequence[float] | NDArray[np.float64] | None = None,
    points: int | None = None,
    method: str = "Radau",
    parameters: NDArray[np.float64] | None = None,
    backend: Literal["auto", "python", "engine"] = "auto",
) -> Result:
    """Integrate ``model`` from ``start`` to ``stop`` and return every variable it has.

    ``tolerance`` is the relative tolerance; ``absolute`` defaults to it. ``times`` asks
    for output at exactly those instants, ``points`` for a uniform grid of that many; with
    neither, the solver's own steps are what comes back.

    Requested times are added to the solver's steps rather than replacing them, and are
    filled in from the integrator's own interpolant, so asking for a point costs nothing
    in accuracy and asking for a coarse grid still shows every bounce.

    ``method`` names the integrator. ``"Radau"`` runs on the engine when ``backend`` allows
    it; every other name (``"BDF"``, ``"LSODA"``, ``"RK45"``) goes straight to SciPy. The
    default is ``Radau`` because a model that came
    out of a Modelica flattener is stiff more often than not -- Robertson and van der Pol
    are both in the example set -- and an implicit method that is merely slower on an easy
    problem beats an explicit one that fails on a hard one.

    ``parameters`` runs the model at values other than the ones it declares. Build the vector
    with `modelica.sim.sweep.vector`, which recomputes everything downstream of a change --
    writing into the array by hand leaves a derived parameter holding a value from the old
    one. The initial conditions are computed *from* it, so a start value written in terms of
    a parameter follows the override, which is what makes this usable for a sweep.

    ``backend`` picks who integrates. ``"auto"`` (the default) uses the precompiled engine
    (`modelica.sim.engine`, inside a platform wheel) when it is installed and can run the call,
    else SciPy. ``"python"`` is always SciPy on the emitted Python. ``"engine"`` raises when the
    engine cannot run the call. The engine runs a `System` with ``method="Radau"``. Both return the same rows: with a grid, the grid instants plus the start, the
    stop and both sides of each event; with no grid, every accepted step instead.
    """
    if backend != "python":
        ran = _on_engine(
            model,
            backend=backend,
            stop=stop,
            start=start,
            tolerance=tolerance,
            absolute=absolute,
            times=times,
            points=points,
            method=method,
            parameters=parameters,
        )
        if ran is not None:
            _check_asserts(ran, getattr(model, "asserts", ()))
            return ran
    # `observed_jacobian=False`: this kernel is internal to the run and nothing here calls
    # `d(observed)/dy`. It is the largest function the emitter writes -- 17 % of the module on
    # a 1000-cell bar -- so a caller who only wants a trajectory should not pay to emit it, to
    # compile it, or to hold it. A caller who *does* want it builds the kernel itself.
    kernel = model if isinstance(model, Kernel) else build(model, observed_jacobian=False)
    grid = _grid(start, stop, times, points)
    try:
        p, y, w = kernel.start(start, parameters)
    except (np.linalg.LinAlgError, ArithmeticError) as error:
        # A block of the model, or of the initial equations, with no unique solution.
        message = (
            f"{kernel.name}: the equations cannot be solved at the start, t = {start:g}:"
            f" a block of equations has no unique solution there.{_at_start(model, start)}"
        )
        raise SimulationError(message) from error
    code = kernel.code
    began = dict(zip(code.observed, map(float, w[: len(code.observed)]), strict=True))
    try:
        check_start(kernel.name, code.states, y, start)
        if unsolved(code.start_blocks, began, start):
            message = f"{kernel.name}: the equations cannot be solved at the start, t = {start:g}"
            raise SimulationError(message)  # noqa: TRY301 - the detail is added below
    except SimulationError as error:
        detail = _at_start(model, start, began, code.start_blocks)
        raise SimulationError(f"{error}.{detail}") from None
    plan = _Run(kernel, p, w, tolerance, absolute if absolute is not None else tolerance, method)
    plan.max_step = (stop - start) / 100.0
    if grid is not None and len(grid) > 1:
        plan.max_step = min(plan.max_step, float(np.min(np.diff(grid))))
    try:
        result = plan.run(start, stop, y, grid)
    except np.linalg.LinAlgError as error:
        message = _no_unique_solution(kernel.name)
        raise SimulationError(message) from error
    # A `System` carries the model's asserts; a pre-built `Code`/`Kernel` does not expose them,
    # so `getattr` leaves those callers unchecked rather than reaching for a field they lack.
    _check_asserts(result, getattr(model, "asserts", ()))
    return result


def _no_unique_solution(name: str, t: float | None = None) -> str:
    """The message for a linear solve of the model that fails during a SciPy run."""
    when = "at a time of the run" if t is None else f"at t = {t:.12g}"
    return (
        f"{name}: the run stopped: a block of equations has no unique solution {when}."
        " The SciPy backend does not report which block; backend='engine' names its equations"
    )


def _at_start(
    model: System | Code | Kernel,
    t: float,
    began: Mapping[str, float] | None = None,
    blocks: Sequence[Block] | None = None,
) -> str:
    """The block that is wrong at the start, as a sentence, or nothing.

    ``began`` are the variables after the start is solved, with the ``blocks`` of the
    initial equations. A solve that raised has no values: the declared values (each
    parameter, each ``start``) then show a block whose coefficients are 0 or not finite,
    and when none is, the largest block that is solved by iteration is named.
    """
    from modelica.ir.system import System as SystemType  # noqa: PLC0415 - runtime check

    if not isinstance(model, SystemType):
        return ""
    if began is not None:
        return start_failure(model, began, t, solved=True, blocks=blocks)
    return start_failure(model, declared(model), t, solved=False) or iterated_at_start(model)


def _on_engine(  # noqa: PLR0913 - the knobs of `simulate`
    model: System | Code | Kernel,
    *,
    backend: str,
    stop: float,
    start: float,
    tolerance: float,
    absolute: float | None,
    times: Sequence[float] | NDArray[np.float64] | None,
    points: int | None,
    method: str,
    parameters: NDArray[np.float64] | None,
) -> Result | None:
    """The run on the engine, or ``None`` when ``"auto"`` should fall back to SciPy."""
    from modelica.ir.system import System as SystemType  # noqa: PLC0415 - runtime check
    from modelica.sim import engine  # noqa: PLC0415 - the engine is optional

    supported = isinstance(model, SystemType) and method == "Radau"
    if backend == "auto" and (not supported or engine.installed() is None):
        return None
    if not supported:
        message = "backend='engine' runs a System with method='Radau'"
        raise SimulationError(message)
    assert isinstance(model, SystemType)  # noqa: S101 - narrowed by `supported`
    try:
        return engine.result(
            model,
            stop=stop,
            times=times,
            points=points,
            tolerance=tolerance,
            absolute=absolute,
            parameters=parameters,
            start=start,
        )
    except EmitError as error:
        if backend == "engine":
            raise
        warn_fallback(model.name, error)
        return None


def _check_asserts(result: Result, asserts: tuple[ir.Assert, ...]) -> None:
    """Evaluate each carried assert along the reported trajectory.

    An error-level assert (the default) that goes false stops the run at the first instant it
    does, with its message; a warning-level one is reported once and the run goes on. The
    condition is read from what the run reports at each output point -- states, parameters and
    derivatives are all there -- so an assert that names only those is checked, and one that
    names something the run does not expose is skipped rather than guessed at. The check sees
    the output grid, not every internal step, so a violation that opens and closes between two
    reported points can slip through; that is the honest limit of a post-hoc check.
    """
    if not asserts or result.values.size == 0:
        return
    names = result.names
    warned: set[int] = set()
    skip: set[int] = set()
    for column in range(len(result.time)):
        env: dict[str, float] | None = None
        for index, check in enumerate(asserts):
            if index in skip or index in warned:
                continue
            if env is None:
                env = {name: float(result.values[row, column]) for row, name in enumerate(names)}
                env["time"] = float(result.time[column])
            try:
                holds = evaluate(check.condition, env)
            except EvaluationError:
                skip.add(index)  # names a variable the run does not report; cannot be checked
                continue
            if holds:
                continue
            text = (
                f"{result.name}: assertion failed at t = {env['time']:.6g}: "
                f"{_assert_message(check.message, env)}"
            )
            if _is_warning(check.level):
                warnings.warn(text, stacklevel=2)
                warned.add(index)
            else:
                raise SimulationError(text)


def _assert_message(message: ir.Expr, env: dict[str, float]) -> str:
    """The assert's message. A string literal is the common case; anything else is evaluated."""
    if isinstance(message, ir.StringLiteral):
        return message.value
    try:
        return str(evaluate(message, env))
    except EvaluationError:
        return "assertion failed"


def _is_warning(level: ir.Expr | None) -> bool:
    """``AssertionLevel.warning`` downgrades the assert to a warning; the default is an error."""
    return isinstance(level, ir.Ref) and bool(level.parts) and level.parts[-1] == "warning"


_SPARSE_STATES: Final = 16
"""States below which the Jacobian is handed over dense, whatever its pattern says.

Measured on a heat bar swept in ``n``, and on the corpus. Sparse first wins at 25 states
(2.16x) and reaches 88x at 400; at every corpus size -- 1 to 10 states -- the two are within
noise of each other, 0.98x to 1.04x. So 16 is above every model here and below where the win
starts, and nothing in the corpus changes behaviour because of it.
"""

_SPARSE_FILL: Final = 0.25
"""Fill fraction above which a dense factorisation is the better one anyway.

A CSR of a nearly full matrix is index arrays and SuperLU wrapped around the same
factorisation. Not measured at large ``n`` -- no dense large model exists here -- so this is
a guard against a shape nobody has, chosen rather than found.
"""


def _on_zero(t: float, rate: float) -> float:
    """How far from zero the rounding of ``t`` can leave an indicator that is ``rate * time``."""
    return 32.0 * np.finfo(float).eps * abs(t) * abs(rate)


def _grid(
    start: float,
    stop: float,
    times: Sequence[float] | NDArray[np.float64] | None,
    points: int | None,
) -> NDArray[np.float64] | None:
    if times is not None and points is not None:
        message = "give `times` or `points`, not both"
        raise ValueError(message)
    if points is not None:
        return np.linspace(start, stop, points)
    if times is None:
        return None
    grid = np.sort(np.asarray(times, dtype=float))
    return grid[(grid >= start) & (grid <= stop)]


class _Run:
    """One integration, segment by segment, with the bookkeeping the loop needs."""

    def __init__(  # noqa: PLR0913, PLR0917 - state carried between segments
        self,
        kernel: Kernel,
        p: NDArray[np.float64],
        w: NDArray[np.float64],
        relative: float,
        absolute: float,
        method: str,
    ) -> None:
        self.kernel = kernel
        self.max_step = np.inf
        """The longest step taken while a crossing is watched: the output spacing, at most 1/100 of the run.

        SciPy tests an indicator's sign only at step ends. A stiff mode lets Radau take a
        step longer than an interval where a relation is true, so the crossing in and the
        crossing out are both skipped (the ideal diode's ``s < 0``).
        """
        self.p = p
        self.w = w
        pattern = kernel.code.sparsity
        self.indices = np.array([j for row in pattern for j in row], dtype=np.int32)
        self.indptr = np.cumsum([0, *(len(row) for row in pattern)], dtype=np.int32)
        # Sparse only where sparse wins. A dense factorisation beats a sparse one on a small
        # matrix by a wide margin -- the sparse path allocates index arrays, builds a CSR and
        # calls SuperLU, and for a 2x2 all of that is overhead around four multiplies. Both
        # numbers were measured on the corpus and on a heat bar swept in `n`.
        self.sparse = (
            kernel.states >= _SPARSE_STATES
            and len(self.indices) <= _SPARSE_FILL * kernel.states * kernel.states
        )
        self.relative = relative
        self.absolute = absolute
        self.method = method
        self.rearm: dict[int, float] = {}
        self.rearm_at = -np.inf
        """The instant `rearm` was set at; a settle at another instant starts it afresh."""
        self.guesses = np.array(kernel.code.guesses, dtype=np.intp)
        self.anchor = w[self.guesses].copy()
        """The Newton guesses (`Code.guesses`) as the last accepted step left them.

        A block with several solutions (a Schmitt trigger) returns the one nearest its guess.
        A trial step that is rejected, a Jacobian and a root search all solve the blocks away
        from the trajectory, and the guess they leave must not decide the solution of the
        next step. So each of them starts from this copy, and only an accepted step moves it.
        """
        self.last = -np.inf
        """The instant of the last derivative SciPy asked for.

        The stages of one trial step are asked for in order of time, so a stage starts from
        the guess of the stage before it. A call that goes back in time starts a new trial,
        from `anchor`.
        """
        self.trail: list[tuple[float, NDArray[np.float64]]] = [(-np.inf, self.anchor)]
        """The instant and the `anchor` of the start of the segment and of each accepted step."""
        self.solver: Any = self._anchored() if self.guesses.size else method
        self.timed: dict[int, float] = {}
        """The next instant of each time event with a `Trigger.rate`, as `_next_time` found it."""
        self.steps = 0
        self.jacobians = 0
        self.triggers = [self._trigger(k) for k in range(kernel.events)]

    # -- the functions SciPy calls ------------------------------------------------------

    def _anchored(self) -> Any:  # noqa: ANN401 - a SciPy solver class
        """The SciPy solver class of `method`, telling `_accept` about every accepted step."""
        run = self
        base: Any = getattr(scipy.integrate, self.method)

        class Anchored(base):
            def _step_impl(self) -> tuple[bool, str | None]:
                before = self.t
                outcome = cast("tuple[bool, str | None]", super()._step_impl())  # pyright: ignore[reportUnknownMemberType]
                if outcome[0]:
                    # Radau sets ``t_old`` itself. For the other methods SciPy sets it after
                    # this call, and the interpolant of the step reads it.
                    self.t_old = before
                    run._follow(self)
                return outcome

        return Anchored

    def _follow(self, solver: Any) -> None:  # noqa: ANN401 - a SciPy solver
        """Move `anchor` along the step ``solver`` just accepted.

        The blocks are solved at `_NODES` inside the step, in order, each from the guess of
        the one before. When the solution the anchor is on ends inside the step, the anchor
        moves to the other one there, and stays on it when the step ends back in the range
        where both exist. Solving at the end of the step only would return the old solution,
        and the run would stay at the point where it ends.
        """
        before, after = float(solver.t_old), float(solver.t)
        inside = solver.dense_output()
        slope = np.empty(self.kernel.states)
        self.w[self.guesses] = self.anchor
        for node in _NODES:
            moment = before + node * (after - before)
            self.kernel.rhs(moment, inside(moment), self.p, self.w, slope)
        self.kernel.rhs(after, solver.y, self.p, self.w, slope)
        self.anchor = self.w[self.guesses].copy()
        self.trail.append((after, self.anchor))
        if getattr(solver, "f", None) is not None:
            # The derivative the next step starts from, on the solution the anchor is on.
            solver.f = slope

    def _accept(self, t: float, y: NDArray[np.float64]) -> None:
        """Move `anchor` to the solution of the blocks at the start of a segment."""
        self.w[self.guesses] = self.anchor
        self.kernel.rhs(t, y, self.p, self.w, np.empty(self.kernel.states))
        self.anchor = self.w[self.guesses].copy()

    def derivative(self, t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        if t <= self.last:
            self.w[self.guesses] = self.anchor
        self.last = t
        return self.kernel.rhs(t, y, self.p, self.w, np.empty(self.kernel.states))

    def sparse_slope(
        self,
        t: float,
        y: NDArray[np.float64],
    ) -> Any:  # noqa: ANN401 - a `csr_array`; scipy.sparse ships no stub worth naming
        """The same Jacobian, as a CSR matrix, for a model whose pattern is worth it.

        SciPy switches on what the callable *returns*: `scipy.integrate._ivp.radau` checks
        `issparse(J)` and factors with `splu` instead of `lu_factor`. The `jac_sparsity`
        argument is not the way in -- its own documentation says it "is ignored if `jac` is
        not `None`", and this project always has an exact Jacobian, so that argument could
        never have applied here.

        The indices and the row pointers are built once and reused; only the data changes.
        """
        from scipy.sparse import (  # noqa: PLC0415 - only the sparse path pays  # pyright: ignore[reportMissingTypeStubs]
            csr_array,
        )

        data = np.empty(len(self.indices))
        self.w[self.guesses] = self.anchor
        self.kernel.jacobian_sparse(t, y, self.p, self.w, data)
        return csr_array((data, self.indices, self.indptr), shape=(n := self.kernel.states, n))

    def slope(self, t: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
        """The exact Jacobian, into an array of its own every time.

        Every other call here fills a scratch buffer, and this one deliberately does not.
        An implicit solver keeps the last Jacobian it was given across steps -- Radau
        reuses ``self.J`` until it decides the iteration has gone stale -- so handing back
        one buffer would let the next evaluation rewrite a matrix the solver still believes
        it is holding. One allocation per Jacobian is nothing: they are asked for orders of
        magnitude less often than the right-hand side.
        """
        n = self.kernel.states
        self.w[self.guesses] = self.anchor
        return self.kernel.jacobian(t, y, self.p, self.w, np.zeros((n, n)))

    def _trigger(self, index: int) -> Callable[[float, NDArray[np.float64]], float]:
        """A terminal zero crossing for one event.

        The direction comes from the model: a ``when`` branch fires only as its condition
        becomes true, while a relation inside an equation is an event whichever way it
        turns, since either way the equation it sits in changes shape.
        """

        def crossing(t: float, y: NDArray[np.float64]) -> float:
            self.w[self.guesses] = self.anchor
            z = self.kernel.indicators(t, y, self.p, self.w, np.empty(self.kernel.events))
            return float(z[index]) + self.rearm.get(index, 0.0)

        def never(t: float, y: NDArray[np.float64]) -> float:  # noqa: ARG001 - SciPy's signature
            # A time event: `run` ends the segment at its instant (`_next_time`).
            return -1.0

        trigger = self.kernel.code.events[index]
        if trigger.at is not None or trigger.rate is not None:
            crossing = never

        crossing.terminal = True  # pyright: ignore[reportFunctionMemberAccess]
        crossing.direction = self.kernel.code.events[index].direction  # pyright: ignore[reportFunctionMemberAccess]
        return crossing

    # -- the loop ----------------------------------------------------------------------

    def run(
        self,
        start: float,
        stop: float,
        y: NDArray[np.float64],
        grid: NDArray[np.float64] | None,
    ) -> Result:
        times: list[NDArray[np.float64]] = []
        values: list[NDArray[np.float64]] = []
        events: list[Event] = []
        t, chatter, stalled_from, stalled_at = start, 0, 0, start
        if (first := self._stale(start, y, set())) is not None and self._due(first, start):
            # A time event due at the start (``sample(0, ...)``) fires there, before any step.
            y = self._settle(start, y, first, events)
        while t < stop:
            due = self._next_time(t, y)
            segment = self._segment(t, min(stop, due), y)
            self.steps += len(segment.t) - 1
            self.jacobians += segment.njev
            sampled, trajectory = self._sample(segment, grid)
            observed = self._observe(sampled, trajectory)
            # Two crossings at one root are located one after the other, with a segment of
            # no length between them. Its rows show a state the model is in for no time
            # (one of two switches already moved), so they are not reported.
            between = bool(times) and segment.status == 1 and self._one_instant(t, segment.t[-1])
            if not between:
                times.append(sampled)
                values.append(observed)
            together: list[int] = []
            if segment.status == 1:
                when, at, before = self._fired(segment)
                together = self._crossed_too(segment, when, at, before)
            elif segment.status == 0 and due <= stop:
                # A time event: the segment was cut at its instant, so it fires there exactly.
                at, before = due, np.asarray(segment.y[:, -1], dtype=float)
                when = self._stale(due, before, set())
                if when is None:
                    # Rounding left the indicator off zero at the instant: step on from here.
                    t, y = due, before
                    continue
            else:
                break
            if self.kernel.code.events[when].terminates:
                # `terminate(...)` fired: the run is defined only up to here. Record the
                # instant and its reason, keep the samples of this segment (which ended at the
                # crossing), and stop -- no state to settle, nothing meaningful past it.
                events.append(Event(at, when, str(self.kernel.code.events[when])))
                break
            # Measured from where the standstill began, not from the previous event. A
            # chattering run advances every time -- by `_REARM` over the indicator's slope,
            # which is the engine's own nudge and not the model making progress -- so a
            # per-segment test resets on every event and never counts to one. The span is
            # what does not grow.
            if at - stalled_at >= _STANDSTILL * max(1.0, abs(at)):
                chatter, stalled_from, stalled_at = 0, len(events), at
            else:
                chatter += 1
            y = self._settle(at, before, when, events, together)
            if chatter > _CHATTER:
                raise SimulationError(self._chattering(at, events[stalled_from:]))
            t = at
        return self._result(times, values, events)

    @staticmethod
    def _one_instant(before: float, after: float) -> bool:
        """Whether two instants are a few ULPs apart, which `_fired` reads as one instant."""
        return after - before <= 8.0 * np.finfo(float).eps * max(abs(after), 1.0)

    def _unlocatable(self, t: float, y: NDArray[np.float64], error: ValueError) -> str:
        """Name the relations sitting on zero, rather than repeat SciPy's arithmetic.

        A root finder that cannot bracket a crossing has almost always been handed one that
        is already *at* zero, so the useful thing to report is which. Every indicator is
        evaluated at the start of the failing segment and the ones the solver cannot tell from
        zero are listed by the Modelica they came from -- `Trigger.condition` is on the public
        record for the same reason `_chattering` uses `Event.cause`.

        "Cannot tell from zero" is the absolute tolerance and not ``== 0.0``. Measured on the
        two-relation model in `tests/test_chattering.py`, the failing segment starts with both
        indicators at 1e-9 against an ``atol`` of 1e-6: they were exactly zero at ``t = 0``, an
        event fired, and the segment after it begins a nudge away. An exact test names nothing
        in the case this method exists for.

        SciPy's own message is kept. If the near-zero reading is the wrong explanation for some
        future failure, the reader still has what the root finder said.
        """
        z = self.kernel.indicators(t, y, self.p, self.w, np.empty(self.kernel.events))
        flat = [
            trigger.condition
            for trigger, value in zip(self.kernel.code.events, z, strict=True)
            if abs(value) <= self.absolute
        ]
        sitting = (
            " -- "
            + ", ".join(repr(condition) for condition in flat)
            + (" sits" if len(flat) == 1 else " sit")
            + f" at zero to within the solver's tolerance of {self.absolute:g}, so there is no"
            " sign change to bracket"
            if flat
            else ""
        )
        return (
            f"{self.kernel.name}: no crossing could be located at t = {t:.12g}{sitting}"
            f" (scipy: {error})"
        )

    def _chattering(self, at: float, stalled: Sequence[Event]) -> str:
        """Name what kept firing, rather than only that something did.

        The counter knows which crossings it stopped at -- ``Event.cause`` is the relation in
        Modelica, kept for exactly this -- so the message can say *which* condition will not
        settle instead of leaving the modeller to find it. A model chatters because two
        conditions disagree, or because one sits on its own threshold, and the tally
        separates those two cases at a glance.
        """
        tally = Counter(event.cause for event in stalled)
        worst = ", ".join(f"{cause!r} x{count}" for cause, count in tally.most_common(4))
        more = "" if len(tally) <= 4 else f", and {len(tally) - 4} more"  # noqa: PLR2004
        return (
            f"{self.kernel.name}: {len(stalled)} events at t = {at:.12g} without advancing"
            f" -- the model is chattering. What kept firing: {worst}{more}"
        )

    def _segment(self, t: float, stop: float, y: NDArray[np.float64]) -> _Solution:
        """Integrate until the end or until something fires.

        The Jacobian goes to the implicit methods and to those only: an explicit one has no
        use for it and SciPy warns about arguments a solver ignores, which is a warning
        worth keeping meaningful.
        """
        self._hold_on_threshold(t, y)
        if self.guesses.size:
            self.anchor = self.w[self.guesses].copy()
            self._accept(t, y)
            self.trail = [(t, self.anchor)]
        chosen = self.sparse_slope if self.sparse else self.slope
        implicit: dict[str, Any] = {"jac": chosen} if self.method in _IMPLICIT else {}
        try:
            solution = cast(
                "_Solution",
                solve_ivp(  # pyright: ignore[reportUnknownArgumentType]
                    self.derivative,
                    (t, stop),
                    y,
                    method=self.solver,
                    rtol=self.relative,
                    atol=self.absolute,
                    dense_output=True,
                    events=self.triggers or None,
                    max_step=self.max_step if self.triggers else np.inf,
                    **implicit,
                ),
            )
        except ValueError as error:
            # SciPy's root finder, not this package's code. `brentq` needs a sign change
            # across the bracket it is handed and refuses one where the indicator is zero at
            # both ends -- and a `ValueError` reading "f(a) and f(b) must have different
            # signs", with a traceback ending in `scipy/optimize/_zeros_py.py`, tells a
            # modeller nothing about their model. `_unlocatable` says which relation, when.
            #
            # `ValueError` and not `Exception`: turning every SciPy failure into a
            # `SimulationError` would hide a genuine bug in the source this package generates,
            # and those tracebacks are how such a bug gets found.
            if isinstance(error, np.linalg.LinAlgError):
                # A linear solve inside the model, not the root finder.
                raise SimulationError(_no_unique_solution(self.kernel.name, t)) from error
            raise SimulationError(self._unlocatable(t, y, error)) from error
        if not solution.success:
            message = f"{self.kernel.name}: {solution.message}"
            raise SimulationError(message)
        return solution

    def _sample(
        self, segment: _Solution, grid: NDArray[np.float64] | None
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """The requested times inside the segment, plus its two ends; all steps with no grid.

        The ends stay so an event shows both its left and right value.
        """
        steps: NDArray[np.float64] = np.asarray(segment.t, dtype=float)
        if grid is None:
            return steps, np.asarray(segment.y, dtype=float)
        inside = grid[(grid >= steps[0]) & (grid <= steps[-1])]
        times = np.union1d(steps[[0, -1]], inside)
        return times, np.asarray(segment.sol(times), dtype=float)

    # -- one instant --------------------------------------------------------------------

    def _settle(
        self,
        at: float,
        y: NDArray[np.float64],
        first: int,
        events: list[Event],
        together: Sequence[int] = (),
    ) -> NDArray[np.float64]:
        """Apply the event that fired, and then everything it made stale.

        This is Modelica's *event iteration*, and it is not an optimisation. A latched
        relation holds its value between events, so the blocks that read it change shape
        the moment its latch flips -- and that can leave a *second* relation on the wrong
        side of its own latch. The integrator will never catch that second one: on the next
        segment its indicator does not *cross* zero, it starts out already past it, so no
        event is reported and the stale value is carried for the rest of the run.

        So the instant is not over when one event has been applied. It is over when nothing
        disagrees any more, which is what this loop establishes.

        An event acts at most once per instant. That is what makes the loop terminate today
        -- there is no ``pre`` on a discrete variable yet, so no relation can be driven back
        and forth within a single instant. When discrete state does land, that guarantee
        goes away and :data:`_ITERATIONS` becomes load-bearing; that is the point at which
        :mod:`modelica.verify` earns its keep, because "the iteration converges" stops being
        obvious and becomes something to prove.
        """
        # Several crossings can share one root (the thyristor's `s < 0` and its timer's `u`
        # at a source zero). The nudges of an earlier settle at this same instant are kept,
        # or that crossing is found again where it already acted and flips back.
        if self.rearm_at != at:
            self.rearm = {}
        fired: Counter[int] = Counter()
        # ``together`` crossed in the same step and are past their zero at this instant
        # (`_crossed_too`). They act here, the lower index first, as roots a few ULPs apart do.
        queue = sorted({first, *together})
        pending: int | None = queue.pop(0)
        while pending is not None:
            events.append(Event(at, pending, str(self.kernel.code.events[pending])))
            y = self.kernel.transition(pending, at, y, self.p, self.w, np.empty(len(y)))
            fired[pending] += 1
            if fired.total() > _ITERATIONS:
                message = (
                    f"{self.kernel.name}: event iteration did not converge at t = {at:.12g}"
                    f" after {fired.total()} events"
                )
                raise SimulationError(message)
            pending = queue.pop(0) if queue else self._stale(at, y, fired)
        self._settle_previous(at, y)
        self.rearm = {
            index: offset
            for index in set(fired) | set(self.rearm)
            if (offset := self._offset(self.kernel.code.events[index])) is not None
        }
        self.rearm_at = at
        return y

    def _hold_on_threshold(self, t: float, y: NDArray[np.float64]) -> None:
        """Keep a latched relation that starts exactly on its zero on its latch's side.

        ``time < startTime`` with ``startTime = 0`` reads 0.0 at t = 0. SciPy counts a step
        from 0.0 as a crossing, and the transition toggles the latch, which is then wrong.
        With three such relations the toggles never settled (the MSL ``Rectifier``).
        """
        if not self.kernel.events:
            return
        z = self.kernel.indicators(t, y, self.p, self.w, np.empty(self.kernel.events))
        for index, trigger in enumerate(self.kernel.code.events):
            if trigger.latch is None or index in self.rearm or z[index] != 0.0:
                continue
            offset = self._offset(trigger)
            if offset is not None:
                self.rearm[index] = offset

    def _settle_previous(self, at: float, y: NDArray[np.float64]) -> None:
        """Bring each ``pre(x)`` slot to the value ``x`` has after the event, to a fixed point.

        ``off = s < 0 or pre(off) and not fire`` changes ``off`` at the event, and the new value
        is what ``pre(off)`` reads until the next one. ``b = not pre(b)`` never settles, and is
        refused by name.
        """
        slots = list(self.kernel.code.previous)
        remember = self.kernel.remember
        if not slots or remember is None:
            return
        for _ in range(_ITERATIONS):
            before = self.w[slots].copy()
            remember(at, y, self.p, self.w)
            if np.array_equal(before, self.w[slots]):
                return
        message = f"{self.kernel.name}: a pre() value did not settle at t = {at:.12g}"
        raise SimulationError(message)

    def _offset(self, trigger: Trigger) -> float | None:
        """Which side of its own zero a crossing that just fired restarts on.

        A latched relation sits on the side its latch was left holding. A ``when`` branch
        fired as its condition became true, so it restarts on the true side. A mode switch
        gets nothing: its indicator carries a hysteresis margin of its own, and is only
        watched from the state set it would leave.
        """
        if trigger.switch is not None or trigger.at is not None:
            return None
        if trigger.latch is not None and not self.w[trigger.latch] > HELD:
            return -_REARM
        return _REARM

    def _due(self, index: int, t: float) -> bool:
        """Whether event ``index`` is a time event whose instant is at or before ``t``."""
        at = self.kernel.code.events[index].at
        return at is not None and self.w[at] <= t

    def _next_time(self, t: float, y: NDArray[np.float64]) -> float:
        """The earliest time-event instant after ``t``, or infinity.

        A `Trigger.at` event reads its instant from the workspace. A `Trigger.rate` event has an
        indicator that is a line in ``time`` until the next event, so its instant is where the
        line reaches zero. A ``when`` branch counts only while its indicator rises.
        """
        events = self.kernel.code.events
        due = [
            self.w[trigger.at]
            for trigger in events
            if trigger.at is not None and self.w[trigger.at] > t
        ]
        self.timed = {}
        if any(trigger.rate is not None for trigger in events):
            z = self.kernel.indicators(t, y, self.p, self.w, np.empty(self.kernel.events))
            for index, trigger in enumerate(events):
                rate = trigger.rate
                if rate is None or (trigger.latch is None and rate < 0.0):
                    continue
                if abs(z[index]) <= _on_zero(t, rate) or (z[index] > 0.0) == (rate > 0.0):
                    continue  # on its zero, or moving away from it
                self.timed[index] = t - float(z[index]) / rate
            due.extend(instant for instant in self.timed.values() if instant > t)
        return min(due, default=math.inf)

    def _after(self, index: int, t: float, z: NDArray[np.float64]) -> float:
        """The indicator just after ``t``: on its zero, a time event reads the sign of its rate."""
        trigger = self.kernel.code.events[index]
        if trigger.rate is None:
            return float(z[index]) + self.rearm.get(index, 0.0)
        return trigger.rate if abs(z[index]) <= _on_zero(t, trigger.rate) else float(z[index])

    def _stale(
        self, t: float, y: NDArray[np.float64], fired: AbstractSet[int] | Counter[int]
    ) -> int | None:
        """The first latch that no longer agrees with the relation it is holding.

        Events that already acted at this instant are skipped, and not only to bound the
        loop: the one that just fired sits *on* its own zero crossing, where the sign of
        its indicator is numerical noise, so asking whether it agrees with itself is not a
        question with an answer.

        One exception. A relation that acted is decided again when its indicator is more
        than `_CLEAR` from zero, on the other side of its latch: a later event of the same
        instant moved its input (a ``when`` that restarts a sawtooth, after the relation
        that compares the sawtooth with a signal). It acts `_AGAIN` more times at most.
        """
        for index, trigger in enumerate(self.kernel.code.events):
            # A time event due at this instant that has not acted yet: two samples can meet.
            if trigger.at is not None and index not in fired and self.w[trigger.at] <= t:
                return index
        z = self.kernel.indicators(t, y, self.p, self.w, np.empty(self.kernel.events))
        # The relations on time first. A signal source is made of them (a trapezoid reads
        # three), and a relation that compares the source with another signal is decided
        # from a value the source does not have while one of its own relations is stale.
        events = sorted(enumerate(self.kernel.code.events), key=lambda item: item[1].rate is None)
        for index, trigger in events:
            if index in fired:
                again = (
                    trigger.latch is not None
                    and isinstance(fired, Counter)
                    and fired[index] <= _AGAIN
                    and abs(z[index]) > _CLEAR
                    and bool(z[index] > 0.0) != bool(self.w[trigger.latch] > HELD)
                )
                if again:
                    return index
                continue
            if trigger.latch is None:
                # A ``when`` on time that `_next_time` found due, and that is still true after
                # the events that acted before it at this instant.
                # Its instant can be a rounding after ``t``: ``6 * 0.1`` is one ULP above
                # ``0.5 + 0.1``, where a relation of the same source is due.
                slack = _on_zero(t, 1.0)
                if self.timed.get(index, math.inf) <= t + slack and self._after(index, t, z) > 0.0:
                    return index
                continue
            if bool(self._after(index, t, z) > 0.0) != bool(self.w[trigger.latch] > HELD):
                return index
        return None

    def _fired(self, segment: _Solution) -> tuple[int, float, NDArray[np.float64]]:
        """Which branch stopped the segment, when, and the state just before it did.

        Only reached when a segment stopped on a crossing, so the two event lists are there;
        the `None` the protocol allows is what SciPy returns when nothing was watched at all,
        and this loop is what runs when something was.
        """
        assert segment.t_events is not None  # noqa: S101 - see the docstring
        assert segment.y_events is not None  # noqa: S101 - the same
        candidates = [
            (float(found[-1]), index) for index, found in enumerate(segment.t_events) if len(found)
        ]
        at = min(time for time, _ in candidates)
        # Roots a few ULPs apart are one instant: the lower index fires first, as on the engine.
        when = min(index for time, index in candidates if self._one_instant(at, time))
        at = float(segment.t_events[when][-1])
        return when, at, np.asarray(segment.y_events[when][-1], dtype=float)

    def _crossed_too(
        self, segment: _Solution, when: int, at: float, y: NDArray[np.float64]
    ) -> list[int]:
        """The other crossings whose indicator changed sign in the step that ``when`` ended.

        SciPy reports the first crossing of a step and no other. A second one with the same
        root (a ``when u`` and the relation ``u`` itself, in a ``Timer``) is past its zero at
        the instant by rounding, so the next segment starts on the far side and never
        reports it: the ``when`` is lost. A crossing that rounding left before its zero is
        not listed here. The next segment finds it.
        """
        events = self.kernel.code.events
        z = [
            self.kernel.indicators(t, state, self.p, self.w, np.empty(self.kernel.events))
            for t, state in ((float(segment.t[-2]), segment.y[:, -2]), (at, y))
        ]
        found: list[int] = []
        for index, trigger in enumerate(events):
            if index == when or trigger.switch is not None:
                continue
            if trigger.at is not None or trigger.rate is not None:
                continue
            offset = self.rearm.get(index, 0.0)
            before, after = z[0][index] + offset, z[1][index] + offset
            rose = before <= 0.0 < after
            fell = before >= 0.0 > after
            if (rose and trigger.direction >= 0.0) or (fell and trigger.direction <= 0.0):
                found.append(index)
        return found

    # -- output ------------------------------------------------------------------------

    def _observe(
        self, times: NDArray[np.float64], trajectory: NDArray[np.float64]
    ) -> NDArray[np.float64]:
        """Every variable at every sample of one segment.

        Here, and not once over the whole trajectory at the end, because the workspace is
        part of the answer: a latched relation holds what it decided at the *last* event,
        and reading the tank's flow at t = 10 with the latch that fired at t = 22 would
        report it empty while it was still draining.

        Each row starts its Newton guesses from `trail`: the guesses of the last accepted
        step at or before the row. So a row reports the solution the integration was on.
        """
        values = np.empty((self.kernel.observed, len(times)))
        buffer = np.empty(self.kernel.observed)
        starts = np.array([moment for moment, _ in self.trail])
        for column, moment in enumerate(times):
            if self.guesses.size:
                step = max(int(np.count_nonzero(starts <= moment)) - 1, 0)
                self.w[self.guesses] = self.trail[step][1]
            self.kernel.observe(float(moment), trajectory[:, column], self.p, self.w, buffer)
            values[:, column] = buffer
        return values

    def _result(
        self,
        times: list[NDArray[np.float64]],
        values: list[NDArray[np.float64]],
        events: list[Event],
    ) -> Result:
        time = np.concatenate(times) if times else np.empty(0)
        observed = np.concatenate(values, axis=1) if values else np.empty((self.kernel.observed, 0))
        return Result(
            name=self.kernel.name,
            time=time,
            names=self.kernel.code.observed,
            values=observed,
            events=tuple(events),
            stats=Stats(steps=self.steps, jacobians=self.jacobians),
        )
