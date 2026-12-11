"""The formula language: parse, check and evaluate formulas; the formula set; translation of GRAD v1 formulas.

A formula is one expression in a subset of Python syntax that defines a derived parameter. Its text is never
executed: `Expression.parse` hands it to `ast.parse(mode="eval")`, checks every node against what the language
allows, and compiles the accepted tree into a small tree of our own nodes that evaluates with numpy. The
language is described in docs/architecture.md, "Formulas".

Names that are not Python identifiers are written in backticks (`` `Ny.1` ``, `` `M изг` ``; a backtick inside
a name is doubled). They are replaced with placeholder identifiers before parsing. Every position the parser
reports is mapped back to the original text, so errors point at what the user typed, and names are read from
the text itself rather than from the parser, which normalises some characters in identifiers (NFKC).

`FormulaSet` holds the formulas of a project, keeps them free of cycles while they are edited and evaluates
them in dependency order. `translate_legacy` and `migrate_legacy` turn GRAD v1 formulas into this syntax.
"""

import ast
import copy
import heapq
import io
import keyword
import math
import re
import tokenize
import unicodedata
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any, NamedTuple, cast

import numpy as np
import pandas as pd

from grad.core.errors import (
    FormulaCycleError,
    FormulaError,
    FormulaReferenceError,
    LegacyFormulaError,
    LengthMismatchError,
)

# --- the language ---------------------------------------------------------------------------------------

#: Named constants. A parameter with one of these names must be written in backticks.
CONSTANTS: Mapping[str, float] = MappingProxyType({"pi": math.pi, "e": math.e})

_UNARY: Mapping[str, np.ufunc] = MappingProxyType(
    {
        "sin": np.sin,
        "cos": np.cos,
        "tan": np.tan,
        "arcsin": np.arcsin,
        "arccos": np.arccos,
        "arctan": np.arctan,
        "sinh": np.sinh,
        "cosh": np.cosh,
        "tanh": np.tanh,
        "sqrt": np.sqrt,
        "abs": np.absolute,
        "exp": np.exp,
        "log": np.log,
        "log10": np.log10,
        "floor": np.floor,
        "ceil": np.ceil,
        "deg2rad": np.deg2rad,
        "rad2deg": np.rad2deg,
    }
)
_BINARY: Mapping[str, np.ufunc] = MappingProxyType(
    {"arctan2": np.arctan2, "min": np.minimum, "max": np.maximum}
)

#: Functions a formula may call, each with its argument list as shown in messages and help.
FUNCTIONS: Mapping[str, str] = MappingProxyType(
    {
        **{name: f"{name}(x)" for name in _UNARY},
        "arctan2": "arctan2(y, x)",
        "min": "min(a, b)",
        "max": "max(a, b)",
        "clip": "clip(x, lo, hi)",
        "where": "where(cond, a, b)",
        "round": "round(x, n)",
        "between": "between(t1, t2)",
    }
)

#: Number of arguments each function takes, as (fewest, most).
_ARITY: Mapping[str, tuple[int, int]] = MappingProxyType(
    {
        **{name: (1, 1) for name in _UNARY},
        **{name: (2, 2) for name in _BINARY},
        "clip": (3, 3),
        "where": (3, 3),
        "round": (1, 2),
        "between": (2, 2),
    }
)

#: Decimals accepted by `round`; numpy returns NaN when 10**n overflows.
MAX_ROUND_DECIMALS = 100


def quote_name(name: str) -> str:
    """`name` as written in a formula: bare when it reads as a parameter name, otherwise in backticks."""
    if _is_bare_name(name):
        return name
    return "`" + name.replace("`", "``") + "`"


def _is_bare_name(name: str) -> bool:
    return (
        name.isidentifier()
        and not keyword.iskeyword(name)
        and name not in CONSTANTS
        and not name.startswith("__")
        and unicodedata.normalize("NFKC", name) == name
    )


# --- source text ----------------------------------------------------------------------------------------

_PLACEHOLDER = "__q{}__"


