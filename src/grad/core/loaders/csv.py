"""Read delimited text files (CSV, semicolon-, tab- or whitespace-separated) into a project.

Layout of a file, with 0-based line indices as given in `CsvOptions`:

- lines above `header_row` are ignored (a preamble: title, date...);
- `header_row` holds the column names (or None: columns are named "Column 1", "Column 2"...);
- `units_row`, if set, holds the units, which become `ParameterMeta.unit`;
- `skip_rows` more lines are skipped after the header and units rows;
- every other non-blank line is a data row and must have as many fields as the header.

Delimiter, decimal separator and encoding can be detected ("auto"). Every column must be numeric; values that
are not numbers are reported with samples by `preview`, and `load` refuses them unless the options say to
load them as NaN or to leave the column out. The time column may hold seconds, clock times (HH:MM:SS.fff)
or dates and times; the latter two are converted to seconds since midnight.
"""

import csv
import io
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from grad.core.errors import (
    LoaderOptionsError,
    NonNumericDataError,
    SourceFormatError,
    TimeBaseError,
)
from grad.core.loaders.base import (
    NA_TOKENS,
    BadValue,
    ColumnKind,
    DecimalSeparator,
    Encoding,
    LoadWarning,
    NonNumericPolicy,
    PathArg,
    PreviewResult,
    WarningCode,
    as_paths,
    build_project,
    check_n_rows,
    check_row,
    check_sample_rate,
    check_time,
    coerce_enum,
    decode,
    number_pattern,
    parse_numbers,
    read_bytes,
    resolve_sample_rate,
    samples_of,
    split_lines,
)
from grad.core.project import Project

#: Data rows used to detect the delimiter and decimal separator.
DETECTION_ROWS = 200
#: Extra lines read by `preview` beyond the rows it shows, to make up for blank lines.
PREVIEW_MARGIN = 50
#: Name pattern for columns without a name; filled with the 1-based column position.
DEFAULT_COLUMN_NAME = "Column {}"


class Delimiter(StrEnum):
    AUTO = "auto"
    SEMICOLON = ";"
    COMMA = ","
    TAB = "\t"
    WHITESPACE = "whitespace"
    """One or more spaces or tabs."""


class TimeFormat(StrEnum):
    SECONDS = "seconds"
    """Numbers of seconds, loaded as they are."""
    HMS = "hms"
    """Clock time HH:MM:SS with an optional fraction (.fff or ,fff), loaded as seconds since midnight."""
    DATETIME = "datetime"
    """Date and time, loaded as seconds since midnight of the first sample's date (the time origin)."""


@dataclass(frozen=True, slots=True)
class CsvOptions:
    delimiter: Delimiter = Delimiter.AUTO
    decimal: DecimalSeparator = DecimalSeparator.AUTO
    encoding: Encoding = Encoding.AUTO
    header_row: int | None = 0
    """0-based line holding the column names, or None if the file has none."""
    units_row: int | None = None
    """0-based line holding the units, or None."""
    skip_rows: int = 0
    """Lines skipped after the header and units rows, before the data starts."""
    time_column: str | None = None
    time_format: TimeFormat = TimeFormat.SECONDS
    datetime_format: str | None = None
    """strftime-style format for `TimeFormat.DATETIME`, e.g. "%d.%m.%Y %H:%M:%S.%f"; None means ISO 8601."""
    sample_rate_hz: float | None = None
    """Samples per second. Required without a time column; with one, the rate estimated from it is used."""
    non_numeric: NonNumericPolicy = NonNumericPolicy.ERROR
    """What `load` does with columns holding values that are not numbers."""

    def __post_init__(self) -> None:
        def put(name: str, value: object) -> None:
            object.__setattr__(self, name, value)

        put("delimiter", coerce_enum(Delimiter, self.delimiter, "delimiter"))
        put("decimal", coerce_enum(DecimalSeparator, self.decimal, "decimal separator"))
        put("encoding", coerce_enum(Encoding, self.encoding, "encoding"))
        put("time_format", coerce_enum(TimeFormat, self.time_format, "time format"))
        put("non_numeric", coerce_enum(NonNumericPolicy, self.non_numeric, "non-numeric policy"))
        header = check_row(self.header_row, "Header row", optional=True)
        units = check_row(self.units_row, "Units row", optional=True)
        check_row(self.skip_rows, "Rows to skip", optional=False)
        if header is not None and header == units:
            raise LoaderOptionsError("The column names and the units cannot be on the same row.")
        if self.delimiter is Delimiter.COMMA and self.decimal is DecimalSeparator.COMMA:
            raise LoaderOptionsError("The delimiter and the decimal separator cannot both be a comma.")
        for name in ("time_column", "datetime_format"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value):
                raise LoaderOptionsError(f"{name.replace('_', ' ').capitalize()} must be non-empty text.")
        put("sample_rate_hz", check_sample_rate(self.sample_rate_hz))

    @property
    def first_data_line(self) -> int:
        """0-based index of the first line that may hold data."""
        rows = [r for r in (self.header_row, self.units_row) if r is not None]
        return (max(rows) + 1 if rows else 0) + self.skip_rows


