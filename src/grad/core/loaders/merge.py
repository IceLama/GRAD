"""Combine loaded projects: one after another (`concat_sequential`) or side by side (`join_parallel`).

Merging builds a new project from the inputs' raw data and never changes the inputs. It is meant for freshly
loaded projects: inputs with formulas, journal operations or calibrations are refused, because renaming or
reshaping their columns would silently break them.

Time columns measured from different dates (`ProjectMeta.time_origin`) are put on the first input's scale
before they are compared or combined; inputs where only some have a date cannot be combined by time, and
neither can inputs where some hold clock time (`ProjectMeta.clock_time`) and others plain seconds.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from grad.core.errors import LengthMismatchError, MergeError
from grad.core.loaders.base import LoadWarning, WarningCode, estimate_sample_rate
from grad.core.project import ParameterMeta, Project, ProjectMeta

#: Sample rates of the inputs must agree within this relative tolerance.
SAMPLE_RATE_RTOL = 1e-6
#: A step at a join may differ from the median step by the inputs' jitter plus this fraction of the step
#: before it counts as a discontinuity.
STEP_RTOL = 1e-6


class DiscontinuityKind(StrEnum):
    GAP = "gap"
    """The step across the join is longer than the sample period: samples missing or a pause."""
    SHORT_STEP = "short_step"
    """The step across the join is positive but shorter than the sample period."""
    OVERLAP = "overlap"
    """The next part starts at or before the end of the previous one."""


@dataclass(frozen=True, slots=True)
class Discontinuity:
    """A join in `concat_sequential` where time does not continue at the sample rate."""

    row: int
    """0-based row of the merged data where the next part starts."""
    source: str
    """Label of the part that starts there (its file name, title or position)."""
    before: float
    """Last time value of the previous part, seconds."""
    after: float
    """First time value of this part, seconds."""
    expected_step: float
    kind: DiscontinuityKind

    @property
    def step(self) -> float:
        return self.after - self.before


@dataclass(frozen=True, eq=False)
class MergeResult:
    project: Project
    discontinuities: tuple[Discontinuity, ...]
    warnings: tuple[LoadWarning, ...]


# --- shared checks --------------------------------------------------------------------------------------


def _check_inputs(projects: Sequence[Project]) -> list[Project]:
    inputs = list(projects)
    if not inputs:
        raise MergeError("Nothing to merge: no projects given.")
    for i, project in enumerate(inputs):
        if not isinstance(project, Project):
            raise MergeError(f"Input {i + 1} is not a project, got {type(project).__name__}.")
        if project.formulas or project.journal or project.calibrations:
            raise MergeError(
                f"{_labels(inputs)[i]} has formulas, operations or calibrations; "
                "merge freshly loaded data only."
            )
    return inputs


def _labels(projects: Sequence[Project]) -> list[str]:
    """A short distinct label per input: its source file's stem, else its title, else its position."""
    labels = []
    for i, project in enumerate(projects):
        files = project.meta.source_files
        labels.append(Path(files[0]).stem if len(files) == 1 else project.meta.title or f"input {i + 1}")
    counts = Counter(labels)
    return [f"{label} #{i + 1}" if counts[label] > 1 else label for i, label in enumerate(labels)]


def _common_rate(projects: Sequence[Project], labels: Sequence[str]) -> float | None:
    rates = [(label, p.meta.sample_rate_hz) for label, p in zip(labels, projects, strict=True)]
    known = [(label, rate) for label, rate in rates if rate is not None]
    if not known:
        return None
    reference = known[0][1]
    if any(abs(rate - reference) > SAMPLE_RATE_RTOL * reference for _, rate in known):
        listed = ", ".join(f"{label}: {rate:.9g} Hz" for label, rate in known)
        raise MergeError(f"The sample rates differ ({listed}); only recordings at one rate can be merged.")
    return reference


def _offset(meta: ProjectMeta, origin: datetime | None, label: str) -> float:
    """Seconds to add to a time column measured from `meta.time_origin` to measure it from `origin`."""
    if meta.time_origin == origin:
        return 0.0
    if meta.time_origin is None or origin is None:
        has = "does not" if meta.time_origin is None else "does"
        raise MergeError(
            f"Only some inputs have a calendar date for their time ({label} {has}), "
            "so their time cannot be put on one scale."
        )
    try:
        return (meta.time_origin - origin).total_seconds()
    except TypeError:
        raise MergeError(
            f"The time of {label} has a time zone and the first input's has not (or the other way round)."
        ) from None


def _check_clock_time(projects: Sequence[Project], labels: Sequence[str]) -> None:
    """Refuse to combine the times of inputs where some hold clock time and others plain seconds."""
    pairs = zip(labels, projects, strict=True)
    timed = [(label, p.meta.clock_time) for label, p in pairs if p.meta.time_column is not None]
    if len({clock for _, clock in timed}) > 1:
        clock = next(label for label, is_clock in timed if is_clock)
        seconds = next(label for label, is_clock in timed if not is_clock)
        raise MergeError(
            f"The time of {clock} is clock time and the time of {seconds} is seconds, "
            "so their time cannot be put on one scale."
        )


