"""Journal operations: small immutable records that transform the working data.

Every operation is a frozen dataclass with:

- `apply(df, time) -> (df, time)`: the transformed data and time axis. The inputs are never changed.
- `resolve(df, time)`: the operation with every value it computes from the data filled in, such as the offset
  a `ZeroOffset` removes. The project stores resolved operations, so a replay reproduces exactly what the user
  saw and the processing log can show those values. Operations that compute nothing return themselves.
- `parameters`: the names of the parameters it refers to.
- `describe()`: one line in Russian for the processing log.
- `to_dict()` and `operation_from_dict()`: the JSON form `{"op": kind, ...arguments}` kept in project.json.

`df` holds parameters only, one float64 column each, with a default 0..n-1 row index. `time` is a float64
array in seconds with one value per row. The pipeline takes the time column out of the data while the journal
runs, so operations never see it as a parameter. Time ranges are half-open: `t_start <= t < t_end`.
"""

import math
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import MISSING, dataclass, fields, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any, ClassVar, Self, cast

import numpy as np
import pandas as pd
from scipy.interpolate import PchipInterpolator

from grad.core.errors import JournalError, OperationError


class Operation(ABC):
    """Base class of journal operations. Subclasses are frozen dataclasses."""

    __slots__ = ()

    kind: ClassVar[str]
    """Name of the operation in project.json."""

    @property
    def parameters(self) -> tuple[str, ...]:
        """Names of the parameters this operation refers to; empty if it acts on all of them."""
        return ()

    def resolve(self, df: pd.DataFrame, time: np.ndarray) -> Self:
        """This operation with the values it computes from the data filled in. By default: itself."""
        return self

    @abstractmethod
    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        """Return the transformed data and time axis. Never changes `df` or `time`."""

    @abstractmethod
    def describe(self) -> str:
        """One line in Russian for the processing log."""

    def to_dict(self) -> dict[str, Any]:
        """The JSON form: `{"op": kind, field: value, ...}`."""
        result: dict[str, Any] = {"op": self.kind}
        for f in fields(cast(Any, self)):
            result[f.name] = _to_json(getattr(self, f.name))
        return result

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Rebuild an operation of this class from its JSON form. Raises `JournalError` if it is invalid."""
        if data.get("op") != cls.kind:
            raise JournalError(f"Expected operation {cls.kind!r}, got {data.get('op')!r}.")
        known = {f.name: f for f in fields(cast(Any, cls))}
        arguments = {key: value for key, value in data.items() if key != "op"}
        unknown = [key for key in arguments if key not in known]
        if unknown:
            raise JournalError(
                f"Operation {cls.kind!r} has unknown field(s): {', '.join(map(repr, unknown))}."
            )
        missing = [
            name
            for name, f in known.items()
            if f.default is MISSING and f.default_factory is MISSING and name not in arguments
        ]
        if missing:
            raise JournalError(f"Operation {cls.kind!r} lacks field(s): {', '.join(map(repr, missing))}.")
        try:
            return cls(**arguments)
        except OperationError as exc:
            raise JournalError(f"Operation {cls.kind!r} is invalid: {exc}") from exc


# --- argument checks ------------------------------------------------------------------------------------


def _to_json(value: Any) -> Any:
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, tuple):
        return list(value)
    return value


def _name(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise OperationError(f"{what}: the parameter name must be a non-empty string, got {value!r}.")
    return value


def _names(value: Any, what: str) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise OperationError(f"{what}: expected a list of parameter names, got {value!r}.")
    names = tuple(_name(name, what) for name in value)
    if not names:
        raise OperationError(f"{what}: name at least one parameter.")
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise OperationError(f"{what}: parameter(s) named more than once: {', '.join(map(repr, repeated))}.")
    return names


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise OperationError(f"{what} must be a number, got {value!r}.")
    result = float(value)
    if not math.isfinite(result):
        raise OperationError(f"{what} must be a finite number, got {value!r}.")
    return result


def _time_range(what: str, t_start: Any, t_end: Any) -> tuple[float, float]:
    start = _number(t_start, f"{what}: start time")
    end = _number(t_end, f"{what}: end time")
    if not start < end:
        raise OperationError(f"{what}: start time {_s(start)} s must be before end time {_s(end)} s.")
    return start, end


def _choice[E: StrEnum](enum: type[E], value: Any, what: str) -> E:
    try:
        return enum(value)
    except (ValueError, TypeError):
        expected = ", ".join(repr(member.value) for member in enum)
        raise OperationError(f"{what} must be one of {expected}, got {value!r}.") from None


# --- data checks ----------------------------------------------------------------------------------------


def _require(df: pd.DataFrame, names: Sequence[str]) -> None:
    missing = [name for name in names if name not in df.columns]
    if missing:
        raise OperationError(f"There is no parameter named {', '.join(map(repr, missing))}.")


def _check_time(time: np.ndarray, what: str, *, increasing: bool) -> None:
    if np.isnan(time).any():
        raise OperationError(f"{what}: the time axis has empty values (NaN).")
    if increasing and not (np.diff(time) > 0).all():
        raise OperationError(f"{what}: time must increase from each sample to the next.")


def _in_range(time: np.ndarray, t_start: float, t_end: float) -> np.ndarray:
    return (time >= t_start) & (time < t_end)


def _take(df: pd.DataFrame, rows: np.ndarray) -> pd.DataFrame:
    return df.iloc[np.flatnonzero(rows)].reset_index(drop=True)


# --- log text -------------------------------------------------------------------------------------------


def _s(seconds: float) -> str:
    """Seconds for messages: 10 significant digits keep milliseconds of a time of day."""
    return f"{seconds:.10g}"


def _range_ru(t_start: float, t_end: float) -> str:
    return f"[{_s(t_start)}; {_s(t_end)}) с"


def _quoted(names: Sequence[str]) -> str:
    return ", ".join(f"«{name}»" for name in names)


def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    """The Russian noun form for `n`: 1 отсчёт, 2 отсчёта, 5 отсчётов, 11 отсчётов, 21 отсчёт."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


