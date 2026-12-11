from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from grad.core.errors import LengthMismatchError, MergeError
from grad.core.loaders.base import Encoding, WarningCode, build_project
from grad.core.loaders.csv import CsvOptions, load_csv
from grad.core.loaders.merge import (
    Discontinuity,
    DiscontinuityKind,
    concat_sequential,
    join_parallel,
)
from grad.core.loaders.tnworks import TnworksOptions, load_tnworks
from grad.core.project import ParameterMeta, Project

if TYPE_CHECKING:
    from conftest import FlightDataFactory


def make(
    name: str,
    columns: dict[str, Any],
    *,
    time: str | None = "Time",
    fs: float | None = None,
    origin: datetime | None = None,
    clock: bool = False,
    units: dict[str, str] | None = None,
) -> Project:
    data = {k: np.asarray(v, dtype=np.float64) for k, v in columns.items()}
    if fs is None and time is not None:
        fs = float(1 / np.median(np.diff(data[time]))) if len(data[time]) > 1 else None
    return build_project(
        data,
        title=name,
        sources=[Path(f"{name}.csv")],
        sample_rate_hz=fs,
        time_column=time,
        time_origin=origin,
        clock_time=clock,
        units=units,
    )


def codes(warnings: tuple) -> list[WarningCode]:
    return [w.code for w in warnings]


# --- concat_sequential ----------------------------------------------------------------------------------


def test_concat_of_a_split_recording_restores_it(
    tmp_path: Path, flight_data_factory: "FlightDataFactory"
) -> None:
    flight = flight_data_factory(
        fs=32.0, duration=3.0, names={"bridge_1": "Мост 1.T", "load": "Нагрузка, кН"}
    )
    paths = []
    bounds = [0, 30, 61, len(flight.data)]
    for k in range(3):
        part = flight.data.iloc[bounds[k] : bounds[k + 1]]
        path = tmp_path / f"часть {k}.csv"
        lines = [";".join(part.columns)] + [";".join(repr(float(v)) for v in row) for row in part.to_numpy()]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        paths.append(path)
    parts = [load_csv(p, CsvOptions(time_column="Time")) for p in paths]

    result = concat_sequential(parts)
    assert result.discontinuities == ()
    assert result.warnings == ()
    raw = result.project.raw
    assert list(raw.columns) == list(flight.data.columns)
    for name in flight.data.columns:
        assert np.array_equal(raw[name].to_numpy(), flight.data[name].to_numpy()), name
    assert result.project.meta.sample_rate_hz == 32.0
    assert result.project.meta.time_column == "Time"
    assert result.project.meta.source_files == tuple(str(p) for p in paths)
    assert result.project.meta.title == "часть 0"


def test_concat_reports_a_gap() -> None:
    a = make("a", {"Time": [0.0, 0.5, 1.0], "x": [1, 2, 3]})
    b = make("b", {"Time": [3.0, 3.5], "x": [4, 5]})
    result = concat_sequential([a, b])
    assert result.discontinuities == (Discontinuity(3, "b", 1.0, 3.0, 0.5, DiscontinuityKind.GAP),)
    assert result.discontinuities[0].step == 2.0
    assert codes(result.warnings) == [WarningCode.TIME_DISCONTINUITY]
    # Time values are kept as they are.
    assert result.project.raw["Time"].tolist() == [0.0, 0.5, 1.0, 3.0, 3.5]


def test_concat_reports_overlap_and_short_step() -> None:
    a = make("a", {"Time": [0.0, 1.0, 2.0], "x": [1, 2, 3]})
    b = make("b", {"Time": [0.0, 1.0], "x": [4, 5]})
    c = make("c", {"Time": [1.5, 2.5], "x": [6, 7]})
    result = concat_sequential([a, b, c])
    kinds = [(d.row, d.source, d.kind) for d in result.discontinuities]
    assert kinds == [(3, "b", DiscontinuityKind.OVERLAP), (5, "c", DiscontinuityKind.SHORT_STEP)]


