"""A form bound to a loader's options dataclass: one widget per option, read back with `dataclasses.replace`.

Each loader describes its form with `FieldSpec`s. The form shows an options object (`set_options`), reports
every edit (`changed`) and builds new options from the widgets (`options`), which runs the options class's own
checks, so an invalid combination raises the core `LoaderOptionsError` for the wizard to show.
"""

import dataclasses
import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QWidget,
)

from grad.ui import strings

#: Highest row number offered by row fields; files with longer preambles are not expected.
MAX_ROW = 10_000


class FieldKind(Enum):
    CHOICE = auto()
    """One of fixed values (an enum member)."""
    ROW = auto()
    """An optional 0-based line index, shown 1-based with a "none" box."""
    COUNT = auto()
    """A non-negative whole number."""
    RATE = auto()
    """An optional positive number (the sample rate); empty means none."""
    TEXT = auto()
    """Optional text with suggestions; empty means none."""
    FLAG = auto()
    COLUMN = auto()
    """An optional column name, chosen among the previewed columns."""


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    """The options field."""
    label: str
    kind: FieldKind
    choices: Sequence[tuple[str, Any]] = ()
    """(label, value) for CHOICE; suggestions (label, text) for TEXT."""
    tooltip: str = ""


def parse_rate(text: str) -> float | None:
    """A sample rate typed by the user: a point or a comma as decimal separator, spaces ignored. Empty text is
    None; text that is not a number is NaN, which the options' own check refuses with a message."""
    cleaned = text.strip().replace(" ", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return math.nan


def format_rate(value: float) -> str:
    return f"{value:.10g}"


class _RowField(QWidget):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.none = QCheckBox(strings.OPTION_ROW_NONE)
        self.spin = QSpinBox()
        self.spin.setRange(1, MAX_ROW)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.spin)
        layout.addWidget(self.none)
        layout.addStretch(1)
        self.none.toggled.connect(self._on_none)
        self.spin.valueChanged.connect(self.changed)

    def _on_none(self, checked: bool) -> None:
        self.spin.setEnabled(not checked)
        self.changed.emit()

    def value(self) -> int | None:
        return None if self.none.isChecked() else self.spin.value() - 1

    def set_value(self, value: int | None) -> None:
        self.none.setChecked(value is None)
        self.spin.setEnabled(value is not None)
        if value is not None:
            self.spin.setValue(value + 1)


