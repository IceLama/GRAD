from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pytest

from grad.core import fileformat
from grad.core.errors import (
    LoaderOptionsError,
    NonNumericDataError,
    SourceFormatError,
    TimeBaseError,
)
from grad.core.loaders.base import (
    BadValue,
    ColumnKind,
    DecimalSeparator,
    Encoding,
    Loader,
    NonNumericPolicy,
    WarningCode,
)
from grad.core.loaders.csv import (
    CsvLoader,
    CsvOptions,
    Delimiter,
    TimeFormat,
    detect_format,
    load_csv,
    parse_datetimes,
    parse_hms,
    preview_csv,
    split_fields,
)

if TYPE_CHECKING:
    from numpy.typing import ArrayLike

    from conftest import FlightDataFactory


def write(folder: Path, name: str, text: str, encoding: str = "utf-8") -> Path:
    path = folder / name
    path.write_bytes(text.encode(encoding))
    return path


def codes(warnings: tuple) -> list[WarningCode]:
    return [w.code for w in warnings]


def bits(values: "ArrayLike") -> np.ndarray:
    return np.asarray(values, dtype=np.float64).view(np.uint64)


# --- required scenarios ---------------------------------------------------------------------------------


def test_comma_decimal_with_semicolon(tmp_path: Path) -> None:
    path = write(tmp_path, "a.csv", "Time;load;bridge\n0,0;1,5;-2,25e-3\n0,5;2,5;0,125\n1,0;3,5;1\n")

    preview = preview_csv(path, CsvOptions(time_column="Time"))
    assert preview.options.delimiter is Delimiter.SEMICOLON
    assert preview.options.decimal is DecimalSeparator.COMMA
    assert preview.options.encoding is Encoding.UTF8
    assert preview.warnings == ()
    assert preview.head["bridge"].tolist() == [-2.25e-3, 0.125, 1.0]

    project = load_csv(path, CsvOptions(time_column="Time"))
    assert project.raw.to_dict("list") == {
        "Time": [0.0, 0.5, 1.0],
        "load": [1.5, 2.5, 3.5],
        "bridge": [-2.25e-3, 0.125, 1.0],
    }
    assert project.meta.sample_rate_hz == 2.0
    assert project.meta.time_column == "Time"


def test_units_row_under_the_header(tmp_path: Path) -> None:
    text = "Время;Нагрузка, кН;Мост 1.T\nс;кН;мВ/В\n0;1;2\n1;3;4\n"
    path = write(tmp_path, "u.csv", text)
    options = CsvOptions(units_row=1, time_column="Время")

    preview = preview_csv(path, options)
    assert preview.units == {"Время": "с", "Нагрузка, кН": "кН", "Мост 1.T": "мВ/В"}
    assert len(preview.head) == 2

    project = load_csv(path, options)
    assert {name: p.unit for name, p in project.parameters.items()} == preview.units
    assert project.raw["Мост 1.T"].tolist() == [2.0, 4.0]


def test_hms_time_with_milliseconds(tmp_path: Path) -> None:
    text = "Время\tP\n12:30:00.000\t1\n12:30:00.125\t2\n12:30:00.250\t3\n12:30:00.375\t4\n"
    path = write(tmp_path, "t.txt", text)
    options = CsvOptions(time_column="Время", time_format=TimeFormat.HMS)

    preview = preview_csv(path, options)
    assert preview.options.delimiter is Delimiter.TAB
    assert preview.columns["Время"] is ColumnKind.TIME
    assert preview.sample_rate is not None and preview.sample_rate.sample_rate_hz == 8.0
    assert preview.sample_rate.jitter == 0.0

    project = load_csv(path, options)
    assert project.raw["Время"].tolist() == [45000.0, 45000.125, 45000.25, 45000.375]
    assert project.parameters["Время"].unit == "s"
    assert project.meta.sample_rate_hz == 8.0
    assert project.meta.time_origin is None
    assert project.meta.clock_time is True


