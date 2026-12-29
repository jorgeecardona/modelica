"""Turning a set of equations into a computation.

A flat model says what is true. It does not say what to compute from what, and for an
acausal language that gap is the whole problem: ``r.v = r.R * r.i`` is a statement about
three numbers, not an instruction. Causalization closes the gap in four passes.

**Naming derivatives.** ``der(x)`` becomes an ordinary variable ``der_x``. After this the
model is algebraic, and every later pass gets to be ignorant of calculus.

**Alias elimination.** Connection equations generate enormous numbers of relations of the
form ``a = ±b + k`` -- three flanges bolted together are three names for one position.
Substituting them away is not an optimisation. Without it ``damper.s_rel`` and ``mass.s``
look like independent states and the model comes out one index too high.

**Index reduction** (Pantelides). Some models constrain their states: the pendulum's
``x^2 + y^2 = L^2`` says the two positions are really one. Such a system has no solution
for the highest derivatives until some equations are differentiated. Pantelides finds
which ones by asking, repeatedly, for a matching that assigns every equation a variable of
top order; where it fails it has found exactly the subset to differentiate.

**Matching and sorting.** A maximum matching of equations to unknowns decides who computes
what. The variables left over are the states -- integrate them and everything else follows.
Tarjan's algorithm on the resulting dependency graph then sorts the equations, and its
strongly connected components are precisely the algebraic loops.

Dummy derivatives need no separate pass here. A "dummy" is what the literature calls a
derivative variable that got matched as an ordinary unknown instead of being integrated,
and the matching produces them without being told to.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import combinations
from math import comb
from typing import TYPE_CHECKING

from modelica.ir import nodes as ir
from modelica.ir.derive import (
    ONE,
    ZERO,
    DerivativeError,
    add,
    d_dt,
    d_dx,
    der_name,
    div,
    mul,
    neg,
    simplify,
)
from modelica.ir.evaluate import EvaluationError, Value, evaluate
from modelica.ir.flat import FlatVariable
from modelica.ir.rewrite import (
    contains,
    first_span,
    isolated,
    names,
    residual,
    solve_for,
    substitute,
)
from modelica.ir.system import ArrayBlock, Block, Mode, System
from modelica.lang.unparse import unparse_equation

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Sequence

    from modelica.ir.flat import FlatModel

__all__ = ["CausalizationError", "causalize", "start_blocks"]

# How many times index reduction may differentiate before we call it a runaway. Real
# models need a handful; anything past this is a bug in the model or in this file.
_BUDGET = 500

# How deep one equation may be differentiated. The differentiation depth of a chain is the
# index of the subsystem it belongs to, and a real DAE is index one to three (a constrained
# multibody model, the worst of them, is three). A chain that goes far past this never
# resolves: the subsystem is over-determined, and each further derivative only doubles the
# size of an already-large expression. Stopping here reports that -- as :data:`_BUDGET` does
# for a broad over-determination -- before the expressions explode, rather than after minutes
# of building them. The margin over a real model's index is wide, so a well-posed one never
# meets it.
_MAX_DEPTH = 12


class CausalizationError(Exception):
    """A model that cannot be arranged into a computation, and why."""


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------


def _ref(name: str) -> ir.Ref:
    return ir.Ref(tuple(name.split(".")))


class _Declared(Mapping[str, Value]):
    """The declared value of each parameter, evaluated when it is read.

    A parameter may be written in terms of others, so reading one evaluates the ones its
    binding reads. A name that is not a parameter, has no value, or is read by its own
    binding raises ``KeyError``.
    """

    def __init__(self, variables: Mapping[str, FlatVariable], done: dict[str, Value]) -> None:
        self.variables = variables
        self.done = done
        self.active: set[str] = set()

    def __getitem__(self, name: str) -> Value:
        if name in self.done:
            return self.done[name]
        variable = self.variables.get(name)
        if variable is None or not variable.is_constant or name in self.active:
            raise KeyError(name)
        node = variable.binding if variable.binding is not None else variable.start
        if node is None:
            raise KeyError(name)
        self.active.add(name)
        try:
            value = evaluate(node, self)
        except EvaluationError:
            raise KeyError(name) from None
        finally:
            self.active.discard(name)
        self.done[name] = value
        return value

    def __iter__(self) -> Iterator[str]:
        return iter(self.variables)

    def __len__(self) -> int:
        return len(self.variables)


def _number(node: ir.Expr) -> float | None:
    match node:
        case ir.RealLiteral(value=value):
            return value
        case ir.IntLiteral(value=value):
            return float(value)
        case _:
            return None


def _unique(items: Iterable[str]) -> Iterator[str]:
    seen: set[str] = set()
    for item in items:
        if item not in seen:
            seen.add(item)
            yield item


def _apply_to(equation: ir.Equal, mapping: Mapping[str, ir.Expr]) -> ir.Equal:
    """Alias elimination, which rewrites what an equation *says* but not which one it is."""
    return ir.Equal(
        simplify(substitute(equation.lhs, mapping)),
        simplify(substitute(equation.rhs, mapping)),
        equation.span,
    )


# --------------------------------------------------------------------------------------
# The working state -- one mutable object threaded through the passes
# --------------------------------------------------------------------------------------


@dataclass
class _Work:
    """Everything the passes rewrite, kept in one place so they can be read side by side.

    ``derivative`` and ``integral`` are inverses, and both are needed: matching asks "does
    this variable have a derivative?" (may it be a state?) and "is this variable somebody's
    derivative?" (how high does its chain reach?), and neither question answers the other.
    """

    name: str
    equations: list[ir.Equal]
    variables: dict[str, FlatVariable] = field(default_factory=dict[str, FlatVariable])
    order: dict[str, int] = field(default_factory=dict[str, int])
    derivative: dict[str, str] = field(default_factory=dict[str, str])
    integral: dict[str, str] = field(default_factory=dict[str, str])
    aliases: dict[str, ir.Expr] = field(default_factory=dict[str, ir.Expr])
    parent: dict[int, int] = field(default_factory=dict[int, int])
    differentiated: dict[int, int] = field(default_factory=dict[int, int])
    depth: dict[int, int] = field(default_factory=dict[int, int])
    counter: int = 0
    # The constant names, maintained as they are declared and forgotten rather than rescanned.
    # `_differentiate` asks for them once per differentiated equation, and index reduction runs
    # thousands of those on a stiff singular model; rebuilding the set from every variable each
    # time was more than half of causalizing one -- 1495 rescans of the whole variable table. All
    # of `variables` moves through `declare`/`forget`, so keeping the set here cannot fall behind.
    _constants: set[str] = field(default_factory=set[str])
    # The declared value of each parameter `worth` has read.
    _worth: dict[str, Value] = field(default_factory=dict[str, Value])
    _constants_frozen: frozenset[str] | None = field(default=None)
    # `still()`, dropped when a constant or a discrete variable is declared or forgotten.
    _still: frozenset[str] | None = field(default=None)
    # `incidence` by equation object, with the equation kept so its id stays its own. Cleared
    # whenever a variable is declared or forgotten, since that changes what is unknown.
    _incidence: dict[int, tuple[ir.Equal, list[str]]] = field(
        default_factory=dict[int, tuple[ir.Equal, list[str]]]
    )
    # Every name an equation reads, by equation object. Unlike `_incidence` it does not depend on
    # which variables are declared, so it is never cleared; alias elimination asks it once per
    # equation per elimination to rewrite only the equations that read the eliminated name.
    _reads: dict[int, tuple[ir.Equal, frozenset[str]]] = field(
        default_factory=dict[int, tuple[ir.Equal, frozenset[str]]]
    )

    def declare(self, variable: FlatVariable) -> None:
        self._incidence.clear()
        if (
            self._still is None
            or variable.is_constant
            or variable.variability == "discrete"
            or variable.name in self._still
        ):
            self._still = None
        self.variables[variable.name] = variable
        self.order[variable.name] = self.counter
        self.counter += 1
        # Symmetric so a redeclare that flips is_constant cannot leave a stale name behind.
        if variable.is_constant:
            self._constants.add(variable.name)
            self._constants_frozen = None
        elif variable.name in self._constants:
            self._constants.discard(variable.name)
            self._constants_frozen = None

    def forget(self, name: str) -> None:
        self._incidence.clear()
        if self._still is not None and name in self._still:
            self._still = None
        self.variables.pop(name, None)
        self.order.pop(name, None)
        if name in self._constants:
            self._constants.discard(name)
            self._constants_frozen = None

    def is_unknown(self, name: str) -> bool:
        """A continuous variable this stage has to solve for.

        Parameters and constants are data; inputs come from outside; discrete variables are
        assigned by ``when`` clauses. All of them count as known here.
        """
        variable = self.variables.get(name)
        return (
            variable is not None
            and variable.variability == "continuous"
            and variable.causality != "input"
        )

    def worth(self, node: ir.Expr) -> float | None:
        """The value of ``node`` at the declared values of the parameters it reads.

        None when ``node`` reads a name that is not a parameter, or a parameter whose value
        cannot be evaluated here.
        """
        try:
            value = evaluate(node, _Declared(self.variables, self._worth))
        except (EvaluationError, ArithmeticError, ValueError):
            return None
        return float(value) if isinstance(value, (int, float)) else None

    def constants(self) -> frozenset[str]:
        if self._constants_frozen is None:
            self._constants_frozen = frozenset(self._constants)
        return self._constants_frozen

    def still(self) -> frozenset[str]:
        """The names with a time derivative of zero: the constants and the discrete variables.

        A discrete variable changes only at an event. A ``fixed = false`` parameter that an
        initial equation determines is one (`DemonstrateLightning`: ``tau1``).
        """
        if self._still is None:
            self._still = self.constants() | {
                name for name, v in self.variables.items() if v.variability == "discrete"
            }
        return self._still

    def incidence(self, index: int) -> list[str]:
        """The unknowns equation ``index`` reads, in first-seen order. A new list each call."""
        equation = self.equations[index]
        cached = self._incidence.get(id(equation))
        if cached is None or cached[0] is not equation:
            reads = _unique([*names(equation.lhs), *names(equation.rhs)])
            cached = (equation, [name for name in reads if self.is_unknown(name)])
            self._incidence[id(equation)] = cached
        return list(cached[1])

    def reads(self, equation: ir.Equal) -> frozenset[str]:
        """Every name ``equation`` reads, unknown or not."""
        cached = self._reads.get(id(equation))
        if cached is None or cached[0] is not equation:
            cached = (equation, frozenset((*names(equation.lhs), *names(equation.rhs))))
            self._reads[id(equation)] = cached
        return cached[1]

    def chain(self, name: str) -> Iterator[str]:
        """``name``, then what it is the derivative of, and so on down to the state.

        Bounded by the names already seen rather than by trust. ``integral`` is meant to be a
        forest and `_permits` is what keeps it one, but the two eliminations of

            der(x0) = x2;
            der(x2) = x0;

        used to make ``x2`` the derivative of ``x0`` and then ``x0`` the derivative of
        ``x2``, and the unbounded version of this walk never came back -- a three-equation
        linear ODE that hung the compiler. A walk that stops is a wrong answer somebody can
        read; a walk that does not is a process nobody can debug.
        """
        seen: set[str] = set()
        while name not in seen:
            seen.add(name)
            yield name
            base = self.integral.get(name)
            if base is None:
                return
            name = base

    def level(self, name: str) -> int:
        """How many times ``name`` has been differentiated: ``der_der_x`` is 2."""
        return sum(1 for _ in self.chain(name)) - 1


# --------------------------------------------------------------------------------------
# Pass 1 -- der(x) becomes a variable
# --------------------------------------------------------------------------------------


def _ensure_derivative(work: _Work, name: str) -> str:
    """The variable standing for ``der(name)``, declaring it the first time it is asked for.

    The answer is not always ``der_name``: alias elimination may already have discovered
    that some variable the modeller named is this derivative, and that name wins.
    """
    existing = work.derivative.get(name)
    if existing is not None:
        return existing
    base = work.variables.get(name)
    if base is None:
        raise CausalizationError(f"{work.name}: der() of undeclared {name!r}")
    if base.is_constant:
        raise CausalizationError(f"{work.name}: der() of the {base.variability} {name!r}")
    created = der_name(name)
    work.declare(
        FlatVariable(name=created, base_type=base.base_type, comment=f"derivative of {name}")
    )
    work.derivative[name] = created
    work.integral[created] = name
    return created


def _name_derivatives(node: ir.Expr, work: _Work) -> ir.Expr:
    """Rewrite every ``der(v)`` in ``node`` as a reference to the variable standing for it."""
    match node:
        case ir.Call(name="der", args=args):
            (argument,) = args
            # der() may wrap another der(): a second derivative written directly, der(der(x)). Name
            # the inner one first so it becomes the variable der_x, then this der is der(der_x) ->
            # der_der_x -- the same chain index reduction builds when it differentiates an equation
            # twice, so the modeller may write it out instead of introducing v = der(x) by hand.
            inner = _name_derivatives(argument, work)
            if not isinstance(inner, ir.Ref):
                raise CausalizationError(f"{work.name}: der() needs a variable, got {argument!r}")
            return _ref(_ensure_derivative(work, inner.name))
        case ir.Binary(op=op, lhs=lhs, rhs=rhs):
            return ir.Binary(op, _name_derivatives(lhs, work), _name_derivatives(rhs, work))
        case ir.Unary(op=op, operand=operand):
            return ir.Unary(op, _name_derivatives(operand, work))
        case ir.Call(name=name, args=args):
            return ir.Call(name, tuple(_name_derivatives(a, work) for a in args))
        case ir.IfExpr(condition=condition, then=then, otherwise=otherwise):
            return ir.IfExpr(
                _name_derivatives(condition, work),
                _name_derivatives(then, work),
                _name_derivatives(otherwise, work),
            )
        case _:
            return node


def _named(equation: ir.Equal, work: _Work) -> ir.Equal:
    return ir.Equal(
        _name_derivatives(equation.lhs, work),
        _name_derivatives(equation.rhs, work),
        equation.span,
    )


def _start(flat: FlatModel) -> _Work:
    work = _Work(name=flat.name, equations=[])
    for variable in flat.variables:
        work.declare(variable)
    work.equations = [_named(equation, work) for equation in flat.equations]
    work.depth = dict.fromkeys(range(len(work.equations)), 0)
    return work


# --------------------------------------------------------------------------------------
# Pass 2 -- alias elimination
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Affine:
    """``sum(coefficients * unknowns) + offset = 0``, with the offset free of unknowns."""

    unknowns: tuple[str, ...]
    coefficients: tuple[ir.Expr, ...]
    offset: ir.Expr


@dataclass(frozen=True)
class _Elimination:
    victim: str
    replacement: ir.Expr
    extra: tuple[tuple[str, ir.Expr], ...] = ()
    derivative_of: tuple[str, str] | None = None

    def mapping(self) -> dict[str, ir.Expr]:
        return {self.victim: self.replacement, **dict(self.extra)}


def _affine(work: _Work, equation: ir.Equal) -> _Affine | None:  # noqa: PLR0911 - one exit per way to give up
    """Read ``equation`` as an affine relation between at most two unknowns, or give up.

    The gradient with respect to the unknowns has to be free of unknowns -- that is what
    affine means, and it is why ``u1 * u2`` is rejected while ``k * u1 + u2`` is not.
    """
    expression = residual(equation)
    appearing = [name for name in _unique(names(expression)) if work.is_unknown(name)]
    # An alias has at most two unknowns. Three or more names rule it out before any
    # derivative: on a grid model that is every cell. A name that cancels (``x - x + y``)
    # is then missed, which leaves a larger system, never a wrong one.
    if not appearing or len(appearing) > 2:  # noqa: PLR2004 - two is the alias case
        return None
    unknowns: list[str] = []
    coefficients: list[ir.Expr] = []
    for name in appearing:
        try:
            coefficient = simplify(d_dx(expression, name))
        except DerivativeError:
            return None
        if any(work.is_unknown(other) for other in names(coefficient)):
            return None
        # A coefficient that folds to zero means the variable cancelled out; it is not
        # really in this equation, and pretending otherwise would reject the equation.
        if _number(coefficient) == 0:
            continue
        unknowns.append(name)
        coefficients.append(coefficient)
        # A third unknown already rules the equation out: stop before differentiating the
        # rest, which on a grid model is most of the work.
        if len(unknowns) > 2:  # noqa: PLR2004 - two is the alias case
            return None
    if not unknowns:
        return None
    # Only the unknowns with a slope are set to zero. A name whose slope is zero but which is
    # still there -- `b` in `y = if b then 1 else 0`, a condition held fixed by `d_dx` -- stays
    # in the offset, so the check below refuses the equation instead of folding `b` to 0.
    offset = simplify(substitute(expression, dict.fromkeys(unknowns, ZERO)))
    if any(work.is_unknown(name) for name in names(offset)):
        return None
    return _Affine(tuple(unknowns), tuple(coefficients), offset)


def _keep(work: _Work, name: str) -> int:
    """How much we want to keep ``name`` rather than substitute it away.

    A variable the modeller pinned with ``fixed = true`` is a state they asked for by name,
    an output is part of the model's interface, and a ``start`` value is a hint that
    somebody cares. A derivative variable this stage invented is the natural thing to lose.
    """
    variable = work.variables[name]
    score = 0
    if variable.fixed:
        score += 8
    if variable.causality == "output":
        score += 4
    if variable.start is not None:
        score += 2
    if name in work.integral:
        score -= 1
    return score


def _rank(work: _Work, name: str) -> tuple[int, int, int]:
    """Sort key for elimination: smallest goes first. Deep names lose to shallow ones."""
    return (_keep(work, name), -name.count("."), -work.order[name])


def _permits(work: _Work, victim: str, other: str, ratio: float, shift: ir.Expr) -> bool:
    """Whether ``victim`` may be replaced by ``ratio * other + shift``."""
    # Nothing may be defined in terms of its own derivative, or a derivative in terms of the
    # thing it differentiates. `der(x) = -x` is an affine relation between two unknowns like
    # any other, and read as one it invites `x := -der_x` -- which does not eliminate a
    # variable, it deletes the equation of motion and leaves `x` to be found from a
    # derivative that is now defined by nothing. Index reduction then differentiates in
    # search of the missing equation and reports the model as structurally singular, which
    # is a true statement about what alias elimination left behind and a false one about the
    # model. The `fixed` guard below used to hide this: the corpus writes `fixed = true` on
    # every state, and that alone was refusing the substitution for an unrelated reason.
    if work.derivative.get(victim) == other or work.integral.get(victim) == other:
        return False
    if work.variables[victim].fixed:
        return False
    if victim in work.integral:
        # Replacing der(x) by another variable renames x's derivative, so `other` joins the
        # chain that `x` is at the bottom of. If `other` is *already* on that chain, joining
        # it closes a loop: `der(x0) = x2` makes x2 the derivative of x0, and `der(x2) = x0`
        # then offers to make x0 the derivative of x2. Both substitutions are individually
        # reasonable and together they make `integral` cyclic, which used to hang
        # `_Work.level` on a three-equation linear ODE. The check above catches the one-step
        # version of this and stops one hop short of the two-step one.
        base = work.integral[victim]
        if other in work.chain(base):
            return False
        # A name is all we have, so a scaled or shifted derivative has nowhere to live.
        return ratio == 1.0 and shift == ZERO and other not in work.integral
    derivative = work.derivative.get(victim)
    # A second derivative of the victim would be left with no first derivative to follow.
    return derivative is None or derivative not in work.derivative


def _solo(work: _Work, affine: _Affine) -> _Elimination | None:
    """One unknown against a constant: the variable has a value."""
    (name,) = affine.unknowns
    if name in work.integral or name in work.derivative or work.variables[name].fixed:
        return None
    return _Elimination(name, simplify(neg(div(affine.offset, affine.coefficients[0]))))


def _pair(work: _Work, affine: _Affine) -> _Elimination | None:
    """Two unknowns with unit coefficients: ``a = ±b + k``, the shape connections make."""
    options: list[tuple[tuple[int, int, int], str, str, float, ir.Expr]] = []
    for position in (0, 1):
        victim, other = affine.unknowns[position], affine.unknowns[1 - position]
        mine, theirs = (
            _number(c) for c in (affine.coefficients[position], affine.coefficients[1 - position])
        )
        if mine is None or theirs is None or abs(mine) != 1 or abs(theirs) != 1:
            return None
        ratio = -theirs / mine
        shift = simplify(neg(div(affine.offset, affine.coefficients[position])))
        if _permits(work, victim, other, ratio, shift):
            options.append((_rank(work, victim), victim, other, ratio, shift))
    if not options:
        return None
    _, victim, other, ratio, shift = min(options)

    replacement = simplify(add(mul(ir.RealLiteral(ratio), _ref(other)), shift))
    derivative_of = (work.integral[victim], other) if victim in work.integral else None
    extra: tuple[tuple[str, ir.Expr], ...] = ()
    if victim in work.derivative:
        target = _ensure_derivative(work, other)
        extra = ((work.derivative[victim], mul(ir.RealLiteral(ratio), _ref(target))),)
    return _Elimination(victim, replacement, extra, derivative_of)


def _eliminate(
    work: _Work, index: int, elimination: _Elimination, *, everything: bool = True
) -> None:
    """Drop one equation and the variables it let us stop carrying.

    ``everything=False`` rewrites only the equations and aliases that read a name being replaced.
    That is the same result once every equation has been through `simplify` once, which the first
    elimination does, because `simplify` of a simplified expression is itself; it turns a rewrite
    of every equation per elimination into a rewrite of the few that mention the victim.
    """
    mapping = elimination.mapping()
    victims = frozenset(mapping)

    def touched(equation: ir.Equal) -> bool:
        return everything or not victims.isdisjoint(work.reads(equation))

    work.equations = [
        _apply_to(equation, mapping) if touched(equation) else equation
        for position, equation in enumerate(work.equations)
        if position != index
    ]
    work.aliases = {
        name: (
            simplify(substitute(value, mapping))
            if everything or not victims.isdisjoint(names(value))
            else value
        )
        for name, value in work.aliases.items()
    }
    work.aliases.update(mapping)
    for name in mapping:
        work.forget(name)
        base = work.integral.pop(name, None)
        if base is not None and work.derivative.get(base) == name:
            del work.derivative[base]
        derivative = work.derivative.pop(name, None)
        if derivative is not None:
            work.integral.pop(derivative, None)
    if elimination.derivative_of is not None:
        base, replacement = elimination.derivative_of
        work.derivative[base] = replacement
        work.integral[replacement] = base


def _eliminate_aliases(work: _Work) -> None:
    """Substitute away every ``a = ±b + k`` the model contains, to a fixed point."""
    first = True
    while True:
        for index, equation in enumerate(work.equations):
            affine = _affine(work, equation)
            if affine is None:
                continue
            found = _solo(work, affine) if len(affine.unknowns) == 1 else _pair(work, affine)
            if found is None:
                continue
            _eliminate(work, index, found, everything=first)
            first = False
            break
        else:
            return


# --------------------------------------------------------------------------------------
# Pass 3 -- index reduction
# --------------------------------------------------------------------------------------


def _differentiate(work: _Work, index: int) -> int:
    """Append ``d/dt`` of equation ``index``, or return the one already appended."""
    existing = work.differentiated.get(index)
    if existing is not None:
        return existing
    equation = work.equations[index]
    constants = work.still()
    try:
        derived = ir.Equal(d_dt(equation.lhs, constants), d_dt(equation.rhs, constants))
    except DerivativeError as error:
        raise CausalizationError(
            f"{work.name}: the equation `{_show(equation)}`{_where(equation)} cannot be"
            f" differentiated: {error}"
        ) from error
    work.equations.append(_named(ir.Equal(simplify(derived.lhs), simplify(derived.rhs)), work))
    position = len(work.equations) - 1
    work.differentiated[index] = position
    work.parent[position] = index
    work.depth[position] = work.depth[index] + 1
    return position


def _reach(
    work: _Work,
    equation: int,
    assign: dict[str, int],
    variables: set[str],
    equations: set[int],
) -> bool:
    """Pantelides' augmenting search, over variables of top differentiation order only.

    Colouring is the point: when the search fails, ``variables`` and ``equations`` hold
    exactly the subsystem that has more equations than top-order variables, which is
    exactly what has to be differentiated.
    """
    equations.add(equation)
    eligible = [name for name in work.incidence(equation) if name not in work.derivative]
    for name in eligible:
        if name not in assign:
            assign[name] = equation
            return True
    for name in eligible:
        if name in variables:
            continue
        variables.add(name)
        if _reach(work, assign[name], assign, variables, equations):
            assign[name] = equation
            return True
    return False


def _show(equation: ir.Equal) -> str:
    """One equation as Modelica source, for an error message a modeller can act on.

    The raw IR repr names every node type and is unreadable; ``der(x) = -k * x`` is what the
    modeller wrote, and is what points at the equation to remove.
    """
    return " ".join(line.strip() for line in unparse_equation(equation)).rstrip(";")


def _where(equation: ir.Equal) -> str:
    """`` at Motor.mo:12:5`` for an equation read from a file, and nothing for one from Python."""
    span = equation.span or first_span(equation)
    return f" at {span}" if span is not None else ""


def _reduce_index(work: _Work) -> None:
    """Differentiate equations until every one of them can be assigned a top-order variable."""
    assign: dict[str, int] = {}
    budget = _BUDGET
    for start in range(len(work.equations)):
        index = start
        while True:
            if work.depth[index] > _MAX_DEPTH:
                # This chain has been differentiated past any real model's index without ever
                # leaving a variable to solve for: the subsystem is over-determined or singular,
                # the same condition the budget guards against, caught here before a derivative
                # of a derivative doubles a large expression into an unusable one.
                raise CausalizationError(
                    f"{work.name}: no way to solve equation `{_show(work.equations[start])}`"
                    f"{_where(work.equations[start])} -- "
                    f"differentiating it more than {_MAX_DEPTH} times never left it a variable to "
                    "compute. The model is over-determined (an extra or duplicate equation) or "
                    "structurally singular; check that the number of equations matches the number "
                    "of unknowns."
                )
            variables: set[str] = set()
            equations: set[int] = set()
            if _reach(work, index, assign, variables, equations):
                break
            budget -= 1
            if budget <= 0:
                # Pantelides differentiates an equation until it can be solved for a top-order
                # variable, and terminates only when the model is structurally well-posed. Running
                # out of budget means it never could: the equation this chain started from has
                # nothing to solve for even after being differentiated, which is over-determination
                # (an extra or duplicate equation) or a structural singularity, not a deep index.
                # Naming that equation -- as the under-determined case names its variable -- points
                # at what to remove, rather than reporting a failed algorithm.
                raise CausalizationError(
                    f"{work.name}: no way to solve equation `{_show(work.equations[start])}`"
                    f"{_where(work.equations[start])} -- "
                    f"differentiating it {_BUDGET} times never left it a variable to compute. "
                    "The model is over-determined (an extra or duplicate equation) or structurally "
                    "singular; check that the number of equations matches the number of unknowns."
                )
            for name in variables:
                _ensure_derivative(work, name)
            for equation in equations:
                _differentiate(work, equation)
            for name in variables:
                if name in assign:
                    assign[work.derivative[name]] = work.differentiated[assign[name]]
            index = work.differentiated[index]


# --------------------------------------------------------------------------------------
# Pass 4 -- matching, then sorting
# --------------------------------------------------------------------------------------


def _priority(work: _Work, name: str) -> tuple[int, int, int, int]:
    """Which variable an equation should try to solve for first.

    Anything with no derivative in the system *must* be solved for -- nothing integrates
    it -- so it goes first. Among the rest, higher derivatives go before lower ones, which
    is what keeps states at the bottom of each differentiation chain where they belong,
    and a variable the modeller gave a ``fixed`` start goes last of all.
    """
    return (
        1 if name in work.derivative else 0,
        -work.level(name),
        1 if work.variables[name].fixed else 0,
        work.order[name],
    )


@dataclass
class _Matching:
    """Which equation solves for which unknown.

    Any maximum matching is structurally valid, but they are not equally good: the
    unknowns left over become the states, so the choice among them *is* state selection.
    Two rules steer it. :func:`_priority` orders what an equation reaches for, and
    displacing an equation that is already settled is a last resort -- a displaced
    equation retreats to its second choice, and its second choice is, by construction,
    a variable something else wanted to leave alone.
    """

    work: _Work
    assign: dict[str, int] = field(default_factory=dict[str, int])
    matched: dict[int, str] = field(default_factory=dict[int, str])
    excluded: frozenset[str] = frozenset()
    """Unknowns no equation may claim -- the states, when a selection is being *tested*
    rather than discovered. Empty for the real run, where the leftovers decide it."""

    def candidates(self, equation: int) -> tuple[list[str], list[str]]:
        """The unknowns of ``equation`` as ``(preferred, rest)``, each best first.

        A differentiated equation gets one extra rule, and it is the rule that makes index
        reduction produce sensible states rather than merely valid ones: if the equation it
        came from solves for ``v``, this one should solve for ``der(v)``. Following the
        chain keeps a position and its own velocity as the states; jumping between chains
        leaves a selection that is structurally fine and numerically singular. That one is
        worth displacing for, so it is kept apart from the rest.
        """
        incident = [name for name in self.work.incidence(equation) if name not in self.excluded]
        parent = self.work.parent.get(equation)
        settled = self.matched.get(parent, "") if parent is not None else ""
        chain = self.work.derivative.get(settled)
        preferred = [chain] if chain in incident else []
        rest = sorted(
            (n for n in incident if n not in preferred),
            key=lambda n: _priority(self.work, n),
        )
        return preferred, rest

    def take(self, equation: int, name: str, visited: set[str]) -> bool:
        """Give ``name`` to ``equation``, moving whoever holds it somewhere else."""
        if name in visited:
            return False
        visited.add(name)
        holder = self.assign.get(name)
        if holder is not None and not self.augment(holder, visited):
            return False
        self.assign[name] = equation
        self.matched[equation] = name
        return True

    def augment(self, equation: int, visited: set[str]) -> bool:
        preferred, rest = self.candidates(equation)
        free = [name for name in rest if name not in self.assign]
        order = (*preferred, *free, *rest)
        return any(self.take(equation, name, visited) for name in order)

    def run(self) -> dict[int, str]:
        """Match every equation, claiming a state only where nothing else will do.

        Two passes over the same augmenting search, and the first one is what makes the
        leftovers state-shaped. A variable that has a derivative in the system can be
        integrated, so leaving it free is *free* -- it becomes a state and the model is
        solved. A variable that has none must be computed by an equation or it is determined
        by nothing, which is what `_states` refuses. So the first pass hides every state
        candidate and matches what it can; the second lets the equations that failed reach
        for one.

        Before this, one pass took whatever was free, and free beat displacing. On

            a0 = 2 * x0;
            a2 = x0 + a1;
            a1 = 2 * a0;
            der(x0) = x0;
            der(x1) = x0;

        the equation for ``a2`` displaced the one for ``a0``, which retreated to ``x0``
        because ``x0`` was sitting there unclaimed -- and ``a2`` was left with nothing.
        Reported as structurally singular, on a model that reads top to bottom. Measured over
        4,000 generated triangular models: **10.0 % refused before, 0 % after**.

        The second pass is not decoration and it is not free. Measured over the corpus, it
        is needed by **2 of 23 models -- `Pendulum` and `TwoInertias`, six equations each**,
        and those are exactly the two that are index-reduced. That is the shape to expect: a
        dummy derivative *is* an equation that has to solve for something integrable, so the
        models that need Pantelides are the models that need the second pass, and the other
        twenty-one match completely without ever looking at a state.
        """
        keep = self.excluded
        # A state candidate is a variable something integrates. `excluded` may already name
        # some, when a caller is *testing* a selection rather than discovering one, so this
        # adds to it and the second pass puts it back rather than clearing it.
        self.excluded = keep | frozenset(self.work.derivative)
        pending = [
            index for index in range(len(self.work.equations)) if not self.augment(index, set())
        ]
        self.excluded = keep
        for index in pending:
            if not self.augment(index, set()):
                raise CausalizationError(
                    f"{self.work.name}: no unknown left for equation "
                    f"`{_show(self.work.equations[index])}`{_where(self.work.equations[index])}"
                )
        return self.matched


def _match(work: _Work) -> dict[int, str]:
    """Assign every equation the variable it computes. Whatever is left over is a state."""
    return _Matching(work).run()


@dataclass
class _Tarjan:
    """Strongly connected components, iteratively so that deep graphs cannot blow the stack.

    An edge means "needs", so a component is emitted only once everything it needs has
    been -- which makes the output order the evaluation order, for free.
    """

    edges: Mapping[int, list[int]]
    index_of: dict[int, int] = field(default_factory=dict[int, int])
    low: dict[int, int] = field(default_factory=dict[int, int])
    stack: list[int] = field(default_factory=list[int])
    on_stack: set[int] = field(default_factory=set[int])
    result: list[list[int]] = field(default_factory=list[list[int]])
    pending: list[tuple[int, Iterator[int]]] = field(
        default_factory=list[tuple[int, "Iterator[int]"]]
    )

    def push(self, node: int) -> None:
        self.index_of[node] = self.low[node] = len(self.index_of)
        self.stack.append(node)
        self.on_stack.add(node)
        self.pending.append((node, iter(self.edges[node])))

    def descend(self, node: int, remaining: Iterator[int]) -> bool:
        """Walk edges until one leads somewhere unvisited, which is pushed and reported."""
        for target in remaining:
            if target not in self.index_of:
                self.push(target)
                return True
            if target in self.on_stack:
                self.low[node] = min(self.low[node], self.index_of[target])
        return False

    def emit(self, root: int) -> None:
        """Pop the component rooted at ``root``: everything above it on the stack."""
        component: list[int] = []
        while True:
            top = self.stack.pop()
            self.on_stack.discard(top)
            component.append(top)
            if top == root:
                break
        self.result.append(component)

    def run(self, nodes: list[int]) -> list[list[int]]:
        for root in nodes:
            if root in self.index_of:
                continue
            self.push(root)
            while self.pending:
                node, remaining = self.pending[-1]
                if self.descend(node, remaining):
                    continue
                self.pending.pop()
                if self.low[node] == self.index_of[node]:
                    self.emit(node)
                if self.pending:
                    above = self.pending[-1][0]
                    self.low[above] = min(self.low[above], self.low[node])
        return self.result


def _is_relation(node: ir.Expr) -> bool:
    """Whether ``node`` is a relation or a logical expression: Boolean-valued, with no slope."""
    match node:
        case ir.Binary(op="<" | "<=" | ">" | ">=" | "==" | "<>" | "and" | "or"):
            return True
        case ir.Unary(op="not"):
            return True
        case _:
            return False


def _tear(  # noqa: C901 - one greedy loop, and the rule for each assignment in it
    unknowns: tuple[str, ...],
    equations: tuple[ir.Equal, ...],
    constants: frozenset[str],
    worth: Callable[[ir.Expr], float | None] = _number,
) -> Block:
    """Split a simultaneous block into the part a solver iterates on and the part that follows.

    A block of *n* equations is not usually *n*-dimensional in any real sense. Most of its
    variables come out by substitution once a few are guessed -- the pendulum's 4x4 block is
    two guesses and two assignments -- and iterating on all four is iterating on two numbers
    that were never in doubt. Tearing is choosing which few, and it is the third of the three
    things `docs/architecture.md:125` says this compiler can do that a precompiled library
    cannot.

    The choice is greedy, and deliberately so. Picking the *smallest* torn set is NP-hard;
    picking a correct one is not, and correctness is what a torn form has to have. So: take
    any equation that has one unknown left and comes apart for it, and make it an assignment;
    when none does, tear the unknown that appears in the most equations still unused, and
    look again. Whatever is left over at the end is the residual system over the torn set.

    Substituting the assignments back into those residuals is what makes the result usable
    without touching anything downstream: the block that comes out is an ordinary block over
    the torn unknowns, so `emit` solves it with the machinery it already has, and only the
    recovery of the substituted variables is new.

    An equation becomes an assignment only when the coefficient of its unknown reads
    ``constants`` (the parameters) and no other name, and is not the number zero. A
    coefficient that reads a variable (``sin(gamma)``, zero where ``gamma`` is 0) can be
    zero at some time of the run, and the assignment would divide by it: the synchronous
    machines of the Standard Library start at such an angle.

    ``worth`` gives the value of a coefficient at the declared values of the parameters. A
    coefficient that is 0 there is refused too: the stray inductance ``lesigma.L`` of
    ``DCEE_Start`` and the off-diagonal inductance ``airGap.L[1, 2]`` of ``SMPM_Braking``
    are parameters with the value 0.
    """
    residuals = {index: residual(equation) for index, equation in enumerate(equations)}
    unused = set(residuals)
    pending = set(unknowns)
    torn: list[str] = []
    assignments: list[tuple[str, ir.Expr]] = []

    while pending:
        found = None
        for index in sorted(unused):
            left = residuals[index]
            reachable = [name for name in pending if contains(left, name)]
            if len(reachable) != 1:
                continue
            answer = solve_for(left, reachable[0])
            # An unknown alone on one side has the coefficient 1 or -1.
            if answer is not None and isolated(left, reachable[0]) is None:
                try:
                    slope = simplify(d_dx(left, reachable[0]))
                except DerivativeError:
                    continue
                if _number(slope) == 0 or not constants.issuperset(names(slope)):
                    continue
                if worth(slope) == 0:
                    continue
            if answer is not None:
                found = (index, reachable[0], answer)
                break
        if found is None:
            # Nothing comes apart, so guess the variable the most equations are waiting on. A
            # Boolean that a relation defines (`off = s < 0`) is never the guess: a Newton step
            # needs a slope, and a relation has none. Guessing `s` instead makes `off` an
            # assignment, folded into the residual as the condition it is.
            counts = {name: sum(contains(residuals[i], name) for i in unused) for name in pending}
            relational = {
                name
                for name in pending
                for i in unused
                if (direct := isolated(residuals[i], name)) is not None and _is_relation(direct[0])
            }
            candidates = sorted(pending - relational) or sorted(pending)
            chosen = max(candidates, key=lambda name: counts[name])
            torn.append(chosen)
            pending.discard(chosen)
            continue
        index, name, answer = found
        assignments.append((name, answer))
        unused.discard(index)
        pending.discard(name)

    if not assignments:
        return Block(unknowns, equations)
    # Each assignment may read the ones before it; folding them in leaves every residual --
    # and every recovered variable -- written over the torn unknowns alone.
    folded: list[tuple[str, ir.Expr]] = []
    table: dict[str, ir.Expr] = {}
    for name, answer in assignments:
        value = simplify(substitute(answer, table))
        table[name] = value
        folded.append((name, value))
    left_over = tuple(equations[index] for index in sorted(unused))
    torn_equations = tuple(
        # Rewritten as a residual and folded, and still the same equation to a reader --
        # so it keeps the span. Where it came from is what a divergence report needs.
        ir.Equal(simplify(substitute(residual(equation), table)), ZERO, equation.span)
        for equation in left_over
    )
    return Block(tuple(torn), torn_equations, torn=tuple(folded), written=equations)


def _blocks(work: _Work, matched: dict[int, str]) -> tuple[Block, ...]:
    """Sort the matched equations into block-lower-triangular order."""
    constants = work.constants()
    producer = {name: equation for equation, name in matched.items()}
    nodes = sorted(matched)
    edges = {
        equation: [
            producer[name]
            for name in work.incidence(equation)
            if name in producer and producer[name] != equation
        ]
        for equation in nodes
    }
    blocks: list[Block] = []
    for component in _Tarjan(edges).run(nodes):
        members = sorted(component)
        equations = tuple(work.equations[index] for index in members)
        unknowns = tuple(matched[index] for index in members)
        if len(members) == 1:
            left = residual(equations[0])
            # An unknown standing alone on one side has slope exactly +/-1 and needs no
            # derivative. Taking one anyway is what stopped `hot = x > 0.5` -- an ordinary
            # Modelica equation -- from building, because a relation has no derivative and
            # the question was never worth asking of this shape.
            direct = isolated(left, unknowns[0])
            if direct is not None:
                blocks.append(Block(unknowns, equations, direct[0], direct[1]))
                continue
            assignment = solve_for(left, unknowns[0])
            try:
                pivot = simplify(d_dx(left, unknowns[0]))
            except DerivativeError as error:
                raise CausalizationError(
                    f"{work.name}: the equation `{_show(equations[0])}`{_where(equations[0])}"
                    f" cannot be solved for {unknowns[0]!r}: {error}"
                ) from error
            # A pivot that folds to a constant zero means the unknown's coefficient in the equation
            # meant to compute it is zero: the equation does not determine it. This is what an
            # inconsistent algebraic loop reduces to -- `a = b + 1` and `b = a + 1` leave `0 = 2`
            # once aliased -- and without this it reached the emitted code as a division by a literal
            # zero, a bare ZeroDivisionError with no clue which equations were at fault.
            if _number(pivot) == 0:
                raise CausalizationError(
                    f"{work.name}: the equation `{_show(equations[0])}`{_where(equations[0])}"
                    f" cannot be solved for "
                    f"{unknowns[0]!r} -- its coefficient there is zero, so this is a singular "
                    "algebraic loop with no solution (two equations saying incompatible things)."
                )
            blocks.append(Block(unknowns, equations, assignment, pivot))
            continue
        blocks.append(_tear(unknowns, equations, constants, work.worth))
    return tuple(blocks)


# --------------------------------------------------------------------------------------
# Putting it together
# --------------------------------------------------------------------------------------


def _states(work: _Work, matched: dict[int, str]) -> tuple[str, ...]:
    """The unknowns nothing solves for. They are states, or the model is unsolvable.

    **This is also the tie-break**, and it is worth saying so where it happens rather than
    leaving it to be discovered. When several state sets are admissible, the one taken here
    is whatever the matching left free -- so the answer comes from the order the matching
    walks the unknowns in, which is ``work.order``, which is declaration order. It is
    deterministic and it is not a judgement: nothing weighs the alternatives.

    Usually the sets are told apart by the model and this does not matter. ``Pendulum``'s
    ``(x, vx)`` and ``(y, vy)`` behave differently, and one of them goes singular at a point
    a real run reaches. Where the sets are the same shape it matters and there is nothing
    better to go on: in ``examples/models/TwoInertias.mo`` two bodies are bolted together and
    differ only in a number, so ``big`` wins by being written first. That model's ``.toml``
    records the chosen set and the alternatives in order, which is what turns a change in
    this rule into a diff rather than into a silent change of behaviour.
    """
    solved = set(matched.values())
    free = [name for name in work.variables if work.is_unknown(name) and name not in solved]
    stateless = [name for name in free if name not in work.derivative]
    if stateless:
        # The first equation that reads one of them, so that the message has a source line.
        reader = next((e for e in work.equations if not work.reads(e).isdisjoint(stateless)), None)
        read = f"; `{_show(reader)}`{_where(reader)} reads it" if reader is not None else ""
        raise CausalizationError(
            f"{work.name}: nothing determines {', '.join(sorted(stateless))} -- the model is "
            f"structurally singular{read}"
        )
    return tuple(sorted(free, key=lambda name: work.order[name]))


_SELECTIONS = 10_000
"""Candidate sets beyond which the alternatives are not enumerated.

