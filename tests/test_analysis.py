import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from grad.core.analysis import (
    STD_DDOF,
    Detrend,
    RangeStats,
    SpectrumMethod,
    check_time_range,
    range_mask,
    range_stats,
    spectrum,
)
from grad.core.errors import AnalysisError, CalibrationError, GradError, LengthMismatchError
from grad.core.pipeline import compute
from grad.core.project import Project, ProjectMeta

if TYPE_CHECKING:
    from conftest import FlightDataFactory


def uniform_time(fs: float, duration: float, t0: float = 0.0) -> np.ndarray:
    return t0 + np.arange(round(fs * duration), dtype=np.float64) / fs


# --- time ranges ----------------------------------------------------------------------------------------


def test_time_range_is_half_open() -> None:
    time = np.array([0.0, 0.5, 1.0, 1.5, 2.0])
    assert range_mask(time, (0.5, 1.5)).tolist() == [False, True, True, False, False]
    assert range_mask(time, None).all()


@pytest.mark.parametrize("t_range", [(1, 2), [1.0, 2.0], (np.float64(1.0), np.int64(2))])
def test_time_range_accepts_pairs_of_numbers(t_range: Any) -> None:
    assert check_time_range(t_range) == (1.0, 2.0)


@pytest.mark.parametrize(
    ("t_range", "message"),
    [
        ((2.0, 1.0), "must be before its end"),
        ((1.0, 1.0), "must be before its end"),
        ((math.nan, 1.0), "finite"),
        ((0.0, math.inf), "finite"),
        (("0", 1.0), "must be a number"),
        ((True, 1.0), "must be a number"),
        ((0.0, 1.0, 2.0), "pair"),
        ("01", "pair"),
        (5.0, "pair"),
    ],
)
def test_bad_time_ranges_are_refused(t_range: Any, message: str) -> None:
    with pytest.raises(AnalysisError, match=message):
        check_time_range(t_range)


def test_time_range_check_raises_the_given_error() -> None:
    with pytest.raises(CalibrationError):
        check_time_range((1.0, 0.0), CalibrationError)


# --- range statistics -----------------------------------------------------------------------------------


def test_range_stats_match_numpy() -> None:
    rng = np.random.default_rng(1)
    values = rng.normal(3.0, 2.0, 1000)
    time = uniform_time(50.0, 20.0)
    stats = range_stats(values, time, (4.0, 12.0))
    inside = values[(time >= 4.0) & (time < 12.0)]

    assert stats.n == inside.size == 400
    assert stats.n_nan == 0
    assert stats.ddof == STD_DDOF == 1
    assert stats.min == inside.min()
    assert stats.max == inside.max()
    assert stats.mean == pytest.approx(inside.mean(), rel=1e-15)
    assert stats.std == pytest.approx(inside.std(ddof=1), rel=1e-14)
    assert stats.rms == pytest.approx(math.sqrt(np.mean(inside**2)), rel=1e-14)


def test_range_stats_without_range_use_the_whole_record() -> None:
    stats = range_stats([1.0, 2.0, 3.0, 4.0], [0.0, 1.0, 2.0, 3.0])
    assert stats == RangeStats(min=1.0, max=4.0, mean=2.5, std=stats.std, rms=math.sqrt(7.5), n=4, n_nan=0)
    assert stats.std == pytest.approx(math.sqrt(5 / 3))


def test_range_stats_ignore_and_count_nan() -> None:
    stats = range_stats([1.0, math.nan, 3.0, math.nan, 100.0], [0.0, 1.0, 2.0, 3.0, 4.0], (0.0, 4.0))
    assert (stats.n, stats.n_nan) == (2, 2)
    assert (stats.min, stats.max, stats.mean) == (1.0, 3.0, 2.0)


def test_range_stats_of_one_value_have_nan_std() -> None:
    stats = range_stats([5.0, 6.0], [0.0, 1.0], (0.0, 0.5))
    assert stats.n == 1
    assert (stats.min, stats.max, stats.mean, stats.rms) == (5.0, 5.0, 5.0, 5.0)
    assert math.isnan(stats.std)