# --- operations -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShiftSamples(Operation):
    """Move parameters along the samples; time is unchanged.

    A positive `samples` advances the parameters: their first `samples` values are dropped and the last
    value is repeated at the end, as GRAD v1 did for analog channels lagging behind ARINC ones. The repeated
    value is taken as is, even if it is NaN. A negative `samples` delays them: the first value is repeated at
    the start and the tail is dropped. `|samples|` must be smaller than the number of rows.
    """

    params: Sequence[str]
    """Parameter names; stored as a tuple."""
    samples: int
    kind: ClassVar[str] = "shift_samples"

    def __post_init__(self) -> None:
        object.__setattr__(self, "params", _names(self.params, "Shift"))
        if isinstance(self.samples, bool) or not isinstance(self.samples, int):
            raise OperationError(f"Shift: the number of samples must be an integer, got {self.samples!r}.")
        if self.samples == 0:
            raise OperationError("Shift: the number of samples must not be zero.")

    @property
    def parameters(self) -> tuple[str, ...]:
        return tuple(self.params)

    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        _require(df, self.params)
        n, k = len(df), self.samples
        if abs(k) >= n:
            raise OperationError(
                f"Cannot shift by {k} samples: the data has {n} rows, "
                "and the shift must be shorter than that."
            )
        out = df.copy(deep=False)
        for name in self.params:
            values = df[name].to_numpy()
            if k > 0:
                out[name] = np.concatenate([values[k:], np.full(k, values[-1])])
            else:
                out[name] = np.concatenate([np.full(-k, values[0]), values[: n + k]])
        return out, time

    def describe(self) -> str:
        k = abs(self.samples)
        direction = "раньше" if self.samples > 0 else "позже"
        noun = _plural_ru(k, "отсчёт", "отсчёта", "отсчётов")
        return f"Сдвиг параметров {_quoted(self.params)} на {k} {noun} {direction}"


class CutMode(StrEnum):
    """What happens to the time axis when a range is cut out."""

    GAP = "gap"
    """The remaining rows keep their time stamps; the time axis has a gap where the cut was."""
    SPLICE = "splice"
    """Rows after the cut move back in time, so the recording continues without a gap."""


