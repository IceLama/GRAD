import io
import json
import struct
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from grad.core import fileformat
from grad.core.calibration import CalibrationResult, Coefficient, Provenance, fit
from grad.core.errors import GradError, GradFileError, ProjectFileError, UnsupportedVersionError
from grad.core.fileformat import JSON_ENTRY, RAW_ENTRY, SCHEMA_VERSION, load, save
from grad.core.formulas import Formula, FormulaSet
from grad.core.operations import (
    Crop,
    CutMode,
    CutRange,
    Interpolate,
    InterpolationMethod,
    ShiftSamples,
    ZeroOffset,
)
from grad.core.pipeline import compute
from grad.core.project import ParameterMeta, ParameterSource, Project, ProjectMeta

if TYPE_CHECKING:
    from conftest import FlightDataFactory

ODD_NAMES = {
    "time": "Время, с",
    "sine": "sine.amp 1",
    "noise": "__index_level_0__",
    "load": "Нагрузка, кН",
    "bridge_1": "Мост 1.T",
    "bridge_2": "Unnamed: 0",
}


def bits(value: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", value))[0]


def assert_bit_exact(actual: pd.DataFrame, expected: pd.DataFrame) -> None:
    assert list(actual.columns) == list(expected.columns)
    assert all(dtype == np.float64 for dtype in actual.dtypes)
    for name in expected.columns:
        a = actual[name].to_numpy().view(np.uint64)
        e = expected[name].to_numpy().view(np.uint64)
        assert np.array_equal(a, e), name


def small_calibration() -> CalibrationResult:
    return CalibrationResult(
        target="Мост 1.T",
        regressors=("Time",),
        intercept=True,
        t_range=(0.0, 1.0),
        coefficients=(
            Coefficient("Time", 1.5, 0.1, (1.2, 1.8)),
            Coefficient(None, -0.25, 0.01, (-0.3, -0.2)),
        ),
        r_squared=0.99,
        adj_r_squared=0.98,
        residual_std=0.05,
        max_abs_residual=0.1,
        reduced_error_pct=4.0,
        condition_number=3.0,
        n_used=12,
        n_dropped=1,
        warnings=("too_few_points",),
        timestamp=datetime(2026, 12, 11, 2, 0, tzinfo=UTC),
        provenance=Provenance(2, ("полёт.csv",)),
    )


def make_project(**kwargs: Any) -> Project:
    data = pd.DataFrame({"Time": [0.0, 0.5, 1.0], "Мост 1.T": [1.0, np.nan, -2.5]})
    return Project(data, ProjectMeta(title="Полёт", time_column="Time", sample_rate_hz=2.0), **kwargs)


def read_entries(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def write_entries(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)


def edit_json(path: Path, edit: Callable[[dict[str, Any]], None]) -> None:
    entries = read_entries(path)
    document = json.loads(entries[JSON_ENTRY])
    edit(document)
    entries[JSON_ENTRY] = json.dumps(document, ensure_ascii=False).encode("utf-8")
    write_entries(path, entries)


def parquet_bytes(table: pa.Table) -> bytes:
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    return buffer.getvalue()


# --- round trip --------------------------------------------------------------------------------------------


def test_round_trip_is_bit_exact(tmp_path: Path) -> None:
    special = np.array(
        [
            0.0,
            -0.0,
            np.inf,
            -np.inf,
            np.nan,
            bits(0xFFF8000000000000),  # negative quiet NaN
            bits(0x7FF8000000000123),  # NaN with payload
            bits(0x7FF0000000000001),  # signalling NaN
            5e-324,  # smallest subnormal
            2.2250738585072014e-308,
            1.7976931348623157e308,
            0.1,
            1 / 3,
        ]
    )
    rng = np.random.default_rng(42)
    random_bits = rng.integers(0, 2**64, size=10_000, dtype=np.uint64).view(np.float64)
    data = pd.DataFrame(
        {
            "special": np.resize(special, len(random_bits)),
            "random bits": random_bits,
            "Мост 1.T": rng.normal(size=len(random_bits)),
        }
    )
    save(Project(data), tmp_path / "p.gradproj")
    assert_bit_exact(load(tmp_path / "p.gradproj").raw, data)


def test_round_trip_keeps_metadata_and_odd_names(
    tmp_path: Path, flight_data_factory: "FlightDataFactory"
) -> None:
    flight = flight_data_factory(duration=3.0, nan_gaps=[(1.0, 1.5)], names=ODD_NAMES)
    created = datetime(2025, 3, 1, 9, 30, 15, 123456, tzinfo=UTC)
    meta = ProjectMeta(
        title="Полёт №7: «режим 2»",
        created=created,
        modified=created,
        sample_rate_hz=flight.fs,
        time_column="Время, с",
        source_files=("C:/Данные/полёт 7.txt", "b.csv"),
        notes='Многострочная\nзаметка; с разделителями, «кавычками» и "quotes"',
    )
    parameters = {
        "Нагрузка, кН": ParameterMeta("Нагрузка, кН", unit="кН", description="Сила на штоке"),
        "Мост 1.T": ParameterMeta("Мост 1.T", unit="мВ/В"),
    }
    project = Project(flight.data, meta, parameters)
    path = tmp_path / "полёт 7.v2.gradproj"

    save(project, path)
    loaded = load(path)

    assert_bit_exact(loaded.raw, flight.data)
    assert loaded.meta == project.meta
    assert loaded.meta.created == created
    assert loaded.meta.modified == project.meta.modified
    assert dict(loaded.parameters) == dict(project.parameters)
    assert list(loaded.parameters) == list(flight.data.columns)
    assert np.array_equal(loaded.time(), project.time())


@pytest.mark.parametrize(
    "origin",
    [
        datetime(2026, 5, 1),
        datetime(2026, 5, 1, tzinfo=timezone(timedelta(hours=3))),
        datetime(2026, 5, 1, 0, 0, 0, 250000, tzinfo=UTC),
    ],
)
def test_time_origin_round_trip(tmp_path: Path, origin: datetime) -> None:
    project = make_project()
    project.update_meta(time_origin=origin)
    save(project, tmp_path / "p.gradproj")

    loaded = load(tmp_path / "p.gradproj")
    assert loaded.meta.time_origin == origin
    assert loaded.meta.time_origin is not None
    assert loaded.meta.time_origin.tzinfo == origin.tzinfo


def test_file_without_time_origin_opens(tmp_path: Path) -> None:
    # Files written before the key existed have no time origin.
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d["meta"].pop("time_origin"))
    assert load(path).meta.time_origin is None
    edit_json(path, lambda d: d["meta"].update(time_origin=None))
    assert load(path).meta.time_origin is None


def test_clock_time_round_trip(tmp_path: Path) -> None:
    project = make_project()
    project.update_meta(clock_time=True)
    save(project, tmp_path / "p.gradproj")
    assert load(tmp_path / "p.gradproj").meta.clock_time is True
    assert json.loads(read_entries(tmp_path / "p.gradproj")[JSON_ENTRY])["meta"]["clock_time"] is True


def test_file_without_clock_time_opens_as_seconds(tmp_path: Path) -> None:
    # Files written before the key existed hold seconds.
    path = tmp_path / "p.gradproj"
    project = make_project()
    project.update_meta(clock_time=True)
    save(project, path)
    edit_json(path, lambda d: d["meta"].pop("clock_time"))
    loaded = load(path)
    assert loaded.meta.clock_time is False
    assert "clock_time" not in loaded.meta.extra


def test_save_marks_clean_and_updates_modified(tmp_path: Path) -> None:
    # Start from a fixed past time: the system clock may not advance between creating and saving the
    # project (its resolution on Windows is coarse), so comparing two `now()` readings would be flaky.
    past = datetime(2025, 1, 1, tzinfo=UTC)
    data = pd.DataFrame({"Time": [0.0, 0.5, 1.0], "Мост 1.T": [1.0, np.nan, -2.5]})
    project = Project(data, ProjectMeta(title="Полёт", created=past, modified=past, time_column="Time"))
    changes: list[str] = []
    project.subscribe(lambda change: changes.append(change))

    started = datetime.now(UTC)
    save(project, tmp_path / "p.gradproj")
    finished = datetime.now(UTC)

    assert not project.dirty
    assert changes == ["saved"]
    assert started <= project.meta.modified <= finished
    assert project.meta.created == past
    loaded = load(tmp_path / "p.gradproj")
    assert not loaded.dirty
    assert loaded.meta.modified == project.meta.modified


def test_formulas_journal_and_calibrations_round_trip(tmp_path: Path) -> None:
    project = make_project(
        formulas={"Мост 1.T_h": "`Мост 1.T` - 1"},
        parameters={"Мост 1.T_h": ParameterMeta("Мост 1.T_h", unit="мВ/В", source=ParameterSource.DERIVED)},
        journal=[ShiftSamples(["Мост 1.T"], 1), CutRange(0.25, 0.75, CutMode.SPLICE)],
        calibrations=[small_calibration()],
    )
    save(project, tmp_path / "p.gradproj")
    loaded = load(tmp_path / "p.gradproj")
    assert loaded.formulas == project.formulas
    assert loaded.parameters["Мост 1.T_h"] == project.parameters["Мост 1.T_h"]
    assert loaded.journal == project.journal
    assert loaded.calibrations == project.calibrations


def test_fitted_calibrations_round_trip(tmp_path: Path, flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=32.0, duration=20.0, names=ODD_NAMES, nan_gaps=[(2.0, 3.0)])
    project = Project(flight.data, ProjectMeta(time_column=flight.time, source_files=("полёт 1.csv",)))
    project.apply(Crop(1.0, 18.0))
    working = compute(project)
    load_name, bridge_1, bridge_2 = ODD_NAMES["load"], ODD_NAMES["bridge_1"], ODD_NAMES["bridge_2"]
    provenance = Provenance.of(project)
    project.add_calibration(fit(working, bridge_1, [load_name], (2.5, 15.0), provenance=provenance))
    project.add_calibration(
        fit(working, load_name, [bridge_1, bridge_2], intercept=False, provenance=provenance)
    )

    save(project, tmp_path / "p.gradproj")
    loaded = load(tmp_path / "p.gradproj")
    assert loaded.calibrations == project.calibrations
    assert loaded.calibrations[1].provenance == Provenance(1, ("полёт 1.csv",))


def test_journal_round_trips_through_project_json(
    tmp_path: Path, flight_data_factory: "FlightDataFactory"
) -> None:
    flight = flight_data_factory(
        fs=32.0,
        duration=3.0,
        names={"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge 2 (raw).v"},
        nan_gaps=[(0.5, 0.75)],
    )
    project = Project(flight.data, ProjectMeta(time_column=flight.time))
    for op in [
        ShiftSamples(["Мост 1.T", "bridge 2 (raw).v"], 2),
        ZeroOffset("Нагрузка, кН", 0.1, 0.3),
        Interpolate(None, InterpolationMethod.NEAREST),
        CutRange(1.0, 1.5, CutMode.SPLICE),
        Crop(0.25, 2.0),
        CutRange(1.1, 1.3),
    ]:
        project.apply(op)
    project.undo()
    path = tmp_path / "журнал.gradproj"
    save(project, path)

    loaded = load(path)
    assert loaded.journal == project.journal
    assert loaded.redo_journal == ()  # the redo list is not saved
    expected, actual = compute(project), compute(loaded)
    pd.testing.assert_frame_equal(actual.df, expected.df, check_exact=True)
    assert actual.time.tolist() == expected.time.tolist()
    assert actual.log == expected.log

    journal = json.loads(read_entries(path)[JSON_ENTRY])["journal"]
    assert [entry["op"] for entry in journal] == [
        "shift_samples",
        "zero_offset",
        "interpolate",
        "cut_range",
        "crop",
    ]
    assert journal[1]["value"] == project.journal[1].to_dict()["value"]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"op": "time_shift", "seconds": 0.25}, "journal entry 1: Unknown operation 'time_shift'"),
        ("crop", "journal entry 1: An operation must be a JSON object"),
        ({"op": "crop", "t_start": 0}, "journal entry 1: Operation 'crop' lacks field"),
        ({"op": "crop", "t_start": 2, "t_end": 1}, "journal entry 1: Operation 'crop' is invalid"),
    ],
)
def test_invalid_journal_entries(tmp_path: Path, entry: Any, message: str) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d.update(journal=[entry, {"op": "crop", "t_start": 0, "t_end": 1}]))
    with pytest.raises(ProjectFileError, match=message):
        load(path)


