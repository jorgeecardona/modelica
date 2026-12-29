"""A causalized system as Python source text.

A :class:`~modelica.ir.system.System` comes in and a string of ordinary Python comes out:
scalars, arithmetic and array indexing. The SciPy path runs it; `modelica.sim.vm` reuses the
`Emitter` walk to lower the same blocks to the engine's tape.

The generated module holds nine functions, all of them filling a caller-supplied array
rather than returning a new one, so that the step loop allocates as little as it can:

``parameters(p)``
    Evaluate the parameter bindings, in dependency order.
``initial(t, p, y, w)``
    Fill the state vector from the ``start`` attributes, and seed the workspace.
``latch(t, y, p, w)``
    Record which relations hold at the initial point -- see below.
``rhs(t, y, p, w, dy)``
    The state derivatives: the blocks, in the order causalization sorted them.
``jacobian(t, y, p, w, out)``
    ``d(dy)/dy``, exactly -- the same blocks differentiated, not sampled.
``observe(t, y, p, w, out)``
    Every variable of the model, aliases included -- what a result is read from.
``observe_jacobian(t, y, p, w, out)``
    ``d(observed)/dy``, exactly -- what a state estimator calls ``H``.
``indicators(t, y, p, w, z)``
    One zero-crossing function per event, so the integrator can stop at it.
``transition(event, t, y, p, w, out)``
    The post-event state, given which indicator fired.

``w`` is a workspace holding everything that persists between steps without being
integrated. Its first slots hold the last known value of every variable: only implicit
blocks read those -- Newton needs a starting guess, and the previous step's answer is the
best one available -- but they are written by ``observe``, so a solver that observes each
accepted step keeps them warm for free.

The slots after those hold the *latched relations*. A relation written inside an equation
-- ``if level > 0 then ... else 0`` -- is not re-decided every time the right-hand side is
evaluated; Modelica freezes it between events, and the integrator is told to stop when it
would change. Freezing is not pedantry: an integrator that re-reads such a branch mid-step
is integrating a different function on either side of it, and the tank in the example set
drains to a level of minus one machine epsilon and then oscillates about zero forever. So
each such relation gets a workspace slot holding ``1.0`` or ``0.0``, ``latch`` writes them
at the initial point, ``indicators`` watches the relation for a crossing in either
direction, and ``transition`` flips the slot when one happens.

A model with more than one admissible state set gets one slot more, holding which set is
in use, and ``rhs``, ``observe``, ``indicators`` and ``transition`` are each written once
per set with a one-line dispatcher in front. That keeps the calling convention above this
line exactly as it was -- the mode is discrete state, so it belongs in ``w`` beside the
latches rather than in a signature SciPy has no room for. Switching is an event like any
other: :func:`_better` watches one state set's conditioning overtake another's, and the
transition re-reads the state vector in the new set's variables.

``jacobian`` is ``rhs`` differentiated by source transformation, forward mode, one block at
a time. It is not a faster difference quotient -- for the small systems here a difference
quotient is two right-hand sides and hard to beat -- it is an *exact* one. Two places make
that the difference between right and approximately right. A block that Newton iterates on
has no derivative a difference quotient can see: perturbing the input re-runs the loop, so
the answer is only as smooth as the tolerance the loop stopped at, while differentiating
the block's own residual gives the derivative of the exact solution from one linear solve
against the matrix the block was already solved with. And a latched relation is frozen by
construction, so an exact Jacobian steps *across* a switch without the difference quotient
ever straddling it. Both are why FMI asks for `fmi3GetDirectionalDerivative` rather than
offering to difference the outputs itself.

It is the one function that allocates. Its intermediates are rows of length ``n`` rather
than scalars, so the source stays the size of the model instead of the size of the model
squared, and a row has to come from somewhere. That is a deliberate trade and an affordable
one: an implicit solver asks for a Jacobian once every several steps and for the right-hand
side several times per step.
"""

from __future__ import annotations

import difflib
import keyword
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Final

from modelica.ir import nodes as ir
from modelica.ir.causalize import CausalizationError, start_blocks
from modelica.ir.derive import ONE, ZERO, DerivativeError, d_dx, mul, simplify, sub
from modelica.ir.evaluate import EvaluationError, evaluate
from modelica.ir.rewrite import (
    contains,
    first_span,
    names,
    residual,
    solve_for,
    substitute,
)
from modelica.ir.share import share, substituted
from modelica.lang.unparse import unparse_expr
from modelica.sim.dialect import (
    CONDITIONAL as _CONDITIONAL,
)
from modelica.sim.dialect import (
    NON_ASSOCIATIVE as _NON_ASSOCIATIVE,
)
from modelica.sim.dialect import (
    PRIMARY as _PRIMARY,
)
from modelica.sim.dialect import PYTHON, Dialect
from modelica.sim.dialect import (
    SIGN as _SIGN,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from modelica.ir.evaluate import Value
    from modelica.ir.flat import FlatVariable
    from modelica.ir.system import Block, Mode, System

__all__ = [
    "BISECTIONS",
    "HELD",
    "ITERATIONS",
    "REACHES",
    "TOLERANCE",
    "Code",
    "EmitError",
    "Emitter",
    "Trigger",
    "block_jacobian",
    "emit",
    "iterated",
    "settings",
]

ITERATIONS: Final = 50
"""Newton iterations before an implicit block gives up and returns what it has."""

TOLERANCE: Final = 1e-12
"""Step size below which a Newton iteration counts as converged."""

REACHES: Final = 80
"""How many times a scalar Newton block doubles the distance it searches for a sign change.

The first distance is 1e-6 of the iterate's magnitude, so the last one is 1e18 times it.
"""

CYCLE: Final = 1e-9
"""How near, relative to its size, a Newton iterate is to the one two steps before it when
the iteration is read as a cycle of two points."""

LINE: Final = 1e-15
"""The fraction of the line between two Newton iterates at which its halving stops."""

BISECTIONS: Final = 200
"""Halvings of the bracket when the Newton iteration of a scalar block did not converge."""


class EmitError(Exception):
    """A system that cannot be written as source, and why."""


# --------------------------------------------------------------------------------------
# Expressions
# --------------------------------------------------------------------------------------

_PRODUCT: Final = 6


_TRANSPARENT: Final = frozenset({"noEvent", "pre", "smooth"})
"""Calls that mean something to the *solver* and nothing to arithmetic.

``noEvent`` and ``smooth`` are hints about event detection, so an evaluator drops them.
``pre`` is the value before the current event, which is exactly what the transition
function has in hand -- it reads the pre-event state vector -- so it drops there too.
"""

_RESERVED: Final = frozenset(
    {
        "_A",
        "_D",
        "_M",
        "_R",
        "_b",
        "_null",
        "_seed",
        "_step",
        "_x",
        "abs",
        "dy",
        "event",
        "max",
        "min",
        "np",
        "out",
        "p",
        "range",
        "t",
        "w",
        "y",
        "z",
    }
)
"""Names the generated code uses itself, which no variable may be renamed onto.

The underscored ones are the scratch locals of a solve or a tangent. Modelica lets an
identifier start with an underscore, so ``_A`` is a name a model may legally use, and it
would otherwise be renamed straight onto the matrix the block is being solved in.
"""


def _real(value: float) -> str:
    if value != value or value in (float("inf"), float("-inf")):  # noqa: PLR0124 - NaN check
        return {"nan": "np.nan", "inf": "np.inf", "-inf": "-np.inf"}[repr(value)]
    return repr(float(value))


def _define(lines: list[str], name: str, definition: str) -> list[str]:
    """Put ``definition`` immediately before the first line that reads ``name``.

    Textual, and safe to be *because the match is on a word boundary*. The prefix keeps a
    generated name away from every Modelica symbol, and that was once the whole argument --
    but it says nothing about the generated names themselves, and ``__s2`` is a substring of
    ``__s23``. A plain ``in`` test finds the first line mentioning ``__s23`` and defines
    ``__s2`` in front of it, which can be before the assignment ``__s2`` reads.

    Latent until the folded compile mode arrived: the bug needs a model where CSE names run
    past nine *and* a shorter name's first real use comes after a longer one's. Folding
    renumbers everything, and `AtwoodPendulum` produced exactly that -- ``__s2 = 0.35 *
    der_w1`` written 28 lines above ``der_w1 = _x[0]``, and an `UnboundLocalError` from the
    generated Jacobian.

    The indentation is copied from the line it goes in front of, which is what puts a name
    first used inside a Newton loop inside that loop. A use after the loop gets the definition
    again: the value from inside the loop is from before the last Newton step.
    """
    used = re.compile(rf"\b{re.escape(name)}\b")
    out: list[str] = []
    depth: int | None = None  # the indentation of the definition in force, if any
    for line in lines:
        pad = line[: len(line) - len(line.lstrip())]
        if depth is not None and line.strip() and len(pad) < depth:
            depth = None  # the block that defined the name has ended
        if depth is None and used.search(line):
            out.append(f"{pad}{definition}")
            depth = len(pad)
        out.append(line)
    return out


def _identifier(name: str, taken: set[str]) -> str:
    """A legal, unused Python name for the Modelica variable ``name``."""
    text = re.sub(r"\W", "_", name)
    if not text or text[0].isdigit():
        text = f"_{text}"
    if keyword.iskeyword(text) or text in _RESERVED:
        text = f"{text}_"
    candidate, suffix = text, 1
    while candidate in taken:
        suffix += 1
        candidate = f"{text}_{suffix}"
    taken.add(candidate)
    return candidate


def _unwrap(node: ir.Expr) -> ir.Expr:
    """See through the wrappers that carry no arithmetic.

    ``noEvent``/``smooth``/``pre`` carry their value in the *last* argument; ``homotopy`` carries
    its actual value in the *first* -- both are stripped from the generated code, leaving the
    expression they wrap.
    """
    while isinstance(node, ir.Call) and node.args:
        if node.name in _TRANSPARENT:
            node = node.args[-1]
        elif node.name == "homotopy":
            node = node.args[0]
        else:
            break
    return node


def _precedence(node: ir.Expr, dialect: Dialect) -> int:
    match _unwrap(node):
        case ir.IfExpr():
            return _CONDITIONAL
        case ir.Binary(op=op):
            return dialect.binary[op][1]
        case ir.Unary(op="not"):
            return dialect.negation_level
        case ir.Unary():
            return _SIGN
        case _:
            return _PRIMARY


# A dotted operator on scalars is its plain sibling; emit only ever sees scalars.
_DOTTED_EMIT: dict[str, ir.BinaryOp] = {".*": "*", "./": "/", ".^": "^"}


def emit_expr(
    node: ir.Expr,
    symbols: Mapping[str, str],
    *,
    minimum: int = _CONDITIONAL,
    dialect: Dialect = PYTHON,
) -> str:
    """Render ``node`` in ``dialect``, parenthesised if it binds looser than ``minimum``."""
    # A dotted operator that reaches emit is on scalars -- an array `.*` was read out elementwise
    # into plain scalar `*` at flatten -- so it renders as its plain sibling.
    if isinstance(node, ir.Binary) and node.op in _DOTTED_EMIT:
        node = replace(node, op=_DOTTED_EMIT[node.op])
    text = _render(_unwrap(node), symbols, dialect)
    return f"({text})" if _precedence(node, dialect) < minimum else text


def _call(node: ir.Call, symbols: Mapping[str, str], dialect: Dialect) -> str:
    name = node.name
    if name == "div":
        left, right = (emit_expr(a, symbols, dialect=dialect) for a in node.args)
        return f"{dialect.truncate}(({left}) / ({right}))"
    if name in ("initial", "terminal"):
        return dialect.false
    # A qualified call to a function that is itself a builtin -- `Modelica.Math.sin` -- names the
    # builtin under its library path; the dialect knows it by the simple name. Only the last segment
    # is dropped, and only when it is a function the dialect has, so an unknown name still fails.
    if (
        name not in dialect.functions
        and "." in name
        and name.rsplit(".", 1)[-1] in dialect.functions
    ):
        name = name.rsplit(".", 1)[-1]
    if name not in dialect.functions:
        where = first_span(node)
        raise EmitError(
            f"no translation for the function {node.name!r} in {dialect.name}"
            + (f" at {where}" if where is not None else "")
        )
    arguments = ", ".join(emit_expr(a, symbols, dialect=dialect) for a in node.args)
    return f"{dialect.functions[name]}({arguments})"


def _render(  # noqa: C901, PLR0911, PLR0912 - one case per node type, two of them dialect-split
    node: ir.Expr, symbols: Mapping[str, str], dialect: Dialect
) -> str:
    match node:
        case ir.Ref():
            try:
                return symbols[node.name]
            except KeyError:
                where = f" at {node.span}" if node.span is not None else ""
                raise EmitError(f"nothing computes {node.name!r}{where}") from None
        case ir.RealLiteral(value=value):
            return _real(value)
        case ir.IntLiteral(value=value):
            return dialect.integer(value)
        case ir.BoolLiteral(value=value):
            return dialect.true if value else dialect.false
        case ir.StringLiteral(value=value):
            return repr(value)
        case ir.Array() | ir.Subscript() | ir.Range() | ir.Colon() | ir.End():
            raise EmitError("array equations are not supported yet")
        case ir.Matrix():
            raise EmitError("matrix expressions are not supported yet")
        case ir.Comprehension():
            raise EmitError("array comprehensions are not supported yet")
        case ir.Binary(op="^", lhs=lhs, rhs=rhs) if dialect.power is not None:
            return dialect.power(
                emit_expr(lhs, symbols, dialect=dialect),
                emit_expr(rhs, symbols, dialect=dialect),
            )
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            symbol, level = dialect.binary[op]

            def floor(side: ir.Expr, base: int, op: str = op) -> int:
                inner = _unwrap(side)
                wanted = dialect.clarify.get(op, frozenset())
                return _PRIMARY if isinstance(inner, ir.Binary) and inner.op in wanted else base

            left_at = level + (op in _NON_ASSOCIATIVE)
            left = emit_expr(lhs, symbols, minimum=floor(lhs, left_at), dialect=dialect)
            right = emit_expr(rhs, symbols, minimum=floor(rhs, level + 1), dialect=dialect)
            return f"{left} {symbol} {right}"
        case ir.Unary(op="not", operand=operand):
            inner = emit_expr(operand, symbols, minimum=dialect.negation_level, dialect=dialect)
            return f"{dialect.negation}{inner}"
        case ir.Unary(op=op, operand=operand):
            return f"{op}{emit_expr(operand, symbols, minimum=_SIGN, dialect=dialect)}"
        case ir.Call():
            return _call(node, symbols, dialect)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return dialect.conditional(
                emit_expr(condition, symbols, minimum=1, dialect=dialect),
                emit_expr(then, symbols, minimum=1, dialect=dialect),
                emit_expr(otherwise, symbols, minimum=_CONDITIONAL, dialect=dialect),
            )


# --------------------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------------------


_CROSSINGS: Final = frozenset({"<", "<=", ">", ">="})
"""The relations that can be watched. ``==`` on reals is not one of them, deliberately."""

HELD: Final = 0.5
"""Above this, a latch slot counts as holding a true relation.

The slots carry ``1.0`` or ``0.0`` and nothing between, so any threshold in the open
interval would do; what matters is that everyone reading a latch reads it the same way, and
three modules do (this one writes them, :mod:`modelica.sim.solve` iterates on them,
:mod:`modelica.verify` enumerates them).
"""


@dataclass(frozen=True)
class Trigger:
    """A zero crossing the integrator has to stop at, and what it means."""

    condition: str
    """The relation, in Modelica, for reporting."""

    direction: float
    """``1.0`` for a ``when`` branch, which fires only as its condition becomes true;
    ``0.0`` for a relation inside an equation, which is an event whichever way it turns."""

    latch: int | None = None
    """The workspace slot this crossing owns, for a relation inside an equation.

    ``None`` for a ``when`` branch, which reinitialises states instead of holding a value.
    This is the discrete structure of the model, and it is on the *public* record rather
    than buried in the emitter because two things above this line need it: the event
    iteration in :mod:`modelica.sim.solve` has to know which slot went stale, and
    :mod:`modelica.verify` builds the model checker's state out of exactly these slots.
    """

    reinitialises: bool = False
    """Whether acting on this crossing moves the continuous state.

    True for a ``when`` branch with a ``reinit`` in it -- `BouncingBall` turning its velocity
    round -- and false for one that only assigns discrete variables, which `Thermostat` does.
    The distinction is not visible from :attr:`latch`, since both are ``when`` branches and
    both have none, and it is the one that decides whether a caller can differentiate through
    the crossing: a state that moves needs ``d(transition)/dy`` and a discrete variable that
    changes needs nothing, because it changes what the right-hand side *is* rather than where
    the state is.

    `modelica.sim.sensitivity` is what asks. On the public record for the same reason
    :attr:`latch` is: it is a fact about the model's discrete structure, and re-deriving it
    from the ``when`` bodies outside this module would be a second copy.
    """

    switch: int | None = None
    """The state set this crossing moves the run into, for a mode switch.

    Deliberately not a latch. A latch is a question the model keeps asking and this is not
    one: nothing has to be re-decided after a switch, and the event iteration that chases
    stale latches has nothing to chase here, which is why it skips anything whose
    :attr:`latch` is ``None``.
    """

    terminates: bool = False
    """Whether acting on this crossing ends the run.

    True for a ``when`` branch holding ``terminate(...)`` -- the standard Modelica operator
    that successfully ends the analysis at the instant its condition becomes true. On the
    public record beside :attr:`reinitialises` for the same reason: the event loop in
    :mod:`modelica.sim.solve` has to stop when it fires rather than integrate on, and the
    Rust loop is handed the same fact as an array. `BouncingBall` never uses it; a model that
    is only defined up to some condition -- a tank that empties, a decay past a threshold --
    is what it is for.
    """

    message: str = ""
    """The ``terminate`` message, reported as the reason the run stopped. Empty when the
    crossing is not a terminate."""

    at: int | None = None
    """The workspace slot that holds this crossing's instant, for a time event.

    Set for a ``when time >= v`` branch whose ``v`` is a discrete variable, which is what
    ``when sample(start, interval)`` flattens to. ``v`` changes only at events, so the instant
    is known ahead and the integrator steps to it exactly, with no root search. ``None`` for a
    state event.
    """

    rate: float | None = None
    """The derivative of the indicator with respect to ``time``, for a time event.

    Set when the condition reads only ``time``, parameters and discrete variables, and its
    indicator is ``rate * time`` plus a value that changes only at events. The instant is then
    known before the step: `modelica.sim.solve` ends the step there, with no root search inside
    a step that crossed it. ``None`` for a state event, and when :attr:`at` is set.
    """

    def __str__(self) -> str:
        if self.terminates:
            return f"terminate: {self.message}" if self.message else "terminate"
        if self.switch is not None:
            return f"switch to {self.condition}"
        return f"when {self.condition}" if self.direction else f"{self.condition} changed"


@dataclass(frozen=True)
class _Event:
    """One crossing, as an expression to watch and what to do when it is reached."""

    indicator: ir.Expr
    """Positive exactly while the condition holds, so it rises as the condition becomes
    true and falls as it stops being true."""

    trigger: Trigger
    body: tuple[ir.Statement, ...] = ()
    """The ``when`` branch's statements, if it is one."""

    origin: int | None = None
    """The state set whose ``indicators`` this crossing is live in, for a mode switch.

    It reads ``-1`` in every other one: a set the run is not currently using is not a set it
    can leave, and a crossing that fires from nowhere would corrupt the state vector. ``None``
    means the crossing is about the model rather than about the arrangement, so it is watched
    the same way whatever the run is integrating.
    """

    @property
    def latch(self) -> int | None:
        """The workspace slot to flip, for a relation inside an equation."""
        return self.trigger.latch


_HYSTERESIS: Final = 1.2
"""How much better conditioned an alternative state set has to be before the run moves.

Not a knob to tune, a condition for the switch to terminate. Without a margin the two
crossings of a pair sit at the same point facing opposite ways, so leaving a set is
immediately grounds for going back to it and the run chatters where it should pass through.
Applied to the squared pivots, so 1.2 is about five percent on the pivots themselves.
"""


def _better(destination: Mode, origin: Mode) -> ir.Expr:
    """Positive once ``destination`` is the better conditioned of the two.

    The squares, for two reasons. A pivot's sign says nothing about how near singular it is,
    and squaring keeps the comparison smooth exactly where a root finder has to work -- at a
    pivot passing through zero, which is the event this exists to catch.
    """
    if destination.pivot is None or origin.pivot is None:  # pragma: no cover - defensive
        message = "a state set was offered as an alternative without a pivot to compare"
        raise EmitError(message)
    ahead = mul(destination.pivot, destination.pivot)
    behind = mul(origin.pivot, origin.pivot)
    return simplify(sub(ahead, mul(ir.RealLiteral(_HYSTERESIS), behind)))


def block_jacobian(block: Block) -> list[list[ir.Expr]]:
    """``d residual / d unknown``, one row per equation.

    Raises:
        EmitError: An equation has a function with no derivative rule (``delay``). The
            message has the equation and its source position.
    """
    rows: list[list[ir.Expr]] = []
    for equation in block.equations:
        try:
            rows.append([simplify(d_dx(residual(equation), unknown)) for unknown in block.unknowns])
        except DerivativeError as error:
            where = f" at {equation.span}" if equation.span is not None else ""
            raise EmitError(
                f"the equation `{unparse_expr(equation.lhs)} = {unparse_expr(equation.rhs)}`"
                f"{where} is solved with other equations, and it cannot be differentiated:"
                f" {error}"
            ) from error
    return rows


def iterated(block: Block) -> bool:
    """True when the block's Jacobian moves with its unknowns, so Newton is the only way.

    Asked here rather than left inside the code that writes the loop because the answer is
    needed twice: once to choose between a linear solve and an iteration, and once to know
    which unknowns carry a starting guess in the workspace and therefore need one put there
    before a mode that iterates on them is entered.
    """
    return block.assignment is None and any(
        contains(entry, unknown)
        for row in block_jacobian(block)
        for entry in row
        for unknown in block.unknowns
    )


def _named_back(node: ir.Expr, aliases: Mapping[str, ir.Expr]) -> ir.Expr:
    """The expression with every eliminated alias written back by its name, for reporting.

    Alias elimination folds ``probe = T_probe - 273.15`` into every place ``probe`` is read, so
    a ``when probe >= T_drop`` reaches the emitter as ``T_probe + -273.15 >= T_drop`` -- correct,
    and not what the modeller wrote or wants to read in an event list. This walks the condition
    top-down and puts the name back wherever a subtree is exactly an alias's value. Only a
    compound value counts: an alias that is a bare name or a literal (``a = b``) would otherwise
    rename every ``b`` to ``a``, which is a choice the model did not make.
    """
    for name, value in aliases.items():
        if node == value and isinstance(value, (ir.Binary, ir.Unary, ir.Call, ir.IfExpr)):
            return ir.Ref((name,))
    match node:
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _named_back(lhs, aliases), _named_back(rhs, aliases))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _named_back(operand, aliases))
        case ir.Call(name=name, args=args):
            return ir.Call(name, tuple(_named_back(a, aliases) for a in args))
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(
                _named_back(condition, aliases),
                _named_back(then, aliases),
                _named_back(otherwise, aliases),
            )
        case _:
            return node


