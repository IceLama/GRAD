import json
import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest
from numpy.typing import ArrayLike
from scipy.interpolate import PchipInterpolator

from grad.core.errors import GradError, JournalError, OperationError
from grad.core.operations import (
    OPERATION_TYPES,
    Crop,
    CutMode,
    CutRange,
    Interpolate,
    InterpolationMethod,
    Operation,
    ShiftSamples,
    Statistic,
    ZeroOffset,
    operation_from_dict,
)

if TYPE_CHECKING:
    from conftest import FlightDataFactory

ODD_NAMES = {"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge 2 (raw).v"}


def frame(**columns: ArrayLike) -> pd.DataFrame:
    return pd.DataFrame({name: np.asarray(values, dtype=np.float64) for name, values in columns.items()})


def apply(op: Operation, df: pd.DataFrame, time: ArrayLike) -> tuple[pd.DataFrame, np.ndarray]:
    """Apply `op` and check that it changed neither input and returned a well-formed result."""
    time_in = np.asarray(time, dtype=np.float64)
    df_before, time_before = df.copy(deep=True), time_in.copy()
    out, out_time = op.apply(df, time_in)
    pd.testing.assert_frame_equal(df, df_before, check_exact=True)
    np.testing.assert_array_equal(time_in, time_before)
    assert out.index.equals(pd.RangeIndex(len(out)))
    assert list(out.columns) == list(df.columns)
    assert (out.dtypes == np.float64).all()
    assert out_time.dtype == np.float64
    assert len(out_time) == len(out)
    return out, out_time


def bits(values: np.ndarray) -> np.ndarray:
    """Values as raw 64-bit patterns, so comparisons are bit-exact and NaN equals NaN."""
    return np.ascontiguousarray(values, dtype=np.float64).view(np.uint64)


# --- arguments ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: ShiftSamples([], 1), "at least one"),
        (lambda: ShiftSamples("Мост 1.T", 1), "list of parameter names"),
        (lambda: ShiftSamples(["a", "б", "a"], 1), "more than once: 'a'"),
        (lambda: ShiftSamples([""], 1), "non-empty string"),
        (lambda: ShiftSamples([1], 1), "non-empty string"),  # type: ignore[arg-type]
        (lambda: ShiftSamples(["a"], 0), "must not be zero"),
        (lambda: ShiftSamples(["a"], 1.0), "integer"),  # type: ignore[arg-type]
        (lambda: ShiftSamples(["a"], True), "integer"),
        (lambda: CutRange(2.0, 1.0), "start time 2 s must be before end time 1 s"),
        (lambda: CutRange(1.0, 1.0), "before end time"),
        (lambda: CutRange(math.nan, 1.0), "finite"),
        (lambda: CutRange(0.0, math.inf), "finite"),
        (lambda: CutRange("0", 1.0), "must be a number"),  # type: ignore[arg-type]
        (lambda: CutRange(False, 1.0), "must be a number"),
        (lambda: CutRange(0.0, 1.0, "join"), "'gap', 'splice'"),  # type: ignore[arg-type]
        (lambda: Crop(5, 5), "before end time"),
        (lambda: Interpolate([]), "at least one"),
        (lambda: Interpolate(None, "cubic"), "'linear', 'nearest', 'pchip'"),  # type: ignore[arg-type]
        (lambda: Interpolate(None, ["linear"]), "'linear', 'nearest', 'pchip'"),  # type: ignore[arg-type]
        (lambda: ZeroOffset("", 0, 1), "non-empty string"),
        (lambda: ZeroOffset("a", 1, 0), "before end time"),
        (lambda: ZeroOffset("a", 0, 1, "mode"), "'mean', 'median'"),  # type: ignore[arg-type]
        (lambda: ZeroOffset("a", 0, 1, value=math.nan), "finite"),
    ],
)
def test_invalid_arguments(make: Callable[[], Operation], message: str) -> None:
    with pytest.raises(OperationError, match=message) as info:
        make()
    assert isinstance(info.value, GradError)