def test_range_stats_keep_infinite_values_visible() -> None:
    stats = range_stats([1.0, math.inf, 2.0], [0.0, 1.0, 2.0])
    assert stats.max == math.inf
    assert stats.mean == math.inf
    assert math.isnan(stats.std)
    assert stats.n == 3


def test_range_stats_weigh_samples_equally_on_uneven_time() -> None:
    time = np.array([0.0, 0.001, 0.002, 5.0, 10.0])
    stats = range_stats([1.0, 1.0, 1.0, 4.0, 4.0], time)
    assert stats.mean == pytest.approx(2.2)


def test_range_stats_work_on_time_of_day(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=128.0, duration=10.0, t0=36000.0)
    stats = range_stats(flight.data["load"], flight.data[flight.time], (36000.0, 36001.0))
    assert stats.n == 128


def test_range_stats_of_an_empty_range_are_refused() -> None:
    with pytest.raises(AnalysisError, match=r"no samples in \[5, 6\) s"):
        range_stats([1.0, 2.0], [0.0, 1.0], (5.0, 6.0))
    with pytest.raises(AnalysisError, match="no samples"):
        range_stats([], [])


def test_range_stats_of_only_nan_are_refused() -> None:
    with pytest.raises(AnalysisError, match="All 2 values"):
        range_stats([math.nan, math.nan, 1.0], [0.0, 1.0, 2.0], (0.0, 2.0))


def test_range_stats_check_their_inputs() -> None:
    with pytest.raises(LengthMismatchError) as info:
        range_stats([1.0, 2.0], [0.0])
    assert info.value.lengths == {"values": 2, "time": 1}
    with pytest.raises(AnalysisError, match="one-dimensional"):
        range_stats([[1.0, 2.0]], [[0.0, 1.0]])
    with pytest.raises(AnalysisError, match="must be numbers"):
        range_stats(["a", "b"], [0.0, 1.0])


def test_range_stats_of_working_data_with_odd_names(flight_data_factory: "FlightDataFactory") -> None:
    names = {"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge 2 (raw).v"}
    flight = flight_data_factory(fs=32.0, duration=7.0, names=names, nan_gaps=[(1.0, 2.0)])
    project = Project(flight.data, ProjectMeta(time_column=flight.time))
    project.add_formula("Мост 1.T, мВ", "`Мост 1.T` * 1000")
    working = compute(project)
    stats = range_stats(working.df["Мост 1.T, мВ"], working.time, (0.0, 3.0))
    assert (stats.n, stats.n_nan) == (64, 32)


# --- spectrum -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("fs", "sine_hz"), [(50.0, 3.0), (128.0, 10.0), (128.0, 37.5)])
def test_spectrum_peak_is_at_the_sine_frequency(
    flight_data_factory: "FlightDataFactory", fs: float, sine_hz: float
) -> None:
    flight = flight_data_factory(fs=fs, duration=40.0, sine_hz=sine_hz, sine_amplitude=2.5)
    values, time = flight.data["sine"], flight.data[flight.time]

    fft = spectrum(values, time, fs)
    welch = spectrum(values, time, fs, method="welch")

    fft_peak, fft_amplitude = fft.peak()
    welch_peak, welch_amplitude = welch.peak()
    assert fft_peak == pytest.approx(sine_hz, abs=fft.resolution / 2)
    assert fft_amplitude == pytest.approx(2.5, rel=1e-9)
    assert abs(welch_peak - fft_peak) <= welch.resolution
    assert welch_amplitude == pytest.approx(2.5, rel=0.2)
    assert fft.frequency[-1] == pytest.approx(fs / 2)
    assert welch.frequency[-1] == pytest.approx(fs / 2)


