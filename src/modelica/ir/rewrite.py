"""Walking and rewriting expressions: the three things every pass wants.

:func:`names` asks what an expression depends on -- the incidence information matching and
sorting are built from. :func:`substitute` replaces variables by expressions, which is what
alias elimination and symbolic solving both reduce to. :func:`solve_for` isolates one
variable, when the expression lets it.

They live here rather than in each pass because getting the traversal wrong is easy and
getting it wrong in three places is easier.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from typing import TYPE_CHECKING

from modelica.ir import nodes as ir
from modelica.ir.derive import ONE, ZERO, DerivativeError, d_dx, div, neg, simplify, sub

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

__all__ = [
    "contains",
    "first_span",
    "isolated",
    "names",
    "residual",
    "solve_for",
    "substitute",
]

MINUS_ONE = ir.RealLiteral(-1.0)
"""The slope of ``rest - name`` in ``name``. Exact, and the sign is the whole point."""


def residual(equation: ir.Equal) -> ir.Expr:
    """The equation as the expression that has to be zero."""
    return simplify(sub(equation.lhs, equation.rhs))


def names(node: ir.Expr) -> Iterator[str]:
    """Every variable name ``node`` reads, with repeats, in reading order."""
    match node:
        case ir.Ref():
            yield node.name
        case ir.Binary(lhs=lhs, rhs=rhs):
            yield from names(lhs)
            yield from names(rhs)
        case ir.Unary(operand=operand):
            yield from names(operand)
        case ir.Call(args=args):
            for arg in args:
                yield from names(arg)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            yield from names(condition)
            yield from names(then)
            yield from names(otherwise)
        case _:
            return


def contains(node: ir.Expr, name: str) -> bool:  # noqa: PLR0911 -- one case per node type
    """Whether ``name`` is read in ``node`` -- but ``pre(name)`` does not count.

    ``pre(x)`` is the value of ``x`` at the previous event, a known in the current phase, not a
    reference to the current unknown. So ``y = pre(y) and u < a`` has ``y`` alone on the left, and
    :func:`isolated` can read it off as an assignment -- the boolean right-hand side is never
    differentiated, which it could not be. Counting the ``pre(y)`` as ``y`` would send it down the
    linear-solve path instead, where a boolean ``or`` has no derivative.
    """
    match node:
        case ir.Call(name="pre"):
            return False
        case ir.Ref(parts=parts):
            return ".".join(parts) == name
        case ir.Binary(lhs=lhs, rhs=rhs):
            return contains(lhs, name) or contains(rhs, name)
        case ir.Unary(operand=operand):
            return contains(operand, name)
        case ir.Call(args=args):
            return any(contains(argument, name) for argument in args)
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return contains(condition, name) or contains(then, name) or contains(otherwise, name)
        case _:
            return False


def substitute(node: ir.Expr, mapping: Mapping[str, ir.Expr]) -> ir.Expr:  # noqa: PLR0911 - one case per node type
    """Replace each variable named in ``mapping`` by its expression.

    One pass, not to a fixed point: a mapping that maps a name to an expression containing
    that same name would otherwise loop forever, and the callers here resolve their chains
    before substituting rather than relying on repetition to do it.
    """
    if not mapping:
        return node
    match node:
        case ir.Ref():
            return mapping.get(node.name, node)
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, substitute(lhs, mapping), substitute(rhs, mapping))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, substitute(operand, mapping))
        case ir.Call(name=name, args=args):
            return ir.Call(name, tuple(substitute(a, mapping) for a in args))
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(
                substitute(condition, mapping),
                substitute(then, mapping),
                substitute(otherwise, mapping),
            )
        case _:
            return node


def isolated(residual: ir.Expr, name: str) -> tuple[ir.Expr, ir.Expr] | None:
    """``name - rest`` or ``rest - name``, when ``rest`` does not mention ``name``.

    The answer is ``rest``, and no derivative is taken to find it. That is worth a special
    case for two reasons. It is the commonest shape in any model -- one side of the equation
    is the variable being defined -- so the general path spends a differentiation and two
    simplifications on an answer that was already written down. And it is the *only* path
    for an equation whose other side has no derivative at all: ``hot = x > 0.5`` is a
    perfectly ordinary Modelica equation, and asking what a ``>`` differentiates to is
    asking the wrong question about it.
    """
    match residual:
        case ir.Binary(op="-", lhs=ir.Ref(parts=parts), rhs=rest) if ".".join(parts) == name:
            return (rest, ONE) if not contains(rest, name) else None
        case ir.Binary(op="-", lhs=rest, rhs=ir.Ref(parts=parts)) if ".".join(parts) == name:
            return (rest, MINUS_ONE) if not contains(rest, name) else None
        case _:
            return None


def solve_for(residual: ir.Expr, name: str) -> ir.Expr | None:
    """Solve ``residual = 0`` for ``name``, or return ``None`` if it does not come out.

    Two paths. If ``name`` stands alone on one side, the answer is the other side and
    nothing is differentiated -- see :func:`_isolated`. Otherwise only the linear case is
    attempted, which is the case that matters: a block the solver would otherwise have to
    iterate on becomes a single assignment. Linearity is decided by differentiating -- if
    ``d residual / d name`` still mentions ``name``, the residual was not linear in it --
    and the answer is then the schoolbook ``-b/a`` with ``b = residual`` evaluated at
    ``name = 0``.
    """
    direct = isolated(residual, name)
    if direct is not None:
        return direct[0]
    try:
        slope = simplify(d_dx(residual, name))
    except DerivativeError:
        # `off = s < 0` does not come out for `s`: the relation has no slope to divide by.
        return None
    if slope == ZERO or contains(slope, name):
        return None
    intercept = simplify(substitute(residual, {name: ZERO}))
    return simplify(neg(div(intercept, slope)))


def first_span(node: object) -> ir.Span | None:
    """The first source position in ``node``: its own, or that of the first part that has one.

    A statement or a ``when`` has no position of its own. The first name it reads has one,
    and that is the line an error message points at. None when ``node`` came from Python.
    """
    span = getattr(node, "span", None)
    if isinstance(span, ir.Span):
        return span
    if isinstance(node, tuple):
        parts: tuple[object, ...] = node  # pyright: ignore[reportUnknownVariableType]
    elif is_dataclass(node) and not isinstance(node, type):
        parts = tuple(getattr(node, field.name) for field in fields(node))
    else:
        return None
    for part in parts:
        found = first_span(part)
        if found is not None:
            return found
    return None
