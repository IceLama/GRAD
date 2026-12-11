"""The two plots of a calibration: residuals against time, and measured against fitted with the y = x line.

Both read core `fitted_values`. Long records are thinned for display only, one point per small pixel square
(every outlier stays); the numbers are never changed. `render_pngs` draws both plots off screen for the
protocol.
"""

import os
import tempfile
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSize
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QHBoxLayout, QWidget

from grad.core.calibration import FitValues
from grad.ui import strings
from grad.ui.plots.axes import LabelAxisItem, TimeAxisItem
from grad.ui.plots.common import configure_pyqtgraph, export_image, trace_color
from grad.ui.plots.decimation import thin_to_pixels
from grad.ui.plots.xy_plot import FIT_PEN, GRID_ALPHA, POINT_SIZE, PointCloud

#: Display size the points are thinned for; the plots are rarely larger.
THIN_SIZE = (1600.0, 1000.0)
#: Size of each plot in the protocol, in pixels (PNG at twice that).
PNG_SIZE = (640, 420)


def _thinned(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    finite = np.isfinite(x) & np.isfinite(y)
    if not finite.any():
        return np.empty(0), np.empty(0)
    x_range = (float(np.min(x[finite])), float(np.max(x[finite])))
    y_range = (float(np.min(y[finite])), float(np.max(y[finite])))
    kept = thin_to_pixels(x, y, x_range, y_range, THIN_SIZE).indices
    return x[kept], y[kept]


class CalibrationPlots(QWidget):
    """Residuals against time and measured against fitted, side by side."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        configure_pyqtgraph()
        self.time_axis = TimeAxisItem()
        self.residual_plot = pg.PlotItem(axisItems={"bottom": self.time_axis, "left": LabelAxisItem("left")})
        self.fitted_plot = pg.PlotItem(
            axisItems={"bottom": LabelAxisItem("bottom"), "left": LabelAxisItem("left")}
        )
        for plot in (self.residual_plot, self.fitted_plot):
            plot.hideButtons()
            plot.setMenuEnabled(False)
            plot.showGrid(x=True, y=True, alpha=GRID_ALPHA)
            for name in ("left", "bottom"):
                axis = plot.getAxis(name)
                axis.enableAutoSIPrefix(False)
                axis.setStyle(maxTickLevel=0)
        self.residual_plot.setTitle(strings.CALIBRATION_RESIDUAL_PLOT)
        self.fitted_plot.setTitle(strings.CALIBRATION_FITTED_PLOT)
        self.residual_points = PointCloud(trace_color(0), POINT_SIZE)
        self.zero_line = pg.InfiniteLine(pos=0.0, angle=0, pen=FIT_PEN)
        self.residual_plot.addItem(self.residual_points)
        self.residual_plot.addItem(self.zero_line)
        self.fitted_points = PointCloud(trace_color(0), POINT_SIZE)
        self.identity_line = pg.PlotDataItem(pen=FIT_PEN)
        self.fitted_plot.addItem(self.fitted_points)
        self.fitted_plot.addItem(self.identity_line)
        self.residual_widget = pg.PlotWidget(plotItem=self.residual_plot)
        self.fitted_widget = pg.PlotWidget(plotItem=self.fitted_plot)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.residual_widget)
        layout.addWidget(self.fitted_widget)
        self._values: FitValues | None = None

    def set_values(self, values: FitValues | None, target_label: str = "", clock: bool = False) -> None:
        """Show `values` (None clears the plots). `target_label` names the target, with its unit."""
        self._values = values
        self.time_axis.set_clock(clock)
        self.residual_plot.getAxis("left").setLabel(strings.CALIBRATION_RESIDUAL_AXIS.format(target_label))
        self.fitted_plot.getAxis("bottom").setLabel(strings.CALIBRATION_FITTED_AXIS.format(target_label))
        self.fitted_plot.getAxis("left").setLabel(strings.CALIBRATION_MEASURED_AXIS.format(target_label))
        if values is None or len(values) == 0:
            self.residual_points.set_points(np.empty(0), np.empty(0))
            self.fitted_points.set_points(np.empty(0), np.empty(0))
            self.identity_line.setData([], [])
            return
        self.residual_points.set_points(*_thinned(values.time, values.residual))
        self.fitted_points.set_points(*_thinned(values.fitted, values.measured))
        low = float(min(np.min(values.fitted), np.min(values.measured)))
        high = float(max(np.max(values.fitted), np.max(values.measured)))
        self.identity_line.setData([low, high], [low, high])
        for plot, (x, y) in (
            (self.residual_plot, (values.time, values.residual)),
            (self.fitted_plot, (values.fitted, values.measured)),
        ):
            x_low, x_high = float(np.min(x)), float(np.max(x))
            y_low, y_high = float(np.min(y)), float(np.max(y))
            if y_low == y_high:
                y_low, y_high = y_low - 1.0, y_high + 1.0
            if x_low == x_high:
                x_low, x_high = x_low - 1.0, x_high + 1.0
            plot.getViewBox().setRange(xRange=(x_low, x_high), yRange=(y_low, y_high), padding=0.05)

    def values(self) -> FitValues | None:
        return self._values

    def drawn(self) -> tuple[int, int]:
        """Points drawn in the residual and in the measured-vs-fitted plot."""
        return self.residual_points.count(), self.fitted_points.count()

    def render_pngs(self) -> list[tuple[str, bytes]]:
        """Both plots as PNG images with their captions, drawn at `PNG_SIZE` whether shown or not."""
        images: list[tuple[str, bytes]] = []
        with tempfile.TemporaryDirectory() as folder:
            for caption, widget, plot in (
                (strings.CALIBRATION_RESIDUAL_PLOT, self.residual_widget, self.residual_plot),
                (strings.CALIBRATION_FITTED_PLOT, self.fitted_widget, self.fitted_plot),
            ):
                old_size = widget.size()
                _resize_now(widget, QSize(*PNG_SIZE))
                path = Path(folder) / "plot.png"
                try:
                    if export_image(plot, path) is None:
                        images.append((caption, path.read_bytes()))
                        os.remove(path)
                finally:
                    _resize_now(widget, old_size)
        return images


def _resize_now(widget: pg.PlotWidget, size: QSize) -> None:
    """Resize `widget` and lay its plot out at once, even while it is hidden (Qt then defers the resize
    event until the widget is shown)."""
    old = widget.size()
    widget.resize(size)
    widget.resizeEvent(QResizeEvent(size, old))