# --- fields and format detection ------------------------------------------------------------------------

_SPACES = re.compile(r"[ \t]+")
_PRIORITY = (Delimiter.SEMICOLON, Delimiter.TAB, Delimiter.COMMA, Delimiter.WHITESPACE)


def split_fields(line: str, delimiter: Delimiter) -> list[str]:
    """Split one line into fields. Quoted fields ("a;b") are honoured for single-character delimiters."""
    if delimiter is Delimiter.WHITESPACE:
        stripped = line.strip(" \t")
        return _SPACES.split(stripped) if stripped else []
    if delimiter is Delimiter.AUTO:
        raise ValueError("split_fields needs a concrete delimiter")
    if '"' in line:
        return next(csv.reader([line], delimiter=delimiter.value))
    return line.split(delimiter.value)


def detect_format(
    header: str | None,
    lines: Sequence[str],
    delimiter: Delimiter = Delimiter.AUTO,
    decimal: DecimalSeparator = DecimalSeparator.AUTO,
) -> tuple[Delimiter, DecimalSeparator]:
    """Choose the delimiter and decimal separator that read `lines` (data rows) best.

    Explicit choices are kept. Candidates are ranked by: every line (and the header) has the same number of
    fields; the share of non-empty fields that are numbers; more than one column; then the order
    semicolon, tab, comma, whitespace and point before comma.
    """
    delimiters = _PRIORITY if delimiter is Delimiter.AUTO else (delimiter,)
    decimals = (
        (DecimalSeparator.POINT, DecimalSeparator.COMMA) if decimal is DecimalSeparator.AUTO else (decimal,)
    )
    best: tuple[tuple[bool, float, bool], Delimiter, DecimalSeparator] | None = None
    for d in delimiters:
        rows = [split_fields(line, d) for line in lines]
        counts = {len(r) for r in rows}
        if header is not None:
            counts.add(len(split_fields(header, d)))
        width = max(counts) if counts else 0
        cells = [c.strip() for r in rows for c in r]
        cells = [c for c in cells if c not in NA_TOKENS]
        for dec in decimals:
            if d is Delimiter.COMMA and dec is DecimalSeparator.COMMA:
                continue
            pattern = number_pattern(dec)
            numeric = sum(pattern.fullmatch(c) is not None for c in cells) / len(cells) if cells else 0.0
            score = (len(counts) <= 1, numeric, width > 1)
            if best is None or score > best[0]:
                best = (score, d, dec)
    if best is None:  # only when delimiter and decimal are both an explicit comma, which no file can use
        return delimiter, decimal
    return best[1], best[2]


# --- time columns ---------------------------------------------------------------------------------------

_HMS = re.compile(r"(\d+):([0-5]?\d):([0-5]?\d)(?:[.,](\d+))?")
_DAY = 86400
_HALF_DAY = _DAY // 2


def parse_hms(texts: Sequence[str]) -> tuple[np.ndarray, list[int], int]:
    """Parse clock times HH:MM:SS(.fff) as seconds since midnight.

    Returns the values, the indices of cells that are not clock times and the number of midnight rollovers:
    when the clock drops by more than 12 hours from one value to the next it passed midnight, and 24 hours
    are added from there on. Missing-value tokens give NaN. Each value is converted from its digits in one
    step, so it is the correctly rounded float of the exact time.
    """
    whole: list[int | None] = [None] * len(texts)
    fractions = [""] * len(texts)
    bad: list[int] = []
    for i, raw in enumerate(texts):
        text = raw.strip()
        if text in NA_TOKENS:
            continue
        match = _HMS.fullmatch(text)
        if match is None:
            bad.append(i)
            continue
        hours, minutes, seconds, fraction = match.groups()
        whole[i] = int(hours) * 3600 + int(minutes) * 60 + int(seconds)
        fractions[i] = fraction or ""
    values = np.full(len(texts), np.nan, dtype=np.float64)
    days = rollovers = 0
    previous: int | None = None
    for i, seconds in enumerate(whole):
        if seconds is None:
            continue
        if previous is not None and seconds < previous - _HALF_DAY:
            days += 1
            rollovers += 1
        previous = seconds
        total = seconds + days * _DAY
        values[i] = float(f"{total}.{fractions[i]}") if fractions[i] else float(total)
    return values, bad, rollovers


