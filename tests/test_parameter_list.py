import json

import pytest
from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QAction
from pytestqt.qtbot import QtBot

from grad.core.project import ParameterSource
from grad.ui import strings
from grad.ui.panels.parameter_list import (
    PARAMETERS_MIME,
    ParameterPanel,
    ParameterRow,
    ParameterTableModel,
    names_from_mime,
    parameters_mime,
)
from grad.ui.panels.processing_log import ProcessingLogPanel

ROWS = [
    ParameterRow("Time", "с"),
    ParameterRow("Мост 1.T", "мВ", description="Первый мост"),
    ParameterRow("Мост 11T"),
    ParameterRow("bridge 2 (raw).v"),
    ParameterRow("Нагрузка, кН", "кН"),
    ParameterRow("Сумма мостов", source=ParameterSource.DERIVED),
    ParameterRow("Ошибка", source=ParameterSource.DERIVED, error="unknown name 'x'"),
]


@pytest.fixture
def panel(qtbot: QtBot) -> ParameterPanel:
    widget = ParameterPanel()
    qtbot.addWidget(widget)
    widget.set_rows(ROWS)
    return widget


def cell(
    model: ParameterTableModel, row: int, column: int, role: Qt.ItemDataRole = Qt.ItemDataRole.DisplayRole
):
    return model.index(row, column).data(role)


def test_columns_show_name_unit_and_kind(panel: ParameterPanel) -> None:
    model = panel.model
    assert model.rowCount() == len(ROWS)
    assert [model.headerData(c, Qt.Orientation.Horizontal) for c in range(3)] == [
        strings.COLUMN_NAME,
        strings.COLUMN_UNIT,
        strings.COLUMN_KIND,
    ]
    assert [cell(model, 1, c) for c in range(3)] == ["Мост 1.T", "мВ", strings.KIND_RAW]
    assert [cell(model, 5, c) for c in range(3)] == ["Сумма мостов", "", strings.KIND_DERIVED]
    assert cell(model, 1, 2, Qt.ItemDataRole.ToolTipRole) == strings.KIND_RAW_TOOLTIP
    assert cell(model, 5, 2, Qt.ItemDataRole.ToolTipRole) == strings.KIND_DERIVED_TOOLTIP
    assert cell(model, 1, 0, Qt.ItemDataRole.ToolTipRole) == "Первый мост"


def test_formula_error_is_marked(panel: ParameterPanel) -> None:
    model = panel.model
    assert cell(model, 6, 0, Qt.ItemDataRole.ToolTipRole) == strings.FORMULA_ERROR_TOOLTIP.format(
        "unknown name 'x'"
    )
    assert cell(model, 6, 0, Qt.ItemDataRole.DecorationRole) is not None
    assert cell(model, 5, 0, Qt.ItemDataRole.DecorationRole) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", [r.name for r in ROWS]),
        ("мост", ["Мост 1.T", "Мост 11T", "Сумма мостов"]),  # Cyrillic, case-insensitive
        ("МОСТ 1", ["Мост 1.T", "Мост 11T"]),
        ("1.t", ["Мост 1.T"]),  # the dot is a dot, not "any character"
        ("(raw).", ["bridge 2 (raw).v"]),  # brackets are not a regular expression
        (", кн", ["Нагрузка, кН"]),
        ("нет такого", []),
    ],
)
def test_filter_matches_plain_text(
    panel: ParameterPanel, qtbot: QtBot, text: str, expected: list[str]
) -> None:
    panel.filter_edit.setText(text)  # typing Cyrillic with QTest aborts offscreen
    assert panel.visible_names() == expected


def test_multi_select_and_selection_survives_updates(panel: ParameterPanel) -> None:
    panel.select_names(["Сумма мостов", "Time", "нет такого"])
    assert panel.selected_names() == ["Time", "Сумма мостов"]

    panel.set_rows([*ROWS[:5], ParameterRow("Новый", source=ParameterSource.DERIVED), ROWS[5]])
    assert panel.selected_names() == ["Time", "Сумма мостов"]

    panel.set_rows(ROWS[:3])
    assert panel.selected_names() == ["Time"]


