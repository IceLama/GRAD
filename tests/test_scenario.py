"""The whole phase 8 workflow in the window: import -> shift analog channels -> zero offset -> formulas ->
calibration -> protocol, then save and reopen."""

import html
import re
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from pytestqt.qtbot import QtBot

from grad.core import fileformat
from grad.core.calibration import Provenance, fit, format_equation
from grad.core.operations import Statistic
from grad.core.project import Project
from grad.ui import strings
from grad.ui.dialogs.export_dialog import ProtocolOptions
from grad.ui.dialogs.import_wizard import ImportWizard, LoaderKind
from grad.ui.dialogs.shift_dialog import ShiftDialog
from grad.ui.main_window import MainWindow, SaveChoice
from grad.ui.plots.time_plot import TimePlot
from grad.ui.settings import open_settings

FS = 16.0
LAG = 2
"""Samples the analog channels lag behind the ARINC load."""
GAINS = {"Мост 1.T": 2.0e-3, "Мост 2": -1.5e-3}
OFFSETS = {"Мост 1.T": 0.35, "Мост 2": -0.2}
TIME, LOAD = "Время, с", "Нагрузка, кН"


def write_recording(path: Path) -> None:
    """A comma-decimal CSV: time, the load from ARINC, and two analog bridges that lag `LAG` samples."""
    n = int(20 * FS)
    time = np.arange(n) / FS
    levels = (0.0, 250.0, 500.0, 750.0, 500.0, 0.0)
    load = np.concatenate(
        [np.full(len(part), level) for level, part in zip(levels, np.array_split(time, 6), strict=True)]
    )
    lagged = np.concatenate([np.full(LAG, load[0]), load[:-LAG]])
    rng = np.random.default_rng(7)
    columns = {TIME: time, LOAD: load}
    for name, gain in GAINS.items():
        columns[name] = gain * lagged + OFFSETS[name] + rng.normal(0.0, 1e-4, n)
    lines = [";".join(columns)]
    for row in range(n):
        lines.append(";".join(repr(float(columns[name][row])).replace(".", ",") for name in columns))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def settings(tmp_path: Path) -> QSettings:
    return open_settings(tmp_path / "settings")


@pytest.fixture
def window(qtbot: QtBot, settings: QSettings, tmp_path: Path) -> Iterator[MainWindow]:
    widget = MainWindow(settings, log_dir=tmp_path / "logs")
    widget._ask_save_changes = lambda: SaveChoice.DISCARD  # type: ignore[method-assign]
    widget.resize(1400, 900)
    widget.show()
    qtbot.waitExposed(widget)
    yield widget
    widget.model.close()
    widget.close()
    widget.deleteLater()


