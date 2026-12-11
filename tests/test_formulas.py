import ast
import builtins
import inspect
import math
import re
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd
import pytest

from grad.core import formulas as formulas_module
from grad.core.errors import (
    FormulaCycleError,
    FormulaError,
    FormulaReferenceError,
    GradError,
    LegacyFormulaError,
    LengthMismatchError,
)
from grad.core.formulas import (
    CONSTANTS,
    FUNCTIONS,
    Expression,
    Formula,
    FormulaSet,
    SpanKind,
    check_formula,
    highlight,
    migrate_legacy,
    parse_formula,
    quote_name,
    translate_legacy,
)


def bits(values: np.ndarray) -> list[int]:
    """Exact bit patterns, so tests compare values without any tolerance."""
    return np.ascontiguousarray(values, dtype=np.float64).view(np.uint64).tolist()


def evaluate(text: str, time: Any = (0.0,), **columns: Any) -> np.ndarray:
    return Expression.parse(text).evaluate(
        {k: np.asarray(v, dtype=np.float64) for k, v in columns.items()}, time
    )


def parse_error(text: str) -> FormulaError:
    with pytest.raises(FormulaError) as info:
        Expression.parse(text)
    return info.value


# --- names ------------------------------------------------------------------------------------------------


def test_bare_backtick_cyrillic_dotted_and_spaced_names() -> None:
    expression = Expression.parse("`Ny.1` + `M изг` * Мизг - `a b c` / x_1")
    assert expression.names == ("Ny.1", "M изг", "Мизг", "a b c", "x_1")
    result = expression.evaluate(
        {"Ny.1": [1.0], "M изг": [2.0], "Мизг": [3.0], "a b c": [8.0], "x_1": [4.0]}, [0.0]
    )
    assert result.tolist() == [1.0 + 2.0 * 3.0 - 8.0 / 4.0]


def test_references_point_at_names_as_written() -> None:
    text = "`M изг`+ Мизг *`M изг`"
    expression = Expression.parse(text)
    assert [(r.name, text[r.start : r.end]) for r in expression.references] == [
        ("M изг", "`M изг`"),
        ("Мизг", "Мизг"),
        ("M изг", "`M изг`"),
    ]


def test_backtick_inside_a_name_is_doubled() -> None:
    assert Expression.parse("`a``b` + 1").names == ("a`b",)
    assert quote_name("a`b") == "`a``b`"


@pytest.mark.parametrize(
    ("name", "written"),
    [
        ("x", "x"),
        ("Мизг", "Мизг"),
        ("A1_h", "A1_h"),
        ("Ny.1", "`Ny.1`"),
        ("M изг", "`M изг`"),
        ("1a", "`1a`"),
        ("pi", "`pi`"),
        ("e", "`e`"),
        ("if", "`if`"),
        ("None", "`None`"),
        ("__x", "`__x`"),
        ("ﬁx", "`ﬁx`"),  # Python would read the bare name as "fix"
        ("a-b", "`a-b`"),
        ("Нагрузка, кН", "`Нагрузка, кН`"),
    ],
)
def test_quote_name_round_trips(name: str, written: str) -> None:
    assert quote_name(name) == written
    assert Expression.parse(quote_name(name)).names == (name,)


def test_names_are_read_from_the_text_not_normalised() -> None:
    # Python's parser applies NFKC to identifiers: "ﬁx" would become "fix", another parameter.
    assert Expression.parse("ﬁx + fix").names == ("ﬁx", "fix")


def test_constants_and_parameters_named_like_them() -> None:
    assert evaluate("pi * e").tolist() == [math.pi * math.e]
    assert evaluate("`pi` + `e`", pi=[1.0], e=[2.0]).tolist() == [3.0]
    assert Expression.parse("pi + `pi`").names == ("pi",)
    assert set(CONSTANTS) == {"pi", "e"}


def test_function_names_are_parameters_unless_called() -> None:
    expression = Expression.parse("sin + sin(sin)")
    assert [ref.name for ref in expression.references] == ["sin", "sin"]
    assert expression.names == ("sin",)


def test_whitespace_and_line_breaks_are_allowed() -> None:
    assert evaluate("  a\n  + b\t\r\n", a=[1.0], b=[2.0]).tolist() == [3.0]
    assert evaluate("a + b", a=[1.0], b=[2.0]).tolist() == [3.0]  # no-break spaces


def test_function_list_matches_the_spec() -> None:
    assert set(FUNCTIONS) == {
        *[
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
            "floor",
            "ceil",
        ],
        *["round", "min", "max", "clip", "where", "deg2rad", "rad2deg", "between"],
    }
    assert parse_formula("a").names == ("a",)