def _time_of(project: Project, origin: datetime | None, label: str) -> np.ndarray:
    assert project.meta.time_column is not None
    time = project.raw[project.meta.time_column].to_numpy()
    offset = _offset(project.meta, origin, label)
    return time + offset if offset else time


def _units_warnings(
    projects: Sequence[Project], labels: Sequence[str], columns: Sequence[str]
) -> list[LoadWarning]:
    found = []
    for name in columns:
        units = {label: p.parameters[name].unit for label, p in zip(labels, projects, strict=True)}
        if len(set(units.values())) > 1:
            listed = ", ".join(f"{label}: {unit!r}" for label, unit in units.items())
            found.append(
                LoadWarning(
                    WarningCode.UNITS_DIFFER,
                    f"Column {name!r} has different units ({listed}); the first is kept.",
                    name,
                )
            )
    return found


def _project(
    data: dict[str, np.ndarray],
    parameters: dict[str, ParameterMeta],
    first: Project,
    projects: Sequence[Project],
    *,
    sample_rate_hz: float | None,
    time_column: str | None,
    time_origin: datetime | None,
    clock_time: bool,
) -> Project:
    raw = pd.DataFrame(data) if data else pd.DataFrame(index=pd.RangeIndex(0))
    sources: list[str] = []
    for project in projects:
        sources += [f for f in project.meta.source_files if f not in sources]
    meta = ProjectMeta(
        title=first.meta.title,
        sample_rate_hz=sample_rate_hz,
        time_column=time_column,
        time_origin=time_origin if time_column is not None else None,
        clock_time=clock_time and time_column is not None,
        source_files=tuple(sources),
    )
    return Project(raw, meta, parameters)


def _rate_from_time(time: np.ndarray | None, fallback: float | None) -> float | None:
    estimate = estimate_sample_rate(time) if time is not None else None
    return estimate.sample_rate_hz if estimate is not None else fallback


# --- one after another ----------------------------------------------------------------------------------


def concat_sequential(projects: Sequence[Project]) -> MergeResult:
    """Append projects one after another, e.g. a recording split into several files.

    All inputs need the same columns (in any order; the first input's order is kept), the same time column
    (or none) and the same sample rate. Where time does not continue at the sample rate across a join, the
    join is reported as a `Discontinuity`; time values are never rewritten, apart from putting time measured
    from different dates on the first input's scale. Raises `MergeError` if the inputs do not fit together.
    """
    inputs = _check_inputs(projects)
    labels = _labels(inputs)
    first = inputs[0]
    columns = list(first.raw_columns)
    time_column = first.meta.time_column
    for label, project in zip(labels[1:], inputs[1:], strict=True):
        missing = [c for c in columns if c not in project.raw_columns]
        extra = [c for c in project.raw_columns if c not in columns]
        if missing or extra:
            parts = []
            if missing:
                parts.append(f"lacks {', '.join(map(repr, missing))}")
            if extra:
                parts.append(f"has extra {', '.join(map(repr, extra))}")
            raise MergeError(
                f"{label} {' and '.join(parts)}; projects appended one after another need the same columns."
            )
        if project.meta.time_column != time_column:
            raise MergeError(
                f"{label} {_time_role(project.meta.time_column)} but {labels[0]} {_time_role(time_column)}; "
                "projects appended one after another need the same time column."
            )
    if time_column is not None:
        _check_clock_time(inputs, labels)
    rate = _common_rate(inputs, labels)
    found = _units_warnings(inputs, labels, columns)

    frames = []
    for label, project in zip(labels, inputs, strict=True):
        frame = project.raw[columns]
        if time_column is not None:
            frame = frame.assign(**{time_column: _time_of(project, first.meta.time_origin, label)})
        frames.append(frame)
    merged = pd.concat(frames, ignore_index=True)
    data = {name: merged[name].to_numpy(dtype=np.float64) for name in columns}

    discontinuities: list[Discontinuity] = []
    if time_column is None:
        if len(inputs) > 1:
            found.append(
                LoadWarning(
                    WarningCode.TIME_NOT_CHECKED,
                    "There is no time column, so the joins cannot be checked for gaps or overlaps.",
                )
            )
    else:
        discontinuities = _discontinuities(
            [f[time_column].to_numpy() for f in frames], labels, found, data[time_column]
        )
        if discontinuities:
            found.append(
                LoadWarning(
                    WarningCode.TIME_DISCONTINUITY,
                    f"Time does not continue at the sample rate at {len(discontinuities)} join(s).",
                    time_column,
                    count=len(discontinuities),
                )
            )
    parameters = {name: first.parameters[name] for name in columns}
    rate = _rate_from_time(data[time_column], rate) if time_column is not None else rate
    project = _project(
        data,
        parameters,
        first,
        inputs,
        sample_rate_hz=rate,
        time_column=time_column,
        time_origin=first.meta.time_origin,
        clock_time=first.meta.clock_time,
    )
    return MergeResult(project, tuple(discontinuities), tuple(found))