class _Source:
    """A formula's text prepared for `ast.parse`, with a map from parser positions back to the text.

    Backtick names become placeholders and every whitespace character becomes a space, so the code is one line
    and keeps the length of the text outside backticks. Leading spaces are dropped, since Python reads them as
    an indent.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        parts: list[str] = []
        starts: list[int] = []
        ends: list[int] = [0]
        quoted: dict[int, str] = {}
        size = 0
        i = 0
        while i < len(text):
            char = text[i]
            if char == "`":
                name, after = _read_quoted(text, i)
                placeholder = _PLACEHOLDER.format(len(quoted))
                quoted[size] = name
                parts.append(placeholder)
                starts.extend([i] * len(placeholder))
                ends.extend([after] * len(placeholder))
                size += len(placeholder)
                i = after
                continue
            if char == "#":
                raise FormulaError(
                    "'#' is not allowed; write a name that contains it in backticks",
                    position=i,
                    end=i + 1,
                    token="#",
                )
            parts.append(" " if char.isspace() else char)
            starts.append(i)
            ends.append(i + 1)
            size += 1
            i += 1
        starts.append(len(text))

        code = "".join(parts)
        lead = len(code) - len(code.lstrip(" "))
        self.code = code[lead:]
        self.quoted = {offset - lead: name for offset, name in quoted.items()}
        """Code offset of each placeholder -> the parameter name written in backticks there."""
        self._starts = starts[lead:]
        self._ends = ends[lead:]
        self._char_of_byte = None if self.code.isascii() else _byte_map(self.code)

    def char(self, byte_offset: int) -> int:
        """Code character index of a UTF-8 byte offset, as `ast` reports column offsets."""
        return byte_offset if self._char_of_byte is None else self._char_of_byte[byte_offset]

    def code_span(self, node: ast.AST) -> tuple[int, int]:
        """Start and end of `node` as character indices into the code."""
        located = cast(Any, node)
        return self.char(located.col_offset), self.char(located.end_col_offset)

    def text_span(self, code_start: int, code_end: int) -> tuple[int, int]:
        """Start and end in the original text of the code characters `code_start:code_end`."""
        return self._starts[code_start], self._ends[code_end] if code_end > code_start else self._starts[
            code_start
        ]

    def error(self, reason: str, code_start: int, code_end: int) -> FormulaError:
        start, end = self.text_span(code_start, code_end)
        return FormulaError(reason, position=start, end=end, token=self.text[start:end])

    def node_error(self, reason: str, node: ast.AST) -> FormulaError:
        return self.error(reason, *self.code_span(node))

    def find(self, pattern: str, code_start: int, code_end: int) -> tuple[int, int]:
        """Code span of the first match of `pattern` in `code[code_start:code_end]`, or that whole range."""
        match = re.compile(pattern).search(self.code, code_start, code_end)
        return (match.start(), match.end()) if match else (code_start, code_end)

    def syntax_error(self, exc: SyntaxError) -> FormulaError:
        size = len(self.code)
        on_line = exc.lineno == 1 and exc.offset is not None and exc.offset >= 1
        start = min(cast(int, exc.offset) - 1, size) if on_line else size
        if start >= size:
            reason = (
                "the formula is incomplete" if exc.msg == "invalid syntax" else f"syntax error: {exc.msg}"
            )
            return self.error(reason, size, size)
        end = start + 1
        if exc.end_lineno == 1 and exc.end_offset is not None and exc.end_offset - 1 > start:
            end = min(exc.end_offset - 1, size)
        return self.error(f"syntax error: {exc.msg}", start, end)


def _read_quoted(text: str, opening: int) -> tuple[str, int]:
    """The name in backticks starting at `text[opening]` and the index just past its closing backtick."""
    parts: list[str] = []
    i = opening + 1
    while True:
        closing = text.find("`", i)
        if closing < 0:
            raise FormulaError(
                "a name in backticks is not closed",
                position=opening,
                end=len(text),
                token=text[opening:],
            )
        parts.append(text[i:closing])
        if text.startswith("`", closing + 1):
            parts.append("`")
            i = closing + 2
            continue
        name = "".join(parts)
        if not name:
            raise FormulaError(
                "the name in backticks is empty",
                position=opening,
                end=closing + 1,
                token=text[opening : closing + 1],
            )
        return name, closing + 1


def _byte_map(code: str) -> list[int]:
    result: list[int] = []
    for index, char in enumerate(code):
        result.extend([index] * len(char.encode("utf-8", "surrogatepass")))
    result.append(len(code))
    return result


# --- compiled formulas ----------------------------------------------------------------------------------


class _Env(NamedTuple):
    values: Mapping[str, np.ndarray]
    time: np.ndarray


def _as_number(value: Any) -> np.ndarray:
    """A value as float64; conditions count as 1.0 and 0.0."""
    array = np.asarray(value)
    return array.astype(np.float64) if array.dtype == np.bool_ else array


class _Node:
    """A node of a compiled formula. `is_condition` tells whether it yields booleans."""

    __slots__ = ("is_condition",)

    def __init__(self, *, is_condition: bool = False) -> None:
        self.is_condition = is_condition

    def evaluate(self, env: _Env) -> Any:
        raise NotImplementedError


class _Number(_Node):
    __slots__ = ("value",)

    def __init__(self, value: float) -> None:
        super().__init__()
        self.value = np.float64(value)

    def evaluate(self, env: _Env) -> Any:
        return self.value


class _Parameter(_Node):
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name

    def evaluate(self, env: _Env) -> Any:
        return env.values[self.name]


class _Apply(_Node):
    """A numpy function of numbers: arithmetic, negation and the functions of `FUNCTIONS`."""

    __slots__ = ("function", "args")

    def __init__(self, function: Callable[..., Any], *args: _Node) -> None:
        super().__init__()
        self.function = function
        self.args = args

    def evaluate(self, env: _Env) -> Any:
        return self.function(*(_as_number(arg.evaluate(env)) for arg in self.args))


class _Logic(_Node):
    """`&`, `|` or `~` of conditions."""

    __slots__ = ("function", "args")

    def __init__(self, function: np.ufunc, *args: _Node) -> None:
        super().__init__(is_condition=True)
        self.function = function
        self.args = args

    def evaluate(self, env: _Env) -> Any:
        return self.function(*(arg.evaluate(env) for arg in self.args))


class _Compare(_Node):
    """A comparison, possibly chained: `a < b < c` is `(a < b) & (b < c)`, with `b` evaluated once."""

    __slots__ = ("operands", "functions")

    def __init__(self, operands: Sequence[_Node], functions: Sequence[np.ufunc]) -> None:
        super().__init__(is_condition=True)
        self.operands = tuple(operands)
        self.functions = tuple(functions)

    def evaluate(self, env: _Env) -> Any:
        left = _as_number(self.operands[0].evaluate(env))
        result: Any = None
        for function, operand in zip(self.functions, self.operands[1:], strict=True):
            right = _as_number(operand.evaluate(env))
            step = function(left, right)
            result = step if result is None else np.logical_and(result, step)
            left = right
        return result


class _Where(_Node):
    __slots__ = ("condition", "if_true", "if_false")

    def __init__(self, condition: _Node, if_true: _Node, if_false: _Node) -> None:
        super().__init__(is_condition=if_true.is_condition and if_false.is_condition)
        self.condition = condition
        self.if_true = if_true
        self.if_false = if_false

    def evaluate(self, env: _Env) -> Any:
        a = self.if_true.evaluate(env)
        b = self.if_false.evaluate(env)
        if not self.is_condition:
            a, b = _as_number(a), _as_number(b)
        return np.where(self.condition.evaluate(env), a, b)


class _Round(_Node):
    __slots__ = ("operand", "decimals")

    def __init__(self, operand: _Node, decimals: int) -> None:
        super().__init__()
        self.operand = operand
        self.decimals = decimals

    def evaluate(self, env: _Env) -> Any:
        return np.round(_as_number(self.operand.evaluate(env)), self.decimals)


class _Between(_Node):
    """`t1 <= time < t2` over the working time axis."""

    __slots__ = ("low", "high")

    def __init__(self, low: _Node, high: _Node) -> None:
        super().__init__(is_condition=True)
        self.low = low
        self.high = high

    def evaluate(self, env: _Env) -> Any:
        low = _as_number(self.low.evaluate(env))
        high = _as_number(self.high.evaluate(env))
        return np.logical_and(env.time >= low, env.time < high)


# --- checking and compiling -----------------------------------------------------------------------------

_ARITHMETIC: Mapping[type[ast.operator], np.ufunc] = MappingProxyType(
    {
        ast.Add: np.add,
        ast.Sub: np.subtract,
        ast.Mult: np.multiply,
        ast.Div: np.true_divide,
        ast.Pow: np.power,
        ast.Mod: np.mod,
    }
)
_LOGIC: Mapping[type[ast.operator], tuple[np.ufunc, str]] = MappingProxyType(
    {ast.BitAnd: (np.logical_and, "&"), ast.BitOr: (np.logical_or, "|")}
)
_FORBIDDEN_OPERATORS: Mapping[type[ast.operator], tuple[str, str]] = MappingProxyType(
    {
        ast.FloorDiv: ("//", "; use floor(a / b)"),
        ast.BitXor: ("^", "; use ** for powers"),
        ast.MatMult: ("@", ""),
        ast.LShift: ("<<", ""),
        ast.RShift: (">>", ""),
    }
)
_COMPARISONS: Mapping[type[ast.cmpop], np.ufunc] = MappingProxyType(
    {
        ast.Eq: np.equal,
        ast.NotEq: np.not_equal,
        ast.Lt: np.less,
        ast.LtE: np.less_equal,
        ast.Gt: np.greater,
        ast.GtE: np.greater_equal,
    }
)
_FORBIDDEN_COMPARISONS: Mapping[type[ast.cmpop], str] = MappingProxyType(
    {ast.In: r"\bin\b", ast.NotIn: r"\bnot\s+in\b", ast.Is: r"\bis\b", ast.IsNot: r"\bis\s+not\b"}
)
_FORBIDDEN_CONSTRUCTS: Mapping[type[ast.AST], str] = MappingProxyType(
    {
        ast.List: "lists are not allowed",
        ast.Dict: "dictionaries are not allowed",
        ast.Set: "sets are not allowed",
        ast.ListComp: "comprehensions are not allowed",
        ast.SetComp: "comprehensions are not allowed",
        ast.DictComp: "comprehensions are not allowed",
        ast.GeneratorExp: "comprehensions are not allowed",
        ast.NamedExpr: "assignments are not allowed",
        ast.JoinedStr: "text values are not allowed",
        ast.Starred: "'*' is not allowed",
        ast.Slice: "slices are not allowed",
        ast.Await: "'await' is not allowed",
        ast.Yield: "'yield' is not allowed",
        ast.YieldFrom: "'yield' is not allowed",
    }
)


class Reference(NamedTuple):
    """A place where a formula names a parameter: `text[start:end]` is the name as written there."""

    name: str
    start: int
    end: int


class _Compiler:
    """Checks a parsed formula node by node and compiles it. Collects the parameter references on the way."""

    def __init__(self, source: _Source) -> None:
        self.source = source
        self.references: list[Reference] = []
        self._handlers: dict[type[ast.AST], Callable[[Any], _Node]] = {
            ast.Constant: self._constant,
            ast.Name: self._name,
            ast.UnaryOp: self._unary,
            ast.BinOp: self._binary,
            ast.BoolOp: self._boolean,
            ast.Compare: self._compare,
            ast.Call: self._call,
            ast.IfExp: self._if_else,
            ast.Attribute: self._attribute,
            ast.Subscript: self._subscript,
            ast.Lambda: self._lambda,
            ast.Tuple: self._tuple,
        }

    def compile(self, node: ast.expr) -> _Node:
        handler = self._handlers.get(type(node))
        if handler is None:
            reason = _FORBIDDEN_CONSTRUCTS.get(type(node))
            if reason is None:
                start, end = self.source.code_span(node)
                reason = f"{self.source.code[start:end]!r} is not allowed"
            raise self.source.node_error(reason, node)
        return handler(node)

    # --- values

    def _constant(self, node: ast.Constant) -> _Node:
        value = node.value
        if isinstance(value, bool):
            reason = "True and False are not allowed; write a condition such as x > 0"
        elif isinstance(value, str | bytes):
            reason = "text values are not allowed; write names with spaces or dots in backticks, e.g. `M изг`"
        elif isinstance(value, complex):
            reason = "complex numbers are not allowed"
        elif isinstance(value, int | float):
            try:
                return _Number(float(value))
            except OverflowError:
                reason = "the number is too large"
        else:
            reason = f"{value!r} is not allowed"
        raise self.source.node_error(reason, node)

    def _name(self, node: ast.Name) -> _Node:
        start, end = self.source.code_span(node)
        spelling = self.source.code[start:end]
        quoted = self.source.quoted.get(start)
        if quoted is not None and spelling == node.id:
            return self._reference(quoted, start, end)
        if spelling.startswith("__"):
            raise self.source.error("names starting with __ are not allowed", start, end)
        if spelling in CONSTANTS:
            return _Number(CONSTANTS[spelling])
        return self._reference(spelling, start, end)

    def _reference(self, name: str, code_start: int, code_end: int) -> _Node:
        self.references.append(Reference(name, *self.source.text_span(code_start, code_end)))
        return _Parameter(name)

    # --- operators

    def _unary(self, node: ast.UnaryOp) -> _Node:
        if isinstance(node.op, ast.Not):
            start, _ = self.source.code_span(node)
            raise self.source.error("use ~ instead of 'not' to negate a condition", start, start + 3)
        operand = self.compile(node.operand)
        if isinstance(node.op, ast.USub):
            return _Apply(np.negative, operand)
        if isinstance(node.op, ast.UAdd):
            return _Apply(np.positive, operand)
        self._require_condition(operand, node.operand, "'~' negates a condition, but this is a number")
        return _Logic(np.logical_not, operand)

    def _binary(self, node: ast.BinOp) -> _Node:
        left = self.compile(node.left)
        op = type(node.op)
        if op in _FORBIDDEN_OPERATORS:
            symbol, hint = _FORBIDDEN_OPERATORS[op]
            _, left_end = self.source.code_span(node.left)
            right_start, _ = self.source.code_span(node.right)
            start, end = self.source.find(re.escape(symbol), left_end, right_start)
            raise self.source.error(f"operator '{symbol}' is not allowed{hint}", start, end)
        right = self.compile(node.right)
        if op in _LOGIC:
            function, symbol = _LOGIC[op]
            reason = (
                f"'{symbol}' combines conditions, but this is a number; put each comparison in parentheses, "
                f"e.g. (a > 0) {symbol} (b < 1)"
            )
            self._require_condition(left, node.left, reason)
            self._require_condition(right, node.right, reason)
            return _Logic(function, left, right)
        return _Apply(_ARITHMETIC[op], left, right)

    def _boolean(self, node: ast.BoolOp) -> _Node:
        self.compile(node.values[0])
        word, symbol = ("and", "&") if isinstance(node.op, ast.And) else ("or", "|")
        _, first_end = self.source.code_span(node.values[0])
        second_start, _ = self.source.code_span(node.values[1])
        start, end = self.source.find(rf"\b{word}\b", first_end, second_start)
        raise self.source.error(f"use {symbol} instead of '{word}' to combine conditions", start, end)

    def _compare(self, node: ast.Compare) -> _Node:
        operands = [self.compile(node.left)]
        functions: list[np.ufunc] = []
        previous = node.left
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            pattern = _FORBIDDEN_COMPARISONS.get(type(op))
            if pattern is not None:
                _, previous_end = self.source.code_span(previous)
                comparator_start, _ = self.source.code_span(comparator)
                start, end = self.source.find(pattern, previous_end, comparator_start)
                word = self.source.code[start:end]
                raise self.source.error(
                    f"'{word}' is not allowed; compare values with == != < <= > >=", start, end
                )
            functions.append(_COMPARISONS[type(op)])
            operands.append(self.compile(comparator))
            previous = comparator
        return _Compare(operands, functions)

    def _if_else(self, node: ast.IfExp) -> _Node:
        _, body_end = self.source.code_span(node.body)
        test_start, _ = self.source.code_span(node.test)
        start, end = self.source.find(r"\bif\b", body_end, test_start)
        raise self.source.error("use where(condition, a, b) instead of 'if ... else'", start, end)

    # --- forbidden access

    def _attribute(self, node: ast.Attribute) -> _Node:
        self.compile(node.value)
        _, value_end = self.source.code_span(node.value)
        _, node_end = self.source.code_span(node)
        start, _ = self.source.find(r"\.", value_end, node_end)
        raise self.source.error(
            "attribute access is not allowed; call functions by name, e.g. sin(x)", start, node_end
        )

    def _subscript(self, node: ast.Subscript) -> _Node:
        self.compile(node.value)
        _, value_end = self.source.code_span(node.value)
        _, node_end = self.source.code_span(node)
        start, _ = self.source.find(r"\[", value_end, node_end)
        raise self.source.error("indexing with [] is not allowed", start, node_end)

    def _lambda(self, node: ast.Lambda) -> _Node:
        start, _ = self.source.code_span(node)
        raise self.source.error("'lambda' is not allowed", start, start + len("lambda"))

    def _tuple(self, node: ast.Tuple) -> _Node:
        if not node.elts:
            raise self.source.node_error("empty parentheses are not allowed", node)
        self.compile(node.elts[0])
        _, first_end = self.source.code_span(node.elts[0])
        _, node_end = self.source.code_span(node)
        start, end = self.source.find(",", first_end, node_end)
        raise self.source.error("commas are only allowed between the arguments of a function", start, end)

    # --- calls

    def _call(self, node: ast.Call) -> _Node:
        name = self._function_name(node.func)
        if node.keywords:
            raise self.source.node_error(
                f"function {name} takes its arguments in order, without names: {FUNCTIONS[name]}",
                node.keywords[0],
            )
        args = node.args
        fewest, most = _ARITY[name]
        if not fewest <= len(args) <= most:
            count = f"{fewest} or {most}" if fewest != most else str(fewest)
            noun = "argument" if count == "1" else "arguments"
            raise self.source.node_error(f"function {name} takes {count} {noun}: {FUNCTIONS[name]}", node)
        if name == "where":
            condition = self.compile(args[0])
            self._require_condition(
                condition, args[0], "the first argument of where must be a condition, e.g. where(x > 0, a, b)"
            )
            return _Where(condition, self.compile(args[1]), self.compile(args[2]))
        if name == "round":
            operand = self.compile(args[0])
            return _Round(operand, self._decimals(args[1]) if len(args) == 2 else 0)
        compiled = [self.compile(arg) for arg in args]
        if name == "between":
            return _Between(*compiled)
        if name == "clip":
            return _Apply(np.clip, *compiled)
        return _Apply(_UNARY.get(name) or _BINARY[name], *compiled)

    def _function_name(self, func: ast.expr) -> str:
        if not isinstance(func, ast.Name):
            self.compile(func)  # reports attribute access (np.sin) and the like with a precise message
            raise self.source.node_error("only functions can be called", func)
        start, end = self.source.code_span(func)
        spelling = self.source.code[start:end]
        if self.source.quoted.get(start) is not None and spelling == func.id:
            raise self.source.error("only functions can be called; this is a parameter name", start, end)
        if spelling.startswith("__"):
            raise self.source.error("names starting with __ are not allowed", start, end)
        if spelling not in FUNCTIONS:
            raise self.source.error(f"unknown function {spelling!r}", start, end)
        return spelling

    def _decimals(self, node: ast.expr) -> int:
        value = node
        sign = 1
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
            sign = -1 if isinstance(node.op, ast.USub) else 1
            value = node.operand
        if (
            isinstance(value, ast.Constant)
            and isinstance(value.value, int)
            and not isinstance(value.value, bool)
            and abs(value.value) <= MAX_ROUND_DECIMALS
        ):
            return sign * value.value
        raise self.source.node_error(
            f"the number of decimals must be a whole number from {-MAX_ROUND_DECIMALS} to "
            f"{MAX_ROUND_DECIMALS}, written as is, e.g. round(x, 3)",
            node,
        )

    def _require_condition(self, compiled: _Node, node: ast.expr, reason: str) -> None:
        if not compiled.is_condition:
            raise self.source.node_error(reason, node)


# --- expressions ----------------------------------------------------------------------------------------


class Expression:
    """A parsed and checked formula, ready to evaluate. Create it with `Expression.parse`."""

    __slots__ = ("_text", "_root", "_references")

    def __init__(self, text: str, root: _Node, references: Sequence[Reference]) -> None:
        self._text = text
        self._root = root
        self._references = tuple(references)

    @classmethod
    def parse(cls, text: str) -> "Expression":
        """Parse and check `text`. Raises `FormulaError` naming the offending token and its position."""
        if not isinstance(text, str):
            raise FormulaError(f"a formula must be text, got {text!r}")
        source = _Source(text)
        if not source.code:
            raise FormulaError("the formula is empty", position=0, end=len(text), token=text)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # SyntaxWarnings concern constructs refused below anyway
                tree = ast.parse(source.code, mode="eval")
        except SyntaxError as exc:
            raise source.syntax_error(exc) from exc
        except (RecursionError, MemoryError) as exc:
            raise FormulaError("the formula is too long or too deeply nested") from exc
        except ValueError as exc:  # characters that cannot be encoded, such as lone surrogates
            raise FormulaError("the formula contains characters that are not valid text") from exc
        compiler = _Compiler(source)
        try:
            root = compiler.compile(tree.body)
        except RecursionError as exc:
            raise FormulaError("the formula is too long or too deeply nested") from exc
        return cls(text, root, compiler.references)

    @property
    def text(self) -> str:
        return self._text

    @property
    def references(self) -> tuple[Reference, ...]:
        """Every place the formula names a parameter, in text order."""
        return self._references

    @property
    def names(self) -> tuple[str, ...]:
        """The parameters the formula uses, each once, in order of first appearance."""
        return tuple(dict.fromkeys(ref.name for ref in self._references))

    @property
    def is_condition(self) -> bool:
        """True if the formula yields a condition; its values are then 1.0 and 0.0."""
        return self._root.is_condition

    def evaluate(self, data: "pd.DataFrame | Mapping[str, Any]", time: Any) -> np.ndarray:
        """Evaluate over `data` (parameter name -> values) and the time axis `time`; one value per sample.

        Returns a new float64 array as long as `time`. Raises `FormulaReferenceError` for a parameter that is
        not in `data` and `LengthMismatchError` if a parameter has a different length than `time`.
        """
        time_axis = _time_axis(time)
        values: dict[str, np.ndarray] = {}
        for ref in self._references:
            if ref.name in values:
                continue
            if ref.name not in data:
                raise FormulaReferenceError(
                    f"unknown parameter {ref.name!r}",
                    ref.name,
                    position=ref.start,
                    end=ref.end,
                    token=self._text[ref.start : ref.end],
                )
            values[ref.name] = _column(data, ref.name, len(time_axis))
        return self._evaluate(values, time_axis)

    def _evaluate(self, values: Mapping[str, np.ndarray], time: np.ndarray) -> np.ndarray:
        try:
            with np.errstate(all="ignore"):
                result = self._root.evaluate(_Env(values, time))
        except RecursionError as exc:
            raise FormulaError("the formula is too long or too deeply nested") from exc
        array = np.asarray(result)
        if array.ndim == 0:
            return np.full(len(time), array, dtype=np.float64)
        return array.astype(np.float64, copy=True)  # never hands out an input column itself

    def renamed(self, old: str, new: str) -> str:
        """The formula text with every reference to `old` replaced by `new`; nothing else changes."""
        pieces: list[str] = []
        last = 0
        for ref in self._references:
            if ref.name == old:
                pieces += [self._text[last : ref.start], quote_name(new)]
                last = ref.end
        pieces.append(self._text[last:])
        return "".join(pieces)

    def __repr__(self) -> str:
        return f"Expression({self._text!r})"


def parse_formula(text: str) -> Expression:
    """Parse and check a formula. Same as `Expression.parse`."""
    return Expression.parse(text)


def _time_axis(time: Any) -> np.ndarray:
    axis = np.asarray(time, dtype=np.float64)
    if axis.ndim != 1:
        raise ValueError(f"The time axis must be one-dimensional, got shape {axis.shape}.")
    return axis


def _column(data: "pd.DataFrame | Mapping[str, Any]", name: str, size: int) -> np.ndarray:
    values = data[name]
    if isinstance(values, pd.Series):
        column = values.to_numpy(dtype=np.float64)
    else:
        column = np.asarray(values, dtype=np.float64)
    if column.shape != (size,):
        length = column.shape[0] if column.ndim == 1 else column.size
        raise LengthMismatchError(
            f"Parameter {name!r} has {length} values, but the time axis has {size}.",
            {name: length, "time": size},
        )
    return column


# --- the formula set ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Formula:
    """The formula of one derived parameter."""

    name: str
    text: str
    legacy: bool = False
    """True for a GRAD v1 formula that could not be translated: kept as text, never evaluated."""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise FormulaError(f"a formula needs a parameter name, got {self.name!r}")
        if not isinstance(self.text, str):
            raise FormulaError(f"the formula for {self.name!r} must be text, got {self.text!r}")
        if not isinstance(self.legacy, bool):
            raise FormulaError(f"the legacy flag of {self.name!r} must be True or False, got {self.legacy!r}")


@dataclass(frozen=True, slots=True)
class FormulaResults:
    """Values and errors of evaluating a `FormulaSet`, both in the set's order."""

    values: Mapping[str, np.ndarray]
    """Derived parameter -> its values, for every formula that could be evaluated."""
    errors: Mapping[str, FormulaError]
    """Derived parameter -> why it could not be evaluated."""


