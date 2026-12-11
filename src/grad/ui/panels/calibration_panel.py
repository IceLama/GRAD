"""Calibration panel: fit a target on regressors over a time range, inspect the result, keep it.

Inputs: the target, the regressors (ticked), the whole record or a range (typed in seconds, or as HH:MM:SS for
clock time, or taken from a time plot's selection) and the intercept. The result shows the equation with the
chosen number of significant digits (copyable), the coefficients with standard error, 95% interval and VIF,
the statistics with diagnostics past their limits highlighted, the warnings, and the residual and
measured-vs-fitted plots. "Save to project" keeps the result; saved results are listed, shown again when
picked, and can be removed. Copied tables keep full precision; only the display is rounded.
"""

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from grad.core.analysis import TimeRange
from grad.core.calibration import (
    CONDITION_NUMBER_LIMIT,
    VIF_LIMIT,
    CalibrationResult,
    FitValues,
    fitted_values,
    format_equation,
)
from grad.core.errors import GradError
from grad.ui import strings
from grad.ui.clipboard import Cell, copy_table, copy_text
from grad.ui.plots.axes import parse_time, time_text
from grad.ui.plots.calibration_plots import CalibrationPlots
from grad.ui.project_model import ProjectModel, user_message
from grad.ui.questions import confirm_delete

DEFAULT_SIG = 6
#: float64 needs at most 17 significant digits to be written exactly.
MAX_SIG = 17
WARNING_BACKGROUND = QColor(255, 214, 153)
WARNING_TEXT = "#a05000"
STALE_TEXT = "#a00000"

type RangeSource = Callable[[], TimeRange | None]


def _number(value: float, sig: int) -> str:
    return f"{value:.{sig}g}"