def _time_role(column: str | None) -> str:
    return "has no time column" if column is None else f"uses {column!r} as time"


def _discontinuities(
    times: Sequence[np.ndarray], labels: Sequence[str], found: list[LoadWarning], merged: np.ndarray
) -> list[Discontinuity]:
    estimate = estimate_sample_rate(merged)
    if estimate is None:
        if len(times) > 1:
            found.append(
                LoadWarning(
                    WarningCode.TIME_NOT_CHECKED,
                    "Time has too few increasing values to check the joins for gaps or overlaps.",
                )
            )
        return []
    expected = estimate.median_step
    jitters = [e.jitter for e in map(estimate_sample_rate, times) if e is not None]
    tolerance = max([*jitters, STEP_RTOL * expected])
    result: list[Discontinuity] = []
    row = len(times[0])
    last: float | None = _last_finite(times[0])
    for label, time in zip(labels[1:], times[1:], strict=True):
        start = _first_finite(time)
        if last is not None and start is not None:
            step = start - last
            kind = None
            if step <= 0:
                kind = DiscontinuityKind.OVERLAP
            elif step - expected > tolerance:
                kind = DiscontinuityKind.GAP
            elif expected - step > tolerance:
                kind = DiscontinuityKind.SHORT_STEP
            if kind is not None:
                result.append(Discontinuity(row, label, last, start, expected, kind))
        row += len(time)
        end = _last_finite(time)
        last = end if end is not None else last
    return result


def _first_finite(time: np.ndarray) -> float | None:
    finite = time[np.isfinite(time)]
    return float(finite[0]) if finite.size else None


def _last_finite(time: np.ndarray) -> float | None:
    finite = time[np.isfinite(time)]
    return float(finite[-1]) if finite.size else None


# --- side by side ---------------------------------------------------------------------------------------


@dataclass
class _Column:
    label: str
    name: str
    values: np.ndarray
    meta: ParameterMeta
    keeps_name: bool = False
    """The merged time column of a join on time keeps its name; others give way."""


def join_parallel(
    projects: Sequence[Project],
    on: Literal["index", "time"] = "index",
    *,
    allow_length_mismatch: bool = False,
) -> MergeResult:
    """Put the columns of several projects side by side, e.g. recordings from different devices.

    `on="index"` pairs rows by position; with `allow_length_mismatch` the result is cut to the shortest input.
    `on="time"` pairs rows with equal time values and keeps one time column; every input needs a time column
    without missing or repeated values. With `allow_length_mismatch` only the times present in every input
    are kept, otherwise the time values must be identical.

    A column name used by more than one input gets the input's label as a suffix in every input, e.g.
    "Time (a)" and "Time (b)". Sample rates must match. Raises `LengthMismatchError` for inputs of
    different length and `MergeError` for anything else that does not fit.
    """
    inputs = _check_inputs(projects)
    if on not in ("index", "time"):
        raise MergeError(f"Unknown join {on!r}; join on 'index' or 'time'.")
    labels = _labels(inputs)
    rate = _common_rate(inputs, labels)
    origin = next((p.meta.time_origin for p in inputs if p.meta.time_column is not None), None)
    lengths = {label: p.n_rows for label, p in zip(labels, inputs, strict=True)}
    found: list[LoadWarning] = []

    if on == "time":
        _check_clock_time(inputs, labels)
        rows, merged_time = _align_on_time(inputs, labels, origin, allow_length_mismatch, found)
    else:
        if len(set(lengths.values())) > 1 and not allow_length_mismatch:
            raise LengthMismatchError(
                f"The projects have different lengths ({_listed(lengths)}); allow cutting them to the "
                "shortest to join them by row.",
                lengths,
            )
        shortest = min(lengths.values())
        rows = [np.arange(shortest) for _ in inputs]
        merged_time = None
        _report_cut(lengths, shortest, found)

    columns: list[_Column] = []
    time_index: int | None = None  # position in `columns` of the result's time column
    for label, project, take in zip(labels, inputs, rows, strict=True):
        own_time = project.meta.time_column
        for name in project.raw_columns:
            if name == own_time and on == "time":
                if time_index is None:
                    assert merged_time is not None
                    time_index = len(columns)
                    columns.append(
                        _Column(label, name, merged_time, project.parameters[name], keeps_name=True)
                    )
                continue
            if name == own_time:
                values = _time_of(project, origin, label)[take]
                time_index = len(columns) if time_index is None else time_index
            else:
                values = project.raw[name].to_numpy()[take]
            columns.append(_Column(label, name, values, project.parameters[name]))

    names = _final_names(columns)
    time_name = names[time_index] if time_index is not None else None
    data = {name: column.values for name, column in zip(names, columns, strict=True)}
    parameters = {name: replace(c.meta, name=name) for name, c in zip(names, columns, strict=True)}

    if on == "index":
        found += _time_columns_differ(inputs, labels, origin, rows)
    rate = _rate_from_time(data[time_name], rate) if time_name is not None else rate
    # The result's time column is the first input's that has one, as for the time origin.
    clock_time = next((p.meta.clock_time for p in inputs if p.meta.time_column is not None), False)
    project = _project(
        data,
        parameters,
        inputs[0],
        inputs,
        sample_rate_hz=rate,
        time_column=time_name,
        time_origin=origin,
        clock_time=clock_time,
    )
    return MergeResult(project, (), tuple(found))


