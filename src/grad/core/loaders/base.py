"""Common loader interface and helpers shared by the source-format loaders.

Every loader offers two steps:

- `preview(paths, options, n_rows)` reads the first rows and returns a `PreviewResult`: the parsed head,
  the options with every "auto" choice resolved, the kind of each column, units, the sample-rate estimate
  and warnings (with sample bad values) for the user to review before loading.
- `load(paths, options)` reads everything and returns a `Project`. It does not return warnings: anything
  that would lose or invent data is an error unless the options explicitly allow it, and everything else
  is already reported by `preview`.

Line numbers in warnings and errors are 1-based, as text editors count lines. Row options (header row,
units row) are 0-based line indices.
"""

import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, Protocol

import numpy as np
import pandas as pd
from charset_normalizer import from_bytes

from grad.core.errors import GradFileError, LoaderOptionsError, SourceFormatError
from grad.core.project import ParameterMeta, Project, ProjectMeta

PathArg = str | os.PathLike[str]

#: Number of bad values kept per column in warnings and errors.
MAX_SAMPLES = 5
#: Time steps varying by more than this fraction of the median step give an "irregular time" warning.
JITTER_WARNING_RATIO = 0.01
#: A sample rate given in options that differs from the time-column estimate by more than this
#: fraction gives a warning.
SAMPLE_RATE_RTOL = 0.01

#: Cell texts read as a missing value (NaN), compared after stripping surrounding whitespace.
NA_TOKENS: frozenset[str] = frozenset(
    {"", "NaN", "nan", "NAN", "-NaN", "-nan", "NA", "N/A", "n/a", "null", "NULL", "None"}
)


class Encoding(StrEnum):
    """Text encodings the loaders read. AUTO tries UTF-8 first, then detects among the Cyrillic code pages."""

    AUTO = "auto"
    UTF8 = "utf-8"
    CP1251 = "cp1251"
    CP866 = "cp866"
    KOI8_R = "koi8-r"


class DecimalSeparator(StrEnum):
    AUTO = "auto"
    POINT = "."
    COMMA = ","


class NonNumericPolicy(StrEnum):
    """What `load` does with a column holding values that are not numbers. `preview` always warns."""

    ERROR = "error"
    """Loading fails with `NonNumericDataError`, which lists the columns and sample values."""
    NAN = "nan"
    """Values that are not numbers become NaN; the rest of the column is kept."""
    DROP = "drop"
    """The whole column is left out."""


class ColumnKind(StrEnum):
    """What a column holds, as found by `preview`."""

    NUMERIC = "numeric"
    TIME = "time"
    """The time column, converted to seconds."""
    NON_NUMERIC = "non_numeric"
    """At least one value is not a number."""
    EMPTY = "empty"
    """Every value is missing."""


class WarningCode(StrEnum):
    NON_NUMERIC = "non_numeric"
    EMPTY_COLUMN = "empty_column"
    UNNAMED_COLUMN = "unnamed_column"
    TIME_COLUMN_MISSING = "time_column_missing"
    TIME_NOT_FINITE = "time_not_finite"
    TIME_NOT_INCREASING = "time_not_increasing"
    IRREGULAR_TIME = "irregular_time"
    MIDNIGHT_ROLLOVER = "midnight_rollover"
    NO_SAMPLE_RATE = "no_sample_rate"
    SAMPLE_RATE_MISMATCH = "sample_rate_mismatch"
    LENGTH_MISMATCH = "length_mismatch"
    LENGTH_TRUNCATED = "length_truncated"
    TIME_DISCONTINUITY = "time_discontinuity"
    TIME_NOT_CHECKED = "time_not_checked"
    UNITS_DIFFER = "units_differ"
    TIME_COLUMNS_DIFFER = "time_columns_differ"


class BadValue(NamedTuple):
    """A value that could not be read, with its 1-based line number in the source file."""

    line: int
    text: str


@dataclass(frozen=True, slots=True)
class LoadWarning:
    """Something the user should know about the data. Never a reason to stop on its own."""

    code: WarningCode
    message: str
    column: str | None = None
    samples: tuple[BadValue, ...] = ()
    """A few offending values, when the warning is about values."""
    count: int = 0
    """Number of offending values or rows, when that applies."""


