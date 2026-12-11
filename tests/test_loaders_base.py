from pathlib import Path

import numpy as np
import pytest

from grad.core.errors import GradError, GradFileError, LoaderOptionsError, SourceFormatError
from grad.core.loaders.base import (
    MAX_SAMPLES,
    BadValue,
    DecimalSeparator,
    Encoding,
    NonNumericPolicy,
    WarningCode,
    as_paths,
    build_project,
    check_n_rows,
    check_row,
    check_sample_rate,
    check_time,
    coerce_enum,
    decode,
    estimate_sample_rate,
    number_pattern,
    parse_numbers,
    peek_lines,
    read_bytes,
    resolve_sample_rate,
    samples_of,
    split_lines,
)
from grad.core.project import ParameterMeta

CYRILLIC_HEADER = "Время, с;Нагрузка на шток, кН;Мост 1.T;Угол тангажа, град\n0;1,5;2;3\n"


# --- options --------------------------------------------------------------------------------------------


def test_coerce_enum_accepts_members_and_values() -> None:
    assert coerce_enum(Encoding, "cp1251", "encoding") is Encoding.CP1251
    assert coerce_enum(Encoding, Encoding.KOI8_R, "encoding") is Encoding.KOI8_R
    assert coerce_enum(DecimalSeparator, ",", "decimal") is DecimalSeparator.COMMA


def test_coerce_enum_rejects_unknown_values_listing_the_allowed_ones() -> None:
    with pytest.raises(LoaderOptionsError, match="Unknown encoding 'latin-1'.*'cp866'"):
        coerce_enum(Encoding, "latin-1", "encoding")
    with pytest.raises(GradError):
        coerce_enum(NonNumericPolicy, None, "policy")


@pytest.mark.parametrize("value", [0, 3])
def test_check_row_accepts_non_negative_ints(value: int) -> None:
    assert check_row(value, "Header row", optional=False) == value


@pytest.mark.parametrize("value", [-1, 1.0, "2", True, None])
def test_check_row_rejects_other_values(value: object) -> None:
    with pytest.raises(LoaderOptionsError, match="Header row"):
        check_row(value, "Header row", optional=False)


def test_check_row_optional_accepts_none() -> None:
    assert check_row(None, "Units row", optional=True) is None


def test_check_sample_rate() -> None:
    assert check_sample_rate(None) is None
    assert check_sample_rate(128) == 128.0
    assert isinstance(check_sample_rate(128), float)
    for bad in (0, -1.0, float("nan"), float("inf"), "128", True):
        with pytest.raises(LoaderOptionsError, match="Sample rate"):
            check_sample_rate(bad)


def test_check_n_rows() -> None:
    assert check_n_rows(0) == 0
    for bad in (-1, 2.5, True):
        with pytest.raises(LoaderOptionsError, match="preview rows"):
            check_n_rows(bad)


def test_as_paths(tmp_path: Path) -> None:
    single = tmp_path / "полёт 1.v2.csv"
    assert as_paths(single) == (single,)
    assert as_paths(str(single)) == (single,)
    assert as_paths([single, "b.txt"]) == (single, Path("b.txt"))
    with pytest.raises(LoaderOptionsError, match="No files"):
        as_paths([])


# --- reading text ---------------------------------------------------------------------------------------


def test_read_bytes_whole_file_and_first_lines(tmp_path: Path) -> None:
    path = tmp_path / "f.txt"
    path.write_bytes(b"a\nb\r\nc\nd")
    assert read_bytes(path) == b"a\nb\r\nc\nd"
    assert read_bytes(path, 0) == b""
    assert read_bytes(path, 1) == b"a\n"
    assert read_bytes(path, 2) == b"a\nb\r\n"
    assert read_bytes(path, 3) == b"a\nb\r\nc\n"
    assert read_bytes(path, 10) == b"a\nb\r\nc\nd"


def test_read_bytes_reads_only_the_first_lines_of_a_large_file(tmp_path: Path) -> None:
    path = tmp_path / "big.txt"
    path.write_bytes(b"1.0;2.0\n" * 200_000)
    assert read_bytes(path, 5) == b"1.0;2.0\n" * 5


def test_read_bytes_missing_file(tmp_path: Path) -> None:
    with pytest.raises(GradFileError, match="Could not read") as info:
        read_bytes(tmp_path / "нет.csv")
    assert info.value.path == tmp_path / "нет.csv"


