"""Analysis of one parameter over a time range: sample statistics and the amplitude spectrum.

Both functions take the parameter's values and the time axis of the working data, and read a half-open time
range `t1 <= t < t2` (`None` means the whole record), as journal operations and `between` do. They never
change their inputs. The rules are described in docs/architecture.md, "Calibration and analysis".
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
from scipy import signal

from grad.core.errors import AnalysisError, GradError, LengthMismatchError

#: A half-open time range `(t1, t2)`: `t1 <= t < t2`, in seconds.
TimeRange = tuple[float, float]

#: Degrees of freedom subtracted in the standard deviation of `range_stats`.
STD_DDOF = 1

#: How far one time step may be from 1/fs, as a fraction of 1/fs, before `spectrum` calls it a gap or a
#: repeated sample. Loose on purpose: a time column written with rounded time stamps still has evenly spaced
#: samples, and a missing sample makes a step of 2/fs.
STEP_TOLERANCE = 0.5
#: How far the mean time step over the range may be from 1/fs, as a fraction of 1/fs, before `spectrum` says
#: the sample rate does not match the time axis.
RATE_TOLERANCE = 0.01


# --- time ranges ----------------------------------------------------------------------------------------


def check_time_range(t_range: object, error: type[GradError] = AnalysisError) -> TimeRange | None:
    """`t_range` as a pair of floats `(t1, t2)` with `t1 < t2`, or `None` for the whole record.

    Raises `error` if it is not a pair of finite numbers in that order.
    """
    if t_range is None:
        return None
    if isinstance(t_range, str | bytes) or not isinstance(t_range, tuple | list) or len(t_range) != 2:
        raise error(f"A time range must be a pair (start, end) in seconds, got {t_range!r}.")
    bounds: list[float] = []
    for what, value in zip(("start", "end"), t_range, strict=True):
        if isinstance(value, bool) or not isinstance(value, int | float | np.integer | np.floating):
            raise error(f"Time range {what} must be a number, got {value!r}.")
        number = float(value)
        if not math.isfinite(number):
            raise error(f"Time range {what} must be a finite number, got {value!r}.")
        bounds.append(number)
    start, end = bounds
    if not start < end:
        raise error(f"Time range start {start:.10g} s must be before its end {end:.10g} s.")
    return start, end


def range_mask(time: np.ndarray, t_range: TimeRange | None) -> np.ndarray:
    """Boolean mask of the rows with `t1 <= time < t2`; every row when `t_range` is `None`."""
    if t_range is None:
        return np.ones(time.shape, dtype=bool)
    start, end = t_range
    return (time >= start) & (time < end)


def describe_range(t_range: TimeRange | None) -> str:
    """The range for messages: `[t1, t2) s`, or `the whole record`."""
    if t_range is None:
        return "the whole record"
    return f"[{t_range[0]:.10g}, {t_range[1]:.10g}) s"


def _series(values: npt.ArrayLike, time: npt.ArrayLike) -> tuple[np.ndarray, np.ndarray]:
    """`values` and `time` as 1-D float64 arrays of the same length."""
    arrays = []
    for what, data in (("Values", values), ("Time", time)):
        try:
            array = np.asarray(data, dtype=np.float64)
        except (TypeError, ValueError):
            raise AnalysisError(f"{what} must be numbers.") from None
        if array.ndim != 1:
            raise AnalysisError(f"{what} must be a one-dimensional series, got shape {array.shape}.")
        arrays.append(array)
    x, t = arrays
    if x.size != t.size:
        raise LengthMismatchError(
            f"Values and time must have the same length; got {x.size} values and {t.size} time stamps.",
            {"values": x.size, "time": t.size},
        )
    return x, t


# --- statistics -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RangeStats:
    """Sample statistics of a parameter over a time range.

    Every sample weighs the same, whatever the time step. NaN values are left out of every statistic and
    counted in `n_nan`. Infinite values are kept, so they show up in `min`, `max` and `mean` (and make `std`
    and `rms` NaN or infinite) instead of being hidden.
    """

    min: float
    max: float
    mean: float
    std: float
    """Sample standard deviation with `ddof` degrees of freedom subtracted; NaN when `n <= ddof`."""
    rms: float
    """Root mean square: `sqrt(mean(x**2))`."""
    n: int
    """Number of values used (not NaN)."""
    n_nan: int
    """Number of NaN values in the range, left out."""
    ddof: int = STD_DDOF


def range_stats(values: npt.ArrayLike, time: npt.ArrayLike, t_range: TimeRange | None = None) -> RangeStats:
    """Min, max, mean, standard deviation (ddof = 1), RMS and count of `values` over `t1 <= time < t2`.

    Raises `AnalysisError` if the range is invalid, holds no samples, or holds only NaN, and
    `LengthMismatchError` if `values` and `time` differ in length.
    """
    x, t = _series(values, time)
    checked = check_time_range(t_range)
    selected = x[range_mask(t, checked)]
    if selected.size == 0:
        raise AnalysisError(f"There are no samples in {describe_range(checked)}.")
    is_nan = np.isnan(selected)
    kept = selected[~is_nan]
    if kept.size == 0:
        raise AnalysisError(f"All {selected.size} values in {describe_range(checked)} are empty (NaN).")
    n = int(kept.size)
    # Infinite values give NaN where inf - inf appears; that is the honest answer, so no warning.
    with np.errstate(invalid="ignore", over="ignore"):
        std = float(np.std(kept, ddof=STD_DDOF)) if n > STD_DDOF else math.nan
        rms = float(np.sqrt(np.mean(np.square(kept))))
        mean = float(np.mean(kept))
    return RangeStats(
        min=float(np.min(kept)),
        max=float(np.max(kept)),
        mean=mean,
        std=std,
        rms=rms,
        n=n,
        n_nan=int(is_nan.sum()),
    )


# --- spectrum -------------------------------------------------------------------------------------------


class SpectrumMethod(StrEnum):
    """How `spectrum` estimates the amplitude spectrum."""

    FFT = "fft"
    """One window over the whole range: the finest frequency resolution, fs / n."""
    WELCH = "welch"
    """Averaged windowed segments with 50% overlap: smoother, resolution fs / segment length."""


class Detrend(StrEnum):
    """What `spectrum` removes from the signal (from each segment, for Welch) before the transform."""

    MEAN = "mean"
    LINEAR = "linear"
    """The least squares straight line."""
    NONE = "none"


_FFT_DETREND: Mapping[Detrend, Literal["constant", "linear"]] = {
    Detrend.MEAN: "constant",
    Detrend.LINEAR: "linear",
}
#: scipy's type hints say `str`, but `welch` also takes False for no detrending.
_WELCH_DETREND: Mapping[Detrend, Any] = {**_FFT_DETREND, Detrend.NONE: False}

#: Samples per Welch segment when the caller does not say; fewer if the range is shorter.
DEFAULT_SEGMENT_LENGTH = 256


@dataclass(frozen=True, slots=True, eq=False)
class Spectrum:
    """A single-sided amplitude spectrum, in the unit of the parameter.

    Amplitudes are corrected for the window's coherent gain, so a sine of amplitude A whose frequency falls on
    a bin peaks at A. The DC bin (and the Nyquist bin, for an even transform length) is not doubled, so it
    shows the mean that remains after detrending.
    """

    frequency: np.ndarray
    """Bin frequencies in Hz, from 0 up to fs / 2; float64, read-only."""
    amplitude: np.ndarray
    """Amplitude of each bin; float64, read-only."""
    fs: float
    method: SpectrumMethod
    window: str
    detrend: Detrend
    n: int
    """Number of samples in the range."""
    segment_length: int
    """Samples per transform: `n` for FFT, the Welch segment length otherwise."""

    @property
    def resolution(self) -> float:
        """Spacing between bins in Hz: `fs / segment_length`."""
        return self.fs / self.segment_length

    def peak(self) -> tuple[float, float]:
        """`(frequency, amplitude)` of the largest bin above DC."""
        index = 1 + int(np.argmax(self.amplitude[1:]))
        return float(self.frequency[index]), float(self.amplitude[index])


def spectrum(
    values: npt.ArrayLike,
    time: npt.ArrayLike,
    fs: float | None,
    t_range: TimeRange | None = None,
    window: str = "hann",
    detrend: Detrend | str = Detrend.MEAN,
    method: SpectrumMethod | str = SpectrumMethod.FFT,
    segment_length: int = DEFAULT_SEGMENT_LENGTH,
) -> Spectrum:
    """Single-sided amplitude spectrum of `values` over `t1 <= time < t2`, sampled at `fs` Hz.

    `fs` is the project's sample rate. `time` locates the range and must step by 1/fs inside it. `window` is a
    window name scipy knows (`"hann"`, `"hamming"`, `"blackman"`, `"flattop"`, `"boxcar"`...). For Welch,
    `segment_length` is the number of samples per segment, at most the samples in the range; segments overlap
    by half.

    Raises `AnalysisError` if the sample rate is unknown or invalid, an option is unknown, the range is
    invalid or holds fewer than 2 samples, a value in the range is NaN or infinite, or the time steps in the
    range do not match 1/fs; `LengthMismatchError` if `values` and `time` differ in length.
    """
    rate = _sample_rate(fs)
    chosen_method = _choice(SpectrumMethod, method, "Spectrum method")
    chosen_detrend = _choice(Detrend, detrend, "Detrending")
    segment = _segment_length(segment_length)
    x, t = _series(values, time)
    checked = check_time_range(t_range)
    mask = range_mask(t, checked)
    selected, selected_time = x[mask], t[mask]
    n = int(selected.size)
    where = describe_range(checked)
    if n < 2:
        raise AnalysisError(f"A spectrum needs at least 2 samples; {where} has {n}.")
    bad = ~np.isfinite(selected)
    if bad.any():
        raise AnalysisError(
            f"{int(bad.sum())} of the {n} values in {where} are empty (NaN) or infinite; "
            "choose a range without them or fill the gaps first."
        )
    _check_even_steps(selected_time, rate, where)

    if chosen_method is SpectrumMethod.FFT:
        segment = n
        taper = _window(window, n)
        if chosen_detrend is not Detrend.NONE:
            selected = signal.detrend(selected, type=_FFT_DETREND[chosen_detrend])
        amplitude = np.abs(np.fft.rfft(selected * taper)) / taper.sum()
        amplitude[1:] *= 2.0
        if n % 2 == 0:
            amplitude[-1] /= 2.0
        frequency = np.fft.rfftfreq(n, d=1.0 / rate)
    else:
        segment = min(segment, n)
        _window(window, segment)
        frequency, power = signal.welch(
            selected,
            fs=rate,
            window=window,
            nperseg=segment,
            noverlap=segment // 2,
            detrend=_WELCH_DETREND[chosen_detrend],
            scaling="spectrum",
        )
        frequency, power = np.asarray(frequency, dtype=np.float64), np.asarray(power, dtype=np.float64)
        # scipy doubles every one-sided bin but DC (and Nyquist, for an even segment): power A²/2 for a sine.
        doubled = np.ones(power.shape, dtype=bool)
        doubled[0] = False
        if segment % 2 == 0:
            doubled[-1] = False
        amplitude = np.sqrt(np.where(doubled, 2.0 * power, power))

    return Spectrum(
        frequency=_read_only(frequency),
        amplitude=_read_only(amplitude),
        fs=rate,
        method=chosen_method,
        window=window,
        detrend=chosen_detrend,
        n=n,
        segment_length=segment,
    )


def _sample_rate(fs: object) -> float:
    if fs is None:
        raise AnalysisError(
            "The sample rate is unknown; set it in the project metadata to compute a spectrum."
        )
    if isinstance(fs, bool) or not isinstance(fs, int | float | np.integer | np.floating):
        raise AnalysisError(f"The sample rate must be a number of hertz, got {fs!r}.")
    rate = float(fs)
    if not (math.isfinite(rate) and rate > 0):
        raise AnalysisError(f"The sample rate must be a positive finite number of hertz, got {fs!r}.")
    return rate


def _choice[E: StrEnum](enum: type[E], value: object, what: str) -> E:
    try:
        return enum(value)
    except ValueError:
        expected = ", ".join(repr(member.value) for member in enum)
        raise AnalysisError(f"{what} must be one of {expected}, got {value!r}.") from None


def _segment_length(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | np.integer) or value < 2:
        raise AnalysisError(
            f"The Welch segment length must be a whole number of samples, at least 2, got {value!r}."
        )
    return int(value)


def _window(name: object, length: int) -> np.ndarray:
    if not isinstance(name, str):
        raise AnalysisError(f"The window must be given by name, such as 'hann', got {name!r}.")
    try:
        taper = np.asarray(signal.get_window(name, length), dtype=np.float64)
    except (ValueError, TypeError):
        raise AnalysisError(
            f"Unknown window {name!r}; use a name such as 'hann', 'hamming' or 'boxcar'."
        ) from None
    if not taper.sum() > 0:
        raise AnalysisError(f"The {name!r} window of {length} samples sums to zero; use more samples.")
    return taper


def _check_even_steps(time: np.ndarray, fs: float, where: str) -> None:
    """Raise `AnalysisError` unless every step of `time` is about 1/fs and their mean matches 1/fs closely."""
    step = 1.0 / fs
    steps = np.diff(time)
    # NaN steps fail the comparison, so a NaN time stamp is caught too.
    off = ~(np.abs(steps - step) <= STEP_TOLERANCE * step)
    if off.any():
        first = int(np.flatnonzero(off)[0])
        raise AnalysisError(
            f"Samples in {where} are not evenly spaced at the sample rate {fs:.6g} Hz: the step after "
            f"t = {time[first]:.10g} s is {steps[first]:.6g} s instead of {step:.6g} s. The range has a gap "
            "or a repeated sample, or the sample rate is wrong."
        )
    mean_step = (time[-1] - time[0]) / (time.size - 1)
    if abs(mean_step - step) > RATE_TOLERANCE * step:
        raise AnalysisError(
            f"Time steps in {where} average {mean_step:.6g} s ({1.0 / mean_step:.6g} Hz), but the sample "
            f"rate is {fs:.6g} Hz; check the sample rate in the project metadata."
        )


def _read_only(array: np.ndarray) -> np.ndarray:
    result = np.array(array, dtype=np.float64)
    result.flags.writeable = False
    return result
