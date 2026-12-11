"""Export: the CSV export dialog, the protocol dialog, and the content of the exported CSV and HTML."""

import base64
import html
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QDialogButtonBox
from pytestqt.qtbot import QtBot

from grad.core.calibration import format_equation
from grad.core.operations import ShiftSamples, ZeroOffset
from grad.ui import strings
from grad.ui.dialogs import export_dialog as export_module
from grad.ui.dialogs.export_dialog import ExportDialog, ExportOptions, ProtocolDialog, ProtocolOptions
from grad.ui.main_window import MainWindow, SaveChoice
from grad.ui.plots.calibration_plots import PNG_SIZE
from grad.ui.plots.common import PNG_SCALE
from grad.ui.plots.time_plot import TimePlot
from grad.ui.protocol import protocol_text
from grad.ui.settings import open_settings

if TYPE_CHECKING:
    from conftest import GradprojFactory

NAMES = ["sine", "noise", "Нагрузка, кН", "Мост 1.T", "bridge 2 (raw).v", "Сумма мостов"]


@pytest.fixture
def settings(tmp_path: Path) -> QSettings:
    return open_settings(tmp_path / "settings")


def make_dialog(qtbot: QtBot, **kwargs: object) -> ExportDialog:
    dialog = ExportDialog(NAMES, **kwargs)  # type: ignore[arg-type]
    qtbot.addWidget(dialog)
    return dialog


def ok_enabled(dialog: ExportDialog) -> bool:
    return dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()


# --- the CSV export dialog ------------------------------------------------------------------------------


def test_all_parameters_and_the_whole_record_by_default(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot)
    assert dialog.options() == ExportOptions(None, None, ";", ".", False)
    assert not dialog.selection_button.isEnabled()
    assert ok_enabled(dialog)


def test_selected_parameters_and_the_plot_selection_start_chosen(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, checked=["Сумма мостов", "Мост 1.T"], selection=(1.0, 2.5))
    options = dialog.options()
    assert options.parameters == ("Мост 1.T", "Сумма мостов")  # in list order
    assert options.t_range == (1.0, 2.5)
    assert not dialog.whole_check.isChecked()
    dialog.whole_check.setChecked(True)
    assert dialog.options().t_range is None
    dialog.selection_button.click()
    assert dialog.options().t_range == (1.0, 2.5)


def test_choices_are_checked(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, record=(0.0, 4.0))
    dialog.set_checked([])
    assert not ok_enabled(dialog)
    assert dialog.error.text() == strings.EXPORT_NOTHING_CHOSEN
    dialog.set_checked(["sine"])
    assert ok_enabled(dialog)

    dialog.set_delimiter(",")
    dialog.set_decimal(",")
    assert not ok_enabled(dialog)
    assert dialog.error.text() == strings.EXPORT_SAME_SEPARATORS
    dialog.set_delimiter("\t")
    assert ok_enabled(dialog)
    assert dialog.options().delimiter == "\t" and dialog.options().decimal == ","

    dialog.whole_check.setChecked(False)
    assert dialog.options().t_range == (0.0, 4.0)  # the record, until the user types
    dialog.from_edit.setText("3")
    dialog.from_edit.textEdited.emit("3")
    dialog.to_edit.setText("2")
    dialog.to_edit.textEdited.emit("2")
    assert not ok_enabled(dialog)
    assert dialog.error.text() == strings.EXPORT_BAD_RANGE
    dialog.to_edit.setText("x")
    dialog.to_edit.textEdited.emit("x")
    assert dialog.error.text() == strings.CALIBRATION_BAD_TIME.format("x")
    dialog.to_edit.setText("3,5")
    dialog.to_edit.textEdited.emit("3,5")
    assert dialog.options().t_range == (3.0, 3.5)
    assert dialog.options().parameters == ("sine",)


def test_separators_and_units_row_are_remembered(qtbot: QtBot, settings: QSettings) -> None:
    first = make_dialog(qtbot, settings=settings)
    first.set_delimiter("\t")
    first.set_decimal(",")
    first.units_check.setChecked(True)
    first.accept()
    assert settings.value(export_module.DELIMITER_KEY) == "\t"

    second = make_dialog(qtbot, settings=settings)
    options = second.options()
    assert (options.delimiter, options.decimal, options.units_row) == ("\t", ",", True)

    cancelled = make_dialog(qtbot, settings=settings)
    cancelled.set_delimiter(";")
    cancelled.reject()
    assert settings.value(export_module.DELIMITER_KEY) == "\t"


def test_clock_projects_show_clock_times(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, selection=(36000.25, 36001.0), clock=True)
    assert dialog.from_edit.text() == "10:00:00.25"
    assert dialog.options().t_range == (36000.25, 36001.0)


def test_protocol_dialog(qtbot: QtBot) -> None:
    dialog = ProtocolDialog(["1. a = 2 * b", "2. c = d"])
    qtbot.addWidget(dialog)
    assert dialog.options() == ProtocolOptions((0, 1), 6)
    dialog.calibrations.item(0).setCheckState(dialog.calibrations.item(0).checkState().Unchecked)
    dialog.sig_spin.setValue(4)
    assert dialog.options() == ProtocolOptions((1,), 4)
    empty = ProtocolDialog([])
    qtbot.addWidget(empty)
    assert empty.options() == ProtocolOptions((), 6)


def test_protocol_text_covers_every_label() -> None:
    text = protocol_text()
    assert text.lang == "ru"
    assert text.title.format("x") == strings.PROTOCOL_PAGE_TITLE.format("x")
    assert set(text.warning_texts) == set(strings.CALIBRATION_WARNING_TEXTS)


