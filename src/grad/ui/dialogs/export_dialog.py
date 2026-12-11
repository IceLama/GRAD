"""Export dialogs: what to write to CSV, and which calibrations go into the protocol.

`ExportDialog` picks the parameters (time is always written first), the whole record or a time range (typed,
or a time plot's selection), the delimiter, the decimal separator and whether to add a units row. The last
choices of delimiter, decimal separator and units row are remembered in the settings. `ProtocolDialog` picks
the saved calibrations for the protocol and the significant digits its numbers are shown with.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from grad.core.analysis import TimeRange
from grad.core.export import DECIMAL, DECIMALS, DELIMITER, DELIMITERS
from grad.ui import strings
from grad.ui.plots.axes import parse_time, time_text
from grad.ui.questions import ok_cancel_buttons

DELIMITER_KEY = "export/delimiter"
DECIMAL_KEY = "export/decimal"
UNITS_ROW_KEY = "export/units_row"

#: Significant digits of the protocol's numbers, by default.
PROTOCOL_SIG = 6
MAX_SIG = 17


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """What to export: `parameters` after time (None: all), over `t_range` (None: the whole record)."""

    parameters: tuple[str, ...] | None
    t_range: TimeRange | None
    delimiter: str = DELIMITER
    decimal: str = DECIMAL
    units_row: bool = False


def _checklist(names: Sequence[str], checked: Sequence[str]) -> QListWidget:
    wanted = set(checked)
    widget = QListWidget()
    for name in names:
        item = QListWidgetItem(name)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if name in wanted else Qt.CheckState.Unchecked)
        widget.addItem(item)
    return widget


def _checked_rows(widget: QListWidget) -> list[int]:
    return [row for row in range(widget.count()) if widget.item(row).checkState() == Qt.CheckState.Checked]


def _set_all(widget: QListWidget, checked: bool) -> None:
    state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
    for row in range(widget.count()):
        widget.item(row).setCheckState(state)


class ExportDialog(QDialog):
    """Ask what to export. `names` are the parameters that can be chosen (without the time column);
    `checked` start ticked (all of them if empty); `selection` is a time plot's selected range, if any."""

    def __init__(
        self,
        names: Sequence[str],
        checked: Sequence[str] = (),
        selection: TimeRange | None = None,
        *,
        record: TimeRange | None = None,
        clock: bool = False,
        settings: QSettings | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(strings.EXPORT_TITLE)
        self._names = list(names)
        self._settings = settings
        self._clock = clock
        self._selection = selection
        self._record = record
        self._exact: list[float | None] = [None, None]

        self.parameters = _checklist(self._names, checked or self._names)
        self.parameters.itemChanged.connect(self._validate)
        all_button = QPushButton(strings.EXPORT_ALL)
        all_button.clicked.connect(lambda: _set_all(self.parameters, True))
        none_button = QPushButton(strings.EXPORT_NONE)
        none_button.clicked.connect(lambda: _set_all(self.parameters, False))
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(all_button)
        list_buttons.addWidget(none_button)
        list_buttons.addStretch(1)

        self.whole_check = QCheckBox(strings.EXPORT_WHOLE)
        self.whole_check.setChecked(True)
        self.whole_check.toggled.connect(self._on_whole_toggled)
        self.from_edit = QLineEdit()
        self.to_edit = QLineEdit()
        for index, edit in enumerate((self.from_edit, self.to_edit)):
            edit.setToolTip(strings.CALIBRATION_TIME_TOOLTIP)
            edit.setEnabled(False)
            edit.textEdited.connect(lambda _text, i=index: self._on_range_edited(i))
        self.selection_button = QPushButton(strings.EXPORT_SELECTION)
        self.selection_button.setToolTip(strings.EXPORT_SELECTION_TOOLTIP)
        self.selection_button.setEnabled(selection is not None)
        self.selection_button.clicked.connect(lambda: self.set_range(self._selection))
        range_row = QHBoxLayout()
        range_row.addWidget(QLabel(strings.CALIBRATION_FROM))
        range_row.addWidget(self.from_edit, 1)
        range_row.addWidget(QLabel(strings.CALIBRATION_TO))
        range_row.addWidget(self.to_edit, 1)
        range_row.addWidget(self.selection_button)

        self.delimiter_box = QComboBox()
        for value in DELIMITERS:
            self.delimiter_box.addItem(strings.EXPORT_DELIMITER_NAMES[value], value)
        self.decimal_box = QComboBox()
        for value in DECIMALS:
            self.decimal_box.addItem(strings.EXPORT_DECIMAL_NAMES[value], value)
        self.units_check = QCheckBox(strings.EXPORT_UNITS_ROW)
        self.units_check.setToolTip(strings.EXPORT_UNITS_ROW_TOOLTIP)
        self._restore()
        self.delimiter_box.currentIndexChanged.connect(self._validate)
        self.decimal_box.currentIndexChanged.connect(self._validate)

        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #a00000;")
        self.error.hide()

        form = QFormLayout()
        form.addRow(self.whole_check)
        form.addRow(range_row)
        form.addRow(strings.EXPORT_DELIMITER, self.delimiter_box)
        form.addRow(strings.EXPORT_DECIMAL, self.decimal_box)
        form.addRow(self.units_check)

        self.buttons = ok_cancel_buttons(strings.EXPORT_OK)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(strings.EXPORT_PARAMETERS))
        layout.addWidget(self.parameters, 1)
        layout.addLayout(list_buttons)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(self.buttons)
        self.resize(460, 560)
        if selection is not None:
            self.set_range(selection)
        self._validate()

    def set_range(self, t_range: TimeRange | None) -> None:
        """Export `t_range` (kept exactly as given), or the whole record if None."""
        if t_range is None:
            self.whole_check.setChecked(True)
            return
        self._exact = [float(t_range[0]), float(t_range[1])]
        self.from_edit.setText(time_text(t_range[0], self._clock))
        self.to_edit.setText(time_text(t_range[1], self._clock))
        self.whole_check.setChecked(False)
        self._validate()

    def set_delimiter(self, delimiter: str) -> None:
        self.delimiter_box.setCurrentIndex(max(0, self.delimiter_box.findData(delimiter)))

    def set_decimal(self, decimal: str) -> None:
        self.decimal_box.setCurrentIndex(max(0, self.decimal_box.findData(decimal)))

    def set_checked(self, names: Sequence[str]) -> None:
        wanted = set(names)
        for row in range(self.parameters.count()):
            item = self.parameters.item(row)
            item.setCheckState(Qt.CheckState.Checked if item.text() in wanted else Qt.CheckState.Unchecked)

    def options(self) -> ExportOptions:
        """The choices. Raises ValueError (message for the user) if they cannot be exported."""
        chosen = [self._names[row] for row in _checked_rows(self.parameters)]
        if not chosen:
            raise ValueError(strings.EXPORT_NOTHING_CHOSEN)
        delimiter, decimal = str(self.delimiter_box.currentData()), str(self.decimal_box.currentData())
        if delimiter == decimal:
            raise ValueError(strings.EXPORT_SAME_SEPARATORS)
        t_range: TimeRange | None = None
        if not self.whole_check.isChecked():
            bounds: list[float] = []
            for exact, edit in zip(self._exact, (self.from_edit, self.to_edit), strict=True):
                value = exact if exact is not None else parse_time(edit.text())
                if value is None:
                    raise ValueError(
                        strings.CALIBRATION_BAD_TIME.format(edit.text().strip() or strings.NO_VALUE)
                    )
                bounds.append(value)
            if not bounds[0] < bounds[1]:
                raise ValueError(strings.EXPORT_BAD_RANGE)
            t_range = (bounds[0], bounds[1])
        parameters = None if len(chosen) == len(self._names) else tuple(chosen)
        return ExportOptions(parameters, t_range, delimiter, decimal, self.units_check.isChecked())

    def accept(self) -> None:
        if not self._validate():
            return
        self._remember()
        super().accept()

    def _validate(self) -> bool:
        try:
            self.options()
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            return False
        self.error.hide()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        return True

    def _on_whole_toggled(self, whole: bool) -> None:
        self.from_edit.setEnabled(not whole)
        self.to_edit.setEnabled(not whole)
        if not whole and not self.from_edit.text() and not self.to_edit.text() and self._record is not None:
            start, end = self._record
            self._exact = [start, end]
            self.from_edit.setText(time_text(start, self._clock))
            self.to_edit.setText(time_text(end, self._clock))
        self._validate()

    def _on_range_edited(self, index: int) -> None:
        self._exact[index] = None
        self._validate()

    def _restore(self) -> None:
        settings = self._settings
        if settings is None:
            return
        self.set_delimiter(str(settings.value(DELIMITER_KEY, DELIMITER)))
        self.set_decimal(str(settings.value(DECIMAL_KEY, DECIMAL)))
        self.units_check.setChecked(str(settings.value(UNITS_ROW_KEY, "false")).lower() == "true")

    def _remember(self) -> None:
        settings = self._settings
        if settings is None:
            return
        settings.setValue(DELIMITER_KEY, self.delimiter_box.currentData())
        settings.setValue(DECIMAL_KEY, self.decimal_box.currentData())
        settings.setValue(UNITS_ROW_KEY, "true" if self.units_check.isChecked() else "false")


