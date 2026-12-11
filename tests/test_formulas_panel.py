"""The formulas panel and the formula editor: table, live check, completion, add, edit, rename, delete."""

from typing import TYPE_CHECKING

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from pytestqt.qtbot import QtBot

from grad.core.formulas import SpanKind
from grad.ui import strings
from grad.ui.panels.formula_editor import FormulaEdit, word_at
from grad.ui.panels.formulas_panel import FormulasPanel
from grad.ui.project_model import ProjectModel, UserMessage

if TYPE_CHECKING:
    from conftest import GradprojFactory

BRIDGE, BRIDGE_2, LOAD, SUM = "Мост 1.T", "bridge 2 (raw).v", "Нагрузка, кН", "Сумма мостов"


@pytest.fixture
def model(qtbot: QtBot, gradproj_factory: "GradprojFactory") -> ProjectModel:
    model = ProjectModel()
    assert model.open(gradproj_factory())
    return model


@pytest.fixture
def messages(model: ProjectModel) -> list[UserMessage]:
    found: list[UserMessage] = []
    model.error.connect(found.append)
    return found


@pytest.fixture
def panel(qtbot: QtBot, model: ProjectModel) -> FormulasPanel:
    widget = FormulasPanel(model)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def edit(panel: FormulasPanel, name: str, text: str, unit: str = "") -> None:
    panel.name_edit.setText(name)
    panel.unit_edit.setText(unit)
    panel.editor.setPlainText(text)
    panel.validate()


def values(model: ProjectModel, name: str) -> np.ndarray:
    working = model.working()
    assert working is not None
    return working.df[name].to_numpy()


def test_table_lists_formulas_with_status(panel: FormulasPanel) -> None:
    assert panel.names() == [SUM]
    assert panel.status(SUM) == strings.FORMULA_STATUS_OK
    assert panel.message_text() == strings.FORMULA_HINT
    assert not panel.apply_button.isEnabled() and not panel.delete_button.isEnabled()


def test_a_formula_whose_dependency_is_defined_later(panel: FormulasPanel, model: ProjectModel) -> None:
    edit(panel, "Нагрузка, т", "`Нагрузка, Н` / 9806.65", "т")
    assert panel.message_text() == strings.FORMULA_CHECK_UNKNOWN.format("Нагрузка, Н")
    assert panel.apply_button.isEnabled()  # an unknown name is only a warning
    assert panel.apply()
    assert panel.editing() == "Нагрузка, т"
    working = model.working()
    assert working is not None
    error = working.formula_errors["Нагрузка, т"]  # not computed until its dependency exists
    assert panel.status("Нагрузка, т") == strings.FORMULA_STATUS_ERROR.format(error)

    panel.new_formula()
    edit(panel, "Нагрузка, Н", f"`{LOAD}` * 1000", "Н")
    assert panel.message_text() == strings.FORMULA_CHECK_OK
    assert panel.used_by.text() == strings.FORMULA_USED_BY.format("Нагрузка, т")
    assert panel.apply()

    assert panel.names() == [SUM, "Нагрузка, т", "Нагрузка, Н"]
    assert panel.status("Нагрузка, т") == strings.FORMULA_STATUS_OK
    np.testing.assert_array_equal(values(model, "Нагрузка, т"), values(model, LOAD) * 1000 / 9806.65)
    project = model.project
    assert project is not None
    assert project.parameters["Нагрузка, т"].unit == "т"
    assert project.parameters["Нагрузка, Н"].unit == "Н"


def test_errors_are_marked_at_their_position(panel: FormulasPanel, model: ProjectModel) -> None:
    edit(panel, "x", f"`{BRIDGE}` + * 2")
    check = panel.validate()
    assert check is not None and check.error is not None
    span = panel.editor.error_span()
    assert span is not None and span[0] == check.error.position
    assert panel.message_text() == strings.FORMULA_CHECK_ERROR.format(check.error)
    assert not panel.apply_button.isEnabled()
    assert not panel.apply()

    edit(panel, BRIDGE, "1")  # a raw name cannot be redefined
    assert not panel.apply_button.isEnabled()
    edit(panel, "x", "x + 1")  # a formula cannot use itself
    assert not panel.apply_button.isEnabled()
    edit(panel, "x", "1")
    assert panel.editor.error_span() is None
    project = model.project
    assert project is not None and "x" not in project.formulas


