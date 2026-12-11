"""The parameter list: name, unit and raw/derived marker, a filter box, multi-select, and drag to plots."""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QLineEdit,
    QStyle,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from grad.core.project import ParameterSource
from grad.ui import strings

#: MIME type of dragged parameters: a JSON array of parameter names, UTF-8.
PARAMETERS_MIME = "application/x-grad-parameters"

Index = QModelIndex | QPersistentModelIndex


@dataclass(frozen=True, slots=True)
class ParameterRow:
    """One line of the list."""

    name: str
    unit: str = ""
    source: ParameterSource = ParameterSource.RAW
    description: str = ""
    error: str | None = None
    """Why the formula of a derived parameter could not be evaluated."""


def parameters_mime(names: Sequence[str]) -> QMimeData:
    """Drag data for `names`: `PARAMETERS_MIME` for GRAD widgets, plain text (a name per line) for others."""
    mime = QMimeData()
    mime.setData(PARAMETERS_MIME, json.dumps(list(names), ensure_ascii=False).encode("utf-8"))
    mime.setText("\n".join(names))
    return mime


def names_from_mime(mime: QMimeData) -> list[str]:
    """Parameter names dragged from the list, or [] if `mime` holds none."""
    if not mime.hasFormat(PARAMETERS_MIME):
        return []
    try:
        names = json.loads(bytes(mime.data(PARAMETERS_MIME).data()).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(names, list):
        return []
    return [name for name in names if isinstance(name, str)]


class ParameterTableModel(QAbstractTableModel):
    """Rows of `ParameterRow` in project order: raw parameters, then derived ones."""

    NAME, UNIT, KIND = range(3)
    _HEADERS = (strings.COLUMN_NAME, strings.COLUMN_UNIT, strings.COLUMN_KIND)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: tuple[ParameterRow, ...] = ()

    def rows(self) -> tuple[ParameterRow, ...]:
        return self._rows

    def set_rows(self, rows: Iterable[ParameterRow]) -> None:
        self.beginResetModel()
        self._rows = tuple(rows)
        self.endResetModel()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008 - Qt's own signature
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008 - Qt's own signature
        return 0 if parent.isValid() else len(self._HEADERS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation is Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self._HEADERS[section]
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        derived = row.source is ParameterSource.DERIVED
        if role == Qt.ItemDataRole.DisplayRole:
            if column == self.NAME:
                return row.name
            if column == self.UNIT:
                return row.unit
            return strings.KIND_DERIVED if derived else strings.KIND_RAW
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == self.KIND:
                return strings.KIND_DERIVED_TOOLTIP if derived else strings.KIND_RAW_TOOLTIP
            if row.error is not None:
                return strings.FORMULA_ERROR_TOOLTIP.format(row.error)
            return row.description or row.name
        if role == Qt.ItemDataRole.DecorationRole and column == self.NAME and row.error is not None:
            return QApplication.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        if role == Qt.ItemDataRole.UserRole:
            return row.name
        return None

    def flags(self, index: Index) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled

    def mimeTypes(self) -> list[str]:
        return [PARAMETERS_MIME, "text/plain"]

    def mimeData(self, indexes: Sequence[QModelIndex]) -> QMimeData:
        rows = sorted({index.row() for index in indexes if index.isValid()})
        return parameters_mime([self._rows[row].name for row in rows])

    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.CopyAction


class ParameterPanel(QWidget):
    """The filter box above the parameter table.

    The selection survives new rows (after undo, a new formula...) but not the filter: rows it hides leave the
    selection, so the selection is always what the user sees.
    """

    selection_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = ParameterTableModel(self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterKeyColumn(ParameterTableModel.NAME)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(strings.FILTER_PLACEHOLDER)
        self.filter_edit.setClearButtonEnabled(True)
        # A fixed string: dots, brackets and other characters in names match themselves.
        self.filter_edit.textChanged.connect(self.proxy.setFilterFixedString)

        self.view = QTreeView()
        self.view.setModel(self.proxy)
        self.view.setRootIsDecorated(False)
        self.view.setUniformRowHeights(True)
        self.view.setAllColumnsShowFocus(True)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setDragEnabled(True)
        self.view.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.view.setDefaultDropAction(Qt.DropAction.CopyAction)
        header = self.view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(ParameterTableModel.NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(ParameterTableModel.UNIT, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(ParameterTableModel.KIND, QHeaderView.ResizeMode.ResizeToContents)
        self.view.selectionModel().selectionChanged.connect(self.selection_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.filter_edit)
        layout.addWidget(self.view)

    def set_rows(self, rows: Iterable[ParameterRow]) -> None:
        selected = self.selected_names()
        self.model.set_rows(rows)
        self.select_names(selected)

    def visible_names(self) -> list[str]:
        """Names that pass the filter, in list order."""
        return [
            self.proxy.index(row, ParameterTableModel.NAME).data(Qt.ItemDataRole.UserRole)
            for row in range(self.proxy.rowCount())
        ]

    def selected_names(self) -> list[str]:
        """Selected parameters in list order. Rows the filter hides are not selected."""
        rows = {self.proxy.mapToSource(index).row() for index in self.view.selectionModel().selectedRows()}
        return [self.model.rows()[row].name for row in sorted(rows)]

    def select_names(self, names: Iterable[str]) -> None:
        """Select the rows of `names` that are shown; clear the rest of the selection."""
        wanted = set(names)
        selection = QItemSelection()
        for row in range(self.proxy.rowCount()):
            index = self.proxy.index(row, ParameterTableModel.NAME)
            if index.data(Qt.ItemDataRole.UserRole) in wanted:
                selection.select(index, index)
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        self.view.selectionModel().select(selection, flags)