Testing one is a matching pass, so ten thousand is a second or so. Past that,
:attr:`~modelica.ir.system.System.candidates` holds the chosen set alone -- said here rather
than left as a silent truncation, because "no alternatives" and "too many to look" are very
different answers and a caller reading the field cannot tell them apart.
"""


def _closed(work: _Work, selection: frozenset[str]) -> bool:
    """Whether a state set is closed under integration -- the test the matching cannot make.

    ``vy`` is ``der(y)``. Choosing ``vy`` as a state and leaving ``y`` algebraic asks the
    solver to integrate ``vy`` forward while reading ``y`` off the constraint, and nothing
    left in the model then says that the ``y`` it reads is the integral of the ``vy`` it
    carries: the equation that said so, ``der(y) = vy``, was spent making the two one
    variable during alias elimination. The trajectory satisfies every equation and drifts
    anyway.

    The matching does not catch this because structurally there is nothing to catch -- the
    equations count. So it is a condition on the *set*: a state's antiderivative, when the
    model has one to offer, is a state too. States come in chains from the bottom up.
    """
    for name in selection:
        integral = work.integral.get(name)
        if integral is not None and work.is_unknown(integral) and integral not in selection:
            return False
    return True


def _conditioning(blocks: tuple[Block, ...]) -> ir.Expr:
    """The product of the 1x1 blocks' pivots: how far this selection is from unsolvable.

    Block-lower-triangular means the determinant factors, and a 1x1 block's factor is just
    the number it divides by. Those factors are where state selection shows: choosing ``y``
    as a state is what makes a block solve for ``x``, and ``2x`` is what that block then
    divides by. Zero there is not a bad arrangement of the arithmetic, it is the selection
    failing, which is the thing a runtime has to react to.

    Blocks larger than 1x1 are left out. Their factor is a determinant this pass never
    forms, and it is also the wrong place to look: an algebraic loop is a property of the
    equations, so it turns up in every selection that keeps those equations together and
    cannot tell them apart. The pendulum's 3x3 solve for ``(F, der_vx, der_vy)`` is
    identical in both of its modes.
    """
    product: ir.Expr = ONE
    for block in blocks:
        if block.pivot is not None:
            product = mul(product, block.pivot)
    return simplify(product)


def _mode(work: _Work, matched: dict[int, str], states: tuple[str, ...]) -> Mode:
    """Sort one matching into blocks. The conditioning is filled in later, if at all."""
    return Mode(
        states=states,
        derivative={name: work.derivative[name] for name in states},
        blocks=_blocks(work, matched),
    )


def _modes(work: _Work, matched: dict[int, str], states: tuple[str, ...]) -> tuple[Mode, ...]:
    """Every admissible state selection, causalized, the chosen one first.

    A set of unknowns can be the states when two things hold. It must be *structurally*
    admissible -- holding the set back still leaves an equation for every remaining unknown,
    which is the matching itself, run once per candidate with that set forbidden. And it must
    be closed under integration, which the matching cannot see; :func:`_closed` says why.

    The pendulum answers ``(y, vy)`` and ``(x, vx)``: the two the literature names, two
    *exchanges* apart, which is why this enumerates rather than perturbing the chosen set.

    Structural, not numerical. A selection appearing here means the equations can be arranged
    to compute everything else from it, not that the arrangement is well conditioned -- the
    pendulum's ``(y, vy)`` is on this list and still goes singular at the bottom of the swing.
    Where each one is usable is what :attr:`~modelica.ir.system.Mode.pivot` is for.
    """
    chosen = _mode(work, matched, states)
    differentiable = [
        name for name in work.variables if work.is_unknown(name) and name in work.derivative
    ]
    if comb(len(differentiable), len(states)) > _SELECTIONS:
        return (chosen,)
    found: list[Mode] = [chosen]
    for combination in combinations(differentiable, len(states)):
        selection = tuple(sorted(combination, key=lambda name: work.order[name]))
        if selection == states or not _closed(work, frozenset(selection)):
            continue
        try:
            alternative = _Matching(work, excluded=frozenset(selection)).run()
        except CausalizationError:
            continue
        found.append(_mode(work, alternative, selection))
    # Conditioning is a comparison, so a lone mode does not get one -- there is nothing to
    # compare it against, and the product would be a long expression nobody reads.
    if len(found) == 1:
        return tuple(found)
    return tuple(replace(mode, pivot=_conditioning(mode.blocks)) for mode in found)


def _statement(statement: ir.Statement, work: _Work) -> ir.Statement:
    """Rewrite one ``when`` body statement into the names the solver uses.

    Assignment and ``reinit`` are the whole of a ``when`` body in an equation section. The
    compound statements exist in the IR for ``algorithm`` sections, which do not reach
    causalization -- flattening refuses them first -- so meeting one here is a bug in an
    earlier pass rather than a model the user wrote, and it says so.
    """
    match statement:
        case ir.Assign(target=target, value=value) | ir.Reinit(target=target, value=value):
            # Flattening refuses a subscripted assignment target, so by here every target is a plain
            # name. Saying so keeps the reconstruction below well-typed and catches the impossible.
            if not isinstance(target, ir.Ref):
                raise CausalizationError(f"{work.name}: a subscripted assignment reached causalize")
            rewritten = simplify(substitute(_name_derivatives(value, work), work.aliases))
            return type(statement)(target, rewritten)
        case ir.CallStatement(call=ir.Call(name="terminate")):
            # `terminate(...)` names no variable to rewrite -- its message is a literal and it
            # binds nothing -- so it passes through untouched for the event loop to act on.
            return statement
        case _:  # pragma: no cover - flattening refuses algorithm sections above this
            raise CausalizationError(f"{type(statement).__name__} cannot appear in a 'when' body")


def _when(when: ir.When, work: _Work) -> ir.When:
    return ir.When(
        tuple(
            ir.WhenBranch(
                simplify(substitute(_name_derivatives(branch.condition, work), work.aliases)),
                tuple(_statement(s, work) for s in branch.body),
            )
            for branch in when.branches
        ),
        when.span,
    )


def _array_blocks(flat: FlatModel, work: _Work, mode: Mode) -> tuple[ArrayBlock, ...]:
    """The loops of ``flat`` whose cells became a run of explicit 1x1 blocks, in cell order."""
    position = {id(equation): index for index, equation in enumerate(work.equations)}
    block_of: dict[int, int] = {}
    for k, block in enumerate(mode.blocks):
        if len(block.equations) == 1 and block.assignment is not None and not block.torn:
            block_of[position[id(block.equations[0])]] = k
    found: list[ArrayBlock] = []
    for loop in flat.loops:
        if not loop.matches(flat.equations):
            continue
        cells = range(loop.first, loop.first + len(ArrayBlock(0, loop.equation)))
        first = block_of.get(loop.first)
        if first is not None and all(
            block_of.get(cell) == first + offset for offset, cell in enumerate(cells)
        ):
            found.append(ArrayBlock(first, loop.equation))
    return tuple(found)


def _with_read_derivatives(  # noqa: C901 - one walk over the blocks, then one matching
    work: _Work, mode: Mode, initial: Sequence[ir.Equal]
) -> Mode:
    """``mode`` with blocks for each ``der(v)`` an initial equation reads of a ``v`` that is no state.

    ``der(aimc.idq_sr) = zeros(2)`` (``IMC_Initialize``): ``idq_sr`` is computed from the
    states, so no equation has its derivative. The equations of the block that computes
    ``v`` are differentiated in time. A derivative that the new equations read and that no
    block computes is added the same way. The new equations are then matched to the new
    derivatives and sorted into blocks, which go after the others. A new equation with no
    derivative left for it is dropped: index reduction has its content already.

    Raises:
        CausalizationError: ``v`` is computed by no block, an equation of its block has no
            derivative rule, or no new equation is left for a derivative.
    """
    producer = {name: block for block in mode.blocks for name in block.solved}
    computed = set(producer) | set(mode.derivative.values())
    constants = work.still()
    equations: list[ir.Equal] = []
    wanted: list[str] = []
    visited: set[int] = set()
    pending = [
        name
        for equation in initial
        for name in sorted(work.reads(equation))
        if name in work.integral and name not in computed
    ]
    while pending:
        derivative = pending.pop()
        if derivative in wanted:
            continue
        wanted.append(derivative)
        base = work.integral[derivative]
        block = producer.get(base)
        if block is None:
            raise CausalizationError(
                f"{work.name}: an initial equation reads der({base}), and no equation"
                f" computes {base!r}"
            )
        if id(block) in visited:
            continue
        visited.add(id(block))
        for equation in block.written or block.equations:
            try:
                derived = ir.Equal(
                    simplify(d_dt(equation.lhs, constants)),
                    simplify(d_dt(equation.rhs, constants)),
                    equation.span,
                )
            except DerivativeError as error:
                raise CausalizationError(
                    f"{work.name}: an initial equation reads der({base}), and"
                    f" `{_show(equation)}`{_where(equation)} cannot be differentiated: {error}"
                ) from error
            named = _named(derived, work)
            equations.append(named)
            pending.extend(
                name
                for name in sorted(work.reads(named))
                if name in work.integral and name not in computed
            )
    if not wanted:
        return mode
    part = _Work(name=work.name, equations=equations)
    for name in wanted:
        part.declare(work.variables[name])
    matching = _Matching(part)
    for index in range(len(equations)):
        matching.augment(index, set())
    missing = sorted(set(wanted) - set(matching.matched.values()))
    if missing:
        raise CausalizationError(
            f"{work.name}: an initial equation reads {', '.join(missing)}, and the"
            f" differentiated equations do not determine it"
        )
    return replace(mode, blocks=(*mode.blocks, *_blocks(part, matching.matched)))


def causalize(flat: FlatModel) -> System:
    """Arrange a flat model into states and a sorted sequence of blocks.

    Raises :class:`CausalizationError` when no such arrangement exists -- when an equation
    has nothing left to solve for, when a variable nothing computes has no derivative to
    integrate, or when index reduction asks for a derivative that does not exist.
    """
    work = _start(flat)
    _eliminate_aliases(work)
    _reduce_index(work)
    matched = _match(work)
    states = _states(work, matched)
    modes = _modes(work, matched, states)
    if len(modes) == 1 and len(work.equations) == len(flat.equations) and not work.aliases:
        # Equation `k` of the work is still flat equation `k`: no alias went, nothing was
        # differentiated. Only then can a loop's cells be found among the blocks by position.
        modes = (replace(modes[0], arrays=_array_blocks(flat, work, modes[0])),)
    initial_equations = tuple(
        _apply_to(_named(equation, work), work.aliases) for equation in flat.initial_equations
    )
    if len(modes) == 1:
        modes = (_with_read_derivatives(work, modes[0], initial_equations),)
    return System(
        name=flat.name,
        variables=tuple(sorted(work.variables.values(), key=lambda v: work.order[v.name])),
        modes=modes,
        index=1 + max(work.depth.values(), default=0),
        aliases=dict(work.aliases),
        whens=tuple(_when(when, work) for when in flat.whens),
        initial_equations=initial_equations,
        # An assert's condition is resolved the way a `when`'s is -- derivatives named and
        # aliases substituted -- so it reads the same variables the run reports, and the
        # simulator can evaluate it against the trajectory.
        asserts=tuple(
            ir.Assert(
                simplify(substitute(_name_derivatives(check.condition, work), work.aliases)),
                check.message,
                check.level,
                check.span,
            )
            for check in flat.asserts
        ),
    )


# --------------------------------------------------------------------------------------
# The initial equations, solved together with the model equations
# --------------------------------------------------------------------------------------


def _model_equations(mode: Mode) -> list[ir.Equal]:
    """The equations of a mode's blocks, a torn block as it was before tearing."""
    equations: list[ir.Equal] = []
    for block in mode.blocks:
        equations.extend(block.written or block.equations)
    return equations