_Parsed = Expression | FormulaError


class FormulaSet(Mapping[str, Formula]):
    """The formulas of a project: derived parameter name -> `Formula`, in the order they were added.

    Immutable: `add`, `update`, `remove` and `rename` return a new set. They raise `FormulaError` for text
    that does not parse, a formula for a raw parameter, and a formula that refers to itself or closes a cycle
    (`FormulaCycleError`). Names that are not parameters yet are accepted, so a formula may be added before
    the one it uses.

    The constructor keeps any formulas it is given, so a project file with a broken formula still opens;
    their problems are reported by `problems` and `evaluate`. It refuses only structural faults: two formulas
    for one name, or a formula for a raw parameter.
    """

    __slots__ = ("_formulas", "_parsed", "_raw_names")

    def __init__(
        self,
        formulas: "FormulaSet | Mapping[str, str] | Iterable[Formula]" = (),
        *,
        raw_names: Iterable[str] = (),
    ) -> None:
        """Create a set from formulas, or from a mapping of parameter name -> formula text.

        `raw_names` are the raw parameters: formulas may use them but not define them.
        """
        known: Mapping[str, _Parsed] = {}
        if isinstance(formulas, FormulaSet):
            items = list(formulas.values())
            known = formulas._parsed
        elif isinstance(formulas, Mapping):
            items = [Formula(name, text) for name, text in cast(Mapping[str, str], formulas).items()]
        else:
            items = list(formulas)
        raw = frozenset(raw_names)
        table: dict[str, Formula] = {}
        for formula in items:
            if not isinstance(formula, Formula):
                raise FormulaError(f"expected a Formula, got {formula!r}")
            if formula.name in table:
                raise FormulaError(f"{formula.name!r} has more than one formula")
            if formula.name in raw:
                raise FormulaError(_raw_target(formula.name))
            table[formula.name] = formula
        self._formulas = table
        self._raw_names = raw
        self._parsed = {
            name: known[name] if name in known else _parse(formula)
            for name, formula in table.items()
            if not formula.legacy
        }

    @classmethod
    def _make(
        cls, formulas: dict[str, Formula], parsed: dict[str, _Parsed], raw_names: frozenset[str]
    ) -> "FormulaSet":
        result = cls.__new__(cls)
        result._formulas = formulas
        result._parsed = parsed
        result._raw_names = raw_names
        return result

    # --- mapping

    def __getitem__(self, name: str) -> Formula:
        return self._formulas[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._formulas)

    def __len__(self) -> int:
        return len(self._formulas)

    def __repr__(self) -> str:
        return f"FormulaSet({list(self._formulas.values())!r})"

    @property
    def raw_names(self) -> frozenset[str]:
        """The raw parameters: formulas may use them but not define them."""
        return self._raw_names

    # --- queries

    def references(self, name: str) -> tuple[str, ...]:
        """The parameters the formula of `name` uses; empty if it is legacy or does not parse."""
        parsed = self._parsed.get(self._formula(name).name)
        return parsed.names if isinstance(parsed, Expression) else ()

    def dependents(self, name: str) -> tuple[str, ...]:
        """The formulas that use `name` directly, in set order."""
        return tuple(
            target
            for target, parsed in self._parsed.items()
            if isinstance(parsed, Expression) and name in parsed.names
        )

    def order(self, available: Iterable[str] | None = None) -> tuple[str, ...]:
        """The order in which the formulas that can be evaluated are evaluated: each after those it uses.

        `available` are the parameters of the data the formulas run on; the raw parameters by default.
        """
        return self._plan(self._available(available))[0]

    def problems(self, available: Iterable[str] | None = None) -> Mapping[str, FormulaError]:
        """Derived parameter -> why its formula cannot be evaluated, in set order. Empty when all can be.

        `available` are the parameters of the data the formulas run on; the raw parameters by default.
        """
        return self._plan(self._available(available))[1]

    # --- changes

    def add(self, name: str, text: str, *, legacy: bool = False) -> "FormulaSet":
        """A new set with a formula for the new parameter `name`, after the existing ones."""
        if name in self._raw_names:
            raise FormulaError(_raw_target(name))
        if name in self._formulas:
            raise FormulaError(f"{name!r} already has a formula")
        return self._with(Formula(name, text, legacy))

    def update(self, name: str, text: str) -> "FormulaSet":
        """A new set in which `name` has the formula `text`. A legacy formula becomes an ordinary one."""
        self._formula(name)
        return self._with(Formula(name, text))

    def remove(self, name: str) -> "FormulaSet":
        """A new set without the formula of `name`. Formulas that use it are kept and report it as unknown."""
        self._formula(name)
        formulas = {key: value for key, value in self._formulas.items() if key != name}
        parsed = {key: value for key, value in self._parsed.items() if key != name}
        return FormulaSet._make(formulas, parsed, self._raw_names)

    def rename(self, old: str, new: str) -> "FormulaSet":
        """A new set in which parameter `old` is called `new`, and every formula using it says so.

        `old` may be a derived parameter, whose formula moves to the new name, or a raw parameter. Only the
        references change in each text. Legacy formulas and formulas that do not parse are left as written.
        """
        if not isinstance(new, str) or not new:
            raise FormulaError(f"a parameter name must be a non-empty string, got {new!r}")
        if old not in self._formulas and old not in self._raw_names:
            raise FormulaError(f"there is no parameter named {old!r}")
        if new == old:
            return self
        if new in self._formulas or new in self._raw_names:
            raise FormulaError(f"there already is a parameter named {new!r}")
        formulas: dict[str, Formula] = {}
        parsed: dict[str, _Parsed] = {}
        for name, formula in self._formulas.items():
            key = new if name == old else name
            expression = self._parsed.get(name)
            if isinstance(expression, Expression) and old in expression.names:
                formula = replace(formula, name=key, text=expression.renamed(old, new))
                parsed[key] = _parse(formula)
            else:
                formula = replace(formula, name=key)
                if expression is not None:
                    parsed[key] = (
                        expression.with_parameter(key) if isinstance(expression, FormulaError) else expression
                    )
            formulas[key] = formula
        raw = self._raw_names
        if old in raw:
            raw = (raw - {old}) | {new}
        result = FormulaSet._make(formulas, parsed, raw)
        if new in formulas:
            result._check_cycle(new)
        else:
            for dependent in result.dependents(new):
                result._check_cycle(dependent)
        return result

    # --- evaluation

    def evaluate(self, data: "pd.DataFrame | Mapping[str, Any]", time: Any) -> FormulaResults:
        """Evaluate every formula that can be evaluated over `data` and the time axis `time`.

        `data` maps parameter names to values, one per sample of `time`. Formulas run in dependency order. A
        formula that cannot be evaluated, and every formula that uses it, is left out of the values and listed
        in the errors instead; the others are still computed. Values are new float64 arrays, never rounded.
        Raises `LengthMismatchError` if a parameter of `data` that a formula uses has the wrong length.
        """
        time_axis = _time_axis(time)
        names = data.columns if isinstance(data, pd.DataFrame) else data.keys()
        order, errors = self._plan(frozenset(names))
        values: dict[str, np.ndarray] = {}
        computed: dict[str, np.ndarray] = {}
        for name in order:
            expression = cast(Expression, self._parsed[name])
            for used in expression.names:
                if used not in values:
                    values[used] = _column(data, used, len(time_axis))
            values[name] = computed[name] = expression._evaluate(values, time_axis)
        return FormulaResults(
            values=MappingProxyType({name: computed[name] for name in self._formulas if name in computed}),
            errors=MappingProxyType(dict(errors)),
        )

    # --- internals

    def _formula(self, name: str) -> Formula:
        try:
            return self._formulas[name]
        except KeyError:
            raise FormulaError(f"there is no formula for {name!r}") from None

    def _available(self, available: Iterable[str] | None) -> frozenset[str]:
        return self._raw_names if available is None else frozenset(available)

    def _with(self, formula: Formula) -> "FormulaSet":
        """A new set with `formula` added or replaced, refused if its text is invalid or makes a cycle."""
        formulas = dict(self._formulas)
        formulas[formula.name] = formula
        parsed = dict(self._parsed)
        parsed.pop(formula.name, None)
        if not formula.legacy:
            expression = _parse(formula)
            if isinstance(expression, FormulaError):
                raise expression
            parsed[formula.name] = expression
        result = FormulaSet._make(formulas, parsed, self._raw_names)
        result._check_cycle(formula.name)
        return result

    def _graph(self) -> dict[str, list[str]]:
        """Formula -> the formulas it uses."""
        return {
            name: [used for used in parsed.names if used in self._formulas]
            for name, parsed in self._parsed.items()
            if isinstance(parsed, Expression)
        }

    def _check_cycle(self, name: str) -> None:
        cycle = _shortest_cycle(self._graph(), name)
        if cycle is not None:
            raise self._cycle_error(cycle)

    def _cycle_error(self, cycle: tuple[str, ...]) -> FormulaCycleError:
        expression = cast(Expression, self._parsed[cycle[0]])
        ref = next(ref for ref in expression.references if ref.name == cycle[1])
        return FormulaCycleError(
            cycle,
            parameter=cycle[0],
            position=ref.start,
            end=ref.end,
            token=expression.text[ref.start : ref.end],
        )

    def _plan(self, available: frozenset[str]) -> tuple[tuple[str, ...], Mapping[str, FormulaError]]:
        """The evaluation order of the formulas that can be evaluated, and the errors of the others."""
        errors: dict[str, FormulaError] = {}
        valid: dict[str, Expression] = {}
        for name, formula in self._formulas.items():
            parsed = self._parsed.get(name)
            if formula.legacy:
                errors[name] = LegacyFormulaError(
                    translate_legacy(formula.text, name).problem, parameter=name
                )
            elif name in available:
                errors[name] = FormulaError(
                    f"the data already has a parameter named {name!r}; formulas define new parameters only",
                    parameter=name,
                )
            elif isinstance(parsed, FormulaError):
                errors[name] = parsed
            else:
                valid[name] = cast(Expression, parsed)

        graph = {name: [used for used in e.names if used in self._formulas] for name, e in valid.items()}
        for name in valid:
            cycle = _shortest_cycle(graph, name)
            if cycle is not None:
                errors[name] = self._cycle_error(cycle)
        for name, expression in valid.items():
            if name in errors:
                continue
            unknown = next(
                (
                    r
                    for r in expression.references
                    if r.name not in available and r.name not in self._formulas
                ),
                None,
            )
            if unknown is not None:
                errors[name] = _reference_error(
                    f"unknown parameter {unknown.name!r}", name, expression, unknown
                )

        order: list[str] = []
        for name in _topological_order([n for n in valid if n not in errors], graph, list(self._formulas)):
            expression = valid[name]
            failed = next((r for r in expression.references if r.name in errors), None)
            if failed is not None:
                errors[name] = _reference_error(
                    f"it uses {failed.name!r}, whose formula has an error", name, expression, failed
                )
            else:
                order.append(name)
        ordered_errors = {name: errors[name] for name in self._formulas if name in errors}
        return tuple(order), MappingProxyType(ordered_errors)