@pytest.mark.parametrize("encoding", ["cp1251", "cp866", "koi8-r"])
def test_cyrillic_headers_in_code_pages(tmp_path: Path, encoding: str) -> None:
    text = "Время, с;Нагрузка на шток, кН;Мост 1.T;Угол тангажа\n0;1,5;2;3\n1;2,5;3;4\n"
    path = write(tmp_path, "cp.csv", text, encoding)

    preview = preview_csv(path)
    assert preview.options.encoding == Encoding(encoding)
    assert list(preview.head.columns) == ["Время, с", "Нагрузка на шток, кН", "Мост 1.T", "Угол тангажа"]

    project = load_csv(path, CsvOptions(encoding=Encoding(encoding), sample_rate_hz=1.0))
    assert project.raw_columns == tuple(preview.head.columns)
    assert project.raw["Нагрузка на шток, кН"].tolist() == [1.5, 2.5]


def test_whitespace_delimited(tmp_path: Path) -> None:
    text = "  Time   a\tb\n  0.0   1.5\t-2\n  0.25  2.5    3e2   \n"
    path = write(tmp_path, "w.dat", text)

    preview = preview_csv(path, CsvOptions(time_column="Time"))
    assert preview.options.delimiter is Delimiter.WHITESPACE
    assert preview.options.decimal is DecimalSeparator.POINT

    project = load_csv(path, CsvOptions(time_column="Time"))
    assert project.raw.to_dict("list") == {"Time": [0.0, 0.25], "a": [1.5, 2.5], "b": [-2.0, 300.0]}
    assert project.meta.sample_rate_hz == 4.0


def test_garbage_column_warns_in_preview_and_fails_load(tmp_path: Path) -> None:
    text = "t;x;Статус\n0;1;OK\n1;2;3\n\n2;3;ERR\n3;4;True\n"
    path = write(tmp_path, "g.csv", text)
    options = CsvOptions(time_column="t")

    preview = preview_csv(path, options)
    assert preview.columns["Статус"] is ColumnKind.NON_NUMERIC
    (warning,) = preview.warnings
    assert warning.code is WarningCode.NON_NUMERIC
    assert warning.column == "Статус"
    assert warning.count == 3
    # Line numbers count the blank line, as a text editor does.
    assert warning.samples == (BadValue(2, "OK"), BadValue(5, "ERR"), BadValue(6, "True"))
    assert "Loading will fail" in warning.message
    assert preview.head["Статус"].tolist() == ["OK", "3", "ERR", "True"]
    assert preview.head["x"].dtype == np.float64

    with pytest.raises(NonNumericDataError, match="Статус") as info:
        load_csv(path, options)
    assert info.value.counts == {"Статус": 3}
    assert info.value.samples["Статус"][0] == (2, "OK")
    assert info.value.line == 2


def test_garbage_column_loaded_as_nan_or_dropped_when_asked(tmp_path: Path) -> None:
    path = write(tmp_path, "g.csv", "t;x;Статус\n0;1;OK\n1;2;3\n")

    as_nan = load_csv(path, CsvOptions(time_column="t", non_numeric=NonNumericPolicy.NAN))
    status = as_nan.raw["Статус"].to_numpy()
    assert np.isnan(status[0]) and status[1] == 3.0

    dropped = load_csv(path, CsvOptions(time_column="t", non_numeric=NonNumericPolicy.DROP))
    assert dropped.raw_columns == ("t", "x")

    note = (
        preview_csv(path, CsvOptions(time_column="t", non_numeric=NonNumericPolicy.DROP)).warnings[0].message
    )
    assert "The column will be left out." in note


# --- time columns ---------------------------------------------------------------------------------------


