"""The pipeline: raw data and time -> journal -> formulas -> working data.

`compute(project)` applies the journal, in order, to the raw data and its time axis, then evaluates the
formulas over the result, in dependency order. Raw data is never changed: operations return new data.

While the journal runs, the time column is not a parameter: it is taken out of the data, operations get time
as a separate axis and cannot target the time column, and it is put back from the time axis at the end.

Journal results are cached per project and per journal prefix. Undo, redo and appending one operation reuse
the result of the shorter (or longer) journal and apply at most one operation. Only prefixes of the current
journal and of the redo list are kept, at most `MAX_CACHED_STATES` of them, nearest to the current journal.
"""

import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from grad.core.errors import FormulaError, OperationError
from grad.core.formulas import FormulaSet
from grad.core.operations import Operation

if TYPE_CHECKING:
    from grad.core.project import Project

#: How many journal prefixes are cached per project. Each holds a version of the data; unchanged columns
#: share memory with the previous version, but cutting, cropping and interpolating all parameters copy them.
MAX_CACHED_STATES = 8


@dataclass(frozen=True, slots=True)
class WorkingData:
    """The data as the user works with it: raw data with the journal and formulas applied."""

    df: pd.DataFrame
    """Parameters: the raw columns in raw order (the time column, if any, holds `time`), then derived ones.
    A fresh copy-on-write view on every `compute`, so changing it never reaches the project or the cache."""
    time: np.ndarray
    """Time of every row in seconds; float64, read-only."""
    log: tuple[str, ...]
    """Processing log: one line in Russian per journal operation, in journal order."""
    formula_errors: Mapping[str, FormulaError]
    """Derived parameter -> why its formula could not be evaluated, in formula order. Such parameters, and
    those whose formulas use them, are not in `df`; all other derived parameters are."""


@dataclass(frozen=True, slots=True)
class _State:
    """Result of a journal prefix."""

    df: pd.DataFrame
    """Parameters without the time column."""
    time: np.ndarray
    log: tuple[str, ...]


Prefix = tuple[Operation, ...]


class _JournalCache:
    def __init__(self) -> None:
        self.time_base: tuple[str | None, float | None] | None = None
        self.states: dict[Prefix, _State] = {}


_caches: "weakref.WeakKeyDictionary[Project, _JournalCache]" = weakref.WeakKeyDictionary()


def compute(project: "Project") -> WorkingData:
    """The working data of `project`.

    Raises `TimeBaseError` if the project has neither a time column nor a sample rate, and `OperationError`
    if a journal operation cannot be applied; the message names the operation's place in the journal.
    Formulas that cannot be evaluated do not raise: they are listed in `WorkingData.formula_errors`.
    """
    state, _ = _run(project, project.journal, annotate_last=True)
    df = _with_time_column(project, state)
    df, formula_errors = _evaluate_formulas(df, state.time, project.formulas)
    return WorkingData(df=df, time=state.time, log=state.log, formula_errors=formula_errors)


def try_append(project: "Project", op: Operation) -> Operation:
    """Apply `op` after the project's journal and return it resolved; the project itself is not changed.

    The result is cached, so the working data with `op` appended costs nothing more to compute.
    Raises `OperationError` if `op` cannot be applied to the current working data.
    """
    return try_extend(project, (op,))[0]


def try_extend(project: "Project", ops: Sequence[Operation]) -> tuple[Operation, ...]:
    """Apply `ops` in order after the project's journal and return them resolved; the project is not changed.

    Each operation sees the data as the ones before it left it. Raises `OperationError` if any of them cannot
    be applied; the message of an operation before the last names its place in the journal.
    """
    if not ops:
        return ()
    _, journal = _run(project, (*project.journal, *ops), annotate_last=False)
    return journal[len(project.journal) :]