@dataclass(frozen=True, slots=True)
class CutRange(Operation):
    """Remove the rows with `t_start <= t < t_end`.

    `GAP` keeps the time stamps of the remaining rows. `SPLICE` moves every row after the cut back in time by
    the same amount, so that the first of them takes the time stamp of the first removed row: the spacing of
    the samples is kept, also on non-uniform time; it needs time increasing from sample to sample. A range
    without samples, or one holding every sample, is an error.
    """

    t_start: float
    t_end: float
    mode: CutMode = CutMode.GAP
    kind: ClassVar[str] = "cut_range"

    def __post_init__(self) -> None:
        start, end = _time_range("Cut", self.t_start, self.t_end)
        object.__setattr__(self, "t_start", start)
        object.__setattr__(self, "t_end", end)
        object.__setattr__(self, "mode", _choice(CutMode, self.mode, "Cut mode"))

    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        _check_time(time, "Cannot cut a range", increasing=self.mode is CutMode.SPLICE)
        removed = _in_range(time, self.t_start, self.t_end)
        count = int(removed.sum())
        where = f"[{_s(self.t_start)}, {_s(self.t_end)}) s"
        if count == 0:
            raise OperationError(f"There are no samples in {where}, so there is nothing to cut.")
        if count == len(time):
            raise OperationError(f"Cutting {where} would remove all {count} samples.")
        keep = ~removed
        new_time = time[keep]
        if self.mode is CutMode.SPLICE:
            # Time increases, so the removed rows are one block: rows first..last.
            positions = np.flatnonzero(removed)
            first, last = positions[0], positions[-1]
            if last + 1 < len(time):
                new_time[first:] -= time[last + 1] - time[first]
        return _take(df, keep), new_time

    def describe(self) -> str:
        if self.mode is CutMode.SPLICE:
            return (
                f"Вырезан участок {_range_ru(self.t_start, self.t_end)}, "
                "последующие отсчёты сдвинуты по времени к началу участка"
            )
        return f"Вырезан участок {_range_ru(self.t_start, self.t_end)}, время остальных отсчётов не изменено"


@dataclass(frozen=True, slots=True)
class Crop(Operation):
    """Keep only the rows with `t_start <= t < t_end`; their time stamps are unchanged.

    A range without samples is an error.
    """

    t_start: float
    t_end: float
    kind: ClassVar[str] = "crop"

    def __post_init__(self) -> None:
        start, end = _time_range("Crop", self.t_start, self.t_end)
        object.__setattr__(self, "t_start", start)
        object.__setattr__(self, "t_end", end)

    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        _check_time(time, "Cannot crop", increasing=False)
        keep = _in_range(time, self.t_start, self.t_end)
        if not keep.any():
            raise OperationError(
                f"There are no samples in [{_s(self.t_start)}, {_s(self.t_end)}) s; "
                "cropping to it would leave no data."
            )
        return _take(df, keep), time[keep]

    def describe(self) -> str:
        return f"Оставлен участок {_range_ru(self.t_start, self.t_end)}"


class InterpolationMethod(StrEnum):
    """How `Interpolate` fills empty values."""

    LINEAR = "linear"
    """Straight line between the neighbouring valid samples."""
    NEAREST = "nearest"
    """Value of the valid sample nearest in time; the earlier one on a tie."""
    PCHIP = "pchip"
    """Shape-preserving piecewise cubic (PCHIP): smooth, without overshoot between samples."""


_METHOD_RU: Mapping[InterpolationMethod, str] = MappingProxyType(
    {
        InterpolationMethod.LINEAR: "линейная интерполяция",
        InterpolationMethod.NEAREST: "по ближайшему отсчёту",
        InterpolationMethod.PCHIP: "монотонный кубический сплайн PCHIP",
    }
)


def _fill(x: np.ndarray, y: np.ndarray, xq: np.ndarray, method: InterpolationMethod) -> np.ndarray:
    """Values at `xq` from the valid samples `(x, y)`; outside `x` the nearest end value."""
    if len(x) == 1:
        return np.full(len(xq), y[0])
    if method is InterpolationMethod.LINEAR:
        return np.interp(xq, x, y)
    if method is InterpolationMethod.NEAREST:
        after = np.searchsorted(x, xq)
        left = np.clip(after - 1, 0, len(x) - 1)
        right = np.clip(after, 0, len(x) - 1)
        return np.where(x[right] - xq < xq - x[left], y[right], y[left])
    values = PchipInterpolator(x, y, extrapolate=False)(xq)
    return np.where(xq < x[0], y[0], np.where(xq > x[-1], y[-1], values))


@dataclass(frozen=True, slots=True)
class Interpolate(Operation):
    """Fill empty values (NaN) by interpolating over time.

    Time is the x axis, not the row number, so gaps in non-uniform time are filled correctly; time must
    increase from sample to sample. Valid values are kept exactly. Empty values before the first or after the
    last valid one take that value. `params=None` fills every parameter and skips those without a single
    valid value; a named parameter without one is an error.
    """

    params: Sequence[str] | None = None
    """Parameter names, stored as a tuple; `None` for all parameters."""
    method: InterpolationMethod = InterpolationMethod.LINEAR
    kind: ClassVar[str] = "interpolate"

    def __post_init__(self) -> None:
        if self.params is not None:
            object.__setattr__(self, "params", _names(self.params, "Interpolation"))
        object.__setattr__(self, "method", _choice(InterpolationMethod, self.method, "Interpolation method"))

    @property
    def parameters(self) -> tuple[str, ...]:
        return tuple(self.params or ())

    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        if self.params is not None:
            _require(df, self.params)
        _check_time(time, "Cannot interpolate", increasing=True)
        names = self.params if self.params is not None else tuple(df.columns)
        out = df.copy(deep=False)
        for name in names:
            values = df[name].to_numpy()
            empty = np.isnan(values)
            if not empty.any():
                continue
            if empty.all():
                if self.params is None:
                    continue
                raise OperationError(
                    f"Parameter {name!r} has no values to interpolate from: all are empty (NaN)."
                )
            filled = values.copy()
            filled[empty] = _fill(time[~empty], values[~empty], time[empty], self.method)
            out[name] = filled
        return out, time

    def describe(self) -> str:
        target = _quoted(self.params) if self.params is not None else "все параметры"
        return f"Заполнение пропусков ({_METHOD_RU[self.method]}): {target}"