def test_rows_hidden_by_the_filter_leave_the_selection(panel: ParameterPanel) -> None:
    # What is selected is what the user sees selected, so Export never takes a hidden parameter.
    panel.select_names(["Time", "Мост 1.T"])
    panel.filter_edit.setText("мост")  # typing Cyrillic with QTest aborts offscreen
    assert panel.selected_names() == ["Мост 1.T"]
    panel.filter_edit.clear()
    assert panel.selected_names() == ["Мост 1.T"]


def test_drag_data_holds_the_selected_names(panel: ParameterPanel) -> None:
    rows = [panel.model.index(r, c) for r in (4, 1) for c in range(3)]  # every column, out of order

    mime = panel.model.mimeData(rows)

    assert PARAMETERS_MIME in panel.model.mimeTypes()
    assert json.loads(bytes(mime.data(PARAMETERS_MIME).data()).decode("utf-8")) == [
        "Мост 1.T",
        "Нагрузка, кН",
    ]
    assert mime.text() == "Мост 1.T\nНагрузка, кН"
    assert names_from_mime(mime) == ["Мост 1.T", "Нагрузка, кН"]
    assert panel.model.supportedDragActions() == Qt.DropAction.CopyAction
    flags = panel.model.flags(panel.model.index(0, 0))
    assert flags & Qt.ItemFlag.ItemIsDragEnabled
    assert panel.view.dragEnabled()


def test_drag_through_the_filter_uses_source_rows(panel: ParameterPanel, qtbot: QtBot) -> None:
    panel.filter_edit.setText("мост")  # typing Cyrillic with QTest aborts offscreen
    shown = [panel.proxy.index(row, 0) for row in range(panel.proxy.rowCount())]

    mime = panel.proxy.mimeData(shown)

    assert names_from_mime(mime) == ["Мост 1.T", "Мост 11T", "Сумма мостов"]


def test_names_from_foreign_mime() -> None:
    plain = QMimeData()
    plain.setText("Time")
    broken = QMimeData()
    broken.setData(PARAMETERS_MIME, b"{not json")
    not_a_list = QMimeData()
    not_a_list.setData(PARAMETERS_MIME, b'{"a": 1}')

    assert names_from_mime(plain) == []
    assert names_from_mime(broken) == []
    assert names_from_mime(not_a_list) == []
    assert names_from_mime(parameters_mime([])) == []


def test_empty_list(qtbot: QtBot) -> None:
    panel = ParameterPanel()
    qtbot.addWidget(panel)
    panel.set_rows([])
    assert panel.visible_names() == []
    assert panel.selected_names() == []


# --- processing log -------------------------------------------------------------------------------------


def test_log_lists_applied_then_undone(qtbot: QtBot) -> None:
    undo, redo = QAction(strings.ACTION_UNDO), QAction(strings.ACTION_REDO)
    log = ProcessingLogPanel(undo, redo)
    qtbot.addWidget(log)
    log.show()
    assert log.empty_label.isVisible() and not log.list.isVisible()

    log.set_entries(["Сдвиг", "Вырезан участок"], ["Обрезка"])

    assert log.entries() == [("1. Сдвиг", False), ("2. Вырезан участок", False), ("3. Обрезка", True)]
    assert log.list.item(2).font().italic()
    assert log.list.item(2).toolTip() == strings.LOG_UNDONE_TOOLTIP
    assert log.list.isVisible() and not log.empty_label.isVisible()


def test_log_buttons_follow_the_actions(qtbot: QtBot) -> None:
    undo, redo = QAction(strings.ACTION_UNDO), QAction(strings.ACTION_REDO)
    triggered: list[str] = []
    undo.triggered.connect(lambda: triggered.append("undo"))
    redo.triggered.connect(lambda: triggered.append("redo"))
    redo.setEnabled(False)
    log = ProcessingLogPanel(undo, redo)
    qtbot.addWidget(log)

    assert log.undo_button.isEnabled() and not log.redo_button.isEnabled()
    undo.setText(strings.ACTION_UNDO_NAMED.format("Сдвиг"))
    assert log.undo_button.toolTip() == "Отменить: Сдвиг"
    assert log.undo_button.text() == "Отменить"

    qtbot.mouseClick(log.undo_button, Qt.MouseButton.LeftButton)
    redo.setEnabled(True)
    qtbot.mouseClick(log.redo_button, Qt.MouseButton.LeftButton)
    assert triggered == ["undo", "redo"]