def parse_datetimes(texts: Sequence[str], fmt: str | None) -> tuple[np.ndarray, list[int], datetime | None]:
    """Parse dates and times as seconds since midnight of the first valid value's date.

    `fmt` is a strftime-style format; None means ISO 8601. Returns the values, the indices of cells that do
    not match and the time origin (that midnight; None if no value is valid). Values with different UTC
    offsets are converted to UTC first. Seconds are exact to the nanosecond within 104 days of the origin.
    """
    stripped = [t.strip() for t in texts]
    missing = np.array([t in NA_TOKENS for t in stripped], dtype=bool)
    series = pd.Series([None if m else t for t, m in zip(stripped, missing, strict=True)], dtype=object)
    try:
        parsed = pd.Series(pd.to_datetime(series, format=fmt or "ISO8601", errors="coerce"))
    except ValueError:  # mixed UTC offsets
        parsed = pd.Series(pd.to_datetime(series, format=fmt or "ISO8601", errors="coerce", utc=True))
    not_parsed = parsed.isna().to_numpy()
    bad = np.flatnonzero(not_parsed & ~missing).tolist()
    valid = parsed.dropna()
    if valid.empty:
        return np.full(len(texts), np.nan, dtype=np.float64), bad, None
    origin = valid.iloc[0].normalize()
    delta = (parsed - origin).to_numpy().astype("timedelta64[ns]")
    nanoseconds = delta.astype(np.int64)
    values = np.where(np.isnat(delta), np.nan, nanoseconds / 1e9)
    return values, bad, origin.to_pydatetime()


# --- parsing --------------------------------------------------------------------------------------------


@dataclass
class _Table:
    """A file parsed as far as the options allow; shared by preview and load."""

    options: CsvOptions
    """Options with delimiter, decimal and encoding resolved."""
    lines: list[str]
    n_rows: int
    names: list[str] = field(default_factory=list)
    values: dict[str, np.ndarray] = field(default_factory=dict)
    """float64 per column; NaN where a value is missing or not a number."""
    texts: dict[str, list[str]] = field(default_factory=dict)
    """Original text of columns that are not fully numeric."""
    kinds: dict[str, ColumnKind] = field(default_factory=dict)
    units: dict[str, str] = field(default_factory=dict)
    bad: dict[str, tuple[tuple[BadValue, ...], int]] = field(default_factory=dict)
    """Column -> (sample bad values, number of bad values)."""
    time_column: str | None = None
    time_origin: datetime | None = None
    warnings: list[LoadWarning] = field(default_factory=list)
    last_line: int = 0
    """0-based index of the last line read as data (or of the last header line)."""


def _line_at(lines: list[str], row: int | None, what: str, path: Path) -> str | None:
    if row is None:
        return None
    if row >= len(lines):
        raise SourceFormatError(
            f"{path.name} has {len(lines)} line(s), so the {what} cannot be on line {row + 1}.",
            path,
            line=row + 1,
        )
    return lines[row]


class _Mode(StrEnum):
    INFER = "infer"
    FLOAT = "float"
    TEXT = "text"


def _read(data: str, options: CsvOptions, width: int, positions: list[int], mode: _Mode) -> pd.DataFrame:
    """Parse the given columns of the data rows (already checked to have `width` fields each)."""
    sep = r"\s+" if options.delimiter is Delimiter.WHITESPACE else options.delimiter.value
    common: dict[str, Any] = {
        "sep": sep,
        "header": None,
        "names": list(range(width)),
        "usecols": positions,
        "index_col": False,
        "skip_blank_lines": False,
        "engine": "c",
    }
    if mode is _Mode.TEXT:
        return pd.read_csv(io.StringIO(data), dtype=str, na_filter=False, **common)
    return pd.read_csv(
        io.StringIO(data),
        decimal=options.decimal.value,
        keep_default_na=False,
        na_values=sorted(NA_TOKENS),
        dtype=np.float64 if mode is _Mode.FLOAT else None,
        **common,
    )