def test_edit_rename_and_unit(panel: FormulasPanel, model: ProjectModel) -> None:
    panel.select(SUM)
    assert panel.editing() == SUM
    assert panel.name_edit.text() == SUM
    assert panel.editor.toPlainText() == f"`{BRIDGE}` + `{BRIDGE_2}`"
    assert not panel.apply_button.isEnabled()  # nothing changed yet

    edit(panel, "Мосты.сумма", f"(`{BRIDGE}` + `{BRIDGE_2}`) / 2", "мВ")
    assert panel.apply()
    project = model.project
    assert project is not None
    assert list(project.formulas) == ["Мосты.сумма"]
    assert project.parameters["Мосты.сумма"].unit == "мВ"
    assert panel.names() == ["Мосты.сумма"]
    assert panel.editing() == "Мосты.сумма"
    np.testing.assert_allclose(
        values(model, "Мосты.сумма"), (values(model, BRIDGE) + values(model, BRIDGE_2)) / 2, rtol=0, atol=0
    )
    assert model.can_undo is False  # formulas are not journal operations
    assert model.dirty


def test_refused_edit_changes_nothing(
    panel: FormulasPanel, model: ProjectModel, messages: list[UserMessage]
) -> None:
    project = model.project
    assert project is not None
    assert model.add_formula("Другая", f"`{SUM}` * 2")
    assert not model.edit_formula(SUM, "Другая", "1", "")  # the new name is taken
    assert messages[-1].title == strings.ERROR_FORMULA.format(SUM)
    assert list(project.formulas) == [SUM, "Другая"]
    assert project.formulas[SUM].text == f"`{BRIDGE}` + `{BRIDGE_2}`"


def test_delete_asks_first(
    panel: FormulasPanel, model: ProjectModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [False, True]
    monkeypatch.setattr(panel, "_confirm_delete", lambda name: answers.pop(0))
    panel.select(SUM)
    assert not panel.delete()
    assert panel.names() == [SUM]
    assert panel.delete()
    assert panel.names() == []
    assert panel.editing() is None
    project = model.project
    assert project is not None and SUM not in project.parameters


def test_panel_follows_the_project(panel: FormulasPanel, model: ProjectModel) -> None:
    panel.select(SUM)
    model.close()
    assert panel.names() == []
    assert not panel.editor.isEnabled() and not panel.new_button.isEnabled()
    assert panel.editing() is None


def test_completion_offers_names_functions_and_constants(qtbot: QtBot) -> None:
    editor = FormulaEdit()
    qtbot.addWidget(editor)
    editor.set_names([BRIDGE, "Мост 2", "speed"])
    assert [c.label for c in editor.completions("мо")] == [BRIDGE, "Мост 2"]
    assert [c.insert for c in editor.completions("мост 1")] == [f"`{BRIDGE}`"]
    labels = [c.label for c in editor.completions("cl")]
    assert labels and labels[0].startswith("clip(")
    assert [c.insert for c in editor.completions("sq")][0] == "sqrt("
    assert "pi" in [c.label for c in editor.completions("p")]

    editor.setPlainText("2 * `Мо")
    cursor = editor.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    assert editor.current_word() == (4, "Мо")
    editor.insert_completion(f"`{BRIDGE}`")
    assert editor.toPlainText() == f"2 * `{BRIDGE}`"

    editor.setPlainText("1 + sq")
    cursor.movePosition(cursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    editor.insert_completion("sqrt(")
    assert editor.toPlainText() == "1 + sqrt("


def test_word_at() -> None:
    assert word_at("", 0) == (0, "")
    assert word_at("abc + de", 8) == (6, "de")
    assert word_at("abc + de", 5) == (5, "")
    assert word_at("`Мост 1.T` * 2", 7) == (0, "Мост 1")
    assert word_at("x + `a``b", 9) == (4, "a`b")


def test_highlighting_follows_the_core_lexer(qtbot: QtBot) -> None:
    editor = FormulaEdit()
    qtbot.addWidget(editor)
    editor.setPlainText(f"sqrt(`{BRIDGE}`) + 2.5 * pi + nosuch(1)")
    kinds = [span.kind for span in editor.highlighter.spans()]
    assert SpanKind.FUNCTION in kinds and SpanKind.QUOTED_NAME in kinds
    assert SpanKind.NUMBER in kinds and SpanKind.CONSTANT in kinds and SpanKind.ERROR in kinds


def test_ctrl_enter_submits(qtbot: QtBot) -> None:
    editor = FormulaEdit()
    qtbot.addWidget(editor)
    submitted: list[int] = []
    editor.submitted.connect(lambda: submitted.append(1))
    event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    editor.keyPressEvent(event)
    assert submitted == [1]
    assert editor.toPlainText() == ""


def test_error_span_is_clamped_to_the_text(qtbot: QtBot) -> None:
    editor = FormulaEdit()
    qtbot.addWidget(editor)
    editor.setPlainText("1 +")
    editor.set_error_span(3, None)
    assert editor.error_span() == (2, 3)
    editor.set_error_span(None, None)
    assert editor.error_span() is None
