"""The calibration panel: inputs, fit, result display, copying, saving to the project, the saved list."""

from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from grad.core import fileformat
from grad.core.calibration import (
    CalibrationResult,
    CalibrationWarning,
    Provenance,
    fit,
    format_equation,
)
from grad.core.operations import ZeroOffset
from grad.ui import strings
from grad.ui.panels.calibration_panel import CalibrationPanel
from grad.ui.plots.axes import parse_time, time_text
from grad.ui.project_model import ProjectModel, UserMessage

if TYPE_CHECKING:
    from conftest import GradprojFactory

BRIDGE, BRIDGE_2, LOAD, SUM = "Мост 1.T", "bridge 2 (raw).v", "Нагрузка, кН", "Сумма мостов"


@pytest.fixture
def model(qtbot: QtBot, gradproj_factory: "GradprojFactory") -> ProjectModel:
    model = ProjectModel()
    assert model.open(gradproj_factory(duration=8.0))
    return model


@pytest.fixture
def messages(model: ProjectModel) -> list[UserMessage]:
    found: list[UserMessage] = []
    model.error.connect(found.append)
    return found


@pytest.fixture
def panel(qtbot: QtBot, model: ProjectModel) -> CalibrationPanel:
    widget = CalibrationPanel(model, range_source=lambda: (1.0, 7.0))
    qtbot.addWidget(widget)
    widget.resize(1200, 800)
    widget.show()
    return widget


def column(table, col: int) -> list[str]:  # noqa: ANN001 - a QTableWidget
    return [table.item(row, col).text() for row in range(table.rowCount())]


def test_inputs_list_parameters_but_time(panel: CalibrationPanel) -> None:
    targets = [panel.target_box.itemText(i) for i in range(panel.target_box.count())]
    assert targets == ["sine", "noise", LOAD, BRIDGE, BRIDGE_2, SUM]
    assert panel.target() == "sine"
    regressors = [panel.regressor_list.item(i).text() for i in range(panel.regressor_list.count())]
    assert regressors == ["noise", LOAD, BRIDGE, BRIDGE_2, SUM]
    assert panel.regressors() == ()
    assert not panel.run_button.isEnabled()
    assert panel.result() is None
    assert not panel.save_button.isEnabled() and not panel.copy_button.isEnabled()

    panel.set_inputs(BRIDGE, [LOAD, "noise"])
    assert panel.target() == BRIDGE
    assert panel.regressors() == ("noise", LOAD)  # in list order
    assert BRIDGE not in [panel.regressor_list.item(i).text() for i in range(panel.regressor_list.count())]
    assert panel.run_button.isEnabled()


def test_run_and_save_a_calibration(panel: CalibrationPanel, model: ProjectModel, tmp_path: Path) -> None:
    project = model.project
    assert project is not None
    panel.set_inputs(BRIDGE, [LOAD], (1.0, 7.0))
    statuses: list[str] = []
    panel.status_message.connect(statuses.append)

    result = panel.run()
    assert result is not None
    working = model.working()
    assert working is not None
    expected = fit(working, BRIDGE, [LOAD], (1.0, 7.0), True, provenance=Provenance.of(project))
    assert [c.value for c in result.coefficients] == [c.value for c in expected.coefficients]
    assert result.r_squared == expected.r_squared
    assert result.coefficient(LOAD).value == pytest.approx(2.0e-3, rel=1e-2)
    assert statuses[-1] == strings.CALIBRATION_DONE.format(format_equation(result, 6))

    assert panel.equation_edit.text() == format_equation(result, 6)
    assert column(panel.coefficient_table, 0) == [LOAD, strings.CALIBRATION_INTERCEPT_NAME]
    assert column(panel.coefficient_table, 1) == [f"{c.value:.6g}" for c in result.coefficients]
    assert column(panel.coefficient_table, 5) == [strings.NO_VALUE, strings.NO_VALUE]  # one regressor: no VIF
    assert column(panel.stats_table, 0)[0] == strings.CALIBRATION_R2
    assert column(panel.stats_table, 1)[0] == f"{result.r_squared:.6g}"
    assert column(panel.stats_table, 1)[-2:] == [str(result.n_used), str(result.n_dropped)]
    panel.sig_spin.setValue(3)
    assert panel.equation_edit.text() == format_equation(result, 3)
    assert column(panel.coefficient_table, 1) == [f"{c.value:.3g}" for c in result.coefficients]
    assert not panel.stale_label.isVisibleTo(panel)

    values = panel.values()
    assert values is not None
    assert len(values) == result.n_used
    np.testing.assert_allclose(values.residual, values.measured - values.fitted)
    assert max(abs(values.residual)) == pytest.approx(result.max_abs_residual)
    assert panel.plots.drawn() == (result.n_used, result.n_used)

    assert panel.save_button.isEnabled()
    assert panel.save()
    assert project.calibrations == (result,)
    assert not panel.save_button.isEnabled() and not panel.save()  # saved once
    assert panel.saved_list.count() == 1
    assert panel.saved_list.item(0).text() == strings.CALIBRATION_SAVED_ITEM.format(
        number=1, equation=format_equation(result), r2=f"{result.r_squared:.6g}"
    )
    assert statuses[-1] == strings.CALIBRATION_SAVED_STATUS

    target = tmp_path / "с градуировкой.gradproj"
    assert model.save_as(target)
    [reloaded] = fileformat.load(target).calibrations
    assert reloaded.to_dict() == result.to_dict()


