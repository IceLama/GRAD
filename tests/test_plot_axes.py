import math

import pyqtgraph as pg
import pytest
from PySide6.QtGui import QFontMetricsF
from pytestqt.qtbot import QtBot

from grad.ui import strings
from grad.ui.plots.axes import (
    CLOCK_STEPS,
    LabelAxisItem,
    TimeAxisItem,
    clock_decimals,
    format_clock,
    format_seconds,
    format_time,
    format_value,
)


@pytest.mark.parametrize(
    ("seconds", "decimals", "text"),
    [
        (0.0, None, "00:00:00"),
        (45000.125, None, "12:30:00.125"),
        (45000.1, None, "12:30:00.1"),
        (45000.125, 1, "12:30:00.1"),
        (45000.0, 3, "12:30:00.000"),
        (86399.9996, 3, "+1 сут. 00:00:00.000"),  # rounding reaches the next midnight
        (86400.0 + 5.0, None, "+1 сут. 00:00:05"),
        (-5.0, None, "-1 сут. 23:59:55"),
        (3 * 86400.0 + 3661.5, 0, "+3 сут. 01:01:02"),
    ],
)
def test_format_clock(seconds: float, decimals: int | None, text: str) -> None:
    assert format_clock(seconds, decimals) == text


def test_format_clock_of_nan_and_inf() -> None:
    assert format_clock(math.nan) == strings.NO_VALUE
    assert format_clock(math.inf) == strings.NO_VALUE


def test_values_and_seconds_for_display() -> None:
    assert format_value(math.nan) == strings.NO_VALUE
    assert format_value(1.23456789e-7) == "1.23457e-07"
    assert format_value(-math.inf) == "-inf"
    assert format_seconds(45000.125) == "45000.125"
    assert format_time(45000.125, clock=True) == "12:30:00.125"
    assert format_time(45000.125, clock=False) == "45000.125"


@pytest.mark.parametrize(
    ("spacing", "decimals"),
    [(5.0, 0), (1.0, 0), (0.5, 1), (0.25, 2), (0.1, 1), (0.05, 2), (0.025, 3), (1e-9, 6)],
)
def test_clock_decimals(spacing: float, decimals: int) -> None:
    assert clock_decimals(spacing) == decimals


def test_time_axis_in_seconds_and_clock_time(qtbot: QtBot) -> None:
    axis = TimeAxisItem()
    assert not axis.clock
    assert axis.labelText == strings.AXIS_SECONDS
    seconds = axis.tickSpacing(0.0, 100.0, 800)
    assert seconds[0][0] in (10.0, 20.0, 25.0, 50.0)

    axis.set_clock(True)
    assert axis.clock and axis.labelText == strings.AXIS_CLOCK
    # Two hours over 800 px: about 9 labels, so a clock step of 15 or 30 minutes, minor ticks dividing it.
    major, minor = axis.tickSpacing(43200.0, 43200.0 + 7200.0, 800)
    assert major[0] in CLOCK_STEPS and major[0] >= 7200.0 / 9
    assert major[0] % minor[0] == 0
    assert axis.tickStrings([43200.0, 44100.0], 1.0, 900.0) == ["12:00:00", "12:15:00"]
    assert axis.tickStrings([43200.25, 43200.5], 1.0, 0.25) == ["12:00:00.25", "12:00:00.50"]
    # Below a second the steps are decimal, as for seconds.
    assert axis.tickSpacing(43200.0, 43200.5, 800)[0][0] < 1.0
    # Many days: whole days.
    assert axis.tickSpacing(0.0, 30 * 86400.0, 800)[0][0] % 86400.0 == 0
    # Nothing to space.
    assert axis.tickSpacing(5.0, 5.0, 800) == TimeAxisItem().tickSpacing(5.0, 5.0, 800)

    axis.set_clock(False)
    assert axis.tickStrings([43200.0], 1.0, 900.0) == ["43200"]


def label_text(axis: LabelAxisItem) -> str:
    assert axis.label is not None
    return axis.label.toPlainText()


def test_long_axis_label_is_shortened_to_fit(qtbot: QtBot) -> None:
    widget = pg.GraphicsLayoutWidget()
    qtbot.addWidget(widget)
    axis = LabelAxisItem("left")
    plot = widget.ci.addPlot(axisItems={"left": axis})
    name = "Очень длинное имя параметра <мост> & датчик.T, мВ"
    plot.setLabel("left", name)
    assert axis.label is not None
    # Fonts differ between systems, so the tall size is taken from the label's own width.
    needed = QFontMetricsF(axis.label.font()).horizontalAdvance(name) + LabelAxisItem.LABEL_MARGIN_PX
    tall = int(needed) + 200
    widget.resize(400, tall)
    widget.show()
    qtbot.waitExposed(widget)
    qtbot.waitUntil(lambda: axis.size().height() > needed)
    assert axis.labelText == name
    assert axis.toolTip() == name
    assert label_text(axis) == name  # fits: shown as typed, not as HTML

    widget.resize(400, 120)
    qtbot.waitUntil(lambda: label_text(axis) != name)
    shown = label_text(axis)
    assert shown.endswith("…") and name.startswith(shown[:-1])
    assert axis.toolTip() == name

    widget.resize(400, tall)
    qtbot.waitUntil(lambda: label_text(axis) == name)
