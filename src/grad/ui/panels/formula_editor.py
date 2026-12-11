"""The formula text editor: highlighting from core `highlight`, completion, and the error position underlined.

Colours come from the core lexer, so the editor never re-implements the formula language. Completion offers
parameter names (quoted as formulas need them), whitelisted functions with their signatures and the constants;
it opens while a name is typed, or with Ctrl+Space.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeyEvent,
    QStandardItem,
    QStandardItemModel,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import QAbstractItemView, QCompleter, QPlainTextEdit, QTextEdit, QWidget

from grad.core.formulas import CONSTANTS, FUNCTIONS, Span, SpanKind, highlight, quote_name

#: Item data role holding the text a completion inserts.
INSERT_ROLE = Qt.ItemDataRole.UserRole + 1
#: Item data role holding the text a completion is matched by (the bare name).
MATCH_ROLE = Qt.ItemDataRole.UserRole + 2

_COLOURS: dict[SpanKind, tuple[str, bool]] = {
    SpanKind.NUMBER: ("#1c5fb0", False),
    SpanKind.NAME: ("#000000", False),
    SpanKind.QUOTED_NAME: ("#6a3d9a", False),
    SpanKind.FUNCTION: ("#00796b", True),
    SpanKind.CONSTANT: ("#b35900", False),
    SpanKind.KEYWORD: ("#a00000", True),
    SpanKind.OPERATOR: ("#555555", False),
    SpanKind.BRACKET: ("#555555", False),
    SpanKind.ERROR: ("#d00000", False),
}


@dataclass(frozen=True, slots=True)
class Completion:
    label: str
    """What the list shows, e.g. `clip(x, lo, hi)`."""
    insert: str
    """What is inserted, e.g. `clip(` or `` `Мост 1.T` ``."""
    match: str
    """What the typed prefix is compared with, e.g. `clip` or `Мост 1.T`."""


def word_at(text: str, position: int) -> tuple[int, str]:
    """Start of the name being typed before `position` and its bare prefix (without backticks)."""
    for span in highlight(text):
        if not span.start < position <= span.end:
            continue
        if text[span.start] == "`":
            return span.start, text[span.start + 1 : position].replace("``", "`").rstrip("`")
        if span.kind in (
            SpanKind.NAME,
            SpanKind.FUNCTION,
            SpanKind.CONSTANT,
            SpanKind.KEYWORD,
            SpanKind.ERROR,
        ):
            prefix = text[span.start : position]
            if prefix.isidentifier():
                return span.start, prefix
    return position, ""


class FormulaHighlighter(QSyntaxHighlighter):
    """Colours a formula document by the spans of core `highlight`."""

    def __init__(self, document: QTextDocument) -> None:
        super().__init__(document)
        self._text = ""
        self._spans: tuple[Span, ...] = ()
        self._formats: dict[SpanKind, QTextCharFormat] = {}
        for kind, (colour, bold) in _COLOURS.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(colour))
            if bold:
                fmt.setFontWeight(QFont.Weight.DemiBold)
            if kind is SpanKind.ERROR:
                fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DotLine)
                fmt.setUnderlineColor(QColor(colour))
            self._formats[kind] = fmt

    def spans(self) -> tuple[Span, ...]:
        text = self.document().toPlainText()
        if text != self._text:
            self._text = text
            self._spans = highlight(text)
        return self._spans

    def highlightBlock(self, text: str) -> None:
        block = self.currentBlock()
        start, end = block.position(), block.position() + len(text)
        for span in self.spans():
            if span.end <= start or span.start >= end:
                continue
            first = max(span.start, start)
            self.setFormat(first - start, min(span.end, end) - first, self._formats[span.kind])


class FormulaEdit(QPlainTextEdit):
    """A few lines of formula text with highlighting, completion and an error marker."""

    submitted = Signal()
    """Ctrl+Enter: apply the formula."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.highlighter = FormulaHighlighter(self.document())
        self._names: tuple[str, ...] = ()
        self._items = QStandardItemModel(self)
        self.completer = QCompleter(self)
        self.completer.setModel(self._items)
        self.completer.setCompletionRole(MATCH_ROLE)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchStartsWith)
        self.completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.completer.setWidget(self)
        self.completer.activated[QModelIndex].connect(self._on_activated)  # type: ignore[index]
        self._fill()

    # --- completion ---------------------------------------------------------------------------------

    def set_names(self, names: Sequence[str]) -> None:
        """Parameter names offered by completion."""
        self._names = tuple(names)
        self._fill()

    def all_completions(self) -> list[Completion]:
        items = [Completion(name, quote_name(name), name) for name in self._names]
        items += [Completion(signature, f"{name}(", name) for name, signature in FUNCTIONS.items()]
        items += [Completion(name, name, name) for name in CONSTANTS]
        return items

    def completions(self, prefix: str) -> list[Completion]:
        """Completions whose name starts with `prefix` (any case)."""
        folded = prefix.casefold()
        return [item for item in self.all_completions() if item.match.casefold().startswith(folded)]

    def _fill(self) -> None:
        self._items.clear()
        for item in self.all_completions():
            row = QStandardItem(item.label)
            row.setData(item.insert, INSERT_ROLE)
            row.setData(item.match, MATCH_ROLE)
            row.setEditable(False)
            self._items.appendRow(row)

    def current_word(self) -> tuple[int, str]:
        """Start and bare prefix of the name before the cursor."""
        return word_at(self.toPlainText(), self.textCursor().position())

    def insert_completion(self, insert: str) -> None:
        """Replace the name being typed with `insert`."""
        start, _ = self.current_word()
        cursor = self.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(self.textCursor().position(), QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(insert)
        self.setTextCursor(cursor)

    def complete_now(self, *, forced: bool = False) -> None:
        """Open the completion list for the name before the cursor (any name if `forced`)."""
        start, prefix = self.current_word()
        if not prefix and not forced and start == self.textCursor().position():
            self._popup().hide()
            return
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() == 0:
            self._popup().hide()
            return
        rect = self.cursorRect()
        rect.setWidth(max(240, self._popup().sizeHintForColumn(0) + 24))
        self.completer.complete(rect)

    def _popup(self) -> QAbstractItemView:
        popup = self.completer.popup()
        if popup is None:  # QCompleter always makes one
            raise RuntimeError("The completer has no popup.")
        return popup

    def _on_activated(self, index: QModelIndex) -> None:
        insert = index.data(INSERT_ROLE)
        if isinstance(insert, str):
            self.insert_completion(insert)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        popup = self._popup()
        if popup.isVisible() and e.key() in (
            Qt.Key.Key_Enter,
            Qt.Key.Key_Return,
            Qt.Key.Key_Escape,
            Qt.Key.Key_Tab,
            Qt.Key.Key_Backtab,
        ):
            e.ignore()
            return
        if e.key() == Qt.Key.Key_Space and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.complete_now(forced=True)
            return
        if (
            e.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
            and e.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(e)
        if e.text() and (e.text().isprintable() or e.key() == Qt.Key.Key_Backspace):
            self.complete_now()

    # --- error marker -------------------------------------------------------------------------------

    def set_error_span(self, start: int | None, end: int | None) -> None:
        """Underline `text[start:end]` (one character at least) as the error, or clear the marker."""
        if start is None:
            self.setExtraSelections([])
            return
        size = len(self.toPlainText())
        first = max(0, min(start, size))
        last = max(first + 1, min(end if end is not None else first + 1, size))
        if first >= size:
            first = max(0, size - 1)
            last = size
        cursor = QTextCursor(self.document())
        cursor.setPosition(first)
        cursor.setPosition(last, QTextCursor.MoveMode.KeepAnchor)
        selection = QTextEdit.ExtraSelection()
        fmt = QTextCharFormat()
        fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
        fmt.setUnderlineColor(QColor("#d00000"))
        fmt.setBackground(QColor(255, 225, 225))
        selection.format = fmt  # type: ignore[misc]
        selection.cursor = cursor  # type: ignore[misc]
        self.setExtraSelections([selection])

    def error_span(self) -> tuple[int, int] | None:
        selections = self.extraSelections()
        if not selections:
            return None
        cursor = selections[0].cursor
        return cursor.selectionStart(), cursor.selectionEnd()