def test_arguments_are_normalised_and_operations_are_hashable() -> None:
    shift = ShiftSamples(["Мост 1.T"], 2)
    assert shift.params == ("Мост 1.T",)
    cut = CutRange(1, 2, "splice")  # type: ignore[arg-type]
    assert (cut.t_start, cut.t_end, cut.mode) == (1.0, 2.0, CutMode.SPLICE)
    assert type(cut.t_start) is float
    assert Interpolate(["a"], "pchip").method is InterpolationMethod.PCHIP  # type: ignore[arg-type]
    assert ZeroOffset("a", 0, 1, "median", 3).statistic is Statistic.MEDIAN  # type: ignore[arg-type]

    ops = {shift, ShiftSamples(("Мост 1.T",), 2), cut, CutRange(1.0, 2.0, CutMode.SPLICE)}
    assert len(ops) == 2
    assert CutRange(0, 1) != Crop(0, 1)


# --- ShiftSamples ---------------------------------------------------------------------------------------


def v1_shift_analog(data: pd.DataFrame, parameters_names: Sequence[str], dots: int) -> None:
    """GRAD v1 `Files.shift_analog` (legacy/MainCode.py), copied verbatim; `data` is an argument here."""
    len_of_data = len(data)
    for name in parameters_names:
        shifted_param = data[name].values[dots:len_of_data]
        val = data[name].values[-1]
        d_to_append = np.array([val for _ in range(dots)])
        data.loc[:, name] = np.concatenate((shifted_param, d_to_append), axis=None)  # type: ignore[arg-type]


@pytest.mark.parametrize("samples", [1, 5, 37, 255])
def test_shift_matches_v1(flight_data_factory: "FlightDataFactory", samples: int) -> None:
    flight = flight_data_factory(fs=64.0, duration=4.0, names=ODD_NAMES, nan_gaps=[(1.0, 1.5)])
    params = ["Мост 1.T", "bridge 2 (raw).v"]
    data = flight.data.drop(columns=[flight.time])
    time = flight.data[flight.time].to_numpy()

    expected = data.copy(deep=True)
    v1_shift_analog(expected, params, samples)
    out, out_time = apply(ShiftSamples(params, samples), data, time)

    pd.testing.assert_frame_equal(out, expected, check_exact=True)
    np.testing.assert_array_equal(out_time, time)


def test_shift_pads_with_the_last_value_even_if_it_is_nan() -> None:
    df = frame(a=[1.0, 2.0, np.nan], b=[1.0, 2.0, 3.0])
    out, _ = apply(ShiftSamples(["a"], 1), df, [0.0, 1.0, 2.0])
    assert bits(out["a"].to_numpy()).tolist() == bits(np.array([2.0, np.nan, np.nan])).tolist()
    assert out["b"].tolist() == [1.0, 2.0, 3.0]


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        (1, [2.0, 3.0, 4.0, 4.0]),
        (3, [4.0, 4.0, 4.0, 4.0]),
        (-1, [1.0, 1.0, 2.0, 3.0]),
        (-3, [1.0, 1.0, 1.0, 1.0]),
    ],
)
def test_shift_forward_and_back(samples: int, expected: list[float]) -> None:
    out, _ = apply(ShiftSamples(["Мост 1.T"], samples), frame(**{"Мост 1.T": [1.0, 2.0, 3.0, 4.0]}), range(4))
    assert out["Мост 1.T"].tolist() == expected


@pytest.mark.parametrize("samples", [4, -4, 10])
def test_shift_must_be_shorter_than_the_data(samples: int) -> None:
    with pytest.raises(OperationError, match="the data has 4 rows"):
        ShiftSamples(["a"], samples).apply(frame(a=[1.0, 2.0, 3.0, 4.0]), np.arange(4.0))
    with pytest.raises(OperationError, match="the data has 0 rows"):
        ShiftSamples(["a"], 1).apply(frame(a=[]), np.array([]))


def test_shift_unknown_parameter() -> None:
    with pytest.raises(OperationError, match="no parameter named 'b', 'в'"):
        ShiftSamples(["a", "b", "в"], 1).apply(frame(a=[1.0, 2.0]), np.arange(2.0))


