"""Name the equations a failed run stopped on, with their source positions.

A solver reports a status: no convergence, a step that is too small. `explain` reads the
values of the last point the run reached and walks the blocks of the model in evaluation
order. It returns one sentence about the first block that is wrong there:

* a variable the block computes is not a finite number,
* the equations of the block are singular (they do not fix its unknowns),
* the values do not satisfy the equations.

When no block is wrong, `fastest` names the state with the largest rate of change. Each
sentence has the equation as written and its ``file.mo:line:column``.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

from modelica.ir.evaluate import EvaluationError, evaluate
from modelica.ir.rewrite import first_span, names, residual
from modelica.lang.unparse import unparse_expr
from modelica.sim.emit import EmitError, Emitter, block_jacobian, iterated, settings

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from modelica.ir import nodes as ir
    from modelica.ir.system import Block, Mode, System

__all__ = [
    "declared",
    "describe",
    "explain",
    "failure",
    "fastest",
    "iterated_at_start",
    "located",
    "start_failure",
    "start_trouble",
    "unsolved",
]

#: The smallest singular value of a block's Jacobian, over the largest, below which the
#: block is reported as singular.
SINGULAR = 1e-12
#: ``|lhs - rhs|`` over the larger side, above which an equation is reported as not solved.
UNSOLVED = 1e-3
#: How many equations and names a sentence lists before "and N more".
LISTED = 3
#: The longest equation text a sentence quotes.
WIDTH = 160

_UNREADABLE = (EvaluationError, EmitError, ArithmeticError, ValueError, TypeError, KeyError)


def located(equation: ir.Equal) -> str:
    """The equation as written, then `` at file.mo:line:column`` when it has a position."""
    text = f"{unparse_expr(equation.lhs)} = {unparse_expr(equation.rhs)}"
    if len(text) > WIDTH:
        text = text[: WIDTH - 3] + "..."
    span = equation.span or first_span(equation.lhs) or first_span(equation.rhs)
    return f"`{text}`" + (f" at {span}" if span is not None else "")


def _listed(items: Sequence[str], noun: str = "") -> str:
    shown = ", ".join(items[:LISTED])
    more = len(items) - LISTED
    return shown + (f" and {more} more{noun}" if more > 0 else "")


def _positioned(equations: Iterable[ir.Equal]) -> list[ir.Equal]:
    """The equations with a source position first: a connection equation has none."""
    ordered = list(equations)
    return sorted(ordered, key=lambda equation: equation.span is None)


def describe(block: Block, mode: Mode | None = None) -> str:
    """The block in words: what it computes, and its equations with their positions.

    A block whose equations all come from ``connect`` has no position. ``mode`` then
    gives the first equation with a position that reads one of the block's variables.
    """
    equations = _positioned(block.written or block.equations)
    solved = [f"'{name}'" for name in block.solved]
    if len(equations) == 1:
        text = f"the equation {located(equations[0])}, which gives {solved[0]}"
    else:
        text = (
            f"the {len(equations)} equations that are solved together for {_listed(solved)}: "
            + "; ".join(located(equation) for equation in equations[:LISTED])
            + (f"; and {len(equations) - LISTED} more" if len(equations) > LISTED else "")
        )
    if " at " in text or mode is None:
        return text
    wanted = set(block.solved)
    for other in mode.blocks:
        for equation in other.written or other.equations:
            if equation.span is not None and not wanted.isdisjoint(
                (*names(equation.lhs), *names(equation.rhs))
            ):
                return f"{text}. {solved[0]} is read by {located(equation)}"
    return text


def _environment(values: Mapping[str, float], t: float) -> dict[str, float]:
    env = dict(values)
    # No event is in progress at the point that is examined, so `pre(x)` is `x`.
    env.update({f"pre({name})": value for name, value in values.items()})
    env["time"] = t
    return env


def _number(node: ir.Expr, env: Mapping[str, float]) -> float:
    return float(evaluate(node, env))  # pyright: ignore[reportArgumentType] - a str raises


def _singular(block: Block, env: Mapping[str, float]) -> str | None:
    """Why the block's unknowns are not fixed by its equations at ``env``, or None."""
    if block.assignment is not None:
        try:
            zero = block.pivot is not None and _number(block.pivot, env) == 0.0
        except _UNREADABLE:
            return None
        return (
            "The solve divides by the coefficient of the unknown, which is 0 there"
            if zero
            else None
        )
    try:
        jacobian = np.array(
            [[_number(entry, env) for entry in row] for row in block_jacobian(block)]
        )
    except _UNREADABLE:
        return None
    if not np.all(np.isfinite(jacobian)):
        return None
    values = np.linalg.svd(jacobian, compute_uv=False)
    if values[0] == 0.0 or values[-1] <= SINGULAR * values[0]:
        return (
            "These equations do not fix their unknowns there: one equation follows from the"
            " others, or an unknown has the coefficient 0"
        )
    return None