def test_parse_hms_is_exact_and_handles_midnight() -> None:
    texts = ["23:59:59.875", "23:59:59,9375", "", "00:00:00.0625", "0:0:1", "bad", "25:00:00"]
    values, bad, rollovers = parse_hms(texts)
    assert bad == [5]
    assert rollovers == 1
    assert values[0] == float("86399.875")
    assert values[1] == float("86399.9375")
    assert np.isnan(values[2])
    assert values[3] == float("86400.0625")
    assert values[4] == 86401.0
    # 25:00:00 is not a drop of more than 12 h after 00:00:01, so it is taken as it is.
    assert values[6] == 86400 + 90000.0


def test_parse_hms_values_are_correctly_rounded() -> None:
    texts = [
        f"10:{m:02d}:{s:02d}.{f:03d}" for m in range(0, 60, 7) for s in range(0, 60, 11) for f in (1, 333)
    ]
    values, _, _ = parse_hms(texts)
    expected = [float(f"{36000 + int(t[3:5]) * 60 + int(t[6:8])}.{t[9:]}") for t in texts]
    assert values.tolist() == expected


def test_parse_hms_rollover_adds_whole_days_before_rounding() -> None:
    values, _, rollovers = parse_hms(["23:00:00.1", "01:00:00.1", "23:00:00.1", "01:00:00.1"])
    assert rollovers == 2
    assert values.tolist() == [82800.1, float("90000.1"), float("169200.1"), float("176400.1")]


def test_parse_datetimes_iso_across_midnight() -> None:
    texts = ["2026-05-01 23:59:59.5", "2026-05-02T00:00:00.25", "", "вчера"]
    values, bad, origin = parse_datetimes(texts, None)
    assert origin == datetime(2026, 5, 1)
    assert values[:2].tolist() == [86399.5, 86400.25]
    assert np.isnan(values[2:]).all()
    assert bad == [3]


def test_parse_datetimes_with_format_and_nanoseconds() -> None:
    values, bad, origin = parse_datetimes(["06.12.2026 08:00:00.000000001"], "%d.%m.%Y %H:%M:%S.%f")
    assert bad == []
    assert origin == datetime(2026, 12, 6)
    assert values[0] == float("28800.000000001")


def test_parse_datetimes_mixed_offsets_are_converted_to_utc() -> None:
    values, bad, origin = parse_datetimes(["2026-05-01T03:00:00+03:00", "2026-05-01T05:00:01+05:00"], None)
    assert bad == []
    assert origin == datetime(2026, 5, 1, tzinfo=UTC)
    assert values.tolist() == [0.0, 1.0]


def test_parse_datetimes_nothing_valid() -> None:
    values, bad, origin = parse_datetimes(["x", ""], None)
    assert origin is None and bad == [0] and np.isnan(values).all()


def test_datetime_time_column_sets_the_time_origin(tmp_path: Path) -> None:
    text = (
        "Дата и время,Мост 1.T\n"
        "2026-05-01 23:59:59.75,1\n2026-05-02 00:00:00.00,2\n2026-05-02 00:00:00.25,3\n"
    )
    path = write(tmp_path, "d.csv", text)
    options = CsvOptions(time_column="Дата и время", time_format=TimeFormat.DATETIME)

    project = load_csv(path, options)
    assert project.raw["Дата и время"].tolist() == [86399.75, 86400.0, 86400.25]
    assert project.meta.time_origin == datetime(2026, 5, 1)
    assert project.meta.sample_rate_hz == 4.0
    assert project.parameters["Дата и время"].unit == "s"
    assert project.meta.clock_time is True

    saved = tmp_path / "d.gradproj"
    fileformat.save(project, saved)
    assert fileformat.load(saved).meta.time_origin == datetime(2026, 5, 1)
    assert fileformat.load(saved).meta.clock_time is True


def test_seconds_and_missing_time_are_not_clock_time(tmp_path: Path) -> None:
    path = write(tmp_path, "s.csv", "t;x\n0;1\n0.5;2\n")
    assert load_csv(path, CsvOptions(time_column="t")).meta.clock_time is False
    assert load_csv(path, CsvOptions(sample_rate_hz=2.0)).meta.clock_time is False


