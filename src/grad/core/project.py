"""Project model: immutable raw data plus metadata, parameters, formulas, journal and calibrations.

Raw data is stored once and never mutated; `Project.raw` hands out copy-on-write views. Metadata objects,
journal operations, the formula set and calibration results are immutable, so every change goes through a
`Project` method that marks the project dirty and notifies observers. The working data is computed from the
project by `grad.core.pipeline`.
"""

import copy
import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from grad.core import pipeline
from grad.core.calibration import CalibrationResult
from grad.core.errors import (
    CalibrationError,
    FormulaError,
    JournalError,
    ProjectValidationError,
    TimeBaseError,
)
from grad.core.formulas import Formula, FormulaSet
from grad.core.operations import Operation


def utc_now() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def _check_aware(value: datetime, what: str) -> None:
    if not isinstance(value, datetime):
        raise ProjectValidationError(f"{what} must be a datetime, got {value!r}.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ProjectValidationError(f"{what} must include a time zone, got {value.isoformat()}.")


def _frozen_extra(extra: Mapping[str, Any], known: frozenset[str], owner: str) -> Mapping[str, Any]:
    """Deep-copy unknown JSON fields so later edits to the source cannot reach the project.

    `known` are the keys the owner writes itself; an extra field with such a key would shadow it on save.
    """
    clash = sorted(known & extra.keys())
    if clash:
        raise ProjectValidationError(f"{owner}: extra fields use reserved keys: {', '.join(clash)}.")
    return MappingProxyType(copy.deepcopy(dict(extra)))


#: Keys of a parameter entry and of `meta` in project.json that the dataclasses below own.
PARAMETER_KEYS: frozenset[str] = frozenset({"name", "unit", "description", "source"})
META_KEYS: frozenset[str] = frozenset(
    {
        "title",
        "created",
        "modified",
        "sample_rate_hz",
        "time_column",
        "time_origin",
        "clock_time",
        "source_files",
        "notes",
    }
)


class ParameterSource(StrEnum):
    """Where a parameter's values come from."""

    RAW = "raw"
    """A column of the raw data, as loaded."""
    DERIVED = "derived"
    """Computed by a formula."""


@dataclass(frozen=True, slots=True)
class ParameterMeta:
    """Descriptive information about one parameter. Values live in the raw data or come from a formula."""

    name: str
    unit: str = ""
    description: str = ""
    source: ParameterSource = ParameterSource.RAW
    extra: Mapping[str, Any] = field(default_factory=dict, hash=False)
    """Fields of this parameter's entry in project.json that this GRAD does not know; kept for round trips."""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ProjectValidationError(f"Parameter name must be a non-empty string, got {self.name!r}.")
        for attr in ("unit", "description"):
            if not isinstance(getattr(self, attr), str):
                raise ProjectValidationError(f"Parameter {self.name!r}: {attr} must be a string.")
        try:
            source = ParameterSource(self.source)
        except ValueError:
            raise ProjectValidationError(
                f"Parameter {self.name!r}: unknown source {self.source!r}; "
                f"expected one of {[s.value for s in ParameterSource]}."
            ) from None
        object.__setattr__(self, "source", source)
        object.__setattr__(
            self, "extra", _frozen_extra(self.extra, PARAMETER_KEYS, f"Parameter {self.name!r}")
        )


@dataclass(frozen=True, slots=True)
class ProjectMeta:
    """Information about the recording and the project as a whole."""

    title: str = ""
    created: datetime = field(default_factory=utc_now)
    modified: datetime = field(default_factory=utc_now)
    sample_rate_hz: float | None = None
    """Samples per second, if known. Used to build time when there is no time column."""
    time_column: str | None = None
    """Name of the raw column holding time, if any."""
    time_origin: datetime | None = None
    """Calendar date and time at which the time column reads 0, if the source gave one.

    Loaders set it for date-and-time columns, whose values become seconds since midnight of the first
    sample's date; it is that midnight. A naive datetime means local clock time with an unknown time zone.
    """
    clock_time: bool = False
    """True if the time column holds clock time (seconds since midnight), so plots can show the time of day.

    Loaders set it for `HH:MM:SS` and date-and-time columns. It needs a time column.
    """
    source_files: tuple[str, ...] = ()
    notes: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict, hash=False)
    """Fields of `meta` in project.json that this GRAD does not know; kept for round trips."""

    def __post_init__(self) -> None:
        for attr in ("title", "notes"):
            if not isinstance(getattr(self, attr), str):
                raise ProjectValidationError(f"Project {attr} must be a string.")
        _check_aware(self.created, "Creation time")
        _check_aware(self.modified, "Modification time")

        rate = self.sample_rate_hz
        if rate is not None:
            if isinstance(rate, bool) or not isinstance(rate, int | float):
                raise ProjectValidationError(f"Sample rate must be a number, got {rate!r}.")
            rate = float(rate)
            if not (math.isfinite(rate) and rate > 0):
                raise ProjectValidationError(f"Sample rate must be a positive finite number, got {rate!r}.")
            object.__setattr__(self, "sample_rate_hz", rate)

        if self.time_column is not None and (not isinstance(self.time_column, str) or not self.time_column):
            raise ProjectValidationError(f"Time column must be a non-empty string, got {self.time_column!r}.")
        if self.time_origin is not None and not isinstance(self.time_origin, datetime):
            raise ProjectValidationError(f"Time origin must be a datetime, got {self.time_origin!r}.")
        if not isinstance(self.clock_time, bool):
            raise ProjectValidationError(f"Clock time must be true or false, got {self.clock_time!r}.")
        if self.clock_time and self.time_column is None:
            raise ProjectValidationError("Time can only be clock time when the project has a time column.")

        if isinstance(self.source_files, str) or not all(isinstance(f, str) for f in self.source_files):
            raise ProjectValidationError("Source files must be a sequence of strings.")
        object.__setattr__(self, "source_files", tuple(self.source_files))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, META_KEYS, "Project metadata"))


