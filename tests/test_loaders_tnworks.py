from pathlib import Path

import numpy as np
import pytest

from grad.core.errors import (
    LengthMismatchError,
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
from grad.core.loaders.tnworks import (
    HeaderMode,
    TnworksLoader,
    TnworksOptions,
    load_tnworks,
    preview_tnworks,
)

UTF8 = TnworksOptions(encoding=Encoding.UTF8, sample_rate_hz=128.0)


def write(folder: Path, name: str, lines: list[str], encoding: str = "utf-8") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(("\n".join(lines) + "\n").encode(encoding))
    return path


def codes(warnings: tuple) -> list[WarningCode]:
    return [w.code for w in warnings]


# --- required scenarios ---------------------------------------------------------------------------------


def test_files_with_a_header(tmp_path: Path) -> None:
    folder = tmp_path / "Полёт 7"
    a = write(folder, "Нагрузка.txt", ["Нагрузка на шток, кН", "1.5", "2.5", "-3e-2"], "cp1251")
    b = write(folder, "Мост 1.T.txt", ["Мост 1 (передний)", "0.125", "0", "-0"], "cp1251")
    options = TnworksOptions(encoding=Encoding.CP1251, sample_rate_hz=128.0)

    preview = preview_tnworks([a, b], options)
    assert preview.options.header is HeaderMode.PRESENT
    assert preview.options.decimal is DecimalSeparator.POINT
    assert preview.warnings == ()
    assert list(preview.head.columns) == ["Нагрузка", "Мост 1.T"]
    assert preview.lines == ("Нагрузка на шток, кН", "1.5", "2.5", "-3e-2")

    project = load_tnworks([a, b], options)
    assert project.raw_columns == ("Нагрузка", "Мост 1.T")
    assert project.raw["Нагрузка"].tolist() == [1.5, 2.5, -0.03]
    assert np.signbit(project.raw["Мост 1.T"].to_numpy()[2])
    assert project.parameters["Нагрузка"].description == "Нагрузка на шток, кН"
    assert project.parameters["Мост 1.T"].description == "Мост 1 (передний)"
    assert project.meta.title == "Полёт 7"
    assert project.meta.sample_rate_hz == 128.0
    assert project.meta.time_column is None
    assert project.meta.source_files == (str(a), str(b))
    assert project.time().tolist() == [0.0, 1 / 128, 2 / 128]


def test_files_without_a_header(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["1", "2", "3"])
    b = write(tmp_path, "b.txt", ["4.5", "NaN", "6"])

    preview = preview_tnworks([a, b], UTF8)
    assert preview.options.header is HeaderMode.ABSENT
    project = load_tnworks([a, b], UTF8)
    assert project.raw["a"].tolist() == [1.0, 2.0, 3.0]
    assert np.isnan(project.raw["b"].to_numpy()[1])
    assert project.parameters["a"].description == ""


def test_unequal_lengths_are_an_error_listing_each_file(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["1", "2", "3", "4"])
    b = write(tmp_path, "b.txt", ["Мост", "1", "2"])
    c = write(tmp_path, "c.txt", ["1", "2", "3", "4"])

    preview = preview_tnworks([a, b, c], UTF8)
    assert codes(preview.warnings) == [WarningCode.LENGTH_MISMATCH]
    assert "a.txt: 4, b.txt: 2, c.txt: 4" in preview.warnings[0].message
    # The shorter file is padded with NaN in the preview only.
    assert len(preview.head) == 4
    assert np.isnan(preview.head["b"].to_numpy()[2:]).all()

    with pytest.raises(LengthMismatchError, match="a.txt: 4, b.txt: 2, c.txt: 4") as info:
        load_tnworks([a, b, c], UTF8)
    assert info.value.lengths == {"a.txt": 4, "b.txt": 2, "c.txt": 4}


def test_unequal_lengths_cut_to_the_shortest_when_asked(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["1", "2", "3", "4"])
    b = write(tmp_path, "b.txt", ["1", "2"])
    options = TnworksOptions(encoding=Encoding.UTF8, sample_rate_hz=10.0, truncate_to_shortest=True)

    preview = preview_tnworks([a, b], options)
    assert codes(preview.warnings) == [WarningCode.LENGTH_TRUNCATED]
    assert preview.warnings[0].count == 2

    project = load_tnworks([a, b], options)
    assert project.n_rows == 2
    assert project.raw["a"].tolist() == [1.0, 2.0]


# --- header detection -----------------------------------------------------------------------------------


def test_header_mode_can_be_forced(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["100", "1", "2"])
    present = TnworksOptions(encoding=Encoding.UTF8, header=HeaderMode.PRESENT, sample_rate_hz=1.0)
    project = load_tnworks(a, present)
    assert project.raw["a"].tolist() == [1.0, 2.0]
    assert project.parameters["a"].description == "100"

    b = write(tmp_path, "b.txt", ["Время", "1"])
    absent = TnworksOptions(encoding=Encoding.UTF8, header=HeaderMode.ABSENT, sample_rate_hz=1.0)
    with pytest.raises(NonNumericDataError, match="'b'.*line 1: 'Время'"):
        load_tnworks(b, absent)


def test_auto_header_may_differ_between_files(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["Канал A", "1", "2"])
    b = write(tmp_path, "b.txt", ["3", "4"])
    preview = preview_tnworks([a, b], UTF8)
    assert preview.options.header is HeaderMode.AUTO
    project = load_tnworks([a, b], UTF8)
    assert project.raw.to_dict("list") == {"a": [1.0, 2.0], "b": [3.0, 4.0]}


def test_a_missing_value_token_on_the_first_line_is_not_a_header(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["NaN", "1"])
    project = load_tnworks(a, UTF8)
    assert np.isnan(project.raw["a"].to_numpy()[0]) and project.n_rows == 2


def test_blank_lines_are_skipped_and_line_numbers_kept(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["Заголовок", "", "1", "  ", "x", "3"])
    with pytest.raises(NonNumericDataError) as info:
        load_tnworks(a, UTF8)
    assert info.value.samples["a"] == ((5, "x"),)


# --- values ---------------------------------------------------------------------------------------------


def test_comma_decimal_is_detected(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["1,5", "-2,25e-1", "3"])
    preview = preview_tnworks(a, UTF8)
    assert preview.options.decimal is DecimalSeparator.COMMA
    assert load_tnworks(a, UTF8).raw["a"].tolist() == [1.5, -0.225, 3.0]


def test_values_are_parsed_bit_exactly(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    values = rng.normal(size=2000) * 10.0 ** rng.integers(-300, 300, 2000)
    a = write(tmp_path, "a.txt", [repr(float(v)) for v in values])
    loaded = load_tnworks(a, UTF8).raw["a"].to_numpy()
    assert np.array_equal(loaded.view(np.uint64), values.view(np.uint64))


def test_values_that_are_not_numbers(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["1", "OK", "3", "1 2"])
    b = write(tmp_path, "b.txt", ["1", "2", "3", "4"])

    preview = preview_tnworks([a, b], UTF8)
    (warning,) = preview.warnings
    assert warning.code is WarningCode.NON_NUMERIC
    assert warning.samples == (BadValue(2, "OK"), BadValue(4, "1 2"))
    assert preview.columns == {"a": ColumnKind.NON_NUMERIC, "b": ColumnKind.NUMERIC}

    with pytest.raises(NonNumericDataError, match="a.txt") as info:
        load_tnworks([a, b], UTF8)
    assert info.value.counts == {"a": 2}

    as_nan = load_tnworks(
        [a, b], TnworksOptions(encoding=Encoding.UTF8, sample_rate_hz=1.0, non_numeric=NonNumericPolicy.NAN)
    )
    assert np.isnan(as_nan.raw["a"].to_numpy()[[1, 3]]).all()
    dropped = load_tnworks(
        [a, b], TnworksOptions(encoding=Encoding.UTF8, sample_rate_hz=1.0, non_numeric=NonNumericPolicy.DROP)
    )
    assert dropped.raw_columns == ("b",)


def test_empty_file_warns(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["NaN", "", "nan"])
    preview = preview_tnworks(a, UTF8)
    assert codes(preview.warnings) == [WarningCode.EMPTY_COLUMN]


# --- shapes and names -----------------------------------------------------------------------------------


def test_more_files_than_values(tmp_path: Path) -> None:
    paths = [write(tmp_path, f"Канал {i}.v.txt", [str(i), str(-i)]) for i in range(30)]
    project = load_tnworks(paths, UTF8)
    assert project.raw_columns == tuple(f"Канал {i}.v" for i in range(30))
    assert project.n_rows == 2


def test_header_only_files_give_an_empty_range(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["Нагрузка"])
    b = write(tmp_path, "b.txt", ["Мост"])
    project = load_tnworks([a, b], UTF8)
    assert project.n_rows == 0
    assert project.raw_columns == ("a", "b")


def test_same_stem_in_two_folders_is_rejected(tmp_path: Path) -> None:
    a = write(tmp_path / "1", "Мост.txt", ["1"])
    b = write(tmp_path / "2", "Мост.txt", ["1"])
    with pytest.raises(SourceFormatError, match="both become parameter 'Мост'"):
        preview_tnworks([a, b], UTF8)


def test_preview_shows_only_the_first_rows(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["Канал", *map(str, range(1000))])
    preview = preview_tnworks(a, UTF8, n_rows=5)
    assert preview.head["a"].tolist() == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert preview.lines == ("Канал", "0", "1", "2", "3", "4")


# --- options and errors ---------------------------------------------------------------------------------


def test_sample_rate_is_required(tmp_path: Path) -> None:
    a = write(tmp_path, "a.txt", ["1", "2"])
    options = TnworksOptions(encoding=Encoding.UTF8)
    assert codes(preview_tnworks(a, options).warnings) == [WarningCode.NO_SAMPLE_RATE]
    with pytest.raises(TimeBaseError, match="sample rate"):
        load_tnworks(a, options)


def test_encoding_must_be_explicit_and_right(tmp_path: Path) -> None:
    with pytest.raises(LoaderOptionsError, match="Choose the encoding"):
        TnworksOptions(encoding=Encoding.AUTO)
    a = write(tmp_path, "a.txt", ["Нагрузка", "1"], "cp1251")
    with pytest.raises(SourceFormatError, match="not valid utf-8"):
        load_tnworks(a, UTF8)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"encoding": "latin-1"}, "Unknown encoding"),
        ({"encoding": "utf-8", "header": "maybe"}, "Unknown header mode"),
        ({"encoding": "utf-8", "decimal": ";"}, "Unknown decimal separator"),
        ({"encoding": "utf-8", "truncate_to_shortest": "yes"}, "true or false"),
        ({"encoding": "utf-8", "sample_rate_hz": -5}, "Sample rate"),
    ],
)
def test_options_are_validated(kwargs: dict, message: str) -> None:
    with pytest.raises(LoaderOptionsError, match=message):
        TnworksOptions(**kwargs)


def test_tnworks_loader_implements_the_loader_protocol(tmp_path: Path) -> None:
    loader: Loader[TnworksOptions] = TnworksLoader()
    a = write(tmp_path, "a.txt", ["1", "2"])
    preview = loader.preview(a, UTF8)
    assert loader.load([a], preview.options).raw_columns == ("a",)
