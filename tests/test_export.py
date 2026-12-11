from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt
import pandas as pd
import pytest

from grad.core.errors import ExportError, GradFileError
from grad.core.export import ENCODING, TIME_NAME, export_csv
from grad.core.loaders.csv import CsvOptions, load_csv
from grad.core.operations import CutRange
from grad.core.pipeline import WorkingData, compute
from grad.core.project import Project, ProjectMeta

if TYPE_CHECKING:
    from conftest import FlightDataFactory

ODD_NAMES = {"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge 2 (raw).v"}


def flight_project(factory: "FlightDataFactory", **kwargs: object) -> Project:
    flight = factory(fs=16.0, duration=2.0, names=ODD_NAMES, nan_gaps=[(0.5, 0.75)], **kwargs)
    return Project(flight.data, ProjectMeta(time_column=flight.time, sample_rate_hz=flight.fs))


def read_back(path: Path, time_column: str) -> pd.DataFrame:
    """Load an exported file with the CSV loader's default options plus the time column."""
    return load_csv(path, CsvOptions(time_column=time_column)).raw


def assert_bit_equal(actual: npt.ArrayLike, expected: npt.ArrayLike) -> None:
    a = np.asarray(actual, dtype=np.float64)
    b = np.asarray(expected, dtype=np.float64)
    assert a.shape == b.shape
    # Compare bit patterns so -0.0, NaN and the last bit of every value count.
    nan = np.isnan(a)
    assert (nan == np.isnan(b)).all()
    assert a[~nan].view(np.uint64).tolist() == b[~nan].view(np.uint64).tolist()


def test_round_trip_is_exact_with_odd_names_and_derived_parameters(
    flight_data_factory: "FlightDataFactory", tmp_path: Path
) -> None:
    project = flight_project(flight_data_factory)
    project.add_formula("Сумма.мостов", "`Мост 1.T` + `bridge 2 (raw).v` / 3")
    project.apply(CutRange(1.0, 1.25))  # non-uniform time after the cut
    working = compute(project)
    path = tmp_path / "экспорт данных.csv"

    export_csv(working, path, time_column="Time")

    back = read_back(path, "Time")
    assert list(back.columns) == list(working.df.columns)
    for name in working.df.columns:
        assert_bit_equal(back[name], working.df[name])
    assert np.isnan(back["Мост 1.T"]).any()
    assert np.diff(back["Time"]).max() > 1.5 / 16.0


def test_file_format(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    raw = pd.DataFrame(
        {
            "t": [0.0, 0.5, 1.0],
            "a;b": [0.1 + 0.2, np.nan, np.inf],
            'say "hi"': [-np.inf, 5e-324, -0.0],
        }
    )
    working = compute(Project(raw, ProjectMeta(time_column="t")))
    path = tmp_path / "out.csv"

    export_csv(working, path, time_column="t")

    data = path.read_bytes()
    assert data.startswith("﻿".encode())
    text = data.decode(ENCODING)
    assert text.splitlines() == [
        't;"a;b";"say ""hi"""',
        "0.0;0.30000000000000004;-inf",
        "0.5;;5e-324",
        "1.0;inf;-0.0",
    ]
    back = read_back(path, "t")
    for name in raw.columns:
        assert_bit_equal(back[name], raw[name])


def test_extreme_values_round_trip(tmp_path: Path) -> None:
    rng = np.random.default_rng(3)
    values = np.concatenate(
        [
            rng.normal(0.0, 1.0, 50) * 10.0 ** rng.integers(-300, 300, 50),
            [1.7976931348623157e308, 2.2250738585072014e-308, 1 / 3, 123456789.123456789, 1e16],
        ]
    )
    raw = pd.DataFrame({"t": np.arange(values.size, dtype=np.float64), "x": values})
    path = tmp_path / "x.csv"

    export_csv(compute(Project(raw, ProjectMeta(time_column="t"))), path, time_column="t")

    assert_bit_equal(read_back(path, "t")["x"], values)


def test_chosen_parameters_follow_time_in_the_given_order(
    flight_data_factory: "FlightDataFactory", tmp_path: Path
) -> None:
    working = compute(flight_project(flight_data_factory))
    path = tmp_path / "some.csv"

    export_csv(working, path, time_column="Time", parameters=["bridge 2 (raw).v", "Time", "Нагрузка, кН"])

    back = read_back(path, "Time")
    assert list(back.columns) == ["Time", "bridge 2 (raw).v", "Нагрузка, кН"]
    assert_bit_equal(back["Нагрузка, кН"], working.df["Нагрузка, кН"])


def test_only_the_time_column(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    working = compute(flight_project(flight_data_factory))
    path = tmp_path / "time.csv"

    export_csv(working, path, time_column="Time", parameters=["Time"])

    assert path.read_text(encoding=ENCODING).splitlines()[0] == "Time"
    assert len(path.read_text(encoding=ENCODING).splitlines()) == 1 + len(working.time)


def test_project_without_time_column_gets_one_from_the_time_axis(tmp_path: Path) -> None:
    raw = pd.DataFrame({"a": [1.0, 2.0, 3.0, 4.0]})
    working = compute(Project(raw, ProjectMeta(sample_rate_hz=4.0)))
    path = tmp_path / "rate.csv"

    export_csv(working, path, time_column=None)

    back = read_back(path, TIME_NAME)
    assert list(back.columns) == [TIME_NAME, "a"]
    assert_bit_equal(back[TIME_NAME], [0.0, 0.25, 0.5, 0.75])
    assert_bit_equal(back["a"], raw["a"])


def test_generated_time_name_avoids_existing_parameters(tmp_path: Path) -> None:
    raw = pd.DataFrame({"Time": [5.0, 6.0], "Time (2)": [7.0, 8.0]})
    working = compute(Project(raw, ProjectMeta(sample_rate_hz=1.0)))
    path = tmp_path / "names.csv"

    export_csv(working, path, time_column=None)

    assert path.read_text(encoding=ENCODING).splitlines()[0] == "Time (3);Time;Time (2)"


def test_zero_rows_write_the_header_only(tmp_path: Path) -> None:
    raw = pd.DataFrame({"t": np.array([], dtype=np.float64), "a": np.array([], dtype=np.float64)})
    working = compute(Project(raw, ProjectMeta(time_column="t")))
    path = tmp_path / "empty.csv"

    export_csv(working, path, time_column="t")

    assert path.read_text(encoding=ENCODING) == "t;a\n"


def test_more_columns_than_rows(tmp_path: Path) -> None:
    raw = pd.DataFrame({f"p.{i} м": [float(i), float(-i)] for i in range(30)})
    raw.insert(0, "t", [0.0, 1.0])
    working = compute(Project(raw, ProjectMeta(time_column="t")))
    path = tmp_path / "wide.csv"

    export_csv(working, path, time_column="t")

    back = read_back(path, "t")
    assert list(back.columns) == list(raw.columns)
    for name in raw.columns:
        assert_bit_equal(back[name], raw[name])


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ([], "No parameters"),
        (["Нагрузка, кН", "Нагрузка, кН"], "more than once"),
        (["нет такого"], "'нет такого'"),
        ("Нагрузка, кН", "list of names"),
    ],
)
def test_bad_parameter_choice_is_refused(
    flight_data_factory: "FlightDataFactory", tmp_path: Path, parameters: list[str] | str, message: str
) -> None:
    working = compute(flight_project(flight_data_factory))
    path = tmp_path / "bad.csv"

    with pytest.raises(ExportError, match=message):
        export_csv(working, path, time_column="Time", parameters=parameters)
    assert not path.exists()