def _raw_target(name: str) -> str:
    return f"{name!r} is a raw parameter; formulas define new parameters only"


def _parse(formula: Formula) -> _Parsed:
    try:
        return Expression.parse(formula.text)
    except FormulaError as exc:
        return exc.with_parameter(formula.name)


def _reference_error(reason: str, parameter: str, expression: Expression, ref: Reference) -> FormulaError:
    return FormulaReferenceError(
        reason,
        ref.name,
        parameter=parameter,
        position=ref.start,
        end=ref.end,
        token=expression.text[ref.start : ref.end],
    )


def _shortest_cycle(graph: Mapping[str, Sequence[str]], start: str) -> tuple[str, ...] | None:
    """The shortest path from `start` back to itself, as names with `start` at both ends, or None."""
    previous: dict[str, str] = {}
    queue: deque[str] = deque()
    for used in graph.get(start, ()):
        if used == start:
            return (start, start)
        if used not in previous:
            previous[used] = start
            queue.append(used)
    while queue:
        node = queue.popleft()
        for used in graph.get(node, ()):
            if used == start:
                path = [node]
                while path[-1] != start:
                    path.append(previous[path[-1]])
                return (*reversed(path), start)
            if used not in previous:
                previous[used] = node
                queue.append(used)
    return None


def _topological_order(
    names: Sequence[str], graph: Mapping[str, Sequence[str]], set_order: Sequence[str]
) -> list[str]:
    """`names` ordered so each comes after the names it uses, otherwise as in `set_order`. Needs no cycles."""
    index = {name: i for i, name in enumerate(set_order)}
    selected = set(names)
    uses = {
        name: {used for used in graph.get(name, ()) if used in selected and used != name} for name in names
    }
    users: dict[str, list[str]] = {name: [] for name in names}
    for name, used_names in uses.items():
        for used in used_names:
            users[used].append(name)
    waiting = {name: len(used_names) for name, used_names in uses.items()}
    ready = [(index[name], name) for name in names if waiting[name] == 0]
    heapq.heapify(ready)
    result: list[str] = []
    while ready:
        _, name = heapq.heappop(ready)
        result.append(name)
        for user in users[name]:
            waiting[user] -= 1
            if waiting[user] == 0:
                heapq.heappush(ready, (index[user], user))
    return result


