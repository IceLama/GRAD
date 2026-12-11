"""XY plot: one parameter against another as points, with an optional fitted line from a saved calibration.

Only the points in view are drawn, one per point-sized pixel square once there are many (see
`thin_to_pixels`), so a 720,000-point cloud pans smoothly; the status line says when points are left out.
The line comes from a saved `CalibrationResult` whose target is Y and whose only regressor is X.
"""

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPen, QPolygonF, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QMenu,
    QSizePolicy,
    QStyleOptionGraphicsItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from grad.core.analysis import check_time_range, range_mask
from grad.core.calibration import CalibrationResult, format_equation
from grad.core.errors import GradError
from grad.ui import strings
from grad.ui.plots.axes import LabelAxisItem, format_time, format_value
from grad.ui.plots.common import MenuViewBox, ask_image_path, configure_pyqtgraph, export_image, trace_color
from grad.ui.plots.decimation import thin_to_pixels
from grad.ui.project_model import ProjectModel

POINT_SIZE = 3
FIT_PEN = pg.mkPen("#d62728", width=2)
GRID_ALPHA = 0.3
#: Decimals shown in the time range boxes; the range itself keeps the exact numbers given to `set_range`.
RANGE_DECIMALS = 3


def single_regressor_fit(result: CalibrationResult) -> tuple[float, float] | None:
    """`(slope, intercept)` of a fit with one regressor (intercept 0 if the fit has none), else None."""
    if len(result.regressors) != 1:
        return None
    slope = result.coefficient(result.regressors[0]).value
    intercept = result.intercept_coefficient
    return slope, intercept.value if intercept is not None else 0.0


class PointCloud(pg.GraphicsObject):
    """Many points that look the same, drawn with one `QPainter.drawPoints` call.

    pyqtgraph's ScatterPlotItem styles every point on its own: about 120 ms per 50,000 points on each pan.
    """

    def __init__(self, color: QColor, size: float) -> None:
        super().__init__()
        self._pen = QPen(color)
        self._pen.setWidthF(size)
        self._pen.setCosmetic(True)
        self._pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        self._size = size
        self._count = 0
        self._points = QPolygonF()
        self._bounds = QRectF()

    def set_points(self, x: np.ndarray, y: np.ndarray) -> None:
        self.prepareGeometryChange()
        self._count = len(x)
        self._points = pg.functions.arrayToQPolygonF(x, y) if self._count else QPolygonF()
        self._bounds = self._points.boundingRect() if self._count else QRectF()
        self.update()

    def count(self) -> int:
        return self._count

    def boundingRect(self) -> QRectF:
        if not self._count:
            return QRectF()
        # Points are drawn `size` pixels wide, so reach that far beyond the outermost ones.
        pixel_x, pixel_y = self.pixelWidth() or 0.0, self.pixelHeight() or 0.0
        return self._bounds.adjusted(
            -pixel_x * self._size, -pixel_y * self._size, pixel_x * self._size, pixel_y * self._size
        )

    def paint(
        self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None
    ) -> None:
        if not self._count:
            return
        # Drawn in device pixels: under a large scale (data ranges of 1e-3 and less) Qt strokes each wide
        # point as a short line in data units, which shows as a long horizontal dash.
        points = painter.transform().map(self._points)
        painter.save()
        painter.resetTransform()
        painter.setPen(self._pen)
        painter.drawPoints(points)
        painter.restore()


class XYViewBox(MenuViewBox):
    """The points hold only what is in view, so auto-range shows all the data instead of fitting the view to
    the points drawn; pyqtgraph's own auto-range stays off."""

    def __init__(self, full_rect: Callable[[], QRectF | None]) -> None:
        super().__init__()
        self._full_rect = full_rect
        super().enableAutoRange(pg.ViewBox.XYAxes, False)

    def enableAutoRange(self, axis: Any = None, enable: Any = True, x: Any = None, y: Any = None) -> None:
        wanted = bool(x) or bool(y) if (x is not None or y is not None) else enable is not False
        super().enableAutoRange(pg.ViewBox.XYAxes, False)
        if wanted:
            self.show_all()

    def autoRange(self, padding: Any = None, items: Any = None, item: Any = None) -> None:
        self.show_all()

    def show_all(self) -> None:
        full_rect = getattr(self, "_full_rect", None)  # None while pyqtgraph's own __init__ runs
        rect = full_rect() if full_rect is not None else None
        if rect is not None:
            self.setRange(rect, padding=0.02)