def test_bad_time_values_fail_load_whatever_the_policy(tmp_path: Path) -> None:
    path = write(tmp_path, "t.csv", "t;x\n12:00:00;1\nполдень;2\n")
    options = CsvOptions(time_column="t", time_format=TimeFormat.HMS, non_numeric=NonNumericPolicy.NAN)
    preview = preview_csv(path, options)
    assert codes(preview.warnings)[0] is WarningCode.NON_NUMERIC
    assert "not valid hms time values" in preview.warnings[0].message
    with pytest.raises(NonNumericDataError, match="'t'"):
        load_csv(path, options)


def test_hms_time_passing_midnight_warns(tmp_path: Path) -> None:
    path = write(tmp_path, "m.csv", "t;x\n23:59:59.5;1\n00:00:00.0;2\n00:00:00.5;3\n")
    options = CsvOptions(time_column="t", time_format=TimeFormat.HMS)
    assert WarningCode.MIDNIGHT_ROLLOVER in codes(preview_csv(path, options).warnings)
    assert load_csv(path, options).raw["t"].tolist() == [86399.5, 86400.0, 86400.5]


def test_non_uniform_time_reports_jitter(tmp_path: Path) -> None:
    # 128 Hz time written with 3 decimals: steps are 7 or 8 ms.
    t = np.round(np.arange(64) / 128, 3)
    path = write(tmp_path, "j.csv", "t;x\n" + "".join(f"{float(v)!r};1\n" for v in t))
    preview = preview_csv(path, CsvOptions(time_column="t"), n_rows=64)
    assert preview.sample_rate is not None
    assert preview.sample_rate.median_step == pytest.approx(0.008)
    assert preview.sample_rate.jitter == pytest.approx(0.001)
    assert WarningCode.IRREGULAR_TIME in codes(preview.warnings)


def test_nan_and_decreasing_time_are_reported(tmp_path: Path) -> None:
    path = write(tmp_path, "n.csv", "t;x\n0;1\n;2\n2;3\n1;4\n")
    preview = preview_csv(path, CsvOptions(time_column="t"))
    assert codes(preview.warnings) == [
        WarningCode.TIME_NOT_FINITE,
        WarningCode.TIME_NOT_INCREASING,
        WarningCode.IRREGULAR_TIME,
    ]
    project = load_csv(path, CsvOptions(time_column="t"))
    assert np.isnan(project.raw["t"][1])


def test_seconds_time_column_keeps_its_unit(tmp_path: Path) -> None:
    path = write(tmp_path, "s.csv", "t;x\nms;V\n0;1\n5;2\n")
    project = load_csv(path, CsvOptions(units_row=1, time_column="t"))
    assert project.parameters["t"].unit == "ms"
    assert (
        load_csv(write(tmp_path, "n.csv", "t;x\n0;1\n"), CsvOptions(time_column="t")).parameters["t"].unit
        == "s"
    )


def test_missing_time_column_warns_in_preview_and_fails_load(tmp_path: Path) -> None:
    path = write(tmp_path, "a.csv", "a;b\n1;2\n")
    options = CsvOptions(time_column="Время", sample_rate_hz=10.0)
    assert codes(preview_csv(path, options).warnings) == [WarningCode.TIME_COLUMN_MISSING]
    with pytest.raises(SourceFormatError, match="no column named 'Время'") as info:
        load_csv(path, options)
    assert info.value.column == "Время"


# --- sample rate ----------------------------------------------------------------------------------------


def test_without_time_column_the_sample_rate_comes_from_options(tmp_path: Path) -> None:
    path = write(tmp_path, "a.csv", "a;b\n1;2\n3;4\n")
    assert codes(preview_csv(path).warnings) == [WarningCode.NO_SAMPLE_RATE]
    with pytest.raises(TimeBaseError, match="sample rate"):
        load_csv(path)
    project = load_csv(path, CsvOptions(sample_rate_hz=64))
    assert project.meta.sample_rate_hz == 64.0
    assert project.meta.time_column is None
    assert project.time().tolist() == [0.0, 1 / 64]