class Statistic(StrEnum):
    """The statistic `ZeroOffset` subtracts."""

    MEAN = "mean"
    MEDIAN = "median"


_STATISTIC_RU: Mapping[Statistic, str] = MappingProxyType(
    {Statistic.MEAN: "среднего", Statistic.MEDIAN: "медианы"}
)


@dataclass(frozen=True, slots=True)
class ZeroOffset(Operation):
    """Subtract a parameter's mean or median over `t_start <= t < t_end` from all of its values.

    Empty values (NaN) in the range are ignored. `value` is the subtracted statistic: `resolve` computes it
    when the operation is appended, and replays subtract the stored value. A range without samples, or with
    empty values only, is an error.
    """

    param: str
    t_start: float
    t_end: float
    statistic: Statistic = Statistic.MEAN
    value: float | None = None
    kind: ClassVar[str] = "zero_offset"

    def __post_init__(self) -> None:
        object.__setattr__(self, "param", _name(self.param, "Zero offset"))
        start, end = _time_range("Zero offset", self.t_start, self.t_end)
        object.__setattr__(self, "t_start", start)
        object.__setattr__(self, "t_end", end)
        object.__setattr__(self, "statistic", _choice(Statistic, self.statistic, "Zero offset statistic"))
        if self.value is not None:
            object.__setattr__(self, "value", _number(self.value, "Zero offset: value"))

    @property
    def parameters(self) -> tuple[str, ...]:
        return (self.param,)

    def resolve(self, df: pd.DataFrame, time: np.ndarray) -> Self:
        if self.value is not None:
            return self
        _require(df, [self.param])
        _check_time(time, "Cannot compute the offset", increasing=False)
        in_range = _in_range(time, self.t_start, self.t_end)
        where = f"[{_s(self.t_start)}, {_s(self.t_end)}) s"
        if not in_range.any():
            raise OperationError(
                f"There are no samples in {where} to compute the offset of {self.param!r} from; "
                "choose a range that contains data."
            )
        values = df[self.param].to_numpy()[in_range]
        values = values[~np.isnan(values)]
        if values.size == 0:
            raise OperationError(
                f"{self.param!r} has only empty values (NaN) in {where}; choose a range that contains data."
            )
        value = float(np.mean(values) if self.statistic is Statistic.MEAN else np.median(values))
        if not math.isfinite(value):
            raise OperationError(
                f"The {self.statistic.value} of {self.param!r} in {where} is {value}; "
                "the range holds infinite values."
            )
        return replace(self, value=value)

    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        value = self.resolve(df, time).value
        assert value is not None  # resolve() fills it in or raises
        out = df.copy(deep=False)
        out[self.param] = df[self.param].to_numpy() - value
        return out, time

    def describe(self) -> str:
        where = _range_ru(self.t_start, self.t_end)
        text = f"Вычитание {_STATISTIC_RU[self.statistic]} «{self.param}» на участке {where}"
        return text if self.value is None else f"{text}: {self.value:.6g}"


#: Operation classes by their `kind`, as written in project.json.
OPERATION_TYPES: Mapping[str, type[Operation]] = MappingProxyType(
    {cls.kind: cls for cls in (ShiftSamples, CutRange, Crop, Interpolate, ZeroOffset)}
)


def operation_from_dict(data: Any) -> Operation:
    """Rebuild an operation from its JSON form. Raises `JournalError` if it is not a valid operation."""
    if not isinstance(data, Mapping):
        raise JournalError(f"An operation must be a JSON object, got {data!r}.")
    kind = data.get("op")
    cls = OPERATION_TYPES.get(kind) if isinstance(kind, str) else None
    if cls is None:
        raise JournalError(f"Unknown operation {kind!r}; the project may come from a newer GRAD.")
    return cls.from_dict(data)
