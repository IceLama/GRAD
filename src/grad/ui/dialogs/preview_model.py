"""Table model of an import preview: an editable units row, then the first parsed rows.

Each column header shows the column's name and kind. Cells that are not numbers are highlighted, and so are
the headers of columns with warnings. Unit edits are kept by column name, so they survive a new preview with
other options.
"""

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QBrush, QColor

from grad.core.loaders.base import ColumnKind, DecimalSeparator, LoadWarning, PreviewResult, parse_numbers
from grad.ui import strings
from grad.ui.clipboard import format_number

Index = QModelIndex | QPersistentModelIndex

BAD_CELL = QColor(255, 205, 205)
WARNED_HEADER = QColor(255, 236, 179)
UNITS_ROW = QColor(232, 240, 254)


def bad_cells(texts: Sequence[object], decimal: DecimalSeparator) -> set[int]:
    """Rows of a text column whose value is not a number (missing values are fine)."""
    if decimal is DecimalSeparator.AUTO:
        decimal = DecimalSeparator.POINT
    strings_only = [str(t) if not isinstance(t, float) else "" for t in texts]
    _, bad = parse_numbers(strings_only, decimal)
    return set(bad)


class PreviewModel(QAbstractTableModel):
    """Row 0 holds the units (editable); rows 1.. the previewed data."""

    UNITS = 0

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._preview: PreviewResult[Any] | None = None
        self._names: list[str] = []
        self._columns: list[np.ndarray] = []
        self._bad: dict[int, set[int]] = {}
        self._warnings: dict[str, list[LoadWarning]] = {}
        self._edited_units: dict[str, str] = {}

    # --- content ------------------------------------------------------------------------------------

    def set_preview(self, preview: PreviewResult[Any] | None) -> None:
        self.beginResetModel()
        self._preview = preview
        self._names = [] if preview is None else [str(name) for name in preview.head.columns]
        self._columns = (
            [] if preview is None else [preview.head[name].to_numpy() for name in preview.head.columns]
        )
        self._bad = {}
        self._warnings = {}
        if preview is not None:
            decimal = getattr(preview.options, "decimal", DecimalSeparator.POINT)
            for column, name in enumerate(self._names):
                if preview.columns.get(name) is ColumnKind.NON_NUMERIC:
                    self._bad[column] = bad_cells(list(self._columns[column]), decimal)
            for warning in preview.warnings:
                if warning.column is not None:
                    self._warnings.setdefault(warning.column, []).append(warning)
        self.endResetModel()

    def names(self) -> list[str]:
        return list(self._names)

    def units(self) -> dict[str, str]:
        """Unit of every previewed column: the user's edit, else what the file says."""
        found: Mapping[str, str] = self._preview.units if self._preview is not None else {}
        return {name: self._edited_units.get(name, found.get(name, "")) for name in self._names}

    def edited_units(self) -> dict[str, str]:
        return dict(self._edited_units)

    def set_unit(self, name: str, unit: str) -> None:
        self._edited_units[name] = unit
        if name in self._names:
            index = self.index(self.UNITS, self._names.index(name))
            self.dataChanged.emit(index, index)

    def bad_rows(self, name: str) -> set[int]:
        """Data rows (0-based) of `name` whose value is not a number."""
        return set(self._bad.get(self._names.index(name), set())) if name in self._names else set()

    # --- Qt model -----------------------------------------------------------------------------------

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid() or self._preview is None:
            return 0
        return len(self._preview.head) + 1

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._names)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Vertical:
            if role == Qt.ItemDataRole.DisplayRole:
                return strings.PREVIEW_UNITS_ROW if section == self.UNITS else str(section)
            return None
        if not 0 <= section < len(self._names) or self._preview is None:
            return None
        name = self._names[section]
        kind = self._preview.columns.get(name)
        if role == Qt.ItemDataRole.DisplayRole:
            label = strings.COLUMN_KINDS.get(kind.value if kind is not None else "", "")
            return f"{name}\n{label}" if label else name
        if role == Qt.ItemDataRole.ToolTipRole:
            lines = [name] + [w.message for w in self._warnings.get(name, [])]
            return "\n".join(lines)
        if role == Qt.ItemDataRole.BackgroundRole and name in self._warnings:
            return QBrush(WARNED_HEADER)
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row, column = index.row(), index.column()
        name = self._names[column]
        if row == self.UNITS:
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
                return self.units()[name]
            if role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(UNITS_ROW)
            if role == Qt.ItemDataRole.ToolTipRole:
                return strings.PREVIEW_UNITS_TOOLTIP
            return None
        value = self._columns[column][row - 1]
        if role == Qt.ItemDataRole.DisplayRole:
            if isinstance(value, float | np.floating):
                return format_number(float(value)) or strings.NO_VALUE
            return "" if value is None else str(value)
        if role == Qt.ItemDataRole.BackgroundRole and row - 1 in self._bad.get(column, ()):
            return QBrush(BAD_CELL)
        if role == Qt.ItemDataRole.ToolTipRole and row - 1 in self._bad.get(column, ()):
            return strings.PREVIEW_BAD_VALUE
        if role == Qt.ItemDataRole.TextAlignmentRole and isinstance(value, float | np.floating):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def flags(self, index: Index) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.row() == self.UNITS:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index: Index, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or index.row() != self.UNITS or role != Qt.ItemDataRole.EditRole:
            return False
        self.set_unit(self._names[index.column()], str(value).strip())
        return True
