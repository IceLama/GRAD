"""Copying tables: full-precision numbers, the decimal separator, TSV and HTML, the range stats panel."""

import math
from typing import TYPE_CHECKING

import pytest
from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from grad.ui import strings
from grad.ui.clipboard import (
    copy_table,
    copy_text,
    decimal_point,
    format_number,
    table_html,
    table_mime,
    table_text,
)
from grad.ui.plots.time_plot import TimePlot
from grad.ui.project_model import ProjectModel

if TYPE_CHECKING:
    from conftest import GradprojFactory


def test_numbers_keep_full_precision() -> None:
    assert format_number(0.1 + 0.2) == "0.30000000000000004"
    assert float(format_number(1 / 3)) == 1 / 3
    assert format_number(1 / 3, ",") == "0,3333333333333333"
    assert format_number(-2.5e-12, ",") == "-2,5e-12"
    assert format_number(42) == "42"
    assert format_number(True) == "True"
    assert format_number(math.nan) == ""
    assert format_number(math.inf) == "inf" and format_number(-math.inf) == "-inf"


def test_decimal_point_follows_the_locale() -> None:
    assert decimal_point(QLocale(QLocale.Language.Russian, QLocale.Country.Russia)) == ","
    assert decimal_point(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)) == "."
    assert decimal_point() in (".", ",")


def test_table_text_and_html() -> None:
    headers = ["Параметр", "Значение"]
    rows = [["Мост 1.T", 0.5], ["a\tb\nc", None], ["<b>&", math.nan]]
    assert table_text(headers, rows, ",") == "Параметр\tЗначение\nМост 1.T\t0,5\na b c\t\n<b>&\t\n"
    html = table_html(headers, rows)
    assert "<th>Параметр</th>" in html
    assert "<td>&lt;b&gt;&amp;</td>" in html
    assert "<td>0.5</td>" in html
    assert table_text([], []) == "\n"


def test_copy_puts_text_and_html_on_the_clipboard(qtbot: QtBot) -> None:
    mime = table_mime(["x"], [[1.5]], ",")
    assert mime.text() == "x\n1,5\n" and "<td>1,5</td>" in mime.html()
    copy_table(["x", "y"], [[1.25, 2]], ".")
    clipboard = QApplication.clipboard()
    assert clipboard.text() == "x\ty\n1.25\t2\n"
    assert "<td>1.25</td>" in clipboard.mimeData().html()
    copy_text("`Мост` = 2 * x")
    assert clipboard.text() == "`Мост` = 2 * x"


@pytest.fixture
def plot(qtbot: QtBot, gradproj_factory: "GradprojFactory") -> TimePlot:
    model = ProjectModel()
    assert model.open(gradproj_factory())
    widget = TimePlot(model)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_range_stats_are_copied_as_a_table(plot: TimePlot) -> None:
    panel = plot.range_panel
    assert not panel.copy_button.isEnabled()
    plot.add_parameters(["Мост 1.T", "sine"])
    plot.set_range(1.0, 2.0)
    assert panel.copy_button.isEnabled()

    panel.copy_table(",")
    lines = QApplication.clipboard().text().splitlines()
    assert lines[0] == "\t".join(strings.RANGE_COLUMNS)
    rows = {line.split("\t")[0]: line.split("\t")[1:] for line in lines[1:]}
    assert set(rows) == {"Мост 1.T", "sine"}
    working = plot.model.working()
    assert working is not None
    mask = (working.time >= 1.0) & (working.time < 2.0)
    values = working.df["Мост 1.T"].to_numpy()[mask]
    assert rows["Мост 1.T"][0] == repr(float(values.min())).replace(".", ",")
    assert rows["Мост 1.T"][2] == repr(float(values.mean())).replace(".", ",")
    assert rows["Мост 1.T"][5:] == [str(mask.sum()), "0"]
    assert panel.table_rows()[0][0] in rows

    panel.copy_button.click()  # with the system's separator
    assert QApplication.clipboard().text().splitlines()[0] == "\t".join(strings.RANGE_COLUMNS)