@pytest.mark.parametrize(
    "data",
    [
        pd.DataFrame(),
        pd.DataFrame({"a": np.array([], dtype=np.float64), "б в.г": np.array([], dtype=np.float64)}),
        pd.DataFrame(np.arange(60.0).reshape(2, 30), columns=[f"канал {i}.x" for i in range(30)]),
        pd.DataFrame({"only NaN": [np.nan, np.nan]}),
    ],
    ids=["no-columns", "no-rows", "more-columns-than-rows", "all-nan"],
)
def test_round_trip_edge_shapes(tmp_path: Path, data: pd.DataFrame) -> None:
    save(Project(data), tmp_path / "p.gradproj")
    loaded = load(tmp_path / "p.gradproj")
    assert loaded.raw_columns == tuple(data.columns)
    assert loaded.n_rows == len(data)
    assert_bit_exact(loaded.raw, data)


def test_archive_layout(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)

    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        assert sorted(i.filename for i in infos) == [JSON_ENTRY, RAW_ENTRY]
        assert all(i.compress_type == zipfile.ZIP_STORED for i in infos)
        document = json.loads(archive.read(JSON_ENTRY).decode("utf-8"))
        table = pq.read_table(io.BytesIO(archive.read(RAW_ENTRY)))

    assert document["schema_version"] == SCHEMA_VERSION == 1
    assert set(document) == {"schema_version", "meta", "parameters", "formulas", "journal", "calibrations"}
    assert document["meta"]["title"] == "Полёт"
    assert [p["name"] for p in document["parameters"]] == ["Time", "Мост 1.T"]
    assert table.column_names == ["Time", "Мост 1.T"]
    assert all(f.type == pa.float64() for f in table.schema)
    assert list(tmp_path.iterdir()) == [path]  # no temporary file left