def test_shift_with_more_columns_than_rows() -> None:
    df = pd.DataFrame(np.arange(30.0).reshape(3, 10), columns=[f"канал {i}.x" for i in range(10)])
    out, _ = apply(ShiftSamples(["канал 3.x", "канал 9.x"], -2), df, [0.0, 0.5, 1.0])
    assert out["канал 3.x"].tolist() == [3.0, 3.0, 3.0]
    assert out["канал 9.x"].tolist() == [9.0, 9.0, 9.0]
    pd.testing.assert_frame_equal(
        out.drop(columns=["канал 3.x", "канал 9.x"]), df.drop(columns=["канал 3.x", "канал 9.x"])
    )


# --- CutRange and Crop ----------------------------------------------------------------------------------

UNIFORM = np.arange(10) * 0.5  # 0.0, 0.5, ..., 4.5; binary fractions, so time arithmetic is exact


def uniform_frame() -> pd.DataFrame:
    return frame(**{"Мост 1.T": np.arange(10.0), "bridge 2 (raw).v": np.arange(10.0) * -1})


def test_cut_gap_keeps_time_stamps() -> None:
    out, time = apply(CutRange(1.0, 2.0), uniform_frame(), UNIFORM)
    assert time.tolist() == [0.0, 0.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5]  # start inclusive, end exclusive
    assert out["Мост 1.T"].tolist() == [0.0, 1.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]
    assert out["bridge 2 (raw).v"].tolist() == [-0.0, -1.0, -4.0, -5.0, -6.0, -7.0, -8.0, -9.0]


def test_cut_splice_closes_the_gap() -> None:
    out, time = apply(CutRange(1.0, 2.0, CutMode.SPLICE), uniform_frame(), UNIFORM)
    assert time.tolist() == (np.arange(8) * 0.5).tolist()
    assert out["Мост 1.T"].tolist() == [0.0, 1.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]


def test_cut_splice_between_samples_keeps_the_step() -> None:
    time_in = np.arange(10) * 0.25
    _, time = apply(CutRange(1.1, 1.6, CutMode.SPLICE), uniform_frame(), time_in)  # removes 1.25 and 1.5
    assert time.tolist() == (np.arange(8) * 0.25).tolist()