# --- editing support ------------------------------------------------------------------------------------


class SpanKind(StrEnum):
    """What a piece of formula text is, for an editor's colours."""

    NUMBER = "number"
    NAME = "name"
    """A bare parameter name."""
    QUOTED_NAME = "quoted_name"
    """A parameter name in backticks."""
    FUNCTION = "function"
    """A whitelisted function, followed by `(`."""
    CONSTANT = "constant"
    KEYWORD = "keyword"
    """A Python keyword, which the language refuses (`and`, `or`, `not`, `if`...)."""
    OPERATOR = "operator"
    BRACKET = "bracket"
    """`(`, `)` or `,`."""
    ERROR = "error"
    """Text that is never valid: an unclosed backtick name, an unknown function, a stray character."""


class Span(NamedTuple):
    """`text[start:end]` is one token of kind `kind`."""

    kind: SpanKind
    start: int
    end: int


_HIGHLIGHT = re.compile(
    r"(?P<space>\s+)"
    r"|(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"|(?P<name>[^\W\d]\w*)"
    r"|(?P<quoted>`)"
    r"|(?P<operator>\*\*|<=|>=|==|!=|[-+*/%<>&|~])"
    r"|(?P<bracket>[(),])"
)


def highlight(text: str) -> tuple[Span, ...]:
    """Split formula text into spans for highlighting. Works on any text, finished or not; never raises.

    Whitespace is not covered by any span. A name followed by `(` is a function, or an error if the language
    has no such function. An unclosed backtick name runs to the end of the text as an error.
    """
    spans: list[Span] = []
    i = 0
    size = len(text)
    while i < size:
        match = _HIGHLIGHT.match(text, i)
        if match is None:
            spans.append(Span(SpanKind.ERROR, i, i + 1))
            i += 1
            continue
        group = match.lastgroup
        end = match.end()
        if group == "quoted":
            try:
                _, end = _read_quoted(text, i)
                spans.append(Span(SpanKind.QUOTED_NAME, i, end))
            except FormulaError as exc:
                end = exc.end if exc.end is not None and exc.end > i else size
                spans.append(Span(SpanKind.ERROR, i, end))
        elif group == "name":
            word = match.group()
            after = text[end:].lstrip()
            if after.startswith("("):
                kind = SpanKind.FUNCTION if word in FUNCTIONS else SpanKind.ERROR
            elif keyword.iskeyword(word):
                kind = SpanKind.KEYWORD
            elif word in CONSTANTS:
                kind = SpanKind.CONSTANT
            else:
                kind = SpanKind.NAME
            spans.append(Span(kind, i, end))
        elif group == "number":
            spans.append(Span(SpanKind.NUMBER, i, end))
        elif group == "operator":
            spans.append(Span(SpanKind.OPERATOR, i, end))
        elif group == "bracket":
            spans.append(Span(SpanKind.BRACKET, i, end))
        i = end
    return tuple(spans)


