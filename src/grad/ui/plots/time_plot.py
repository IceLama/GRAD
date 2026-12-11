"""Time plot: parameters against time, stacked or overlaid, with a crosshair, range selection and actions.

The plot reads the working data from `ProjectModel` and changes it only by appending journal operations
through the model. It redraws by itself on `data_changed`, keeping the view.
"""

import math
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import numpy as np
import pyqtgraph as pg
from pyqtgraph.GraphicsScene import GraphicsScene
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from grad.core.analysis import range_stats
from grad.core.errors import GradError
from grad.core.operations import Crop, CutMode, CutRange, Statistic, ZeroOffset
from grad.core.project import ParameterSource
from grad.ui import strings
from grad.ui.panels.parameter_list import names_from_mime
from grad.ui.plots.axes import LabelAxisItem, TimeAxisItem, format_time, format_value
from grad.ui.plots.common import (
    MenuViewBox,
    ask_image_path,
    configure_pyqtgraph,
    export_image,
    trace_color,
)
from grad.ui.plots.decimation import MinMaxPyramid, is_sorted_time, time_gaps
from grad.ui.plots.range_panel import RangePanel, StatsRow
from grad.ui.project_model import ProjectModel

#: Width of every left axis in pixels, so the rows of a stacked plot line up.
LEFT_AXIS_WIDTH = 84
#: Statistics follow a dragged range after this pause, in milliseconds.
STATS_DELAY_MS = 50
#: Crosshair updates per second at most.
CROSSHAIR_RATE = 60
#: Plot width assumed before the widget is laid out, in pixels.
DEFAULT_WIDTH_PX = 1000
REGION_BRUSH = QColor(30, 120, 220, 40)
GRID_ALPHA = 0.3
CROSSHAIR_PEN = pg.mkPen(QColor(80, 80, 80), width=1, style=Qt.PenStyle.DashLine)


class PlotMode(StrEnum):
    STACKED = "stacked"
    """One row per parameter, X axes linked."""
    OVERLAY = "overlay"
    """All parameters on one Y axis, with a legend."""


def nearest_index(time: np.ndarray, t: float, is_sorted: bool) -> int | None:
    """Index of the sample nearest to `t` (the earlier one on a tie); the first or last sample when `t` is
    outside the data. None if there is no sample or `t` is not a number."""
    n = len(time)
    if n == 0 or not math.isfinite(t):
        return None
    if is_sorted:
        i = int(np.searchsorted(time, t, side="left"))
        if i <= 0:
            return 0
        if i >= n:
            return n - 1
        return i if time[i] - t < t - time[i - 1] else i - 1
    distance = np.abs(time - t)
    if np.isnan(distance).all():
        return None
    return int(np.nanargmin(distance))


class TimeViewBox(MenuViewBox):
    """View of one plot row. Right-drag selects a range; auto-range on X shows the whole record; the context
    menu is the time plot's own (in Russian)."""

    range_dragged = Signal(float, float, bool)
    """start, end, finished."""

    def __init__(self, full_x: Callable[[], tuple[float, float] | None], trace: str | None = None) -> None:
        super().__init__()
        self._full_x = full_x
        self.trace = trace
        """The parameter of this row in stacked mode; None in overlay mode."""
        self.setAutoVisible(y=True)

    def mouseDragEvent(self, ev: Any, axis: int | None = None) -> None:
        if axis is None and ev.button() == Qt.MouseButton.RightButton:
            ev.accept()
            start = self.mapSceneToView(ev.buttonDownScenePos()).x()
            end = self.mapSceneToView(ev.scenePos()).x()
            self.range_dragged.emit(float(start), float(end), bool(ev.isFinish()))
            return
        super().mouseDragEvent(ev, axis)

    def enableAutoRange(self, axis: Any = None, enable: Any = True, x: Any = None, y: Any = None) -> None:
        # Curves hold only what is visible, so auto-range on X would fit the view to itself: show the record.
        if x is not None or y is not None:
            super().enableAutoRange(axis, enable, x, y)
            return
        if enable is not False and axis in (None, pg.ViewBox.XYAxes, "xy", pg.ViewBox.XAxis, "x"):
            if axis in (None, pg.ViewBox.XYAxes, "xy"):
                super().enableAutoRange(pg.ViewBox.YAxis, enable)
            super().enableAutoRange(pg.ViewBox.XAxis, False)
            self.show_full_x()
            return
        super().enableAutoRange(axis, enable)

    def autoRange(self, padding: Any = None, items: Any = None, item: Any = None) -> None:
        self.enableAutoRange()

    def show_full_x(self) -> None:
        full_x = getattr(self, "_full_x", None)  # None while pyqtgraph's own __init__ runs
        full = full_x() if full_x is not None else None
        if full is not None:
            self.setXRange(full[0], full[1], padding=0)


