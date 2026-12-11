"""Spectrum tab: core `spectrum` of parameters over a time range, amplitude against frequency."""

import os
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QLabel,
    QMenu,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from grad.core.analysis import Spectrum, SpectrumMethod, spectrum
from grad.core.errors import GradError
from grad.ui import strings
from grad.ui.plots.axes import format_seconds, format_time, format_value
from grad.ui.plots.common import MenuViewBox, ask_image_path, configure_pyqtgraph, export_image, trace_color
from grad.ui.project_model import ProjectModel

GRID_ALPHA = 0.3

METHODS: tuple[tuple[SpectrumMethod, str], ...] = (
    (SpectrumMethod.FFT, strings.SPECTRUM_FFT),
    (SpectrumMethod.WELCH, strings.SPECTRUM_WELCH),
)


class SpectrumPlot(QWidget):
    """Amplitude spectra of `names` over `t_range`, recomputed whenever the working data changes."""

    status_message = Signal(str)
    message = Signal(object)
    """A `UserMessage` to show."""

    def __init__(
        self,
        model: ProjectModel,
        names: Sequence[str],
        t_range: tuple[float, float],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        configure_pyqtgraph()
        self.model = model
        self.names = tuple(names)
        self.t_range = t_range
        self.export_folder = ""
        self._method = SpectrumMethod.FFT
        self._results: dict[str, Spectrum | str] = {}

        self.toolbar = QToolBar()
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.toolbar.addWidget(QLabel(strings.SPECTRUM_METHOD))
        self.method_box = QComboBox()
        for method, text in METHODS:
            self.method_box.addItem(text, method)
        self.method_box.currentIndexChanged.connect(self._on_method_chosen)
        self.toolbar.addWidget(self.method_box)
        self.toolbar.addSeparator()
        self.action_log = QAction(strings.SPECTRUM_LOG, self)
        self.action_log.setToolTip(strings.SPECTRUM_LOG_TOOLTIP)
        self.action_log.setCheckable(True)
        self.action_log.toggled.connect(self.set_log)
        self.toolbar.addAction(self.action_log)
        self.toolbar.addSeparator()
        self.action_export_png = QAction(strings.PLOT_EXPORT_PNG, self)
        self.action_export_png.setToolTip(strings.PLOT_EXPORT_PNG_TOOLTIP)
        self.action_export_png.triggered.connect(lambda: self._export_dialog(".png"))
        self.action_export_svg = QAction(strings.PLOT_EXPORT_SVG, self)
        self.action_export_svg.setToolTip(strings.PLOT_EXPORT_SVG_TOOLTIP)
        self.action_export_svg.triggered.connect(lambda: self._export_dialog(".svg"))
        self.toolbar.addAction(self.action_export_png)
        self.toolbar.addAction(self.action_export_svg)

        self.range_label = QLabel()
        self.view = MenuViewBox()
        self.view.context_menu_requested.connect(self._show_context_menu)
        self.plot = pg.PlotItem(viewBox=self.view)
        self.plot_widget = pg.PlotWidget(plotItem=self.plot)
        self.plot.setLabel("bottom", strings.SPECTRUM_AXIS_FREQUENCY)
        self.plot.setLabel("left", strings.SPECTRUM_AXIS_AMPLITUDE)
        self.plot.showGrid(x=True, y=True, alpha=GRID_ALPHA)
        for name in ("left", "bottom"):
            axis = self.plot.getAxis(name)
            axis.enableAutoSIPrefix(False)
            axis.setStyle(maxTickLevel=0)  # grid lines on major ticks only, as in the time plot
        self.plot.setDownsampling(auto=True, mode="peak")
        self.plot.setClipToView(True)
        self.plot.hideButtons()
        self.legend = self.plot.addLegend(offset=(-10, 10))

        self.table = QTableWidget(0, len(strings.SPECTRUM_COLUMNS))
        self.table.setHorizontalHeaderLabels(list(strings.SPECTRUM_COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.plot_widget)
        splitter.addWidget(self.table)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.range_label)
        layout.addWidget(splitter, 1)

        model.data_changed.connect(self.refresh)
        self.refresh()

    @property
    def method(self) -> SpectrumMethod:
        return self._method

    def results(self) -> dict[str, Spectrum | str]:
        """Each parameter's spectrum, or why it could not be computed."""
        return dict(self._results)

    def set_method(self, method: SpectrumMethod) -> None:
        method = SpectrumMethod(method)
        index = self.method_box.findData(method)
        if self.method_box.currentIndex() != index:
            self.method_box.setCurrentIndex(index)  # comes back through _on_method_chosen
            return
        if method is not self._method:
            self._method = method
            self.refresh()

    def _on_method_chosen(self, index: int) -> None:
        self.set_method(self.method_box.itemData(index))

    def set_log(self, log: bool) -> None:
        """Amplitude on a logarithmic or linear scale."""
        if self.action_log.isChecked() != log:
            self.action_log.setChecked(log)
        self.plot.setLogMode(x=False, y=log)

    def refresh(self) -> None:
        """Compute the spectra again from the working data and redraw (connected to `data_changed`)."""
        project = self.model.project
        working = self.model.working() if project is not None else None
        clock = project is not None and project.meta.clock_time
        start, end = self.t_range
        self.range_label.setText(
            strings.RANGE_TITLE.format(
                start=format_time(start, clock),
                end=format_time(end, clock),
                duration=format_seconds(end - start),
            )
        )
        self._results = {}
        for name in self.names:
            if working is None or project is None:
                self._results[name] = strings.PLOT_REASON_NO_WORKING_DATA
            elif name not in working.df.columns:
                error = working.formula_errors.get(name)
                self._results[name] = (
                    strings.PLOT_REASON_FORMULA.format(error) if error else strings.PLOT_REASON_NO_PARAMETER
                )
            else:
                try:
                    self._results[name] = spectrum(
                        working.df[name].to_numpy(dtype=np.float64),
                        working.time,
                        project.meta.sample_rate_hz,
                        self.t_range,
                        method=self._method,
                    )
                except GradError as exc:
                    self._results[name] = str(exc)
        self._draw()

    def _draw(self) -> None:
        self.plot.clear()
        if self.legend is not None:
            self.legend.clear()
        self.table.clearSpans()
        self.table.setRowCount(len(self.names))
        for row, name in enumerate(self.names):
            color = trace_color(row)
            name_item = QTableWidgetItem(name)
            name_item.setData(Qt.ItemDataRole.DecorationRole, color)
            self.table.setItem(row, 0, name_item)
            result = self._results.get(name)
            if not isinstance(result, Spectrum):
                text = strings.SPECTRUM_ERROR.format(result)
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(row, 1, item)
                self.table.setSpan(row, 1, 1, self.table.columnCount() - 1)
                continue
            curve = pg.PlotDataItem(
                result.frequency, result.amplitude, pen=pg.mkPen(color, width=1), name=name
            )
            self.plot.addItem(curve)  # takes the plot's peak downsampling and clip-to-view
            if len(result.amplitude) > 1:
                frequency, amplitude = result.peak()
                marker = pg.PlotDataItem(
                    [frequency], [amplitude], pen=None, symbol="o", symbolSize=8, symbolBrush=color
                )
                self.plot.addItem(marker)
                cells = (format_value(frequency), format_value(amplitude), format_value(result.resolution))
            else:
                cells = (strings.NO_VALUE, strings.NO_VALUE, format_value(result.resolution))
            for column, text in enumerate(cells, start=1):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)

    def peak_text(self, name: str) -> tuple[str, str]:
        """The peak frequency and amplitude shown for `name`, as text."""
        row = self.names.index(name)
        frequency, amplitude = self.table.item(row, 1), self.table.item(row, 2)
        return (frequency.text() if frequency else "", amplitude.text() if amplitude else "")

    def _show_context_menu(self, _view: MenuViewBox, position: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction(strings.PLOT_SHOW_ALL, self.view.autoRange)
        menu.addSeparator()
        menu.addAction(strings.PLOT_EXPORT_PNG, lambda: self._export_dialog(".png"))
        menu.addAction(strings.PLOT_EXPORT_SVG, lambda: self._export_dialog(".svg"))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(position)

    def detach(self) -> None:
        """Stop following the model, before the tab is closed."""
        self.model.data_changed.disconnect(self.refresh)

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