class CalibrationPanel(QWidget):
    """The calibration tab. One per window; it follows the current project."""

    status_message = Signal(str)
    message = Signal(object)
    """A `UserMessage` to show."""

    def __init__(
        self, model: ProjectModel, range_source: RangeSource | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.model = model
        self.export_folder = ""
        self._range_source = range_source
        self._result: CalibrationResult | None = None
        self._values: FitValues | None = None
        self._exact: list[float | None] = [None, None]
        """Bounds set by `set_range`, kept exactly until the user edits the field."""
        self._updating = False

        self._create_inputs()
        self._create_results()
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.inputs)
        splitter.addWidget(self.results)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([320, 900])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(splitter)

        self.model.project_changed.connect(self._on_project_changed)
        self.model.data_changed.connect(self._on_data_changed)
        self.model.calibrations_changed.connect(self._fill_saved)
        self._on_project_changed()

    # --- construction -------------------------------------------------------------------------------

    def _create_inputs(self) -> None:
        self.inputs = QWidget()
        self.target_box = QComboBox()
        self.target_box.setToolTip(strings.CALIBRATION_TARGET_TOOLTIP)
        self.target_box.currentIndexChanged.connect(self._on_target_changed)
        self.regressor_list = QListWidget()
        self.regressor_list.setToolTip(strings.CALIBRATION_REGRESSORS_TOOLTIP)
        self.regressor_list.itemChanged.connect(self._update_run_enabled)

        self.whole_check = QCheckBox(strings.CALIBRATION_WHOLE)
        self.whole_check.setToolTip(strings.CALIBRATION_WHOLE_TOOLTIP)
        self.whole_check.setChecked(True)
        self.whole_check.toggled.connect(self._on_whole_toggled)
        self.from_edit = QLineEdit()
        self.to_edit = QLineEdit()
        for index, edit in enumerate((self.from_edit, self.to_edit)):
            edit.setToolTip(strings.CALIBRATION_TIME_TOOLTIP)
            edit.textEdited.connect(lambda _text, i=index: self._on_range_edited(i))
            edit.returnPressed.connect(self.run)
        self.from_plot_button = QPushButton(strings.CALIBRATION_FROM_PLOT)
        self.from_plot_button.setToolTip(strings.CALIBRATION_FROM_PLOT_TOOLTIP)
        self.from_plot_button.clicked.connect(self.take_plot_range)
        self.from_plot_button.setEnabled(self._range_source is not None)
        range_row = QHBoxLayout()
        range_row.addWidget(QLabel(strings.CALIBRATION_FROM))
        range_row.addWidget(self.from_edit, 1)
        range_row.addWidget(QLabel(strings.CALIBRATION_TO))
        range_row.addWidget(self.to_edit, 1)

        self.intercept_check = QCheckBox(strings.CALIBRATION_INTERCEPT)
        self.intercept_check.setToolTip(strings.CALIBRATION_INTERCEPT_TOOLTIP)
        self.intercept_check.setChecked(True)
        self.run_button = QPushButton(strings.CALIBRATION_RUN)
        self.run_button.setToolTip(strings.CALIBRATION_RUN_TOOLTIP)
        self.run_button.setDefault(True)
        self.run_button.clicked.connect(self.run)
        self.input_error = QLabel()
        self.input_error.setWordWrap(True)
        self.input_error.setStyleSheet(f"color: {STALE_TEXT};")
        self.input_error.hide()

        form = QFormLayout()
        form.addRow(strings.CALIBRATION_TARGET, self.target_box)
        form.addRow(QLabel(strings.CALIBRATION_REGRESSORS))
        form.addRow(self.regressor_list)
        form.addRow(self.whole_check)
        form.addRow(range_row)
        form.addRow(self.from_plot_button)
        form.addRow(self.intercept_check)

        self.saved_list = QListWidget()
        self.saved_list.setWordWrap(True)
        self.saved_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.saved_list.itemActivated.connect(self._on_saved_activated)
        self.saved_list.itemClicked.connect(self._on_saved_activated)
        self.saved_list.currentRowChanged.connect(self._update_saved_buttons)
        self.remove_button = QPushButton(strings.CALIBRATION_REMOVE)
        self.remove_button.setToolTip(strings.CALIBRATION_REMOVE_TOOLTIP)
        self.remove_button.clicked.connect(self.remove_selected)
        saved_box = QGroupBox(strings.CALIBRATION_SAVED)
        saved_layout = QVBoxLayout(saved_box)
        saved_layout.addWidget(self.saved_list, 1)
        saved_buttons = QHBoxLayout()
        saved_buttons.addStretch(1)
        saved_buttons.addWidget(self.remove_button)
        saved_layout.addLayout(saved_buttons)

        layout = QVBoxLayout(self.inputs)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(form)
        layout.addWidget(self.input_error)
        layout.addWidget(self.run_button)
        layout.addWidget(saved_box, 1)

    def _create_results(self) -> None:
        self.results = QWidget()
        self.equation_edit = QLineEdit()
        self.equation_edit.setReadOnly(True)
        self.equation_edit.setPlaceholderText(strings.CALIBRATION_NO_RESULT)
        self.sig_spin = QSpinBox()
        self.sig_spin.setRange(1, MAX_SIG)
        self.sig_spin.setValue(DEFAULT_SIG)
        self.sig_spin.setPrefix(strings.CALIBRATION_SIG_PREFIX)
        self.sig_spin.setToolTip(strings.CALIBRATION_SIG_TOOLTIP)
        self.sig_spin.valueChanged.connect(self._show_numbers)
        self.copy_equation_button = QPushButton(strings.CALIBRATION_COPY_EQUATION)
        self.copy_equation_button.setToolTip(strings.CALIBRATION_COPY_EQUATION_TOOLTIP)
        self.copy_equation_button.clicked.connect(self.copy_equation)
        equation_row = QHBoxLayout()
        equation_row.addWidget(QLabel(strings.CALIBRATION_EQUATION))
        equation_row.addWidget(self.equation_edit, 1)
        equation_row.addWidget(self.sig_spin)
        equation_row.addWidget(self.copy_equation_button)

        self.coefficient_table = self._table(strings.CALIBRATION_COEFFICIENT_COLUMNS)
        self.stats_table = self._table(strings.CALIBRATION_STATS_COLUMNS)
        stats_header = self.stats_table.horizontalHeader()
        stats_header.setStretchLastSection(False)
        stats_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        stats_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.copy_button = QPushButton(strings.COPY_TABLE)
        self.copy_button.setToolTip(strings.CALIBRATION_COPY_TOOLTIP)
        self.copy_button.clicked.connect(lambda: self.copy_tables())
        tables = QSplitter(Qt.Orientation.Horizontal)
        tables.addWidget(self.coefficient_table)
        tables.addWidget(self.stats_table)
        tables.setStretchFactor(0, 3)
        tables.setStretchFactor(1, 2)

        self.warnings_label = QLabel()
        self.warnings_label.setWordWrap(True)
        self.warnings_label.setStyleSheet(f"color: {WARNING_TEXT};")
        self.stale_label = QLabel()
        self.stale_label.setWordWrap(True)
        self.stale_label.setStyleSheet(f"color: {STALE_TEXT};")
        self.save_button = QPushButton(strings.CALIBRATION_SAVE)
        self.save_button.setToolTip(strings.CALIBRATION_SAVE_TOOLTIP)
        self.save_button.clicked.connect(self.save)
        buttons = QHBoxLayout()
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)

        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.addLayout(equation_row)
        top_layout.addWidget(tables, 1)
        top_layout.addWidget(self.warnings_label)
        top_layout.addWidget(self.stale_label)
        top_layout.addLayout(buttons)

        self.plots = CalibrationPlots()
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top)
        splitter.addWidget(self.plots)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([340, 460])
        layout = QVBoxLayout(self.results)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

    def _table(self, columns: Sequence[str]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(list(columns))
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    # --- state --------------------------------------------------------------------------------------

    def result(self) -> CalibrationResult | None:
        """The result shown, or None."""
        return self._result

    def values(self) -> FitValues | None:
        """The fitted values the plots show, or None."""
        return self._values

    def target(self) -> str | None:
        return self.target_box.currentText() or None

    def regressors(self) -> tuple[str, ...]:
        """The ticked regressors, in list order."""
        items = (self.regressor_list.item(row) for row in range(self.regressor_list.count()))
        return tuple(item.text() for item in items if item.checkState() == Qt.CheckState.Checked)

    def set_inputs(
        self,
        target: str,
        regressors: Sequence[str],
        t_range: TimeRange | None = None,
        intercept: bool = True,
    ) -> None:
        """Choose the target, tick `regressors` (only those), set the range and the intercept."""
        index = self.target_box.findText(target, Qt.MatchFlag.MatchExactly)
        if index >= 0:
            self.target_box.setCurrentIndex(index)
        wanted = set(regressors)
        for row in range(self.regressor_list.count()):
            item = self.regressor_list.item(row)
            item.setCheckState(Qt.CheckState.Checked if item.text() in wanted else Qt.CheckState.Unchecked)
        self.set_range(t_range)
        self.intercept_check.setChecked(intercept)

    def set_range(self, t_range: TimeRange | None) -> None:
        """Fit over `t_range` (kept exactly as given), or over the whole record if None."""
        if t_range is None:
            self.whole_check.setChecked(True)
            return
        clock = self._clock()
        self._exact = [float(t_range[0]), float(t_range[1])]
        self.from_edit.setText(time_text(t_range[0], clock))
        self.to_edit.setText(time_text(t_range[1], clock))
        self.whole_check.setChecked(False)
        self.input_error.hide()

    def t_range(self) -> TimeRange | None:
        """The range to fit over, None for the whole record. Raises ValueError (message for the user) if a
        bound is not a time."""
        if self.whole_check.isChecked():
            return None
        bounds: list[float] = []
        for exact, edit in zip(self._exact, (self.from_edit, self.to_edit), strict=True):
            value = exact if exact is not None else parse_time(edit.text())
            if value is None:
                raise ValueError(strings.CALIBRATION_BAD_TIME.format(edit.text().strip() or strings.NO_VALUE))
            bounds.append(value)
        return bounds[0], bounds[1]

    def take_plot_range(self) -> bool:
        """Set the range to the selection of a time plot. False (with a status message) if there is none."""
        t_range = self._range_source() if self._range_source is not None else None
        if t_range is None:
            self.status_message.emit(strings.CALIBRATION_NO_PLOT_RANGE)
            return False
        self.set_range(t_range)
        return True

    # --- actions ------------------------------------------------------------------------------------

    def run(self) -> CalibrationResult | None:
        """Fit with the inputs and show the result. None if the inputs or the fit were refused."""
        if not self.model.has_project:
            return None
        target, regressors = self.target(), self.regressors()
        if target is None or not regressors:
            self._show_input_error(strings.CALIBRATION_NEED_INPUTS)
            return None
        try:
            t_range = self.t_range()
        except ValueError as exc:
            self._show_input_error(str(exc))
            return None
        self.input_error.hide()
        result = self.model.fit(target, regressors, t_range, self.intercept_check.isChecked())
        if result is not None:
            self.show_result(result)
            self.saved_list.clearSelection()
            self.status_message.emit(strings.CALIBRATION_DONE.format(format_equation(result, self.sig())))
        return result

    def save(self) -> bool:
        """Keep the result shown in the project."""
        result = self._result
        if result is None or self._is_saved(result):
            return False
        if not self.model.add_calibration(result):
            return False
        self._update_save_button()
        self.status_message.emit(strings.CALIBRATION_SAVED_STATUS)
        return True

    def remove_selected(self) -> bool:
        """Remove the saved calibration selected in the list, after asking."""
        project = self.model.project
        row = self.saved_list.currentRow()
        if project is None or not 0 <= row < len(project.calibrations):
            return False
        result = project.calibrations[row]
        if not self._confirm_remove(format_equation(result, self.sig())):
            return False
        return self.model.remove_calibration(row)

    def show_result(self, result: CalibrationResult | None) -> None:
        """Show `result` (None clears the results)."""
        self._result = result
        self._values = None
        project = self.model.project
        if result is not None and project is not None:
            working = self.model.working()
            if working is not None:
                try:
                    self._values = fitted_values(result, working)
                except GradError as exc:
                    self.message.emit(user_message(strings.CALIBRATION_PLOT_FAILED, exc))
        self.plots.set_values(self._values, self._label(result.target) if result else "", self._clock())
        self._show_numbers()
        self._update_stale()
        self._update_save_button()

    def sig(self) -> int:
        return self.sig_spin.value()

    def copy_equation(self) -> bool:
        if self._result is None:
            return False
        copy_text(format_equation(self._result, self.sig()))
        self.status_message.emit(strings.STATUS_COPIED)
        return True

    def coefficient_rows(self) -> list[list[Cell]]:
        """The coefficient table with full-precision numbers, as copied."""
        result = self._result
        if result is None:
            return []
        return [
            [
                c.name if c.name is not None else strings.CALIBRATION_INTERCEPT_NAME,
                c.value,
                c.std_error,
                c.ci95[0],
                c.ci95[1],
                c.vif,
            ]
            for c in result.coefficients
        ]

    def stats_rows(self) -> list[list[Cell]]:
        """The statistics table with full-precision numbers, as copied."""
        result = self._result
        if result is None:
            return []
        r2_label = strings.CALIBRATION_R2 if result.r_squared_centered else strings.CALIBRATION_R2_UNCENTERED
        return [
            [r2_label, result.r_squared],
            [strings.CALIBRATION_ADJ_R2, result.adj_r_squared],
            [strings.CALIBRATION_RESIDUAL_STD, result.residual_std],
            [strings.CALIBRATION_MAX_RESIDUAL, result.max_abs_residual],
            [strings.CALIBRATION_REDUCED_ERROR, result.reduced_error_pct],
            [strings.CALIBRATION_CONDITION, result.condition_number],
            [strings.CALIBRATION_N_USED, result.n_used],
            [strings.CALIBRATION_N_DROPPED, result.n_dropped],
        ]

    def copy_tables(self, point: str | None = None) -> bool:
        """Copy the coefficients, then the statistics, as one table."""
        if self._result is None:
            return False
        width = len(strings.CALIBRATION_COEFFICIENT_COLUMNS)
        stats: list[list[Cell]] = [[*row, *([None] * (width - len(row)))] for row in self.stats_rows()]
        blank: list[Cell] = [None] * width
        copy_table(strings.CALIBRATION_COEFFICIENT_COLUMNS, [*self.coefficient_rows(), blank, *stats], point)
        self.status_message.emit(strings.STATUS_COPIED)
        return True

    def detach(self) -> None:
        """Stop following the model, before the panel is closed."""
        self.model.project_changed.disconnect(self._on_project_changed)
        self.model.data_changed.disconnect(self._on_data_changed)
        self.model.calibrations_changed.disconnect(self._fill_saved)

    # --- display ------------------------------------------------------------------------------------

    def _show_numbers(self) -> None:
        result, sig = self._result, self.sig()
        self.equation_edit.setText(format_equation(result, sig) if result is not None else "")
        self.equation_edit.setCursorPosition(0)
        self.copy_equation_button.setEnabled(result is not None)
        self.copy_button.setEnabled(result is not None)
        self.coefficient_table.setRowCount(0)
        self.stats_table.setRowCount(0)
        if result is None:
            self.warnings_label.clear()
            self.warnings_label.hide()
            return
        for row, cells in enumerate(self.coefficient_rows()):
            self.coefficient_table.insertRow(row)
            for column, cell in enumerate(cells):
                vif = column == len(cells) - 1
                text = (
                    cell
                    if isinstance(cell, str)
                    else strings.NO_VALUE
                    if cell is None
                    else _number(cell, sig)
                )
                item = QTableWidgetItem(text)
                if vif and isinstance(cell, float) and cell > VIF_LIMIT:
                    item.setBackground(QBrush(WARNING_BACKGROUND))
                    item.setToolTip(strings.CALIBRATION_VIF_HIGH.format(_number(VIF_LIMIT, sig)))
                self.coefficient_table.setItem(row, column, item)
        for row, (label, value) in enumerate(self.stats_rows()):
            self.stats_table.insertRow(row)
            label_item = QTableWidgetItem(str(label))
            label_item.setToolTip(str(label))
            self.stats_table.setItem(row, 0, label_item)
            number = str(value) if isinstance(value, int) else _number(float(value or 0.0), sig)
            item = QTableWidgetItem(number)
            if label == strings.CALIBRATION_CONDITION and result.condition_number > CONDITION_NUMBER_LIMIT:
                item.setBackground(QBrush(WARNING_BACKGROUND))
                item.setToolTip(
                    strings.CALIBRATION_CONDITION_HIGH.format(_number(CONDITION_NUMBER_LIMIT, sig))
                )
            self.stats_table.setItem(row, 1, item)
        texts = [strings.CALIBRATION_WARNING_TEXTS.get(code, code) for code in result.warnings]
        self.warnings_label.setText("\n".join(texts))
        self.warnings_label.setVisible(bool(texts))

    def _update_stale(self) -> None:
        result = self._result
        stale = result is not None and not self.model.is_current(result)
        self.stale_label.setText(strings.CALIBRATION_STALE if stale else "")
        self.stale_label.setVisible(stale)

    def _update_save_button(self) -> None:
        result = self._result
        self.save_button.setEnabled(result is not None and not self._is_saved(result))

    def _update_saved_buttons(self) -> None:
        self.remove_button.setEnabled(self.saved_list.currentRow() >= 0)

    def _update_run_enabled(self) -> None:
        self.run_button.setEnabled(
            self.model.has_project and self.target() is not None and bool(self.regressors())
        )

    def _show_input_error(self, text: str) -> None:
        self.input_error.setText(text)
        self.input_error.show()
        self.status_message.emit(text)

    def _is_saved(self, result: CalibrationResult) -> bool:
        project = self.model.project
        return project is not None and any(saved is result for saved in project.calibrations)

    def _clock(self) -> bool:
        project = self.model.project
        return project is not None and project.meta.clock_time

    def _label(self, name: str) -> str:
        project = self.model.project
        param = project.parameters.get(name) if project is not None else None
        return f"{name}, {param.unit}" if param is not None and param.unit else name

    def _parameter_names(self) -> list[str]:
        project = self.model.project
        if project is None:
            return []
        return [name for name in project.parameters if name != project.meta.time_column]

    def _fill_targets(self) -> None:
        names = self._parameter_names()
        current = self.target()
        self._updating = True
        try:
            self.target_box.clear()
            self.target_box.addItems(names)
            self.target_box.setCurrentIndex(
                names.index(current) if current in names else (0 if names else -1)
            )
        finally:
            self._updating = False
        self._fill_regressors()

    def _fill_regressors(self) -> None:
        target = self.target()
        ticked = set(self.regressors())
        self.regressor_list.blockSignals(True)
        try:
            self.regressor_list.clear()
            for name in self._parameter_names():
                if name == target:
                    continue
                item = QListWidgetItem(name)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if name in ticked else Qt.CheckState.Unchecked)
                self.regressor_list.addItem(item)
        finally:
            self.regressor_list.blockSignals(False)
        self._update_run_enabled()

    def _fill_saved(self) -> None:
        project = self.model.project
        row = self.saved_list.currentRow()
        self.saved_list.clear()
        for number, result in enumerate(project.calibrations if project is not None else (), start=1):
            text = strings.CALIBRATION_SAVED_ITEM.format(
                number=number, equation=format_equation(result), r2=_number(result.r_squared, DEFAULT_SIG)
            )
            if not self.model.is_current(result):
                text += strings.CALIBRATION_SAVED_STALE
            item = QListWidgetItem(text)
            item.setToolTip(text)
            self.saved_list.addItem(item)
        if 0 <= row < self.saved_list.count():
            self.saved_list.setCurrentRow(row)
        self._update_saved_buttons()
        self._update_save_button()

    # --- reacting to the user and the model ---------------------------------------------------------

    def _on_target_changed(self) -> None:
        if not self._updating:
            self._fill_regressors()

    def _on_whole_toggled(self, whole: bool) -> None:
        self.from_edit.setEnabled(not whole)
        self.to_edit.setEnabled(not whole)
        if not whole and not self.from_edit.text() and not self.to_edit.text():
            self._fill_record_range()

    def _fill_record_range(self) -> None:
        working = self.model.working() if self.model.has_project else None
        if working is None or working.time.size == 0:
            return
        start, end = float(working.time[0]), float(working.time[-1])
        clock = self._clock()
        self._exact = [start, end]
        self.from_edit.setText(time_text(start, clock))
        self.to_edit.setText(time_text(end, clock))

    def _on_range_edited(self, index: int) -> None:
        self._exact[index] = None
        self.input_error.hide()

    def _on_saved_activated(self, item: QListWidgetItem) -> None:
        project = self.model.project
        row = self.saved_list.row(item)
        if project is None or not 0 <= row < len(project.calibrations):
            return
        result = project.calibrations[row]
        self.set_inputs(result.target, result.regressors, result.t_range, result.intercept)
        self.show_result(result)

    def _on_project_changed(self) -> None:
        self._exact = [None, None]
        self.from_edit.clear()
        self.to_edit.clear()
        self.whole_check.setChecked(True)
        self._on_whole_toggled(True)
        self.intercept_check.setChecked(True)
        self.input_error.hide()
        self.target_box.clear()
        self._fill_targets()
        self._fill_saved()
        self.show_result(None)

    def _on_data_changed(self) -> None:
        self._fill_targets()
        self._fill_saved()
        self._update_stale()

    # --- questions to the user (replaced in tests) ----------------------------------------------------

    def _confirm_remove(self, equation: str) -> bool:
        return confirm_delete(
            self,
            strings.CALIBRATION_REMOVE_TITLE,
            strings.CALIBRATION_REMOVE_TEXT.format(equation),
            strings.CALIBRATION_REMOVE,
        )