def test_multiple_regressors_show_vif_and_diagnostics(panel: CalibrationPanel) -> None:
    panel.set_inputs(SUM, [BRIDGE, BRIDGE_2])  # the bridges move together with the load
    result = panel.run()
    assert result is not None
    assert CalibrationWarning.MULTICOLLINEARITY in result.warnings
    vif_items = [panel.coefficient_table.item(row, 5) for row in range(2)]
    assert all(item is not None for item in vif_items)
    vif_items = [item for item in vif_items if item is not None]
    assert [item.text() for item in vif_items] == [f"{result.vif[name]:.6g}" for name in (BRIDGE, BRIDGE_2)]
    assert all(item.toolTip() for item in vif_items)  # past the limit: highlighted with an explanation
    assert panel.warnings_label.isVisibleTo(panel)
    assert strings.CALIBRATION_WARNING_TEXTS["multicollinearity"] in panel.warnings_label.text()


def test_fit_without_intercept_says_r2_is_around_zero(panel: CalibrationPanel) -> None:
    panel.set_inputs(BRIDGE, [LOAD], None, intercept=False)
    result = panel.run()
    assert result is not None and not result.intercept
    assert column(panel.coefficient_table, 0) == [LOAD]
    assert column(panel.stats_table, 0)[0] == strings.CALIBRATION_R2_UNCENTERED


def test_range_typed_from_the_plot_and_checked(panel: CalibrationPanel, messages: list[UserMessage]) -> None:
    panel.set_inputs(BRIDGE, [LOAD])
    assert panel.t_range() is None
    assert not panel.from_edit.isEnabled()
    panel.whole_check.setChecked(False)
    assert panel.from_edit.isEnabled()
    assert panel.t_range() == (0.0, 8.0 - 1 / 16)  # the record, until the user types

    panel.from_edit.setText("2,5")
    panel.from_edit.textEdited.emit("2,5")
    assert panel.t_range() == (2.5, 8.0 - 1 / 16)
    panel.to_edit.setText("abc")
    panel.to_edit.textEdited.emit("abc")
    with pytest.raises(ValueError, match="abc"):
        panel.t_range()
    assert panel.run() is None
    assert panel.input_error.isVisibleTo(panel)
    assert messages == []

    assert panel.take_plot_range()
    assert panel.t_range() == (1.0, 7.0)
    assert not panel.input_error.isVisibleTo(panel)

    panel.set_range((5.0, 2.0))  # core refuses an empty range, with a message
    assert panel.run() is None
    assert messages[-1].title == strings.ERROR_FIT

    no_source = CalibrationPanel(panel.model)
    statuses: list[str] = []
    no_source.status_message.connect(statuses.append)
    assert not no_source.from_plot_button.isEnabled()
    assert not no_source.take_plot_range()
    assert statuses == [strings.CALIBRATION_NO_PLOT_RANGE]
    no_source.detach()
    no_source.deleteLater()


def test_need_target_and_regressors(panel: CalibrationPanel) -> None:
    assert panel.run() is None
    assert panel.input_error.text() == strings.CALIBRATION_NEED_INPUTS


def test_result_becomes_stale_when_the_data_changes(panel: CalibrationPanel, model: ProjectModel) -> None:
    panel.set_inputs(BRIDGE, [LOAD])
    result = panel.run()
    assert result is not None and panel.save()
    assert model.apply(ZeroOffset(BRIDGE, 0.0, 1.0))
    assert panel.result() is result
    assert panel.stale_label.isVisibleTo(panel)
    assert panel.stale_label.text() == strings.CALIBRATION_STALE
    assert panel.saved_list.item(0).text().endswith(strings.CALIBRATION_SAVED_STALE)
    model.undo()
    assert not panel.stale_label.isVisibleTo(panel)