def test_import_shift_zero_formulas_calibration_protocol(
    window: MainWindow, settings: QSettings, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "Полёт 21.csv"
    write_recording(source)
    model = window.model

    # 1. Import with the wizard: comma decimals, the time column found by name, units typed in the preview.
    def run_wizard() -> Project | None:
        wizard = ImportWizard(settings, parent=window)
        qtbot.addWidget(wizard)
        wizard.show()
        wizard.set_kind(LoaderKind.CSV)
        wizard.set_paths([source])
        wizard.next()
        assert wizard.form().value("time_column") == TIME
        assert wizard.form().value("sample_rate_hz") == FS
        for name in GAINS:
            wizard.preview_model.set_unit(name, "мВ")
        wizard.preview_model.set_unit(LOAD, "кН")
        assert wizard.validateCurrentPage()
        return wizard.project

    monkeypatch.setattr(window, "_run_import_wizard", run_wizard)
    window.action_new_from_files.trigger()
    project = model.project
    assert project is not None
    assert project.meta.time_column == TIME and project.meta.sample_rate_hz == FS
    assert project.parameters["Мост 1.T"].unit == "мВ"
    assert window.windowTitle() == "Полёт 21 (новый проект)[*] — GRAD"

    # 2. Shift the analog channels LAG samples earlier, so they line up with the load.
    unshifted = fit(model.working(), "Мост 1.T", [LOAD], None, True, provenance=Provenance.of(project))  # type: ignore[arg-type]

    def ask_shift(names: list[str]) -> int:
        dialog = ShiftDialog(names, project.n_rows, project.meta.sample_rate_hz)
        qtbot.addWidget(dialog)
        dialog.set_samples(LAG)
        assert dialog.seconds.text() == strings.SHIFT_SECONDS.format("0.125")
        return dialog.samples()

    monkeypatch.setattr(window, "_ask_shift", ask_shift)
    window.parameter_panel.select_names([*GAINS, TIME])  # time is skipped
    assert window.shift_selected()
    assert window.statusBar().currentMessage() == strings.SHIFT_SKIPPED.format(TIME)

    # 3. Zero the bridges on the unloaded plateau, from the time plot's range panel.
    [plot] = window.plots()
    assert isinstance(plot, TimePlot)
    plot.add_parameters([*GAINS, LOAD])
    plot.set_range(0.0, 3.0)
    plot.range_panel.set_checked(LOAD, False)
    assert plot.zero_offset(Statistic.MEAN)
    assert len(project.journal) == 3  # one shift, two offsets

    # 4. Formulas: the load in newtons, defined before the formula it depends on.
    panel = window.formulas_panel
    panel.new_formula()
    panel.name_edit.setText("Мосты/Н")
    panel.editor.setPlainText("(`Мост 1.T` - `Мост 2`) / `Нагрузка, Н`")
    panel.validate()
    assert panel.message_text() == strings.FORMULA_CHECK_UNKNOWN.format("Нагрузка, Н")
    assert panel.apply()
    panel.new_formula()
    panel.name_edit.setText("Нагрузка, Н")
    panel.unit_edit.setText("Н")
    panel.editor.setPlainText(f"`{LOAD}` * 1000")
    assert panel.apply()
    assert panel.status("Мосты/Н") == strings.FORMULA_STATUS_OK

    # 5. Calibration over a range sent from the time plot.
    plot.set_range(1.0, 19.0)
    plot.range_panel.calibration_button.click()
    calibration = window.calibration_panel()
    assert calibration is not None and window.plot_tabs.currentWidget() is calibration
    assert calibration.t_range() == (1.0, 19.0)
    calibration.set_inputs("Мост 1.T", ["Нагрузка, Н"], calibration.t_range())
    calibration.run_button.click()
    result = calibration.result()
    assert result is not None
    assert result.coefficient("Нагрузка, Н").value == pytest.approx(GAINS["Мост 1.T"] / 1000, rel=1e-3)
    intercept = result.intercept_coefficient
    assert intercept is not None and abs(intercept.value) < 1e-3  # the offset was zeroed
    assert result.max_abs_residual < 1e-3 < unshifted.max_abs_residual  # the shift lined the samples up
    assert calibration.save()

    # 6. The protocol: project, processing log, formulas, the calibration with its plots.
    target = tmp_path / "Протокол 21.html"
    monkeypatch.setattr(window, "_ask_protocol_options", lambda: ProtocolOptions((0,), 6))
    monkeypatch.setattr(window, "_ask_protocol_path", lambda: target)
    assert window.export_protocol()
    page = target.read_text(encoding="utf-8")
    working = model.working()
    assert working is not None and len(working.log) == 3
    for line in working.log:
        assert f"<li>{html.escape(line)}</li>" in page
    assert html.escape("(`Мост 1.T` - `Мост 2`) / `Нагрузка, Н`") in page
    assert html.escape(format_equation(result, 6)) in page
    assert html.escape(strings.CALIBRATION_STALE) not in page
    assert len(re.findall(r'<img src="data:image/png;base64,', page)) == 2

    # 7. Save, reopen: the calibration, formulas and journal come back, and the result is still current.
    saved = tmp_path / "Полёт 21.gradproj"
    monkeypatch.setattr(window, "_ask_save_project_path", lambda: saved)
    assert window.save()
    reopened = fileformat.load(saved)
    assert [c.to_dict() for c in reopened.calibrations] == [result.to_dict()]
    assert list(reopened.formulas) == ["Мосты/Н", "Нагрузка, Н"]
    assert len(reopened.journal) == 3
    assert window.open_path(saved)
    restored = window.open_calibration()
    assert restored is not None
    assert restored.saved_list.count() == 1
    assert not restored.saved_list.item(0).text().endswith(strings.CALIBRATION_SAVED_STALE)