class PlotCanvas(pg.GraphicsLayoutWidget):
    """The plot area; accepts parameters dropped from the parameter list."""

    names_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:
        if names_from_mime(ev.mimeData()):
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev: QDragMoveEvent) -> None:
        if names_from_mime(ev.mimeData()):
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dropEvent(self, ev: QDropEvent) -> None:
        names = names_from_mime(ev.mimeData())
        if not names:
            ev.ignore()
            return
        ev.acceptProposedAction()
        self.names_dropped.emit(names)


@dataclass(eq=False)
class _Trace:
    name: str
    color: QColor
    values: np.ndarray | None = None
    """Working data of the parameter, or None while it has none (see `reason`)."""
    pyramid: MinMaxPyramid | None = None
    reason: str | None = None
    plot: pg.PlotItem | None = None
    curve: pg.PlotDataItem | None = field(default=None)


class TimePlot(QWidget):
    """Parameters against time. Add them by dropping from the parameter list or with `add_parameters`."""

    spectrum_requested = Signal(object, object)
    """Parameter names (tuple), time range (t1, t2)."""
    calibration_range_requested = Signal(float, float)
    status_message = Signal(str)
    message = Signal(object)
    """A `UserMessage` to show, e.g. when an image could not be saved."""

    def __init__(self, model: ProjectModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        configure_pyqtgraph()
        self.model = model
        self.export_folder = ""
        """Folder the image dialogs start in."""
        self._traces: list[_Trace] = []
        self._mode = PlotMode.STACKED
        self._time = np.empty(0)
        self._time_sorted = True
        self._time_gaps = np.empty(0, dtype=np.intp)
        self._clock = False
        self._clock_available = False
        self._plots: list[pg.PlotItem] = []
        self._views: list[TimeViewBox] = []
        """The view of each plot row, in the same order as `_plots`."""
        self._lines: list[pg.InfiniteLine] = []
        self._regions: list[pg.LinearRegionItem] = []
        self._range: tuple[float, float] | None = None
        self._crosshair_t: float | None = None
        self._colors_used = 0
        self._syncing_regions = False
        self._view_set = False

        self._create_toolbar()
        self.canvas = PlotCanvas()
        self.canvas.names_dropped.connect(self.add_parameters)
        self.values_table = self._create_values_table()
        self.range_panel = RangePanel()
        self.range_panel.hide()
        self.range_panel.cut_requested.connect(self.cut)
        self.range_panel.crop_requested.connect(self.crop)
        self.range_panel.zero_offset_requested.connect(self.zero_offset)
        self.range_panel.spectrum_requested.connect(self.request_spectrum)
        self.range_panel.calibration_requested.connect(self.send_to_calibration)
        self.range_panel.clear_requested.connect(self.clear_range)

        side = QSplitter(Qt.Orientation.Vertical)
        side.addWidget(self.values_table)
        side.addWidget(self.range_panel)
        side.setStretchFactor(1, 2)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.canvas)
        self.splitter.addWidget(side)
        self.splitter.setStretchFactor(0, 4)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([900, 320])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.splitter, 1)

        self._stats_timer = QTimer(self)
        self._stats_timer.setSingleShot(True)
        self._stats_timer.setInterval(STATS_DELAY_MS)
        self._stats_timer.timeout.connect(self._update_stats)
        scene = cast(GraphicsScene, self.canvas.scene())
        self._mouse_proxy = pg.SignalProxy(
            scene.sigMouseMoved, rateLimit=CROSSHAIR_RATE, slot=self._on_mouse_moved
        )
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self.clear_range)

        model.project_changed.connect(self._on_project_changed)
        model.data_changed.connect(self.refresh)
        self._on_project_changed()

    # --- construction -------------------------------------------------------------------------------

    def _create_toolbar(self) -> None:
        self.toolbar = QToolBar()
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        modes = QActionGroup(self)
        self.action_stacked = self._toolbar_action(strings.PLOT_STACKED, strings.PLOT_STACKED_TOOLTIP)
        self.action_overlay = self._toolbar_action(strings.PLOT_OVERLAY, strings.PLOT_OVERLAY_TOOLTIP)
        for action, mode in (
            (self.action_stacked, PlotMode.STACKED),
            (self.action_overlay, PlotMode.OVERLAY),
        ):
            action.setCheckable(True)
            modes.addAction(action)
            action.triggered.connect(lambda _checked=False, m=mode: self.set_mode(m))
        self.action_stacked.setChecked(True)
        self.toolbar.addSeparator()
        self.action_select_range = self._toolbar_action(
            strings.PLOT_SELECT_RANGE, strings.PLOT_SELECT_RANGE_TOOLTIP, self.select_middle_range
        )
        self.action_clock = self._toolbar_action(strings.PLOT_CLOCK, strings.PLOT_CLOCK_TOOLTIP)
        self.action_clock.setCheckable(True)
        self.action_clock.toggled.connect(self.set_clock)
        self.action_show_all = self._toolbar_action(
            strings.PLOT_SHOW_ALL, strings.PLOT_SHOW_ALL_TOOLTIP, self.show_all
        )
        self.toolbar.addSeparator()
        self.action_export_png = self._toolbar_action(
            strings.PLOT_EXPORT_PNG, strings.PLOT_EXPORT_PNG_TOOLTIP, lambda: self._export_dialog(".png")
        )
        self.action_export_svg = self._toolbar_action(
            strings.PLOT_EXPORT_SVG, strings.PLOT_EXPORT_SVG_TOOLTIP, lambda: self._export_dialog(".svg")
        )
        self.toolbar.addSeparator()
        self.action_clear = self._toolbar_action(strings.PLOT_CLEAR, strings.PLOT_CLEAR_TOOLTIP, self.clear)

    def _toolbar_action(self, text: str, tooltip: str, slot: Callable[[], object] | None = None) -> QAction:
        action = QAction(text, self)
        action.setToolTip(tooltip)
        if slot is not None:
            action.triggered.connect(lambda _checked=False: slot())
        self.toolbar.addAction(action)
        return action

    def _create_values_table(self) -> QTableWidget:
        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels([strings.VALUES_PARAMETER, strings.VALUES_VALUE])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._values_menu)
        remove = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), table)
        remove.setContext(Qt.ShortcutContext.WidgetShortcut)
        remove.activated.connect(self._remove_selected)
        return table

    # --- state --------------------------------------------------------------------------------------

    @property
    def traces(self) -> tuple[str, ...]:
        """Parameters on the plot, in order."""
        return tuple(trace.name for trace in self._traces)

    @property
    def mode(self) -> PlotMode:
        return self._mode

    @property
    def plots(self) -> tuple[pg.PlotItem, ...]:
        """The plot rows (one in overlay mode)."""
        return tuple(self._plots)

    @property
    def clock(self) -> bool:
        """True if the time axis shows clock time."""
        return self._clock

    @property
    def selected_range(self) -> tuple[float, float] | None:
        return self._range

    @property
    def time(self) -> np.ndarray:
        """The working time axis the plot shows."""
        return self._time

    def curve(self, name: str) -> pg.PlotDataItem | None:
        trace = self._trace(name)
        return trace.curve if trace is not None else None

    def missing_reason(self, name: str) -> str | None:
        """Why `name` has no data on the plot, or None if it has."""
        trace = self._trace(name)
        return trace.reason if trace is not None else None

    def view(self, row: int = 0) -> TimeViewBox:
        """The view of plot row `row` (the only one in overlay mode)."""
        return self._views[row]

    def x_range(self) -> tuple[float, float] | None:
        if not self._views:
            return None
        x0, x1 = self._views[0].viewRange()[0]
        return float(x0), float(x1)

    def _trace(self, name: str) -> _Trace | None:
        return next((trace for trace in self._traces if trace.name == name), None)

    # --- traces -------------------------------------------------------------------------------------

    def add_parameters(self, names: Iterable[str]) -> list[str]:
        """Add the parameters of the current project that are not on the plot yet; returns those added."""
        project = self.model.project
        if project is None:
            return []
        added: list[_Trace] = []
        for name in names:
            if (
                name in project.parameters
                and self._trace(name) is None
                and name not in (t.name for t in added)
            ):
                added.append(_Trace(name, trace_color(self._colors_used)))
                self._colors_used += 1
        if not added:
            return []
        self._traces.extend(added)
        self._load(added)
        self._rebuild()
        return [trace.name for trace in added]

    def remove_parameter(self, name: str) -> None:
        trace = self._trace(name)
        if trace is not None:
            self._traces.remove(trace)
            self._rebuild()

    def clear(self) -> None:
        """Remove every parameter from the plot."""
        self._traces.clear()
        self._colors_used = 0
        self._rebuild()

    def set_mode(self, mode: PlotMode) -> None:
        mode = PlotMode(mode)
        (self.action_stacked if mode is PlotMode.STACKED else self.action_overlay).setChecked(True)
        if mode is not self._mode:
            self._mode = mode
            self._rebuild()

    def set_clock(self, clock: bool) -> None:
        """Label time as clock time (needs a project whose time is clock time) or as seconds."""
        clock = bool(clock) and self._clock_available
        if self.action_clock.isChecked() != clock:
            self.action_clock.setChecked(clock)
        if clock == self._clock:
            return
        self._clock = clock
        for plot in self._plots:
            axis = plot.getAxis("bottom")
            if isinstance(axis, TimeAxisItem):
                axis.set_clock(clock)
        self._update_values()
        if self._range is not None:
            self.range_panel.set_range(self._range, self._clock)

    # --- data ---------------------------------------------------------------------------------------

    def _on_project_changed(self) -> None:
        project = self.model.project
        self._traces.clear()
        self._colors_used = 0
        self._range = None
        self._crosshair_t = None
        self._view_set = False
        self._clock_available = project is not None and project.meta.clock_time
        self._update_clock_action()
        self.set_clock(self._clock_available)
        self._read_time()
        self._rebuild()

    def _update_clock_action(self) -> None:
        self.action_clock.setEnabled(self._clock_available)
        self.action_clock.setToolTip(
            strings.PLOT_CLOCK_TOOLTIP if self._clock_available else strings.PLOT_CLOCK_UNAVAILABLE
        )

    def _read_time(self) -> None:
        working = self.model.working() if self.model.has_project else None
        self._time = np.asarray(working.time, dtype=np.float64) if working is not None else np.empty(0)
        self._time_sorted = is_sorted_time(self._time)
        self._time_gaps = time_gaps(self._time) if self._time_sorted else np.empty(0, dtype=np.intp)

    def _load(self, traces: Sequence[_Trace]) -> None:
        """Read the working data of `traces`, or why there is none."""
        project = self.model.project
        working = self.model.working() if project is not None else None
        for trace in traces:
            trace.values = trace.pyramid = None
            if working is not None and trace.name in working.df.columns:
                trace.values = working.df[trace.name].to_numpy(dtype=np.float64)
                trace.pyramid = MinMaxPyramid(
                    self._time, trace.values, is_sorted=self._time_sorted, gaps=self._time_gaps
                )
                trace.reason = None
            elif working is not None and trace.name in working.formula_errors:
                trace.reason = strings.PLOT_REASON_FORMULA.format(working.formula_errors[trace.name])
            elif project is None or trace.name not in project.parameters:
                trace.reason = strings.PLOT_REASON_NO_PARAMETER
            else:
                trace.reason = strings.PLOT_REASON_NO_WORKING_DATA

    def refresh(self) -> None:
        """Read the working data again and redraw, keeping the view (connected to `data_changed`)."""
        project = self.model.project
        available = project is not None and project.meta.clock_time
        if available != self._clock_available:
            self._clock_available = available
            self._update_clock_action()
            self.set_clock(available)
        self._read_time()
        self._load(self._traces)
        self._apply_labels()
        full = self._full_x_range()
        current = self.x_range()
        if full is not None and (current is None or current[1] < full[0] or current[0] > full[1]):
            self.show_all()  # the view shows no data any more, e.g. after Crop
        else:
            self._update_curves()
        self._update_values()
        if self._range is not None:
            self._update_stats()

    def _full_x_range(self) -> tuple[float, float] | None:
        time = self._time
        if time.size == 0:
            return None
        if self._time_sorted:
            first, last = float(time[0]), float(time[-1])
        else:
            finite = time[np.isfinite(time)]
            if finite.size == 0:
                return None
            first, last = float(finite.min()), float(finite.max())
        if first == last:
            return first - 0.5, last + 0.5
        return first, last

    def show_all(self) -> None:
        """Show the whole record on X and fit Y to it."""
        for view in self._views:
            view.enableAutoRange(pg.ViewBox.YAxis, True)
        if self._views:
            self._views[0].show_full_x()
        self._update_curves()

    # --- drawing ------------------------------------------------------------------------------------

    def _new_plot(self, *, trace: str | None, bottom_axis: bool) -> tuple[pg.PlotItem, TimeViewBox]:
        view = TimeViewBox(self._full_x_range, trace)
        view.range_dragged.connect(self._on_range_dragged)
        view.context_menu_requested.connect(self._show_context_menu)
        plot = pg.PlotItem(
            viewBox=view, axisItems={"bottom": TimeAxisItem(clock=self._clock), "left": LabelAxisItem("left")}
        )
        plot.setDownsampling(auto=True, mode="peak")
        plot.setClipToView(True)
        plot.showGrid(x=True, y=True, alpha=GRID_ALPHA)
        for name in ("left", "bottom"):
            # Grid lines on major ticks only: minor grid lines cost most of a frame on ten rows.
            plot.getAxis(name).setStyle(maxTickLevel=0)
        plot.hideButtons()
        left = plot.getAxis("left")
        left.setWidth(LEFT_AXIS_WIDTH)
        left.enableAutoSIPrefix(False)
        if not bottom_axis:
            plot.hideAxis("bottom")
        view.enableAutoRange(pg.ViewBox.YAxis, True)
        return plot, view

    def _new_curve(self, plot: pg.PlotItem, trace: _Trace) -> pg.PlotDataItem:
        curve = pg.PlotDataItem(pen=pg.mkPen(trace.color, width=1))
        curve.setDownsampling(auto=True, method="peak")
        curve.setClipToView(True)
        plot.addItem(curve)
        return curve

    def _rebuild(self) -> None:
        """Lay the plot out again for the current traces and mode, keeping the time range."""
        keep = self.x_range() if self._view_set else None
        layout = self.canvas.ci
        layout.clear()
        self._plots, self._views, self._lines, self._regions = [], [], [], []
        for trace in self._traces:
            trace.plot = trace.curve = None
        if not self._traces:
            layout.addLabel(strings.PLOT_DROP_HINT, color="#808080")
            self._view_set = False
            self._update_values()
            self._sync_regions()
            return
        if self._mode is PlotMode.STACKED:
            for row, trace in enumerate(self._traces):
                plot, view = self._new_plot(trace=trace.name, bottom_axis=row == len(self._traces) - 1)
                layout.addItem(plot, row, 0)
                if self._views:
                    view.setXLink(self._views[0])
                self._plots.append(plot)
                self._views.append(view)
                trace.plot = plot
                trace.curve = self._new_curve(plot, trace)
        else:
            plot, view = self._new_plot(trace=None, bottom_axis=True)
            plot.addLegend(offset=(10, 10))
            layout.addItem(plot, 0, 0)
            self._plots.append(plot)
            self._views.append(view)
            for trace in self._traces:
                trace.plot = plot
                trace.curve = self._new_curve(plot, trace)
        for plot in self._plots:
            line = pg.InfiniteLine(angle=90, movable=False, pen=CROSSHAIR_PEN)
            line.setVisible(self._crosshair_t is not None)
            plot.addItem(line, ignoreBounds=True)
            self._lines.append(line)
        master = self._views[0]
        master.sigXRangeChanged.connect(self._update_curves)
        master.sigResized.connect(self._update_curves)
        self._apply_labels()
        if keep is not None:
            master.setXRange(*keep, padding=0)
        else:
            master.show_full_x()
            self._view_set = self._full_x_range() is not None
        self._update_curves()
        self._sync_regions()
        self._update_values()

    def _label(self, trace: _Trace) -> str:
        project = self.model.project
        param = project.parameters.get(trace.name) if project is not None else None
        unit = param.unit if param is not None else ""
        return f"{trace.name}, {unit}" if unit else trace.name

    def _apply_labels(self) -> None:
        if self._mode is PlotMode.STACKED:
            for trace in self._traces:
                if trace.plot is None:
                    continue
                trace.plot.setLabel("left", self._label(trace))
                if trace.reason is None:
                    trace.plot.setTitle(None)
                else:
                    trace.plot.setTitle(
                        strings.PLOT_NO_DATA.format(name=trace.name, reason=trace.reason), color="#a0a0a0"
                    )
            return
        if not self._plots:
            return
        plot = self._plots[0]
        project = self.model.project
        units = {
            project.parameters[t.name].unit if project is not None and t.name in project.parameters else ""
            for t in self._traces
        }
        plot.setLabel("left", units.pop() if len(units) == 1 else "")
        legend = plot.legend
        if legend is not None:
            legend.clear()
            for trace in self._traces:
                if trace.curve is not None:
                    name = self._label(trace)
                    if trace.reason is not None:
                        name = strings.PLOT_NO_DATA.format(name=name, reason=trace.reason)
                    legend.addItem(trace.curve, name)

    def _update_curves(self, *_args: object) -> None:
        """Give every curve the points to draw for the current view."""
        if not self._views:
            return
        view = self._views[0]
        x0, x1 = view.viewRange()[0]
        width = int(view.width()) or DEFAULT_WIDTH_PX
        for trace in self._traces:
            if trace.curve is None:
                continue
            if trace.pyramid is None:
                trace.curve.setData([], [], connect=np.empty(0, dtype=bool))
                continue
            xs, ys, connect = trace.pyramid.view(x0, x1, width)
            trace.curve.setData(xs, ys, connect=connect)

    # --- crosshair and values -----------------------------------------------------------------------

    def _on_mouse_moved(self, event: tuple[QPointF]) -> None:
        position = event[0]
        for view in self._views:
            if view.sceneBoundingRect().contains(position):
                self.move_crosshair(float(view.mapSceneToView(position).x()))
                return

    def move_crosshair(self, t: float) -> int | None:
        """Put the crosshair at the sample nearest to time `t` and show its values; returns its index."""
        self._crosshair_t = t
        index = nearest_index(self._time, t, self._time_sorted)
        position = float(self._time[index]) if index is not None else t
        for line in self._lines:
            line.setPos(position)
            line.setVisible(True)
        self._update_values()
        return index

    def crosshair_values(self) -> dict[str, str]:
        """What the value panel shows: the time and each parameter's value, as text."""
        result: dict[str, str] = {}
        for row in range(self.values_table.rowCount()):
            name, value = self.values_table.item(row, 0), self.values_table.item(row, 1)
            if name is not None and value is not None:
                result[name.text()] = value.text()
        return result

    def _update_values(self) -> None:
        index = (
            nearest_index(self._time, self._crosshair_t, self._time_sorted)
            if self._crosshair_t is not None
            else None
        )
        table = self.values_table
        table.setRowCount(len(self._traces) + 1)
        time_text = (
            format_time(float(self._time[index]), self._clock) if index is not None else strings.NO_VALUE
        )
        table.setItem(0, 0, QTableWidgetItem(strings.VALUES_TIME))
        table.setItem(0, 1, self._value_item(time_text))
        for row, trace in enumerate(self._traces, start=1):
            name_item = QTableWidgetItem(trace.name)
            name_item.setData(Qt.ItemDataRole.DecorationRole, trace.color)
            name_item.setData(Qt.ItemDataRole.UserRole, trace.name)
            table.setItem(row, 0, name_item)
            if trace.values is not None and index is not None:
                item = self._value_item(format_value(float(trace.values[index])))
            else:
                item = self._value_item(strings.NO_VALUE)
                item.setToolTip(trace.reason or "")
            table.setItem(row, 1, item)

    @staticmethod
    def _value_item(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return item

    def _selected_trace_names(self) -> list[str]:
        names = []
        for index in self.values_table.selectionModel().selectedRows():
            item = self.values_table.item(index.row(), 0)
            name = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(name, str):
                names.append(name)
        return names

    def _remove_selected(self) -> None:
        names = self._selected_trace_names()
        if names:
            self._traces = [trace for trace in self._traces if trace.name not in names]
            self._rebuild()

    def _values_menu(self, position: QPoint) -> None:
        if not self._selected_trace_names():
            return
        menu = QMenu(self)
        menu.addAction(strings.PLOT_REMOVE_SELECTED, self._remove_selected)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.values_table.viewport().mapToGlobal(position))

    # --- context menu -------------------------------------------------------------------------------

    def context_menu(self, view: TimeViewBox) -> QMenu:
        """The menu shown on a right click in `view`."""
        menu = QMenu(self)
        menu.addAction(strings.PLOT_SHOW_ALL, self.show_all)
        menu.addAction(strings.PLOT_SELECT_RANGE, self.select_middle_range)
        if self._range is not None:
            menu.addAction(strings.RANGE_CLEAR, self.clear_range)
        menu.addSeparator()
        names = [view.trace] if view.trace is not None else list(self.traces)
        for name in names:
            menu.addAction(strings.PLOT_REMOVE_TRACE.format(name), lambda n=name: self.remove_parameter(n))
        menu.addSeparator()
        menu.addAction(strings.PLOT_EXPORT_PNG, lambda: self._export_dialog(".png"))
        menu.addAction(strings.PLOT_EXPORT_SVG, lambda: self._export_dialog(".svg"))
        return menu

    def _show_context_menu(self, view: TimeViewBox, position: QPoint) -> None:
        menu = self.context_menu(view)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(position)

    # --- range --------------------------------------------------------------------------------------

    def set_range(self, t1: float, t2: float) -> None:
        """Select the range between `t1` and `t2` (in any order) on every row."""
        if not (math.isfinite(t1) and math.isfinite(t2)) or t1 == t2:
            return
        self._range = (min(t1, t2), max(t1, t2))
        self._sync_regions()
        self.range_panel.set_range(self._range, self._clock)
        self.range_panel.show()
        self._update_stats()

    def clear_range(self) -> None:
        self._range = None
        self._stats_timer.stop()
        self._sync_regions()
        self.range_panel.hide()

    def select_middle_range(self) -> None:
        """Select the middle third of the visible time range."""
        current = self.x_range()
        if current is None:
            return
        x0, x1 = current
        third = (x1 - x0) / 3
        self.set_range(x0 + third, x1 - third)

    def _sync_regions(self) -> None:
        if self._range is None or not self._plots:
            for region in self._regions:
                scene = region.scene()
                if scene is not None:
                    scene.removeItem(region)
            self._regions = []
            return
        if len(self._regions) != len(self._plots):
            for region in self._regions:
                scene = region.scene()
                if scene is not None:
                    scene.removeItem(region)
            self._regions = []
            for plot in self._plots:
                region = pg.LinearRegionItem(values=self._range, brush=REGION_BRUSH, movable=True)
                region.setZValue(-10)
                region.sigRegionChanged.connect(self._on_region_moved)
                region.sigRegionChangeFinished.connect(self._on_region_finished)
                plot.addItem(region, ignoreBounds=True)
                self._regions.append(region)
            return
        self._syncing_regions = True
        try:
            for region in self._regions:
                region.setRegion(self._range)
        finally:
            self._syncing_regions = False

    def _on_region_moved(self, region: pg.LinearRegionItem) -> None:
        if self._syncing_regions:
            return
        start, end = cast(tuple[float, float], region.getRegion())
        if not start < end:
            return
        self._range = (start, end)
        self._syncing_regions = True
        try:
            for other in self._regions:
                if other is not region:
                    other.setRegion(self._range)
        finally:
            self._syncing_regions = False
        self.range_panel.set_range(self._range, self._clock)
        self._stats_timer.start()

    def _on_region_finished(self, _region: pg.LinearRegionItem) -> None:
        if not self._syncing_regions and self._range is not None:
            self._stats_timer.stop()
            self._update_stats()

    def _on_range_dragged(self, start: float, end: float, finished: bool) -> None:
        if start == end:
            return
        self._range = (min(start, end), max(start, end))
        self._sync_regions()
        self.range_panel.set_range(self._range, self._clock)
        self.range_panel.show()
        if finished:
            self._stats_timer.stop()
            self._update_stats()
        else:
            self._stats_timer.start()

    def stats_rows(self) -> list[StatsRow]:
        """Core `range_stats` of every parameter over the selected range (or why there are none)."""
        if self._range is None:
            return []
        t1, t2 = self._range
        time = self._time
        if self._time_sorted:
            # Same rows as the mask core builds, found by bisection instead of a pass over the record.
            i0 = int(np.searchsorted(time, t1, side="left"))
            i1 = int(np.searchsorted(time, t2, side="left"))
        else:
            i0, i1 = 0, len(time)
        rows = []
        for trace in self._traces:
            if trace.values is None:
                rows.append(StatsRow(trace.name, None, trace.reason))
                continue
            try:
                stats = range_stats(trace.values[i0:i1], time[i0:i1], self._range)
            except GradError as exc:
                rows.append(StatsRow(trace.name, None, strings.RANGE_NO_STATS.format(exc)))
            else:
                rows.append(StatsRow(trace.name, stats))
        return rows

    def _update_stats(self) -> None:
        if self._range is not None:
            self.range_panel.set_rows(self.stats_rows())

    # --- range actions ------------------------------------------------------------------------------

    def _checked_with_data(self) -> list[str]:
        with_data = {trace.name for trace in self._traces if trace.values is not None}
        return [name for name in self.range_panel.checked_names() if name in with_data]

    def cut(self, mode: CutMode) -> bool:
        """Cut the selected range out of every parameter (a journal operation)."""
        if self._range is None or not self._range[0] < self._range[1]:
            return False
        if not self.model.apply(CutRange(self._range[0], self._range[1], CutMode(mode))):
            return False
        self.clear_range()
        return True

    def crop(self) -> bool:
        """Keep only the selected range of every parameter (a journal operation)."""
        if self._range is None or not self._range[0] < self._range[1]:
            return False
        if not self.model.apply(Crop(self._range[0], self._range[1])):
            return False
        self.clear_range()
        return True

    def zero_offset(self, statistic: Statistic) -> bool:
        """Subtract the mean or median over the range from each ticked raw parameter, all in one change."""
        project = self.model.project
        if self._range is None or project is None:
            return False
        names = self._checked_with_data()
        if not names:
            self.status_message.emit(strings.RANGE_NOTHING_CHECKED)
            return False
        time_column = project.meta.time_column
        raw = [
            name
            for name in names
            if name != time_column and project.parameters[name].source is ParameterSource.RAW
        ]
        skipped = [name for name in names if name not in raw]
        if skipped:
            self.status_message.emit(strings.RANGE_SKIPPED.format(", ".join(f"«{n}»" for n in skipped)))
        if not raw:
            return False
        t1, t2 = self._range
        return self.model.apply_all([ZeroOffset(name, t1, t2, Statistic(statistic)) for name in raw])

    def request_spectrum(self) -> bool:
        """Ask for a spectrum tab of the ticked parameters over the range."""
        if self._range is None:
            return False
        names = self._checked_with_data()
        if not names:
            self.status_message.emit(strings.RANGE_NOTHING_CHECKED)
            return False
        self.spectrum_requested.emit(tuple(names), self._range)
        return True

    def send_to_calibration(self) -> bool:
        if self._range is None:
            return False
        self.calibration_range_requested.emit(*self._range)
        return True

    # --- export -------------------------------------------------------------------------------------

    def detach(self) -> None:
        """Stop following the model, before the plot is closed."""
        self.model.project_changed.disconnect(self._on_project_changed)
        self.model.data_changed.disconnect(self.refresh)

    def export_image(self, path: Path) -> bool:
        """Save the plot as it is shown now to `path` (PNG or SVG by suffix)."""
        failure = export_image(self.canvas.ci, path)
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
