"""The processing log: the journal's operations in order, undone ones greyed below, with Undo and Redo."""

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QBrush, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from grad.ui import strings

#: Item data role holding True for an undone operation.
UNDONE_ROLE = Qt.ItemDataRole.UserRole + 1


class ProcessingLogPanel(QWidget):
    """Shows the journal. The buttons trigger the window's Undo and Redo actions and follow their state."""

    def __init__(self, undo_action: QAction, redo_action: QAction, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list.setWordWrap(True)
        self.empty_label = QLabel(strings.LOG_EMPTY)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setEnabled(False)

        self.undo_button = self._button(undo_action, strings.ACTION_UNDO)
        self.redo_button = self._button(redo_action, strings.ACTION_REDO)
        buttons = QHBoxLayout()
        buttons.addWidget(self.undo_button)
        buttons.addWidget(self.redo_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.empty_label, 1)
        layout.addLayout(buttons)
        self.set_entries((), ())

    @staticmethod
    def _button(action: QAction, text: str) -> QPushButton:
        # The action's own text names the operation and gets long, so the button keeps a short label.
        button = QPushButton(action.icon(), text.replace("&", ""))
        button.clicked.connect(action.trigger)

        def follow() -> None:
            button.setEnabled(action.isEnabled())
            button.setToolTip(action.text().replace("&", ""))

        action.changed.connect(follow)
        follow()
        return button

    def set_entries(self, applied: Sequence[str], undone: Sequence[str]) -> None:
        """Show `applied` operations in journal order, then `undone` ones in the order Redo brings back."""
        self.list.clear()
        grey = QBrush(self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
        for number, text in enumerate(applied, start=1):
            item = QListWidgetItem(f"{number}. {text}")
            item.setData(UNDONE_ROLE, False)
            self.list.addItem(item)
        for number, text in enumerate(undone, start=len(applied) + 1):
            item = QListWidgetItem(f"{number}. {text}")
            item.setData(UNDONE_ROLE, True)
            item.setForeground(grey)
            font = item.font()
            font.setItalic(True)
            item.setFont(font)
            item.setToolTip(strings.LOG_UNDONE_TOOLTIP)
            self.list.addItem(item)
        empty = not applied and not undone
        self.list.setVisible(not empty)
        self.empty_label.setVisible(empty)
        if applied:
            self.list.scrollToItem(self.list.item(len(applied) - 1))

    def entries(self) -> list[tuple[str, bool]]:
        """(text, undone) of every line, top to bottom."""
        return [
            (item.text(), bool(item.data(UNDONE_ROLE)))
            for item in (self.list.item(row) for row in range(self.list.count()))
        ]
