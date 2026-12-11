"""Axes and display formatting shared by the plots.

Values are rounded only here, for display, by significant digits; nothing stored is touched.
"""

import html
import math
from typing import Any

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetricsF
from shiboken6 import isValid

from grad.core.loaders.csv import parse_hms
from grad.ui import strings

SECONDS_PER_DAY = 86_400.0
#: Tick steps on a clock-time axis, in seconds: 1, 2, 5, 10, 15, 30 s; 1 ... 30 min; 1 ... 12 h; 1 day.
CLOCK_STEPS: tuple[float, ...] = (
    1, 2, 5, 10, 15, 30,
    60, 120, 300, 600, 900, 1800,
    3600, 7200, 10800, 21600, 43200, 86400,
)  # fmt: skip
#: Minor ticks of each clock step: the largest smaller step that divides it.
_CLOCK_MINOR: dict[float, float] = {
    step: max((s for s in CLOCK_STEPS if s < step and step % s == 0), default=step / 2)
    for step in CLOCK_STEPS
}
#: Pixels a clock label needs, with room around it.
CLOCK_LABEL_PX = 90
VALUE_FORMAT = ".6g"


def format_value(value: float) -> str:
    """A parameter value for display: 6 significant digits; "—" for NaN."""
    if math.isnan(value):
        return strings.NO_VALUE
    return format(value, VALUE_FORMAT)


def format_seconds(seconds: float) -> str:
    """Seconds for display: 10 significant digits keep milliseconds of a time of day."""
    return f"{seconds:.10g}"


def format_clock(seconds: float, decimals: int | None = None) -> str:
    """Seconds since midnight as `HH:MM:SS[.fff]`; another day is marked, e.g. `+1 сут. 00:00:05`.

    `decimals=None` shows up to 6 decimals, without trailing zeros.
    """
    if not math.isfinite(seconds):
        return strings.NO_VALUE
    day = math.floor(seconds / SECONDS_PER_DAY)
    rest = seconds - day * SECONDS_PER_DAY
    places = 6 if decimals is None else decimals
    scaled = round(rest * 10**places)
    whole, fraction = divmod(scaled, 10**places)
    if whole >= SECONDS_PER_DAY:  # rounding reached the next midnight
        day, whole = day + 1, whole - int(SECONDS_PER_DAY)
    hours, remainder = divmod(int(whole), 3600)
    minutes, secs = divmod(remainder, 60)
    text = f"{hours:02d}:{minutes:02d}:{secs:02d}"
    if places:
        digits = f"{fraction:0{places}d}"
        if decimals is None:
            digits = digits.rstrip("0")
        if digits:
            text += "." + digits
    if day:
        text = strings.CLOCK_DAY.format(day=day, time=text)
    return text


def format_time(seconds: float, clock: bool) -> str:
    """A time for readouts: clock time or seconds."""
    return format_clock(seconds) if clock else format_seconds(seconds)


def parse_time(text: str) -> float | None:
    """A time the user typed: seconds (`12.5` or `12,5`) or clock time `HH:MM:SS[.fff]`; None if neither."""
    text = text.strip()
    if not text:
        return None
    if ":" in text:
        values, bad, _ = parse_hms([text])
        value = float(values[0])
        return value if not bad and math.isfinite(value) else None
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def time_text(seconds: float, clock: bool) -> str:
    """A time for range fields: clock time within the first day when `clock`, else seconds."""
    if clock and 0.0 <= seconds < SECONDS_PER_DAY:
        return format_clock(seconds)
    return format_seconds(seconds)


def clock_decimals(spacing: float) -> int:
    """Decimals that write ticks `spacing` seconds apart exactly (0.25 s needs 2), at most 6."""
    for decimals in range(7):
        scaled = spacing * 10**decimals
        rounded = round(scaled)
        if rounded >= 1 and abs(scaled - rounded) <= 1e-6 * scaled:
            return decimals
    return 6