def _indicator(condition: ir.Expr) -> ir.Expr:
    """Turn a relation into an expression that is positive exactly while it holds."""
    match condition:
        case ir.Binary(op="<" | "<=", lhs=lhs, rhs=rhs):
            return simplify(sub(rhs, lhs))
        case ir.Binary(op=">" | ">=", lhs=lhs, rhs=rhs):
            return simplify(sub(lhs, rhs))
        case _:
            raise EmitError(
                f"a when-condition has to be a relation, not {unparse_expr(condition)!r}"
            )


def _when_indicator(when: ir.When, branch: ir.WhenBranch) -> ir.Expr:
    """`_indicator` of a ``when`` branch; a refusal has the source position of the ``when``."""
    try:
        return _indicator(branch.condition)
    except EmitError as error:
        where = when.span or first_span(branch)
        raise EmitError(f"{error}" + (f" at {where}" if where is not None else "")) from None


def is_terminate(statement: ir.Statement) -> bool:
    """A ``terminate(...)`` call statement in a ``when`` body.

    Public because the Rust code generator drops the same statements from its transition, and
    a second spelling of "is this a terminate?" would be a discrepancy waiting to happen.
    """
    return isinstance(statement, ir.CallStatement) and statement.call.name == "terminate"


def _terminating(body: tuple[ir.Statement, ...]) -> tuple[bool, str]:
    """Whether a ``when`` body ends the run, and the ``terminate`` message it ends with.

    ``terminate("reason")`` flattens to a bare call statement, kept intact so its message
    rides here. The message is a string literal in every well-formed use; anything else, or a
    bare ``terminate()``, leaves the reason empty rather than refused -- the run still stops.
    """
    for statement in body:
        if isinstance(statement, ir.CallStatement) and statement.call.name == "terminate":
            first = statement.call.args[0] if statement.call.args else None
            message = first.value if isinstance(first, ir.StringLiteral) else ""
            return True, message
    return False, ""


def _relations(node: ir.Expr) -> Iterator[ir.Binary]:
    """Every relation in ``node`` whose value has to be frozen between events.

    Not the ones under ``noEvent`` or ``smooth`` -- that is what those are *for*: the
    modeller asserting that the discontinuity is not worth stopping the integrator over.
    A relation's operands are not searched either, since a relation between relations is
    not something Modelica lets you write about reals.
    """
    match node:
        case ir.Call(name=name) if name in _TRANSPARENT:
            return
        case ir.Call(name="homotopy", args=args) if args:
            # Only the actual (first argument) is emitted, so only its relations become events;
            # the simplified branch is discarded and its relations would be indicators nothing reads.
            yield from _relations(args[0])
        case ir.Binary(op=op) if op in _CROSSINGS:
            yield node
        case ir.Binary(lhs=lhs, rhs=rhs):
            yield from _relations(lhs)
            yield from _relations(rhs)
        case ir.Unary(operand=operand):
            yield from _relations(operand)
        case ir.Call(args=args):
            for argument in args:
                yield from _relations(argument)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            yield from _relations(condition)
            yield from _relations(then)
            yield from _relations(otherwise)
        case _:
            return


def _rendered(system: System) -> Iterator[ir.Expr]:
    """The expressions that end up in the generated code, and only those.

    Every mode's blocks, not just the chosen one's. The latch slots have to mean the same
    thing on both sides of a switch, and they would not if each mode counted its own
    relations: the run would come out of the switch reading a latch that was written for a
    relation it no longer has.
    """
    for mode in system.modes:
        for block in mode.blocks:
            if block.assignment is not None:
                yield block.assignment
            else:
                for equation in block.equations:
                    yield equation.lhs
                    yield equation.rhs
    yield from system.aliases.values()


def _remembered(system: System) -> tuple[str, ...]:
    """The variables a ``when`` assigns, which therefore hold their value between events.

    Modelica calls these discrete-time variables (specification 3.x, section 8.3.5): nothing
    in the continuous part determines them, so they are neither states nor block unknowns,
    and causalization leaves them alone. What they are is *memory*, and the workspace is
    where this engine keeps memory -- they already have a slot there, because ``w`` begins
    with one slot per observed variable.

    Read off the ``when`` bodies rather than off the ``discrete`` prefix. A variable declared
    discrete and never assigned has nothing to remember, and one assigned in a ``when`` is
    discrete whether or not the modeller wrote the prefix -- the specification says the
    assignment is what makes it so.
    """
    states = set(system.states)
    found = {
        statement.target.name
        for when in system.whens
        for branch in when.branches
        for statement in branch.body
        if isinstance(statement, ir.Assign)
        and isinstance(statement.target, ir.Ref)
        and statement.target.name not in states
    }
    # A discrete variable an initial equation sets and no `when` changes (a `fixed = false`
    # parameter, a `sample` start that reads one) holds that value for the whole run.
    found |= {
        equation.lhs.name
        for equation in system.initial_equations
        if isinstance(equation.lhs, ir.Ref)
    } & {v.name for v in system.variables if v.variability == "discrete"}
    # A `fixed = false` parameter that an initial equation reads without being its left side
    # (`SaturatingInductor.Ipar`): the initial equations are solved for it.
    found |= {
        name
        for equation in system.initial_equations
        for name in (*names(equation.lhs), *names(equation.rhs))
    } & {v.name for v in system.variables if v.variability == "discrete" and v.fixed is False}
    return tuple(name for name in (v.name for v in system.variables) if name in found)