def _parse(path: Path, options: CsvOptions, max_rows: int | None) -> _Table:
    first = options.first_data_line
    max_lines = None if max_rows is None else first + max_rows + PREVIEW_MARGIN
    content = read_bytes(path, max_lines)
    text, encoding = decode(content, options.encoding, path)
    lines = split_lines(text)
    if not lines:
        raise SourceFormatError(f"{path.name} is empty.", path)
    header = _line_at(lines, options.header_row, "column names row", path)
    units_line = _line_at(lines, options.units_row, "units row", path)

    rows = [(i + 1, lines[i]) for i in range(first, len(lines)) if lines[i].strip()]
    if max_rows is not None:
        rows = rows[:max_rows]
    delimiter, decimal = detect_format(
        header, [t for _, t in rows[:DETECTION_ROWS]], options.delimiter, options.decimal
    )
    options = replace(options, delimiter=delimiter, decimal=decimal, encoding=encoding)
    header_rows = [r for r in (options.header_row, options.units_row) if r is not None]
    table = _Table(
        options,
        lines,
        n_rows=len(rows),
        last_line=rows[-1][0] - 1 if rows else max(header_rows, default=-1),
    )

    header_fields = [f.strip() for f in split_fields(header, delimiter)] if header is not None else None
    if header_fields is not None and options.header_row is not None:
        width, reference = len(header_fields), f"the column names row (line {options.header_row + 1})"
    elif rows:
        width, reference = len(split_fields(rows[0][1], delimiter)), f"line {rows[0][0]}"
    else:
        width, reference = 0, ""
    for line_no, line in rows:
        count = len(split_fields(line, delimiter))
        if count != width:
            raise SourceFormatError(
                f"{path.name}: line {line_no} has {count} field(s), but {reference} has {width}. "
                "Check the delimiter, the column names row and the rows to skip.",
                path,
                line=line_no,
            )
    units = _units(units_line, delimiter, width, options, path)

    names = [
        name or DEFAULT_COLUMN_NAME.format(i + 1)
        for i, name in enumerate(header_fields if header_fields is not None else [""] * width)
    ]
    unnamed = {i for i, name in enumerate(header_fields or []) if not name}
    time_position = names.index(options.time_column) if options.time_column in names else None
    time_as_text = time_position is not None and options.time_format is not TimeFormat.SECONDS

    data = "\n".join(t for _, t in rows)
    line_numbers = [n for n, _ in rows]
    columns, texts = _read_columns(data, options, width, time_position if time_as_text else None, path)

    for i, name in enumerate(names):
        if i in unnamed and _is_empty(columns.get(i), texts.get(i)):
            table.warnings.append(
                LoadWarning(
                    WarningCode.UNNAMED_COLUMN,
                    f"Column {i + 1} has no name and no values; it is left out.",
                )
            )
            continue
        if i in unnamed:
            table.warnings.append(
                LoadWarning(
                    WarningCode.UNNAMED_COLUMN,
                    f"Column {i + 1} has no name; it is named {name!r}.",
                    name,
                )
            )
        table.names.append(name)
        table.units[name] = units[i]
        if i == time_position:
            _time_column(table, name, columns.get(i), texts.get(i), line_numbers)
        elif i in columns:
            table.values[name] = columns[i]
        else:
            values, bad = parse_numbers(texts[i], decimal)
            table.values[name] = values
            if bad:
                table.texts[name] = texts[i]
                table.bad[name] = (samples_of(bad, texts[i], line_numbers), len(bad))
        table.kinds.setdefault(name, _kind(table, name))

    duplicates = sorted(name for name, n in Counter(table.names).items() if n > 1)
    if duplicates:
        raise SourceFormatError(
            f"{path.name}: column names must be unique; repeated: {', '.join(map(repr, duplicates))}.",
            path,
            column=duplicates[0],
            line=None if options.header_row is None else options.header_row + 1,
        )
    if options.time_column is not None and time_position is None:
        table.warnings.append(
            LoadWarning(
                WarningCode.TIME_COLUMN_MISSING,
                f"There is no column named {options.time_column!r} to use as time.",
                options.time_column,
            )
        )
    return table