def _unsolved(block: Block, env: Mapping[str, float]) -> ir.Equal | None:
    """The first equation of the block that the values at ``env`` do not satisfy."""
    for equation in block.equations:
        try:
            left, right = _number(equation.lhs, env), _number(equation.rhs, env)
            miss = abs(_number(residual(equation), env))
        except _UNREADABLE:
            continue
        if not miss <= UNSOLVED * max(1.0, abs(left), abs(right)):
            return equation
    return None


def unsolved(blocks: Sequence[Block], values: Mapping[str, float], t: float) -> bool:
    """Whether a block that is solved by a linear solve or by iteration is not solved.

    True when a variable of such a block is not finite at ``values``, or the values do
    not satisfy one of its equations. A Newton iteration that does not converge returns
    its last iterate, and this is the check that sees it. It reads each equation once.
    """
    env = _environment(values, t)
    for block in blocks:
        if block.assignment is not None:
            continue
        if not all(math.isfinite(env.get(name, 0.0)) for name in block.solved):
            return True
        if _unsolved(block, env) is not None:
            return True
    return False


def explain(  # noqa: PLR0913 - the point to examine, and how
    system: System,
    values: Mapping[str, float],
    t: float,
    blocks: Sequence[Block] | None = None,
    *,
    solved: bool = True,
    mode: Mode | None = None,
) -> str | None:
    """One sentence about the first block that is wrong at ``values``, or None.

    ``blocks`` are the blocks to walk, in evaluation order: the blocks of ``mode`` when
    not given. ``mode`` is the state selection the run is in, the first one when not given. ``values`` are the variables by name at time ``t``. ``solved`` is False for
    values that are not a solution of the blocks (a point before the solve): the check
    that the values satisfy the equations is then left out.
    """
    env = _environment(values, t)
    mode = mode or system.modes[0]
    for block in mode.blocks if blocks is None else blocks:
        bad = [f"'{name}'" for name in block.solved if not math.isfinite(env.get(name, 0.0))]
        reason = _singular(block, env)
        if bad:
            why = f". {reason}" if reason is not None else ""
            return f"no finite value is found for {_listed(bad)}: see {describe(block, mode)}{why}"
        if reason is not None:
            return f"{describe(block, mode)}. {reason}"
        if solved and block.assignment is None:
            missed = _unsolved(block, env)
            if missed is not None:
                return (
                    f"no solution is found for {describe(block, mode)}. The values that"
                    f" are found do not satisfy {located(missed)}"
                )
    return None


def fastest(system: System, values: Mapping[str, float], mode: Mode | None = None) -> str | None:
    """The state with the largest rate of change at ``values``, and the equation of that rate.

    The rate is ``|der(x)| / (1 + |x|)``. None when the model has no state, or no rate is
    a number.
    """
    mode = mode or system.modes[0]
    best: tuple[float, str] | None = None
    for state in mode.states:
        rate = values.get(mode.derivative.get(state, ""), math.nan)
        if math.isnan(rate):
            continue
        speed = abs(rate) / (1.0 + abs(values.get(state, 0.0)))
        if best is None or speed > best[0]:
            best = (speed, state)
    if best is None:
        return None
    state = best[1]
    derivative = mode.derivative[state]
    text = (
        f"the state that changes fastest there is '{state}' = {values.get(state, math.nan):.6g},"
        f" with der({state}) = {values[derivative]:.6g}"
    )
    for block in mode.blocks:
        if derivative in block.solved:
            return f"{text}, from {describe(block, mode)}"
    return text