def test_given_sample_rate_that_disagrees_with_time_is_reported(tmp_path: Path) -> None:
    path = write(tmp_path, "a.csv", "t;b\n0;2\n0.01;4\n0.02;5\n")
    preview = preview_csv(path, CsvOptions(time_column="t", sample_rate_hz=128.0))
    assert codes(preview.warnings) == [WarningCode.SAMPLE_RATE_MISMATCH]
    project = load_csv(path, CsvOptions(time_column="t", sample_rate_hz=128.0))
    assert project.meta.sample_rate_hz == pytest.approx(100.0)


# --- precision ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("decimal", [".", ","])
def test_values_are_parsed_bit_exactly(tmp_path: Path, decimal: str) -> None:
    rng = np.random.default_rng(7)
    values = rng.normal(size=3000) * 10.0 ** rng.integers(-300, 300, 3000)
    texts = [repr(float(v)).replace(".", decimal) for v in values]
    texts[:4] = ["-0" if decimal == "." else "-0,0", "4.9e-324".replace(".", decimal), "1e308", "0"]
    path = write(tmp_path, "p.csv", "x;y\n" + "".join(f"{t};{i}\n" for i, t in enumerate(texts)))

    project = load_csv(path, CsvOptions(decimal=DecimalSeparator(decimal), sample_rate_hz=1.0))
    expected = np.array([float(t.replace(",", ".")) for t in texts])
    assert np.array_equal(bits(project.raw["x"]), bits(expected))
    assert np.signbit(project.raw["x"][0])
    assert project.raw["y"].tolist() == list(range(3000))


def test_integer_column_keeps_negative_zero(tmp_path: Path) -> None:
    project = load_csv(write(tmp_path, "i.csv", "n;m\n-0;1\n5;2\n"), CsvOptions(sample_rate_hz=1.0))
    assert project.raw["n"].dtype == np.float64
    assert np.signbit(project.raw["n"][0])