def _units(line: str | None, delimiter: Delimiter, width: int, options: CsvOptions, path: Path) -> list[str]:
    if line is None:
        return [""] * width
    fields = [f.strip() for f in split_fields(line, delimiter)]
    if len(fields) > width and any(fields[width:]):
        assert options.units_row is not None
        raise SourceFormatError(
            f"{path.name}: the units row (line {options.units_row + 1}) has {len(fields)} fields, "
            f"but there are {width} columns.",
            path,
            line=options.units_row + 1,
        )
    return (fields + [""] * width)[:width]


def _read_columns(
    data: str, options: CsvOptions, width: int, text_position: int | None, path: Path
) -> tuple[dict[int, np.ndarray], dict[int, list[str]]]:
    """Return float64 values of fully numeric columns and the text of every other column.

    pandas infers each column's type first: float64 means every value is a number. Integer columns are
    parsed again as float64 so that "-0" keeps its sign. Forcing float64 from the start is not safe:
    pandas would read "True" as 1.0.
    """
    if not data or width == 0:
        return {i: np.empty(0, dtype=np.float64) for i in range(width) if i != text_position}, (
            {text_position: []} if text_position is not None else {}
        )
    numeric = [i for i in range(width) if i != text_position]
    columns: dict[int, np.ndarray] = {}
    text_positions = [] if text_position is None else [text_position]
    try:
        inferred = _read(data, options, width, numeric, _Mode.INFER) if numeric else pd.DataFrame()
        integers: list[int] = []
        for i in numeric:
            dtype = inferred[i].dtype
            if dtype == np.float64:
                columns[i] = inferred[i].to_numpy()
            elif pd.api.types.is_integer_dtype(dtype):
                integers.append(i)
            else:
                text_positions.append(i)
        if integers:
            floats = _read(data, options, width, integers, _Mode.FLOAT)
            columns.update({i: floats[i].to_numpy() for i in integers})
        texts: dict[int, list[str]] = {}
        if text_positions:
            text_frame = _read(data, options, width, sorted(text_positions), _Mode.TEXT)
            texts = {i: text_frame[i].tolist() for i in text_positions}
    except (pd.errors.ParserError, ValueError) as exc:
        raise SourceFormatError(f"{path.name} could not be parsed: {exc}", path) from exc
    return columns, texts


def _is_empty(values: np.ndarray | None, texts: list[str] | None) -> bool:
    if values is not None:
        return bool(np.isnan(values).all())
    return all(t.strip() in NA_TOKENS for t in texts or [])


def _kind(table: _Table, name: str) -> ColumnKind:
    if name in table.bad:
        return ColumnKind.NON_NUMERIC
    values = table.values[name]
    if len(values) and np.isnan(values).all():
        return ColumnKind.EMPTY
    return ColumnKind.NUMERIC


def _time_column(
    table: _Table, name: str, values: np.ndarray | None, texts: list[str] | None, line_numbers: list[int]
) -> None:
    options = table.options
    table.time_column = name
    table.kinds[name] = ColumnKind.TIME
    if values is not None:  # seconds, already numeric
        table.values[name] = values
        table.units[name] = table.units[name] or "s"
        return
    assert texts is not None
    if options.time_format is TimeFormat.HMS:
        values, bad, rollovers = parse_hms(texts)
        if rollovers:
            table.warnings.append(
                LoadWarning(
                    WarningCode.MIDNIGHT_ROLLOVER,
                    f"The clock in {name!r} passes midnight {rollovers} time(s); 24 h were added each time.",
                    name,
                    count=rollovers,
                )
            )
    elif options.time_format is TimeFormat.DATETIME:
        values, bad, table.time_origin = parse_datetimes(texts, options.datetime_format)
    else:  # seconds, but some values are not numbers
        values, bad = parse_numbers(texts, options.decimal)
    table.values[name] = values
    # Clock times and dates are now seconds, whatever the units row said.
    table.units[name] = table.units[name] or "s" if options.time_format is TimeFormat.SECONDS else "s"
    if bad:
        table.bad[name] = (samples_of(bad, texts, line_numbers), len(bad))


# --- preview and load -----------------------------------------------------------------------------------

_POLICY_NOTE = {
    NonNumericPolicy.ERROR: "Loading will fail unless they are loaded as NaN or the column is left out.",
    NonNumericPolicy.NAN: "They will be loaded as NaN.",
    NonNumericPolicy.DROP: "The column will be left out.",
}