class ProjectChange(StrEnum):
    """What changed; passed to project observers."""

    META = "meta"
    PARAMETERS = "parameters"
    JOURNAL = "journal"
    """An operation was appended, undone or redone."""
    FORMULAS = "formulas"
    """A formula was added, changed, removed or renamed; derived parameters changed with it."""
    CALIBRATIONS = "calibrations"
    """A calibration result was added or removed."""
    SAVED = "saved"
    """The project was saved: `modified` was updated and the dirty flag cleared."""


ProjectObserver = Callable[[ProjectChange], None]

#: Top-level project.json keys owned by the file format; `Project.extra` must not use them.
RESERVED_KEYS: frozenset[str] = frozenset(
    {"schema_version", "meta", "parameters", "formulas", "journal", "calibrations"}
)


def _validate_raw(raw: pd.DataFrame) -> None:
    if not isinstance(raw, pd.DataFrame):
        raise ProjectValidationError(f"Raw data must be a pandas DataFrame, got {type(raw).__name__}.")
    names = list(raw.columns)
    for name in names:
        if not isinstance(name, str) or not name:
            raise ProjectValidationError(f"Parameter names must be non-empty strings, got {name!r}.")
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    if duplicates:
        raise ProjectValidationError(f"Parameter names must be unique; repeated: {', '.join(duplicates)}.")
    for name, dtype in raw.dtypes.items():
        if dtype != np.dtype(np.float64):
            raise ProjectValidationError(
                f"Parameter {name!r} has type {dtype}; raw data must be float64. "
                "Convert it explicitly before creating the project."
            )
    if not raw.index.equals(pd.RangeIndex(len(raw))):
        raise ProjectValidationError(
            "Raw data must have a default 0..n-1 row index; move time or other index values into a column."
        )
    if not names and len(raw) > 0:
        raise ProjectValidationError("Raw data has rows but no columns.")


