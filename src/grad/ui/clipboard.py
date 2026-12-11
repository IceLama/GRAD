"""Copy tables to the clipboard for spreadsheets and documents.

A table goes on the clipboard twice: as tab-separated text and as an HTML table. Numbers keep full precision
(the shortest text that reads back as the same float64, never rounded) and use the system locale's decimal
separator, so a spreadsheet program in that locale reads them as numbers.
"""

import html
import math
from collections.abc import Sequence

from PySide6.QtCore import QLocale, QMimeData
from PySide6.QtWidgets import QApplication

type Cell = str | float | int | None


def decimal_point(locale: QLocale | None = None) -> str:
    """The decimal separator of `locale` (the system locale by default)."""
    point = (locale or QLocale.system()).decimalPoint()
    return point if point in (".", ",") else "."


def format_number(value: float | int, point: str = ".") -> str:
    """`value` as copied text: integers as they are, floats by their shortest round-trip repr with `point` as
    the decimal separator, NaN as an empty cell, infinities as `inf` / `-inf`."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        return ""
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    text = repr(float(value))
    return text.replace(".", point) if point != "." else text


def _text(cell: Cell, point: str) -> str:
    if cell is None:
        return ""
    if isinstance(cell, str):
        return cell
    return format_number(cell, point)


def table_text(headers: Sequence[str], rows: Sequence[Sequence[Cell]], point: str = ".") -> str:
    """Tab-separated text, one line per row after the header line. Tabs and line breaks in cells become
    spaces, so every row stays on one line."""

    def clean(text: str) -> str:
        return text.replace("\t", " ").replace("\r", " ").replace("\n", " ")

    lines = ["\t".join(clean(h) for h in headers)]
    lines += ["\t".join(clean(_text(cell, point)) for cell in row) for row in rows]
    return "\n".join(lines) + "\n"


def table_html(headers: Sequence[str], rows: Sequence[Sequence[Cell]], point: str = ".") -> str:
    """The same table as an HTML fragment, every cell escaped."""
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(_text(cell, point))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f"<table><tr>{head}</tr>{body}</table>"


def table_mime(headers: Sequence[str], rows: Sequence[Sequence[Cell]], point: str | None = None) -> QMimeData:
    """Clipboard data for a table: plain text and HTML. `point` defaults to the system's decimal separator."""
    separator = decimal_point() if point is None else point
    mime = QMimeData()
    mime.setText(table_text(headers, rows, separator))
    mime.setHtml(table_html(headers, rows, separator))
    return mime


def copy_table(headers: Sequence[str], rows: Sequence[Sequence[Cell]], point: str | None = None) -> None:
    """Put a table on the clipboard."""
    QApplication.clipboard().setMimeData(table_mime(headers, rows, point))


def copy_text(text: str) -> None:
    QApplication.clipboard().setText(text)