def test_derived_parameter_with_formula_error_has_no_values(
    flight_data_factory: "FlightDataFactory", tmp_path: Path
) -> None:
    project = flight_project(flight_data_factory)
    project.add_formula("broken", "missing + 1")
    working = compute(project)

    with pytest.raises(ExportError, match="formula has an error"):
        export_csv(working, tmp_path / "x.csv", time_column="Time", parameters=["broken"])


def test_unknown_time_column_is_refused(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    working = compute(flight_project(flight_data_factory))
    with pytest.raises(ExportError, match="time column"):
        export_csv(working, tmp_path / "x.csv", time_column="nope")


def test_name_with_line_break_is_refused(tmp_path: Path) -> None:
    raw = pd.DataFrame({"t": [0.0, 1.0], "two\nlines": [1.0, 2.0]})
    working = compute(Project(raw, ProjectMeta(time_column="t")))
    path = tmp_path / "x.csv"

    with pytest.raises(ExportError, match="line breaks"):
        export_csv(working, path, time_column="t")
    assert not path.exists()


def test_failed_write_keeps_the_existing_file(
    flight_data_factory: "FlightDataFactory", tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    working = compute(flight_project(flight_data_factory))
    path = tmp_path / "keep.csv"
    path.write_text("old content", encoding="utf-8")

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("grad.core.export.os.replace", refuse)
    with pytest.raises(GradFileError, match="No space left") as info:
        export_csv(working, path, time_column="Time")

    assert info.value.path == path
    assert path.read_text(encoding="utf-8") == "old content"
    assert [p.name for p in tmp_path.iterdir()] == ["keep.csv"]


def test_missing_folder_is_a_file_error(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    working = compute(flight_project(flight_data_factory))
    with pytest.raises(GradFileError, match="Could not export"):
        export_csv(working, tmp_path / "no such folder" / "x.csv", time_column="Time")


def test_export_does_not_change_the_working_data(
    flight_data_factory: "FlightDataFactory", tmp_path: Path
) -> None:
    project = flight_project(flight_data_factory)
    working = compute(project)
    before = working.df.copy()

    export_csv(working, tmp_path / "a.csv", time_column=None, parameters=["Мост 1.T"])

    pd.testing.assert_frame_equal(working.df, before, check_exact=True)
    assert isinstance(working, WorkingData)


# --- delimiter, decimal separator, range and units ----------------------------------------------------


@pytest.mark.parametrize(
    ("delimiter", "decimal"), [(";", "."), (";", ","), (",", "."), ("\t", "."), ("\t", ",")]
)
def test_delimiter_and_decimal_round_trip_exactly(
    flight_data_factory: "FlightDataFactory", tmp_path: Path, delimiter: str, decimal: str
) -> None:
    project = flight_project(flight_data_factory)
    project.add_formula("Сумма.мостов", "`Мост 1.T` + `bridge 2 (raw).v` / 3")
    working = compute(project)
    path = tmp_path / "out.csv"
    export_csv(working, path, time_column="Time", delimiter=delimiter, decimal=decimal)
    lines = path.read_text(encoding=ENCODING).splitlines()
    assert lines[0].split(delimiter)[:2] == ["Time", "sine"]
    if decimal == ",":
        assert "," in lines[2].split(delimiter)[0] or lines[2].split(delimiter)[0] == "0,0"
        assert "." not in lines[3]
    back = read_back(path, "Time")
    for name in working.df.columns:
        assert_bit_equal(back[name], working.df[name])


def test_comma_delimiter_quotes_names_with_commas(
    flight_data_factory: "FlightDataFactory", tmp_path: Path
) -> None:
    working = compute(flight_project(flight_data_factory))
    path = tmp_path / "out.csv"
    export_csv(working, path, time_column="Time", parameters=["Нагрузка, кН"], delimiter=",")
    assert path.read_text(encoding=ENCODING).splitlines()[0] == 'Time,"Нагрузка, кН"'
    assert_bit_equal(read_back(path, "Time")["Нагрузка, кН"], working.df["Нагрузка, кН"])


def test_units_row(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    project = flight_project(flight_data_factory)
    working = compute(project)
    path = tmp_path / "out.csv"
    units = {"Нагрузка, кН": "кН", "Мост 1.T": "мВ/В"}
    export_csv(
        working, path, time_column="Time", parameters=["Нагрузка, кН", "Мост 1.T", "sine"], units=units
    )
    lines = path.read_text(encoding=ENCODING).splitlines()
    assert lines[1] == "s;кН;мВ/В;"
    loaded = load_csv(path, CsvOptions(time_column="Time", units_row=1))
    assert {name: p.unit for name, p in loaded.parameters.items()} == {
        "Time": "s",
        "Нагрузка, кН": "кН",
        "Мост 1.T": "мВ/В",
        "sine": "",
    }
    assert_bit_equal(loaded.raw["Мост 1.T"], working.df["Мост 1.T"])


def test_units_row_without_a_time_column(tmp_path: Path) -> None:
    project = Project(pd.DataFrame({"x": [1.0, 2.0]}), ProjectMeta(sample_rate_hz=2.0))
    path = tmp_path / "out.csv"
    export_csv(compute(project), path, time_column=None, units={"x": "мм"})
    assert path.read_text(encoding=ENCODING).splitlines()[:2] == ["Time;x", "s;мм"]
    with pytest.raises(ExportError, match="Units with line breaks"):
        export_csv(compute(project), path, time_column=None, units={"x": "a\nb"})


def test_time_range_limits_the_rows(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    project = flight_project(flight_data_factory)
    project.apply(CutRange(1.0, 1.25))  # non-uniform time
    working = compute(project)
    path = tmp_path / "out.csv"
    export_csv(working, path, time_column="Time", t_range=(0.5, 1.5))
    back = read_back(path, "Time")
    rows = (working.time >= 0.5) & (working.time < 1.5)
    assert_bit_equal(back["Time"], working.time[rows])
    assert_bit_equal(back["Мост 1.T"], working.df["Мост 1.T"].to_numpy()[rows])  # NaN gap included


def test_bad_options_are_refused(flight_data_factory: "FlightDataFactory", tmp_path: Path) -> None:
    working = compute(flight_project(flight_data_factory))
    path = tmp_path / "out.csv"
    path.write_text("keep", encoding="utf-8")
    with pytest.raises(ExportError, match="Unknown delimiter"):
        export_csv(working, path, time_column="Time", delimiter="|")
    with pytest.raises(ExportError, match="Unknown decimal separator"):
        export_csv(working, path, time_column="Time", decimal=";")
    with pytest.raises(ExportError, match="both be a comma"):
        export_csv(working, path, time_column="Time", delimiter=",", decimal=",")
    with pytest.raises(ExportError, match="no samples"):
        export_csv(working, path, time_column="Time", t_range=(100.0, 200.0))
    with pytest.raises(ExportError):
        export_csv(working, path, time_column="Time", t_range=(2.0, 1.0))
    assert path.read_text(encoding="utf-8") == "keep"


def test_export_of_empty_data_with_options(tmp_path: Path) -> None:
    project = Project(pd.DataFrame({"t": np.empty(0), "x": np.empty(0)}), ProjectMeta(time_column="t"))
    path = tmp_path / "out.csv"
    export_csv(compute(project), path, time_column="t", delimiter="\t", decimal=",", units={})
    assert path.read_text(encoding=ENCODING) == "t\tx\ns\t\n"
