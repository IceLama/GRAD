from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from grad.core.calibration import CalibrationResult, Provenance, fit
from grad.core.operations import Crop
from grad.core.project import Project, ProjectMeta
from grad.ui import strings
from grad.ui.plots import common
from grad.ui.plots.xy_plot import POINT_SIZE, XYPlot, single_regressor_fit
from grad.ui.project_model import ProjectModel, UserMessage

LOAD, BRIDGE, OTHER = "Нагрузка, кН", "Мост 1.T", "b c.d"
BROKEN = "Сломанная формула"


def make_project(n: int = 500, *, clock: bool = False, t0: float = 0.0) -> Project:
    rng = np.random.default_rng(3)
    time = t0 + np.arange(n) / 100.0
    load = np.linspace(0.0, 10.0, n)
    bridge = 0.002 * load + 0.05 + rng.normal(scale=1e-4, size=n)
    bridge[40:45] = np.nan
    other = 0.5 * load - 1.0 + rng.normal(scale=0.01, size=n)
    data = pd.DataFrame({"Время": time, LOAD: load, BRIDGE: bridge, OTHER: other})
    project = Project(
        data, ProjectMeta(time_column="Время", sample_rate_hz=100.0, clock_time=clock), dirty=False
    )
    project.update_parameter(LOAD, unit="кН")
    project.update_parameter(BRIDGE, unit="мВ")
    project.add_formula(BROKEN, "`нет такого` * 2")
    return project


def open_xy(qtbot: QtBot, model: ProjectModel, x: str | None = None, y: str | None = None) -> XYPlot:
    widget = XYPlot(model, x, y)
    qtbot.addWidget(widget)
    widget.resize(900, 600)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


@pytest.fixture
def model(qtbot: QtBot) -> ProjectModel:
    model = ProjectModel()
    model.set_project(make_project())
    return model


@pytest.fixture
def plot(qtbot: QtBot, model: ProjectModel) -> XYPlot:
    return open_xy(qtbot, model, LOAD, BRIDGE)


def calibrate(
    model: ProjectModel, target: str, regressors: list[str], **options: object
) -> CalibrationResult:
    project, working = model.project, model.working()
    assert project is not None and working is not None
    result = fit(working, target, regressors, provenance=Provenance.of(project), **options)  # type: ignore[arg-type]
    project.add_calibration(result)
    return result


def test_defaults_to_the_first_two_parameters(qtbot: QtBot, model: ProjectModel) -> None:
    widget = open_xy(qtbot, model)
    assert (widget.x_name, widget.y_name) == (LOAD, BRIDGE)
    assert [widget.x_box.itemText(i) for i in range(widget.x_box.count())] == [LOAD, BRIDGE, OTHER, BROKEN]
    assert widget.plot.getAxis("bottom").labelText == f"{LOAD}, кН"
    assert widget.plot.getAxis("left").labelText == f"{BRIDGE}, мВ"


def test_points_skip_rows_without_both_values(plot: XYPlot, model: ProjectModel) -> None:
    working = model.working()
    assert working is not None
    x, y = plot.data()
    assert x.size == 495
    keep = ~np.isnan(working.df[BRIDGE].to_numpy())
    np.testing.assert_array_equal(x, working.df[LOAD].to_numpy()[keep])
    np.testing.assert_array_equal(y, working.df[BRIDGE].to_numpy()[keep])
    assert plot.drawn() == 495
    assert plot.status_text() == strings.XY_POINTS.format(495)
    assert plot.reason is None


def test_choosing_parameters_and_view(plot: XYPlot) -> None:
    plot.y_box.setCurrentIndex(plot.y_box.findText(OTHER))
    assert plot.y_name == OTHER
    assert plot.data()[0].size == 500
    (x0, x1), (y0, y1) = plot.view.viewRange()
    assert x0 <= 0.0 and x1 >= 10.0
    assert y0 <= -1.0 and y1 >= 4.0
    plot.set_parameters("нет такого", LOAD)
    assert (plot.x_name, plot.y_name) == (LOAD, LOAD)


