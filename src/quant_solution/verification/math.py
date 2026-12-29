"""Explicit real scalar notation and conservative checks of two expressions.

No source text is evaluated as code. A successful comparison is evidence about
these readings under the recorded declarations, never a publication verdict.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from decimal import (
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    Subnormal,
    Underflow,
    localcontext,
)
from fractions import Fraction
from typing import Literal

from ..infrastructure.isolated import WorkerError, run

MAX_TEXT = 512
MAX_TOKENS = 128
MAX_DEPTH = 20
MAX_POWER = 16
MAX_VARIABLES = 8
MAX_NODES = 384
_MAX_BITS = 1024


class FormulaError(ValueError):
    """Unsupported or ambiguous notation, or outside the local resource budget."""


@dataclass(frozen=True)
class Node:
    op: str
    args: tuple[Node, ...] = ()
    value: str = ""

    def render(self) -> str:
        if self.op in {"number", "name", "pi"}:
            return self.value
        if self.op == "neg":
            return f"(-{self.args[0].render()})"
        if self.op == "^":
            return f"({self.args[0].render()}^{self.value})"
        if self.op in {"+", "-", "*", "/"}:
            a, b = self.args
            return f"({a.render()}{self.op}{b.render()})"
        return f"{self.op}(" + ",".join(arg.render() for arg in self.args) + ")"


@dataclass(frozen=True)
class Reading:
    raw: str
    tree: Node
    normalized: str
    variables: tuple[str, ...]
    transformations: tuple[str, ...]
    status: Literal["parsed"] = "parsed"


@dataclass(frozen=True)
class Sample:
    point: dict[str, str]
    left: str | None
    right: str | None
    result: Literal["exact", "close", "different", "undefined", "unstable"]
    issues: tuple[str, ...] = ()
    basis: Literal["rational", "decimal-34-68"] | None = None


@dataclass(frozen=True)
class Symbolic:
    status: Literal["match", "inconclusive", "unavailable"]
    method: str
    version: str = ""


type Verdict = Literal[
    "consistent", "numerical", "symbolic", "contradiction", "unresolved", "review"
]


@dataclass(frozen=True)
class Comparison:
    status: Verdict
    reasons: tuple[str, ...]
    left: Reading | None
    right: Reading | None
    assumptions: dict[str, str]
    units: dict[str, str] | None
    requirements: tuple[str, ...] = ()
    samples: tuple[Sample, ...] = ()
    counterexample: Sample | None = None
    symbolic: Symbolic | None = None


# These are syntax, not Python identifiers or imported function names.
_FUNCTIONS = {
    "sqrt": (1, 1),
    "abs": (1, 1),
    "log": (1, 1),
    "exp": (1, 1),
    "mean": (1, 12),
    "var": (1, 12),
    "svar": (2, 12),
    "sd": (1, 12),
    "prob": (1, 1),
    "binom": (3, 3),
    "bps": (1, 1),
    "pv": (3, 3),
    "fv": (3, 3),
    "det2": (4, 4),
    "solve2x": (6, 6),
    "solve2y": (6, 6),
    "diff": (2, 2),
    "integral": (4, 4),
}
_NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+\-−]?[0-9]+)?")
_NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*|[α-ωΑ-Ω]")
_TOKEN = re.compile(
    rf" +|{_NUMBER.pattern}|{_NAME.pattern}|\\[a-zA-Z]+|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
    r"|\*\*|[+*/^(){}%,·×÷−√-]"
)
_ALIASES = {
    "−": "-",
    "×": "*",
    "·": "*",
    "÷": "/",
    "**": "^",
    "π": "pi",
    "√": "sqrt",
    r"\times": "*",
    r"\cdot": "*",
    r"\div": "/",
    r"\pi": "pi",
    r"\sqrt": "sqrt",
    r"\ln": "log",
    "ln": "log",
    r"\log": "log",
    r"\exp": "exp",
}
_SUPERSCRIPT = str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789")
_RESERVED = {"inf", "infinity", "nan", "true", "false", "none"}


def _tokens(raw: str, edits: list[str]) -> list[str]:
    if type(raw) is not str or not 0 < len(raw) <= MAX_TEXT:
        raise FormulaError("text limit")
    position = 0
    result: list[str] = []
    while position < len(raw):
        hit = _TOKEN.match(raw, position)
        if not hit:
            raise FormulaError("unsupported character")
        before = hit.group()
        position = hit.end()
        if before.startswith(" "):
            continue
        token = _ALIASES.get(before, before.replace("−", "-"))
        if before != token:
            edits.append(f"{before} -> {token}")
        if token.translate(_SUPERSCRIPT) != token:
            exponent = token.translate(_SUPERSCRIPT)
            edits.append(f"{token} -> ^{exponent}")
            result.extend(["^", exponent])
        else:
            result.append(token)
        if len(result) > MAX_TOKENS:
            raise FormulaError("token limit")
    return result + [""]


def _number(value: int) -> Node:
    return Node("number", value=str(value))


def _op(op: str, *args: Node) -> Node:
    return Node(op, args)


class _Parser:
    def __init__(self, raw: str):
        self.edits: list[str] = []
        self.tokens = _tokens(raw, self.edits)
        self.index = 0

    @property
    def current(self) -> str:
        return self.tokens[self.index]

    def take(self, expected: str | None = None) -> str:
        value = self.current
        if not value or (expected is not None and value != expected):
            raise FormulaError("incomplete expression or unmatched delimiter")
        self.index += 1
        return value

    def group(self, depth: int) -> Node:
        self.take("{")
        node = self.expression(depth + 1)
        self.take("}")
        return node

    def atom(self, depth: int) -> Node:
        token = self.take()
        if token in {"+", "-"}:
            operand = self.expression(depth + 1, 3)
            return operand if token == "+" else _op("neg", operand)
        if token == "(":
            inner = self.expression(depth + 1)
            self.take(")")
            return inner
        if token == r"\frac":
            self.edits.append(r"\frac -> division")
            return _op("/", self.group(depth), self.group(depth))
        if _NUMBER.fullmatch(token):
            digits, _, exponent = token.lower().partition("e")
            if (
                len(digits.replace(".", "")) > 24
                or len(exponent) > 3
                or abs(int(exponent or 0)) > 30
            ):
                raise FormulaError("literal limit")
            node = Node("number", value=token)
            if self.current == "%":
                self.take()
                self.edits.append("% -> divide literal by 100")
                return _op("/", node, _number(100))
            return node
        if token == "pi":
            return Node("pi", value="pi")
        if not _NAME.fullmatch(token) or len(token) > 24 or token.lower() in _RESERVED:
            raise FormulaError("unsupported token")
        if token not in _FUNCTIONS:
            return Node("name", value=token)
        if token == "sqrt" and self.current == "{":
            return _op(token, self.group(depth))
        self.take("(")
        args = [self.expression(depth + 1)]
        while self.current == ",":
            self.take()
            args.append(self.expression(depth + 1))
        self.take(")")
        lo, hi = _FUNCTIONS[token]
        if not lo <= len(args) <= hi:
            raise FormulaError("function arity")
        return _op(token, *args)

    def exponent(self) -> str:
        closing = {"(": ")", "{": "}"}.get(self.current)
        if closing:
            self.take()
        sign = self.take() if self.current in {"+", "-"} else ""
        value = sign + self.take()
        if not re.fullmatch(r"[+-]?[0-9]{1,2}", value) or abs(int(value)) > MAX_POWER:
            raise FormulaError("expected bounded integer power")
        if closing:
            self.take(closing)
        if self.current == "^":
            raise FormulaError("ambiguous power chain")
        return str(int(value))

    def expression(self, depth: int = 1, minimum: int = 1) -> Node:
        if depth > MAX_DEPTH:
            raise FormulaError("nesting limit")
        node = self.atom(depth)
        levels = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 3}
        while (level := levels.get(self.current, 0)) >= minimum:
            op = self.take()
            if op == "^":
                node = Node("^", (node,), self.exponent())
            else:
                node = _op(op, node, self.expression(depth + 1, level + 1))
        return node


def _bounded(x: Fraction) -> Fraction:
    if max(x.numerator.bit_length(), x.denominator.bit_length()) > _MAX_BITS:
        raise FormulaError("rational size limit")
    return x


def _literal(node: Node) -> Fraction:
    if node.op == "neg" and node.args[0].op == "number":
        return -Fraction(node.args[0].value)
    if node.op != "number":
        raise FormulaError("expected literal")
    return Fraction(node.value)


def _count(node: Node) -> int:
    n = _literal(node)
    if n.denominator != 1 or not 0 <= n <= MAX_POWER:
        raise FormulaError("expected bounded nonnegative count")
    return int(n)


def _ratio(number: Fraction) -> Node:
    a = _number(number.numerator)
    return a if number.denominator == 1 else _op("/", a, _number(number.denominator))


def _polynomial(node: Node, name: str) -> dict[int, Fraction]:
    """Sparse coefficients in one variable. No cancellation across poles."""
    if node.op == "number":
        return {0: Fraction(node.value)}
    if node.op == "name" and node.value == name:
        return {1: Fraction(1)}
    if node.op not in {"neg", "+", "-", "*", "/", "^"}:
        raise FormulaError("expected one-variable polynomial")
    a = _polynomial(node.args[0], name)
    if node.op == "neg":
        return {k: -v for k, v in a.items()}
    if node.op == "/":
        divisor = _literal(node.args[1])
        if not divisor:
            raise FormulaError("polynomial division by zero")
        return {k: _bounded(v / divisor) for k, v in a.items()}
    if node.op == "^":
        times = int(node.value)
        if times <= 0:
            raise FormulaError("expected positive polynomial power")
        b = a
        a = {0: Fraction(1)}
    else:
        b = _polynomial(node.args[1], name)
        times = 1
    if node.op in {"+", "-"}:
        for k, v in b.items():
            a[k] = _bounded(a.get(k, Fraction(0)) + (v if node.op == "+" else -v))
        return a
    for _ in range(times):
        if max(a) + max(b) > MAX_POWER:
            raise FormulaError("polynomial degree limit")
        product: dict[int, Fraction] = {}
        for i, x in a.items():
            for j, y in b.items():
                product[i + j] = _bounded(product.get(i + j, Fraction(0)) + x * y)
        a = product
    return a


def _calculus(node: Node) -> Node:
    body, var, *bounds = node.args
    if var.op != "name":
        raise FormulaError("expected differentiation or integration variable")
    coefficients = _polynomial(body, var.value)
    if node.op == "integral":
        lo, hi = map(_literal, bounds)
        total = Fraction(0)
        for n, c in coefficients.items():
            total = _bounded(total + c * (hi ** (n + 1) - lo ** (n + 1)) / (n + 1))
        return _ratio(total)
    # Evaluate the derivative by Horner's rule. Retain the original for unit checks.
    derivative = _number(0)
    for n in range(max(coefficients), 0, -1):
        term = _ratio(_bounded(n * coefficients.get(n, Fraction(0))))
        derivative = _op("+", _op("*", derivative, var), term)
    return Node("slope", (derivative, body, var))


def _sum(terms: tuple[Node, ...]) -> Node:
    total = terms[0]
    for item in terms[1:]:
        total = _op("+", total, item)
    return total


def _power(base: Node, n: int) -> Node:
    return Node("^", (base,), str(n))


def _expand(node: Node, edits: list[str]) -> Node:
    """Lower explicit conventions into scalar arithmetic, retaining domain checks."""
    op = node.op
    if op in {"diff", "integral"}:
        edits.append(f"{op} -> exact polynomial coefficients")
        return _calculus(node)
    args = tuple(_expand(a, edits) for a in node.args)
    if op in {"mean", "var", "svar", "sd"}:
        average = _op("/", _sum(args), _number(len(args)))
        if op == "mean":
            edits.append("mean -> equal weights")
            return average
        divisor = len(args) - int(op == "svar")
        edits.append(f"{op} -> squared deviations divided by {divisor}")
        squared = _sum(tuple(_power(_op("-", a, average), 2) for a in args))
        variance = _op("/", squared, _number(divisor))
        return _op("sqrt", variance) if op == "sd" else variance
    if op == "bps":
        edits.append("bps -> divide by 10000")
        return _op("/", _op("scalar", args[0]), _number(10000))
    if op in {"pv", "fv"}:
        cash, rate, _ = args
        edits.append(f"{op} -> constant discrete compounding")
        factor = _power(_op("growth", rate), _count(node.args[2]))
        return _op("/" if op == "pv" else "*", cash, factor)
    if op == "binom":
        n, k = map(_count, node.args[:2])
        if k > n:
            raise FormulaError("successes exceed trials")
        edits.append("binom -> mass for independent trials with common probability")
        p = _op("prob", args[2])
        result = _number(math.comb(n, k))
        # Omit zero powers at endpoints, still validating p for an empty trial.
        if k:
            result = _op("*", result, _power(p, k))
        if n > k:
            result = _op("*", result, _power(_op("-", _number(1), p), n - k))
        return result if n else _op("+", result, _op("*", _number(0), p))
    if op in {"det2", "solve2x", "solve2y"}:
        a, b, c, d, *rhs = args
        det = _op("-", _op("*", a, d), _op("*", b, c))
        if op == "det2":
            edits.append("det2 -> row-major determinant")
            return det
        e, f = rhs
        edits.append(f"{op} -> Cramer's rule")
        top = (
            _op("-", _op("*", e, d), _op("*", b, f))
            if op == "solve2x"
            else _op("-", _op("*", a, f), _op("*", e, c))
        )
        return _op("/", top, det)
    return Node(op, args, node.value)


def _inspect_size(node: Node) -> tuple[str, ...]:
    seen = 0
    names = set()

    def visit(current: Node, depth: int, degree: int) -> None:
        nonlocal seen
        seen += 1
        if current.op == "^":
            degree *= max(1, abs(int(current.value)))
        if seen > MAX_NODES or depth > 48 or degree > 32:
            raise FormulaError("expression expansion limit")
        if current.op == "name":
            names.add(current.value)
        for child in current.args:
            visit(child, depth + 1, degree)

    visit(node, 1, 1)
    if len(names) > MAX_VARIABLES:
        raise FormulaError("variable limit")
    return tuple(sorted(names))


def _compile(raw: str) -> tuple[Reading, Node]:
    parser = _Parser(raw)
    source = parser.expression()
    if parser.current:
        raise FormulaError("unexpected token or implicit multiplication")
    _inspect_size(source)
    expanded = _expand(source, parser.edits)
    names = _inspect_size(expanded)
    return Reading(raw, source, expanded.render(), names, tuple(parser.edits)), expanded


def parse(raw: str) -> Reading:
    """Return the original syntax tree and its scalar reconstruction, or raise FormulaError."""
    return _compile(raw)[0]


# Sign propagation is deliberately incomplete. A missed condition triggers review.
_ALL = frozenset((-1, 0, 1))
_SIGNS = {
    "real": _ALL,
    "integer": _ALL,
    "positive": frozenset((1,)),
    "negative": frozenset((-1,)),
    "nonnegative": frozenset((0, 1)),
    "nonzero": frozenset((-1, 1)),
    "probability": frozenset((0, 1)),
}
type Dimension = tuple[tuple[str, int], ...]
type Scalar = Fraction | Decimal


class _UnitError(ValueError):
    pass


class _DomainError(ValueError):
    pass


def _combine(a: Dimension, b: Dimension, n: int = 1) -> Dimension:
    powers = dict(a)
    for label, power in b:
        powers[label] = powers.get(label, 0) + power * n
    return tuple(sorted((k, v) for k, v in powers.items() if v))


def _unit(raw: str) -> Dimension:
    if type(raw) is not str or not 0 < len(raw) <= 64:
        raise FormulaError("invalid unit label")
    result: Dimension = ()
    for item in re.split(r"(?=[*/])", raw):
        found = re.fullmatch(r"([*/]?)(1|[a-zA-Z]{1,12})(?:\^(-?[1-9]))?", item)
        if not found or raw[0] in "/*":
            raise FormulaError("invalid unit expression")
        op, name, n = found.groups()
        if name != "1":
            result = _combine(result, ((name, int(n or 1)),), -1 if op == "/" else 1)
    return result


@dataclass(frozen=True)
class _Facts:
    dimension: Dimension = ()
    signs: frozenset[int] = _ALL
    exact: Fraction | None = None


def _sign(value: Scalar | int) -> int:
    return int(value > 0) - int(value < 0)


def _analyse(
    root: Node,
    domains: dict[str, str],
    units: dict[str, Dimension],
    required: list[str],
    pending: list[str],
) -> _Facts:
    def visit(node: Node) -> _Facts:
        op = node.op
        if op == "number":
            x = Fraction(node.value)
            return _Facts((), frozenset((_sign(x),)), x)
        if op == "pi":
            return _Facts((), frozenset((1,)))
        if op == "name":
            return _Facts(units.get(node.value, ()), _SIGNS[domains[node.value]])
        if op == "slope":
            numerator = visit(node.args[1]).dimension
            return _Facts(_combine(numerator, visit(node.args[2]).dimension, -1))
        children = tuple(visit(c) for c in node.args)
        a, b = children[0], children[-1]
        dim = a.dimension
        signs = _ALL

        def need(arg: Node, condition: str, known: bool) -> None:
            label = f"{arg.render()} {condition}"
            required.append(label)
            if not known:
                pending.append(label)

        if op in {"+", "-"}:
            if dim != b.dimension:
                raise _UnitError("addition or subtraction combines incompatible units")
            possible: set[int] = set()
            for xsign, ysign in itertools.product(a.signs, b.signs):
                ysign *= 1 if op == "+" else -1
                if xsign * ysign < 0:
                    possible.update(_ALL)
                else:
                    possible.add(_sign(xsign + ysign))
            signs = frozenset(possible)
        elif op in {"*", "/"}:
            if op == "/":
                need(node.args[1], "!= 0", 0 not in b.signs)
            dim = _combine(dim, b.dimension, -1 if op == "/" else 1)
            signs = frozenset(x * y for x in a.signs for y in b.signs)
        elif op == "neg":
            signs = frozenset(-x for x in a.signs)
        elif op == "^":
            power = int(node.value)
            if power <= 0:
                need(node.args[0], "!= 0", 0 not in a.signs)
            dim = _combine((), dim, power)
            signs = frozenset((_sign(x**power) if x else 0) for x in a.signs)
        elif op == "abs":
            signs = frozenset(abs(x) for x in a.signs)
        elif op == "sqrt":
            need(node.args[0], ">= 0", -1 not in a.signs)
            if any(k % 2 for _, k in dim):
                raise FormulaError("fractional unit exponent")
            dim = tuple((key, k // 2) for key, k in dim)
            signs = frozenset(abs(x) for x in a.signs)
        elif dim:
            raise _UnitError(f"{op} requires a dimensionless argument")
        elif op == "log":
            need(node.args[0], "> 0", a.signs == {1})
        elif op == "exp":
            signs = frozenset((1,))
        elif op == "growth":
            need(node.args[0], "> -1", -1 not in a.signs or (a.exact is not None and a.exact > -1))
            signs = frozenset((1,))
        elif op == "prob":
            item = node.args[0]
            known = (item.op == "name" and domains[item.value] == "probability") or (
                a.exact is not None and 0 <= a.exact <= 1
            )
            need(item, "in [0,1]", known)
            signs = frozenset((0, 1))
        elif op == "scalar":
            signs = a.signs
        if all(child.exact is not None for child in children) and op not in {"exp", "log", "sqrt"}:
            try:
                value = _operation(node, tuple(c.exact for c in children if c.exact is not None))
                if isinstance(value, Fraction):
                    return _Facts(dim, frozenset((_sign(value),)), value)
            except _DomainError:
                pass  # runtime samples report which side is undefined
        return _Facts(dim, signs)

    return visit(root)


def _decimal(value: Scalar) -> Decimal:
    return (
        value
        if isinstance(value, Decimal)
        else Decimal(value.numerator) / Decimal(value.denominator)
    )


def _binary[T: (Fraction, Decimal)](op: str, a: T, b: T) -> T:
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if not b:
        raise _DomainError("division by zero")
    return a / b


def _operation(node: Node, args: tuple[Scalar, ...]) -> Scalar:
    op = node.op
    a, b = args[0], args[-1]
    result: Scalar
    if op in {"+", "-", "*", "/"}:
        if isinstance(a, Fraction) and isinstance(b, Fraction):
            return _bounded(_binary(op, a, b))
        x, y = _decimal(a), _decimal(b)
        value = _binary(op, x, y)
        # Both precisions may erase a tiny residual after subtraction.
        if op in {"+", "-"} and x and y and abs(value) <= max(abs(x), abs(y)) * Decimal("1e-18"):
            raise ArithmeticError("cancellation")
        return value
    if op == "^":
        power = int(node.value)
        if not a and power <= 0:
            raise _DomainError("zero to nonpositive power")
        result = a**power
    elif op == "neg":
        result = -a
    elif op == "abs":
        result = a if a >= 0 else -a
    elif op == "prob":
        if not 0 <= a <= 1:
            raise _DomainError("probability outside [0,1]")
        result = a
    elif op == "growth":
        if a <= -1:
            raise _DomainError("invalid compounding rate")
        result = 1 + a
    elif op == "scalar":
        result = a
    elif op == "sqrt":
        if a < 0:
            raise _DomainError("negative radicand")
        if isinstance(a, Fraction):
            p, q = math.isqrt(a.numerator), math.isqrt(a.denominator)
            if p * p == a.numerator and q * q == a.denominator:
                return Fraction(p, q)
        result = _decimal(a).sqrt()
    elif op == "log":
        if a <= 0:
            raise _DomainError("nonpositive logarithm argument")
        if a != 1 and _decimal(a) == 1:
            raise ArithmeticError("logarithm precision loss")
        result = _decimal(a).ln()
    elif op == "exp":
        if not -100 <= a <= 100:
            raise FormulaError("exponential evaluation limit")
        result = _decimal(a).exp()
    else:
        raise FormulaError("unsupported operation")
    return _bounded(result) if isinstance(result, Fraction) else result


def _evaluate(node: Node, point: dict[str, Fraction]) -> Scalar:
    if node.op == "number":
        return Fraction(node.value)
    if node.op == "name":
        return point[node.value]
    if node.op == "pi":
        return +Decimal(
            "3.141592653589793238462643383279502884197169399375105820974944592307816406286"
        )
    if node.op == "slope":
        return _evaluate(node.args[0], point)
    return _operation(node, tuple(_evaluate(c, point) for c in node.args))


def _context(precision: int) -> Context:
    return Context(
        prec=precision,
        rounding="ROUND_HALF_EVEN",
        Emin=-500,
        Emax=500,
        capitals=1,
        clamp=0,
        traps=[InvalidOperation, DivisionByZero, Overflow, Subnormal, Underflow],
    )


def _close(a: Scalar, b: Scalar) -> bool:
    x, y = _decimal(a), _decimal(b)
    return abs(x - y) <= max(abs(x), abs(y)) * Decimal("1e-24")


def _checked(node: Node, point: dict[str, Fraction]) -> Scalar:
    with localcontext(_context(34)):
        low = _evaluate(node, point)
    if isinstance(low, Fraction):
        return low
    high = _evaluate(node, point)
    if not _close(low, high):
        raise ArithmeticError("precision disagreement")
    return high


def _sample(a: Node, b: Node, point: dict[str, Fraction]) -> Sample:
    issues: list[str] = []
    values: list[Scalar | None] = []
    unstable = False
    for tag, node in (("left", a), ("right", b)):
        try:
            values.append(_checked(node, point))
        except _DomainError as exc:
            issues.append(f"{tag}: {exc}")
            values.append(None)
        except (ArithmeticError, FormulaError):
            issues.append(f"{tag}: precision loss or arithmetic limit")
            unstable = True
            values.append(None)
    x, y = values
    reading = {key: str(value) for key, value in point.items()}
    left, right = (str(v) if v is not None else None for v in values)
    if x is None or y is None:
        return Sample(reading, left, right, "unstable" if unstable else "undefined", tuple(issues))
    if isinstance(x, Fraction) and isinstance(y, Fraction):
        return Sample(reading, left, right, "exact" if x == y else "different", basis="rational")
    return Sample(
        reading, left, right, "close" if _close(x, y) else "different", basis="decimal-34-68"
    )


def _points(domains: dict[str, str]) -> tuple[dict[str, Fraction], ...]:
    if not domains:
        return ({},)
    half = Fraction(1, 2)
    probes = (
        Fraction(0),
        Fraction(1),
        Fraction(-1),
        half,
        -half,
        Fraction(2),
        Fraction(-2),
        Fraction(1, 3),
        Fraction(3),
        Fraction(-3),
        Fraction(5),
    )
    series = []
    for kind in domains.values():
        series.append(
            [
                x
                for x in probes
                if _sign(x) in _SIGNS[kind]
                and (kind != "integer" or x.denominator == 1)
                and (kind != "probability" or x <= 1)
            ]
        )
    # Shared anchors, followed by deliberately unequal coordinates.
    count = max(map(len, series))
    rows: list[dict[str, Fraction]] = []
    for step in range(count):
        for offset in range(2):
            row = {
                name: values[(step + offset * i) % len(values)]
                for i, (name, values) in enumerate(zip(domains, series, strict=True))
            }
            if row not in rows:
                rows.append(row)
    # Separate coordinates even when several domains reuse short probe lists.
    for name, values in zip(domains, series, strict=True):
        row = {**rows[0], name: values[1]}
        if row not in rows:
            rows.append(row)
    return tuple(rows)


def _metadata(
    names: tuple[str, ...], declared: dict[str, str] | None, *, units: bool = False
) -> dict[str, str]:
    if type(declared) is not dict or len(declared) != len(names):
        raise FormulaError(
            "declare units for every variable" if units else "declare every variable domain"
        )
    for name in names:
        value = declared.get(name)
        if type(value) is not str or len(value) > 64 or (not units and value not in _SIGNS):
            raise FormulaError("unknown unit declaration" if units else "unknown variable domain")
    return {name: declared[name] for name in names}


def _symbolic(left: str, right: str, assumptions: dict[str, str]) -> Symbolic:
    try:
        response = run(
            "symbolic",
            {"left": left, "right": right, "assumptions": assumptions},
            b"",
            timeout=6,
            memory_mb=384,
        )
        if (
            set(response) != {"status", "method", "version"}
            or not all(type(value) is str and 0 < len(value) <= 96 for value in response.values())
            or response["status"] not in {"match", "inconclusive"}
        ):
            raise WorkerError("invalid worker response")
        return Symbolic(**response)
    except WorkerError as exc:
        return Symbolic("unavailable", str(exc))


def compare(
    left: str,
    right: str,
    *,
    assumptions: dict[str, str] | None = None,
    units: dict[str, str] | None = None,
    symbolic: bool = False,
) -> Comparison:
    """Compare readings over explicitly declared real domains.

    All variables need declarations. When supplied, units cover every variable.
    Rational disagreements are exact. Approximate tests use a relative tolerance
    of 1e-24, no absolute floor and two independent Decimal precisions.
    """
    first: Reading | None = None
    second: Reading | None = None
    domains: dict[str, str] = {}
    labels: dict[str, str] | None = None
    required: list[str] = []
    pending: list[str] = []
    samples: tuple[Sample, ...] = ()
    backend: Symbolic | None = None

    def report(status: Verdict, *reasons: str, witness: Sample | None = None) -> Comparison:
        return Comparison(
            status,
            tuple(reasons),
            first,
            second,
            domains,
            labels,
            tuple(dict.fromkeys(required)),
            samples,
            witness,
            backend,
        )

    if type(symbolic) is not bool:
        return report("review", "symbolic must be boolean")
    try:
        first, a = _compile(left)
        second, b = _compile(right)
    except FormulaError as exc:
        return report("review", str(exc))
    names = tuple(sorted(set(first.variables + second.variables)))
    if len(names) > MAX_VARIABLES:
        return report("review", "variable limit")
    try:
        domains = _metadata(names, {} if assumptions is None else assumptions)
        if units is not None:
            labels = _metadata(names, units, units=True)
        dimensions = {k: _unit(v) for k, v in (labels or {}).items()}
        with localcontext(_context(68)):
            lhs = _analyse(a, domains, dimensions, required, pending)
            rhs = _analyse(b, domains, dimensions, required, pending)
            if lhs.dimension != rhs.dimension:
                raise _UnitError("sides have incompatible units")
            samples = tuple(_sample(a, b, point) for point in _points(domains))
    except _UnitError as exc:
        return report("contradiction", str(exc))
    except FormulaError as exc:
        return report("unresolved", str(exc))
    except ArithmeticError:
        return report("review", "arithmetic limit")
    for sample in samples:
        if sample.result == "different":
            return report("contradiction", f"{sample.basis} counterexample", witness=sample)
    if any(s.result == "undefined" for s in samples):
        return report("unresolved", "undefined on a declared input")
    if any(s.result == "unstable" for s in samples):
        return report("review", "unstable calculation or resource limit")
    if pending:
        return report("review", "unestablished domain conditions", *dict.fromkeys(pending))
    if symbolic:
        backend = _symbolic(left, right, domains)
        if backend.status == "match":
            return report("symbolic", "symbolic identity and sample agreement")
        if backend.status == "unavailable":
            return report("review", "requested symbolic check unavailable")
        return report("review", "symbolic check inconclusive")
    if a == b:
        return report("consistent", "same scalar reconstruction")
    if not domains and samples[0].result == "exact":
        return report("consistent", "exact rational agreement")
    return report("numerical", "sample agreement only")