def _single(paths: PathArg | Sequence[PathArg]) -> Path:
    found = as_paths(paths)
    if len(found) != 1:
        raise LoaderOptionsError(
            f"The CSV loader reads one file at a time, got {len(found)}; combine files with merge."
        )
    return found[0]


def preview_csv(
    path: PathArg, options: CsvOptions | None = None, n_rows: int = 50
) -> PreviewResult[CsvOptions]:
    """Parse the first `n_rows` data rows of a delimited text file and report what was found."""
    source = _single(path)
    table = _parse(source, options or CsvOptions(), check_n_rows(n_rows))
    found = list(table.warnings)
    for name, (samples, count) in table.bad.items():
        examples = ", ".join(f"line {line}: {text!r}" for line, text in samples)
        if name == table.time_column:
            what = f"not valid {table.options.time_format.value} time values"
            note = "Loading will fail."
        else:
            what, note = "not numbers", _POLICY_NOTE[table.options.non_numeric]
        found.append(
            LoadWarning(
                WarningCode.NON_NUMERIC,
                f"Column {name!r} has {count} value(s) that are {what} in the first {table.n_rows} rows, "
                f"e.g. {examples}. {note}",
                name,
                samples,
                count,
            )
        )
    for name, kind in table.kinds.items():
        if kind is ColumnKind.EMPTY:
            found.append(
                LoadWarning(
                    WarningCode.EMPTY_COLUMN, f"Column {name!r} has no values in the first rows.", name
                )
            )
    estimate = None
    if table.time_column is not None:
        estimate, time_warnings = check_time(table.values[table.time_column], table.time_column)
        found += time_warnings
    found += resolve_sample_rate(estimate, table.options.sample_rate_hz, table.time_column)[1]

    head = pd.DataFrame(
        {name: table.texts.get(name, table.values[name]) for name in table.names},
        index=pd.RangeIndex(table.n_rows),
    )
    return PreviewResult(
        options=table.options,
        lines=tuple(table.lines[: table.last_line + 1]),
        head=head,
        columns=dict(table.kinds),
        units=dict(table.units),
        sample_rate=estimate,
        warnings=tuple(found),
    )


def load_csv(path: PathArg, options: CsvOptions | None = None) -> Project:
    """Read a delimited text file into a new project.

    Raises `SourceFormatError` for files that do not fit the options, `NonNumericDataError` for values that
    are not numbers (unless `options.non_numeric` allows them; time values never), `TimeBaseError` without
    a time column and a sample rate, and `GradFileError` if the file cannot be read.
    """
    source = _single(path)
    options = options or CsvOptions()
    table = _parse(source, options, None)
    if options.time_column is not None and table.time_column is None:
        raise SourceFormatError(
            f"{source.name} has no column named {options.time_column!r} to use as time.",
            source,
            column=options.time_column,
        )
    if table.time_column in table.bad:
        samples, count = table.bad[table.time_column]
        raise NonNumericDataError(source, {table.time_column: samples}, {table.time_column: count})
    bad = table.bad
    if bad and options.non_numeric is NonNumericPolicy.ERROR:
        raise NonNumericDataError(
            source, {n: s for n, (s, _) in bad.items()}, {n: c for n, (_, c) in bad.items()}
        )
    names = [n for n in table.names if not (n in bad and options.non_numeric is NonNumericPolicy.DROP)]

    estimate = None
    if table.time_column is not None:
        estimate, _ = check_time(table.values[table.time_column], table.time_column)
    sample_rate, _ = resolve_sample_rate(estimate, options.sample_rate_hz, table.time_column)
    if sample_rate is None and table.time_column is None:
        raise TimeBaseError(f"{source.name} has no time column; enter the sample rate to load it.")
    return build_project(
        {name: table.values[name] for name in names},
        title=source.stem,
        sources=[source],
        sample_rate_hz=sample_rate,
        time_column=table.time_column,
        time_origin=table.time_origin,
        clock_time=table.time_column is not None and options.time_format is not TimeFormat.SECONDS,
        units={name: table.units[name] for name in names},
    )


class CsvLoader:
    """`Loader` for delimited text files. Takes exactly one path."""

    def preview(
        self, paths: PathArg | Sequence[PathArg], options: CsvOptions, n_rows: int = 50
    ) -> PreviewResult[CsvOptions]:
        return preview_csv(_single(paths), options, n_rows)

    def load(self, paths: PathArg | Sequence[PathArg], options: CsvOptions) -> Project:
        return load_csv(_single(paths), options)