def test_spectrum_amplitude_is_corrected_for_the_window() -> None:
    fs = 128.0  # 7 Hz falls on a bin of both the FFT (0.05 Hz) and the Welch segments (0.5 Hz)
    time = uniform_time(fs, 20.0)
    values = 0.3 * np.sin(2 * np.pi * 7.0 * time)
    for window in ("hann", "hamming", "blackman", "flattop", "boxcar"):
        for method in SpectrumMethod:
            _, amplitude = spectrum(values, time, fs, window=window, method=method).peak()
            assert amplitude == pytest.approx(0.3, rel=1e-6), (window, method)


def test_welch_with_flattop_reads_amplitude_between_bins() -> None:
    fs = 128.0
    time = uniform_time(fs, 60.0)
    values = 1.2 * np.sin(2 * np.pi * 10.3 * time)
    welch = spectrum(values, time, fs, method=SpectrumMethod.WELCH, window="flattop")
    assert welch.peak()[1] == pytest.approx(1.2, rel=1e-3)


def test_spectrum_on_time_of_day_and_a_sub_range(flight_data_factory: "FlightDataFactory") -> None:
    fs = 128.0
    time = uniform_time(fs, 20.0, t0=36000.0)
    values = np.where(time < 36010.0, np.sin(2 * np.pi * 5.0 * time), np.sin(2 * np.pi * 12.0 * time))
    first = spectrum(values, time, fs, (36000.0, 36010.0))
    second = spectrum(values, time, fs, (36010.0, 36020.0))
    assert first.n == second.n == 1280
    assert first.peak()[0] == pytest.approx(5.0)
    assert second.peak()[0] == pytest.approx(12.0)


def test_spectrum_dc_and_nyquist_are_not_doubled() -> None:
    fs = 64.0
    time = uniform_time(fs, 4.0)
    values = 1.5 + 0.25 * np.cos(np.pi * fs * time)  # +-0.25 alternating: the Nyquist frequency
    result = spectrum(values, time, fs, window="boxcar", detrend=Detrend.NONE)
    assert result.amplitude[0] == pytest.approx(1.5)
    assert result.frequency[-1] == fs / 2
    assert result.amplitude[-1] == pytest.approx(0.25)

    welch = spectrum(values, time, fs, window="boxcar", detrend="none", method="welch", segment_length=64)
    assert welch.amplitude[0] == pytest.approx(1.5)
    assert welch.amplitude[-1] == pytest.approx(0.25)


def test_spectrum_detrending() -> None:
    fs = 50.0
    time = uniform_time(fs, 10.0)
    ramp = 4.0 + 0.5 * time
    mean_removed = spectrum(ramp, time, fs, detrend="mean", window="boxcar")
    assert mean_removed.amplitude[0] == pytest.approx(0.0, abs=1e-12)
    linear = spectrum(ramp, time, fs, detrend="linear")
    assert np.max(linear.amplitude) == pytest.approx(0.0, abs=1e-12)
    assert spectrum(ramp, time, fs, detrend="none").amplitude[0] > 1.0


def test_spectrum_describes_how_it_was_computed() -> None:
    fs = 50.0
    time = uniform_time(fs, 2.0)
    values = np.sin(2 * np.pi * 5.0 * time)
    fft = spectrum(values, time, fs)
    assert (fft.method, fft.window, fft.detrend, fft.n, fft.segment_length) == (
        SpectrumMethod.FFT,
        "hann",
        Detrend.MEAN,
        100,
        100,
    )
    assert fft.resolution == pytest.approx(0.5)
    assert fft.frequency.shape == fft.amplitude.shape == (51,)

    welch = spectrum(values, time, fs, method="welch", segment_length=1000)
    assert welch.segment_length == 100  # no longer than the range
    welch = spectrum(values, time, fs, method="welch", segment_length=20)
    assert welch.segment_length == 20
    assert welch.resolution == pytest.approx(2.5)


def test_spectrum_arrays_are_read_only() -> None:
    time = uniform_time(10.0, 2.0)
    result = spectrum(np.sin(time), time, 10.0)
    with pytest.raises(ValueError):
        result.amplitude[0] = 1.0
    with pytest.raises(ValueError):
        result.frequency[0] = 1.0