@dataclass(frozen=True, slots=True)
class FormulaCheck:
    """What `check_formula` found about an edit, without applying it."""

    error: FormulaError | None
    """Why the edit would be refused; its `position` and `end` mark the text at fault, when there is one."""
    references: tuple[str, ...]
    """The parameters the text uses, each once, in order of first appearance; empty if it does not parse."""
    unknown: tuple[str, ...]
    """Those of `references` that are neither raw parameters nor defined by another formula yet. Allowed: the
    formula is computed once they exist."""
    dependents: tuple[str, ...]
    """The formulas that use the parameter (under its new name, after a rename)."""

    @property
    def ok(self) -> bool:
        return self.error is None


def check_formula(formulas: FormulaSet, name: str, text: str, *, original: str | None = None) -> FormulaCheck:
    """Try giving parameter `name` the formula `text` in `formulas` and report the outcome; nothing changes.

    With `original` set the edit changes that existing formula (renaming it if `name` differs), otherwise it
    adds a new one. The edit is refused for a name that is empty, raw or already defined, text that does not
    parse, and a formula that refers to itself or closes a cycle, exactly as the set would refuse it.
    """
    try:
        expression = Expression.parse(text)
    except FormulaError as exc:
        return FormulaCheck(exc.with_parameter(name) if name else exc, (), (), ())
    references = expression.names
    try:
        if not isinstance(name, str) or not name.strip():
            raise FormulaError("the parameter needs a name")
        if original is None:
            candidate = formulas.add(name, text)
        else:
            renamed = formulas.rename(original, name) if name != original else formulas
            candidate = renamed.update(name, text)
    except FormulaError as exc:
        return FormulaCheck(exc, references, (), ())
    known = candidate.raw_names | set(candidate)
    unknown = tuple(used for used in references if used not in known)
    return FormulaCheck(None, references, unknown, candidate.dependents(name))