def test_concat_steps_within_jitter_are_not_discontinuities() -> None:
    a = make("a", {"Time": [0.0, 0.007, 0.015, 0.023], "x": [1, 2, 3, 4]}, fs=125.0)
    b = make("b", {"Time": [0.031, 0.039, 0.046], "x": [5, 6, 7]}, fs=125.0)
    assert concat_sequential([a, b]).discontinuities == ()


def test_concat_skips_missing_time_at_the_join() -> None:
    a = make("a", {"Time": [0.0, 1.0, np.nan], "x": [1, 2, 3]}, fs=1.0)
    b = make("b", {"Time": [np.nan, 3.0, 4.0], "x": [4, 5, 6]}, fs=1.0)
    (gap,) = concat_sequential([a, b]).discontinuities
    assert (gap.before, gap.after, gap.row) == (1.0, 3.0, 3)


def test_concat_reorders_columns_to_the_first_input() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2], "y": [3, 4]})
    b = make("b", {"y": [7, 8], "Time": [2.0, 3.0], "x": [5, 6]})
    raw = concat_sequential([a, b]).project.raw
    assert raw.to_dict("list") == {"Time": [0.0, 1.0, 2.0, 3.0], "x": [1, 2, 5, 6], "y": [3, 4, 7, 8]}


def test_concat_needs_the_same_columns() -> None:
    a = make("a", {"Time": [0.0], "x": [1], "y": [2]}, fs=1.0)
    b = make("b", {"Time": [1.0], "x": [1], "z": [2]}, fs=1.0)
    with pytest.raises(MergeError, match="b lacks 'y' and has extra 'z'"):
        concat_sequential([a, b])


def test_concat_needs_the_same_time_column_and_rate() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]})
    other_time = make("b", {"t": [2.0, 3.0], "Time": [1, 2], "x": [1, 2]}, time="t")
    with pytest.raises(MergeError, match="lacks|extra"):
        concat_sequential([a, other_time])
    renamed = make("b", {"Time": [2.0, 3.0], "x": [1, 2]}, time=None, fs=1.0)
    with pytest.raises(MergeError, match="b has no time column but a uses 'Time' as time"):
        concat_sequential([a, renamed])
    with pytest.raises(MergeError, match="sample rates differ \\(a: 1 Hz, b: 2 Hz\\)"):
        concat_sequential([a, make("b", {"Time": [2.0, 2.5], "x": [1, 2]})])


def test_concat_without_time_column_cannot_check_joins() -> None:
    a = make("a", {"x": [1, 2]}, time=None, fs=10.0)
    b = make("b", {"x": [3]}, time=None, fs=10.0)
    result = concat_sequential([a, b])
    assert codes(result.warnings) == [WarningCode.TIME_NOT_CHECKED]
    assert result.project.meta.sample_rate_hz == 10.0
    assert result.project.raw["x"].tolist() == [1.0, 2.0, 3.0]


def test_concat_reports_different_units() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]}, units={"x": "V"})
    b = make("b", {"Time": [2.0, 3.0], "x": [3, 4]}, units={"x": "mV"})
    result = concat_sequential([a, b])
    assert codes(result.warnings) == [WarningCode.UNITS_DIFFER]
    assert "a: 'V', b: 'mV'" in result.warnings[0].message
    assert result.project.parameters["x"].unit == "V"


def test_concat_puts_dated_time_on_the_first_scale(tmp_path: Path) -> None:
    day1 = tmp_path / "day1.csv"
    day1.write_text("ts;x\n2026-05-01 23:59:59.0;1\n2026-05-01 23:59:59.5;2\n", encoding="utf-8")
    day2 = tmp_path / "day2.csv"
    day2.write_text("ts;x\n2026-05-02 00:00:00.0;3\n2026-05-02 00:00:00.5;4\n", encoding="utf-8")
    options = CsvOptions(time_column="ts", time_format="datetime")  # type: ignore[arg-type]
    a, b = load_csv(day1, options), load_csv(day2, options)
    assert b.raw["ts"].tolist() == [0.0, 0.5]

    result = concat_sequential([a, b])
    assert result.discontinuities == ()
    assert result.project.raw["ts"].tolist() == [86399.0, 86399.5, 86400.0, 86400.5]
    assert result.project.meta.time_origin == datetime(2026, 5, 1)
    assert b.raw["ts"].tolist() == [0.0, 0.5]  # the input is not changed