@dataclass(frozen=True, slots=True)
class ProtocolOptions:
    """Which saved calibrations (0-based indices) go into the protocol, and its significant digits."""

    calibrations: tuple[int, ...]
    sig: int = PROTOCOL_SIG


class ProtocolDialog(QDialog):
    """Ask which saved calibrations to put in the protocol. `items` describe them, in project order;
    all start ticked."""

    def __init__(self, items: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(strings.PROTOCOL_TITLE)
        self.calibrations = _checklist(items, items)
        self.sig_spin = QSpinBox()
        self.sig_spin.setRange(1, MAX_SIG)
        self.sig_spin.setValue(PROTOCOL_SIG)
        self.sig_spin.setToolTip(strings.CALIBRATION_SIG_TOOLTIP)
        form = QFormLayout()
        form.addRow(strings.PROTOCOL_SIG, self.sig_spin)
        buttons = ok_cancel_buttons(strings.EXPORT_OK)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(strings.PROTOCOL_CALIBRATIONS if items else strings.PROTOCOL_NO_CALIBRATIONS))
        layout.addWidget(self.calibrations, 1)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.calibrations.setVisible(bool(items))
        self.resize(560, 420)

    def options(self) -> ProtocolOptions:
        return ProtocolOptions(tuple(_checked_rows(self.calibrations)), self.sig_spin.value())
