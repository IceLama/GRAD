"""The formulas panel: the derived parameters in a table and an editor for one formula.

The table lists name, expression, unit and status (OK, the error, or a GRAD v1 formula to rewrite). The editor
checks the formula on every edit with core `check_formula`, without applying it: an error is underlined at its
position, names that are not defined yet are a warning only (the formula is computed once they exist), and the
names the formula uses and is used by are listed. Apply adds or changes the formula through `ProjectModel`.
"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from grad.core.formulas import FormulaCheck, check_formula
from grad.ui import strings
from grad.ui.panels.formula_editor import FormulaEdit
from grad.ui.project_model import ProjectModel
from grad.ui.questions import confirm_delete

#: Delay between an edit and its check, in milliseconds.
CHECK_DELAY_MS = 150

ERROR_COLOUR = QColor("#a00000")
WARNING_COLOUR = QColor("#8a4b00")
OK_COLOUR = QColor("#1b6e20")


class FormulasPanel(QWidget):
    """Table of formulas and the formula editor. Every change goes through `model`."""

    NAME, EXPRESSION, UNIT, STATUS = range(4)

    def __init__(self, model: ProjectModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = model
        self._original: str | None = None
        """The formula being edited, or None for a new one."""
        self._check: FormulaCheck | None = None

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(list(strings.FORMULA_COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.NAME, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.EXPRESSION, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.UNIT, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.STATUS, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(self.STATUS, 220)
        self.table.itemSelectionChanged.connect(self._on_selection)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(strings.FORMULA_NAME_PLACEHOLDER)
        self.unit_edit = QLineEdit()
        self.unit_edit.setPlaceholderText(strings.FORMULA_UNIT_PLACEHOLDER)
        self.unit_edit.setMaximumWidth(140)
        self.editor = FormulaEdit()
        self.editor.setPlaceholderText(strings.FORMULA_TEXT_PLACEHOLDER)
        self.editor.setToolTip(strings.FORMULA_TEXT_TOOLTIP)
        self.editor.setMinimumHeight(48)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.uses = QLabel()
        self.uses.setWordWrap(True)
        self.used_by = QLabel()
        self.used_by.setWordWrap(True)

        self.new_button = QPushButton(strings.FORMULA_NEW)
        self.new_button.clicked.connect(self.new_formula)
        self.apply_button = QPushButton(strings.FORMULA_APPLY)
        self.apply_button.setToolTip(strings.FORMULA_APPLY_TOOLTIP)
        self.apply_button.clicked.connect(self.apply)
        self.delete_button = QPushButton(strings.FORMULA_DELETE)
        self.delete_button.clicked.connect(self.delete)

        name_row = QHBoxLayout()
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(QLabel(strings.FORMULA_UNIT_LABEL))
        name_row.addWidget(self.unit_edit)
        form = QFormLayout()
        form.addRow(strings.FORMULA_NAME_LABEL, name_row)
        form.addRow(strings.FORMULA_TEXT_LABEL, self.editor)
        buttons = QHBoxLayout()
        buttons.addWidget(self.new_button)
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)

        editor_box = QWidget()
        editor_layout = QVBoxLayout(editor_box)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.addLayout(form)
        editor_layout.addWidget(self.message)
        editor_layout.addWidget(self.uses)
        editor_layout.addWidget(self.used_by)
        editor_layout.addLayout(buttons)
        editor_layout.addStretch(1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.table)
        splitter.addWidget(editor_box)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHECK_DELAY_MS)
        self._timer.timeout.connect(self.validate)
        self.name_edit.textEdited.connect(self._timer.start)
        self.unit_edit.textEdited.connect(self._timer.start)
        self.editor.textChanged.connect(self._timer.start)
        self.editor.submitted.connect(self.apply)
        self.name_edit.returnPressed.connect(self.apply)
        self.unit_edit.returnPressed.connect(self.apply)

        model.project_changed.connect(self._on_project_changed)
        model.data_changed.connect(self.refresh)
        self._on_project_changed()

    # --- table --------------------------------------------------------------------------------------

    def _on_project_changed(self) -> None:
        self._original = None
        self.refresh()
        self._load_editor(None)

    def refresh(self) -> None:
        """Show the project's formulas and their status; keep the row being edited selected."""
        project = self.model.project
        enabled = project is not None
        for widget in (self.name_edit, self.unit_edit, self.editor, self.new_button):
            widget.setEnabled(enabled)
        if project is None:
            self.table.setRowCount(0)
            self.editor.set_names(())
            self._set_message("", None)
            self.apply_button.setEnabled(False)
            self.delete_button.setEnabled(False)
            return
        working = self.model.working()
        errors = working.formula_errors if working is not None else {}
        self.table.blockSignals(True)
        try:
            formulas = project.formulas
            self.table.setRowCount(len(formulas))
            for row, (name, formula) in enumerate(formulas.items()):
                param = project.parameters.get(name)
                error = errors.get(name)
                if error is None:
                    status, tooltip, colour = strings.FORMULA_STATUS_OK, "", OK_COLOUR
                elif formula.legacy:
                    status = strings.FORMULA_STATUS_LEGACY
                    tooltip, colour = strings.FORMULA_STATUS_LEGACY_TOOLTIP.format(error.reason), ERROR_COLOUR
                else:
                    status, tooltip, colour = (
                        strings.FORMULA_STATUS_ERROR.format(error),
                        str(error),
                        ERROR_COLOUR,
                    )
                cells = (name, formula.text, param.unit if param is not None else "", status)
                for column, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setToolTip(tooltip if column == self.STATUS else text)
                    if column == self.STATUS:
                        item.setForeground(QBrush(colour))
                    self.table.setItem(row, column, item)
            self.table.clearSelection()
            if self._original is not None and self._original in formulas:
                self.table.selectRow(list(formulas).index(self._original))
        finally:
            self.table.blockSignals(False)
        self.editor.set_names(list(project.parameters))
        if self._original is not None and self._original not in project.formulas:
            self._load_editor(None)
        else:
            self.validate()

    def names(self) -> list[str]:
        """Formula names in table order."""
        result = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.NAME)
            if item is not None:
                result.append(item.text())
        return result

    def status(self, name: str) -> str:
        """The status text of `name`'s row, or "" if there is none."""
        names = self.names()
        if name not in names:
            return ""
        item = self.table.item(names.index(name), self.STATUS)
        return item.text() if item is not None else ""

    def _on_selection(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.table.item(rows[0].row(), self.NAME)
        if item is not None and item.text() != self._original:
            self._load_editor(item.text())

    def select(self, name: str) -> None:
        """Edit the formula of `name`."""
        names = self.names()
        if name in names:
            self.table.selectRow(names.index(name))
            self._load_editor(name)

    # --- editor -------------------------------------------------------------------------------------

    def _load_editor(self, name: str | None) -> None:
        project = self.model.project
        self._original = name
        if project is None or name is None or name not in project.formulas:
            self._original = None
            self.name_edit.setText("")
            self.unit_edit.setText("")
            self.editor.setPlainText("")
        else:
            self.name_edit.setText(name)
            param = project.parameters.get(name)
            self.unit_edit.setText(param.unit if param is not None else "")
            self.editor.setPlainText(project.formulas[name].text)
        self._timer.stop()
        self.validate()

    def new_formula(self) -> None:
        """Clear the editor for a new formula."""
        self.table.clearSelection()
        self._load_editor(None)
        self.name_edit.setFocus()

    def editing(self) -> str | None:
        """The formula being edited, or None for a new one."""
        return self._original

    def validate(self) -> FormulaCheck | None:
        """Check the editor's formula now; show the result. None when there is nothing to check."""
        self._timer.stop()
        project = self.model.project
        name, text = self.name_edit.text().strip(), self.editor.toPlainText()
        self.delete_button.setEnabled(project is not None and self._original is not None)
        if project is None or (not name and not text.strip()):
            self._check = None
            self.editor.set_error_span(None, None)
            self._set_message(strings.FORMULA_HINT if project is not None else "", None)
            self.uses.setText("")
            self.used_by.setText("")
            self.apply_button.setEnabled(False)
            return None
        check = check_formula(project.formulas, name, text, original=self._original)
        self._check = check
        error = check.error
        if error is not None:
            self.editor.set_error_span(error.position, error.end)
            self._set_message(strings.FORMULA_CHECK_ERROR.format(error), ERROR_COLOUR)
        elif check.unknown:
            self.editor.set_error_span(None, None)
            self._set_message(strings.FORMULA_CHECK_UNKNOWN.format(", ".join(check.unknown)), WARNING_COLOUR)
        else:
            self.editor.set_error_span(None, None)
            self._set_message(strings.FORMULA_CHECK_OK, OK_COLOUR)
        self.uses.setText(strings.FORMULA_USES.format(", ".join(check.references) or strings.NO_VALUE))
        self.used_by.setText(strings.FORMULA_USED_BY.format(", ".join(check.dependents) or strings.NO_VALUE))
        self.apply_button.setEnabled(error is None and self._changed(name, text))
        return check

    def _changed(self, name: str, text: str) -> bool:
        project = self.model.project
        if project is None:
            return False
        if self._original is None:
            return True
        formula = project.formulas[self._original]
        param = project.parameters.get(self._original)
        unit = param.unit if param is not None else ""
        return (
            name != self._original
            or text != formula.text
            or formula.legacy
            or self.unit_edit.text().strip() != unit
        )

    def _set_message(self, text: str, colour: QColor | None) -> None:
        self.message.setText(text)
        self.message.setStyleSheet("" if colour is None else f"color: {colour.name()};")

    def message_text(self) -> str:
        return self.message.text()

    def apply(self) -> bool:
        """Add or change the formula in the editor. False if it is refused (the reason is shown)."""
        check = self.validate()
        if check is None or not check.ok or not self.apply_button.isEnabled():
            return False
        name, text, unit = (
            self.name_edit.text().strip(),
            self.editor.toPlainText(),
            self.unit_edit.text().strip(),
        )
        if self._original is None:
            done = self.model.add_formula(name, text, unit)
        else:
            done = self.model.edit_formula(self._original, name, text, unit)
        if done:
            self._original = name
            self.refresh()
            self.select(name)
        return done

    def delete(self) -> bool:
        """Remove the formula being edited, after asking."""
        name = self._original
        if name is None or not self._confirm_delete(name):
            return False
        if not self.model.remove_formula(name):
            return False
        self._load_editor(None)
        return True

    def _confirm_delete(self, name: str) -> bool:
        return confirm_delete(
            self,
            strings.FORMULA_DELETE_TITLE,
            strings.FORMULA_DELETE_TEXT.format(name),
            strings.FORMULA_DELETE,
        )