# --- refused text ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "token", "position", "match"),
    [
        ("foo(x)", "foo", 0, "unknown function 'foo'"),
        ("`M изг` + foo(x)", "foo", 10, "unknown function"),  # position counted across backticks
        ("Мизг + foo(x)", "foo", 7, "unknown function"),  # and across multi-byte characters
        ("a +\n  foo(x)", "foo", 6, "unknown function"),
        ("x.__class__", ".__class__", 1, "attribute access"),
        ("np.sin(x)", ".sin", 2, "attribute access"),
        ("__import__('os')", "__import__", 0, "names starting with __"),
        ("__class__", "__class__", 0, "names starting with __"),
        ("x[0]", "[0]", 1, "indexing"),
        ("lambda: 1", "lambda", 0, "'lambda'"),
        ("a and b", "and", 2, "use & instead of 'and'"),
        ("a or b", "or", 2, r"use \| instead of 'or'"),
        ("not a", "not", 0, "use ~ instead of 'not'"),
        ("a > 0 & b < 1", "0", 4, "parentheses"),
        ("~x", "x", 1, "'~' negates a condition"),
        ("a // b", "//", 2, r"operator '//'.*floor"),
        ("a ^ 2", "^", 2, r"operator '\^'.*\*\*"),
        ("x in y", "in", 2, "'in' is not allowed"),
        ("x is not y", "is not", 2, "'is not' is not allowed"),
        ("a if b else c", "if", 2, "where"),
        ("(1, 2)", ",", 2, "commas"),
        ("'abc'", "'abc'", 0, "backticks"),
        ("f'{x}'", "f'{x}'", 0, "text values"),
        ("True", "True", 0, "True and False"),
        ("None", "None", 0, "None"),
        ("1j", "1j", 0, "complex"),
        ("1" + "0" * 400, "1" + "0" * 400, 0, "too large"),
        ("[1]", "[1]", 0, "lists"),
        ("{1}", "{1}", 0, "sets"),
        ("{1: 2}", "{1: 2}", 0, "dictionaries"),
        ("(x := 1)", "x := 1", 1, "assignments"),
        ("[c for c in x]", "[c for c in x]", 0, "comprehensions"),
        ("sin(x, y)", "sin(x, y)", 0, "function sin takes 1 argument: sin"),
        ("min(a)", "min(a)", 0, "function min takes 2 arguments"),
        ("round(x, 1, 2)", "round(x, 1, 2)", 0, "1 or 2 arguments"),
        ("sin(x=1)", "x=1", 4, "without names"),
        ("round(x, n)", "n", 9, "whole number"),
        ("round(x, 1.5)", "1.5", 9, "whole number"),
        ("round(x, 101)", "101", 9, "whole number"),
        ("where(x, 1, 2)", "x", 6, "condition"),
        ("`a`(x)", "`a`", 0, "parameter name"),
        ("(a)(x)", "a", 1, "unknown function 'a'"),
        ("2(x)", "2", 0, "only functions"),
        ("1 2", "2", 2, "syntax error"),
        ("a +", "", 3, "incomplete"),
        ("(a + b", "(", 0, "never closed"),
        ("a # note", "#", 2, "'#'"),
        ("`open + 1", "`open + 1", 0, "not closed"),
        ("`` + 1", "``", 0, "empty"),
        ("", "", 0, "empty"),
        ("   ", "   ", 0, "empty"),
    ],
)
def test_refused_text_names_token_and_position(text: str, token: str, position: int, match: str) -> None:
    error = parse_error(text)
    assert error.token == token
    assert error.position == position
    assert error.end is not None
    assert text[error.position : error.end] == token
    assert error.parameter is None
    assert re.search(match, error.reason), error.reason
    assert f"(character {position + 1})" in str(error)
    assert isinstance(error, GradError)


@pytest.mark.parametrize(
    "text",
    [
        "__class__",
        "x.__class__",
        "x.__class__.__mro__",
        "().__class__.__bases__[0].__subclasses__()",
        "__import__('os').system('echo hi')",
        "__builtins__",
        "eval('1')",
        "exec('import os')",
        "compile('1', '', 'eval')",
        "open('/etc/passwd')",
        "getattr(x, '__class__')",
        "globals()",
        "breakpoint()",
        "x[0]",
        "x['__class__']",
        "(lambda: 0)()",
        "[c for c in ().__class__.__base__.__subclasses__()]",
        "`__class__`.real",
        "sin.__call__(x)",
        "type(x)",
        "f'{x.__class__}'",
    ],
)
def test_injection_attempts_are_refused(text: str) -> None:
    with pytest.raises(FormulaError):
        Expression.parse(text)