_RELATIONS: Final = frozenset({"==", "<>", "<", "<=", ">", ">=", "and", "or"})


def _boolean(node: ir.Expr) -> bool:
    """Whether an expression is boolean-valued, and therefore has no tangent."""
    match node:
        case ir.Binary(op=op):
            return op in _RELATIONS
        case ir.Unary(op="not") | ir.BoolLiteral():
            return True
        case ir.IfExpr(then=then, otherwise=otherwise):
            return _boolean(then) and _boolean(otherwise)
        case _:
            return False


def _watched(system: System) -> tuple[ir.Binary, ...]:
    """The relations in the equations, deduplicated, in the order they are first read.

    Relations between constants are left alone: they cannot cross, so watching them would
    hand the integrator a function that never changes sign and cost a slot to say so.
    """
    constant = {variable.name for variable in system.parameters}
    found: dict[ir.Binary, None] = {}
    for expression in _rendered(system):
        for relation in _relations(expression):
            if any(name not in constant for name in names(relation)):
                found.setdefault(relation)
    return tuple(found)


def _pre_names(node: ir.Expr) -> Iterator[str]:
    """The names ``pre`` is applied to inside ``node``."""
    match node:
        case ir.Call(name="pre", args=(ir.Ref() as ref,)):
            yield ref.name
        case ir.Binary(lhs=lhs, rhs=rhs):
            yield from _pre_names(lhs)
            yield from _pre_names(rhs)
        case ir.Unary(operand=operand):
            yield from _pre_names(operand)
        case ir.Call(args=args):
            for argument in args:
                yield from _pre_names(argument)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            for part in (condition, then, otherwise):
                yield from _pre_names(part)
        case _:
            return


def _read_pre(node: ir.Expr, reads: Mapping[str, ir.Expr]) -> ir.Expr:
    """``node`` with each ``pre(x)`` in ``reads`` replaced by its workspace read."""
    match node:
        case ir.Call(name="pre", args=(ir.Ref() as ref,)) if ref.name in reads:
            return reads[ref.name]
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _read_pre(lhs, reads), _read_pre(rhs, reads))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _read_pre(operand, reads))
        case ir.Call(name=name, args=args, named=named):
            return ir.Call(name, tuple(_read_pre(a, reads) for a in args), named)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(
                _read_pre(condition, reads), _read_pre(then, reads), _read_pre(otherwise, reads)
            )
        case _:
            return node


def _calls(node: ir.Expr) -> set[str]:
    """The names of the functions and operators ``node`` calls."""
    match node:
        case ir.Call(name=name, args=args):
            return {name}.union(*(_calls(a) for a in args))
        case ir.Binary(lhs=lhs, rhs=rhs):
            return _calls(lhs) | _calls(rhs)
        case ir.Unary(operand=operand):
            return _calls(operand)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return _calls(condition) | _calls(then) | _calls(otherwise)
        case _:
            return set()


def _simplified(node: ir.Expr) -> ir.Expr:
    """``node`` with each ``homotopy(actual, simplified)`` replaced by its ``simplified``."""
    match node:
        case ir.Call(name="homotopy", args=(_, simple, *_)):
            return _simplified(simple)
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _simplified(lhs), _simplified(rhs))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _simplified(operand))
        case ir.Call(name=name, args=args, named=named):
            return ir.Call(name, tuple(_simplified(a) for a in args), named)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(_simplified(condition), _simplified(then), _simplified(otherwise))
        case _:
            return node


def _simplified_block(block: Block) -> Block:
    """``block`` with every ``homotopy`` read as its ``simplified`` argument."""
    return replace(
        block,
        equations=tuple(ir.Equal(_simplified(e.lhs), _simplified(e.rhs)) for e in block.equations),
        assignment=None if block.assignment is None else _simplified(block.assignment),
        torn=tuple((name, _simplified(value)) for name, value in block.torn),
    )


def _before(node: ir.Expr) -> ir.Expr:
    """``pre(x)`` as ``x``, for differentiating a ``reinit`` with respect to where it came from.

    Inside a ``when`` body ``pre(x)`` *is* the value before the event, which is exactly the
    ``y`` that ``d(transition)/dy`` differentiates against -- so the two are the same variable
    for this purpose and the walk only knows the plain name. `BouncingBall` writes
    ``reinit(v, -e * pre(v))`` and its row of ``H`` is ``-e``, which is only reachable through
    this.

    `Emitter.statement` needs no equivalent, and the reason is worth keeping together with
    this one: at *runtime* the name is already bound to the pre-event value, so rendering
    ``pre(v)`` and rendering ``v`` produce the same line. It is only the tangent walk, which
    matches on node identity, that has to be told.
    """
    match node:
        case ir.Call(name="pre", args=(ir.Ref() as ref,)):
            return ref
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _before(lhs), _before(rhs))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _before(operand))
        case ir.Call(name=name, args=args):
            return ir.Call(name, tuple(_before(argument) for argument in args))
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(_before(condition), _before(then), _before(otherwise))
        case _:
            return node


def _latched(node: ir.Expr, held: Mapping[ir.Expr, ir.Expr]) -> ir.Expr:  # noqa: PLR0911 - one case per node type
    """Replace each watched relation by a read of the value latched at the last event."""
    if not held:
        return node
    if (frozen := held.get(node)) is not None:
        return frozen
    match node:
        case ir.Call(name=name) if name in _TRANSPARENT:
            return node
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _latched(lhs, held), _latched(rhs, held))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _latched(operand, held))
        case ir.Call(name=name, args=args):
            return ir.Call(name, tuple(_latched(argument, held) for argument in args))
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(
                _latched(condition, held), _latched(then, held), _latched(otherwise, held)
            )
        case _:
            return node


# --------------------------------------------------------------------------------------
# The module
# --------------------------------------------------------------------------------------


def _pre_as_start(node: ir.Expr, system: System) -> ir.Expr:  # noqa: PLR0911 - one case per node type
    """``node`` with each ``pre(x)`` as the start value of ``x``, its value before the start."""
    match node:
        case ir.Call(name="pre", args=(ir.Ref() as ref,)):
            if ref.name in system:
                return system[ref.name].start or ir.RealLiteral(0.0)
            return ir.RealLiteral(0.0)
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _pre_as_start(lhs, system), _pre_as_start(rhs, system))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _pre_as_start(operand, system))
        case ir.Call(name=name, args=args):
            return ir.Call(name, tuple(_pre_as_start(a, system) for a in args))
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(
                _pre_as_start(condition, system),
                _pre_as_start(then, system),
                _pre_as_start(otherwise, system),
            )
        case _:
            return node


@dataclass(frozen=True)
class Code:
    """Generated source, plus the layout of every array it expects."""

    name: str
    source: str
    states: tuple[str, ...]
    parameters: tuple[str, ...]
    observed: tuple[str, ...]
    """Every variable the model has, in the order ``observe`` and ``w`` use."""

    events: tuple[Trigger, ...]
    """What each zero-crossing function watches, in indicator order."""

    workspace: int
    """How long ``w`` has to be: one slot per observed variable, then the latches, then
    the mode if there is one to keep."""

    switching: int | None = None
    """The workspace slot holding which state set is in use, or ``None`` for a model with
    only one -- which is most of them, and for those the generated source is unchanged."""

    remembered: tuple[str, ...] = ()
    previous: tuple[int, ...] = ()
    """Workspace slots that hold ``pre(x)`` for a variable no ``when`` assigns.

    ``latch`` writes them; the run calls it again after each event until they stop changing.
    """
    """The discrete-time variables, in `observed` order -- what a ``when`` body assigned and
    the model then carries between events.

    On the public record for the same reason `events` is: this is the *other* half of the
    discrete state. A latch is a cached answer to a question the model can re-ask, so anything
    reading one can repair it; a remembered variable is memory, and nothing outside a ``when``
    can reconstruct it. A caller enumerating the discrete state -- `modelica.verify` is the one
    here -- has to be told which slots those are, and reading them back off the ``when`` bodies
    would be a second copy of `_remembered` living outside this module.

    The slot is `observed.index(name)`, because ``w`` begins with one slot per observed
    variable. Kept as names rather than as slot numbers so that it stays readable next to
    `observed` and cannot disagree with it.
    """

    sensitivity: tuple[str, ...] = ()
    """The parameters ``jacobian_parameters`` differentiates against, in column order."""

    guesses: tuple[int, ...] = ()
    """Workspace slots that hold the starting guess of a Newton block.

    Every function that solves the blocks reads its guess there and writes its solution back.
    `modelica.sim.solve` keeps the guess of the last accepted step, so that a block with
    several solutions stays on the one the trajectory is on.
    """

    sparsity: tuple[tuple[int, ...], ...] = ()
    """`modelica.ir.system.Mode.sparsity` for the chosen mode, carried so a caller holding
    only a `Code` can build the sparse structure ``jacobian_sparse`` fills."""

    start_blocks: tuple[Block, ...] = field(default=(), compare=False, repr=False)
    """The blocks ``initial`` solves the initial equations with (`Emitter.start`), kept so
    a start that is not solved can name their equations (`modelica.sim.diagnose`)."""

    def __str__(self) -> str:
        return self.source


def _function(name: str, arguments: str, body: Iterable[str]) -> str:
    lines = [f"def {name}({arguments}):"]
    lines.extend(f"    {line}" if line else "" for line in body)
    return "\n".join(lines)


# How deep a chain of explicit model equations is inlined into an initial value.
_INLINE_DEPTH = 50