@dataclass(frozen=True, slots=True)
class SampleRateEstimate:
    """Sample rate estimated from a time column: `1 / median(diff(time))`."""

    sample_rate_hz: float
    median_step: float
    """Median time step, seconds."""
    jitter: float
    """Largest deviation of a time step from the median step: `max |diff(time) - median_step|`, seconds."""
    intervals: int
    """Number of time steps the estimate is based on."""

    @property
    def relative_jitter(self) -> float:
        return self.jitter / self.median_step


@dataclass(frozen=True, eq=False)
class PreviewResult[O]:
    """What a loader found in the first rows of its input."""

    options: O
    """The options used, with every "auto" choice resolved to what was detected."""
    lines: tuple[str, ...]
    """The first lines of the (first) file as decoded text, to show the file as it is."""
    head: pd.DataFrame
    """The first rows as they would be loaded. Columns that are not fully numeric hold the original text."""
    columns: Mapping[str, ColumnKind]
    units: Mapping[str, str]
    sample_rate: SampleRateEstimate | None
    """Estimated from the previewed rows of the time column, if there is one."""
    warnings: tuple[LoadWarning, ...]


class Loader[O](Protocol):
    """A source-format loader."""

    def preview(self, paths: PathArg | Sequence[PathArg], options: O, n_rows: int = 50) -> PreviewResult[O]:
        """Read the first `n_rows` data rows and report what was found."""
        ...

    def load(self, paths: PathArg | Sequence[PathArg], options: O) -> Project:
        """Read everything into a new project."""
        ...


# --- options --------------------------------------------------------------------------------------------


def coerce_enum[E: StrEnum](enum: type[E], value: object, what: str) -> E:
    """Return `value` as a member of `enum`, accepting the member's value too (e.g. ";" for a delimiter)."""
    try:
        return enum(value)
    except ValueError:
        allowed = ", ".join(repr(m.value) for m in enum)
        raise LoaderOptionsError(f"Unknown {what} {value!r}; expected one of {allowed}.") from None


def check_row(value: object, what: str, *, optional: bool) -> int | None:
    """Validate a 0-based row index or count."""
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LoaderOptionsError(f"{what} must be a non-negative whole number, got {value!r}.")
    return value


def check_sample_rate(value: object) -> float | None:
    if value is None:
        return None
    message = f"Sample rate must be a positive finite number of hertz, got {value!r}."
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise LoaderOptionsError(message)
    if not (math.isfinite(value) and value > 0):
        raise LoaderOptionsError(message)
    return float(value)


def check_n_rows(n_rows: object) -> int:
    if isinstance(n_rows, bool) or not isinstance(n_rows, int) or n_rows < 0:
        raise LoaderOptionsError(
            f"Number of preview rows must be a non-negative whole number, got {n_rows!r}."
        )
    return n_rows


def as_paths(paths: PathArg | Sequence[PathArg]) -> tuple[Path, ...]:
    """One path or a sequence of paths as a tuple of `Path`. Raises `LoaderOptionsError` if empty."""
    result = (Path(paths),) if isinstance(paths, str | os.PathLike) else tuple(Path(p) for p in paths)
    if not result:
        raise LoaderOptionsError("No files given.")
    return result


# --- reading text ---------------------------------------------------------------------------------------


def read_bytes(path: Path, max_lines: int | None = None) -> bytes:
    """Read a file, or only its first `max_lines` lines (split at b"\\n"). Raises `GradFileError`."""
    try:
        with open(path, "rb") as file:
            if max_lines is None:
                return file.read()
            chunks: list[bytes] = []
            newlines = 0
            while newlines < max_lines:
                chunk = file.read(1 << 16)
                if not chunk:
                    break
                chunks.append(chunk)
                newlines += chunk.count(b"\n")
    except OSError as exc:
        raise GradFileError(f"Could not read {path}: {exc.strerror or exc}", path) from exc
    data = b"".join(chunks)
    end = -1
    for _ in range(max_lines):
        end = data.find(b"\n", end + 1)
        if end < 0:
            return data
    return data[: end + 1]