def test_unknown_keys_survive_round_trip(tmp_path: Path) -> None:
    first, second = tmp_path / "a.gradproj", tmp_path / "b.gradproj"
    save(make_project(calibrations=[small_calibration()]), first)

    def add_unknown(document: dict[str, Any]) -> None:
        document["future_feature"] = {"enabled": True, "items": [1, "два", None]}
        document["meta"]["aircraft"] = "Ил-114"
        document["parameters"][1]["color"] = "#ff0000"
        document["calibrations"][0]["model"] = "ols"
        document["calibrations"][0]["coefficients"][1]["p_value"] = 0.01

    edit_json(first, add_unknown)
    loaded = load(first)
    assert loaded.extra == {"future_feature": {"enabled": True, "items": [1, "два", None]}}
    assert loaded.meta.extra == {"aircraft": "Ил-114"}
    assert loaded.parameters["Мост 1.T"].extra == {"color": "#ff0000"}
    assert loaded.calibrations[0].extra == {"model": "ols"}

    save(loaded, second)
    document = json.loads(read_entries(second)[JSON_ENTRY])
    assert document["future_feature"] == {"enabled": True, "items": [1, "два", None]}
    assert document["meta"]["aircraft"] == "Ил-114"
    assert document["parameters"][1]["color"] == "#ff0000"
    assert document["calibrations"][0]["model"] == "ols"
    assert document["calibrations"][0]["coefficients"][1]["p_value"] == 0.01