@dataclass
class Emitter:
    # Public since the C backend arrived. It was `_Emitter` while one module used it, and
    # renaming it is the honest half of that change: a second dialect asks it for the same
    # lines, and a leading underscore would have said the opposite.
    system: System
    symbols: dict[str, str] = field(default_factory=dict[str, str])
    slots: dict[str, int] = field(default_factory=dict[str, int])
    observed: tuple[str, ...] = ()
    watched: tuple[ir.Binary, ...] = ()
    held: dict[ir.Expr, ir.Expr] = field(default_factory=dict[ir.Expr, ir.Expr])
    """Each watched relation, mapped to the test on its latch slot that replaces it."""

    walks: dict[tuple[int, tuple[str, ...] | str | None], tuple[list[str], dict[str, str]]] = field(
        default_factory=dict[
            "tuple[int, tuple[str, ...] | str | None]", "tuple[list[str], dict[str, str]]"
        ]
    )
    """The forward-mode walk of each (mode, seeding), computed once.

    Five methods differentiate, and the seeding is the whole of what separates them --
    `differentiate` and `differentiate_sparse` do not even differ in that, so the walk was
    running twice for one answer. It is the expensive half of emitting: at n = 1000 on a
    method-of-lines bar, emit takes 1.8 s against 0.5 s to flatten and causalize.

    Keyed on ``id(mode)`` because a `Mode` carries a `Mapping` and is not hashable, and the
    modes outlive this object anyway. The second half of the key is the seeding: the state
    names, the parameter names, or the string ``"d/dt"`` for the walk along the trajectory,
    whose rows are scalars rather than rows of an identity.
    """

    tangents: dict[str, str] = field(default_factory=dict[str, str])
    """Each variable, mapped to the local holding its row of the tangent."""

    switching: int | None = None
    """The workspace slot holding which state set is in use, when there is a choice."""

    shared: dict[ir.Expr, ir.Ref] = field(default_factory=dict[ir.Expr, "ir.Ref"])
    """Subexpressions this function has already named, and the name each one now reads as."""

    collecting: list[ir.Expr] | None = None
    """Where :meth:`expr` records what it is asked to print, during the first of two passes."""

    prefix: str = "_s"
    """What a named subexpression is called, chosen so it cannot collide with a variable."""

    dialect: Dialect = PYTHON
    """Which language the expressions come out in. The *decisions* are the same either way."""

    observed_jacobian: bool = True
    """Whether to emit ``observe_jacobian``, ``d(observed)/dy`` -- what an estimator calls H.

    It is the largest function in the module: 6,011 lines on a 1000-cell bar, 17 % of the
    whole, because it differentiates *every* variable of the model rather than the state
    derivatives. Nothing in `modelica.sim.solve` calls it, so a run that only wants a
    trajectory pays for it in emit time, in ``compile()`` and in bytes for nothing.

    Default `True`, so a caller who reaches for `Kernel.observe_jacobian` still finds it. It
    is `simulate` that turns it off, because `simulate` builds a kernel nobody else sees.
    """

    sensitivity: tuple[str, ...] = ()
    """Parameters to differentiate against, and the width of the sensitivity rows.

    Empty is the default and emits the two functions as stubs, because a model nobody is
    fitting should not pay for rows it will never read.
    """

    fold: bool = False
    """Burn the parameters in as literals instead of reading them out of ``p``.

    `docs/ideas/backends.md:66`: "Specialisation is a choice, not a policy. Burn the
    parameters in as literals and fold them, or leave them as an argument so that one
    compiled artefact serves a whole sweep. Two compile modes, and the caller picks."

    The array read is not what this saves. What it saves is everything *downstream* of the
    parameter: a comparison against a constant becomes a constant, a branch on it disappears,
    a multiplication by one goes. `simplify` already does all of that; folding is what gives
    it something to work on.
    """

    literals: dict[str, ir.Expr] = field(default_factory=dict[str, "ir.Expr"])
    """Each parameter's value as a literal node, when :attr:`fold` is set. Empty otherwise."""

    started: tuple[tuple[Block, ...], list[tuple[str, ir.Expr]]] | None = None
    """What `start` found, kept so that it is computed once."""

    def __post_init__(self) -> None:
        self.observed = (
            *(variable.name for variable in self.system.variables),
            *self.system.aliases,
        )
        taken = set(_RESERVED)
        self.symbols = {name: _identifier(name, taken) for name in self.observed}
        # A prefix no symbol already starts with, so a named subexpression can never land on
        # a variable's name. `_s0` would do for every model anybody would write, and a model
        # with a variable called `_s0` is exactly the one that would be silently wrong.
        self.prefix = "_s"
        while any(symbol.startswith(self.prefix) for symbol in taken):
            self.prefix = f"_{self.prefix}"
        self.tangents = {name: _identifier(f"$d_{name}", taken) for name in self.observed}
        # `time` is not an observed variable and it needs a tangent row all the same: the
        # `d/dt` seeding in `_walk` carries one for it. Added here rather than there so that
        # every row this emitter can name is named in one place.
        self.tangents["time"] = _identifier("$d_time", taken)
        self.symbols["time"] = "t"
        self.slots = {name: slot for slot, name in enumerate(self.observed)}
        self.remembered = _remembered(self.system)
        self.watched = _watched(self.system)
        # `off = s < 0 or pre(off) and not fire` (the thyristor): `pre(off)` is the value at the
        # last event, kept in `off`'s own workspace slot, which `latch` writes.
        states = set(self.system.states)
        self.pre_reads: dict[str, ir.Expr] = {}
        for expression in _rendered(self.system):
            for name in _pre_names(expression):
                if name in self.pre_reads or name in states or name in self.remembered:
                    continue
                if name not in self.slots:
                    continue
                held = f"$pre{len(self.pre_reads)}"
                self.symbols[held] = f"w[{self.slots[name]}]"
                self.pre_reads[name] = ir.Ref((held,))
        for position, relation in enumerate(self.watched):
            held = f"$relation{position}"  # `$` keeps it out of reach of Modelica names
            self.symbols[held] = f"w[{self.holding(position)}]"
            self.held[relation] = ir.Binary(">", ir.Ref((held,)), ir.RealLiteral(0.5))
        if len(self.system.modes) > 1:
            self.switching = len(self.observed) + len(self.watched)
        if self.fold:
            self.literals = _literal_parameters(self.system)

    def holding(self, position: int) -> int:
        """The workspace slot holding the ``position``-th watched relation."""
        return len(self.observed) + position

    # -- pieces ------------------------------------------------------------------------

    def expr(self, node: ir.Expr, *, minimum: int = _CONDITIONAL) -> str:
        # Latched *first*, and then named. The other order defeats the latch: `_latched`
        # matches a watched relation as a whole node, so naming a subexpression inside one
        # leaves a relation that no longer matches, and it goes back to being re-decided on
        # every evaluation -- which is the exact failure the freezing exists to prevent, and
        # it showed up as `BumpStop` losing 2.3e-8 of a conserved energy.
        node = _latched(node, self.held)
        if self.pre_reads:
            node = _read_pre(node, self.pre_reads)
        if self.literals:
            # Before latching would be wrong: a relation is matched as a whole node, and one
            # whose sides have both folded to constants is a relation with nothing to watch.
            # `_watched` decides what is an event from the *unfolded* system, so folding first
            # would leave the emitter watching a slot no expression reads.
            node = simplify(substitute(node, self.literals))
        if self.collecting is not None:
            self.collecting.append(node)
        if self.shared:
            node = substituted(node, self.shared)
        return emit_expr(node, self.symbols, minimum=minimum, dialect=self.dialect)

    def sharing(self, body: Callable[[], list[str]]) -> list[str]:
        """Emit ``body`` with every twice-written subexpression named once.

        The body is emitted **twice**: once to find out what it prints, and once for real
        with the names in place. That is deliberate, and cheaper than the alternative. Which
        expressions a block prints is decided inside `solve`, `linear` and `newton` -- a
        residual substituted at zero, a Newton block printing its Jacobian, a linear one
        printing neither unchanged -- and predicting that set from outside would mean a
        second copy of those three methods with nothing keeping them in step.

        **Each name is defined immediately before the first line that reads it**, and that
        placement is the whole correctness argument. What this function emits is not one
        expression but a *sequence*: block two reads what block one assigned, and a Newton
        block reads an unknown that only exists inside its own loop. Hoisting a name to the
        top of the function would put it before the assignment it depends on -- silently,
        because the variable exists as a Python local either way, holding whatever the last
        step left in it. That was measured, not reasoned about: it moved `BumpStop`'s
        conserved energy by 2.3e-8 and broke `AtwoodPendulum`'s Jacobian outright.

        Defining a name just before its first use cannot do that. Everything the definition
        reads was read by that line too, so it was already assigned. A name whose first use
        is inside a loop is defined inside the loop and recomputed per iteration, which is
        no worse than the repetition it replaced.
        """
        outer, self.collecting = self.collecting, []
        try:
            body()
            plan = share(self.collecting, self.prefix)
        finally:
            self.collecting = outer
        if not plan:
            return body()
        for name, _ in plan.definitions:
            self.symbols[name] = name
        held, self.shared = self.shared, dict(plan.names)
        try:
            lines = body()
        finally:
            self.shared = held
        # Latest first: inserting `_s1` before `_s0` means `_s1`'s own definition line is in
        # place to count as a use of `_s0`, which is where `_s0` then has to go.
        for name, node in reversed(plan.definitions):
            lines = _define(lines, name, f"{name} = {self.expr(node)}")
        return lines

    def live(self, mode: Mode) -> list[str]:
        """The blocks with every relation read directly, for setting the latches."""
        held, self.held = self.held, {}
        try:
            return [*self.unpack(mode), *self.blocks(mode)]
        finally:
            self.held = held

    def value(self, variable: FlatVariable) -> str:
        """A constant's binding, or its start attribute, or zero."""
        node = variable.binding if variable.binding is not None else variable.start
        return self.expr(node) if node is not None else "0.0"

    def ordered(self) -> list[FlatVariable]:
        """The constants, each after the ones its binding reads."""
        constants = {variable.name: variable for variable in self.system.parameters}
        order: list[FlatVariable] = []
        seen: set[str] = set()

        def visit(name: str) -> None:
            variable = constants.get(name)
            if variable is None or name in seen:
                return
            seen.add(name)
            if variable.binding is not None:
                for other in names(variable.binding):
                    visit(other)
            order.append(variable)

        for name in constants:
            visit(name)
        return order

    def unpack(self, mode: Mode) -> list[str]:
        """Read the parameter and state vectors into locals, in ``mode``'s variables.

        Folded, a parameter is written as its value rather than read out of ``p``. Not for
        the saved array read -- `expr` has already replaced every *use* of it, so these lines
        exist only to keep the name defined for `observe`, which reports parameters like any
        other variable. Writing the literal is what makes that report say what was compiled
        in: a caller who edits ``p`` in folded mode changes nothing, and the observation
        should not claim otherwise.
        """
        return [
            *(
                f"{self.symbols[variable.name]} = "
                + (
                    emit_expr(self.literals[variable.name], {}, dialect=self.dialect)
                    if variable.name in self.literals
                    else f"p[{slot}]"
                )
                for slot, variable in enumerate(self.system.parameters)
            ),
            *(f"{self.symbols[name]} = y[{slot}]" for slot, name in enumerate(mode.states)),
            # A discrete variable is *read* from the workspace and never computed. Nothing
            # in the continuous part determines it: it holds what the last `when` that
            # assigned it left there, which is what Modelica means by discrete-time
            # variability, and what makes a model able to say "the door is open" rather
            # than "the door is open right now because this relation currently holds".
            *(
                f"{self.symbols[name]} = w[{self.slots[name]}]"
                for name in self.remembered
                if name not in mode.states
            ),
        ]

    def solve(self, block: Block) -> list[str]:
        """Compute a block's variables, then the torn ones.

        An assignment, a linear solve or a Newton iteration for what the block still has to
        solve; then the variables tearing moved out of it, which follow by substitution once
        the rest are known.
        """
        if block.assignment is not None:
            return [f"{self.symbols[block.unknowns[0]]} = {self.expr(block.assignment)}"]
        residuals = [residual(equation) for equation in block.equations]
        jacobian = block_jacobian(block)
        lines = (
            self.newton(block, jacobian)
            if iterated(block)
            else (self.linear(block, residuals, jacobian))
        )
        # Recovered after the solve and in order, each one written over the torn unknowns and
        # whatever the earlier ones produced. They are outside the Newton loop on purpose:
        # the residuals already have them folded in, so iterating on them would be computing
        # the same numbers twice per step.
        lines.extend(f"{self.symbols[name]} = {self.expr(value)}" for name, value in block.torn)
        return lines

    def system_lines(
        self,
        block: Block,
        jacobian: list[list[ir.Expr]],
        right: Sequence[ir.Expr],
        indent: str = "",
    ) -> list[str]:
        """Fill ``_A`` and ``_b`` for one linear system, and solve it into ``_x``."""
        size = len(block.unknowns)
        dialect = self.dialect
        lines = [
            f"{indent}{dialect.square('_A', size)}",
            f"{indent}{dialect.column('_b', size)}",
        ]
        for row, entries in enumerate(jacobian):
            lines.extend(
                f"{indent}{dialect.entry('_A', row, column, size)} = {self.expr(entry)}"
                for column, entry in enumerate(entries)
                if entry != ZERO
            )
            lines.append(f"{indent}_b[{row}] = {self.expr(right[row])}")
        lines.append(f"{indent}{dialect.linear_solve('_A', '_b', '_x', size)}")
        return lines

    def linear(
        self, block: Block, residuals: list[ir.Expr], jacobian: list[list[ir.Expr]]
    ) -> list[str]:
        """A block linear in its unknowns: assemble ``J u = -c`` and solve it once."""
        at_zero = dict.fromkeys(block.unknowns, ZERO)
        right = [simplify(substitute(r, at_zero)) for r in residuals]
        if len(block.unknowns) == 1:
            slope, intercept = self.expr(jacobian[0][0]), self.expr(right[0])
            return [f"{self.symbols[block.unknowns[0]]} = -({intercept}) / ({slope})"]
        lines = self.system_lines(block, jacobian, [ir.Unary("-", r) for r in right])
        lines.extend(
            f"{self.symbols[unknown]} = _x[{position}]"
            for position, unknown in enumerate(block.unknowns)
        )
        return lines

    def newton(self, block: Block, jacobian: list[list[ir.Expr]]) -> list[str]:
        """A block that has to be iterated on, starting from the last value it held."""
        guess = [f"{self.symbols[u]} = w[{self.slots[u]}]" for u in block.unknowns]
        keep = [f"w[{self.slots[u]}] = {self.symbols[u]}" for u in block.unknowns]
        return [*guess, *self.iteration(block, jacobian), *keep]

    def iteration(self, block: Block, jacobian: list[list[ir.Expr]]) -> list[str]:
        """Newton on the block; a scalar block that does not converge is bisected.

        A limiter with a large gain (``IdealizedOpAmpLimited``: ``v_out`` is ``V0 * v_in``
        limited to the supply) has slope zero where it is limited, so Newton started there
        jumps between the two limits and never reaches the linear part. The loop keeps the
        last iterate with a negative residual and the last one with a positive residual.
        When the iterations run out and it holds both, and both are finite, it halves that
        bracket instead of returning the last iterate.

        When the iterations run out and every residual had one sign, the solution Newton was
        on has ended (a Schmitt trigger at its threshold: the residual touches zero at no
        point near the guess). The loop then reads the residual at the last iterate plus and
        minus a distance that doubles, `REACHES` times at most, and halves the first pair of
        neighbours with residuals of opposite sign. The last iterate is returned when no
        such pair is found.

        A block with two or more unknowns that does not converge is searched on the line
        between its last two iterates. The iteration stops early when an iterate is within
        `CYCLE` of the one two steps before it. A limiter inside a loop of several unknowns
        (``DifferentialAmplifier``: the op amp's supply is not grounded) leaves Newton
        jumping between two points, one for each limit, and the solution is on the linear
        part between them. The residual vector is projected on its change from the first
        point to the second. When that projection changes sign, the line is halved to where
        it is zero, and Newton runs once more from there. When it does not change sign, or
        the second run does not converge, the last iterate is returned as before.
        """
        residuals = [residual(equation) for equation in block.equations]
        negated = [ir.Unary("-", r) for r in residuals]
        header = f"for _ in range({ITERATIONS}):"
        if len(block.unknowns) == 1:
            name = self.symbols[block.unknowns[0]]
            value = self.expr(residuals[0])
            return [
                "_lo = _hi = None",
                header,
                f"    _res = {value}",
                "    if _res < 0.0:",
                f"        _lo = {name}",
                "    elif _res > 0.0:",
                f"        _hi = {name}",
                f"    _step = -_res / ({self.expr(jacobian[0][0])})",
                f"    {name} = {name} + _step",
                f"    if abs(_step) < {TOLERANCE}:",
                "        break",
                "else:",
                "    if _lo is None or _hi is None:",
                f"        _near = {name}",
                "        _sign = 0.0",
                "        _below = _above = _near",
                "        _reach = 0.5e-6 * max(1.0, abs(_near))",
                "        _lo = _hi = None",
                # One loop, and the residual written once in it: `_define` puts a shared
                # subexpression before the first line that reads it at one indentation, so
                # a second read deeper in the same block would get the value of the first.
                f"        for _k in range({2 * REACHES + 1}):",
                "            if _k % 2 == 1:",
                "                _reach = 2.0 * _reach",
                f"            {name} = _near + (0.0 if _k == 0 else -_reach if _k % 2 else _reach)",
                "            try:",
                f"                _res = {value}",
                "            except (ArithmeticError, ValueError):",
                "                _res = float('nan')",
                "            if _k == 0:",
                "                _sign = _res",
                "                if _sign != _sign or _sign == 0.0:",
                "                    break",
                "                continue",
                "            if _res != _res:",
                "                continue",
                "            if _res * _sign > 0.0:",
                f"                if {name} < _near:",
                f"                    _below = {name}",
                "                else:",
                f"                    _above = {name}",
                "                continue",
                f"            _edge = _below if {name} < _near else _above",
                f"            _lo, _hi = (_edge, {name}) if _sign < 0.0 else ({name}, _edge)",
                "            break",
                f"        {name} = _near",
                "    if _lo is not None and _hi is not None and abs(_hi - _lo) < float('inf'):",
                f"        for _ in range({BISECTIONS}):",
                f"            {name} = 0.5 * (_lo + _hi)",
                f"            _res = {value}",
                "            if _res < 0.0:",
                f"                _lo = {name}",
                "            elif _res > 0.0:",
                f"                _hi = {name}",
                "            else:",
                "                break",
                f"            if abs(_hi - _lo) <= {TOLERANCE} * max(1.0, abs({name})):",
                "                break",
            ]
        unknowns = [self.symbols[u] for u in block.unknowns]
        point = ", ".join(unknowns)
        lines = [
            "for _pass in range(2):",
            "    _was = _two = None",
            "    _done = False",
            f"    {header}",
            *self.system_lines(block, jacobian, negated, indent="        "),
            "        _two = _was",
            f"        _was = ({point},)",
        ]
        lines.extend(f"        {u} = {u} + _x[{position}]" for position, u in enumerate(unknowns))
        lines.extend(
            [
                f"        if np.max(np.abs(_x)) < {TOLERANCE}:",
                "            _done = True",
                "            break",
                # Back on the point of two iterations ago: the cycle will not end.
                "        if _two is not None and max(",
                f"            abs(_a - _b) for _a, _b in zip(({point},), _two)",
                f"        ) <= {CYCLE} * (1.0 + max(abs(_b) for _b in _two)):",
                "            break",
                "    if _done or _pass == 1:",
                "        break",
                f"    _to = ({point},)",
                "    _lo, _hi = 0.0, 1.0",
                "    _first = _along = None",
                # One loop, and the residuals written once in it, for the reason given in
                # the scalar search above.
                f"    for _k in range({BISECTIONS + 2}):",
                "        _s = float(_k) if _k < 2 else 0.5 * (_lo + _hi)",
            ]
        )
        lines.extend(
            f"        {u} = _was[{position}] + _s * (_to[{position}] - _was[{position}])"
            for position, u in enumerate(unknowns)
        )
        lines.append("        try:")
        lines.append(
            "            _r = np.array(["
            + ", ".join(f"float({self.expr(r)})" for r in residuals)
            + "])"
        )
        lines.extend(
            [
                "        except (ArithmeticError, ValueError):",
                "            break",
                "        if _k == 0:",
                "            _first = _r",
                "            continue",
                "        if _k == 1:",
                "            _along = _r - _first",
                "            if not float(_first @ _along) < 0.0 < float(_r @ _along):",
                "                break",
                "            continue",
                "        _side = float(_r @ _along)",
                "        if _side < 0.0:",
                "            _lo = _s",
                "        elif _side > 0.0:",
                "            _hi = _s",
                "        else:",
                "            break",
                f"        if _hi - _lo <= {LINE}:",
                "            break",
            ]
        )
        return lines

    def blocks(self, mode: Mode) -> list[str]:
        lines: list[str] = []
        for block in mode.blocks:
            lines.extend(self.solve(block))
        return lines

    def rebase(self, mode: Mode) -> list[str]:
        """Write the state vector in ``mode``'s variables, indented for a transition.

        Nothing is solved here, and nothing moves. Every state of every mode is an unknown
        of the model, so at this point it has either been read out of ``y`` or computed by
        the blocks the transition just ran: the trajectory stays exactly where it is and
        only the description of it changes, which is why a switch costs no accuracy and
        never leaves the constraint it took index reduction to impose.

        The guesses matter as much as the states. A variable the destination iterates on is
        one the *origin* had no reason to touch, so its workspace slot still holds whatever
        ``initial`` put there -- and for the pendulum that is ``y = 0``, which is exactly
        the value the destination's Newton would divide by. The same argument that makes
        the states free makes the guesses exact: they are in hand, so they are written down.
        """
        lines = [f"    out[{slot}] = {self.symbols[name]}" for slot, name in enumerate(mode.states)]
        lines.extend(
            f"    w[{self.slots[unknown]}] = {self.symbols[unknown]}"
            for block in mode.blocks
            if iterated(block)
            for unknown in block.unknowns
        )
        return lines

    # -- derivatives ---------------------------------------------------------------------

    def combination(self, node: ir.Expr, carried: Mapping[str, str]) -> str | None:
        """``sum_v (d node / d v) . dv``, or ``None`` when nothing ``node`` reads moves.

        ``None`` rather than a string of zeros: a variable whose tangent is structurally zero
        is left out of ``carried`` entirely, so the sums downstream of it get shorter instead
        of longer. In a model of any size most variables do not depend on most states, and
        this is the only thing keeping the emitted source proportional to the sparsity.

        A boolean-valued expression has no tangent and needs none. It is piecewise constant
        between events by construction -- that is what a latched relation *is* -- so its
        derivative with respect to any state is zero everywhere the derivative exists, and
        the one place it does not is a crossing, which this engine handles as an event
        rather than as a slope. Asking ``d_dx`` for it would raise, and raising would be the
        wrong answer to a question with a correct one.
        """
        if _boolean(node):
            return None
        terms: list[str] = []
        for name in dict.fromkeys(names(node)):
            row = carried.get(name)
            if row is None:
                continue
            partial = simplify(d_dx(node, name))
            if partial == ZERO:
                continue
            terms.append(
                row if partial == ONE else f"{self.expr(partial, minimum=_PRODUCT)} * {row}"
            )
        return " + ".join(terms) if terms else None

    def chain(self, unknown: str, node: ir.Expr, carried: dict[str, str]) -> list[str]:
        """The tangent of an explicit assignment: the chain rule, written out."""
        total = self.combination(node, carried)
        if total is None:
            carried.pop(unknown, None)
            return []
        carried[unknown] = row = self.tangents[unknown]
        return [f"{row} = {total}"]

    def implicit(self, block: Block, carried: dict[str, str], width: int) -> list[str]:
        """The tangent of a solved block, without solving it again.

        ``g(u, v) = 0`` differentiates to ``(dg/du) u' = -(dg/dv) v'``, so the tangent is one
        solve against the very matrix the block was solved with, evaluated at the answer. The
        iteration is not differentiated -- its *fixed point* is -- which is what makes this
        exact where a difference quotient over the same block cannot be.
        """
        rows = [self.combination(residual(equation), carried) for equation in block.equations]
        if all(row is None for row in rows):
            for unknown in block.solved:
                carried.pop(unknown, None)
            return []
        jacobian = block_jacobian(block)
        if len(block.unknowns) == 1:
            carried[block.unknowns[0]] = row = self.tangents[block.unknowns[0]]
            single = f"{row} = -({rows[0]}) / ({self.expr(jacobian[0][0])})"
            return [single, *self._torn_tangents(block, carried)]
        size = len(block.unknowns)
        lines = [f"_M = np.zeros(({size}, {size}))", f"_R = np.zeros(({size}, {width}))"]
        for position, entries in enumerate(jacobian):
            lines.extend(
                f"_M[{position}, {column}] = {self.expr(entry)}"
                for column, entry in enumerate(entries)
                if entry != ZERO
            )
            if rows[position] is not None:
                lines.append(f"_R[{position}] = {rows[position]}")
        lines.append("_D = np.linalg.solve(_M, -_R)")
        for position, unknown in enumerate(block.unknowns):
            carried[unknown] = row = self.tangents[unknown]
            lines.append(f"{row} = _D[{position}]")
        return [*lines, *self._torn_tangents(block, carried)]

    def _torn_tangents(self, block: Block, carried: dict[str, str]) -> list[str]:
        """The chain rule over the variables a torn block recovers by substitution.

        Each is an explicit function of the torn unknowns, which have just been given their
        tangents, so this is the same chain rule an ordinary 1x1 assignment gets -- run in
        the order the substitutions were made, because a later one may read an earlier.
        Without it the recovered variables would have no tangent at all, and the Jacobian
        would come out short by exactly the variables tearing moved.
        """
        lines: list[str] = []
        for name, value in block.torn:
            lines.extend(self.chain(name, value, carried))
        return lines

    def tangent(
        self, mode: Mode, seeds: Sequence[str] | None = None, *, along: bool = False
    ) -> tuple[list[str], dict[str, str]]:
        """The walk for one (mode, seeding), from `walks` if it has been asked for before.

        Fresh copies out, every time. Callers *extend* the lines they get back -- the
        gatherers append their own output rows to them -- so handing out the cached list
        itself would let the second caller read the first one's tail.
        """
        key = (id(mode), "d/dt" if along else None if seeds is None else tuple(seeds))
        found = self.walks.get(key)
        if found is None:
            found = self._walk(mode, seeds, along=along)
            self.walks[key] = found
        lines, carried = found
        return list(lines), dict(carried)

    def _walk(
        self, mode: Mode, seeds: Sequence[str] | None = None, *, along: bool = False
    ) -> tuple[list[str], dict[str, str]]:
        """Forward mode over the very blocks the right-hand side runs, and what it reached.

        One row vector per variable rather than one scalar per (variable, state) pair. The
        scalars are quicker for the two-state models in the corpus -- no array to allocate --
        but they put a line in the source for every pair, so a hundred-state model emits a
        hundred times the text and spends its life in the bytecode compiler. The row vectors
        keep the source the size of the model.

        The seed rows and the zero row are module-level constants, read and never written,
        so the only arrays this allocates are the tangents it actually computes. A state
        whose derivative is another state costs nothing at all: its row *is* a row of the
        identity, and it is handed straight to ``out``.

        ``seeds`` is what the rows are seeded from, and defaults to the states. Nothing else
        in this method knows the difference: the walk over the blocks, `chain`, `implicit`
        and the sharing pass are all written in terms of ``carried``, a mapping from a
        variable to the name of its tangent row. Seeding the *parameters* instead is what
        `differentiate_parameters` does, and it is the whole of the change.

        The mapping that comes back says which variables have a tangent at all. A name that
        is missing from it is structurally independent of every state, which is a different
        thing from having a tangent that happens to be zero, and the two callers below both
        turn it into the shared zero row rather than into an allocation.
        """
        seeded = () if along else tuple(mode.states) if seeds is None else tuple(seeds)
        width = 1 if along else len(seeded)
        matrix = "_seed" if seeds is None else "_pseed"
        head = list(self.unpack(mode))
        carried: dict[str, str] = {}
        for slot, name in enumerate(seeded):
            head.append(f"{self.tangents[name]} = {matrix}[{slot}]")
        chained: dict[str, str] = {name: self.tangents[name] for name in seeded}
        if along:
            # The whole schedule first, and then the seeds. Unlike the other five seedings,
            # this one's rows are not constants: a state's `d/dt` *is* its derivative
            # variable, which a block computes. `DrainingTank` found it -- `der_level` was
            # read by the walk before the block that assigns it had run. So the blocks are
            # emitted up front and the walk below skips its own `solve`, which is why this
            # costs no more source than the others rather than twice as much.
            head.extend(self.blocks(mode))
            head.append(f"{self.tangents['time']} = 1.0")
            chained.update(self._along(mode))
        if seeds is not None:
            head.extend(self._derived(chained))

        def body() -> list[str]:
            # Rebuilt from scratch on each pass, because `sharing` runs this twice and the
            # second run is the one whose `carried` the callers read.
            carried.clear()
            carried.update(chained)
            lines: list[str] = []
            for block in mode.blocks:
                if not along:
                    lines.extend(self.solve(block))
                if block.assignment is not None:
                    lines.extend(self.chain(block.unknowns[0], block.assignment, carried))
                else:
                    lines.extend(self.implicit(block, carried, width))
            return lines

        return [*head, *self.sharing(body)], carried

    def _derived(self, chained: dict[str, str]) -> list[str]:
        """Tangent rows for parameters written in terms of other parameters.

        `RoastingMachine` has ``m_dry = m_green * (1 - moisture)`` and the equations read the
        *derived* one. The block walk starts after ``parameters`` has run, so without this the
        chain stops at the seed and the sensitivity to ``m_green`` comes out zero where it is
        not. ``chained`` is extended in place, which is what the caller wants.
        """
        lines: list[str] = []
        for variable in self.ordered():
            if variable.name in chained or variable.binding is None:
                continue
            total = self.combination(variable.binding, chained)
            if total is not None:
                chained[variable.name] = self.tangents[variable.name]
                lines.append(f"{self.tangents[variable.name]} = {total}")
        return lines

    def _along(self, mode: Mode) -> dict[str, str]:
        """The ``d/dt`` seed: time moves at one, every state at its own derivative.

        The third seeding, and the only one whose rows are *scalars*: this walk carries
        ``d/dt`` along the trajectory rather than a row of a Jacobian. The state derivatives
        are what the schedule has already computed, so the seed is an expression rather than a
        row of an identity -- and everything downstream of it is the same `chain`, `implicit`
        and `combination` the other five seedings use.
        """
        return {
            "time": self.tangents["time"],
            **{state: self.symbols[mode.derivative[state]] for state in mode.states},
        }

    def differentiate(self, mode: Mode) -> list[str]:
        """``d(dy)/dy`` -- the Jacobian every implicit solver wants, dense.

        One whole row per state. See `differentiate_sparse` for the other output shape and
        for which models get it.
        """
        lines, carried = self.tangent(mode)
        lines.extend(
            f"out[{slot}] = {carried.get(mode.derivative[state]) or '_null'}"
            for slot, state in enumerate(mode.states)
        )
        return [*lines, "return out"]

    def differentiate_sparse(self, mode: Mode) -> list[str]:
        """The same Jacobian, written as the non-zeros only, in row-major pattern order.

        ``out`` is one flat array of length ``nnz`` rather than ``n`` by ``n``. What fills it
        is `Mode.sparsity`, so the layout is CSR with the pattern's own ``indptr`` -- and the
        caller wraps it without copying, which is what lets `modelica.sim.solve` hand SciPy a
        sparse matrix and get `splu` instead of a dense factorisation.

        What this does *not* fix, and it is worth being exact because the entry that asked
        for it guessed otherwise: the tangent *rows* are still ``n`` wide. Forward mode here
        carries one row vector per variable, seeded from the identity, so the working set is
        ``n`` by ``n`` whatever the output shape is. Narrow rows -- each variable carrying
        only the states it reaches -- is a different design and a much larger change, because
        `combination` would have to align two rows with different supports on every add.
        """
        lines, carried = self.tangent(mode)
        pattern = mode.sparsity
        at = 0
        for slot, state in enumerate(mode.states):
            columns = pattern[slot]
            row = carried.get(mode.derivative[state])
            if columns and row is not None:
                lines.append(f"out[{at}:{at + len(columns)}] = {row}[_pattern[{slot}]]")
            at += len(columns)
        return [*lines, "return out"]

    def differentiate_parameters(self, mode: Mode) -> list[str]:
        """``d(der)/dp`` -- the sensitivity, for the parameters the caller asked about.

        Nobody asked, nothing to write. With no parameters named, ``_pseed`` is ``eye(0)`` and
        every row is ``_pnull`` of width zero, so ``out`` has no elements to fill and the
        honest body is one line. Without this the walk over every block is emitted in full to
        produce an array with no columns in it: 605 lines on a 200-cell bar, and the same
        again for the observed one.

        The same forward mode as `differentiate` with the seed moved: rows start on the
        parameters instead of on the states, and every block downstream carries them the
        same way. Identification and uncertainty propagation are what want this, and both
        want it *exact* -- differencing it costs one evaluation per parameter and puts
        truncation error into the thing being fitted.

        Which parameters is a compile-time choice and not a runtime one, because it sets the
        width of every tangent row in the function. A model with forty parameters asked about
        three emits three columns.
        """
        if not self.sensitivity:
            return ["return out"]
        lines, carried = self.tangent(mode, self.sensitivity)
        lines.extend(
            f"out[{slot}] = {carried.get(mode.derivative[state]) or '_pnull'}"
            for slot, state in enumerate(mode.states)
        )
        return [*lines, "return out"]

    def differentiate_observed_parameters(self, mode: Mode) -> list[str]:
        """``d(observed)/dp``. `differentiate_parameters` read off one step earlier."""
        if not self.sensitivity:
            return ["return out"]
        lines, carried = self.tangent(mode, self.sensitivity)
        lines.extend(
            f"{self.symbols[name]} = {self.expr(node)}"
            for name, node in self.system.aliases.items()
        )
        for name, node in self.system.aliases.items():
            lines.extend(self.chain(name, node, carried))
        lines.extend(
            f"out[{slot}] = {carried.get(name) or '_pnull'}"
            for slot, name in enumerate(self.observed)
        )
        return [*lines, "return out"]

    def differentiate_observed(self, mode: Mode) -> list[str]:
        """``d(observed)/dy`` -- the same walk, read off at the variables instead.

        An estimator needs this and cannot compute it: ``H`` is what maps a state to what a
        sensor sees, and differencing ``observe`` costs one extra evaluation per state and
        injects truncation error straight into the Kalman gain. It is the same forward mode
        as :meth:`differentiate` and it stops one step earlier -- at the variables rather
        than at their derivatives -- so there is no second transformation to keep in step.

        Emitted as ``observe_jacobian`` and not as ``sensitivity``. The word *sensitivity*
        has an owner in this field: it is the derivative with respect to a **parameter**,
        which is what identification and uncertainty propagation ask for. That is the same
        transformation again with a different seed, it will want the name, and taking it
        here for a different derivative would cost more than the shorter word is worth.

        The aliases are differentiated here and not in :meth:`differentiate`, because they
        are exactly what a model is usually observed *through*: ``i``, ``v``, ``lag`` and the
        rest are eliminated before the solver sees them, so a row for them exists nowhere
        else. Their values are emitted beside their tangents, in the order
        :meth:`observe` writes them, so an alias defined over an earlier one still reads.
        """
        lines, carried = self.tangent(mode)
        for name, node in self.system.aliases.items():
            lines.append(f"{self.symbols[name]} = {self.expr(node)}")
            lines.extend(self.chain(name, node, carried))
        lines.extend(
            f"out[{slot}] = {carried.get(name) or '_null'}"
            for slot, name in enumerate(self.observed)
        )
        return [*lines, "return out"]

    # -- functions ---------------------------------------------------------------------

    def dispatch(self, name: str, arguments: str, bodies: Sequence[list[str]]) -> str:
        """One function per state set, and the picker that reads the mode slot.

        With a single set -- which is every model that did not need index reduction -- this
        writes exactly the one function the emitter has always written, so nothing pays for
        a choice it does not have. The picker compares against ``k + 0.5`` rather than
        converting the slot to an integer: ``w`` is a float array.
        """
        if len(bodies) == 1:
            return _function(name, arguments, bodies[0])
        parts = [_function(f"{name}_{k}", arguments, body) for k, body in enumerate(bodies)]
        picker: list[str] = []
        for k in range(len(bodies) - 1):
            picker.append(f"if w[{self.switching}] < {k + 0.5}:")
            picker.append(f"    return {name}_{k}({arguments})")
        picker.append(f"return {name}_{len(bodies) - 1}({arguments})")
        return "\n\n\n".join([*parts, _function(name, arguments, picker)])

    def parameters(self) -> str:
        body = [f"{self.symbols[v.name]} = {self.value(v)}" for v in self.ordered()]
        body.extend(
            f"p[{slot}] = {self.symbols[variable.name]}"
            for slot, variable in enumerate(self.system.parameters)
        )
        return _function("parameters", "p", [*body, "return p"])

    def conditions(self) -> list[tuple[str, ir.Expr]]:
        """The initial equations, as one assignment to a state each, in an order that runs.

        Modelica's initialization is a *system*: the initial equations, the model's own
        equations and every ``fixed = true`` start value are solved together for a consistent
        point. This solves the explicit subset -- an initial equation that already reads
        ``state = expression`` -- and refuses everything else by name.

        That split is the point of the entry this closes. Carrying an initial equation and
        dropping it produced a run that completed, plotted plausibly and was wrong by 21 per
        cent, and the only clue was a comparison against something else. A refusal is worse
        than solving it and better than every alternative.

        Ordered by what each one reads, so ``x = 1; y = x + 1`` runs the right way round, and
        a cycle between two of them is refused rather than resolved by luck.
        """
        # A discrete variable a `when` assigns may be set by an initial equation too:
        # `Blocks.Sources.Pulse` writes `count = integer((time - startTime) / period)`.
        states = set(self.system.states) | set(self.remembered)
        pending: list[tuple[str, ir.Expr]] = []
        implicit: list[ir.Equal] = []
        for equation in self.system.initial_equations:
            match equation:
                # `pre(entryTime) = 0` (Blocks.Logical.Timer): the value a discrete variable
                # holds before the first event, which is the value it starts with here.
                case ir.Equal(lhs=ir.Call(name="pre", args=(ir.Ref() as target,)), rhs=value) if (
                    target.name in self.remembered or target.name in self.pre_reads
                ):
                    # `pre(andCondition.y) = pre_u_start` (the thyristor bridges): `y` is
                    # computed by an equation, and `pre(y)` is read from its workspace slot.
                    pending.append((target.name, value))
                case ir.Equal(lhs=ir.Ref() as target, rhs=value) if target.name in states:
                    pending.append((target.name, value))
                case ir.Equal(lhs=value, rhs=ir.Ref() as target) if target.name in states:
                    pending.append((target.name, value))
                case _:
                    implicit.append(equation)
        return self._ordered(self._at_start(pending, states, implicit))

    def _ordered(self, pending: list[tuple[str, ir.Expr]]) -> list[tuple[str, ir.Expr]]:
        """The initial values, each after the ones it reads. A cycle is refused."""
        ordered: list[tuple[str, ir.Expr]] = []
        placed: set[str] = set()
        # Only another initial equation's target is waited for; a state with no initial
        # equation already holds its start value.
        targets = {name for name, _ in pending}
        while pending:
            ready = [
                (name, value)
                for name, value in pending
                if not any(other in targets and other not in placed for other in names(value))
            ]
            if not ready:
                stuck = ", ".join(sorted(name for name, _ in pending))
                raise EmitError(
                    f"{self.system.name}: these initial equations read each other in a cycle,"
                    f" and solving one is not implemented: {stuck}"
                )
            ordered.extend(ready)
            placed.update(name for name, _ in ready)
            pending = [pair for pair in pending if pair[0] not in placed]
        return ordered

    def start(self) -> tuple[tuple[Block, ...], list[tuple[str, ir.Expr]]]:
        """The blocks that solve the initial equations, then the explicit values after them.

        `conditions` is tried first, and the blocks are then empty. When it refuses, the
        initial equations are solved together with the model equations
        (`modelica.ir.causalize.start_blocks`): an induction machine writes ``is = zeros(3)``
        on currents that the model equations solve in one block. The explicit values that
        are left are the ones of discrete variables.

        Raises:
            EmitError: An initial equation has no unknown left and does not follow from the
                others, or a block of the initial equations cannot be solved.
        """
        if self.started is None:
            try:
                self.started = ((), self.conditions())
            except EmitError:
                self.started = self._solved_start()
        return self.started

    def _solved_start(self) -> tuple[tuple[Block, ...], list[tuple[str, ir.Expr]]]:  # noqa: C901 - one case per kind of initial equation
        system = self.system
        states = set(system.states)
        held = (set(self.remembered) - states) | set(self.pre_reads)
        discrete: list[tuple[str, ir.Expr]] = []
        required: list[ir.Equal] = []
        explicit: dict[str, ir.Equal] = {}

        def solved_with_the_others(equation: ir.Equal) -> None:
            required.append(
                ir.Equal(
                    _pre_as_start(equation.lhs, system),
                    _pre_as_start(equation.rhs, system),
                    equation.span,
                )
            )

        for equation in system.initial_equations:
            match equation:
                case ir.Equal(lhs=ir.Call(name="pre", args=(ir.Ref() as target,)), rhs=value) if (
                    target.name in held
                ):
                    discrete.append((target.name, _pre_as_start(value, system)))
                case ir.Equal(lhs=ir.Ref() as target, rhs=value) if (
                    target.name in self.remembered and target.name not in states
                ):
                    discrete.append((target.name, _pre_as_start(value, system)))
                    if system[target.name].fixed is False:
                        explicit.setdefault(target.name, equation)
                case _:
                    solved_with_the_others(equation)
        # `eta = exp(-T / tau1) - exp(-T / tau2)` (`LightningImpulse`): an explicit value for
        # a `fixed = false` parameter that another initial equation reads. The blocks are
        # solved before the explicit values, so it is solved in them, as an unknown.
        while True:
            read = {name for e in required for name in (*names(e.lhs), *names(e.rhs))}
            moved = [name for name in explicit if name in read]
            if not moved:
                break
            for name in moved:
                solved_with_the_others(explicit.pop(name))
            discrete = [(name, value) for name, value in discrete if name not in moved]
        set_later = {name for name, _ in discrete}
        free = {
            v.name
            for v in system.variables
            if v.variability == "discrete"
            and v.fixed is False
            and v.name in read
            and v.name not in set_later
        }
        optional = [
            ir.Equal(ir.Ref((v.name,)), v.start if v.start is not None else ir.RealLiteral(0.0))
            for v in system.variables
            if v.fixed
            and v.name not in states
            and v.variability == "continuous"
            and v.base_type == "Real"
        ]
        after = {name for _, value in discrete for name in names(value)}
        try:
            blocks, left_over = start_blocks(system, required, optional, free, after)
        except CausalizationError as error:
            raise EmitError(f"the initial equations cannot be solved: {error}") from error
        if left_over:
            equation = left_over[0]
            where = f" at {equation.span}" if equation.span is not None else ""
            raise EmitError(
                f"{system.name}: the initial equations are more than the unknowns at the"
                f" start, and this one does not follow from the others:"
                f" {unparse_expr(equation.lhs)} = {unparse_expr(equation.rhs)}{where}"
            )
        return blocks, self._ordered(discrete)

    def _at_start(  # noqa: C901 - the rewrite is one case per node type
        self,
        pending: list[tuple[str, ir.Expr]],
        states: set[str],
        implicit: Sequence[ir.Equal] = (),
    ) -> list[tuple[str, ir.Expr]]:
        """Each initial value with the explicit model equations inlined and ``pre(x)`` as a start.

        ``ZeroOrderHold`` writes ``ySample = if time >= startTime then u else pre(ySample)``
        under ``when initial()``: ``u`` comes from the model equations, and ``pre(ySample)`` at
        initialization is the start value. A name a block of several unknowns solves is
        refused by name.

        An initial equation that is not an explicit value (``PI.y = PI.y_start``) is solved for
        the one state it reads that no other initial equation sets and that is not
        ``fixed = true``. Zero or several such states are refused by name.

        A ``fixed = true`` start on a continuous variable that is not a state is such an
        equation, ``variable = start``. It is solved the same way when it reads one free
        state, and it is not refused when it reads none or several.
        """
        system = self.system
        targets = {name for name, _ in pending}
        keep = targets | states
        mapping: dict[str, ir.Expr] = {
            name: value for name, value in system.aliases.items() if name not in keep
        }
        for block in system.mode.blocks:
            value = block.assignment
            if len(block.unknowns) == 1 and value is not None and block.unknowns[0] not in keep:
                mapping[block.unknowns[0]] = value
        known = {v.name for v in system.parameters} | keep | {"time"}

        def rewrite(node: ir.Expr, depth: int) -> ir.Expr:  # noqa: PLR0911 - one case per node type
            match node:
                case ir.Call(name="pre", args=(ir.Ref() as ref,)):
                    if ref.name in system:
                        return system[ref.name].start or ir.RealLiteral(0.0)
                    return ir.RealLiteral(0.0)
                case ir.Ref(name=name) if name in mapping and depth < _INLINE_DEPTH:
                    return rewrite(mapping[name], depth + 1)
                case ir.Ref(name=name) if name not in known:
                    raise EmitError(
                        f"{system.name}: an initial equation reads {name!r}, which the model"
                        f" equations solve together with other unknowns, and solving that at"
                        f" the start is not implemented"
                    )
                case ir.Binary(op=op, lhs=lhs, rhs=rhs):
                    return ir.Binary(op, rewrite(lhs, depth), rewrite(rhs, depth))
                case ir.Unary(op=op, operand=operand):
                    return ir.Unary(op, rewrite(operand, depth))
                case ir.Call(name=name, args=args):
                    return ir.Call(name, tuple(rewrite(a, depth) for a in args))
                case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
                    return ir.IfExpr(
                        rewrite(condition, depth), rewrite(then, depth), rewrite(otherwise, depth)
                    )
                case _:
                    return node

        solved = [(name, rewrite(value, 0)) for name, value in pending]
        for equation in implicit:
            difference = rewrite(ir.Binary("-", equation.lhs, equation.rhs), 0)
            candidates = [
                (name, solution)
                for name in dict.fromkeys(names(difference))
                if name in states
                and name not in targets
                and (solution := solve_for(difference, name)) is not None
            ]
            free = [pair for pair in candidates if not system[pair[0]].fixed]
            if len(free) != 1:
                reads = ", ".join(name for name, _ in free) or "none"
                raise EmitError(
                    f"{system.name}: this initial equation is not an explicit value for a state"
                    f" or a discrete variable, and it does not solve for exactly one free state:"
                    f" {unparse_expr(equation.lhs)} = {unparse_expr(equation.rhs)}"
                    f" (free states it reads: {reads})"
                )
            targets.add(free[0][0])
            solved.append(free[0])
        # `wMechanical(fixed = true, start = wNominal)` on a DC machine: the variable is not a
        # state, the rotor inertia's `w` is. The fixed start is the initial equation
        # `wMechanical = wNominal`, solved like the ones above. One that reads no free state
        # says nothing new, and one that reads several is left for a later pass of the loop,
        # when another fixed start has taken one of them.
        waiting: list[ir.Expr] = []
        for variable in system.variables:
            if (
                not variable.fixed
                or variable.name in keep
                or variable.variability != "continuous"
                or variable.base_type != "Real"
            ):
                continue
            start = variable.start if variable.start is not None else ir.RealLiteral(0.0)
            try:
                waiting.append(rewrite(ir.Binary("-", ir.Ref((variable.name,)), start), 0))
            except EmitError:
                continue
        progress = True
        while waiting and progress:
            progress = False
            for difference in tuple(waiting):
                free = [
                    name
                    for name in dict.fromkeys(names(difference))
                    if name in states and name not in targets and not system[name].fixed
                ]
                if len(free) > 1:
                    continue
                waiting.remove(difference)
                solution = solve_for(difference, free[0]) if free else None
                if solution is not None:
                    targets.add(free[0])
                    solved.append((free[0], solution))
                    progress = True
        return solved

    def initial(self) -> str:
        constant = {v.name for v in self.system.parameters}
        body = [
            f"{self.symbols[v.name]} = "
            + (
                emit_expr(self.literals[v.name], {}, dialect=self.dialect)
                if v.name in self.literals
                else f"p[{i}]"
            )
            for i, v in enumerate(self.system.parameters)
        ]
        body.extend(
            f"y[{slot}] = {self.expr(self.system[name].start or ir.RealLiteral(0.0))}"
            for slot, name in enumerate(self.system.states)
        )
        body.extend(
            f"w[{self.slots[name]}] = "
            + (
                self.symbols[name]
                if name in constant
                else self.expr(self.system[name].start or ir.RealLiteral(0.0))
                if name in self.system and self.system[name].start is not None
                else "0.0"
            )
            for name in self.observed
        )
        slots = {name: slot for slot, name in enumerate(self.system.states)}
        blocks, conditions = self.start()
        if blocks:
            body.extend(f"{self.symbols[name]} = y[{slot}]" for name, slot in slots.items())
            body.extend(
                f"{self.symbols[name]} = w[{self.slots[name]}]"
                for name in self.remembered
                if name not in slots
            )
            # Relations are read live, as in the values below.
            held, self.held = self.held, {}
            try:
                for block in blocks:
                    body.extend(self.solve(block))
            finally:
                self.held = held
            for name in (name for block in blocks for name in block.solved):
                if name in slots:
                    body.append(f"y[{slots[name]}] = {self.symbols[name]}")
                body.append(f"w[{self.slots[name]}] = {self.symbols[name]}")
        set_here = {name for name, _ in conditions}
        # A state no initial equation sets holds its start value, and another initial
        # equation may read it (`when initial() then held = x`).
        body.extend(
            f"{self.symbols[name]} = y[{slot}]"
            for name, slot in slots.items()
            if name not in set_here and any(name in names(value) for _, value in conditions)
        )
        # Relations in an initial value are read live: no latch is set before `latch()`.
        held, self.held = self.held, {}
        try:
            values = [(name, self.expr(value)) for name, value in conditions]
        finally:
            self.held = held
        for name, value in values:
            # Both, and in this order. `y` is what the solver integrates from; the workspace
            # slot is what `observe` reports at t = 0, and leaving it holding the `start`
            # attribute would make the first sample of the run disagree with the run.
            body.append(f"{self.symbols[name]} = {value}")
            if name in slots:
                body.append(f"y[{slots[name]}] = {self.symbols[name]}")
            body.append(f"w[{self.slots[name]}] = {self.symbols[name]}")
        if self.switching is not None:
            body.append(f"w[{self.switching}] = 0.0")
        return _function("initial", "t, p, y, w", [*body, "return y"])

    def latches(self) -> str:
        """Freeze each watched relation at whatever it says at the initial point.

        The blocks are evaluated with the relations read directly here, and only here:
        there is no previous event to inherit a value from, so the live answer *is* the
        latched one.
        """
        mode = self.system.mode
        body = self.simplified_start(mode)
        if self.watched or self.pre_reads or body:
            body.extend(self.live(mode))
        body.extend(
            f"w[{self.holding(position)}] = 1.0 if {emit_expr(relation, self.symbols)} else 0.0"
            for position, relation in enumerate(self.watched)
        )
        # After every read: the value now is what `pre` reads until the next event.
        body.extend(
            f"w[{self.slots[name]}] = float({self.symbols[name]})" for name in self.pre_reads
        )
        return _function("latch", "t, y, p, w", [*body, "return w"])

    def simplified_start(self, mode: Mode) -> list[str]:
        """Solve the blocks with each ``homotopy`` as its ``simplified``, and keep the guesses.

        ``homotopy(actual, simplified)`` names the solution the start has to be on when the
        actual equations have several (a Schmitt trigger with ``simplified = vns`` starts at
        the lower limit). The simplified solution becomes the starting guess of each Newton
        block, and the actual equations are then solved from it. Nothing is emitted for a
        model without ``homotopy``.
        """
        simple = [_simplified_block(block) for block in mode.blocks]
        if simple == list(mode.blocks):
            return []
        held, self.held = self.held, {}
        try:
            lines = self.unpack(mode)
            for block, actual in zip(simple, mode.blocks, strict=True):
                lines.extend(self.solve(block))
                if iterated(actual):
                    lines.extend(f"w[{self.slots[u]}] = {self.symbols[u]}" for u in actual.unknowns)
        finally:
            self.held = held
        return lines

    def remember(self) -> str:
        """Store each ``pre(x)`` slot from the values after an event, relations held.

        `latch` re-decides every relation live, which is right at the start and wrong after an
        event: there the transition has already set each latch, on the side its crossing left.
        """
        mode = self.system.mode
        body = [*self.unpack(mode), *self.blocks(mode)]
        body.extend(
            f"w[{self.slots[name]}] = float({self.symbols[name]})" for name in self.pre_reads
        )
        return _function("remember", "t, y, p, w", [*body, "return w"])

    def rhs(self, mode: Mode) -> list[str]:
        body = [*self.unpack(mode), *self.sharing(lambda: self.blocks(mode))]
        body.extend(
            f"dy[{slot}] = {self.symbols[mode.derivative[state]]}"
            for slot, state in enumerate(mode.states)
        )
        return [*body, "return dy"]

    def observe(self, mode: Mode) -> list[str]:
        body = [*self.unpack(mode), *self.blocks(mode)]
        body.extend(
            f"{self.symbols[name]} = {self.expr(node)}"
            for name, node in self.system.aliases.items()
        )
        body.extend(
            f"out[{slot}] = {self.symbols[name]}" for slot, name in enumerate(self.observed)
        )
        return [*body, "return out"]

    def events(self) -> tuple[_Event, ...]:
        """Every crossing to watch: ``when`` branches, then relations, then the switches."""
        branches = [
            _Event(
                indicator=_when_indicator(when, branch),
                trigger=Trigger(
                    unparse_expr(_named_back(branch.condition, self.system.aliases)),
                    1.0,
                    reinitialises=any(
                        isinstance(statement, ir.Reinit) for statement in branch.body
                    ),
                    terminates=_terminating(branch.body)[0],
                    message=_terminating(branch.body)[1],
                    at=self.time_event(branch.condition),
                    rate=(
                        None
                        if self.time_event(branch.condition) is not None
                        else self.time_rate(branch.condition)
                    ),
                ),
                body=branch.body,
            )
            for when in self.system.whens
            for branch in when.branches
        ]
        crossings = [
            _Event(
                indicator=_indicator(relation),
                trigger=Trigger(
                    unparse_expr(_named_back(relation, self.system.aliases)),
                    0.0,
                    self.holding(position),
                    rate=self.time_rate(relation),
                ),
            )
            for position, relation in enumerate(self.watched)
        ]
        return (*branches, *crossings, *self.switches())

    def time_event(self, condition: ir.Expr) -> int | None:
        """The workspace slot of ``v`` when ``condition`` is ``time >= v`` with ``v`` discrete."""
        if not (
            isinstance(condition, ir.Binary)
            and condition.op == ">="
            and isinstance(condition.lhs, ir.Ref)
            and condition.lhs.name == "time"
            and isinstance(condition.rhs, ir.Ref)
        ):
            return None
        name = condition.rhs.name
        if name not in self.system or self.system[name].variability != "discrete":
            return None
        return self.slots.get(name)

    def time_rate(self, condition: ir.Expr) -> float | None:
        """`Trigger.rate` of ``condition``: None unless only ``time`` moves it between events."""
        if not isinstance(condition, ir.Binary) or condition.op not in {"<", "<=", ">", ">="}:
            return None
        if _calls(condition) - {"pre"}:
            # ``mod(time, T) < w`` differentiates to a constant and is not a line: it jumps.
            return None
        for name in names(condition):
            if name == "time":
                continue
            if name not in self.system or self.system[name].variability not in {
                "parameter",
                "constant",
                "discrete",
            }:
                return None
        slope = simplify(d_dx(_indicator(condition), "time"))
        if isinstance(slope, (ir.RealLiteral, ir.IntLiteral)) and slope.value:
            return float(slope.value)
        return None

    def switches(self) -> list[_Event]:
        """One crossing per ordered pair of state sets: leave this one for that one.

        Pairwise rather than one crossing per set watching the best of the others, because
        a pair compares with a single smooth expression and a maximum does not -- and
        because the set being moved *into* has to be named when the crossing is written,
        not worked out when it fires.
        """
        modes = self.system.modes
        found: list[_Event] = []
        for origin, leaving in enumerate(modes):
            for destination, entering in enumerate(modes):
                if destination == origin:
                    continue
                named = f"({', '.join(entering.states)})"
                found.append(
                    _Event(
                        indicator=_better(entering, leaving),
                        trigger=Trigger(named, 1.0, switch=destination),
                        origin=origin,
                    )
                )
        return found

    def indicators(self, position: int, mode: Mode, events: tuple[_Event, ...]) -> list[str]:
        body = [*self.unpack(mode), *(self.blocks(mode) if events else [])]
        for k, event in enumerate(events):
            live = event.origin in (None, position)
            body.append(f"z[{k}] = {self.expr(event.indicator) if live else '-1.0'}")
        return [*body, "return z"]

    def differentiate_indicators(
        self, position: int, mode: Mode, events: tuple[_Event, ...]
    ) -> list[str]:
        """``d(z)/dy`` -- how each crossing function moves when the state does.

        The row an event-crossing sensitivity needs. When a parameter moves, a crossing
        happens at a different time, and ``dt*/dp = -(g_y S) / (g_t + g_y f)`` -- so ``g_y``
        is this, and nothing emitted it before. `13-08-2026-forward-sensitivity-refuses-a-model-with-events`
        is the entry.

        The same forward-mode walk as `differentiate`, gathered one step further out.
        `differentiate` reads the carried rows at the state derivatives; this reads them at
        the *indicator expressions*, which are not variables, so it goes through
        `combination` the way `chain` does for an explicit assignment.

        A row is `_null` in exactly two cases and they are different. A crossing over
        ``time`` alone -- ``time < 66.7``, eight of `RoastingMachine`'s nine -- has no state
        in it, so ``g_y`` is genuinely zero and its crossing time does not move when a
        parameter does. A crossing that is not live in this mode already reads ``-1.0`` in
        `indicators`, and a constant has no tangent either.
        """
        if not events:
            return ["return out"]
        lines, carried = self.tangent(mode)
        for k, event in enumerate(events):
            live = event.origin in (None, position)
            total = self.combination(event.indicator, carried) if live else None
            lines.append(f"out[{k}] = {total or '_null'}")
        return [*lines, "return out"]

    def indicator_slope(self, position: int, mode: Mode, events: tuple[_Event, ...]) -> list[str]:
        """``dg/dt`` along the trajectory, one scalar per crossing function.

        The denominator of ``dt*/dp = -(g_y S) / (g_t + g_y f)``, as one quantity rather than
        as ``g_t`` and ``g_y f`` separately -- they are two walks for a number that is one.

        The obvious cheaper route does not exist and the register says why: ``d_dt`` of an
        indicator introduces ``der(v)`` for variables that are not states, and `Pendulum` is
        the case -- ``x`` is solved from the constraint, so the schedule computes it and never
        computes its derivative. Recovering that is the chain rule through the blocks, which
        is this walk.

        Zero for a crossing that is not live in this mode, matching `indicators`, where it
        reads a constant ``-1.0``.
        """
        if not events:
            return ["return out"]
        lines, carried = self.tangent(mode, along=True)
        for k, event in enumerate(events):
            live = event.origin in (None, position)
            total = self.combination(event.indicator, carried) if live else None
            lines.append(f"out[{k}] = {total or '0.0'}")
        return [*lines, "return out"]

    def statement(self, statement: ir.Statement, states: Mapping[str, int]) -> str:
        """One line of a ``when`` body: a state reinitialised, or a discrete variable set.

        ``pre(n)`` needs no special handling here and that is not an accident. The name is
        already bound, by :meth:`unpack`, to the workspace slot -- which holds the value
        from *before* this event, because ``transition`` is called with the pre-event
        workspace. So ``n = pre(n) + 1`` emits ``w[k] = n + 1`` where ``n`` is the old
        value, which is exactly the counter the modeller wrote.
        """
        match statement:
            case ir.Reinit(target=target, value=value) if target.name in states:
                return f"    out[{states[target.name]}] = {self.expr(value)}"
            case ir.Reinit(target=target):
                raise EmitError(f"reinit({target.name}) -- only a state can be reinitialised")
            case ir.Assign(target=ir.Ref(name=name), value=value) if name in self.remembered:
                return f"    w[{self.slots[name]}] = {self.expr(value)}"
            case ir.Assign(target=ir.Ref(name=name)) if name in states:
                raise EmitError(
                    f"{name} is a continuous state, so a when-clause must "
                    f"reinit({name}, ...) rather than assign it"
                )
            case ir.Assign(target=ir.Ref(name=name)):
                raise EmitError(
                    f"{name} is assigned in a when-clause but is not discrete; "
                    f"declare it `discrete` so that it holds its value between events"
                )
            case _:
                raise EmitError(f"no translation for {statement!r} inside a when-clause")

    def transition(self, position: int, mode: Mode, events: tuple[_Event, ...]) -> list[str]:
        """What one event does: a branch's statements, a latch flipping, or a switch."""
        states = {name: slot for slot, name in enumerate(mode.states)}
        body = [*self.unpack(mode), *(self.blocks(mode) if events else []), "out[:] = y"]
        for k, event in enumerate(events):
            # A `terminate(...)` moves no state; the event loop stops the run when its crossing
            # fires (`Trigger.terminates`), so it contributes no line to the transition.
            lines = [self.statement(s, states) for s in event.body if not is_terminate(s)]
            if event.latch is not None:
                lines.append(f"    w[{event.latch}] = 1.0 - w[{event.latch}]")
            if (moving := event.trigger.switch) is not None and event.origin == position:
                lines.extend(self.rebase(self.system.modes[moving]))
                lines.append(f"    w[{self.switching}] = {float(moving)}")
            body.append(f"if event == {k}:")
            body.extend(lines or ["    pass"])
        return [*body, "return out"]

    def differentiate_transition(
        self, position: int, mode: Mode, events: tuple[_Event, ...]
    ) -> list[str]:
        """``d(transition)/dy`` -- how a reinitialised state depends on where it came from.

        The last term an event-crossing sensitivity needs. Across a crossing
        ``S+ = H S- + (H f- - f+) dt*/dp``, and ``H`` is this: the identity everywhere except
        the rows a ``reinit`` writes, where it is the tangent of what the ``reinit`` assigns.
        `BouncingBall`'s ``reinit(v, -e * v)`` gives a diagonal of ``-e`` in ``v``'s row and
        ones elsewhere.

        The identity is the *right* default rather than a convenience. A ``when`` that only
        assigns discrete variables leaves every state where it was -- `Thermostat` is that --
        and a state no branch mentions is untouched whatever else the branch does. So the rows
        this fills are exactly the `ir.Reinit` targets and nothing else has to be enumerated.

        The same forward-mode walk again, gathered at the reinit expressions instead of at the
        state derivatives, which is the sixth place `tangent` is read.
        """
        del position  # the rows are the same in every mode; only `transition` dispatches
        states = {name: slot for slot, name in enumerate(mode.states)}
        lines, carried = self.tangent(mode)
        body = [*lines, "out[:] = _seed"]
        for k, event in enumerate(events):
            rows = [
                f"    out[{states[statement.target.name]}] = "
                f"{self.combination(_before(statement.value), carried) or '_null'}"
                for statement in event.body
                if isinstance(statement, ir.Reinit) and statement.target.name in states
            ]
            body.append(f"if event == {k}:")
            body.extend(rows or ["    pass"])
        return [*body, "return out"]

    def differentiate_transition_parameters(
        self, position: int, mode: Mode, events: tuple[_Event, ...]
    ) -> list[str]:
        """``d(transition)/dp`` -- how a reset depends on the parameters directly.

        `BouncingBall`'s ``reinit(v, -e * pre(v))`` is the case, and it is the one that shows
        why this is not optional. Differentiating that run with respect to ``g`` needs only
        `differentiate_transition`, because ``g`` is nowhere in the reset; with respect to
        ``e`` the answer is wrong by a factor of one -- the whole sensitivity -- because ``e``
        appears *only* there. Measured before this existed: 5.5e-10 for ``g`` and 1.0 for
        ``e``.

        So the jump across a crossing is ``S+ = H S- + dh/dp + (H f- - f+) dt*/dp``, and this
        is ``dh/dp``. Zero everywhere a reset does not mention a differentiated parameter,
        which is most of them.
        """
        del position  # the rows are the same in every mode; only `transition` dispatches
        if not self.sensitivity:
            return ["return out"]
        states = {name: slot for slot, name in enumerate(mode.states)}
        lines, carried = self.tangent(mode, self.sensitivity)
        body = [*lines, "out[:] = 0.0"]
        for k, event in enumerate(events):
            rows = [
                f"    out[{states[statement.target.name]}] = "
                f"{self.combination(_before(statement.value), carried) or '_pnull'}"
                for statement in event.body
                if isinstance(statement, ir.Reinit) and statement.target.name in states
            ]
            body.append(f"if event == {k}:")
            body.extend(rows or ["    pass"])
        return [*body, "return out"]

    def code(self) -> Code:
        events = self.events()
        modes = self.system.modes
        width = len(self.system.states)
        parts = [
            "import numpy as np",
            (
                f"_seed = np.eye({width})\n_null = np.zeros({width})"
                f"\n_pattern = {_pattern(self.system)}"
                f"\n_pseed = np.eye({len(self.sensitivity)})"
                f"\n_pnull = np.zeros({len(self.sensitivity)})"
            ),
            self.parameters(),
            self.initial(),
            self.latches(),
            *([self.remember()] if self.pre_reads else []),
            self.dispatch("rhs", "t, y, p, w, dy", [self.rhs(m) for m in modes]),
            self.dispatch("jacobian", "t, y, p, w, out", [self.differentiate(m) for m in modes]),
            self.dispatch(
                "jacobian_sparse",
                "t, y, p, w, out",
                [self.differentiate_sparse(m) for m in modes],
            ),
            self.dispatch("observe", "t, y, p, w, out", [self.observe(m) for m in modes]),
            self.dispatch(
                "jacobian_parameters",
                "t, y, p, w, out",
                [self.differentiate_parameters(m) for m in modes],
            ),
            self.dispatch(
                "observe_jacobian_parameters",
                "t, y, p, w, out",
                [self.differentiate_observed_parameters(m) for m in modes],
            ),
            *(
                [
                    self.dispatch(
                        "observe_jacobian",
                        "t, y, p, w, out",
                        [self.differentiate_observed(m) for m in modes],
                    )
                ]
                if self.observed_jacobian
                else []
            ),
            self.dispatch(
                "indicators",
                "t, y, p, w, z",
                [self.indicators(k, m, events) for k, m in enumerate(modes)],
            ),
            self.dispatch(
                "indicator_jacobian",
                "t, y, p, w, out",
                [self.differentiate_indicators(k, m, events) for k, m in enumerate(modes)],
            ),
            self.dispatch(
                "indicator_slope",
                "t, y, p, w, out",
                [self.indicator_slope(k, m, events) for k, m in enumerate(modes)],
            ),
            self.dispatch(
                "transition_jacobian",
                "event, t, y, p, w, out",
                [self.differentiate_transition(k, m, events) for k, m in enumerate(modes)],
            ),
            self.dispatch(
                "transition_jacobian_parameters",
                "event, t, y, p, w, out",
                [
                    self.differentiate_transition_parameters(k, m, events)
                    for k, m in enumerate(modes)
                ],
            ),
            self.dispatch(
                "transition",
                "event, t, y, p, w, out",
                [self.transition(k, m, events) for k, m in enumerate(modes)],
            ),
        ]
        return Code(
            name=self.system.name,
            source="\n\n\n".join(parts) + "\n",
            states=self.system.states,
            parameters=tuple(v.name for v in self.system.parameters),
            observed=self.observed,
            events=tuple(event.trigger for event in events),
            remembered=self.remembered,
            previous=tuple(self.slots[name] for name in self.pre_reads),
            workspace=len(self.observed) + len(self.watched) + (0 if self.switching is None else 1),
            switching=self.switching,
            guesses=tuple(
                dict.fromkeys(
                    self.slots[unknown]
                    for mode in self.system.modes
                    for block in mode.blocks
                    if iterated(block)
                    for unknown in block.unknowns
                )
            ),
            sparsity=self.system.mode.sparsity,
            sensitivity=self.sensitivity,
            start_blocks=self.start()[0],
        )