class OptionsForm(QWidget):
    """Widgets for the fields of one loader's options."""

    changed = Signal()

    def __init__(self, specs: Sequence[FieldSpec], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.specs = tuple(specs)
        self.widgets: dict[str, QWidget] = {}
        self._labels: dict[str, QLabel] = {}
        self._base: Any = None
        self._updating = False
        self._estimates: dict[str, float] = {}
        """RATE field -> the exact estimate it shows, so reading the field back does not round it."""
        layout = QFormLayout(self)
        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for spec in self.specs:
            widget = self._make(spec)
            widget.setToolTip(spec.tooltip)
            self.widgets[spec.name] = widget
            if spec.kind is FieldKind.FLAG:
                layout.addRow("", widget)
            else:
                label = QLabel(spec.label)
                label.setToolTip(spec.tooltip)
                self._labels[spec.name] = label
                layout.addRow(label, widget)

    def _emit(self) -> None:
        if not self._updating:
            self.changed.emit()

    def _make(self, spec: FieldSpec) -> QWidget:
        kind = spec.kind
        if kind is FieldKind.CHOICE:
            # Values are looked up by index: Qt would turn enum members (str subclasses) into plain strings.
            box = QComboBox()
            for label, _value in spec.choices:
                box.addItem(label)
            box.currentIndexChanged.connect(self._emit)
            return box
        if kind is FieldKind.COLUMN:
            box = QComboBox()
            for label, value in spec.choices:
                box.addItem(label, value)
            box.currentIndexChanged.connect(self._emit)
            return box
        if kind is FieldKind.ROW:
            row = _RowField()
            row.changed.connect(self._emit)
            return row
        if kind is FieldKind.COUNT:
            spin = QSpinBox()
            spin.setRange(0, MAX_ROW)
            spin.valueChanged.connect(self._emit)
            return spin
        if kind is FieldKind.RATE:
            edit = QLineEdit()
            edit.setPlaceholderText(strings.OPTION_RATE_PLACEHOLDER)
            edit.textEdited.connect(self._emit)
            return edit
        if kind is FieldKind.TEXT:
            box = QComboBox()
            box.setEditable(True)
            for label, value in spec.choices:
                box.addItem(label, value)
            box.currentIndexChanged.connect(self._emit)
            line = box.lineEdit()
            if line is not None:
                line.textEdited.connect(self._emit)
            return box
        check = QCheckBox(spec.label)
        check.toggled.connect(self._emit)
        return check

    # --- values -------------------------------------------------------------------------------------

    def set_options(self, options: Any) -> None:
        """Show `options` in the widgets; `options()` later builds on it."""
        self._base = options
        self._updating = True
        try:
            for spec in self.specs:
                self._write(spec, getattr(options, spec.name))
        finally:
            self._updating = False

    def options(self) -> Any:
        """New options from the widgets. Raises the options class's `LoaderOptionsError` if invalid."""
        if self._base is None:
            raise RuntimeError("set_options must be called first")
        values = {spec.name: self.value(spec.name) for spec in self.specs}
        return dataclasses.replace(self._base, **values)

    def spec(self, name: str) -> FieldSpec:
        return next(spec for spec in self.specs if spec.name == name)

    def value(self, name: str) -> Any:
        spec = self.spec(name)
        widget = self.widgets[name]
        if isinstance(widget, _RowField):
            return widget.value()
        if isinstance(widget, QSpinBox):
            return widget.value()
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, QLineEdit):
            estimate = self._estimates.get(name)
            if estimate is not None and widget.text() == format_rate(estimate):
                return estimate
            return parse_rate(widget.text())
        assert isinstance(widget, QComboBox)
        if spec.kind is FieldKind.TEXT:
            text = widget.currentText().strip()
            index = widget.findText(text)
            data = widget.itemData(index) if index >= 0 else text
            return data or None
        if spec.kind is FieldKind.CHOICE:
            index = widget.currentIndex()
            return spec.choices[index][1] if 0 <= index < len(spec.choices) else None
        return widget.currentData()

    def set_value(self, name: str, value: Any) -> None:
        """Change one field as if the user had (emits `changed` once)."""
        self._updating = True
        try:
            self._write(self.spec(name), value)
        finally:
            self._updating = False
        self.changed.emit()

    def _write(self, spec: FieldSpec, value: Any) -> None:
        widget = self.widgets[spec.name]
        if isinstance(widget, _RowField):
            widget.set_value(value)
        elif isinstance(widget, QSpinBox):
            widget.setValue(int(value))
        elif isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QLineEdit):
            widget.setText("" if value is None else format_rate(float(value)))
        else:
            assert isinstance(widget, QComboBox)
            if spec.kind is FieldKind.TEXT:
                index = next((i for i in range(widget.count()) if widget.itemData(i) == value), -1)
                if index >= 0:
                    widget.setCurrentIndex(index)
                else:
                    widget.setEditText("" if value is None else str(value))
                return
            if spec.kind is FieldKind.CHOICE:
                index = next((i for i, (_label, v) in enumerate(spec.choices) if v == value), 0)
                widget.setCurrentIndex(index)
                return
            index = widget.findData(value)
            if index < 0 and value is not None:
                widget.addItem(str(value), value)
                index = widget.count() - 1
            widget.setCurrentIndex(max(index, 0))

    # --- previewed facts ----------------------------------------------------------------------------

    def set_columns(self, names: Sequence[str]) -> None:
        """Offer `names` in COLUMN fields, keeping the current choice when it is still there."""
        self._updating = True
        try:
            for spec in self.specs:
                if spec.kind is not FieldKind.COLUMN:
                    continue
                box = self.widgets[spec.name]
                assert isinstance(box, QComboBox)
                current = box.currentData()
                box.clear()
                for label, value in spec.choices:
                    box.addItem(label, value)
                for name in names:
                    box.addItem(name, name)
                index = box.findData(current)
                box.setCurrentIndex(max(index, 0))
        finally:
            self._updating = False

    def set_auto_hint(self, name: str, detected: str | None) -> None:
        """Show what "auto" resolved to in the first item of a CHOICE field."""
        box = self.widgets[name]
        assert isinstance(box, QComboBox)
        base = self.spec(name).choices[0][0]
        box.setItemText(0, base if detected is None else strings.OPTION_AUTO_DETECTED.format(base, detected))

    def set_estimated_rate(self, name: str, estimate: float | None) -> None:
        """Show an estimated sample rate in a RATE field and lock it (the estimate is what will be used), or
        unlock the field for typing when there is no estimate."""
        edit = self.widgets[name]
        assert isinstance(edit, QLineEdit)
        if estimate is None:
            # The last estimate stays in the field as a suggestion.
            edit.setEnabled(True)
            edit.setToolTip(self.spec(name).tooltip)
            return
        self._estimates[name] = estimate
        edit.setText(format_rate(estimate))
        edit.setEnabled(False)
        edit.setToolTip(strings.OPTION_RATE_ESTIMATED)

    def set_field_enabled(self, name: str, enabled: bool) -> None:
        self.widgets[name].setEnabled(enabled)
        label = self._labels.get(name)
        if label is not None:
            label.setEnabled(enabled)