def _evaluate_formulas(
    df: pd.DataFrame, time: np.ndarray, formulas: FormulaSet
) -> tuple[pd.DataFrame, Mapping[str, FormulaError]]:
    """Add the derived parameters defined by `formulas` after the parameters of `df`, in formula order.

    Formulas see the data after the journal, the time column included, and `between` sees `time`. Returns
    the data and the errors of the formulas that could not be evaluated.
    """
    if not formulas:
        return df, MappingProxyType({})
    results = formulas.evaluate(df, time)
    if not results.values:
        return df, results.errors
    derived = pd.DataFrame(dict(results.values), index=df.index)
    return pd.concat([df, derived], axis=1), results.errors


# --- journal --------------------------------------------------------------------------------------------


def _run(project: "Project", journal: Sequence[Operation], *, annotate_last: bool) -> tuple[_State, Prefix]:
    """Apply `journal`, starting from its longest cached prefix. Returns the result and the resolved journal.

    An error of the last operation is passed on as is unless `annotate_last`; errors of earlier operations
    always get the operation's place in the journal added, since the user did not just ask for it.
    """
    cache = _cache_for(project)
    start, state = 0, None
    for length in range(len(journal), 0, -1):
        state = cache.states.get(tuple(journal[:length]))
        if state is not None:
            start = length
            break
    if state is None:
        state = _base_state(project)

    resolved = list(journal[:start])
    time_column = project.meta.time_column
    for index in range(start, len(journal)):
        op = journal[index]
        try:
            state, op = _step(state, op, time_column)
        except OperationError as exc:
            if annotate_last or index < len(journal) - 1:
                raise OperationError(
                    f"Journal operation {index + 1} of {len(journal)} ({op.kind}) cannot be applied: {exc}"
                ) from exc
            raise
        resolved.append(op)
        cache.states[tuple(resolved)] = state

    result = tuple(resolved)
    _prune(cache, project, result)
    return state, result


def _step(state: _State, op: Operation, time_column: str | None) -> tuple[_State, Operation]:
    if time_column is not None and time_column in op.parameters:
        raise OperationError(
            f"{time_column!r} is the time column; time changes only when ranges are cut out or cropped."
        )
    op = op.resolve(state.df, state.time)
    df, time = op.apply(state.df, state.time)
    return _State(df=df, time=_read_only(time), log=(*state.log, op.describe())), op


def _base_state(project: "Project") -> _State:
    time = _read_only(project.time())
    raw = project.raw
    time_column = project.meta.time_column
    df = raw.drop(columns=[time_column]) if time_column is not None else raw
    return _State(df=df, time=time, log=())


def _read_only(time: np.ndarray) -> np.ndarray:
    result = np.asarray(time, dtype=np.float64)
    if result.flags.writeable:
        result = result.view()
        result.flags.writeable = False
    return result


def _with_time_column(project: "Project", state: _State) -> pd.DataFrame:
    df = state.df.copy(deep=False)
    time_column = project.meta.time_column
    if time_column is not None:
        position = min(project.raw_columns.index(time_column), len(df.columns))
        df.insert(position, time_column, state.time)
    return df


# --- cache ----------------------------------------------------------------------------------------------


def _cache_for(project: "Project") -> _JournalCache:
    cache = _caches.get(project)
    if cache is None:
        cache = _caches[project] = _JournalCache()
    meta = project.meta
    time_base = (meta.time_column, None if meta.time_column is not None else meta.sample_rate_hz)
    if cache.time_base != time_base:
        cache.states.clear()
        cache.time_base = time_base
    return cache


def _is_prefix(prefix: Prefix, journal: Prefix) -> bool:
    return len(prefix) <= len(journal) and journal[: len(prefix)] == prefix


def _prune(cache: _JournalCache, project: "Project", current: Prefix) -> None:
    """Keep only prefixes of `current` and of the project's journal plus redo list, nearest to `current`."""
    timeline = (*project.journal, *project.redo_journal)
    kept = [key for key in cache.states if _is_prefix(key, current) or _is_prefix(key, timeline)]
    kept.sort(key=lambda key: abs(len(key) - len(current)))
    cache.states = {key: cache.states[key] for key in kept[:MAX_CACHED_STATES]}