def test_round_trip_of_synthetic_flight(tmp_path: Path, flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(
        fs=50.0,
        duration=4.0,
        nan_gaps=[(1.0, 1.5)],
        names={"time": "Время, с", "load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "a b.c"},
    )
    lines = [";".join(flight.data.columns)]
    for row in flight.data.itertuples(index=False):
        lines.append(";".join("" if np.isnan(v) else repr(float(v)).replace(".", ",") for v in row))
    path = write(tmp_path, "flight.csv", "\n".join(lines) + "\n", "cp1251")

    project = load_csv(path, CsvOptions(time_column="Время, с"))
    assert project.raw_columns == tuple(flight.data.columns)
    for name in flight.data.columns:
        assert np.array_equal(bits(project.raw[name]), bits(flight.data[name])), name
    assert project.meta.sample_rate_hz == pytest.approx(flight.fs)


# --- layout ---------------------------------------------------------------------------------------------


def test_preamble_header_units_and_skipped_rows(tmp_path: Path) -> None:
    text = "Полёт 7\n06.12.2026\nt;Мост 1.T\ns;mV\n-----\n0;1\n1;2\n"
    path = write(tmp_path, "p.csv", text)
    options = CsvOptions(header_row=2, units_row=3, skip_rows=1, time_column="t")
    assert options.first_data_line == 5

    preview = preview_csv(path, options)
    assert preview.lines == tuple(text.splitlines())
    project = load_csv(path, options)
    assert project.raw.to_dict("list") == {"t": [0.0, 1.0], "Мост 1.T": [1.0, 2.0]}
    assert project.parameters["Мост 1.T"].unit == "mV"


def test_units_row_above_the_header(tmp_path: Path) -> None:
    path = write(tmp_path, "u.csv", "s;mV\nt;x\n0;1\n")
    project = load_csv(path, CsvOptions(header_row=1, units_row=0, time_column="t"))
    assert project.parameters["x"].unit == "mV"
    assert project.raw["x"].tolist() == [1.0]


def test_no_header_names_columns_by_position(tmp_path: Path) -> None:
    path = write(tmp_path, "n.csv", "0;1,5\n1;2,5\n")
    project = load_csv(path, CsvOptions(header_row=None, time_column="Column 1"))
    assert project.raw_columns == ("Column 1", "Column 2")
    assert project.raw["Column 2"].tolist() == [1.5, 2.5]


def test_comma_delimited_with_quoted_names(tmp_path: Path) -> None:
    path = write(tmp_path, "q.csv", 'Time,"Нагрузка, кН","Мост ""1"".T"\n0.0,1.5,2\n0.5,"2.5",3\n')
    preview = preview_csv(path, CsvOptions(time_column="Time"))
    assert preview.options.delimiter is Delimiter.COMMA
    assert list(preview.head.columns) == ["Time", "Нагрузка, кН", 'Мост "1".T']
    assert load_csv(path, CsvOptions(time_column="Time")).raw["Нагрузка, кН"].tolist() == [1.5, 2.5]


def test_crlf_bom_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "b.csv"
    path.write_bytes(b"\xef\xbb\xbft;x\r\n0;1\r\n\r\n   \r\n1;2\r\n")
    project = load_csv(path, CsvOptions(time_column="t"))
    assert project.raw.to_dict("list") == {"t": [0.0, 1.0], "x": [1.0, 2.0]}


def test_missing_values_are_nan(tmp_path: Path) -> None:
    path = write(tmp_path, "m.csv", "t;a;b\n0;;NaN\n1; ;nan\n2;3;null\n")
    project = load_csv(path, CsvOptions(time_column="t"))
    a = project.raw["a"].to_numpy()
    assert np.isnan(a[:2]).all() and a[2] == 3.0
    assert np.isnan(project.raw["b"]).all()
    assert codes(preview_csv(path, CsvOptions(time_column="t")).warnings) == [WarningCode.EMPTY_COLUMN]
    assert preview_csv(path, CsvOptions(time_column="t")).columns["b"] is ColumnKind.EMPTY


def test_trailing_delimiter_column_without_name_or_values_is_left_out(tmp_path: Path) -> None:
    path = write(tmp_path, "e.csv", "t;x;\n0;1;\n1;2;\n")
    preview = preview_csv(path, CsvOptions(time_column="t"))
    assert codes(preview.warnings) == [WarningCode.UNNAMED_COLUMN]
    assert load_csv(path, CsvOptions(time_column="t")).raw_columns == ("t", "x")


def test_column_without_name_but_with_values_gets_a_name(tmp_path: Path) -> None:
    path = write(tmp_path, "e.csv", "t;;x\n0;5;1\n1;6;2\n")
    preview = preview_csv(path, CsvOptions(time_column="t"))
    assert "named 'Column 2'" in preview.warnings[0].message
    assert load_csv(path, CsvOptions(time_column="t")).raw_columns == ("t", "Column 2", "x")


def test_more_columns_than_rows(tmp_path: Path) -> None:
    names = [f"Канал {i}.T" for i in range(40)]
    rows = [";".join(str(i * r) for i in range(40)) for r in range(2)]
    path = write(tmp_path, "wide.csv", ";".join(names) + "\n" + "\n".join(rows) + "\n")
    project = load_csv(path, CsvOptions(sample_rate_hz=1.0))
    assert project.raw_columns == tuple(names)
    assert project.n_rows == 2
    assert project.raw["Канал 39.T"].tolist() == [0.0, 39.0]


def test_header_without_data_gives_an_empty_range(tmp_path: Path) -> None:
    path = write(tmp_path, "h.csv", "Время;Мост 1.T\nс;mV\n")
    options = CsvOptions(units_row=1, time_column="Время")
    preview = preview_csv(path, options)
    assert preview.head.shape == (0, 2)
    assert preview.sample_rate is None
    project = load_csv(path, CsvOptions(units_row=1, time_column="Время"))
    assert project.n_rows == 0
    assert project.raw_columns == ("Время", "Мост 1.T")
    assert project.parameters["Мост 1.T"].unit == "mV"


def test_preview_reads_only_the_first_rows(tmp_path: Path) -> None:
    path = write(tmp_path, "big.csv", "t;x\n" + "".join(f"{i};{i * 2}\n" for i in range(5000)))
    preview = preview_csv(path, CsvOptions(time_column="t"), n_rows=10)
    assert len(preview.head) == 10
    assert preview.head["x"].tolist() == [float(i * 2) for i in range(10)]
    assert len(preview.lines) == 11
    assert preview_csv(path, CsvOptions(time_column="t"), n_rows=0).head.shape == (0, 2)


# --- errors ---------------------------------------------------------------------------------------------


def test_wrong_number_of_fields_names_the_line(tmp_path: Path) -> None:
    path = write(tmp_path, "f.csv", "t;a;b\n0;1;2\n1;2\n")
    with pytest.raises(
        SourceFormatError, match="line 3 has 2 field\\(s\\), but the column names row"
    ) as info:
        load_csv(path, CsvOptions(sample_rate_hz=1.0, delimiter=Delimiter.SEMICOLON))
    assert info.value.line == 3


def test_repeated_column_names_are_rejected(tmp_path: Path) -> None:
    path = write(tmp_path, "d.csv", "a;Мост;Мост\n1;2;3\n")
    with pytest.raises(SourceFormatError, match="repeated: 'Мост'") as info:
        preview_csv(path)
    assert info.value.column == "Мост"


def test_header_row_past_the_end_and_empty_file(tmp_path: Path) -> None:
    with pytest.raises(
        SourceFormatError, match="has 1 line\\(s\\), so the column names row cannot be on line 3"
    ):
        preview_csv(write(tmp_path, "a.csv", "a;b\n"), CsvOptions(header_row=2))
    with pytest.raises(SourceFormatError, match="is empty"):
        preview_csv(write(tmp_path, "e.csv", ""))


def test_units_row_with_more_fields_than_columns(tmp_path: Path) -> None:
    path = write(tmp_path, "u.csv", "a;b\ns;m;kg\n1;2\n")
    with pytest.raises(SourceFormatError, match="units row \\(line 2\\) has 3 fields"):
        preview_csv(path, CsvOptions(units_row=1))


def test_wrong_explicit_encoding(tmp_path: Path) -> None:
    path = write(tmp_path, "c.csv", "Время;x\n0;1\n", "cp1251")
    with pytest.raises(SourceFormatError, match="not valid utf-8"):
        load_csv(path, CsvOptions(encoding=Encoding.UTF8, sample_rate_hz=1.0))


def test_one_path_at_a_time(tmp_path: Path) -> None:
    a = write(tmp_path, "a.csv", "a\n1\n")
    with pytest.raises(LoaderOptionsError, match="one file at a time, got 2"):
        CsvLoader().load([a, a], CsvOptions(sample_rate_hz=1.0))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"delimiter": "|"}, "Unknown delimiter"),
        ({"decimal": ";"}, "Unknown decimal separator"),
        ({"encoding": "latin-1"}, "Unknown encoding"),
        ({"time_format": "unix"}, "Unknown time format"),
        ({"non_numeric": "ignore"}, "Unknown non-numeric policy"),
        ({"header_row": -1}, "Header row"),
        ({"units_row": 1.5}, "Units row"),
        ({"skip_rows": None}, "Rows to skip"),
        ({"header_row": 2, "units_row": 2}, "same row"),
        ({"delimiter": Delimiter.COMMA, "decimal": DecimalSeparator.COMMA}, "both be a comma"),
        ({"time_column": ""}, "Time column"),
        ({"datetime_format": ""}, "Datetime format"),
        ({"sample_rate_hz": 0}, "Sample rate"),
    ],
)
def test_options_are_validated(kwargs: dict, message: str) -> None:
    with pytest.raises(LoaderOptionsError, match=message):
        CsvOptions(**kwargs)