# --- exported files, through the window -------------------------------------------------------------------


@pytest.fixture
def window(qtbot: QtBot, settings: QSettings, tmp_path: Path) -> Iterator[MainWindow]:
    widget = MainWindow(settings, log_dir=tmp_path / "logs")
    widget._ask_save_changes = lambda: SaveChoice.DISCARD  # type: ignore[method-assign]
    widget.show()
    qtbot.waitExposed(widget)
    yield widget
    widget.model.close()
    widget.close()
    widget.deleteLater()


def test_exported_csv_content(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.open_path(gradproj_factory())
    target = tmp_path / "участок.csv"
    monkeypatch.setattr(window, "_ask_export_path", lambda: target)
    window.parameter_panel.select_names(["Сумма мостов", "Нагрузка, кН"])
    [plot] = window.plots()
    assert isinstance(plot, TimePlot)
    plot.set_range(0.5, 0.75)

    dialogs: list[ExportDialog] = []

    def ask() -> ExportOptions | None:
        project = window.model.project
        assert project is not None
        dialog = ExportDialog(
            [n for n in project.parameters if n != project.meta.time_column],
            window.parameter_panel.selected_names(),
            window.plot_selection(),
        )
        dialog.set_decimal(",")
        dialog.units_check.setChecked(True)
        dialogs.append(dialog)
        return dialog.options()

    monkeypatch.setattr(window, "_ask_export_options", ask)
    assert window.export()
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    assert lines[:2] == ["Time;Нагрузка, кН;Сумма мостов", "с;кН;"]
    working = window.model.working()
    assert working is not None
    rows = working.df[(working.time >= 0.5) & (working.time < 0.75)]
    assert len(lines) == 2 + len(rows) == 6
    for line, (_, row) in zip(lines[2:], rows.iterrows(), strict=True):
        cells = line.split(";")
        assert [float(c.replace(",", ".")) for c in cells] == [
            row["Time"],
            row["Нагрузка, кН"],
            row["Сумма мостов"],
        ]
    assert "," in lines[3]
    dialogs[0].deleteLater()


def test_exported_protocol_content(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.open_path(gradproj_factory(duration=8.0))
    model = window.model
    project = model.project
    assert project is not None
    assert model.apply(ShiftSamples(("Мост 1.T",), 2))
    assert model.apply(ZeroOffset("bridge 2 (raw).v", 0.0, 1.0))
    panel = window.open_calibration()
    assert panel is not None
    panel.set_inputs("Мост 1.T", ["Нагрузка, кН"], (1.0, 7.0))
    result = panel.run()
    assert result is not None and panel.save()
    panel.set_inputs("Сумма мостов", ["Мост 1.T", "bridge 2 (raw).v"])
    second = panel.run()
    assert second is not None and panel.save()
    assert model.apply(ZeroOffset("Мост 1.T", 0.0, 1.0))  # the saved results are now stale

    target = tmp_path / "протокол.html"
    monkeypatch.setattr(window, "_ask_protocol_options", lambda: ProtocolOptions((0, 1), 5))
    monkeypatch.setattr(window, "_ask_protocol_path", lambda: target)
    assert window.action_export_protocol.isEnabled()
    window.action_export_protocol.trigger()
    assert window.statusBar().currentMessage() == strings.STATUS_PROTOCOL.format("протокол.html")

    page = target.read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>") and '<html lang="ru">' in page
    assert f"<h1>{strings.PROTOCOL_PAGE_TITLE.format('Полёт 12')}</h1>" in page
    for log_line in working_log(window):
        assert f"<li>{escape(log_line)}</li>" in page
    assert "<td>Сумма мостов</td>" in page and "`Мост 1.T` + `bridge 2 (raw).v`" in page
    assert escape(strings.PROTOCOL_CALIBRATION.format(number=1, target="Мост 1.T")) in page
    assert escape(strings.PROTOCOL_CALIBRATION.format(number=2, target="Сумма мостов")) in page
    assert escape(format_equation(result, 5)) in page
    assert page.count(escape(strings.CALIBRATION_STALE)) == 2
    assert escape(strings.CALIBRATION_WARNING_TEXTS["multicollinearity"]) in page
    images = re.findall(r'<img src="data:image/png;base64,([A-Za-z0-9+/=]+)" alt="([^"]*)">', page)
    assert [alt for _, alt in images] == [
        strings.CALIBRATION_RESIDUAL_PLOT,
        strings.CALIBRATION_FITTED_PLOT,
    ] * 2
    image = QImage.fromData(base64.b64decode(images[0][0]))
    assert (image.width(), image.height()) == (PNG_SIZE[0] * PNG_SCALE, PNG_SIZE[1] * PNG_SCALE)


def test_protocol_without_calibrations_or_cancelled(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.open_path(gradproj_factory())
    target = tmp_path / "протокол"
    answers: list[ProtocolOptions | None] = [None, ProtocolOptions(())]
    monkeypatch.setattr(window, "_ask_protocol_options", lambda: answers.pop(0))
    monkeypatch.setattr(window, "_ask_protocol_path", lambda: target)
    assert not window.export_protocol()
    assert not target.exists()
    assert window.export_protocol()
    page = target.read_text(encoding="utf-8")
    assert escape(strings.PROTOCOL_CALIBRATIONS_EMPTY) in page
    assert escape(strings.LOG_EMPTY) in page


def working_log(window: MainWindow) -> tuple[str, ...]:
    working = window.model.working()
    assert working is not None
    return working.log


def escape(text: str) -> str:
    return html.escape(text, quote=True)
