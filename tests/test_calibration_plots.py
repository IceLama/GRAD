"""Calibration plots, the point cloud they share with the XY plot, and the Shift samples dialog."""

import numpy as np
import pyqtgraph as pg
from PySide6.QtGui import QColor, QImage
from pytestqt.qtbot import QtBot

from grad.core.calibration import FitValues
from grad.ui import strings
from grad.ui.dialogs.shift_dialog import ShiftDialog
from grad.ui.plots.calibration_plots import PNG_SIZE, CalibrationPlots
from grad.ui.plots.common import PNG_SCALE
from grad.ui.plots.decimation import XY_DRAW_ALL
from grad.ui.plots.xy_plot import PointCloud


def values(n: int, scale: float = 1.0) -> FitValues:
    time = np.arange(n) / 16.0
    measured = scale * np.sin(time)
    fitted = measured + scale * 0.01 * np.cos(3 * time)
    return FitValues(time, measured, fitted, measured - fitted)


def test_plots_show_values_and_clear(qtbot: QtBot) -> None:
    plots = CalibrationPlots()
    qtbot.addWidget(plots)
    plots.set_values(values(200), "Мост 1.T, мВ")
    assert plots.drawn() == (200, 200)
    assert plots.fitted_plot.getAxis("left").labelText == strings.CALIBRATION_MEASURED_AXIS.format(
        "Мост 1.T, мВ"
    )
    assert plots.values() is not None
    plots.set_values(None)
    assert plots.drawn() == (0, 0) and plots.values() is None


def test_long_records_are_thinned_for_display_only(qtbot: QtBot) -> None:
    plots = CalibrationPlots()
    qtbot.addWidget(plots)
    long = values(200_000)
    plots.set_values(long, "y")
    residual, fitted = plots.drawn()
    assert XY_DRAW_ALL < residual < len(long) and fitted < len(long)
    assert plots.values() is long  # the values themselves are untouched


def test_constant_values_still_get_a_range(qtbot: QtBot) -> None:
    plots = CalibrationPlots()
    qtbot.addWidget(plots)
    flat = FitValues(np.zeros(20), np.ones(20), np.ones(20), np.zeros(20))
    plots.set_values(flat, "y", clock=True)
    assert plots.time_axis.clock
    assert plots.drawn() == (20, 20)


def test_pngs_have_the_protocol_size_while_hidden(qtbot: QtBot) -> None:
    plots = CalibrationPlots()
    qtbot.addWidget(plots)
    plots.set_values(values(100), "y")
    images = plots.render_pngs()
    assert [caption for caption, _ in images] == [
        strings.CALIBRATION_RESIDUAL_PLOT,
        strings.CALIBRATION_FITTED_PLOT,
    ]
    for _, data in images:
        image = QImage.fromData(data)
        assert (image.width(), image.height()) == (PNG_SIZE[0] * PNG_SCALE, PNG_SIZE[1] * PNG_SCALE)


def coloured_runs(image: QImage, colour: QColor) -> int:
    """Longest horizontal run of pixels close to `colour`."""
    longest = 0
    for y in range(image.height()):
        run = 0
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            close = abs(pixel.red() - colour.red()) + abs(pixel.green() - colour.green()) < 60
            run = run + 1 if close and abs(pixel.blue() - colour.blue()) < 60 else 0
            longest = max(longest, run)
    return longest


def test_points_stay_points_at_tiny_data_ranges(qtbot: QtBot) -> None:
    colour = QColor("#1f77b4")
    view = pg.ViewBox()
    widget = pg.PlotWidget(viewBox=view)
    qtbot.addWidget(widget)
    widget.resize(300, 200)
    cloud = PointCloud(colour, 3)
    x = np.linspace(0.0, 1e-3, 12)
    cloud.set_points(x, x)
    widget.addItem(cloud)
    view.setRange(xRange=(0.0, 1e-3), yRange=(0.0, 1e-3), padding=0.0)
    widget.show()
    qtbot.waitExposed(widget)
    image = widget.grab().toImage()
    assert 0 < coloured_runs(image, colour) <= 6  # 3-pixel squares, not long dashes


def test_shift_dialog(qtbot: QtBot) -> None:
    dialog = ShiftDialog(["Мост 1.T", "Мост 2"], 100, 16.0)
    qtbot.addWidget(dialog)
    assert dialog.samples() == -1  # later by default
    assert dialog.count.maximum() == 99
    dialog.set_samples(4)
    assert dialog.samples() == 4 and dialog.earlier.isChecked()
    assert dialog.seconds.text() == strings.SHIFT_SECONDS.format("0.25")
    dialog.set_samples(-2)
    assert dialog.samples() == -2
    no_rate = ShiftDialog(["a"], 2, None)
    qtbot.addWidget(no_rate)
    assert no_rate.seconds.text() == strings.SHIFT_NO_SAMPLE_RATE
    assert no_rate.count.maximum() == 1