def test_time_range_limits_the_points(plot: XYPlot) -> None:
    plot.set_range((1.0, 2.0))
    assert plot.t_range == (1.0, 2.0)
    assert not plot.whole_box.isChecked() and plot.from_box.isEnabled()
    assert plot.data()[0].size == 100
    plot.to_box.setValue(1.5)
    assert plot.t_range == (1.0, 1.5)
    assert plot.data()[0].size == 50
    plot.whole_box.setChecked(True)
    assert plot.t_range is None
    assert plot.data()[0].size == 495


def test_bad_or_empty_range_says_why(plot: XYPlot) -> None:
    plot.set_range((2.0, 1.0))
    assert plot.data()[0].size == 0
    assert plot.reason is not None and "before its end" in plot.reason
    assert plot.status_text() == strings.XY_NO_DATA.format(plot.reason)
    plot.set_range((0.40, 0.45))  # only the NaN rows of the bridge
    assert plot.reason == strings.XY_REASON_NO_POINTS
    assert plot.drawn() == 0


def test_formula_error_and_closed_project(plot: XYPlot, model: ProjectModel) -> None:
    plot.set_parameters(LOAD, BROKEN)
    assert plot.reason is not None and plot.reason.startswith(f"{BROKEN}: ")
    model.close()
    assert plot.x_box.count() == 0
    assert plot.reason == strings.PLOT_REASON_NO_WORKING_DATA
    assert plot.drawn() == 0


def test_fit_line_matches_the_calibration_coefficients(plot: XYPlot, model: ProjectModel) -> None:
    assert plot.fit_items() == [(strings.XY_FIT_NONE, True)]
    assert not plot.fit_box.isEnabled()
    result = calibrate(model, BRIDGE, [LOAD])
    calibrate(model, OTHER, [LOAD])  # another target: not offered here
    items = plot.fit_items()
    assert len(items) == 2 and items[1][1]
    assert "R² = " in items[1][0]

    assert plot.set_fit(result)
    assert plot.fit is result
    line = plot.line_data()
    assert line is not None
    xs, ys = line
    np.testing.assert_array_equal(xs, [0.0, 10.0])
    slope = result.coefficient(LOAD).value
    intercept = result.intercept_coefficient
    assert intercept is not None
    np.testing.assert_array_equal(ys, slope * xs + intercept.value)
    assert slope == pytest.approx(0.002, rel=1e-3)
    assert plot.legend.items  # the line is named in the legend

    plot.set_fit(None)
    assert plot.fit is None and plot.line_data() is None


def test_fit_without_intercept(plot: XYPlot, model: ProjectModel) -> None:
    result = calibrate(model, BRIDGE, [LOAD], intercept=False)
    assert single_regressor_fit(result) == (result.coefficient(LOAD).value, 0.0)
    assert plot.set_fit(result)
    line = plot.line_data()
    assert line is not None
    np.testing.assert_array_equal(line[1], result.coefficient(LOAD).value * line[0])


def test_multi_regressor_calibration_is_listed_but_disabled(plot: XYPlot, model: ProjectModel) -> None:
    result = calibrate(model, BRIDGE, [LOAD, OTHER])
    assert single_regressor_fit(result) is None
    assert [enabled for _, enabled in plot.fit_items()] == [True, False]
    assert plot.fit_box.itemData(1, 3) == strings.XY_FIT_MULTI_TOOLTIP  # Qt.ToolTipRole
    assert not plot.set_fit(result)
    assert plot.fit is None


def test_removed_calibration_takes_its_line_away(plot: XYPlot, model: ProjectModel) -> None:
    result = calibrate(model, BRIDGE, [LOAD])
    plot.set_fit(result)
    project = model.project
    assert project is not None
    project.remove_calibration(0)
    assert plot.fit is None and plot.line_data() is None
    assert plot.fit_items() == [(strings.XY_FIT_NONE, True)]