def declared(system: System) -> dict[str, float]:
    """Each variable at the value the model declares: a parameter's value, else ``start``.

    These are the values a solve starts from, not a solution. 0 for a variable with no
    ``start``, and for a value that cannot be evaluated.
    """
    try:
        known = settings(system)
    except EmitError:
        known = {}
    env: dict[str, float] = {
        name: float(value) for name, value in known.items() if not isinstance(value, str)
    }
    for variable in system.variables:
        if variable.name in env:
            continue
        try:
            env[variable.name] = _number(variable.start, env) if variable.start else 0.0
        except _UNREADABLE:
            env[variable.name] = 0.0
    return env


def start_trouble(
    system: System,
    values: Mapping[str, float],
    t: float,
    *,
    solved: bool = True,
    blocks: Sequence[Block] | None = None,
) -> str | None:
    """One sentence about the first block of the initial equations that is wrong, or None.

    ``values`` are the variables after the start is solved, or the declared values with
    ``solved`` False. ``blocks`` are the blocks of the initial equations, computed from
    ``system`` when not given. None also when the model has no such block.
    """
    if blocks is None:
        try:
            blocks = Emitter(system).start()[0]
        except EmitError:
            return None
    return explain(system, values, t, blocks, solved=solved) if blocks else None


def failure(  # noqa: PLR0913 - what the run has when it stops
    system: System,
    reason: str,
    t: float,
    *,
    last: tuple[float, Mapping[str, float]] | None = None,
    start: tuple[float, Mapping[str, float]] | None = None,
    mode: Mode | None = None,
) -> str:
    """The message of a run that stopped at time ``t`` for ``reason``, with the equations.

    ``start`` is the start time and the variables after the start is solved. ``last`` is
    the last time the run has values for, and the variables there. The initial equations
    are examined first, then the blocks of the model at ``last``. When no block is wrong,
    the message names the state that changes fastest at ``last``. ``mode`` is the state
    selection the run is in at ``last``, the first one when not given.
    """
    head = f"{system.name}: the run stopped at t = {t:.12g}: {reason}"
    if start is not None:
        found = start_trouble(system, start[1], start[0])
        if found is not None:
            return f"{head}. The initial equations are not solved: {found}"
    at, values = last if last is not None else (t, declared(system))
    found = explain(system, values, at, solved=False, mode=mode)
    if found is None and last is not None:
        found = fastest(system, values, mode)
        if found is not None:
            return f"{head}. No single equation is found to be wrong; at t = {at:.12g} {found}"
    if found is None:
        return head
    switched = (
        f" (the run integrates {_listed([repr(state) for state in mode.states])} there)"
        if mode is not None and mode is not system.modes[0]
        else ""
    )
    return f"{head}. At t = {at:.12g}{switched}: {found}"


def start_failure(
    system: System,
    values: Mapping[str, float],
    t: float,
    *,
    solved: bool,
    blocks: Sequence[Block] | None = None,
) -> str:
    """What is wrong at the start, as a sentence to put after "cannot be solved at the start".

    The initial equations are examined first, then the blocks of the model. Empty when no
    block is found to be wrong. ``solved`` and ``blocks`` are as in `start_trouble`.
    """
    found = start_trouble(system, values, t, solved=solved, blocks=blocks)
    if found is not None:
        return f" The initial equations are not solved: {found}"
    found = explain(system, values, t, solved=False)
    return f" At the start: {found}" if found is not None else ""


def iterated_at_start(system: System) -> str:
    """The largest block that the start solves by iteration, as a sentence, or nothing.

    For a start that failed with every coefficient finite and no singular block at the
    declared values: an iteration that does not converge is then what is left.
    """
    try:
        blocks = [*Emitter(system).start()[0], *system.modes[0].blocks]
    except EmitError:
        blocks = list(system.modes[0].blocks)
    found = [block for block in blocks if iterated(block)]
    if not found:
        return ""
    largest = max(found, key=len)
    return (
        f" {len(found)} block(s) are solved by iteration at the start, and an iteration that"
        f" does not converge stops the start. The largest is {describe(largest)}"
    )