class XYPlot(QWidget):
    """Parameter Y against parameter X over the whole record or a time range, redrawn on every data change."""

    status_message = Signal(str)
    message = Signal(object)
    """A `UserMessage` to show."""

    def __init__(
        self,
        model: ProjectModel,
        x: str | None = None,
        y: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        configure_pyqtgraph()
        self.model = model
        self.export_folder = ""
        self._x_name: str | None = x
        self._y_name: str | None = y
        self._t_range: tuple[float, float] | None = None
        self._fit: CalibrationResult | None = None
        self._x = np.empty(0)
        self._y = np.empty(0)
        self._reason: str | None = None
        self._drawn = 0
        self._auto_view = True
        """Show all the data after each change, until the user pans or zooms."""
        self._updating = False

        self._create_toolbars()
        self.status_label = QLabel()
        self.view = XYViewBox(self._full_rect)
        self.view.context_menu_requested.connect(self._show_context_menu)
        self.view.sigRangeChangedManually.connect(self._on_manual_range)
        self.view.sigRangeChanged.connect(self._update_points)
        self.view.sigResized.connect(self._update_points)
        self.plot = pg.PlotItem(
            viewBox=self.view, axisItems={"left": LabelAxisItem("left"), "bottom": LabelAxisItem("bottom")}
        )
        self.plot.hideButtons()
        self.plot.showGrid(x=True, y=True, alpha=GRID_ALPHA)
        for name in ("left", "bottom"):
            axis = self.plot.getAxis(name)
            axis.enableAutoSIPrefix(False)
            axis.setStyle(maxTickLevel=0)  # grid lines on major ticks only, as in the time plot
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.points = PointCloud(trace_color(0), POINT_SIZE)
        self.plot.addItem(self.points)
        self.line = pg.PlotDataItem(pen=FIT_PEN)
        self.plot.addItem(self.line)
        self.plot_widget = pg.PlotWidget(plotItem=self.plot)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.range_toolbar)
        layout.addWidget(self.plot_widget, 1)
        layout.addWidget(self.status_label)

        model.project_changed.connect(self._on_project_changed)
        model.data_changed.connect(self.refresh)
        model.calibrations_changed.connect(self._on_calibrations_changed)
        self._on_project_changed()

    # --- construction -------------------------------------------------------------------------------

    def _create_toolbars(self) -> None:
        self.toolbar = QToolBar()
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.x_box = self._parameter_box()
        self.y_box = self._parameter_box()
        self.toolbar.addWidget(QLabel(strings.XY_X))
        self.toolbar.addWidget(self.x_box)
        self.toolbar.addWidget(QLabel(strings.XY_Y))
        self.toolbar.addWidget(self.y_box)
        self.toolbar.addSeparator()
        self.toolbar.addWidget(QLabel(strings.XY_FIT))
        self.fit_box = QComboBox()
        self.fit_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.fit_box.setMaximumWidth(420)
        self.fit_box.currentIndexChanged.connect(self._on_fit_chosen)
        self.toolbar.addWidget(self.fit_box)
        self.toolbar.addSeparator()
        self.action_show_all = QAction(strings.PLOT_SHOW_ALL, self)
        self.action_show_all.setToolTip(strings.PLOT_SHOW_ALL_TOOLTIP)
        self.action_show_all.triggered.connect(self.show_all)
        self.action_export_png = QAction(strings.PLOT_EXPORT_PNG, self)
        self.action_export_png.setToolTip(strings.PLOT_EXPORT_PNG_TOOLTIP)
        self.action_export_png.triggered.connect(lambda: self._export_dialog(".png"))
        self.action_export_svg = QAction(strings.PLOT_EXPORT_SVG, self)
        self.action_export_svg.setToolTip(strings.PLOT_EXPORT_SVG_TOOLTIP)
        self.action_export_svg.triggered.connect(lambda: self._export_dialog(".svg"))
        for action in (self.action_show_all, self.action_export_png, self.action_export_svg):
            self.toolbar.addAction(action)

        self.range_toolbar = QToolBar()
        self.whole_box = QCheckBox(strings.XY_WHOLE)
        self.whole_box.setToolTip(strings.XY_WHOLE_TOOLTIP)
        self.whole_box.setChecked(True)
        self.whole_box.toggled.connect(self._on_range_edited)
        self.from_box = self._time_box()
        self.to_box = self._time_box()
        self.range_label = QLabel()
        self.range_toolbar.addWidget(self.whole_box)
        self.range_toolbar.addWidget(QLabel(strings.XY_FROM))
        self.range_toolbar.addWidget(self.from_box)
        self.range_toolbar.addWidget(QLabel(strings.XY_TO))
        self.range_toolbar.addWidget(self.to_box)
        self.range_toolbar.addWidget(self.range_label)

    def _parameter_box(self) -> QComboBox:
        box = QComboBox()
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        box.setMinimumContentsLength(12)
        box.currentIndexChanged.connect(self._on_parameters_chosen)
        return box

    def _time_box(self) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setDecimals(RANGE_DECIMALS)
        box.setSuffix(strings.XY_SECONDS)
        box.setKeyboardTracking(False)
        box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        box.setEnabled(False)
        box.valueChanged.connect(self._on_range_edited)
        return box

    # --- state --------------------------------------------------------------------------------------

    @property
    def x_name(self) -> str | None:
        return self._x_name

    @property
    def y_name(self) -> str | None:
        return self._y_name

    @property
    def t_range(self) -> tuple[float, float] | None:
        """The time range of the points, `start <= time < end`; None for the whole record."""
        return self._t_range

    @property
    def fit(self) -> CalibrationResult | None:
        """The calibration whose line is drawn, if any."""
        return self._fit

    @property
    def reason(self) -> str | None:
        """Why there are no points, or None if there are."""
        return self._reason

    def data(self) -> tuple[np.ndarray, np.ndarray]:
        """X and Y of every point in the range where both values are present (not only those drawn)."""
        return self._x, self._y

    def drawn(self) -> int:
        """How many points are drawn now."""
        return self._drawn

    def status_text(self) -> str:
        return self.status_label.text()

    def line_data(self) -> tuple[np.ndarray, np.ndarray] | None:
        """The fitted line's end points, or None if no line is drawn."""
        x, y = self.line.getData()
        return None if x is None or y is None or len(x) == 0 else (np.asarray(x), np.asarray(y))

    def fit_items(self) -> list[tuple[str, bool]]:
        """The text of each choice in the line box, and whether it can be chosen."""
        model = cast(QStandardItemModel, self.fit_box.model())
        return [
            (self.fit_box.itemText(row), bool(model.item(row).isEnabled()))
            for row in range(self.fit_box.count())
        ]

    # --- changes ------------------------------------------------------------------------------------

    def set_parameters(self, x: str | None, y: str | None) -> None:
        """Plot `y` against `x`; a name the project does not have is ignored."""
        self._updating = True
        try:
            for box, name in ((self.x_box, x), (self.y_box, y)):
                index = box.findText(name) if name is not None else -1
                if index >= 0:
                    box.setCurrentIndex(index)
        finally:
            self._updating = False
        self._read_parameter_boxes()

    def set_range(self, t_range: tuple[float, float] | None) -> None:
        """Plot the points with `start <= time < end`, or all of them for None. Kept as given, not rounded."""
        self._t_range = None if t_range is None else (float(t_range[0]), float(t_range[1]))
        self._show_range()
        self._auto_view = True
        self.refresh()

    def set_fit(self, result: CalibrationResult | None) -> bool:
        """Draw the line of `result` (a choice in the line box), or none for None. False if not a choice."""
        if result is None:
            self.fit_box.setCurrentIndex(0)
            return True
        model = cast(QStandardItemModel, self.fit_box.model())
        for row in range(1, self.fit_box.count()):
            if self.fit_box.itemData(row) is result and model.item(row).isEnabled():
                self.fit_box.setCurrentIndex(row)
                return True
        return False

    def show_all(self) -> None:
        """Fit the view to all the points (and the line)."""
        self._auto_view = True
        self.view.show_all()

    def _on_parameters_chosen(self) -> None:
        if not self._updating:
            self._read_parameter_boxes()

    def _read_parameter_boxes(self) -> None:
        x = self.x_box.currentText() or None
        y = self.y_box.currentText() or None
        if (x, y) == (self._x_name, self._y_name):
            return
        self._x_name, self._y_name = x, y
        self._auto_view = True
        self._fill_fit_box()
        self.refresh()

    def _on_range_edited(self) -> None:
        if self._updating:
            return
        whole = self.whole_box.isChecked()
        self.from_box.setEnabled(not whole)
        self.to_box.setEnabled(not whole)
        self.set_range(None if whole else (self.from_box.value(), self.to_box.value()))

    def _show_range(self) -> None:
        """Show `_t_range` in the range boxes."""
        self._updating = True
        try:
            whole = self._t_range is None
            self.whole_box.setChecked(whole)
            self.from_box.setEnabled(not whole)
            self.to_box.setEnabled(not whole)
            if self._t_range is not None:
                self.from_box.setValue(self._t_range[0])
                self.to_box.setValue(self._t_range[1])
        finally:
            self._updating = False
        project = self.model.project
        clock = project is not None and project.meta.clock_time
        if self._t_range is not None and clock:
            start, end = self._t_range
            self.range_label.setText(f"  {format_time(start, True)} – {format_time(end, True)}")
        else:
            self.range_label.setText("")

    def _on_fit_chosen(self, index: int) -> None:
        if self._updating:
            return
        data = self.fit_box.itemData(index) if index > 0 else None
        self._fit = data if isinstance(data, CalibrationResult) else None
        self._draw_line()

    def _on_manual_range(self) -> None:
        self._auto_view = False

    # --- reading the project ------------------------------------------------------------------------

    def _on_project_changed(self) -> None:
        self._t_range = None
        self._fit = None
        self._auto_view = True
        self._fill_parameter_boxes(default=True)
        self._update_time_limits()
        self._show_range()
        self._fill_fit_box()
        self.refresh()

    def _on_calibrations_changed(self) -> None:
        self._fill_fit_box()
        self._draw_line()

    def _parameter_names(self) -> list[str]:
        project = self.model.project
        if project is None:
            return []
        return [name for name in project.parameters if name != project.meta.time_column]

    def _fill_parameter_boxes(self, *, default: bool = False) -> None:
        names = self._parameter_names()
        x, y = self._x_name, self._y_name
        if default:
            x = x if x in names else (names[0] if names else None)
            y = y if y in names else (names[1] if len(names) > 1 else x)
        self._updating = True
        try:
            for box, name in ((self.x_box, x), (self.y_box, y)):
                box.clear()
                box.addItems(names)
                box.setCurrentIndex(names.index(name) if name in names else -1)
        finally:
            self._updating = False
        self._x_name = self.x_box.currentText() or None
        self._y_name = self.y_box.currentText() or None

    def _update_time_limits(self) -> None:
        working = self.model.working() if self.model.project is not None else None
        time = working.time if working is not None else np.empty(0)
        finite = time[np.isfinite(time)] if time.size else time
        low, high = (float(finite.min()), float(finite.max())) if finite.size else (0.0, 0.0)
        span = max(high - low, 1.0)
        for box in (self.from_box, self.to_box):
            box.blockSignals(True)
            box.setRange(low - span, high + span)
            box.blockSignals(False)
        if self._t_range is None:
            self._updating = True
            self.from_box.setValue(low)
            self.to_box.setValue(high)
            self._updating = False

    def _fill_fit_box(self) -> None:
        project = self.model.project
        x, y = self._x_name, self._y_name
        candidates = [
            result
            for result in (project.calibrations if project is not None else ())
            if x is not None and result.target == y and x in result.regressors
        ]
        if self._fit is not None and not any(result is self._fit for result in candidates):
            self._fit = None
        self._updating = True
        try:
            self.fit_box.clear()
            self.fit_box.addItem(strings.XY_FIT_NONE, None)
            model = cast(QStandardItemModel, self.fit_box.model())
            for result in candidates:
                text = strings.XY_FIT_ITEM.format(
                    equation=format_equation(result), r2=format_value(result.r_squared)
                )
                self.fit_box.addItem(text, result)
                item = model.item(self.fit_box.count() - 1)
                if single_regressor_fit(result) is None:
                    item.setEnabled(False)
                    item.setToolTip(strings.XY_FIT_MULTI_TOOLTIP)
                else:
                    item.setToolTip(text)
                if result is self._fit:
                    self.fit_box.setCurrentIndex(self.fit_box.count() - 1)
        finally:
            self._updating = False
        self.fit_box.setEnabled(len(candidates) > 0)

    def refresh(self) -> None:
        """Read the working data again and redraw (connected to `data_changed`)."""
        if set(self._parameter_names()) != {self.x_box.itemText(i) for i in range(self.x_box.count())}:
            self._fill_parameter_boxes()
            self._fill_fit_box()
        self._update_time_limits()
        self._read_points()
        self._apply_labels()
        self._draw_line()
        if self._auto_view:
            self.view.show_all()
        self._update_points()

    def _read_points(self) -> None:
        self._x, self._y = np.empty(0), np.empty(0)
        self._reason = None
        project = self.model.project
        working = self.model.working() if project is not None else None
        x_name, y_name = self._x_name, self._y_name
        if working is None:
            self._reason = strings.PLOT_REASON_NO_WORKING_DATA
            return
        if x_name is None or y_name is None:
            self._reason = strings.XY_REASON_NO_SELECTION
            return
        for name in (x_name, y_name):
            if name not in working.df.columns:
                error = working.formula_errors.get(name)
                reason = (
                    strings.PLOT_REASON_FORMULA.format(error) if error else strings.PLOT_REASON_NO_PARAMETER
                )
                self._reason = f"{name}: {reason}"
                return
        try:
            mask = range_mask(working.time, check_time_range(self._t_range))
        except GradError as exc:
            self._reason = str(exc)
            return
        x = working.df[x_name].to_numpy(dtype=np.float64)
        y = working.df[y_name].to_numpy(dtype=np.float64)
        keep = mask & np.isfinite(x) & np.isfinite(y)
        self._x, self._y = x[keep], y[keep]
        if self._x.size == 0:
            self._reason = strings.XY_REASON_NO_POINTS

    def _label(self, name: str | None) -> str:
        project = self.model.project
        if name is None or project is None:
            return ""
        param = project.parameters.get(name)
        unit = param.unit if param is not None else ""
        return f"{name}, {unit}" if unit else name

    def _apply_labels(self) -> None:
        self.plot.setLabel("bottom", self._label(self._x_name))
        self.plot.setLabel("left", self._label(self._y_name))

    # --- drawing ------------------------------------------------------------------------------------

    def _full_rect(self) -> QRectF | None:
        if self._x.size == 0:
            return None
        x0, x1 = float(self._x.min()), float(self._x.max())
        y0, y1 = float(self._y.min()), float(self._y.max())
        line = self.line_data()
        if line is not None:
            y0, y1 = min(y0, float(line[1].min())), max(y1, float(line[1].max()))
        return QRectF(x0, y0, x1 - x0, y1 - y0)

    def _draw_line(self) -> None:
        self.legend.clear()
        coefficients = single_regressor_fit(self._fit) if self._fit is not None else None
        if self._fit is None or coefficients is None or self._x.size == 0:
            self.line.setData([], [])
            return
        slope, intercept = coefficients
        xs = np.array([float(self._x.min()), float(self._x.max())])
        self.line.setData(xs, slope * xs + intercept)
        self.legend.addItem(self.line, strings.XY_FIT_LEGEND.format(format_equation(self._fit)))

    def _update_points(self) -> None:
        if self._x.size == 0:
            self.points.set_points(np.empty(0), np.empty(0))
            self._drawn = 0
            self.status_label.setText(strings.XY_NO_DATA.format(self._reason or strings.XY_REASON_NO_POINTS))
            return
        (x0, x1), (y0, y1) = self.view.viewRange()
        size = self.view.boundingRect().size()
        chosen = thin_to_pixels(
            self._x, self._y, (x0, x1), (y0, y1), (size.width(), size.height()), cell=POINT_SIZE
        )
        indices = chosen.indices
        self.points.set_points(self._x[indices], self._y[indices])
        self._drawn = self.points.count()
        total = int(self._x.size)
        if chosen.thinned:
            text = strings.XY_THINNED.format(
                total=total, in_view=chosen.in_view, shown=self._drawn, cell=POINT_SIZE
            )
        elif chosen.in_view < total:
            text = strings.XY_IN_VIEW.format(total=total, in_view=chosen.in_view)
        else:
            text = strings.XY_POINTS.format(total)
        self.status_label.setText(text)

    # --- menu and export ----------------------------------------------------------------------------

    def _show_context_menu(self, _view: MenuViewBox, position: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction(strings.PLOT_SHOW_ALL, self.show_all)
        menu.addSeparator()
        menu.addAction(strings.PLOT_EXPORT_PNG, lambda: self._export_dialog(".png"))
        menu.addAction(strings.PLOT_EXPORT_SVG, lambda: self._export_dialog(".svg"))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(position)

    def detach(self) -> None:
        """Stop following the model, before the plot is closed."""
        self.model.project_changed.disconnect(self._on_project_changed)
        self.model.data_changed.disconnect(self.refresh)
        self.model.calibrations_changed.disconnect(self._on_calibrations_changed)

    def export_image(self, path: Path) -> bool:
        failure = export_image(self.plot, path)
        if failure is not None:
            self.message.emit(failure)
            return False
        self.export_folder = os.fspath(path.parent)
        self.status_message.emit(strings.STATUS_IMAGE_SAVED.format(path.name))
        return True

    def _export_dialog(self, suffix: str) -> None:
        path = ask_image_path(self, self.export_folder, suffix)
        if path is not None:
            self.export_image(path)