_DETECTABLE = (Encoding.CP1251, Encoding.CP866, Encoding.KOI8_R)


def decode(data: bytes, encoding: Encoding, path: Path) -> tuple[str, Encoding]:
    """Decode file content; with AUTO, return the detected encoding too. Raises `SourceFormatError`."""
    if b"\x00" in data:
        raise SourceFormatError(f"{path.name} is not a text file (it contains zero bytes).", path)
    if encoding is Encoding.AUTO:
        try:
            return data.decode("utf-8-sig"), Encoding.UTF8
        except UnicodeDecodeError:
            pass
        match = from_bytes(data, cp_isolation=[e.value.replace("-", "_") for e in _DETECTABLE]).best()
        if match is None:
            raise SourceFormatError(
                f"Could not detect the encoding of {path.name}; choose it explicitly.", path
            )
        detected = Encoding(match.encoding.replace("_", "-"))
        return data.decode(detected.value), detected
    codec = "utf-8-sig" if encoding is Encoding.UTF8 else encoding.value
    try:
        return data.decode(codec), encoding
    except UnicodeDecodeError as exc:
        line = data[: exc.start].count(b"\n") + 1
        raise SourceFormatError(
            f"{path.name} is not valid {encoding.value} text (line {line}); choose another encoding.",
            path,
            line=line,
        ) from exc


_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def split_lines(text: str) -> list[str]:
    """Split text at \\r\\n, \\r or \\n only (not at the other separators `str.splitlines` knows)."""
    lines = _LINE_BREAK.split(text)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


# --- numbers --------------------------------------------------------------------------------------------


def number_pattern(decimal: DecimalSeparator) -> re.Pattern[str]:
    """Regular expression a stripped cell must match to count as a number (infinities included)."""
    if decimal is DecimalSeparator.AUTO:
        raise ValueError("number_pattern needs a concrete decimal separator")
    d = re.escape(decimal.value)
    return re.compile(rf"[+-]?(?:(?:\d+(?:{d}\d*)?|{d}\d+)(?:e[+-]?\d+)?|inf|infinity)", re.IGNORECASE)


def parse_numbers(texts: Sequence[str], decimal: DecimalSeparator) -> tuple[np.ndarray, list[int]]:
    """Parse cells as float64; missing-value tokens become NaN.

    Returns the values and the indices of cells that are not numbers (NaN in the values). Conversion goes
    through `float`, which is correctly rounded, like pandas' CSV parser.
    """
    pattern = number_pattern(decimal)
    values = np.full(len(texts), np.nan, dtype=np.float64)
    bad: list[int] = []
    comma = decimal is DecimalSeparator.COMMA
    for i, raw in enumerate(texts):
        text = raw.strip()
        if text in NA_TOKENS:
            continue
        if pattern.fullmatch(text):
            values[i] = float(text.replace(",", ".") if comma else text)
        else:
            bad.append(i)
    return values, bad


def samples_of(bad: Sequence[int], texts: Sequence[str], lines: Sequence[int]) -> tuple[BadValue, ...]:
    """The first `MAX_SAMPLES` bad values with their line numbers."""
    return tuple(BadValue(lines[i], texts[i]) for i in bad[:MAX_SAMPLES])


# --- time and sample rate -------------------------------------------------------------------------------