def test_concat_refuses_mixing_dated_and_undated_time() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]}, origin=datetime(2026, 5, 1))
    b = make("b", {"Time": [2.0, 3.0], "x": [1, 2]})
    with pytest.raises(MergeError, match="calendar date for their time \\(b does not\\)"):
        concat_sequential([a, b])
    aware = make("c", {"Time": [2.0, 3.0], "x": [1, 2]}, origin=datetime(2026, 5, 1, tzinfo=UTC))
    with pytest.raises(MergeError, match="time zone"):
        concat_sequential([a, aware])


def test_concat_keeps_clock_time_and_refuses_mixing_it_with_seconds() -> None:
    a = make("a", {"Time": [43200.0, 43201.0], "x": [1, 2]}, clock=True)
    b = make("b", {"Time": [43202.0, 43203.0], "x": [3, 4]}, clock=True)
    assert concat_sequential([a, b]).project.meta.clock_time is True
    seconds = make("секунды", {"Time": [2.0, 3.0], "x": [1, 2]})
    with pytest.raises(MergeError, match="a is clock time and the time of секунды is seconds"):
        concat_sequential([a, seconds])
    # Without a time column there is no time to mix.
    plain = [make(n, {"x": [1, 2]}, time=None, fs=1.0) for n in "cd"]
    assert concat_sequential(plain).project.meta.clock_time is False


def test_concat_single_and_empty_inputs() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]})
    empty = make("e", {"Time": [], "x": []}, fs=1.0)
    result = concat_sequential([a, empty])
    assert result.project.raw.to_dict("list") == a.raw.to_dict("list")
    assert concat_sequential([a]).project.raw.equals(a.raw)
    with pytest.raises(MergeError, match="no projects"):
        concat_sequential([])


def test_merge_refuses_projects_with_formulas() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]})
    with_formula = Project(a.raw, a.meta, formulas={"y": "x * 2"})
    with pytest.raises(MergeError, match="formulas"):
        concat_sequential([a, with_formula])
    with pytest.raises(MergeError, match="formulas"):
        join_parallel([a, with_formula])


# --- join_parallel --------------------------------------------------------------------------------------


def two_files_with_time(tmp_path: Path) -> tuple[Project, Project]:
    a = tmp_path / "датчики A.csv"
    a.write_text("Time;Мост 1.T;p\ns;mV;kPa\n0;1;10\n0.5;2;20\n1;3;30\n", encoding="utf-8")
    b = tmp_path / "датчики B.csv"
    b.write_text("Time;Мост 2.T;p\ns;mV;bar\n0;4;0.1\n0.5;5;0.2\n1;6;0.3\n", encoding="utf-8")
    options = CsvOptions(units_row=1, time_column="Time")
    return load_csv(a, options), load_csv(b, options)


def test_join_on_index_two_files_that_both_have_time(tmp_path: Path) -> None:
    a, b = two_files_with_time(tmp_path)
    result = join_parallel([a, b])
    project = result.project
    assert project.raw_columns == (
        "Time (датчики A)",
        "Мост 1.T",
        "p (датчики A)",
        "Time (датчики B)",
        "Мост 2.T",
        "p (датчики B)",
    )
    assert project.meta.time_column == "Time (датчики A)"
    assert project.meta.sample_rate_hz == 2.0
    assert project.raw["p (датчики B)"].tolist() == [0.1, 0.2, 0.3]
    assert project.parameters["p (датчики A)"] == ParameterMeta("p (датчики A)", unit="kPa")
    assert project.parameters["p (датчики B)"].unit == "bar"
    assert result.warnings == ()
    assert result.discontinuities == ()
    assert project.meta.source_files == a.meta.source_files + b.meta.source_files


def test_join_on_time_two_files_that_both_have_time(tmp_path: Path) -> None:
    a, b = two_files_with_time(tmp_path)
    project = join_parallel([a, b], on="time").project
    assert project.raw_columns == ("Time", "Мост 1.T", "p (датчики A)", "Мост 2.T", "p (датчики B)")
    assert project.meta.time_column == "Time"
    assert project.raw["Time"].tolist() == [0.0, 0.5, 1.0]
    assert project.parameters["Time"].unit == "s"