def test_save_overwrites_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    project = make_project()
    save(project, path)
    project.update_meta(title="Второе имя")
    save(project, path)
    assert load(path).meta.title == "Второе имя"
    assert list(tmp_path.iterdir()) == [path]


# --- failed writes -----------------------------------------------------------------------------------------


@pytest.fixture
def existing(tmp_path: Path) -> tuple[Path, bytes]:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    return path, path.read_bytes()


def test_failed_write_leaves_old_file_intact(
    existing: tuple[Path, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, old_bytes = existing

    def disk_full(table: pa.Table, where: Any, **kwargs: Any) -> None:
        where.write(b"PAR1 partial data")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fileformat.pq, "write_table", disk_full)
    project = make_project()
    modified_before = project.meta.modified

    with pytest.raises(GradFileError, match="No space left on device") as info:
        save(project, path)

    assert isinstance(info.value.__cause__, OSError)
    assert info.value.path == path
    assert path.read_bytes() == old_bytes
    assert list(path.parent.iterdir()) == [path]
    assert project.dirty
    assert project.meta.modified == modified_before


def test_failed_replace_leaves_old_file_intact(
    existing: tuple[Path, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, old_bytes = existing

    def locked(src: Any, dst: Any) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(fileformat.os, "replace", locked)
    with pytest.raises(GradFileError, match="Permission denied"):
        save(make_project(), path)
    assert path.read_bytes() == old_bytes
    assert list(path.parent.iterdir()) == [path]


def test_unexpected_error_still_cleans_up(
    existing: tuple[Path, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, old_bytes = existing

    def bug(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(fileformat.pq, "write_table", bug)
    with pytest.raises(RuntimeError, match="bug"):
        save(make_project(), path)
    assert path.read_bytes() == old_bytes
    assert list(path.parent.iterdir()) == [path]


def test_save_to_missing_folder_or_directory(tmp_path: Path) -> None:
    with pytest.raises(GradFileError):
        save(make_project(), tmp_path / "нет такой папки" / "p.gradproj")
    folder = tmp_path / "folder.gradproj"
    folder.mkdir()
    with pytest.raises(GradFileError):
        save(make_project(), folder)
    assert list(folder.iterdir()) == []


# --- damaged and foreign files -----------------------------------------------------------------------------


def test_newer_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d.update(schema_version=SCHEMA_VERSION + 1))

    with pytest.raises(UnsupportedVersionError) as info:
        load(path)
    assert info.value.found == 2
    assert info.value.supported == 1
    assert isinstance(info.value, ProjectFileError)
    assert isinstance(info.value, GradError)
    assert "newer GRAD" in str(info.value)


def test_newer_schema_version_is_reported_before_layout_problems(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    write_entries(path, {JSON_ENTRY: json.dumps({"schema_version": 7, "everything": "else"}).encode()})
    with pytest.raises(UnsupportedVersionError):
        load(path)


@pytest.mark.parametrize("version", [None, 0, -1, "1", 1.0, True])
def test_bad_schema_version(tmp_path: Path, version: object) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d.update(schema_version=version))
    with pytest.raises(ProjectFileError, match="schema_version"):
        load(path)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(GradFileError) as info:
        load(tmp_path / "нет.gradproj")
    assert not isinstance(info.value, ProjectFileError)


def test_not_a_zip(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    path.write_text("Time;x\n0;1\n", encoding="utf-8")
    with pytest.raises(ProjectFileError, match="not a ZIP"):
        load(path)


@pytest.mark.parametrize("missing", [JSON_ENTRY, RAW_ENTRY])
def test_missing_entry(tmp_path: Path, missing: str) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    entries = read_entries(path)
    del entries[missing]
    write_entries(path, entries)
    with pytest.raises(ProjectFileError, match=f"no {missing}"):
        load(path)


@pytest.mark.parametrize(
    "content",
    [b"{not json", b"[1, 2]", b'{"schema_version": 1, "x": NaN}', b"\xff\xfe\x00"],
    ids=["syntax", "array", "nan-constant", "not-utf8"],
)
def test_bad_json(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    entries = read_entries(path)
    entries[JSON_ENTRY] = content
    write_entries(path, entries)
    with pytest.raises(ProjectFileError, match=JSON_ENTRY):
        load(path)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda d: d["meta"].update(time_column="Нет такого"), "Time column"),
        (lambda d: d["meta"].update(created="вчера"), "ISO 8601"),
        (lambda d: d["meta"].update(created="2026-01-01T10:00:00"), "time zone"),
        (lambda d: d["meta"].update(time_origin="позавчера"), "ISO 8601"),
        (lambda d: d["meta"].update(time_origin=20260501), "'time_origin' must be a JSON string"),
        (lambda d: d["meta"].update(clock_time="да"), "'clock_time' must be a JSON boolean"),
        (lambda d: d["meta"].update(clock_time=1), "'clock_time' must be a JSON boolean"),
        (lambda d: d["meta"].update(clock_time=True, time_column=None), "clock time"),
        (lambda d: d["meta"].update(sample_rate_hz=-1), "Sample rate"),
        (lambda d: d["parameters"].append({"name": "призрак"}), "neither raw columns"),
        (lambda d: d["parameters"].append(dict(d["parameters"][0])), "listed twice"),
        (lambda d: d["parameters"].append("Time"), "JSON object"),
        (lambda d: d.update(formulas={"Time": "1"}), "overwrite a raw parameter"),
        (lambda d: d.pop("journal"), "'journal' is missing"),
        (lambda d: d.update(calibrations={}), "'calibrations' must be a JSON array"),
        (lambda d: d.update(calibrations=["К1"]), "calibration 1: Calibration must be a JSON object"),
        (
            lambda d: d.update(calibrations=[small_calibration().to_dict(), {"target": "Мост 1.T"}]),
            "calibration 2: Calibration: 'timestamp' is missing",
        ),
    ],
)
def test_inconsistent_json(tmp_path: Path, edit: Callable[[dict[str, Any]], None], message: str) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, edit)
    with pytest.raises(ProjectFileError, match=message):
        load(path)


def test_non_float_parquet_column(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    entries = read_entries(path)
    entries[RAW_ENTRY] = parquet_bytes(pa.table({"Time": [0, 1, 2], "Мост 1.T": [1.0, 2.0, 3.0]}))
    write_entries(path, entries)
    with pytest.raises(ProjectFileError, match="'Time' in raw.parquet is int64"):
        load(path)


def test_repeated_parquet_columns(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    entries = read_entries(path)
    table = pa.Table.from_arrays([pa.array([1.0]), pa.array([2.0])], names=["Time", "Time"])
    entries[RAW_ENTRY] = parquet_bytes(table)
    write_entries(path, entries)
    with pytest.raises(ProjectFileError, match="repeated column names"):
        load(path)


def test_damaged_parquet(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    entries = read_entries(path)
    entries[RAW_ENTRY] = entries[RAW_ENTRY][: len(entries[RAW_ENTRY]) // 2]
    write_entries(path, entries)
    with pytest.raises(ProjectFileError, match="damaged"):
        load(path)


def test_columns_missing_from_json_get_default_parameters(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d.update(parameters=[]))
    assert load(path).parameters["Мост 1.T"] == ParameterMeta("Мост 1.T")


# --- formulas ---------------------------------------------------------------------------------------------


def test_legacy_and_broken_formulas_round_trip(tmp_path: Path) -> None:
    legacy_text = "data.loc[:, 'L'] = np.where(data['Time'] > 0, 1, data['L'])"
    formulas = FormulaSet(
        [Formula("L", legacy_text, legacy=True), Formula("h", "`Мост 1.T` * 2"), Formula("bad", "foo(")]
    )
    project = make_project(formulas=formulas)
    path = tmp_path / "p.gradproj"
    save(project, path)

    document = json.loads(read_entries(path)[JSON_ENTRY])
    assert document["formulas"] == {"L": {"legacy": legacy_text}, "h": "`Мост 1.T` * 2", "bad": "foo("}
    loaded = load(path)
    assert loaded.formulas == project.formulas
    assert loaded.formulas["L"].legacy
    working = compute(loaded)
    assert working.df["h"].tolist()[0] == 2.0
    assert list(working.formula_errors) == ["L", "bad"]


@pytest.mark.parametrize("value", [1, None, ["x"], {"legacy": 1}, {"legacy": "x", "note": "y"}, {}])
def test_malformed_formula_entries_are_refused(tmp_path: Path, value: object) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d.update(formulas={"h": value}))
    with pytest.raises(ProjectFileError, match="formula 'h' must be a string or"):
        load(path)


def test_formula_without_a_name_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "p.gradproj"
    save(make_project(), path)
    edit_json(path, lambda d: d.update(formulas={"": "1"}))
    with pytest.raises(ProjectFileError, match="formula '': a formula needs a parameter name"):
        load(path)