def _listed(lengths: dict[str, int]) -> str:
    return ", ".join(f"{label}: {n}" for label, n in lengths.items())


def _report_cut(lengths: dict[str, int], kept: int, found: list[LoadWarning]) -> None:
    dropped = sum(n - kept for n in lengths.values())
    if dropped:
        found.append(
            LoadWarning(
                WarningCode.LENGTH_TRUNCATED,
                f"The projects have different lengths ({_listed(lengths)}); {kept} row(s) are kept.",
                count=dropped,
            )
        )


def _align_on_time(
    inputs: Sequence[Project],
    labels: Sequence[str],
    origin: datetime | None,
    allow_length_mismatch: bool,
    found: list[LoadWarning],
) -> tuple[list[np.ndarray], np.ndarray]:
    times = []
    for label, project in zip(labels, inputs, strict=True):
        if project.meta.time_column is None:
            raise MergeError(f"{label} has no time column, so it cannot be joined on time.")
        time = _time_of(project, origin, label)
        if not np.isfinite(time).all():
            raise MergeError(f"The time of {label} has missing values, so it cannot be joined on time.")
        if np.unique(time).size != time.size:
            raise MergeError(f"The time of {label} repeats values, so rows cannot be matched by time.")
        times.append(time)
    lengths = {label: len(t) for label, t in zip(labels, times, strict=True)}
    if all(np.array_equal(times[0], t) for t in times[1:]):
        return [np.arange(len(times[0])) for _ in times], times[0]
    if not allow_length_mismatch:
        if len(set(lengths.values())) > 1:
            raise LengthMismatchError(
                f"The projects have different lengths ({_listed(lengths)}); allow keeping only the times "
                "present in all of them to join them on time.",
                lengths,
            )
        for label, time in zip(labels[1:], times[1:], strict=True):
            if not np.array_equal(times[0], time):
                row = int(np.flatnonzero(times[0] != time)[0])
                raise MergeError(
                    f"The time of {label} differs from {labels[0]} from row {row + 1} on "
                    f"({float(time[row])!r} s instead of {float(times[0][row])!r} s); allow keeping only the "
                    "times present in all of them to join them on time."
                )
    common = times[0]
    for time in times[1:]:
        common = common[np.isin(common, time)]
    rows = [pd.Index(time).get_indexer(common) for time in times]
    _report_cut(lengths, len(common), found)
    return rows, common


def _final_names(columns: Sequence[_Column]) -> list[str]:
    counts = Counter(c.name for c in columns)
    names: list[str] = []
    for c in columns:
        name = c.name if c.keeps_name or counts[c.name] == 1 else f"{c.name} ({c.label})"
        candidate, k = name, 2
        while candidate in names:
            candidate, k = f"{name} [{k}]", k + 1
        names.append(candidate)
    return names


def _time_columns_differ(
    inputs: Sequence[Project], labels: Sequence[str], origin: datetime | None, rows: Sequence[np.ndarray]
) -> list[LoadWarning]:
    timed = [
        (label, _time_of(p, origin, label)[take])
        for label, p, take in zip(labels, inputs, rows, strict=True)
        if p.meta.time_column is not None
    ]
    if len(timed) < 2:
        return []
    reference_label, reference = timed[0]
    worst = 0.0
    for _, time in timed[1:]:
        if not np.array_equal(reference, time, equal_nan=True):
            difference = np.abs(time - reference)
            worst = max(worst, float(np.nanmax(difference)) if np.isfinite(difference).any() else np.inf)
    if worst == 0.0:
        return []
    return [
        LoadWarning(
            WarningCode.TIME_COLUMNS_DIFFER,
            f"Rows were paired by position, but the time columns differ by up to {worst:.6g} s; "
            "join on time to pair rows by their time instead.",
        )
    ]