def test_decode_utf8_with_and_without_bom(tmp_path: Path) -> None:
    text = "Время;Мост 1.T\n"
    assert decode(text.encode("utf-8"), Encoding.AUTO, tmp_path) == (text, Encoding.UTF8)
    assert decode(b"\xef\xbb\xbf" + text.encode("utf-8"), Encoding.AUTO, tmp_path) == (text, Encoding.UTF8)
    assert decode(b"\xef\xbb\xbf" + text.encode("utf-8"), Encoding.UTF8, tmp_path) == (text, Encoding.UTF8)
    assert decode(b"Time;a\n", Encoding.AUTO, tmp_path) == ("Time;a\n", Encoding.UTF8)


@pytest.mark.parametrize("encoding", [Encoding.CP1251, Encoding.CP866, Encoding.KOI8_R])
def test_decode_detects_cyrillic_code_pages(tmp_path: Path, encoding: Encoding) -> None:
    data = CYRILLIC_HEADER.encode(encoding.value)
    assert decode(data, Encoding.AUTO, tmp_path) == (CYRILLIC_HEADER, encoding)
    assert decode(data, encoding, tmp_path) == (CYRILLIC_HEADER, encoding)


def test_decode_reports_the_line_that_is_not_valid(tmp_path: Path) -> None:
    data = "a\nb\nВремя\n".encode("cp1251")
    with pytest.raises(SourceFormatError, match="not valid utf-8 text \\(line 3\\)") as info:
        decode(data, Encoding.UTF8, tmp_path / "f.csv")
    assert info.value.line == 3


def test_decode_rejects_binary_files(tmp_path: Path) -> None:
    with pytest.raises(SourceFormatError, match="not a text file"):
        decode(b"PK\x03\x04\x00\x00", Encoding.AUTO, tmp_path / "f.xlsx")


def test_split_lines() -> None:
    assert split_lines("") == []
    assert split_lines("a\nb\r\nc\rd") == ["a", "b", "c", "d"]
    assert split_lines("a\n") == ["a"]
    assert split_lines("a\n\n") == ["a", ""]
    # str.splitlines would also split at these characters.
    assert split_lines("a\x0bb\x1cc d\x85e") == ["a\x0bb\x1cc d\x85e"]


# --- numbers --------------------------------------------------------------------------------------------

NUMBERS = ["0", "-0", "+1", "1.", ".5", "-1.5e-3", "1E+05", "inf", "-Infinity", "  2.25  ", "007"]
NOT_NUMBERS = ["True", "1_000", "0x10", "1.5.2", "1e", "e5", "--1", "1d5", "abc", "1 2", "12:00:00"]


def test_number_pattern_point() -> None:
    pattern = number_pattern(DecimalSeparator.POINT)
    for text in NUMBERS:
        assert pattern.fullmatch(text.strip()), text
    for text in [*NOT_NUMBERS, "1,5"]:
        assert not pattern.fullmatch(text), text


def test_number_pattern_comma() -> None:
    pattern = number_pattern(DecimalSeparator.COMMA)
    assert pattern.fullmatch("-1,5e-3")
    assert pattern.fullmatch(",5")
    assert not pattern.fullmatch("1.5")
    with pytest.raises(ValueError):
        number_pattern(DecimalSeparator.AUTO)


def test_parse_numbers_reports_bad_cells_and_reads_missing_as_nan() -> None:
    texts = ["1.5", "", " NaN ", "OK", "-0", "inf", "null", "True"]
    values, bad = parse_numbers(texts, DecimalSeparator.POINT)
    assert bad == [3, 7]
    assert values[0] == 1.5
    assert np.isnan(values[[1, 2, 3, 6, 7]]).all()
    assert values[4] == 0.0 and np.signbit(values[4])
    assert values[5] == np.inf


def test_parse_numbers_comma_decimal() -> None:
    values, bad = parse_numbers(["1,5", "-2,25e1", "1.5"], DecimalSeparator.COMMA)
    assert values[:2].tolist() == [1.5, -22.5]
    assert bad == [2]


def test_parse_numbers_is_correctly_rounded() -> None:
    rng = np.random.default_rng(3)
    texts = [repr(float(x)) for x in rng.normal(size=2000) * 10.0 ** rng.integers(-300, 300, 2000)]
    texts += ["0.1", "2.2250738585072011e-308", "4.9e-324", "1.7976931348623157e308"]
    values, bad = parse_numbers(texts, DecimalSeparator.POINT)
    assert bad == []
    assert values.tolist() == [float(t) for t in texts]