def test_options_accept_plain_values() -> None:
    # The UI or a settings file may hand over plain values; they are coerced to the enums.
    options = CsvOptions(
        delimiter="\t",  # type: ignore[arg-type]
        decimal=",",  # type: ignore[arg-type]
        encoding="cp866",  # type: ignore[arg-type]
        time_format="hms",  # type: ignore[arg-type]
        non_numeric="nan",  # type: ignore[arg-type]
    )
    assert options.delimiter is Delimiter.TAB
    assert options.decimal is DecimalSeparator.COMMA
    assert options.encoding is Encoding.CP866
    assert options.time_format is TimeFormat.HMS
    assert options.non_numeric is NonNumericPolicy.NAN


# --- detection and fields -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "lines", "expected"),
    [
        ("a;b", ["1,5;2,5", "3;4,25"], (Delimiter.SEMICOLON, DecimalSeparator.COMMA)),
        ("a;b", ["1.5;2.5"], (Delimiter.SEMICOLON, DecimalSeparator.POINT)),
        ("a,b", ["1.5,2.5"], (Delimiter.COMMA, DecimalSeparator.POINT)),
        ("a\tb c", ["1,5\t2"], (Delimiter.TAB, DecimalSeparator.COMMA)),
        ("a b", ["1,5   2,5"], (Delimiter.WHITESPACE, DecimalSeparator.COMMA)),
        ("Нагрузка, кН;Мост", ["1;2"], (Delimiter.SEMICOLON, DecimalSeparator.POINT)),
        (None, ["1 2 3", "4 5 6"], (Delimiter.WHITESPACE, DecimalSeparator.POINT)),
        ("Time,load", [], (Delimiter.COMMA, DecimalSeparator.POINT)),
        ("a;b", ["1;", ";2"], (Delimiter.SEMICOLON, DecimalSeparator.POINT)),
    ],
)
def test_detect_format(header: str | None, lines: list[str], expected: tuple) -> None:
    assert detect_format(header, lines) == expected