def test_spectrum_needs_a_known_sample_rate() -> None:
    time = uniform_time(10.0, 2.0)
    with pytest.raises(AnalysisError, match="sample rate is unknown") as info:
        spectrum(np.sin(time), time, None)
    assert isinstance(info.value, GradError)
    for fs in (0.0, -10.0, math.inf, math.nan, "10", True):
        with pytest.raises(AnalysisError, match="sample rate must be"):
            spectrum(np.sin(time), time, fs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"method": "periodogram"}, "Spectrum method must be one of 'fft', 'welch'"),
        ({"detrend": "quadratic"}, "Detrending must be one of"),
        ({"window": "no-such-window"}, "Unknown window 'no-such-window'"),
        ({"window": ("kaiser", 8.0)}, "given by name"),
        ({"window": "no-such-window", "method": "welch"}, "Unknown window"),
        ({"segment_length": 1}, "segment length"),
        ({"segment_length": 64.0}, "segment length"),
    ],
)
def test_spectrum_refuses_unknown_options(options: dict[str, Any], message: str) -> None:
    time = uniform_time(10.0, 20.0)
    with pytest.raises(AnalysisError, match=message):
        spectrum(np.sin(time), time, 10.0, **options)


def test_spectrum_refuses_nan_and_inf_in_the_range() -> None:
    time = uniform_time(10.0, 4.0)
    values = np.sin(time)
    values[5] = math.nan
    values[30] = math.inf
    with pytest.raises(AnalysisError, match="2 of the 40 values"):
        spectrum(values, time, 10.0)
    assert spectrum(values, time, 10.0, (1.0, 3.0)).n == 20  # a range without them is fine


def test_spectrum_refuses_too_short_ranges() -> None:
    time = uniform_time(10.0, 4.0)
    with pytest.raises(AnalysisError, match="at least 2 samples"):
        spectrum(np.sin(time), time, 10.0, (1.0, 1.05))
    with pytest.raises(AnalysisError, match="has 0"):
        spectrum(np.sin(time), time, 10.0, (100.0, 101.0))


def test_spectrum_refuses_a_gap_in_time() -> None:
    time = np.delete(uniform_time(10.0, 4.0), 17)  # one sample missing after t = 1.6 s
    with pytest.raises(AnalysisError, match=r"after t = 1.6 s is 0.2 s instead of 0.1 s"):
        spectrum(np.sin(time), time, 10.0)
    assert spectrum(np.sin(time), time, 10.0, (2.0, 4.0)).n == 20


def test_spectrum_refuses_a_repeated_sample_and_nan_time() -> None:
    time = uniform_time(10.0, 4.0)
    repeated = time.copy()
    repeated[10] = repeated[9]
    with pytest.raises(AnalysisError, match="not evenly spaced"):
        spectrum(np.sin(time), repeated, 10.0)
    with_nan = time.copy()
    with_nan[10] = math.nan
    with pytest.raises(AnalysisError, match="not evenly spaced"):
        spectrum(np.sin(time), with_nan, 10.0)


def test_spectrum_refuses_a_sample_rate_that_does_not_match_time() -> None:
    time = uniform_time(100.0, 10.0)
    with pytest.raises(AnalysisError, match="average 0.01 s"):
        spectrum(np.sin(time), time, 105.0)
    with pytest.raises(AnalysisError, match="not evenly spaced"):
        spectrum(np.sin(time), time, 50.0)


def test_spectrum_accepts_time_stamps_rounded_to_milliseconds() -> None:
    fs = 128.0
    time = np.round(uniform_time(fs, 30.0), 3)
    values = np.sin(2 * np.pi * 10.0 * uniform_time(fs, 30.0))
    assert spectrum(values, time, fs).peak()[0] == pytest.approx(10.0)


def test_spectrum_checks_lengths() -> None:
    with pytest.raises(LengthMismatchError):
        spectrum([1.0, 2.0, 3.0], [0.0, 1.0], 1.0)