def settings(system: System, values: Mapping[str, float] | None = None) -> dict[str, Value]:
    """Every parameter's value, with ``values`` overriding what the model wrote.

    Evaluated in dependency order, because a parameter may be written in terms of others --
    `RoastingMachine`'s ``m_dry = m_green * (1 - moisture)`` is the case. The order is the one
    `Emitter.ordered` already computes for the emitted ``parameters`` function, so the two
    cannot disagree about what a parameter is worth.

    That order is the whole reason overriding is a function and not an array write. Setting
    ``m_green`` by poking the parameter vector after the fact leaves ``m_dry`` holding a value
    computed from the old one -- a model that is *nearly* the one the caller asked for, which
    is worse than one that refuses. Overriding here means every parameter downstream of the
    change is recomputed from it.

    A parameter this cannot evaluate is an error and not a silent pass-through.
    """
    given = dict(values or {})
    known = {variable.name for variable in system.parameters}
    for name in given:
        if name not in known:
            close = difflib.get_close_matches(name, sorted(known), n=3)
            hint = f"; did you mean {', '.join(close)}?" if close else ""
            message = f"{system.name} has no parameter {name!r}{hint}"
            raise EmitError(message)
    environment: dict[str, Value] = {}
    for variable in Emitter(system).ordered():
        if variable.name in given:
            environment[variable.name] = given[variable.name]
            continue
        node = variable.binding if variable.binding is not None else variable.start
        if node is None:
            environment[variable.name] = 0.0
            continue
        try:
            environment[variable.name] = evaluate(node, environment)
        except EvaluationError as error:
            message = f"cannot evaluate {variable.name!r}: {error}"
            raise EmitError(message) from error
    return environment