def test_saved_calibrations_are_shown_and_removed(
    panel: CalibrationPanel, model: ProjectModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = model.project
    assert project is not None
    panel.set_inputs(BRIDGE, [LOAD], (1.0, 7.0))
    first = panel.run()
    assert first is not None and panel.save()
    panel.set_inputs(BRIDGE_2, [LOAD], None, intercept=False)
    second = panel.run()
    assert second is not None and panel.save()
    assert panel.saved_list.count() == 2

    panel.saved_list.setCurrentRow(0)
    panel._on_saved_activated(panel.saved_list.item(0))
    assert panel.result() is first
    assert (panel.target(), panel.regressors(), panel.t_range()) == (BRIDGE, (LOAD,), (1.0, 7.0))
    assert panel.intercept_check.isChecked()
    assert not panel.save_button.isEnabled()

    answers = [False, True]
    monkeypatch.setattr(panel, "_confirm_remove", lambda equation: answers.pop(0))
    assert not panel.remove_selected()
    assert panel.remove_selected()
    assert project.calibrations == (second,)
    assert panel.saved_list.count() == 1
    assert panel.result() is first and panel.save_button.isEnabled()  # shown, no longer saved


def test_copy_equation_and_tables(panel: CalibrationPanel) -> None:
    assert not panel.copy_equation() and not panel.copy_tables()
    panel.set_inputs(BRIDGE, [LOAD])
    result = panel.run()
    assert result is not None
    clipboard = QApplication.clipboard()

    assert panel.copy_equation()
    assert clipboard.text() == format_equation(result, 6)

    assert panel.copy_tables(",")
    text = clipboard.mimeData().text()
    lines = text.splitlines()
    assert lines[0] == "\t".join(strings.CALIBRATION_COEFFICIENT_COLUMNS)
    slope = result.coefficient(LOAD)
    assert lines[1].split("\t") == [
        LOAD,
        *(repr(v).replace(".", ",") for v in (slope.value, slope.std_error, *slope.ci95)),
        "",
    ]
    assert lines[3] == "\t" * 5  # a blank row between the coefficients and the statistics
    assert lines[4].split("\t")[:2] == [strings.CALIBRATION_R2, repr(result.r_squared).replace(".", ",")]
    assert lines[-1].split("\t")[:2] == [strings.CALIBRATION_N_DROPPED, str(result.n_dropped)]
    assert "<table>" in clipboard.mimeData().html()


def test_panel_follows_the_project(panel: CalibrationPanel, model: ProjectModel) -> None:
    panel.set_inputs(BRIDGE, [LOAD])
    assert panel.run() is not None
    model.close()
    assert panel.result() is None
    assert panel.target_box.count() == 0 and panel.regressor_list.count() == 0
    assert panel.run() is None


def test_clock_time_ranges(qtbot: QtBot, tmp_path: Path) -> None:
    from grad.core.loaders.csv import CsvOptions, TimeFormat, load_csv

    rows = "\n".join(f"10:00:{i // 4:02d}.{(i % 4) * 25:02d};{i};{2 * i + 1}" for i in range(40))
    path = tmp_path / "часы.csv"
    path.write_text("Время;x;y\n" + rows + "\n", encoding="utf-8")
    model = ProjectModel()
    model.set_project(load_csv(path, CsvOptions(time_column="Время", time_format=TimeFormat.HMS)))
    panel = CalibrationPanel(model)
    qtbot.addWidget(panel)
    panel.set_range((36000.5, 36005.0))
    assert panel.from_edit.text() == "10:00:00.5"
    panel.to_edit.setText("10:00:07.25")
    panel.to_edit.textEdited.emit("10:00:07.25")
    assert panel.t_range() == (36000.5, 36007.25)
    panel.set_inputs("y", ["x"], panel.t_range())
    result = panel.run()
    assert isinstance(result, CalibrationResult)
    assert result.coefficient("x").value == pytest.approx(2.0)
    assert result.n_used == 27


def test_parse_and_show_times() -> None:
    assert parse_time("12.5") == 12.5 and parse_time(" 12,5 ") == 12.5
    assert parse_time("10:00:01.5") == 36001.5
    assert parse_time("1:02:03") == 3723.0
    assert parse_time("") is None and parse_time("x") is None and parse_time("10:61:00") is None
    assert parse_time("inf") is None and parse_time("nan") is None
    assert time_text(36001.5, True) == "10:00:01.5"
    assert time_text(36001.5, False) == "36001.5"
    assert time_text(90000.0, True) == "90000"  # past the first day: seconds, which read back exactly
    assert time_text(-1.0, True) == "-1"
