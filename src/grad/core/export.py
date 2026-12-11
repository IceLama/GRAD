"""Write working data to CSV for other tools.

The file reads back through `grad.core.loaders.csv.load_csv` with default options and gives the same float64
values: UTF-8 with a byte order mark, `;` (or `,` or a tab) between fields, `.` (or `,`) as the decimal
separator, one header row of parameter names (quoted only where a name needs it), optionally a row of units
(read back with the units row set), the shortest text that reads back as the same number, NaN as an empty
field and infinities as `inf` / `-inf`. An optional half-open time range `t1 <= t < t2` limits the rows.

Time is the first column: the project's time column, or a column named `TIME_NAME` built from the time axis
when the project has none. Writing is atomic: a temporary file next to the target is moved over it, so a
failed export never damages an existing file.
"""

import contextlib
import csv
import os
import secrets
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

import pandas as pd

from grad.core.analysis import TimeRange, check_time_range, describe_range, range_mask
from grad.core.errors import ExportError, GradFileError
from grad.core.pipeline import WorkingData

#: Name of the time column written for a project that has no time column.
TIME_NAME = "Time"
#: Unit written for the time column in the units row when the project gives none.
TIME_UNIT = "s"
DELIMITER = ";"
DELIMITERS = (";", ",", "\t")
DECIMAL = "."
DECIMALS = (".", ",")
ENCODING = "utf-8-sig"


def export_csv(
    working: WorkingData,
    path: str | os.PathLike[str],
    *,
    time_column: str | None,
    parameters: Sequence[str] | None = None,
    delimiter: str = DELIMITER,
    decimal: str = DECIMAL,
    t_range: TimeRange | None = None,
    units: Mapping[str, str] | None = None,
) -> None:
    """Write `working` to the CSV file `path`.

    `time_column` is the project's time column (it is in `working.df` and holds the time axis); None means
    the project has none, and a column named `TIME_NAME` (or `Time (2)`, `Time (3)`... if a parameter already
    has that name) is written from `working.time`. `parameters` follow time in the order given; None means
    every parameter of `working.df`. Naming the time column among them does not write it twice.
    `delimiter` is one of `DELIMITERS` and `decimal` one of `DECIMALS`, not both a comma. `t_range` keeps the
    rows with `t1 <= time < t2`. With `units` (parameter -> unit; missing ones are blank, time defaults to
    `TIME_UNIT`) a second header row holds the units.

    Raises `ExportError` for an unknown or repeated parameter, an empty `parameters`, a name with a line
    break, an unknown delimiter or decimal separator, or a range without samples, and `GradFileError` if the
    file cannot be written; an existing file at `path` is then left as it was.
    """
    if delimiter not in DELIMITERS:
        raise ExportError(
            f"Unknown delimiter {delimiter!r}; expected one of {', '.join(map(repr, DELIMITERS))}."
        )
    if decimal not in DECIMALS:
        raise ExportError(
            f"Unknown decimal separator {decimal!r}; expected one of {', '.join(map(repr, DECIMALS))}."
        )
    if delimiter == decimal:
        raise ExportError("The delimiter and the decimal separator cannot both be a comma.")
    checked_range = check_time_range(t_range, ExportError)
    df = working.df
    if time_column is not None and time_column not in df.columns:
        raise ExportError(f"The time column {time_column!r} is not in the working data.")
    names = _chosen(df, parameters, time_column)

    if time_column is None:
        time_name = _unique(TIME_NAME, set(df.columns))
        table = pd.concat(
            [pd.DataFrame({time_name: working.time}, index=df.index), df.reindex(columns=names)], axis=1
        )
    else:
        table = df.reindex(columns=[time_column, *names])

    bad = [name for name in table.columns if "\n" in name or "\r" in name]
    if bad:
        raise ExportError(
            f"Parameter names with line breaks cannot be written to CSV: {', '.join(map(repr, bad))}."
        )
    if checked_range is not None:
        rows = range_mask(working.time, checked_range)
        if not rows.any():
            raise ExportError(f"There are no samples in {describe_range(checked_range)} to export.")
        table = table.loc[rows].reset_index(drop=True)
    unit_row = None
    if units is not None:
        time_name = table.columns[0]
        unit_row = [units.get(name, "") for name in table.columns]
        if not unit_row[0] and (time_column is None or time_name == time_column):
            unit_row[0] = TIME_UNIT
        bad_units = [unit for unit in unit_row if "\n" in unit or "\r" in unit]
        if bad_units:
            raise ExportError(
                f"Units with line breaks cannot be written to CSV: {', '.join(map(repr, bad_units))}."
            )
    _write(table, Path(path), delimiter, decimal, unit_row)


def _chosen(df: pd.DataFrame, parameters: Sequence[str] | None, time_column: str | None) -> list[str]:
    """The parameters to write after time, in order, without the time column."""
    if parameters is None:
        return [name for name in df.columns if name != time_column]
    if isinstance(parameters, str):
        raise ExportError("Parameters to export must be a list of names, not a single string.")
    chosen = list(parameters)
    if not chosen:
        raise ExportError("No parameters chosen for export.")
    repeated = sorted(name for name, count in Counter(chosen).items() if count > 1)
    if repeated:
        raise ExportError(f"Parameters chosen more than once: {', '.join(map(repr, repeated))}.")
    unknown = [name for name in chosen if name not in df.columns]
    if unknown:
        raise ExportError(
            f"Not in the working data, so they cannot be exported: {', '.join(map(repr, unknown))}. "
            "A derived parameter whose formula has an error has no values."
        )
    return [name for name in chosen if name != time_column]


def _unique(base: str, taken: set[str]) -> str:
    name, number = base, 1
    while name in taken:
        number += 1
        name = f"{base} ({number})"
    return name


def _write(
    table: pd.DataFrame, target: Path, delimiter: str, decimal: str, unit_row: Sequence[str] | None
) -> None:
    temp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(temp, "x", encoding=ENCODING, newline="") as file:
            header = list(map(str, table.columns))
            writer = csv.writer(file, delimiter=delimiter, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            writer.writerow(header)
            if unit_row is not None:
                writer.writerow(unit_row)
            # float_format=None writes each float64 with its shortest round-trip repr: no rounding.
            table.to_csv(
                file,
                sep=delimiter,
                decimal=decimal,
                header=False,
                index=False,
                na_rep="",
                lineterminator="\n",
                quoting=csv.QUOTE_MINIMAL,
            )
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, target)
    except BaseException as exc:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        if isinstance(exc, OSError):
            reason = exc.strerror or str(exc) or type(exc).__name__
            raise GradFileError(f"Could not export data to {target}: {reason}", target) from exc
        raise