def _pattern(system: System) -> str:
    """The sparsity, as the module-level index arrays ``jacobian_sparse`` gathers with.

    One array per row, built once at import. `out[a:b] = row[_pattern[i]]` is a gather and a
    slice store -- one line per row of the Jacobian, whatever the row's width.
    """
    rows = ", ".join(
        f"np.array({list(columns)}, dtype=np.intp)" for columns in system.mode.sparsity
    )
    return f"({rows},)" if rows else "()"


def _literal_parameters(system: System) -> dict[str, ir.Expr]:
    """Every parameter's value as a literal node, for the folded compile mode."""
    try:
        environment = settings(system)
    except EmitError as error:
        message = f"cannot fold: {error}"
        raise EmitError(message) from error
    return {name: _as_literal(value) for name, value in environment.items()}


def _as_literal(value: Value) -> ir.Expr:
    """A computed parameter value, back as the node kind it came from.

    An `IntLiteral` where the value is a whole number and not a float, because
    `RoastingMachine`'s burner schedule divides by one and `HeatBar` sizes an array with one:
    a parameter's type survives folding or the folded model is not the same model.
    """
    if isinstance(value, bool):
        return ir.BoolLiteral(value)
    if isinstance(value, int):
        return ir.IntLiteral(value)
    if isinstance(value, str):
        return ir.StringLiteral(value)
    return ir.RealLiteral(float(value))


def emit(
    system: System,
    *,
    fold: bool = False,
    sensitivity: Sequence[str] = (),
    observed_jacobian: bool = True,
) -> Code:
    """Write ``system`` out as a Python module, ready to be compiled.

    ``fold`` picks the compile mode. The default leaves the parameters as an argument, so one
    artefact serves a whole sweep; ``fold=True`` burns their values in as literals and lets
    `simplify` fold everything downstream of them.
    """
    known = {v.name for v in system.parameters}
    for name in sensitivity:
        if name not in known:
            message = f"{system.name} has no parameter {name!r} to differentiate against"
            raise EmitError(message)
    return Emitter(
        system,
        fold=fold,
        sensitivity=tuple(sensitivity),
        observed_jacobian=observed_jacobian,
    ).code()