def forbid_running_code(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make eval and exec fail, and let compile build syntax trees only (ast.parse uses it that way).

    Returns the list that collects the flags of every compile call.
    """
    original_compile = builtins.compile
    flags_seen: list[int] = []

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("eval and exec must never run")

    def compile_ast_only(
        source: Any, filename: Any, mode: str, flags: int = 0, *args: Any, **kwargs: Any
    ) -> Any:
        flags_seen.append(flags)
        assert flags & ast.PyCF_ONLY_AST, "compile may only build syntax trees"
        return original_compile(source, filename, mode, flags, *args, **kwargs)

    monkeypatch.setattr(builtins, "eval", forbidden)
    monkeypatch.setattr(builtins, "exec", forbidden)
    monkeypatch.setattr(builtins, "compile", compile_ast_only)
    return flags_seen


def test_formulas_never_reach_eval_or_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    flags_seen = forbid_running_code(monkeypatch)
    texts = ["where(between(0, 1), sin(`a b`) ** 2, max(a, -1))", "round(a / 3, 2) % 1", "clip(a, 0, 1)"]
    for text in texts:
        Expression.parse(text).evaluate({"a": [0.5, 2.0], "a b": [1.0, 2.0]}, [0.5, 1.5])
    with pytest.raises(FormulaError):
        Expression.parse("__import__('os')")
    assert flags_seen  # the formulas were parsed, as syntax trees only
    monkeypatch.undo()


def test_module_does_not_call_eval_exec_or_compile() -> None:
    tree = ast.parse(inspect.getsource(formulas_module))
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not called & {"eval", "exec", "compile", "__import__", "getattr"}


def test_deeply_nested_or_long_text_is_refused_cleanly() -> None:
    assert "nested parentheses" in parse_error("(" * 300 + "1" + ")" * 300).reason
    assert "too long" in parse_error("+".join(["a"] * 200_000)).reason
    assert "too long" in parse_error("-" * 100_000 + "1").reason


def test_not_text_is_refused() -> None:
    with pytest.raises(FormulaError, match="must be text"):
        Expression.parse(5)  # type: ignore[arg-type]


# --- evaluation -----------------------------------------------------------------------------------------


def test_values_around_1e_7_keep_full_precision() -> None:
    x = np.array([1.234567890123456e-7, -9.87654321987654e-8, 3.3333333333333333e-7, 1e-7 + 1e-23])
    result = evaluate("x * 3 + 1e-7", time=np.arange(4.0), x=x)
    assert bits(result) == bits(x * 3.0 + 1e-7)
    assert bits(evaluate("x", time=np.arange(4.0), x=x)) == bits(x)
    divided = evaluate("x / 7", time=np.arange(4.0), x=x)
    assert bits(divided) == bits(x / 7.0)
    assert not np.array_equal(divided, np.round(divided, 6))  # v1 rounded results to 6 decimals


def test_number_literals_are_float64() -> None:
    assert bits(evaluate("1 / 3")) == bits(np.array([1.0 / 3.0]))
    assert bits(evaluate("2 ** 0.5")) == bits(np.array([2.0**0.5]))
    assert evaluate("1e-7").tolist() == [1e-7]
    assert evaluate("1_000 * 2").tolist() == [2000.0]


def test_scalars_broadcast_over_the_time_axis() -> None:
    result = evaluate("2 * pi", time=[0.0, 0.5, 2.0])
    assert result.dtype == np.float64
    assert result.tolist() == [2 * math.pi] * 3


def test_empty_data() -> None:
    assert evaluate("a * 2 + 1", time=[], a=[]).shape == (0,)
    assert evaluate("5", time=[]).shape == (0,)


def test_division_by_zero_and_overflow_follow_ieee_without_errors() -> None:
    result = evaluate("a / b", time=[0, 1, 2], a=[1.0, -1.0, 0.0], b=[0.0, 0.0, 0.0])
    assert result[0] == np.inf and result[1] == -np.inf and np.isnan(result[2])
    assert evaluate("10 ** 400").tolist() == [np.inf]
    assert np.isnan(evaluate("sqrt(-1) + log(-1)")).all()


def test_nan_propagates() -> None:
    a, b = [np.nan, 1.0, 2.0], [0.0, np.nan, 1.0]
    t = [0.0, 1.0, 2.0]
    assert np.isnan(evaluate("min(a, b)", time=t, a=a, b=b)[:2]).all()
    assert np.isnan(evaluate("max(a, b)", time=t, a=a, b=b)[:2]).all()
    assert evaluate("min(a, b)", time=t, a=a, b=b)[2] == 1.0
    assert evaluate("a > 0", time=t, a=a, b=b).tolist() == [0.0, 1.0, 1.0]  # NaN compares false


def test_conditions_and_logic() -> None:
    t = [0.0, 1.0, 2.0, 3.0]
    a = [-1.0, 0.5, 2.0, 0.0]
    b = [1.0, -1.0, 1.0, 0.0]
    assert evaluate("a > 0", time=t, a=a).tolist() == [0.0, 1.0, 1.0, 0.0]
    assert evaluate("(a > 0) & (b > 0)", time=t, a=a, b=b).tolist() == [0.0, 0.0, 1.0, 0.0]
    assert evaluate("(a > 0) | (b > 0)", time=t, a=a, b=b).tolist() == [1.0, 1.0, 1.0, 0.0]
    assert evaluate("~(a > 0)", time=t, a=a).tolist() == [1.0, 0.0, 0.0, 1.0]
    assert evaluate("0 < a < 1", time=t, a=a).tolist() == [0.0, 1.0, 0.0, 0.0]
    assert evaluate("(a > 0) * 5 - (b > 0)", time=t, a=a, b=b).tolist() == [-1.0, 5.0, 4.0, 0.0]
    assert evaluate("(a > 0) == (b > 0)", time=t, a=a, b=b).tolist() == [0.0, 0.0, 1.0, 1.0]
    assert Expression.parse("where(a > 0, a > 1, b > 1)").is_condition
    assert not Expression.parse("where(a > 0, 1, b > 1)").is_condition


@pytest.mark.parametrize("name", sorted(formulas_module._UNARY))
def test_unary_functions_match_numpy(name: str) -> None:
    x = np.array([-0.75, -0.1, 0.0, 0.3, 0.999, 1.5, 7.25, np.nan])
    with np.errstate(all="ignore"):  # for the expected values; formulas never warn
        expected = getattr(np, "absolute" if name == "abs" else name)(x)
    assert bits(evaluate(f"{name}(x)", time=np.arange(8.0), x=x)) == bits(expected)


def test_other_functions_match_numpy() -> None:
    x = np.array([-2.5, -0.5, 0.5, 1.5, 2.675, np.nan])
    y = np.array([1.0, -1.0, 0.25, 3.0, -2.0, 1.0])
    t = np.arange(6.0)
    columns = {"x": x, "y": y}

    def run(text: str) -> np.ndarray:
        return Expression.parse(text).evaluate(columns, t)

    assert bits(run("arctan2(y, x)")) == bits(np.arctan2(y, x))
    assert bits(run("min(x, y)")) == bits(np.minimum(x, y))
    assert bits(run("max(x, y)")) == bits(np.maximum(x, y))
    assert bits(run("clip(x, -1, 1)")) == bits(np.clip(x, -1.0, 1.0))
    assert bits(run("where(x > 0, x, y)")) == bits(np.where(x > 0, x, y))
    assert bits(run("round(x)")) == bits(np.round(x))  # half to even
    assert bits(run("round(x, 2)")) == bits(np.round(x, 2))
    assert bits(run("round(x * 1000, -2)")) == bits(np.round(x * 1000.0, -2))
    assert bits(run("x % 2")) == bits(np.mod(x, 2.0))  # sign of the divisor, as in Python
    assert bits(run("-x ** 2")) == bits(-(x**2.0))
    assert bits(run("+x")) == bits(x)


def test_result_is_a_new_array() -> None:
    a = np.array([1.0, 2.0])
    result = Expression.parse("a").evaluate({"a": a}, [0.0, 1.0])
    assert not np.shares_memory(result, a)
    result[0] = 99.0
    assert a.tolist() == [1.0, 2.0]


def test_evaluate_reports_unknown_parameters_and_wrong_lengths() -> None:
    with pytest.raises(FormulaReferenceError) as info:
        Expression.parse("a + `b c`").evaluate({"a": [1.0]}, [0.0])
    assert (info.value.name, info.value.token, info.value.position) == ("b c", "`b c`", 4)
    with pytest.raises(LengthMismatchError) as mismatch:
        Expression.parse("a").evaluate({"a": [1.0, 2.0]}, [0.0, 1.0, 2.0])
    assert mismatch.value.lengths == {"a": 2, "time": 3}


def test_evaluate_reads_dataframes() -> None:
    df = pd.DataFrame({"Мост 1.T": [1.0, 2.0], "load": [3.0, 4.0]})
    assert evaluate_df("`Мост 1.T` * load", df).tolist() == [3.0, 8.0]


def evaluate_df(text: str, df: pd.DataFrame) -> np.ndarray:
    return Expression.parse(text).evaluate(df, np.arange(len(df), dtype=np.float64))


# --- between --------------------------------------------------------------------------------------------


def test_between_is_half_open_on_non_uniform_time() -> None:
    time = [0.0, 0.1, 0.5, 2.0, 12.4999, 12.5, 12.6, 20.0, 21.0]
    assert evaluate("between(0.5, 12.5)", time=time).tolist() == [0, 0, 1, 1, 1, 0, 0, 0, 0]


def test_between_with_empty_range_or_nan_time() -> None:
    time = [0.0, 5.0, np.nan, 10.0]
    assert evaluate("between(5, 5)", time=time).tolist() == [0.0] * 4
    assert evaluate("between(10, 1)", time=time).tolist() == [0.0] * 4
    assert evaluate("between(0, 100)", time=time).tolist() == [1.0, 1.0, 0.0, 1.0]


def test_between_bounds_may_be_parameters() -> None:
    time = [0.0, 1.0, 2.0, 3.0]
    assert evaluate("between(t1, t1 + 2)", time=time, t1=[1.0] * 4).tolist() == [0.0, 1.0, 1.0, 0.0]


def test_v1_logical_formula_written_with_between() -> None:
    time = np.array([0.0, 6.0, 12.5, 15.0, 20.0, 25.0])
    a1 = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    result = evaluate("where(between(0, 12.5), 10, where(between(12.5, 20), 5, A1))", time=time, A1=a1)
    assert result.tolist() == [10.0, 10.0, 5.0, 5.0, 5.0, 6.0]


# --- formula sets -----------------------------------------------------------------------------------------

TIME = np.array([0.0, 0.5, 1.5, 4.0])
X = np.array([1.0, 2.0, np.nan, -3.0])


def run(formulas: FormulaSet, **data: Any) -> tuple[Mapping[str, np.ndarray], Mapping[str, FormulaError]]:
    results = formulas.evaluate(data or {"x": X, "Time": TIME}, TIME)
    return results.values, results.errors


def test_dependent_formula_added_first_computes_in_one_pass() -> None:
    formulas = FormulaSet(raw_names={"x", "Time"}).add("b", "a * 2").add("a", "x + 1")
    assert list(formulas) == ["b", "a"]
    assert formulas.order() == ("a", "b")
    values, errors = run(formulas)
    assert errors == {}
    assert list(values) == ["b", "a"]
    assert bits(values["a"]) == bits(X + 1.0)
    assert bits(values["b"]) == bits((X + 1.0) * 2.0)


def test_long_chain_added_in_reverse() -> None:
    names = [f"f{i}" for i in range(30)]
    formulas = FormulaSet(raw_names={"x"})
    for i in reversed(range(1, 30)):
        formulas = formulas.add(names[i], f"{names[i - 1]} + 1")
    formulas = formulas.add("f0", "x")
    assert formulas.order() == tuple(names)
    values, errors = run(formulas, x=X)
    assert errors == {}
    assert bits(values["f29"]) == bits(X + 29.0)


def test_more_formulas_than_rows() -> None:
    formulas = FormulaSet({f"Параметр {i}.h": f"x * {i}" for i in range(50)}, raw_names={"x"})
    results = formulas.evaluate({"x": [1.0, 2.0]}, [0.0, 1.0])
    assert results.errors == {} and len(results.values) == 50
    assert results.values["Параметр 49.h"].tolist() == [49.0, 98.0]


def test_self_reference_is_refused() -> None:
    with pytest.raises(FormulaCycleError) as info:
        FormulaSet(raw_names={"x"}).add("a", "x + a * 2")
    error = info.value
    assert error.cycle == ("a", "a")
    assert (error.parameter, error.token, error.position) == ("a", "a", 4)
    assert "refers to itself" in str(error)


def test_cycle_is_refused_with_its_path() -> None:
    formulas = FormulaSet(raw_names={"x"}).add("a", "b + 1").add("b", "x * c")
    with pytest.raises(FormulaCycleError) as info:
        formulas.add("c", "sin(a)")
    error = info.value
    assert error.cycle == ("c", "a", "b", "c")
    assert (error.parameter, error.token, error.position) == ("c", "a", 4)
    assert "'c' -> 'a' -> 'b' -> 'c'" in str(error)
    with pytest.raises(FormulaCycleError) as updated:
        formulas.add("c", "x").update("c", "`b` + 1")
    assert updated.value.cycle == ("c", "b", "c")
    assert updated.value.token == "`b`"


def test_a_formula_may_not_define_a_raw_parameter() -> None:
    with pytest.raises(FormulaError, match="raw parameter"):
        FormulaSet(raw_names={"x"}).add("x", "1")
    with pytest.raises(FormulaError, match="raw parameter"):
        FormulaSet({"x": "1"}, raw_names={"x"})


def test_changes_return_new_sets_and_check_names() -> None:
    empty = FormulaSet(raw_names={"x"})
    one = empty.add("a", "x")
    assert len(empty) == 0 and len(one) == 1
    with pytest.raises(FormulaError, match="already has a formula"):
        one.add("a", "x * 2")
    with pytest.raises(FormulaError, match="no formula for 'b'"):
        one.update("b", "x")
    with pytest.raises(FormulaError, match="no formula for 'b'"):
        one.remove("b")
    with pytest.raises(FormulaError, match="needs a parameter name"):
        Formula("", "x")
    assert one.update("a", "x * 2")["a"] == Formula("a", "x * 2")
    assert one["a"] == Formula("a", "x")


def test_invalid_text_is_refused_naming_the_parameter() -> None:
    formulas = FormulaSet(raw_names={"x"})
    with pytest.raises(FormulaError) as info:
        formulas.add("Мост 1.T", "x + foo(x)")
    error = info.value
    assert (error.parameter, error.token, error.position) == ("Мост 1.T", "foo", 4)
    assert str(error) == "Formula for 'Мост 1.T': unknown function 'foo' (character 5)."
    assert len(formulas) == 0


def test_unknown_names_are_reported_at_evaluation_and_spread_to_dependents() -> None:
    formulas = (
        FormulaSet(raw_names={"x", "Time"})
        .add("b", "y + 1")
        .add("c", "b * 2")
        .add("d", "x + 1")
        .add("e", "c")
    )
    values, errors = run(formulas)
    assert list(values) == ["d"]
    assert list(errors) == ["b", "c", "e"]
    unknown = errors["b"]
    assert isinstance(unknown, FormulaReferenceError)
    assert (unknown.name, unknown.parameter, unknown.token, unknown.position) == ("y", "b", "y", 0)
    assert isinstance(errors["c"], FormulaReferenceError) and errors["c"].name == "b"
    assert "uses 'b'" in str(errors["c"])
    assert errors["e"].name == "c"  # type: ignore[attr-defined]
    assert {name: str(e) for name, e in formulas.problems().items()} == {
        name: str(e) for name, e in errors.items()
    }
    assert formulas.order() == ("d",)


def test_stored_formulas_with_problems_are_kept() -> None:
    formulas = FormulaSet(
        {"a": "b", "b": "a", "c": "foo(", "d": "x + 1", "self": "self * 2", "e": "a + d"}, raw_names={"x"}
    )
    problems = formulas.problems()
    assert list(problems) == ["a", "b", "c", "self", "e"]
    assert problems["a"].cycle == ("a", "b", "a")  # type: ignore[attr-defined]
    assert problems["b"].cycle == ("b", "a", "b")  # type: ignore[attr-defined]
    assert problems["self"].cycle == ("self", "self")  # type: ignore[attr-defined]
    assert problems["c"].parameter == "c" and "syntax error" in problems["c"].reason
    assert problems["e"].name == "a"  # type: ignore[attr-defined]
    values, errors = run(formulas, x=X)
    assert list(values) == ["d"]
    assert formulas.references("c") == ()


def test_references_and_dependents() -> None:
    formulas = FormulaSet({"a": "x + `y z`", "b": "a * a", "c": "a + b"}, raw_names={"x", "y z"})
    assert formulas.references("a") == ("x", "y z")
    assert formulas.references("b") == ("a",)
    assert formulas.dependents("a") == ("b", "c")
    assert formulas.dependents("x") == ("a",)
    assert formulas.raw_names == {"x", "y z"}
    with pytest.raises(FormulaError):
        formulas.references("x")


def test_remove_leaves_dependents_reporting_the_name() -> None:
    formulas = FormulaSet({"a": "x", "b": "a + 1"}, raw_names={"x"}).remove("a")
    assert list(formulas) == ["b"]
    assert formulas.problems()["b"].name == "a"  # type: ignore[attr-defined]


def test_rename_rewrites_only_the_references() -> None:
    formulas = FormulaSet({"a": "x + 1", "b": "a*2  +`a`", "c": "sin( a )/x", "d": "x"}, raw_names={"x"})
    renamed = formulas.rename("a", "Ny.1")
    assert list(renamed) == ["Ny.1", "b", "c", "d"]
    assert renamed["Ny.1"] == Formula("Ny.1", "x + 1")
    assert renamed["b"].text == "`Ny.1`*2  +`Ny.1`"
    assert renamed["c"].text == "sin( `Ny.1` )/x"
    assert renamed["d"] == formulas["d"]
    values, errors = run(renamed, x=X)
    assert errors == {} and bits(values["b"]) == bits((X + 1.0) * 2.0 + (X + 1.0))
    assert renamed.rename("Ny.1", "М изг")["b"].text == "`М изг`*2  +`М изг`"
    assert renamed.rename("Ny.1", "e")["c"].text == "sin( `e` )/x"
    assert renamed.rename("Ny.1", "plain")["b"].text == "plain*2  +plain"


def test_rename_a_raw_parameter() -> None:
    formulas = FormulaSet({"a": "x + 1", "b": "a * x"}, raw_names={"x", "Time"})
    renamed = formulas.rename("x", "Мост 1.T")
    assert renamed.raw_names == {"Мост 1.T", "Time"}
    assert [f.text for f in renamed.values()] == ["`Мост 1.T` + 1", "a * `Мост 1.T`"]


def test_rename_checks_names_and_cycles() -> None:
    formulas = FormulaSet({"a": "z + 1", "b": "x"}, raw_names={"x"})
    assert formulas.rename("a", "a") is formulas
    with pytest.raises(FormulaError, match="already is a parameter named 'b'"):
        formulas.rename("a", "b")
    with pytest.raises(FormulaError, match="already is a parameter named 'x'"):
        formulas.rename("a", "x")
    with pytest.raises(FormulaError, match="no parameter named 'q'"):
        formulas.rename("q", "r")
    with pytest.raises(FormulaError, match="non-empty"):
        formulas.rename("a", "")
    with pytest.raises(FormulaCycleError) as info:
        formulas.rename("a", "z")  # a used the unknown name z: it would refer to itself
    assert info.value.cycle == ("z", "z")
    with pytest.raises(FormulaCycleError):
        FormulaSet({"a": "b", "c": "a"}, raw_names=()).rename("c", "b")


def test_rename_leaves_legacy_and_broken_text_alone() -> None:
    legacy_text = "data.loc[:, 'L'] = data['a'] * 2"
    formulas = FormulaSet([Formula("L", legacy_text, legacy=True), Formula("bad", "a +"), Formula("a", "1")])
    renamed = formulas.rename("a", "b")
    assert renamed["L"] == Formula("L", legacy_text, legacy=True)
    assert renamed["bad"].text == "a +"
    assert renamed.problems()["bad"].parameter == "bad"


def test_formula_named_like_a_data_parameter_is_reported() -> None:
    formulas = FormulaSet({"x": "1", "y": "x * 2"})
    results = formulas.evaluate({"x": [1.0, 2.0]}, [0.0, 1.0])
    assert list(results.errors) == ["x", "y"]
    assert "already has a parameter named 'x'" in str(results.errors["x"])
    assert results.values == {}


def test_legacy_formulas_are_reported_not_evaluated() -> None:
    text = "data.loc[:, 'L'] = np.where(data['Time'] > 1, 2, data['L'])"
    formulas = FormulaSet([Formula("L", text, legacy=True), Formula("M", "L + 1")], raw_names={"Time"})
    errors = formulas.problems()
    assert isinstance(errors["L"], LegacyFormulaError)
    assert errors["L"].parameter == "L"
    assert errors["L"].problem is not None and "previous values of 'L'" in errors["L"].problem
    assert "GRAD v1 formula" in str(errors["L"])
    assert errors["M"].name == "L"  # type: ignore[attr-defined]
    assert formulas.references("L") == ()
    fixed = formulas.update("L", "where(Time > 1, 2, 0)")
    assert fixed["L"] == Formula("L", "where(Time > 1, 2, 0)")
    assert fixed.problems() == {}


def test_set_is_an_immutable_mapping() -> None:
    formulas = FormulaSet({"a": "1", "b": "a"})
    assert formulas == FormulaSet([Formula("a", "1"), Formula("b", "a")])
    assert formulas != FormulaSet({"a": "1"})
    assert dict(formulas) == {"a": Formula("a", "1"), "b": Formula("b", "a")}
    assert FormulaSet() == {}
    with pytest.raises(TypeError):
        formulas["c"] = Formula("c", "1")  # type: ignore[index]
    with pytest.raises(FormulaError, match="more than one formula"):
        FormulaSet([Formula("a", "1"), Formula("a", "2")])
    with pytest.raises(FormulaError, match="Expected a Formula"):
        FormulaSet(["a"])  # type: ignore[list-item]
    assert "Formula(name='a'" in repr(formulas)


def test_rebinding_raw_names_keeps_the_formulas() -> None:
    formulas = FormulaSet({"a": "x + 1"})
    rebound = FormulaSet(formulas, raw_names={"x"})
    assert rebound == formulas and rebound.raw_names == {"x"}
    assert rebound.problems() == {}
    assert "x" in formulas.problems().get("a").reason  # type: ignore[union-attr]


def test_evaluation_with_dataframe_and_time_axis() -> None:
    df = pd.DataFrame({"Time": [0.0, 1.0, 2.0, 3.0], "Нагрузка, кН": [1.0, 2.0, 3.0, 4.0]})
    formulas = FormulaSet(
        {"flag": "between(1, 3)", "load2": "`Нагрузка, кН` * flag", "late": "Time >= 2"},
        raw_names=df.columns,
    )
    results = formulas.evaluate(df, df["Time"].to_numpy())
    assert results.values["load2"].tolist() == [0.0, 2.0, 3.0, 0.0]
    assert results.values["late"].tolist() == [0.0, 0.0, 1.0, 1.0]
    with pytest.raises(LengthMismatchError):
        formulas.evaluate(df, [0.0, 1.0])


# --- GRAD v1 formulas -----------------------------------------------------------------------------------

# The examples of the v1 README (legacy/README.md, "Formulas") and of the v1 formula dialog.
README_LOGICAL = (
    "data.loc[:, 'A1'] = np.where((data['Time'] > 0) & (data['Time'] <= data['t1']), 10 data['A1'] );\n"
    "      data.loc[:, 'A1'] = np.where((data['Time'] > data['t1']) & (data['Time'] <= data['t2']), 5 data "
    "['A1']);"
)
README_LOGICAL_RU = (
    "data.loc[:, 'А1'] = np.where((data['Time'] > 0) & (data['Time'] <= data['t1']), 10 data['А1']);\n"
    "     \tdata.loc[:, 'А1'] = np.where((data['Time'] > data['t1']) & (data['Time'] <= data['t2']), 5 "
    "data['А1']);"
)
README_LOGICAL_FIXED = README_LOGICAL.replace("10 data", "10, data").replace("5 data ", "5, data")
DIALOG_EXAMPLE = (
    "data.loc[:, 'L'] = np.where((data['Time'] > 0) & (data['Time'] <= data['t2']), 0.728, data['L']);"
    "data.loc[:, 'L'] = np.where((data['Time'] > data['t2']) & (data['Time'] <= data['t3']), -0.580, "
    "data['L']);"
)
DIALOG_TEMPLATE = (
    "data.loc[:, 'K'] = np.where((data['Time'] > 0) & (data['Time'] <= data['t1']), значение, data['K']);\n"
    "data.loc[:, 'K'] = np.where((data['Time'] > data['t1']) & (data['Time'] <= data['t2']), значение, "
    "data['K']);"
)


@pytest.mark.parametrize(
    ("v1", "translated"),
    [
        ("1.0", "1.0"),  # "just a number"
        (" 2.5 ", "2.5"),
        ("-3", "-3"),
        ("1e-7", "1e-7"),
        ("007", "7.0"),  # v1 read numbers with float(); 007 is not a Python literal
        ("1_000", "1000.0"),
        ("A2", "A2"),  # "another parameter"
        ("A1 + A2", "A1 + A2"),  # "simple formula"
        ("A1 - A2", "A1 - A2"),
        ("A1*A2", "A1 * A2"),
        ("A1 / A2", "A1 / A2"),
        ("cos(A1)", "cos(A1)"),  # "trigonometric functions cos(), sin() (in radians)"
        ("sin(А1) + cos(А2)", "sin(А1) + cos(А2)"),  # Cyrillic names, as in the Russian README
        ("A1_h - A1_0", "A1_h - A1_0"),  # "Create a copy with _h"
        ("`Ny.1` * 2", "`Ny.1` * 2"),
        ("e + pi", "`e` + `pi`"),  # in pandas eval these are parameters, not constants
        ("sqrt(abs(a)) ** 2 % 3", "sqrt(abs(a)) ** 2 % 3"),
        ("a > 0 & b < 1", "(a > 0) & (b < 1)"),  # pandas: & binds like 'and', below comparisons
        ("a > 0 & b < 1 | c > 0.5", "(a > 0) & (b < 1) | (c > 0.5)"),
        ("a > 0 and not b > 0", "(a > 0) & ~(b > 0)"),
        ("arctan2(a, b)", "arctan2(a, b)"),
    ],
)
def test_translate_v1_readme_and_eval_formulas(v1: str, translated: str) -> None:
    assert translate_legacy(v1, "Z").text == translated


@pytest.mark.parametrize(
    "v1",
    [
        "a > 0 & b < 1",
        "a > 0 & b < 1 | c > 0.5",
        "~(a > 0) & (b > 0)",
        "a > 0 and not b > 0",
        "a * b + c ** 2",
    ],
)
def test_translated_eval_formulas_compute_what_v1_computed(v1: str) -> None:
    rng = np.random.default_rng(7)
    df = pd.DataFrame({name: rng.normal(size=200) for name in "abc"})
    translated = cast_text(translate_legacy(v1, "Z").text)
    # pandas eval of a fixed test string is how v1 computed these formulas; product code never does this.
    expected = df.eval(v1).to_numpy(dtype=np.float64)
    assert bits(evaluate_df(translated, df)) == bits(expected)


def cast_text(text: str | None) -> str:
    assert text is not None
    return text


def test_readme_logical_formula_as_printed_does_not_parse() -> None:
    # The README example lacks the comma before data['A1']; v1 itself could not run it.
    for text, target in ((README_LOGICAL, "A1"), (README_LOGICAL_RU, "А1")):
        translation = translate_legacy(text, target, base="base")
        assert translation.text is None
        assert translation.problem is not None and "statement 1 is not valid Python" in translation.problem


def test_logical_formula_needs_a_base_for_the_previous_values() -> None:
    translation = translate_legacy(README_LOGICAL_FIXED, "A1")
    assert translation.text is None
    assert translation.problem == (
        "it keeps the previous values of 'A1', and a formula cannot use the parameter it defines"
    )
    assert translate_legacy(README_LOGICAL_FIXED, "A1", base="A1").text is None


def test_logical_formula_keeps_v1_bounds_and_statement_order() -> None:
    translation = translate_legacy(README_LOGICAL_FIXED, "A1", base="A1 v1")
    assert translation.problem is None
    assert translation.text == (
        "where((Time > t1) & (Time <= t2), 5, where((Time > 0) & (Time <= t1), 10, `A1 v1`))"
    )


def test_translated_logical_formula_computes_what_v1_computed() -> None:
    translated = cast_text(translate_legacy(DIALOG_EXAMPLE, "L", base="L0").text)
    assert (
        translated == "where((Time > t2) & (Time <= t3), -0.58, where((Time > 0) & (Time <= t2), 0.728, L0))"
    )
    time = np.array([-1.0, 0.0, 0.25, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, np.nan])
    data = {"Time": time, "t2": np.full(10, 1.5), "t3": np.full(10, 3.0), "L0": np.arange(10.0) * 1e-7}
    # v1 ran both statements one after another on the L column:
    expected = data["L0"].copy()
    expected = np.where((time > 0) & (time <= data["t2"]), 0.728, expected)
    expected = np.where((time > data["t2"]) & (time <= data["t3"]), -0.580, expected)
    assert bits(Expression.parse(translated).evaluate(data, time)) == bits(expected)


def test_overlapping_v1_statements_let_the_last_one_win() -> None:
    v1 = (
        "data.loc[:, 'X'] = np.where(data['Time'] > 0, 1, data['X']); "
        "data.loc[:, 'X'] = np.where(data['Time'] > 1, 2, data['X'])"
    )
    translated = cast_text(translate_legacy(v1, "X", base="B").text)
    time = np.array([0.0, 0.5, 1.5])
    result = Expression.parse(translated).evaluate({"Time": time, "B": np.zeros(3)}, time)
    assert result.tolist() == [0.0, 1.0, 2.0]


@pytest.mark.parametrize(
    ("v1", "translated"),
    [
        ("data.loc[:, 'X'] = np.sqrt(data['A']) + np.pi", "sqrt(A) + pi"),
        ("data.loc[:, 'X'] = np.minimum(data['Ny.1'], data['М изг'])", "min(`Ny.1`, `М изг`)"),
        ("data.loc[:, 'X'] = np.maximum(np.abs(data['A']), np.e)", "max(abs(A), e)"),
        ("data.loc[:, 'X'] = np.round(data['A'], 2)", "round(A, 2)"),
        ("data.loc[:, 'X'] = np.where(data['A'] > 0, 1, 0)", "where(A > 0, 1, 0)"),
        (
            "data.loc[:, 'X'] = np.logical_and(data['A'] > 0, data['B'] > 0) * 1.0",
            "((A > 0) & (B > 0)) * 1.0",
        ),
        ("data.loc[:, 'X'] = np.radians(data.loc[:, 'A'])", "deg2rad(A)"),
        ("data.loc[:, 'X'] = data['A'] * 2; data['X'] = data['X'] + 1", "A * 2 + 1"),
        ("data.loc[:, 'X'] = abs(data['A']);", "abs(A)"),
    ],
)
def test_translate_v1_statements(v1: str, translated: str) -> None:
    assert translate_legacy(v1, "X").text == translated


@pytest.mark.parametrize(
    ("v1", "target", "problem"),
    [
        ("", "X", "it is empty"),
        ("nan", "X", "not a finite number"),
        ("inf", "X", "not a finite number"),
        ("expm1(a)", "X", "the function 'expm1'"),
        ("a // 2", "X", "the operator '//'"),
        ("a.b", "X", "attribute access"),
        ("a & b", "X", "combines conditions"),
        ("a +", "X", "not a valid GRAD v1 formula"),
        ("`a + 1", "X", "not closed"),
        ("data.loc[:, 'Y'] = 1", "X", "changes 'Y' instead of 'X'"),
        ("data.loc[:, 'X'] = 1; print('x')", "X", "statement 2 is not of the form"),
        ("data.loc[:, 'X'] = data.A", "X", "'data.A'"),
        ("data.loc[:, 'X'] = data['A'] if True else 0", "X", "'if ... else'"),
        ("data.loc[:, 'X'] = (data['A'] > 0) and (data['B'] > 0)", "X", "'and'/'or'"),
        ("data.loc[:, 'X'] = np.sin(x=data['A'])", "X", "by name"),
        ("data.loc[:, 'X'] = np.expm1(data['A'])", "X", "'np.expm1'"),
        ("data.loc[:, 'X'] = min(data['A'], 1)", "X", "'min'"),
        (DIALOG_TEMPLATE, "K", "unknown name 'значение'"),
    ],
)
def test_untranslatable_v1_formulas_say_why(v1: str, target: str, problem: str) -> None:
    translation = translate_legacy(v1, target)
    assert translation.text is None
    assert translation.problem is not None and problem in translation.problem


def test_translation_never_executes_v1_text(monkeypatch: pytest.MonkeyPatch) -> None:
    flags_seen = forbid_running_code(monkeypatch)
    assert translate_legacy("data.loc[:, 'X'] = __import__('os').system('echo hi')", "X").text is None
    assert translate_legacy("data.loc[:, 'X'] = np.where(data['A'] > 0, 1, data['B'])", "X").text is not None
    assert translate_legacy("a > 0 & b < 1", "X").text is not None
    assert flags_seen
    monkeypatch.undo()


def test_repeated_self_references_are_capped() -> None:
    statement = "data.loc[:, 'X'] = data['X'] + data['X'] * data['X']"
    translation = translate_legacy(";".join([statement] * 30), "X", base="B")
    assert translation.text is None and translation.problem == "the translation would be too long"


def test_migrate_legacy_translates_flags_and_explains() -> None:
    migration = migrate_legacy(
        {
            "B": "A + 1",
            "C": "data.loc[:, 'C'] = np.where(data['Time'] > 1, 2, data['C'])",
            "D": "E * 2",
            "E": "D",
            "F": "1.0",
            "G": "data.loc[:, 'G'] = np.where(data['Time'] > 1, 2, data['G'])",
        },
        raw_names={"A", "Time", "G0"},
        bases={"G": "G0"},
    )
    formulas = migration.formulas
    assert formulas["B"] == Formula("B", "A + 1")
    assert formulas["F"] == Formula("F", "1.0")
    assert formulas["G"] == Formula("G", "where(Time > 1, 2, G0)")
    assert formulas["C"].legacy and formulas["C"].text.startswith("data.loc[")
    assert formulas["D"] == Formula("D", "E * 2", legacy=True)  # its translation would be part of a cycle
    assert formulas["E"] == Formula("E", "D", legacy=True)
    assert list(migration.problems) == ["C", "D", "E"]
    assert "previous values of 'C'" in migration.problems["C"]
    assert "cycle" in migration.problems["D"]
    time = np.array([0.0, 2.0])
    results = formulas.evaluate({"A": [1.0, 2.0], "Time": time, "G0": [5.0, 5.0]}, time)
    assert list(results.values) == ["B", "F", "G"]
    assert results.values["G"].tolist() == [5.0, 2.0]
    assert all(isinstance(results.errors[name], LegacyFormulaError) for name in "CDE")


def test_migrate_legacy_refuses_formulas_for_raw_parameters() -> None:
    with pytest.raises(FormulaError, match="raw parameter"):
        migrate_legacy({"A": "B + 1"}, raw_names={"A", "B"})


# --- editing support ----------------------------------------------------------------------------------


def spans(text: str) -> list[tuple[str, str]]:
    return [(span.kind.value, text[span.start : span.end]) for span in highlight(text)]


def test_highlight_kinds() -> None:
    text = "sin(`Мост 1.T`) * 2.5e-3 + Нагрузка ** 2 - pi"
    assert spans(text) == [
        ("function", "sin"),
        ("bracket", "("),
        ("quoted_name", "`Мост 1.T`"),
        ("bracket", ")"),
        ("operator", "*"),
        ("number", "2.5e-3"),
        ("operator", "+"),
        ("name", "Нагрузка"),
        ("operator", "**"),
        ("number", "2"),
        ("operator", "-"),
        ("constant", "pi"),
    ]


def test_highlight_conditions_and_commas() -> None:
    assert spans("where((x >= 0) & ~(y != 1), .5, -1)") == [
        ("function", "where"),
        ("bracket", "("),
        ("bracket", "("),
        ("name", "x"),
        ("operator", ">="),
        ("number", "0"),
        ("bracket", ")"),
        ("operator", "&"),
        ("operator", "~"),
        ("bracket", "("),
        ("name", "y"),
        ("operator", "!="),
        ("number", "1"),
        ("bracket", ")"),
        ("bracket", ","),
        ("number", ".5"),
        ("bracket", ","),
        ("operator", "-"),
        ("number", "1"),
        ("bracket", ")"),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("`не закрыто", [("error", "`не закрыто")]),
        ("a + `b", [("name", "a"), ("operator", "+"), ("error", "`b")]),
        ("``", [("error", "``")]),
        ("`a``b` + 1", [("quoted_name", "`a``b`"), ("operator", "+"), ("number", "1")]),
        ("foo(x)", [("error", "foo"), ("bracket", "("), ("name", "x"), ("bracket", ")")]),
        ("sin (x", [("function", "sin"), ("bracket", "("), ("name", "x")]),
        ("a and not b", [("name", "a"), ("keyword", "and"), ("keyword", "not"), ("name", "b")]),
        ("x # y", [("name", "x"), ("error", "#"), ("name", "y")]),
        ("x.y", [("name", "x"), ("error", "."), ("name", "y")]),
        ("1.", [("number", "1.")]),
        ("e", [("constant", "e")]),
        ("", []),
        ("   ", []),
    ],
)
def test_highlight_unfinished_and_invalid_text(text: str, expected: list[tuple[str, str]]) -> None:
    assert spans(text) == expected


def test_highlight_covers_every_character_but_whitespace() -> None:
    text = "  max(`a b`,\n c)\t/ 3 @ $"
    covered = set()
    for span in highlight(text):
        assert 0 <= span.start < span.end <= len(text)
        covered.update(range(span.start, span.end))
    assert {i for i, char in enumerate(text) if not char.isspace()} <= covered


def test_highlight_never_raises_on_random_text() -> None:
    rng = np.random.default_rng(11)
    alphabet = list("ab`() +-*/<>=&|~!,.#@1e_ЖМ\n\t\"'")
    for _ in range(2000):
        text = "".join(rng.choice(alphabet, size=int(rng.integers(0, 20))))
        assert all(isinstance(span.kind, SpanKind) for span in highlight(text))


def test_check_formula_accepts_unknown_names_as_a_warning() -> None:
    formulas = FormulaSet({"a": "x + 1"}, raw_names={"x", "Мост 1.T"})
    check = check_formula(formulas, "b", "a + c * `Мост 1.T`")
    assert check.ok and check.error is None
    assert check.references == ("a", "c", "Мост 1.T")
    assert check.unknown == ("c",)
    assert check.dependents == ()


def test_check_formula_reports_parse_errors_with_their_position() -> None:
    formulas = FormulaSet(raw_names={"x"})
    check = check_formula(formulas, "b", "x + * 2")
    assert not check.ok and check.error is not None
    assert check.error.position == 4 and check.error.parameter == "b"
    assert check.references == ()
    unclosed = check_formula(formulas, "b", "x + `y")
    assert unclosed.error is not None and (unclosed.error.position, unclosed.error.end) == (4, 6)


@pytest.mark.parametrize(
    ("name", "text", "original", "message"),
    [
        ("x", "1", None, "raw parameter"),
        ("a", "1", None, "already has a formula"),
        ("", "1", None, "needs a name"),
        ("  ", "1", None, "needs a name"),
        ("d", "d + 1", None, "refers to itself"),
        ("b", "a * 2", "a", "already"),
        ("x", "1", "a", "already"),
    ],
)
def test_check_formula_refusals(name: str, text: str, original: str | None, message: str) -> None:
    formulas = FormulaSet({"a": "x + 1", "b": "x * 2"}, raw_names={"x"})
    check = check_formula(formulas, name, text, original=original)
    assert check.error is not None and message in str(check.error)


def test_check_formula_reports_cycles_and_dependents() -> None:
    formulas = FormulaSet({"a": "x + 1", "b": "a * 2", "c": "b + a"}, raw_names={"x"})
    cycle = check_formula(formulas, "a", "c + 1", original="a")
    assert isinstance(cycle.error, FormulaCycleError)
    edit = check_formula(formulas, "a", "x * 3", original="a")
    assert edit.ok and edit.dependents == ("b", "c")
    renamed = check_formula(formulas, "a.новое", "x * 3", original="a")
    assert renamed.ok and renamed.dependents == ("b", "c")


def test_check_formula_changes_nothing() -> None:
    formulas = FormulaSet({"a": "x + 1"}, raw_names={"x"})
    check_formula(formulas, "b", "a + 1")
    check_formula(formulas, "z", "x", original="a")
    assert dict(formulas) == {"a": Formula("a", "x + 1")}