class Project:
    """A GRAD project.

    Holds the raw data (never mutated), metadata, per-parameter info, formulas, the operation journal and
    calibration results. `grad.core.pipeline.compute` turns it into working data; `grad.core.calibration.fit`
    computes calibration results from that, and `add_calibration` keeps them.

    The journal changes only through `apply`, `undo` and `redo`. Undone operations wait in the redo list,
    which lives in memory only and is cleared when a new operation is applied. Formulas change through
    `add_formula`, `update_formula`, `remove_formula` and `rename_formula`, which keep the derived parameters
    in step; formula edits are not journal operations.
    """

    def __init__(
        self,
        raw: pd.DataFrame,
        meta: ProjectMeta | None = None,
        parameters: Mapping[str, ParameterMeta] | None = None,
        formulas: FormulaSet | Mapping[str, str] | None = None,
        journal: Sequence[Operation] = (),
        calibrations: Sequence[CalibrationResult] = (),
        extra: Mapping[str, Any] | None = None,
        *,
        dirty: bool = True,
    ) -> None:
        """Create a project.

        `raw` must have unique non-empty string column names, float64 columns and a default row index.
        Raw columns without an entry in `parameters` get a default `ParameterMeta`. `formulas` is a
        `FormulaSet` or a mapping of derived parameter name -> formula text; formulas with errors are kept
        and reported when the working data is computed. A new project starts dirty (unsaved); a loader passes
        `dirty=False`.
        """
        _validate_raw(raw)
        # pandas copy-on-write: this shallow copy shares memory, but writes through either side never
        # reach the other, so neither the caller nor views handed out by `raw` can alter stored data.
        self._raw: pd.DataFrame = raw.copy(deep=False)
        self._formulas: FormulaSet = self._checked_formulas(formulas or {})
        self._meta: ProjectMeta = self._checked_meta(meta if meta is not None else ProjectMeta())
        self._parameters: dict[str, ParameterMeta] = self._checked_parameters(
            parameters or {}, self._formulas
        )
        self._journal: list[Operation] = self._checked_journal(journal)
        self._redo: list[Operation] = []
        """Undone operations, the most recently undone last."""
        self._calibrations: list[CalibrationResult] = self._checked_calibrations(calibrations)
        self._extra: Mapping[str, Any] = _frozen_extra(extra or {}, RESERVED_KEYS, "Project")
        self._dirty = dirty
        self._observers: list[ProjectObserver] = []

    # --- validation helpers -------------------------------------------------------------------------

    def _checked_formulas(self, formulas: FormulaSet | Mapping[str, str]) -> FormulaSet:
        items: list[Formula] = []
        if isinstance(formulas, FormulaSet):
            items = list(formulas.values())
        else:
            for name, text in formulas.items():
                if not isinstance(name, str) or not name or not isinstance(text, str):
                    raise ProjectValidationError(f"Formula {name!r} must map a parameter name to a string.")
                items.append(Formula(name, text))
        for formula in items:
            if formula.name in self._raw.columns:
                raise ProjectValidationError(
                    f"Formula for {formula.name!r} would overwrite a raw parameter; "
                    "formulas define new parameters only."
                )
        # From a FormulaSet, the new set keeps the parsed formulas instead of parsing them again.
        return FormulaSet(
            formulas if isinstance(formulas, FormulaSet) else items, raw_names=self._raw.columns
        )

    @staticmethod
    def _checked_journal(journal: Sequence[Operation]) -> list[Operation]:
        result = list(journal)
        for number, op in enumerate(result, start=1):
            if not isinstance(op, Operation):
                raise ProjectValidationError(f"Journal entry {number} is not an operation: {op!r}.")
        return result

    @staticmethod
    def _checked_calibrations(calibrations: Sequence[CalibrationResult]) -> list[CalibrationResult]:
        result = list(calibrations)
        for number, item in enumerate(result, start=1):
            if not isinstance(item, CalibrationResult):
                raise ProjectValidationError(f"Calibration {number} is not a calibration result: {item!r}.")
        return result

    def _checked_meta(self, meta: ProjectMeta) -> ProjectMeta:
        if not isinstance(meta, ProjectMeta):
            raise ProjectValidationError(f"Project metadata must be ProjectMeta, got {type(meta).__name__}.")
        if meta.time_column is not None and meta.time_column not in self._raw.columns:
            raise ProjectValidationError(f"Time column {meta.time_column!r} is not a raw parameter.")
        return meta

    def _checked_parameters(
        self, parameters: Mapping[str, ParameterMeta], formulas: FormulaSet
    ) -> dict[str, ParameterMeta]:
        for key, param in parameters.items():
            if not isinstance(param, ParameterMeta):
                raise ProjectValidationError(f"Parameter {key!r}: expected ParameterMeta, got {param!r}.")
            if key != param.name:
                raise ProjectValidationError(f"Parameter stored under {key!r} is named {param.name!r}.")
        unknown = [n for n in parameters if n not in self._raw.columns and n not in formulas]
        if unknown:
            raise ProjectValidationError(
                f"Parameters {', '.join(map(repr, unknown))} are neither raw columns nor defined by formulas."
            )
        result: dict[str, ParameterMeta] = {}
        for name in self._raw.columns:
            param = parameters.get(name, ParameterMeta(name))
            if param.source is not ParameterSource.RAW:
                raise ProjectValidationError(
                    f"Parameter {name!r} is a raw column but is marked {param.source}."
                )
            result[name] = param
        for name in formulas:
            param = parameters.get(name, ParameterMeta(name, source=ParameterSource.DERIVED))
            if param.source is not ParameterSource.DERIVED:
                raise ProjectValidationError(f"Parameter {name!r} is defined by a formula but is marked raw.")
            result[name] = param
        return result

    # --- read access --------------------------------------------------------------------------------

    @property
    def raw(self) -> pd.DataFrame:
        """The raw data. A copy-on-write view: changing it never changes the project."""
        return self._raw.copy(deep=False)

    @property
    def n_rows(self) -> int:
        return len(self._raw)

    @property
    def raw_columns(self) -> tuple[str, ...]:
        return tuple(self._raw.columns)

    @property
    def meta(self) -> ProjectMeta:
        return self._meta

    @property
    def parameters(self) -> Mapping[str, ParameterMeta]:
        """Raw parameters in column order, then derived ones. Read-only."""
        return MappingProxyType(self._parameters)

    @property
    def formulas(self) -> FormulaSet:
        """Derived parameter name -> `Formula`, in the order they were added. Immutable."""
        return self._formulas

    @property
    def journal(self) -> tuple[Operation, ...]:
        """Applied operations, in order. Operations are immutable."""
        return tuple(self._journal)

    @property
    def redo_journal(self) -> tuple[Operation, ...]:
        """Undone operations in the order `redo` would apply them again: the next one first."""
        return tuple(reversed(self._redo))

    @property
    def can_undo(self) -> bool:
        return bool(self._journal)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def calibrations(self) -> tuple[CalibrationResult, ...]:
        """Saved calibration results, in the order they were added. Results are immutable."""
        return tuple(self._calibrations)

    @property
    def extra(self) -> Mapping[str, Any]:
        """Top-level project.json fields this GRAD does not know; kept for round trips. Read-only."""
        return self._extra

    @property
    def dirty(self) -> bool:
        """True if the project has changes that are not saved."""
        return self._dirty

    def time(self) -> np.ndarray:
        """Time of every sample, float64.

        The time column if one is set; otherwise `arange(n) / sample_rate_hz`, starting at 0.
        Raises `TimeBaseError` if neither is known.
        """
        if self._meta.time_column is not None:
            return self._raw[self._meta.time_column].to_numpy()
        if self._meta.sample_rate_hz is not None:
            return np.arange(self.n_rows, dtype=np.float64) / self._meta.sample_rate_hz
        raise TimeBaseError("Time is unknown: set a time column or a sample rate for the project.")

    # --- changes ------------------------------------------------------------------------------------

    def subscribe(self, observer: ProjectObserver) -> Callable[[], None]:
        """Call `observer(change)` after every change. Returns a function that unsubscribes it."""
        self._observers.append(observer)

        def unsubscribe() -> None:
            if observer in self._observers:
                self._observers.remove(observer)

        return unsubscribe

    def _changed(self, change: ProjectChange, *, dirty: bool = True) -> None:
        self._dirty = dirty
        for observer in list(self._observers):
            observer(change)

    def set_meta(self, meta: ProjectMeta) -> None:
        """Replace the project metadata."""
        self._meta = self._checked_meta(meta)
        self._changed(ProjectChange.META)

    def update_meta(self, **changes: Any) -> None:
        """Change some metadata fields, e.g. `update_meta(title="Flight 12", sample_rate_hz=128.0)`."""
        self.set_meta(replace(self._meta, **changes))

    def set_parameter(self, param: ParameterMeta) -> None:
        """Replace the info of an existing parameter."""
        if param.name not in self._parameters:
            raise ProjectValidationError(f"There is no parameter named {param.name!r}.")
        parameters = dict(self._parameters)
        parameters[param.name] = param
        self._parameters = self._checked_parameters(parameters, self._formulas)
        self._changed(ProjectChange.PARAMETERS)

    def update_parameter(self, name: str, /, **changes: Any) -> None:
        """Change some fields of a parameter's info, e.g. `update_parameter("load", unit="kN")`."""
        if name not in self._parameters:
            raise ProjectValidationError(f"There is no parameter named {name!r}.")
        if changes.get("name", name) != name:
            raise ProjectValidationError(
                "Renaming a parameter is not a metadata change: derived parameters are renamed with "
                "rename_formula, raw ones by a journal operation."
            )
        self.set_parameter(replace(self._parameters[name], **changes))

    def add_formula(self, name: str, text: str) -> None:
        """Define the new derived parameter `name` by the formula `text`; it is added after the others.

        Raises `FormulaError` if `name` is already a parameter, if `text` does not parse, or if the formula
        refers to itself or closes a cycle; the project is then left as it was. Parameters the formula uses
        need not exist yet: unknown names are reported when the working data is computed.
        """
        formulas = self._formulas.add(name, text)
        parameters = dict(self._parameters)
        parameters[name] = ParameterMeta(name, source=ParameterSource.DERIVED)
        self._set_formulas(formulas, parameters)

    def update_formula(self, name: str, text: str) -> None:
        """Give the derived parameter `name` the formula `text`. Raises `FormulaError` as `add_formula`."""
        self._set_formulas(self._formulas.update(name, text), self._parameters)

    def remove_formula(self, name: str) -> None:
        """Remove the derived parameter `name` and its formula. Formulas that use it report it as unknown."""
        formulas = self._formulas.remove(name)
        self._set_formulas(formulas, {key: p for key, p in self._parameters.items() if key != name})

    def rename_formula(self, old: str, new: str) -> None:
        """Rename the derived parameter `old` to `new` and rewrite every formula that uses it.

        Its info (unit, description) moves with it. Raises `FormulaError` if `old` is not defined by a formula
        or `new` is already a parameter. Raw parameters are not renamed here.
        """
        if old not in self._formulas:
            raise FormulaError(
                f"{old!r} is not defined by a formula; only derived parameters are renamed here"
            )
        formulas = self._formulas.rename(old, new)
        parameters = {
            (new if key == old else key): (replace(param, name=new) if key == old else param)
            for key, param in self._parameters.items()
        }
        self._set_formulas(formulas, parameters)

    def _set_formulas(self, formulas: FormulaSet, parameters: Mapping[str, ParameterMeta]) -> None:
        self._parameters = self._checked_parameters(parameters, formulas)
        self._formulas = formulas
        self._changed(ProjectChange.FORMULAS)

    def add_calibration(self, result: CalibrationResult) -> None:
        """Keep the calibration result `result`, after the others."""
        if not isinstance(result, CalibrationResult):
            raise ProjectValidationError(f"Expected a calibration result, got {result!r}.")
        self._calibrations.append(result)
        self._changed(ProjectChange.CALIBRATIONS)

    def remove_calibration(self, index: int) -> CalibrationResult:
        """Remove the calibration result at 0-based `index` and return it.

        Raises `CalibrationError` if there is no calibration at `index`.
        """
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(self._calibrations):
            raise CalibrationError(
                f"There is no calibration number {index!r}; the project has {len(self._calibrations)}."
            )
        result = self._calibrations.pop(index)
        self._changed(ProjectChange.CALIBRATIONS)
        return result

    def apply(self, op: Operation) -> Operation:
        """Append `op` to the journal and return it as stored.

        The operation is first applied to the current working data. Values it computes from the data (such as
        the offset of `ZeroOffset`) are filled in. If it cannot be applied, `OperationError` is raised and the
        project is left as it was. Applying an operation clears the redo list.
        """
        if not isinstance(op, Operation):
            raise ProjectValidationError(f"Expected a journal operation, got {op!r}.")
        resolved = pipeline.try_append(self, op)
        self._journal.append(resolved)
        self._redo.clear()
        self._changed(ProjectChange.JOURNAL)
        return resolved

    def apply_all(self, ops: Sequence[Operation]) -> tuple[Operation, ...]:
        """Append `ops` in order, as one change, and return them as stored.

        Either every operation is appended or, if any of them cannot be applied (`OperationError`), none is
        and the project is left as it was. Each one is an ordinary journal entry, so Undo takes them back one
        at a time. An empty `ops` changes nothing.
        """
        for op in ops:
            if not isinstance(op, Operation):
                raise ProjectValidationError(f"Expected a journal operation, got {op!r}.")
        resolved = pipeline.try_extend(self, ops)
        if not resolved:
            return ()
        self._journal.extend(resolved)
        self._redo.clear()
        self._changed(ProjectChange.JOURNAL)
        return resolved

    def undo(self) -> Operation:
        """Remove the last operation from the journal and return it. Raises `JournalError` if it is empty."""
        if not self._journal:
            raise JournalError("There is nothing to undo.")
        op = self._journal.pop()
        self._redo.append(op)
        self._changed(ProjectChange.JOURNAL)
        return op

    def redo(self) -> Operation:
        """Apply the most recently undone operation again and return it.

        Raises `JournalError` if nothing was undone, and `OperationError` if the operation no longer applies
        (for example after the time column was changed); the redo list is then left as it was.
        """
        if not self._redo:
            raise JournalError("There is nothing to redo.")
        op = pipeline.try_append(self, self._redo[-1])
        self._redo.pop()
        self._journal.append(op)
        self._changed(ProjectChange.JOURNAL)
        return op

    def mark_saved(self, modified: datetime) -> None:
        """Record a successful save at `modified`: update the metadata and clear the dirty flag."""
        self._meta = self._checked_meta(replace(self._meta, modified=modified))
        self._changed(ProjectChange.SAVED, dirty=False)