def test_detect_format_keeps_explicit_choices() -> None:
    assert detect_format("a;b", ["1,5;2"], delimiter=Delimiter.SEMICOLON) == (
        Delimiter.SEMICOLON,
        DecimalSeparator.COMMA,
    )
    # An explicit decimal comma never pairs with a detected comma delimiter.
    assert detect_format("a;b", ["1,5;2"], decimal=DecimalSeparator.COMMA) == (
        Delimiter.SEMICOLON,
        DecimalSeparator.COMMA,
    )


def test_split_fields() -> None:
    assert split_fields("a;b;", Delimiter.SEMICOLON) == ["a", "b", ""]
    assert split_fields('"a;b";c', Delimiter.SEMICOLON) == ["a;b", "c"]
    assert split_fields("  a \t b  ", Delimiter.WHITESPACE) == ["a", "b"]
    assert split_fields("   ", Delimiter.WHITESPACE) == []
    # Only spaces and tabs separate fields: a no-break space is part of the value.
    assert split_fields("a\xa0b c", Delimiter.WHITESPACE) == ["a\xa0b", "c"]
    with pytest.raises(ValueError):
        split_fields("a", Delimiter.AUTO)


# --- interface ------------------------------------------------------------------------------------------


def test_csv_loader_implements_the_loader_protocol(tmp_path: Path) -> None:
    loader: Loader[CsvOptions] = CsvLoader()
    path = write(tmp_path, "a.csv", "t;x\n0;1\n1;2\n")
    preview = loader.preview([path], CsvOptions(time_column="t"), n_rows=1)
    assert len(preview.head) == 1
    project = loader.load(path, preview.options)
    assert project.raw_columns == ("t", "x")
    assert project.dirty
    assert project.meta.title == "a"
    assert project.meta.source_files == (str(path),)
    assert isinstance(project.raw, pd.DataFrame)