def _follows(equation: ir.Equal, blocks: Sequence[Block]) -> bool:
    """Whether ``equation`` holds once the 1x1 blocks' assignments are put into it."""
    assignments = {
        block.unknowns[0]: block.assignment for block in blocks if block.assignment is not None
    }
    done: dict[str, ir.Expr] = {}

    def value(name: str, active: frozenset[str]) -> ir.Expr | None:
        if name in done:
            return done[name]
        node = assignments.get(name)
        if node is None or name in active:
            return None
        table = {
            other: found
            for other in _unique(names(node))
            if (found := value(other, active | {name})) is not None
        }
        done[name] = simplify(substitute(node, table)) if table else node
        return done[name]

    left = residual(equation)
    table = {
        name: found
        for name in _unique(names(left))
        if (found := value(name, frozenset())) is not None
    }
    number = _number(simplify(substitute(left, table)))
    return number is not None and abs(number) <= _FOLLOWS


_FOLLOWS = 1e-12
"""The largest residual of an initial equation that counts as following from the others."""


def start_blocks(
    system: System,
    required: Sequence[ir.Equal],
    optional: Sequence[ir.Equal] = (),
    free: Collection[str] = (),
    read: Collection[str] = (),
) -> tuple[tuple[Block, ...], tuple[ir.Equal, ...]]:
    """The blocks that solve the initial equations together with the model equations.

    The unknowns are the states, the variables the model's blocks compute, and ``free``
    (``fixed = false`` parameters). The equations are the model equations, then
    ``state = start`` for each ``fixed = true`` state, then ``required`` (the initial
    equations), then ``optional``. An equation is matched in that order, so a later one
    never takes the unknown of an earlier one. A state no equation is matched to keeps its
    start value.

    Returns the blocks in evaluation order, and the equations of ``required`` that no
    unknown was left for and that do not follow from the 1x1 blocks. An ``optional``
    equation with no unknown left is dropped.

    Only the blocks that a state, a ``free`` name or a name in ``read`` needs are returned.

    Raises:
        CausalizationError: A matched equation has a zero coefficient on its unknown.
    """
    mode = system.mode
    work = _Work(name=system.name, equations=[])
    for variable in system.variables:
        work.declare(
            replace(variable, variability="continuous") if variable.name in free else variable
        )
    work.derivative = dict(mode.derivative)
    work.integral = {derivative: state for state, derivative in mode.derivative.items()}
    model = _model_equations(mode)
    fixed = [
        ir.Equal(_ref(name), system[name].start or ir.RealLiteral(0.0))
        for name in mode.states
        if system[name].fixed
    ]
    work.equations = [*model, *fixed, *required, *optional]
    matching = _Matching(work, excluded=frozenset(mode.states))
    waiting = [index for index in range(len(work.equations)) if not matching.augment(index, set())]
    matching.excluded = frozenset()
    unmatched = [index for index in waiting if not matching.augment(index, set())]
    blocks = _blocks(work, matching.matched)
    first = len(model) + len(fixed)
    last = first + len(required)
    left_over = tuple(
        work.equations[index]
        for index in unmatched
        if first <= index < last and not _follows(work.equations[index], blocks)
    )
    needed = set(mode.states) | set(free) | set(read)
    kept: list[Block] = []
    for block in reversed(blocks):
        if needed.isdisjoint(block.solved):
            continue
        kept.append(block)
        for equation in block.equations:
            needed.update(names(equation.lhs), names(equation.rhs))
        for _, value in block.torn:
            needed.update(names(value))
    return tuple(reversed(kept)), left_over