def test_cut_splice_on_non_uniform_time() -> None:
    df = frame(a=[0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    _, gap = apply(CutRange(3.0, 7.5), df, [0.0, 1.0, 3.0, 4.0, 7.0, 8.5, 10.0])
    out, splice = apply(CutRange(3.0, 7.5, CutMode.SPLICE), df, [0.0, 1.0, 3.0, 4.0, 7.0, 8.5, 10.0])
    assert gap.tolist() == [0.0, 1.0, 8.5, 10.0]
    assert splice.tolist() == [0.0, 1.0, 3.0, 4.5]  # 8.5 takes 3.0, the time of the first removed row
    assert out["a"].tolist() == [0.0, 1.0, 5.0, 6.0]


def test_cut_at_the_start_and_at_the_end() -> None:
    _, time = apply(CutRange(-1.0, 1.0, CutMode.SPLICE), uniform_frame(), UNIFORM)
    assert time.tolist() == (np.arange(8) * 0.5).tolist()
    for mode in CutMode:
        out, time = apply(CutRange(3.0, 100.0, mode), uniform_frame(), UNIFORM)
        assert time.tolist() == UNIFORM[:6].tolist()
        assert out["Мост 1.T"].tolist() == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]


@pytest.mark.parametrize("mode", list(CutMode))
def test_cut_needs_samples_to_remove_and_to_keep(mode: CutMode) -> None:
    with pytest.raises(OperationError, match=r"no samples in \[1.1, 1.2\) s"):
        CutRange(1.1, 1.2, mode).apply(uniform_frame(), UNIFORM)
    with pytest.raises(OperationError, match="would remove all 10 samples"):
        CutRange(-1.0, 5.0, mode).apply(uniform_frame(), UNIFORM)
    with pytest.raises(OperationError, match="no samples"):
        CutRange(0.0, 1.0, mode).apply(frame(a=[]), np.array([]))


def test_cut_checks_the_time_axis() -> None:
    with pytest.raises(OperationError, match="empty values"):
        CutRange(0.0, 1.0).apply(frame(a=[1.0, 2.0, 3.0]), np.array([0.0, np.nan, 2.0]))
    with pytest.raises(OperationError, match="time must increase"):
        CutRange(0.0, 1.0, CutMode.SPLICE).apply(frame(a=[1.0, 2.0, 3.0]), np.array([0.0, 2.0, 1.0]))
    # Without splicing, cutting only selects rows by time, which works on any time axis.
    out, time = apply(CutRange(0.5, 1.5), frame(a=[1.0, 2.0, 3.0]), [0.0, 2.0, 1.0])
    assert (out["a"].tolist(), time.tolist()) == ([1.0, 2.0], [0.0, 2.0])


def test_cut_with_more_columns_than_rows() -> None:
    df = pd.DataFrame(np.arange(20.0).reshape(2, 10), columns=[f"канал {i}.x" for i in range(10)])
    out, time = apply(CutRange(0.5, 2.0, CutMode.SPLICE), df, [0.0, 1.0])
    assert time.tolist() == [0.0]
    assert out.iloc[0].tolist() == list(range(10))


def test_crop_keeps_the_range_and_its_time_stamps() -> None:
    out, time = apply(Crop(1.0, 2.0), uniform_frame(), UNIFORM)
    assert time.tolist() == [1.0, 1.5]
    assert out["Мост 1.T"].tolist() == [2.0, 3.0]
    out, time = apply(Crop(-10.0, 10.0), uniform_frame(), UNIFORM)
    pd.testing.assert_frame_equal(out, uniform_frame(), check_exact=True)
    assert time.tolist() == UNIFORM.tolist()


def test_crop_to_an_empty_range() -> None:
    with pytest.raises(OperationError, match=r"no samples in \[4.6, 9\) s"):
        Crop(4.6, 9.0).apply(uniform_frame(), UNIFORM)
    with pytest.raises(OperationError, match="empty values"):
        Crop(0.0, 1.0).apply(frame(a=[1.0]), np.array([np.nan]))


# --- Interpolate ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("method", list(InterpolationMethod))
def test_interpolate_uses_time_not_row_number(method: InterpolationMethod) -> None:
    out, _ = apply(Interpolate(method=method), frame(a=[0.0, np.nan, 10.0]), [0.0, 1.0, 10.0])
    expected = {"linear": 1.0, "nearest": 0.0, "pchip": PchipInterpolator([0.0, 10.0], [0.0, 10.0])(1.0)}
    assert out["a"].tolist() == [0.0, expected[method.value], 10.0]  # by row number: 5.0 and 10.0


def test_interpolate_linear_on_non_uniform_time() -> None:
    time = [0.0, 0.1, 0.3, 0.7, 1.5, 3.1]
    out, out_time = apply(
        Interpolate(["Мост 1.T"]), frame(**{"Мост 1.T": [np.nan, 1.0, np.nan, np.nan, 5.0, np.nan]}), time
    )
    a = out["Мост 1.T"].to_numpy()
    assert a[[0, 1, 4, 5]].tolist() == [1.0, 1.0, 5.0, 5.0]  # ends take the nearest valid value
    np.testing.assert_allclose(a[2:4], 1.0 + (np.array([0.3, 0.7]) - 0.1) / 1.4 * 4.0, rtol=1e-15)
    assert out_time.tolist() == time


def test_interpolate_nearest_takes_the_earlier_sample_on_a_tie() -> None:
    df = frame(a=[10.0, np.nan, np.nan, 40.0, np.nan], b=[10.0, np.nan, 30.0, np.nan, np.nan])
    out, _ = apply(Interpolate(method=InterpolationMethod.NEAREST), df, [0.0, 1.0, 2.5, 3.0, 4.0])
    assert out["a"].tolist() == [10.0, 10.0, 40.0, 40.0, 40.0]
    out, _ = apply(Interpolate(["b"], InterpolationMethod.NEAREST), df, [0.0, 1.25, 2.5, 3.0, 4.0])
    assert out["b"].tolist() == [10.0, 10.0, 30.0, 30.0, 30.0]  # 1.25 is as far from 0 as from 2.5


def test_interpolate_pchip_matches_scipy_and_does_not_overshoot() -> None:
    time = np.array([0.0, 1.0, 1.5, 2.0, 2.5, 3.0, 4.2, 5.0])
    values = np.array([0.0, 0.0, np.nan, 1.0, np.nan, 1.0, np.nan, 3.0])
    out, _ = apply(Interpolate(method=InterpolationMethod.PCHIP), frame(a=values), time)
    a = out["a"].to_numpy()
    valid = ~np.isnan(values)
    expected = PchipInterpolator(time[valid], values[valid])(time[~valid])
    assert a[~valid].tolist() == expected.tolist()
    assert 0.0 <= a[2] <= 1.0
    assert a[4] == 1.0
    assert 1.0 <= a[6] <= 3.0


@pytest.mark.parametrize("method", list(InterpolationMethod))
def test_interpolate_keeps_valid_values_and_fills_the_ends(method: InterpolationMethod) -> None:
    rng = np.random.default_rng(3)
    time = np.cumsum(rng.uniform(0.01, 1.0, 50))
    values = rng.normal(0.0, 1.0, 50)
    values[[0, 1, 7, 8, 9, 30, 48, 49]] = np.nan
    out, _ = apply(Interpolate(method=method), frame(**{"Нагрузка, кН": values}), time)
    filled = out["Нагрузка, кН"].to_numpy()
    valid = ~np.isnan(values)
    assert bits(filled[valid]).tolist() == bits(values[valid]).tolist()
    assert not np.isnan(filled).any()
    assert filled[:2].tolist() == [values[2]] * 2
    assert filled[-2:].tolist() == [values[47]] * 2


@pytest.mark.parametrize("method", list(InterpolationMethod))
def test_interpolate_a_single_valid_value(method: InterpolationMethod) -> None:
    out, _ = apply(Interpolate(method=method), frame(a=[np.nan, 2.5, np.nan, np.nan]), [0.0, 1.0, 2.0, 4.0])
    assert out["a"].tolist() == [2.5] * 4


def test_interpolate_parameters_without_valid_values() -> None:
    df = frame(a=[np.nan, np.nan], b=[1.0, np.nan], c=[1.0, 2.0])
    out, _ = apply(Interpolate(), df, [0.0, 1.0])
    assert np.isnan(out["a"]).all()
    assert out["b"].tolist() == [1.0, 1.0]
    assert out["c"].tolist() == [1.0, 2.0]
    with pytest.raises(OperationError, match="'a' has no values to interpolate from"):
        Interpolate(["b", "a"]).apply(df, np.array([0.0, 1.0]))


def test_interpolate_checks_parameters_and_time() -> None:
    df = frame(a=[1.0, np.nan, 3.0])
    with pytest.raises(OperationError, match="no parameter named 'б'"):
        Interpolate(["б"]).apply(df, np.arange(3.0))
    with pytest.raises(OperationError, match="time must increase"):
        Interpolate().apply(df, np.array([0.0, 1.0, 1.0]))
    with pytest.raises(OperationError, match="empty values"):
        Interpolate().apply(df, np.array([0.0, np.nan, 2.0]))


def test_interpolate_with_more_columns_than_rows_and_nothing_to_fill() -> None:
    df = pd.DataFrame(np.arange(20.0).reshape(2, 10), columns=[f"канал {i}.x" for i in range(10)])
    df.loc[1, "канал 4.x"] = np.nan
    out, _ = apply(Interpolate(), df, [0.0, 0.5])
    assert out["канал 4.x"].tolist() == [4.0, 4.0]
    pd.testing.assert_frame_equal(
        out.drop(columns=["канал 4.x"]), df.drop(columns=["канал 4.x"]), check_exact=True
    )
    out, _ = apply(Interpolate(), out, [0.0, 0.5])
    assert out["канал 4.x"].tolist() == [4.0, 4.0]


# --- ZeroOffset -----------------------------------------------------------------------------------------

OFFSET_FRAME = {"Мост 1.T": [1.0, 2.0, np.nan, 4.0, 100.0, 7.0], "b": [5.0] * 6}


@pytest.mark.parametrize(
    ("statistic", "expected"), [(Statistic.MEAN, np.mean([1.0, 2.0, 4.0])), (Statistic.MEDIAN, 2.0)]
)
def test_zero_offset_resolves_and_subtracts(statistic: Statistic, expected: float) -> None:
    df, time = frame(**OFFSET_FRAME), np.arange(6.0)
    op = ZeroOffset("Мост 1.T", 0.0, 4.0, statistic)
    resolved = op.resolve(df, time)
    assert op.value is None
    assert resolved == ZeroOffset("Мост 1.T", 0.0, 4.0, statistic, expected)
    assert resolved.resolve(df, time) is resolved

    for each in (op, resolved):
        out, _ = apply(each, df, time)
        np.testing.assert_array_equal(out["Мост 1.T"], np.array(OFFSET_FRAME["Мост 1.T"]) - expected)
        assert out["b"].tolist() == OFFSET_FRAME["b"]


def test_zero_offset_uses_the_stored_value() -> None:
    out, _ = apply(ZeroOffset("b", 0.0, 1.0, value=0.5), frame(**OFFSET_FRAME), np.arange(6.0))
    assert out["b"].tolist() == [4.5] * 6


def test_zero_offset_on_an_empty_range() -> None:
    df, time = frame(**OFFSET_FRAME), np.arange(6.0)
    with pytest.raises(
        OperationError, match=r"no samples in \[2.25, 2.75\) s to compute the offset of 'Мост 1.T'"
    ):
        ZeroOffset("Мост 1.T", 2.25, 2.75).resolve(df, time)
    with pytest.raises(OperationError, match="no samples"):
        ZeroOffset("Мост 1.T", 10.0, 20.0).apply(df, time)
    with pytest.raises(OperationError, match=r"only empty values \(NaN\) in \[2, 3\) s"):
        ZeroOffset("Мост 1.T", 2.0, 3.0).resolve(df, time)
    with pytest.raises(OperationError, match="no samples"):
        ZeroOffset("a", 0.0, 1.0).resolve(frame(a=[]), np.array([]))


def test_zero_offset_checks_parameter_time_and_values() -> None:
    df, time = frame(**OFFSET_FRAME), np.arange(6.0)
    with pytest.raises(OperationError, match="no parameter named 'c'"):
        ZeroOffset("c", 0.0, 4.0).resolve(df, time)
    with pytest.raises(OperationError, match="empty values"):
        ZeroOffset("b", 0.0, 4.0).resolve(df, np.array([0.0, np.nan, 2.0, 3.0, 4.0, 5.0]))
    with pytest.raises(OperationError, match="infinite values"):
        ZeroOffset("a", 0.0, 4.0).resolve(frame(a=[1.0, np.inf]), np.arange(2.0))


# --- descriptions ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("op", "text"),
    [
        (
            ShiftSamples(["Мост 1.T", "bridge 2 (raw).v"], 5),
            "Сдвиг параметров «Мост 1.T», «bridge 2 (raw).v» на 5 отсчётов раньше",
        ),
        (ShiftSamples(["a"], -1), "Сдвиг параметров «a» на 1 отсчёт позже"),
        (ShiftSamples(["a"], 3), "Сдвиг параметров «a» на 3 отсчёта раньше"),
        (ShiftSamples(["a"], -11), "Сдвиг параметров «a» на 11 отсчётов позже"),
        (ShiftSamples(["a"], 21), "Сдвиг параметров «a» на 21 отсчёт раньше"),
        (ShiftSamples(["a"], 112), "Сдвиг параметров «a» на 112 отсчётов раньше"),
        (CutRange(10, 20.5), "Вырезан участок [10; 20.5) с, время остальных отсчётов не изменено"),
        (
            CutRange(10, 20.5, CutMode.SPLICE),
            "Вырезан участок [10; 20.5) с, последующие отсчёты сдвинуты по времени к началу участка",
        ),
        (Crop(43200.125, 43260), "Оставлен участок [43200.125; 43260) с"),
        (Interpolate(), "Заполнение пропусков (линейная интерполяция): все параметры"),
        (
            Interpolate(None, InterpolationMethod.NEAREST),
            "Заполнение пропусков (по ближайшему отсчёту): все параметры",
        ),
        (
            Interpolate(["Нагрузка, кН"], InterpolationMethod.PCHIP),
            "Заполнение пропусков (монотонный кубический сплайн PCHIP): «Нагрузка, кН»",
        ),
        (ZeroOffset("Мост 1.T", 0, 2.5), "Вычитание среднего «Мост 1.T» на участке [0; 2.5) с"),
        (
            ZeroOffset("Мост 1.T", -1, 2.5, Statistic.MEDIAN, 0.0123456789),
            "Вычитание медианы «Мост 1.T» на участке [-1; 2.5) с: 0.0123457",
        ),
    ],
)
def test_describe(op: Operation, text: str) -> None:
    assert op.describe() == text


