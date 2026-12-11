"""Side panel of a time plot for the selected range: core `range_stats` of each parameter, range actions."""

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from grad.core.analysis import RangeStats
from grad.core.operations import CutMode, Statistic
from grad.ui import strings
from grad.ui.clipboard import Cell, copy_table
from grad.ui.plots.axes import format_seconds, format_time, format_value


@dataclass(frozen=True, slots=True)
class StatsRow:
    """One parameter's line in the panel: its statistics, or why there are none."""

    name: str
    stats: RangeStats | None
    error: str | None = None


class RangePanel(QWidget):
    """Statistics of the selected range and the actions on it. The time plot carries the actions out."""

    cut_requested = Signal(object)  # CutMode
    crop_requested = Signal()
    zero_offset_requested = Signal(object)  # Statistic
    spectrum_requested = Signal()
    calibration_requested = Signal()
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.table = QTableWidget(0, len(strings.RANGE_COLUMNS))
        self.table.setHorizontalHeaderLabels(list(strings.RANGE_COLUMNS))
        for column, tooltip in enumerate(strings.RANGE_COLUMN_TOOLTIPS):
            header = self.table.horizontalHeaderItem(column)
            if header is not None:
                header.setToolTip(tooltip)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)

        self.cut_button = QToolButton()
        self.cut_button.setText(strings.RANGE_CUT)
        self.cut_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        cut_menu = QMenu(self.cut_button)
        self.action_cut_gap = cut_menu.addAction(strings.RANGE_CUT_GAP)
        self.action_cut_gap.setToolTip(strings.RANGE_CUT_GAP_TOOLTIP)
        self.action_cut_gap.triggered.connect(lambda: self.cut_requested.emit(CutMode.GAP))
        self.action_cut_splice = cut_menu.addAction(strings.RANGE_CUT_SPLICE)
        self.action_cut_splice.setToolTip(strings.RANGE_CUT_SPLICE_TOOLTIP)
        self.action_cut_splice.triggered.connect(lambda: self.cut_requested.emit(CutMode.SPLICE))
        cut_menu.setToolTipsVisible(True)
        self.cut_button.setMenu(cut_menu)

        self.crop_button = QPushButton(strings.RANGE_CROP)
        self.crop_button.setToolTip(strings.RANGE_CROP_TOOLTIP)
        self.crop_button.clicked.connect(self.crop_requested)

        self.zero_button = QToolButton()
        self.zero_button.setText(strings.RANGE_ZERO)
        self.zero_button.setToolTip(strings.RANGE_ZERO_TOOLTIP)
        self.zero_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        zero_menu = QMenu(self.zero_button)
        self.action_zero_mean = zero_menu.addAction(strings.RANGE_ZERO_MEAN)
        self.action_zero_mean.triggered.connect(lambda: self.zero_offset_requested.emit(Statistic.MEAN))
        self.action_zero_median = zero_menu.addAction(strings.RANGE_ZERO_MEDIAN)
        self.action_zero_median.triggered.connect(lambda: self.zero_offset_requested.emit(Statistic.MEDIAN))
        self.zero_button.setMenu(zero_menu)

        self.spectrum_button = QPushButton(strings.RANGE_SPECTRUM)
        self.spectrum_button.setToolTip(strings.RANGE_SPECTRUM_TOOLTIP)
        self.spectrum_button.clicked.connect(self.spectrum_requested)

        self.calibration_button = QPushButton(strings.RANGE_CALIBRATION)
        self.calibration_button.setToolTip(strings.RANGE_CALIBRATION_TOOLTIP)
        self.calibration_button.clicked.connect(self.calibration_requested)

        self.copy_button = QPushButton(strings.COPY_TABLE)
        self.copy_button.setToolTip(strings.COPY_TABLE_TOOLTIP)
        self.copy_button.clicked.connect(lambda: self.copy_table())
        self.copy_button.setEnabled(False)
        self._rows: tuple[StatsRow, ...] = ()

        self.clear_button = QPushButton(strings.RANGE_CLEAR)
        self.clear_button.setToolTip(strings.RANGE_CLEAR_TOOLTIP)
        self.clear_button.clicked.connect(self.clear_requested)

        edit_row = QHBoxLayout()
        for button in (self.cut_button, self.crop_button, self.zero_button):
            edit_row.addWidget(button)
        edit_row.addStretch(1)
        other_row = QHBoxLayout()
        for button in (self.spectrum_button, self.calibration_button, self.copy_button, self.clear_button):
            other_row.addWidget(button)
        other_row.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.title)
        layout.addWidget(self.table, 1)
        layout.addLayout(edit_row)
        layout.addLayout(other_row)

    def set_range(self, t_range: tuple[float, float], clock: bool) -> None:
        start, end = t_range
        self.title.setText(
            strings.RANGE_TITLE.format(
                start=format_time(start, clock),
                end=format_time(end, clock),
                duration=format_seconds(end - start),
            )
        )

    def set_rows(self, rows: Sequence[StatsRow]) -> None:
        """Show `rows`, keeping each parameter's tick; a new parameter starts ticked."""
        ticks = {name: checked for name, checked in self._ticks()}
        self._rows = tuple(rows)
        self.copy_button.setEnabled(bool(self._rows))
        self.table.clearSpans()
        self.table.setRowCount(len(rows))
        for row, line in enumerate(rows):
            name_item = QTableWidgetItem(line.name)
            name_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
            )
            checked = ticks.get(line.name, True)
            name_item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.table.setItem(row, 0, name_item)
            if line.stats is None:
                message = QTableWidgetItem(line.error or strings.NO_VALUE)
                message.setToolTip(line.error or "")
                self.table.setItem(row, 1, message)
                for column in range(2, self.table.columnCount()):
                    self.table.setItem(row, column, QTableWidgetItem())
                self.table.setSpan(row, 1, 1, self.table.columnCount() - 1)
                continue
            stats = line.stats
            cells = (
                format_value(stats.min),
                format_value(stats.max),
                format_value(stats.mean),
                format_value(stats.std),
                format_value(stats.rms),
                str(stats.n),
                str(stats.n_nan),
            )
            for column, text in enumerate(cells, start=1):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)

    def table_rows(self) -> list[list[Cell]]:
        """The table as copied: full-precision numbers, or the parameter and why it has no statistics."""
        result: list[list[Cell]] = []
        for line in self._rows:
            stats = line.stats
            if stats is None:
                result.append([line.name, line.error or strings.NO_VALUE])
            else:
                result.append(
                    [line.name, stats.min, stats.max, stats.mean, stats.std, stats.rms, stats.n, stats.n_nan]
                )
        return result

    def copy_table(self, point: str | None = None) -> None:
        """Put the statistics table on the clipboard (tab-separated text and HTML)."""
        copy_table(strings.RANGE_COLUMNS, self.table_rows(), point)

    def _ticks(self) -> list[tuple[str, bool]]:
        result = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                result.append((item.text(), item.checkState() == Qt.CheckState.Checked))
        return result

    def checked_names(self) -> tuple[str, ...]:
        """Ticked parameters, in table order."""
        return tuple(name for name, checked in self._ticks() if checked)

    def set_checked(self, name: str, checked: bool) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.text() == name:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def cell_text(self, name: str, column: int) -> str:
        """Text in `column` of `name`'s row, or "" if there is no such row."""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.text() == name:
                cell = self.table.item(row, column)
                return cell.text() if cell is not None else ""
        return ""