def test_join_on_index_length_mismatch() -> None:
    a = make("a", {"x": [1, 2, 3]}, time=None, fs=4.0)
    b = make("b", {"y": [4, 5]}, time=None, fs=4.0)
    with pytest.raises(LengthMismatchError, match="a: 3, b: 2") as info:
        join_parallel([a, b])
    assert info.value.lengths == {"a": 3, "b": 2}

    result = join_parallel([a, b], allow_length_mismatch=True)
    assert result.project.raw.to_dict("list") == {"x": [1.0, 2.0], "y": [4.0, 5.0]}
    assert codes(result.warnings) == [WarningCode.LENGTH_TRUNCATED]
    assert result.warnings[0].count == 1
    assert result.project.meta.time_column is None
    assert result.project.meta.sample_rate_hz == 4.0


def test_join_on_index_warns_when_time_columns_differ() -> None:
    a = make("a", {"Time": [0.0, 1.0, 2.0], "x": [1, 2, 3]})
    b = make("b", {"Time": [0.25, 1.25, 2.25], "y": [4, 5, 6]})
    result = join_parallel([a, b])
    assert codes(result.warnings) == [WarningCode.TIME_COLUMNS_DIFFER]
    assert "up to 0.25 s" in result.warnings[0].message


def test_join_on_time_keeps_common_times_when_allowed() -> None:
    a = make("a", {"Time": [0.0, 1.0, 2.0, 3.0], "x": [1, 2, 3, 4]})
    b = make("b", {"Time": [1.0, 2.0, 3.0, 4.0, 5.0], "y": [5, 6, 7, 8, 9]})
    with pytest.raises(LengthMismatchError, match="a: 4, b: 5"):
        join_parallel([a, b], on="time")

    result = join_parallel([a, b], on="time", allow_length_mismatch=True)
    assert result.project.raw.to_dict("list") == {"Time": [1.0, 2.0, 3.0], "x": [2, 3, 4], "y": [5, 6, 7]}
    assert codes(result.warnings) == [WarningCode.LENGTH_TRUNCATED]
    assert result.warnings[0].count == 3


def test_join_on_time_with_equal_lengths_but_other_times() -> None:
    a = make("a", {"Time": [0.0, 1.0, 2.0], "x": [1, 2, 3]})
    b = make("b", {"Time": [0.0, 1.0, 2.5], "y": [4, 5, 6]}, fs=1.0)
    with pytest.raises(MergeError, match="differs from a from row 3 on \\(2.5 s instead of 2.0 s\\)"):
        join_parallel([a, b], on="time")
    joined = join_parallel([a, b], on="time", allow_length_mismatch=True).project
    assert joined.raw.to_dict("list") == {"Time": [0.0, 1.0], "x": [1, 2], "y": [4, 5]}


@pytest.mark.parametrize(
    ("b", "message"),
    [
        (make("b", {"y": [1, 2]}, time=None, fs=1.0), "b has no time column"),
        (make("b", {"Time": [0.0, np.nan], "y": [1, 2]}, fs=1.0), "missing values"),
        (make("b", {"Time": [0.0, 0.0], "y": [1, 2]}, fs=1.0), "repeats values"),
    ],
)
def test_join_on_time_needs_clean_time(b: Project, message: str) -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]})
    with pytest.raises(MergeError, match=message):
        join_parallel([a, b], on="time")


def test_join_on_time_puts_dated_time_on_one_scale() -> None:
    a = make("a", {"Time": [86399.0, 86400.0], "x": [1, 2]}, origin=datetime(2026, 5, 1))
    b = make("b", {"Time": [-1.0, 0.0], "y": [3, 4]}, origin=datetime(2026, 5, 2))
    project = join_parallel([a, b], on="time").project
    assert project.raw.to_dict("list") == {"Time": [86399.0, 86400.0], "x": [1, 2], "y": [3, 4]}
    assert project.meta.time_origin == datetime(2026, 5, 1)