def test_parse_numbers_empty() -> None:
    values, bad = parse_numbers([], DecimalSeparator.POINT)
    assert values.shape == (0,) and values.dtype == np.float64
    assert bad == []


def test_samples_of_keeps_the_first_few() -> None:
    texts = [f"x{i}" for i in range(10)]
    samples = samples_of(list(range(10)), texts, list(range(100, 110)))
    assert len(samples) == MAX_SAMPLES
    assert samples[0] == BadValue(100, "x0")


# --- time and sample rate -------------------------------------------------------------------------------


def test_estimate_sample_rate_uniform_time_is_exact() -> None:
    estimate = estimate_sample_rate(np.arange(1000) / 128.0)
    assert estimate is not None
    assert estimate.sample_rate_hz == 128.0
    assert estimate.median_step == 1 / 128
    assert estimate.jitter == 0.0
    assert estimate.intervals == 999


def test_estimate_sample_rate_non_uniform_time_uses_the_median_and_reports_jitter() -> None:
    time = np.array([0.0, 0.01, 0.02, 0.035, 0.045, 0.055])
    estimate = estimate_sample_rate(time)
    assert estimate is not None
    assert estimate.median_step == pytest.approx(0.01)
    assert estimate.sample_rate_hz == pytest.approx(100.0)
    assert estimate.jitter == pytest.approx(0.005)
    assert estimate.relative_jitter == pytest.approx(0.5)


def test_estimate_sample_rate_skips_nan() -> None:
    estimate = estimate_sample_rate(np.array([0.0, np.nan, 1.0, 2.0, np.inf, 3.0]))
    assert estimate is not None
    assert estimate.sample_rate_hz == 1.0
    assert estimate.intervals == 3


@pytest.mark.parametrize("time", [[], [1.0], [np.nan, np.nan], [3.0, 2.0, 1.0], [1.0, 1.0, 1.0]], ids=str)
def test_estimate_sample_rate_none_when_time_does_not_increase(time: list[float]) -> None:
    assert estimate_sample_rate(np.array(time, dtype=np.float64)) is None


def test_check_time_clean_time_gives_no_warnings() -> None:
    estimate, warnings = check_time(np.arange(10) / 4.0, "Время")
    assert estimate is not None and estimate.sample_rate_hz == 4.0
    assert warnings == []


def test_check_time_reports_missing_decreasing_and_irregular_time() -> None:
    time = np.array([0.0, 1.0, np.nan, 3.0, 2.5, 4.0, 5.0, 9.0])
    estimate, warnings = check_time(time, "Время")
    codes = [w.code for w in warnings]
    assert codes == [WarningCode.TIME_NOT_FINITE, WarningCode.TIME_NOT_INCREASING, WarningCode.IRREGULAR_TIME]
    assert warnings[0].count == 1 and "sample 3" in warnings[0].message
    assert warnings[1].count == 1 and "sample 4 to 5 (3.0 then 2.5)" in warnings[1].message
    assert all(w.column == "Время" for w in warnings)
    # Finite steps 1, 2, -0.5, 1.5, 1, 4: the median is 1.25.
    assert estimate is not None and estimate.sample_rate_hz == 0.8


def test_check_time_too_short_to_estimate() -> None:
    estimate, warnings = check_time(np.array([5.0]), "t")
    assert estimate is None
    assert [w.code for w in warnings] == [WarningCode.NO_SAMPLE_RATE]
    assert check_time(np.array([]), "t") == (None, [])


def test_resolve_sample_rate_with_time_column() -> None:
    estimate = estimate_sample_rate(np.arange(10) / 100.0)
    assert resolve_sample_rate(estimate, None, "t") == (estimate.sample_rate_hz, [])  # type: ignore[union-attr]
    rate, warnings = resolve_sample_rate(estimate, 100.0, "t")
    assert warnings == []
    rate, warnings = resolve_sample_rate(estimate, 128.0, "t")
    assert rate == pytest.approx(100.0)
    assert [w.code for w in warnings] == [WarningCode.SAMPLE_RATE_MISMATCH]
    # Time that gives no estimate falls back to the given rate.
    assert resolve_sample_rate(None, 50.0, "t") == (50.0, [])