# --- JSON form ------------------------------------------------------------------------------------------

EXAMPLES: list[Operation] = [
    ShiftSamples(["Мост 1.T", "bridge 2 (raw).v"], -3),
    CutRange(0.1, 0.30000000000000004),
    CutRange(43200.125, 43260.0, CutMode.SPLICE),
    Crop(-1.5, 1e9),
    Interpolate(),
    Interpolate(["Нагрузка, кН"], InterpolationMethod.PCHIP),
    ZeroOffset("Мост 1.T", 0.0, 2.5),
    ZeroOffset("Мост 1.T", 0.0, 2.5, Statistic.MEDIAN, -1.2345678901234567e-7),
]


@pytest.mark.parametrize("op", EXAMPLES, ids=lambda op: op.kind)
def test_json_round_trip(op: Operation) -> None:
    data = op.to_dict()
    assert data["op"] == op.kind
    text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    restored = operation_from_dict(json.loads(text))
    assert restored == op
    assert type(restored) is type(op)
    assert restored.to_dict() == data


def test_json_form_uses_plain_values() -> None:
    assert CutRange(1, 2, CutMode.SPLICE).to_dict() == {
        "op": "cut_range",
        "t_start": 1.0,
        "t_end": 2.0,
        "mode": "splice",
    }
    assert ShiftSamples(["a", "б"], 2).to_dict() == {
        "op": "shift_samples",
        "params": ["a", "б"],
        "samples": 2,
    }
    assert Interpolate().to_dict() == {"op": "interpolate", "params": None, "method": "linear"}
    assert type(ZeroOffset("a", 0, 1).to_dict()["statistic"]) is str
    assert set(OPERATION_TYPES) == {"shift_samples", "cut_range", "crop", "interpolate", "zero_offset"}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([1, 2], "must be a JSON object"),
        (
            {"op": "time_shift", "seconds": 0.25},
            "Unknown operation 'time_shift'; the project may come from a newer",
        ),
        ({"params": ["a"], "samples": 1}, "Unknown operation None"),
        ({"op": "shift_samples", "params": ["a"]}, "lacks field\\(s\\): 'samples'"),
        ({"op": "crop", "t_start": 0, "t_end": 1, "mode": "gap"}, "unknown field\\(s\\): 'mode'"),
        ({"op": "shift_samples", "params": ["a"], "samples": "5"}, "'shift_samples' is invalid: .*integer"),
        ({"op": "cut_range", "t_start": 1, "t_end": 0}, "'cut_range' is invalid: .*before end time"),
        ({"op": "zero_offset", "param": "a", "t_start": 0, "t_end": 1, "value": "1"}, "must be a number"),
    ],
)
def test_invalid_json_form(data: Any, message: str) -> None:
    with pytest.raises(JournalError, match=message):
        operation_from_dict(data)


def test_from_dict_checks_the_kind() -> None:
    with pytest.raises(JournalError, match="Expected operation 'crop', got 'cut_range'"):
        Crop.from_dict({"op": "cut_range", "t_start": 0, "t_end": 1})