def test_join_on_time_refuses_mixing_clock_time_and_seconds() -> None:
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]}, clock=True)
    b = make("b", {"Time": [0.0, 1.0], "y": [3, 4]})
    with pytest.raises(MergeError, match="clock time"):
        join_parallel([a, b], on="time")
    both = join_parallel([a, make("c", {"Time": [0.0, 1.0], "y": [3, 4]}, clock=True)], on="time")
    assert both.project.meta.clock_time is True


def test_join_on_index_takes_clock_time_from_the_kept_time_column() -> None:
    no_time = make("n", {"z": [5, 6]}, time=None, fs=1.0)
    clock = make("a", {"Time": [0.0, 1.0], "x": [1, 2]}, clock=True)
    seconds = make("b", {"Time": [0.0, 1.0], "y": [3, 4]})
    assert join_parallel([no_time, clock, seconds], on="index").project.meta.clock_time is True
    assert join_parallel([seconds, clock], on="index").project.meta.clock_time is False
    assert join_parallel([no_time, no_time], on="index").project.meta.clock_time is False


def test_join_many_inputs_with_repeated_labels_and_names() -> None:
    a = make("полёт", {"Мост 1.T": [1, 2]}, time=None, fs=1.0)
    b = make("полёт", {"Мост 1.T": [3, 4]}, time=None, fs=1.0)
    c = make("c", {"Мост 1.T": [5, 6], "Мост 1.T (полёт #1)": [7, 8]}, time=None, fs=1.0)
    project = join_parallel([a, b, c]).project
    assert project.raw_columns == (
        "Мост 1.T (полёт #1)",
        "Мост 1.T (полёт #2)",
        "Мост 1.T (c)",
        "Мост 1.T (полёт #1) [2]",
    )
    assert project.raw["Мост 1.T (полёт #1) [2]"].tolist() == [7.0, 8.0]


def test_join_parallel_of_tnworks_sets(tmp_path: Path) -> None:
    for folder, names in (("one", ("a", "b")), ("two", ("a", "c"))):
        (tmp_path / folder).mkdir()
        for name in names:
            (tmp_path / folder / f"{name}.txt").write_text("1\n2\n", encoding="utf-8")
    options = TnworksOptions(encoding=Encoding.UTF8, sample_rate_hz=100.0)
    one = load_tnworks([tmp_path / "one" / "a.txt", tmp_path / "one" / "b.txt"], options)
    two = load_tnworks([tmp_path / "two" / "a.txt", tmp_path / "two" / "c.txt"], options)
    project = join_parallel([one, two]).project
    assert project.raw_columns == ("a (one)", "b", "a (two)", "c")
    assert project.meta.sample_rate_hz == 100.0


def test_join_checks_rates_and_join_kind() -> None:
    a = make("a", {"x": [1]}, time=None, fs=100.0)
    b = make("b", {"y": [1]}, time=None, fs=128.0)
    with pytest.raises(MergeError, match="sample rates differ"):
        join_parallel([a, b])
    with pytest.raises(MergeError, match="Unknown join 'row'"):
        join_parallel([a], on="row")  # type: ignore[arg-type]
    with pytest.raises(MergeError, match="no projects"):
        join_parallel([])


def test_join_rates_within_tolerance_are_the_same() -> None:
    a = make("a", {"x": [1]}, time=None, fs=100.0)
    b = make("b", {"y": [1]}, time=None, fs=100.0 * (1 + 1e-9))
    assert join_parallel([a, b]).project.meta.sample_rate_hz == 100.0


def test_join_aware_origins_in_different_zones() -> None:
    utc3 = timezone(timedelta(hours=3))
    a = make("a", {"Time": [0.0, 1.0], "x": [1, 2]}, origin=datetime(2026, 5, 1, tzinfo=utc3))
    # Midnight at UTC+3 is 21:00 UTC the day before; this origin is one hour earlier than that.
    b = make("b", {"Time": [3600.0, 3601.0], "y": [3, 4]}, origin=datetime(2026, 4, 30, 20, tzinfo=UTC))
    project = join_parallel([a, b], on="time").project
    assert project.raw.to_dict("list") == {"Time": [0.0, 1.0], "x": [1, 2], "y": [3, 4]}