def test_resolve_sample_rate_without_time_column() -> None:
    assert resolve_sample_rate(None, 64.0, None) == (64.0, [])
    rate, warnings = resolve_sample_rate(None, None, None)
    assert rate is None
    assert [w.code for w in warnings] == [WarningCode.NO_SAMPLE_RATE]


# --- building the project -------------------------------------------------------------------------------


def test_build_project(tmp_path: Path) -> None:
    project = build_project(
        {"Время": np.array([0.0, 0.5]), "Мост 1.T": np.array([1, 2])},
        title="полёт",
        sources=[tmp_path / "a.csv"],
        sample_rate_hz=2.0,
        time_column="Время",
        units={"Время": "с"},
        descriptions={"Мост 1.T": "передний"},
    )
    assert project.dirty
    assert project.raw_columns == ("Время", "Мост 1.T")
    assert all(dtype == np.float64 for dtype in project.raw.dtypes)
    assert project.parameters["Время"] == ParameterMeta("Время", unit="с")
    assert project.parameters["Мост 1.T"] == ParameterMeta("Мост 1.T", description="передний")
    assert project.meta.source_files == (str(tmp_path / "a.csv"),)
    assert project.meta.title == "полёт"
    assert project.meta.time_column == "Время"


def test_build_project_relative_source_becomes_absolute() -> None:
    project = build_project({}, title="", sources=[Path("x.txt")], sample_rate_hz=1.0)
    assert Path(project.meta.source_files[0]).is_absolute()
    assert project.n_rows == 0 and project.raw_columns == ()


# --- errors ---------------------------------------------------------------------------------------------


def test_non_numeric_data_error_names_columns_samples_and_counts(tmp_path: Path) -> None:
    from grad.core.errors import NonNumericDataError

    error = NonNumericDataError(
        tmp_path / "полёт.csv",
        {"Статус": [BadValue(4, "OK"), BadValue(9, "ERR")], "x": [(2, "?")]},
        {"Статус": 12, "x": 1},
    )
    message = str(error)
    assert message.startswith("полёт.csv: values that are not numbers")
    assert "'Статус' (12 value(s), e.g. line 4: 'OK', line 9: 'ERR')" in message
    assert "'x' (1 value(s), e.g. line 2: '?')" in message
    assert error.column == "Статус"
    assert error.line == 2
    assert error.counts == {"Статус": 12, "x": 1}
    assert error.samples["Статус"] == ((4, "OK"), (9, "ERR"))
    assert isinstance(error, SourceFormatError)


def test_length_mismatch_error_keeps_lengths() -> None:
    from grad.core.errors import LengthMismatchError

    error = LengthMismatchError("Files differ in length.", {"a.txt": 10, "б.txt": 9})
    assert error.lengths == {"a.txt": 10, "б.txt": 9}
    assert isinstance(error, GradError)


# --- peek_lines -----------------------------------------------------------------------------------------


def test_peek_lines_reads_the_first_lines_and_detects_the_encoding(tmp_path: Path) -> None:
    path = tmp_path / "данные.csv"
    path.write_bytes(("Время;Нагрузка, кН;Мост 1.T\r\n" + "0;1,5\r\n" * 100).encode("cp1251"))
    lines, encoding = peek_lines(path, n_lines=3)
    assert lines == ("Время;Нагрузка, кН;Мост 1.T", "0;1,5", "0;1,5")
    assert encoding is Encoding.CP1251


def test_peek_lines_with_a_given_encoding_and_short_files(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("a\nb", encoding="utf-8")
    assert peek_lines(path, "utf-8", 50) == (("a", "b"), Encoding.UTF8)
    assert peek_lines(path, Encoding.UTF8, 0) == ((), Encoding.UTF8)
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    assert peek_lines(empty) == ((), Encoding.UTF8)


def test_peek_lines_errors(tmp_path: Path) -> None:
    with pytest.raises(GradFileError):
        peek_lines(tmp_path / "нет.csv")
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00\x01")
    with pytest.raises(SourceFormatError, match="not a text file"):
        peek_lines(binary)
    text = tmp_path / "t.txt"
    text.write_bytes("Ж".encode("cp1251"))
    with pytest.raises(SourceFormatError, match="not valid utf-8"):
        peek_lines(text, Encoding.UTF8)
    with pytest.raises(LoaderOptionsError):
        peek_lines(text, "latin-9")
    with pytest.raises(LoaderOptionsError):
        peek_lines(text, n_lines=-1)