# --- GRAD v1 formulas -----------------------------------------------------------------------------------

#: v1 formulas starting with this were Python statements that v1 ran through `exec`.
LEGACY_STATEMENT_PREFIX = "data.loc["

#: Functions of pandas `eval`, which v1 used for formulas that were not statements, with our equivalent.
_PANDAS_FUNCTIONS: Mapping[str, str] = MappingProxyType(
    {
        name: name
        for name in (
            "sin",
            "cos",
            "tan",
            "arcsin",
            "arccos",
            "arctan",
            "arctan2",
            "sinh",
            "cosh",
            "tanh",
            "sqrt",
            "abs",
            "exp",
            "log",
            "log10",
        )
    }
)

#: numpy functions v1 statements could call as `np.<name>`, with our equivalent.
_NUMPY_FUNCTIONS: Mapping[str, str] = MappingProxyType(
    {
        **{name: name for name in FUNCTIONS if name not in ("min", "max", "between")},
        "absolute": "abs",
        "fabs": "abs",
        "around": "round",
        "minimum": "min",
        "maximum": "max",
        "radians": "deg2rad",
        "degrees": "rad2deg",
    }
)
_NUMPY_LOGIC: Mapping[str, ast.operator] = MappingProxyType(
    {"logical_and": ast.BitAnd(), "logical_or": ast.BitOr()}
)

#: Placeholder of the parameter a v1 statement assigns to, while its statements are combined.
_SELF = "__self__"
#: Translated formulas longer than this are refused; combining statements can repeat sub-expressions.
_MAX_TRANSLATED_LENGTH = 10_000


@dataclass(frozen=True, slots=True)
class LegacyTranslation:
    """The result of translating one GRAD v1 formula."""

    text: str | None
    """The formula in the new syntax, or None when it could not be translated."""
    problem: str | None
    """Why it could not be translated, fit to show the user; None when `text` is set."""


@dataclass(frozen=True, slots=True)
class LegacyMigration:
    """GRAD v1 formulas turned into a `FormulaSet`."""

    formulas: FormulaSet
    """Translated formulas and, flagged as legacy with their v1 text, those that could not be translated."""
    problems: Mapping[str, str]
    """Parameter -> why its formula was kept as legacy, for every legacy formula in `formulas`."""


class _Untranslatable(Exception):
    """A v1 formula has no exact equivalent in the new syntax. The message says why."""


def translate_legacy(text: str, target: str, *, base: str | None = None) -> LegacyTranslation:
    """Translate the GRAD v1 formula `text` of parameter `target` into the new syntax, where that is exact.

    v1 had three kinds of formulas: a number; pandas `eval` text such as `A + B` or `cos(A)`, where `&` and
    `|` combine comparisons; and Python statements `data.loc[:, 'X'] = np.where(...); ...` run in order.
    Statements usually keep the previous values of `X` where their condition is false (`..., data['X'])`). A
    formula cannot use the parameter it defines, so such a formula is translated only when `base` names a
    parameter that holds those previous values. v1's `>` and `<=` time bounds are kept as written, since
    `between` uses `t1 <= time < t2` and would move the samples on the bounds.
    """
    stripped = text.strip()
    try:
        if not stripped:
            raise _Untranslatable("it is empty")
        result = _legacy_number(stripped)
        if result is None:
            if stripped.startswith(LEGACY_STATEMENT_PREFIX):
                tree, names = _from_legacy_statements(stripped, target, base)
            else:
                tree, names = _from_legacy_eval(stripped)
            result = _render(tree, names)
            if len(result) > _MAX_TRANSLATED_LENGTH:
                raise _Untranslatable("the translation would be too long")
        Expression.parse(result)
    except _Untranslatable as exc:
        return LegacyTranslation(None, str(exc))
    except FormulaError as exc:
        return LegacyTranslation(None, exc.reason)
    return LegacyTranslation(result, None)


def migrate_legacy(
    formulas: Mapping[str, str],
    *,
    raw_names: Iterable[str] = (),
    bases: Mapping[str, str] | None = None,
) -> LegacyMigration:
    """Translate GRAD v1 formulas (parameter name -> v1 text) into a `FormulaSet`.

    A formula that cannot be translated, or whose translation would be part of a cycle, is kept with its v1
    text and flagged as legacy. `bases` maps a parameter to the one holding its previous values, for v1
    statements that keep them (see `translate_legacy`). `raw_names` are the raw parameters of the project; a
    formula must not define one of them, so the caller decides first which v1 columns stay raw.
    """
    bases = bases or {}
    problems: dict[str, str] = {}
    items: list[Formula] = []
    for name, text in formulas.items():
        translation = translate_legacy(text, name, base=bases.get(name))
        if translation.text is None:
            problems[name] = cast(str, translation.problem)
            items.append(Formula(name, text, legacy=True))
        else:
            items.append(Formula(name, translation.text))
    result = FormulaSet(items, raw_names=raw_names)
    in_cycles = {
        name: error for name, error in result.problems().items() if isinstance(error, FormulaCycleError)
    }
    if in_cycles:
        for name, error in in_cycles.items():
            problems[name] = error.reason
        result = FormulaSet(
            [
                Formula(name, formulas[name], legacy=True) if name in in_cycles else f
                for name, f in result.items()
            ],
            raw_names=raw_names,
        )
    return LegacyMigration(
        formulas=result,
        problems=MappingProxyType({name: problems[name] for name in result if name in problems}),
    )


def _legacy_number(text: str) -> str | None:
    """The new formula for a v1 formula that v1 read as a number (`float(text)`), or None for other text."""
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value):
        raise _Untranslatable(f"the constant {text!r} is not a finite number")
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
        try:
            Expression.parse(text)
            return text
        except FormulaError:
            pass
    return repr(value)


def _from_legacy_eval(text: str) -> tuple[ast.expr, list[str]]:
    """Convert pandas `eval` text.

    pandas gives `&` and `|` the precedence of `and` and `or`, below comparisons, so they are read as `and`
    and `or`, then written back as `&` and `|` with the parentheses Python precedence needs.
    """
    source = _Source(text)
    spellings: dict[str, str] = {}
    pieces: list[tuple[int, str]] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source.code).readline):
            if token.type == tokenize.OP and token.string in ("&", "|"):
                pieces.append((tokenize.NAME, "and" if token.string == "&" else "or"))
            elif token.type == tokenize.NAME and not keyword.iskeyword(token.string):
                # Names become ASCII placeholders: this keeps their spelling (the parser would apply NFKC)
                # and the names written in backticks.
                placeholder = f"__n{len(spellings)}__"
                spellings[placeholder] = source.quoted.get(token.start[1], token.string)
                pieces.append((tokenize.NAME, placeholder))
            else:
                pieces.append((token.type, token.string))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(tokenize.untokenize(pieces), mode="eval")
    except (SyntaxError, tokenize.TokenError, ValueError, RecursionError, MemoryError) as exc:
        message = exc.msg if isinstance(exc, SyntaxError) else str(exc) or type(exc).__name__
        raise _Untranslatable(f"it is not a valid GRAD v1 formula ({message})") from exc
    converter = _LegacyConverter(statements=False, spellings=spellings)
    return converter.convert(tree.body), converter.names


def _from_legacy_statements(text: str, target: str, base: str | None) -> tuple[ast.expr, list[str]]:
    """Convert v1 Python statements, which v1 split at `;` and ran one after another."""
    converter = _LegacyConverter(statements=True, target=target)
    current: ast.expr = ast.Name(id=_SELF, ctx=ast.Load())
    number = 0
    for piece in text.split(";"):
        statement_text = piece.strip()
        if not statement_text:
            continue
        number += 1
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                module = ast.parse(statement_text, mode="exec")
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            message = exc.msg if isinstance(exc, SyntaxError) else str(exc) or type(exc).__name__
            raise _Untranslatable(f"statement {number} is not valid Python ({message})") from exc
        statement = module.body[0] if len(module.body) == 1 else None
        written = None
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            written = _assigned_parameter(statement.targets[0])
        if statement is None or written is None:
            raise _Untranslatable(f"statement {number} is not of the form data.loc[:, 'name'] = ...")
        if written != target:
            raise _Untranslatable(f"statement {number} changes {written!r} instead of {target!r}")
        value = converter.convert(cast(ast.Assign, statement).value)
        current = _substitute(value, current)
        if _size(current) > _MAX_TRANSLATED_LENGTH:
            raise _Untranslatable("the translation would be too long")
    if _uses_self(current):
        if base is None or base == target:
            raise _Untranslatable(
                f"it keeps the previous values of {target!r}, "
                "and a formula cannot use the parameter it defines"
            )
        current = _substitute(current, converter.reference(base))
    return current, converter.names