def estimate_sample_rate(time: np.ndarray) -> SampleRateEstimate | None:
    """Estimate the sample rate from time values (seconds) as `1 / median step`.

    Non-finite values are skipped. Returns None if there are fewer than two finite values or the median
    step is not positive (time does not increase).
    """
    finite = np.asarray(time, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    steps = np.diff(finite)
    if steps.size == 0:
        return None
    median = float(np.median(steps))
    if not median > 0:
        return None
    jitter = float(np.max(np.abs(steps - median)))
    return SampleRateEstimate(1.0 / median, median, jitter, int(steps.size))


def check_time(time: np.ndarray, column: str) -> tuple[SampleRateEstimate | None, list[LoadWarning]]:
    """Estimate the sample rate from a time column and report missing, decreasing or irregular time."""
    time = np.asarray(time, dtype=np.float64)
    found: list[LoadWarning] = []
    finite_rows = np.flatnonzero(np.isfinite(time))
    not_finite = len(time) - finite_rows.size
    if not_finite:
        first = int(np.flatnonzero(~np.isfinite(time))[0])
        found.append(
            LoadWarning(
                WarningCode.TIME_NOT_FINITE,
                f"Time column {column!r} has {not_finite} missing or infinite value(s), "
                f"the first at sample {first + 1}.",
                column,
                count=not_finite,
            )
        )
    steps = np.diff(time[finite_rows])
    backwards = np.flatnonzero(steps <= 0)
    if backwards.size:
        k = int(backwards[0])
        before, after = finite_rows[k], finite_rows[k + 1]
        found.append(
            LoadWarning(
                WarningCode.TIME_NOT_INCREASING,
                f"Time in {column!r} does not increase at {backwards.size} place(s); the first is from "
                f"sample {before + 1} to {after + 1} ({float(time[before])!r} then {float(time[after])!r}).",
                column,
                count=int(backwards.size),
            )
        )
    estimate = estimate_sample_rate(time)
    if estimate is None:
        if len(time):
            found.append(
                LoadWarning(
                    WarningCode.NO_SAMPLE_RATE,
                    f"The sample rate cannot be estimated from {column!r}: it needs at least two increasing "
                    "time values.",
                    column,
                )
            )
    elif estimate.relative_jitter > JITTER_WARNING_RATIO:
        found.append(
            LoadWarning(
                WarningCode.IRREGULAR_TIME,
                f"Time steps in {column!r} vary by up to {estimate.jitter:.6g} s "
                f"({100 * estimate.relative_jitter:.3g}% of the median step {estimate.median_step:.6g} s).",
                column,
            )
        )
    return estimate, found


def resolve_sample_rate(
    estimate: SampleRateEstimate | None, given: float | None, time_column: str | None
) -> tuple[float | None, list[LoadWarning]]:
    """Pick the project's sample rate.

    With a time column, the estimate wins; a given rate that disagrees is reported. Without one, the given
    rate is used and its absence is reported (`load` then raises `TimeBaseError`).
    """
    if time_column is not None:
        if estimate is None:
            return given, []
        found: list[LoadWarning] = []
        rate = estimate.sample_rate_hz
        if given is not None and abs(given - rate) > SAMPLE_RATE_RTOL * rate:
            found.append(
                LoadWarning(
                    WarningCode.SAMPLE_RATE_MISMATCH,
                    f"The sample rate given, {given:.6g} Hz, differs from {estimate.sample_rate_hz:.6g} Hz "
                    f"estimated from {time_column!r}; the estimate is used.",
                    time_column,
                )
            )
        return estimate.sample_rate_hz, found
    if given is None:
        return None, [
            LoadWarning(
                WarningCode.NO_SAMPLE_RATE,
                "There is no time column and no sample rate was given; enter the sample rate.",
            )
        ]
    return given, []


# --- building the project -------------------------------------------------------------------------------


def build_project(
    data: Mapping[str, np.ndarray],
    *,
    title: str,
    sources: Sequence[Path],
    sample_rate_hz: float | None,
    time_column: str | None = None,
    time_origin: datetime | None = None,
    clock_time: bool = False,
    units: Mapping[str, str] | None = None,
    descriptions: Mapping[str, str] | None = None,
) -> Project:
    """Create a new (unsaved, hence dirty) project from loaded float64 columns."""
    raw = pd.DataFrame({name: np.asarray(values, dtype=np.float64) for name, values in data.items()})
    if not data:
        raw = pd.DataFrame(index=pd.RangeIndex(0))
    units = units or {}
    descriptions = descriptions or {}
    parameters = {
        name: ParameterMeta(name, unit=units.get(name, ""), description=descriptions.get(name, ""))
        for name in data
    }
    meta = ProjectMeta(
        title=title,
        sample_rate_hz=sample_rate_hz,
        time_column=time_column,
        time_origin=time_origin,
        clock_time=clock_time,
        source_files=tuple(os.fspath(p.absolute()) for p in sources),
    )
    return Project(raw, meta, parameters)