class LabelAxisItem(pg.AxisItem):
    """An axis whose label is shortened with "…" to fit along the axis; the full label is the tooltip.

    Ten stacked rows leave each Y axis shorter than a long parameter name, and pyqtgraph would let the labels
    of neighbouring rows run into each other. The label is plain text, so names with `<` or `&` show as typed.
    """

    #: Pixels kept free at the ends of the axis.
    LABEL_MARGIN_PX = 8

    def __init__(self, orientation: str, **kwargs: Any) -> None:
        self._shown_label = ""
        super().__init__(orientation, **kwargs)

    def full_label(self) -> str:
        units = f" ({self.labelUnitPrefix}{self.labelUnits})" if self.labelUnits else ""
        return f"{self.labelText}{units}"

    def shown_label(self) -> str:
        """The label as it fits now."""
        text = self.full_label()
        vertical = self.orientation in ("left", "right")
        length = self.size().height() if vertical else self.size().width()
        if self.label is None or not isValid(self.label) or length <= 0:
            return text
        metrics = QFontMetricsF(self.label.font())
        return metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(length - self.LABEL_MARGIN_PX, 0.0))

    def labelString(self) -> str:
        style = ";".join(f"{key}: {value}" for key, value in self.labelStyle.items())
        self._shown_label = self.shown_label()
        return f"<span style='{style}'>{html.escape(self._shown_label)}</span>"

    def setLabel(
        self,
        text: str | None = None,
        units: str | None = None,
        unitPrefix: str | None = None,
        siPrefixEnableRanges: tuple[tuple[float, float], ...] | None = None,
        unitPower: int | float = 1,
        **kwargs: Any,
    ) -> None:
        super().setLabel(text, units, unitPrefix, siPrefixEnableRanges, unitPower, **kwargs)
        self.setToolTip(self.full_label())

    def resizeEvent(self, ev: Any = None) -> None:
        if self.label is not None and not isValid(self.label):
            return  # Qt is shutting down and has already deleted the label's item
        if self.label is not None and self.shown_label() != self._shown_label:
            self.label.setHtml(self.labelString())
        super().resizeEvent(ev)


class TimeAxisItem(pg.AxisItem):
    """Bottom axis of a time plot: seconds, or clock time (`HH:MM:SS`) with ticks on whole clock steps."""

    def __init__(self, clock: bool = False, **kwargs: Any) -> None:
        super().__init__("bottom", **kwargs)
        self.enableAutoSIPrefix(False)
        self._clock = clock
        self._update_label()

    @property
    def clock(self) -> bool:
        return self._clock

    def set_clock(self, clock: bool) -> None:
        if clock == self._clock:
            return
        self._clock = clock
        self._update_label()
        self.picture = None
        self.update()

    def _update_label(self) -> None:
        self.setLabel(strings.AXIS_CLOCK if self._clock else strings.AXIS_SECONDS)

    def tickSpacing(self, minVal: float, maxVal: float, size: float) -> list[Any]:
        span = maxVal - minVal
        if not self._clock or span <= 0 or not math.isfinite(span):
            return super().tickSpacing(minVal, maxVal, size)
        wanted = span / max(size / CLOCK_LABEL_PX, 1.0)
        major = next((step for step in CLOCK_STEPS if step >= wanted), None)
        if major is None:  # many days: whole days, as many as fit
            major = SECONDS_PER_DAY * math.ceil(wanted / SECONDS_PER_DAY)
            return [(major, 0.0), (SECONDS_PER_DAY, 0.0)]
        if wanted < 1:  # below a second: decimal steps, as for seconds
            return super().tickSpacing(minVal, maxVal, size)
        return [(major, 0.0), (_CLOCK_MINOR[major], 0.0)]

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        if not self._clock:
            return super().tickStrings(values, scale, spacing)
        decimals = clock_decimals(spacing)
        return [format_clock(value, decimals) for value in values]