def _assigned_parameter(node: ast.expr) -> str | None:
    """`X` for an assignment target `data.loc[:, 'X']` or `data['X']`, otherwise None."""
    if isinstance(node, ast.Subscript):
        return _data_column(node)
    return None


def _data_column(node: ast.Subscript) -> str | None:
    """`X` for `data['X']` or `data.loc[:, 'X']`, otherwise None."""
    index = node.slice
    if isinstance(node.value, ast.Name) and node.value.id == "data":
        return index.value if isinstance(index, ast.Constant) and isinstance(index.value, str) else None
    if (
        isinstance(node.value, ast.Attribute)
        and node.value.attr == "loc"
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "data"
        and isinstance(index, ast.Tuple)
        and len(index.elts) == 2
        and isinstance(index.elts[0], ast.Slice)
        and index.elts[0].lower is None
        and index.elts[0].upper is None
        and index.elts[0].step is None
        and isinstance(index.elts[1], ast.Constant)
        and isinstance(index.elts[1].value, str)
    ):
        return index.elts[1].value
    return None


class _LegacyConverter:
    """Rebuilds a parsed v1 expression as an expression of the new language, still as a Python syntax tree.

    Parameters become placeholder names `__r<i>__` (see `names`); `_SELF` stands for the parameter a v1
    statement assigns to. `statements` selects the flavour: Python statements (`data['X']`, `np.cos`) or
    pandas `eval` text, whose names arrive as placeholders described by `spellings`.
    """

    def __init__(
        self, *, statements: bool, spellings: Mapping[str, str] | None = None, target: str | None = None
    ) -> None:
        self.statements = statements
        self.spellings = spellings or {}
        self.target = target
        self.names: list[str] = []

    def reference(self, name: str) -> ast.expr:
        if name not in self.names:
            self.names.append(name)
        return ast.Name(id=f"__r{self.names.index(name)}__", ctx=ast.Load())

    def convert(self, node: ast.expr) -> ast.expr:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, int | float) and not isinstance(node.value, bool):
                return ast.Constant(value=node.value)
            raise _Untranslatable(f"the value {node.value!r} has no equivalent in the new syntax")
        if isinstance(node, ast.Name):
            return self._name(node)
        if isinstance(node, ast.Subscript) and self.statements:
            column = _data_column(node)
            if column is None:
                raise _Untranslatable("only data['name'] can be indexed")
            if column == self.target:
                return ast.Name(id=_SELF, ctx=ast.Load())
            return self.reference(column)
        if isinstance(node, ast.Attribute) and self.statements:
            if isinstance(node.value, ast.Name) and node.value.id == "np" and node.attr in CONSTANTS:
                return ast.Name(id=node.attr, ctx=ast.Load())
            raise _Untranslatable(f"'{ast.unparse(node)}' has no equivalent in the new syntax")
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.BinOp) and type(node.op) in _FORBIDDEN_OPERATORS:
            symbol = _FORBIDDEN_OPERATORS[type(node.op)][0]
            raise _Untranslatable(f"the operator '{symbol}' has no equivalent in the new syntax")
        if isinstance(node, ast.BinOp) and type(node.op) in (*_ARITHMETIC, *_LOGIC):
            return ast.BinOp(left=self.convert(node.left), op=node.op, right=self.convert(node.right))
        if isinstance(node, ast.BoolOp) and not self.statements:
            op: ast.operator = ast.BitAnd() if isinstance(node.op, ast.And) else ast.BitOr()
            values = [self.convert(value) for value in node.values]
            result = values[0]
            for value in values[1:]:
                result = ast.BinOp(left=result, op=op, right=value)
            return result
        if isinstance(node, ast.UnaryOp) and (not isinstance(node.op, ast.Not) or not self.statements):
            unary: ast.unaryop = ast.Invert() if isinstance(node.op, ast.Not) else node.op
            return ast.UnaryOp(op=unary, operand=self.convert(node.operand))
        if isinstance(node, ast.Compare) and all(type(op) in _COMPARISONS for op in node.ops):
            return ast.Compare(
                left=self.convert(node.left),
                ops=list(node.ops),
                comparators=[self.convert(c) for c in node.comparators],
            )
        raise _Untranslatable(f"{_describe(node)} has no equivalent in the new syntax")

    def _name(self, node: ast.Name) -> ast.expr:
        if self.statements:
            raise _Untranslatable(f"unknown name {node.id!r}")
        return self.reference(self.spellings.get(node.id, node.id))

    def _call(self, node: ast.Call) -> ast.expr:
        if node.keywords:
            raise _Untranslatable("function arguments given by name have no equivalent in the new syntax")
        func = node.func
        name: str | None = None
        if self.statements:
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "np":
                if func.attr in _NUMPY_LOGIC and len(node.args) == 2:
                    return ast.BinOp(
                        left=self.convert(node.args[0]),
                        op=_NUMPY_LOGIC[func.attr],
                        right=self.convert(node.args[1]),
                    )
                if func.attr == "logical_not" and len(node.args) == 1:
                    return ast.UnaryOp(op=ast.Invert(), operand=self.convert(node.args[0]))
                name = _NUMPY_FUNCTIONS.get(func.attr)
                written = f"np.{func.attr}"
            elif isinstance(func, ast.Name) and func.id in ("abs", "round"):
                name = written = func.id
            else:
                written = ast.unparse(func)
        elif isinstance(func, ast.Name):
            written = self.spellings.get(func.id, func.id)
            name = _PANDAS_FUNCTIONS.get(written)
        else:
            written = "this call"
        if name is None:
            raise _Untranslatable(f"the function {written!r} has no equivalent in the new syntax")
        return ast.Call(
            func=ast.Name(id=name, ctx=ast.Load()), args=[self.convert(arg) for arg in node.args], keywords=[]
        )


def _describe(node: ast.AST) -> str:
    names = {
        ast.Attribute: "attribute access",
        ast.Subscript: "indexing",
        ast.BoolOp: "'and'/'or'",
        ast.UnaryOp: "'not'",
        ast.Lambda: "'lambda'",
        ast.IfExp: "'if ... else'",
        ast.Compare: "'in'/'is'",
    }
    return names.get(type(node), type(node).__name__)


class _SelfSubstitution(ast.NodeTransformer):
    def __init__(self, replacement: ast.expr) -> None:
        self.replacement = replacement

    def visit_Name(self, node: ast.Name) -> ast.expr:
        if node.id == _SELF:
            return copy.deepcopy(self.replacement)
        return node


def _substitute(tree: ast.expr, replacement: ast.expr) -> ast.expr:
    """`tree` with every `_SELF` placeholder replaced by a copy of `replacement`."""
    return cast(ast.expr, _SelfSubstitution(replacement).visit(copy.deepcopy(tree)))


def _uses_self(tree: ast.expr) -> bool:
    return any(isinstance(node, ast.Name) and node.id == _SELF for node in ast.walk(tree))


def _size(tree: ast.expr) -> int:
    return sum(1 for _ in ast.walk(tree))


def _render(tree: ast.expr, names: Sequence[str]) -> str:
    """The new formula text of a converted tree; `ast.unparse` adds the parentheses precedence needs."""
    text = ast.unparse(ast.fix_missing_locations(ast.Expression(body=tree)))
    return re.sub(r"__r(\d+)__", lambda match: quote_name(names[int(match.group(1))]), text)