def test_changing_y_drops_a_line_that_no_longer_fits(plot: XYPlot, model: ProjectModel) -> None:
    plot.set_fit(calibrate(model, BRIDGE, [LOAD]))
    plot.set_parameters(LOAD, OTHER)
    assert plot.fit is None and plot.line_data() is None


def test_redraws_on_data_changed(plot: XYPlot, model: ProjectModel) -> None:
    assert model.apply(Crop(1.0, 2.0))
    x, _ = plot.data()
    assert x.size == 100
    assert plot.drawn() == 100
    (x0, x1), _ = plot.view.viewRange()
    assert x0 >= 1.5 and x1 <= 4.5  # the view follows the data until the user zooms
    model.undo()
    assert plot.data()[0].size == 495


def test_user_zoom_is_kept_until_show_all(plot: XYPlot, model: ProjectModel) -> None:
    plot.view.setRange(xRange=(2.0, 3.0), yRange=(0.0, 1.0), padding=0)
    plot.view.sigRangeChangedManually.emit([True, True])
    model.apply(Crop(0.0, 4.0))
    assert plot.view.viewRange()[0] == pytest.approx([2.0, 3.0])
    assert plot.status_text() == strings.XY_IN_VIEW.format(total=plot.data()[0].size, in_view=plot.drawn())
    plot.action_show_all.trigger()
    assert plot.view.viewRange()[0][0] <= 0.0
    plot.view.setRange(xRange=(2.0, 3.0), padding=0)
    plot.view.autoRange()  # pyqtgraph's own auto-range shows all the data, not just the drawn points
    assert plot.view.viewRange()[0][0] <= 0.0
    plot.view.enableAutoRange()
    assert plot.view.autoRangeEnabled() == [False, False]


def test_many_points_are_thinned_and_the_plot_says_so(qtbot: QtBot) -> None:
    n = 300_000
    model = ProjectModel()
    project = make_project(n)
    model.set_project(project)
    widget = open_xy(qtbot, model, LOAD, OTHER)
    x, _ = widget.data()
    assert x.size == n
    assert 0 < widget.drawn() < n
    assert widget.status_text() == strings.XY_THINNED.format(
        total=n, in_view=n, shown=widget.drawn(), cell=POINT_SIZE
    )
    widget.view.setRange(xRange=(5.0, 5.01), padding=0)
    assert 0 < widget.drawn() < 20_000
    assert widget.status_text() == strings.XY_IN_VIEW.format(total=n, in_view=widget.drawn())


def test_clock_time_range_is_shown_as_time_of_day(qtbot: QtBot) -> None:
    model = ProjectModel()
    model.set_project(make_project(clock=True, t0=12 * 3600.0))
    widget = open_xy(qtbot, model)
    assert widget.from_box.value() == pytest.approx(12 * 3600.0)
    widget.set_range((12 * 3600.0 + 1.0, 12 * 3600.0 + 2.0))
    assert "12:00:01" in widget.range_label.text()
    assert widget.data()[0].size == 100


def test_export(plot: XYPlot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    status: list[str] = []
    failures: list[UserMessage] = []
    plot.status_message.connect(status.append)
    plot.message.connect(failures.append)
    png, svg = tmp_path / "xy.png", tmp_path / "xy.svg"
    assert plot.export_image(png)
    assert plot.export_image(svg)
    assert png.read_bytes().startswith(b"\x89PNG")
    assert "<svg" in svg.read_text(encoding="utf-8")
    assert status == [
        strings.STATUS_IMAGE_SAVED.format(png.name),
        strings.STATUS_IMAGE_SAVED.format(svg.name),
    ]
    assert not plot.export_image(tmp_path / "нет папки" / "x.svg")
    assert [m.title for m in failures] == [strings.IMAGE_ERROR_TITLE.format("x.svg")]
    monkeypatch.setattr(common.QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "вид"), ""))
    plot.action_export_png.trigger()
    assert (tmp_path / "вид.png").is_file()
