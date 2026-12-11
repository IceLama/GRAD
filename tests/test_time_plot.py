from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyqtgraph as pg
import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from pytestqt.qtbot import QtBot

from grad.core.analysis import range_stats
from grad.core.operations import CutMode, CutRange, Statistic, ZeroOffset
from grad.core.project import Project, ProjectMeta
from grad.ui import strings
from grad.ui.panels.parameter_list import parameters_mime
from grad.ui.plots.axes import TimeAxisItem, format_value
from grad.ui.plots.time_plot import PlotMode, TimePlot, TimeViewBox, nearest_index
from grad.ui.project_model import ProjectModel, UserMessage

BRIDGE, COSINE, LOAD = "Мост 1.T", "b c.d", "Нагрузка, кН"
SUM = "Сумма мостов"


def make_project(n: int = 400, fs: float = 100.0, *, t0: float = 0.0, clock: bool = False) -> Project:
    time = t0 + np.arange(n) / fs
    bridge = np.sin(time)
    bridge[100:110] = np.nan
    data = pd.DataFrame(
        {"Время": time, BRIDGE: bridge, COSINE: np.cos(time), LOAD: np.linspace(0.0, 10.0, n)}
    )
    project = Project(
        data, ProjectMeta(time_column="Время", sample_rate_hz=fs, clock_time=clock), dirty=False
    )
    project.update_parameter(LOAD, unit="кН")
    project.update_parameter(BRIDGE, unit="мВ")
    project.add_formula(SUM, f"`{BRIDGE}` + `{COSINE}`")
    return project


@pytest.fixture
def model(qtbot: QtBot) -> ProjectModel:
    model = ProjectModel()
    model.set_project(make_project())
    return model


@pytest.fixture
def plot(qtbot: QtBot, model: ProjectModel) -> Iterator[TimePlot]:
    widget = TimePlot(model)
    qtbot.addWidget(widget)
    widget.resize(1000, 600)
    widget.show()
    qtbot.waitExposed(widget)
    yield widget


def messages(model: ProjectModel) -> list[UserMessage]:
    received: list[UserMessage] = []
    model.error.connect(received.append)
    return received


# --- traces ---------------------------------------------------------------------------------------------


def test_add_and_remove_traces_in_stacked_mode(plot: TimePlot) -> None:
    assert plot.traces == ()
    assert plot.plots == ()

    assert plot.add_parameters([BRIDGE, LOAD, "нет такого", BRIDGE]) == [BRIDGE, LOAD]
    assert plot.add_parameters([BRIDGE]) == []
    assert plot.traces == (BRIDGE, LOAD)
    assert len(plot.plots) == 2
    assert plot.plots[0].getAxis("left").labelText == f"{BRIDGE}, мВ"
    assert plot.plots[1].getAxis("left").labelText == f"{LOAD}, кН"
    assert not plot.plots[0].getAxis("bottom").isVisible()
    assert plot.plots[1].getAxis("bottom").isVisible()
    assert plot.x_range() == pytest.approx((0.0, 3.99))
    curve = plot.curve(BRIDGE)
    assert curve is not None and curve.xData is not None

    plot.remove_parameter(BRIDGE)
    assert plot.traces == (LOAD,)
    assert len(plot.plots) == 1
    plot.clear()
    assert plot.traces == () and plot.plots == ()


def test_stacked_rows_share_the_time_axis(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, COSINE, LOAD])
    plot.view(2).setXRange(1.0, 2.0, padding=0)
    for row in range(3):
        assert plot.view(row).viewRange()[0] == pytest.approx([1.0, 2.0])


def test_overlay_mode_has_one_axis_and_a_legend(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, COSINE])
    plot.view(0).setXRange(1.0, 2.0, padding=0)

    plot.set_mode(PlotMode.OVERLAY)
    assert plot.mode is PlotMode.OVERLAY and plot.action_overlay.isChecked()
    assert len(plot.plots) == 1
    legend = plot.plots[0].legend
    assert legend is not None
    assert [label.text for _, label in legend.items] == [f"{BRIDGE}, мВ", COSINE]
    assert plot.plots[0].getAxis("left").labelText == ""  # the units differ
    assert plot.x_range() == pytest.approx((1.0, 2.0))  # the view is kept

    plot.remove_parameter(BRIDGE)
    plot.add_parameters([LOAD])
    plot.remove_parameter(COSINE)
    assert plot.plots[0].getAxis("left").labelText == "кН"  # one unit: it labels the axis

    plot.set_mode(PlotMode.STACKED)
    assert plot.traces == (LOAD,) and len(plot.plots) == 1


def test_dropping_parameters_adds_them(plot: TimePlot) -> None:
    canvas = plot.canvas
    mime = parameters_mime([COSINE, SUM])
    position = QPointF(50, 50)
    enter = QDragEnterEvent(
        position, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    canvas.dragEnterEvent(enter)
    assert enter.isAccepted()

    drop = QDropEvent(
        position, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    canvas.dropEvent(drop)
    assert plot.traces == (COSINE, SUM)

    text = QMimeData()
    text.setText(BRIDGE)
    refused = QDragEnterEvent(
        position, Qt.DropAction.CopyAction, text, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    canvas.dragEnterEvent(refused)
    assert not refused.isAccepted()


def test_long_records_are_drawn_decimated(qtbot: QtBot) -> None:
    model = ProjectModel()
    model.set_project(make_project(n=200_000))
    plot = TimePlot(model)
    qtbot.addWidget(plot)
    plot.resize(900, 500)
    plot.show()
    qtbot.waitExposed(plot)
    plot.add_parameters([BRIDGE])
    curve = plot.curve(BRIDGE)
    assert curve is not None and curve.xData is not None
    assert len(curve.xData) < 10_000
    assert curve.yData is not None
    shown = curve.yData[np.isfinite(curve.yData)]
    expected = np.sin(plot.time[np.isfinite(np.sin(plot.time))])
    expected = expected[(plot.time < 1.0) | (plot.time >= 1.1)]  # the bridge is NaN in [1, 1.1)
    assert shown.max() == expected.max() and shown.min() == expected.min()  # every peak is drawn
    plot.view(0).setXRange(10.0, 11.0, padding=0)
    assert curve.xData is not None and len(curve.xData) == 103  # zoomed in: the samples themselves


# --- redrawing ------------------------------------------------------------------------------------------


def test_redraws_by_itself_when_a_formula_is_fixed(plot: TimePlot, model: ProjectModel) -> None:
    project = model.project
    assert project is not None
    project.add_formula("Плохая", "нет + 1")
    plot.add_parameters(["Плохая"])
    assert plot.missing_reason("Плохая") is not None
    assert "нет" in (plot.missing_reason("Плохая") or "")
    assert plot.plots[0].titleLabel.text.startswith("Плохая")

    project.update_formula("Плохая", f"`{LOAD}` * 2")  # no call to the plot: data_changed redraws it
    assert plot.missing_reason("Плохая") is None
    curve = plot.curve("Плохая")
    assert curve is not None and curve.yData is not None
    assert np.nanmax(curve.yData) == pytest.approx(20.0)


def test_another_project_clears_the_plot(plot: TimePlot, model: ProjectModel) -> None:
    plot.add_parameters([BRIDGE])
    plot.set_range(1.0, 2.0)
    model.set_project(make_project(n=50, clock=True))
    assert plot.traces == ()
    assert plot.selected_range is None
    assert plot.clock
    model.close()
    assert plot.traces == () and plot.time.size == 0
    assert plot.add_parameters([BRIDGE]) == []


# --- crosshair ------------------------------------------------------------------------------------------


def test_nearest_index() -> None:
    time = np.array([0.0, 1.0, 2.0, 4.0])
    assert nearest_index(time, -10.0, True) == 0
    assert nearest_index(time, 0.0, True) == 0
    assert nearest_index(time, 0.5, True) == 0  # a tie goes to the earlier sample
    assert nearest_index(time, 0.6, True) == 1
    assert nearest_index(time, 3.1, True) == 3
    assert nearest_index(time, 4.0, True) == 3
    assert nearest_index(time, 99.0, True) == 3
    assert nearest_index(time, float("nan"), True) is None
    assert nearest_index(np.empty(0), 1.0, True) is None
    unsorted = np.array([3.0, 0.0, np.nan, 1.0])
    assert nearest_index(unsorted, 0.9, False) == 3
    assert nearest_index(np.array([np.nan, np.nan]), 0.0, False) is None


def test_crosshair_at_both_ends_and_beyond(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, LOAD, SUM])
    time = plot.time
    for t, index in [(time[0], 0), (time[-1], len(time) - 1), (-100.0, 0), (1e9, len(time) - 1)]:
        assert plot.move_crosshair(t) == index
        values = plot.crosshair_values()
        assert values[strings.VALUES_TIME] == f"{time[index]:.10g}"
        assert values[LOAD] == format_value(float(np.linspace(0.0, 10.0, 400)[index]))
    assert plot.move_crosshair(1.05) == 105
    assert plot.crosshair_values()[BRIDGE] == strings.NO_VALUE  # NaN there
    assert plot.move_crosshair(float("nan")) is None
    assert plot.crosshair_values()[strings.VALUES_TIME] == strings.NO_VALUE


def test_crosshair_on_empty_data(qtbot: QtBot) -> None:
    model = ProjectModel()
    model.set_project(make_project(n=0))
    plot = TimePlot(model)
    qtbot.addWidget(plot)
    plot.add_parameters([BRIDGE])
    assert plot.move_crosshair(0.0) is None
    assert plot.crosshair_values()[BRIDGE] == strings.NO_VALUE
    plot.set_range(0.0, 1.0)
    assert plot.stats_rows()[0].stats is None


def test_mouse_moves_the_crosshair(plot: TimePlot, qtbot: QtBot) -> None:
    plot.add_parameters([BRIDGE, COSINE])
    view = plot.view(1)
    scene_point = view.mapViewToScene(QPointF(2.0, 0.0))
    plot._on_mouse_moved((scene_point,))
    assert plot.crosshair_values()[strings.VALUES_TIME] == "2"
    assert all(line.isVisible() and line.value() == pytest.approx(2.0) for line in plot._lines)


# --- range ----------------------------------------------------------------------------------------------


def test_range_stats_match_core(plot: TimePlot, model: ProjectModel) -> None:
    plot.add_parameters([BRIDGE, LOAD, SUM])
    plot.set_range(0.55, 2.505)
    working = model.working()
    assert working is not None
    rows = plot.stats_rows()
    assert [row.name for row in rows] == [BRIDGE, LOAD, SUM]
    for row in rows:
        assert row.stats == range_stats(working.df[row.name], working.time, (0.55, 2.505))
    assert rows[0].stats is not None and rows[0].stats.n_nan == 10
    panel = plot.range_panel
    assert panel.isVisibleTo(plot)
    assert panel.cell_text(LOAD, 3) == format_value(
        range_stats(working.df[LOAD], working.time, (0.55, 2.505)).mean
    )

    plot.set_range(1.0, 1.1)  # only NaN in the bridge there
    rows = plot.stats_rows()
    assert rows[0].stats is None and "empty (NaN)" in (rows[0].error or "")
    assert panel.cell_text(BRIDGE, 1).startswith(strings.RANGE_NO_STATS.format(""))


def test_range_stats_match_core_on_non_uniform_time(qtbot: QtBot) -> None:
    rng = np.random.default_rng(3)
    time = np.cumsum(rng.uniform(0.001, 0.2, 500))
    data = pd.DataFrame({"t": time, "x": rng.standard_normal(500)})
    model = ProjectModel()
    model.set_project(Project(data, ProjectMeta(time_column="t")))
    plot = TimePlot(model)
    qtbot.addWidget(plot)
    plot.add_parameters(["x"])
    plot.set_range(time[37], time[311])
    assert plot.stats_rows()[0].stats == range_stats(data["x"], time, (time[37], time[311]))


def test_right_drag_selects_a_range(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, COSINE])
    view = plot.view(0)
    assert isinstance(view, TimeViewBox)
    start, end = view.mapViewToScene(QPointF(3.0, 0.0)), view.mapViewToScene(QPointF(1.0, 0.0))
    accepted: list[bool] = []
    event = SimpleNamespace(
        button=lambda: Qt.MouseButton.RightButton,
        buttonDownScenePos=lambda: start,
        scenePos=lambda: end,
        isFinish=lambda: True,
        accept=lambda: accepted.append(True),
    )
    view.mouseDragEvent(event)
    assert accepted == [True]
    assert plot.selected_range == pytest.approx((1.0, 3.0))
    assert [region.getRegion() for region in plot._regions] == [pytest.approx((1.0, 3.0))] * 2
    assert plot.stats_rows()

    plot._regions[1].setRegion((0.5, 1.5))  # moving one region moves the others
    assert plot.selected_range == pytest.approx((0.5, 1.5))
    assert plot._regions[0].getRegion() == pytest.approx((0.5, 1.5))

    plot.clear_range()
    assert plot.selected_range is None and plot._regions == []
    assert not plot.range_panel.isVisibleTo(plot)


def test_select_range_button_takes_the_middle_third(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE])
    plot.view(0).setXRange(0.0, 3.0, padding=0)
    plot.action_select_range.trigger()
    assert plot.selected_range == pytest.approx((1.0, 2.0))


def test_escape_clears_the_range(plot: TimePlot, qtbot: QtBot) -> None:
    plot.add_parameters([BRIDGE])
    plot.set_range(1.0, 2.0)
    plot.canvas.setFocus()
    qtbot.keyClick(plot.canvas, Qt.Key.Key_Escape)
    assert plot.selected_range is None


# --- range actions --------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [CutMode.GAP, CutMode.SPLICE])
def test_cut_appends_to_the_journal_and_the_plot_follows(
    plot: TimePlot, model: ProjectModel, mode: CutMode
) -> None:
    plot.add_parameters([BRIDGE, LOAD])
    plot.set_range(1.0, 2.0)

    assert plot.cut(mode)

    assert model.journal_entries() == (CutRange(1.0, 2.0, mode).describe(),)
    assert len(plot.time) == 300
    assert plot.selected_range is None
    curve = plot.curve(LOAD)
    assert curve is not None and curve.xData is not None
    if mode is CutMode.GAP:
        assert not ((curve.xData >= 1.0) & (curve.xData < 2.0)).any()
        assert curve.xData[-1] == pytest.approx(3.99)
    else:
        assert curve.xData[-1] == pytest.approx(2.99)
    assert len(curve.xData) == 300

    assert model.undo()  # Undo is enough: the plot follows the journal
    assert len(plot.time) == 400
    assert curve.xData is not None and len(curve.xData) == 400


def test_crop_keeps_the_range_and_shows_it(plot: TimePlot, model: ProjectModel) -> None:
    plot.add_parameters([LOAD])
    plot.view(0).setXRange(3.5, 3.9, padding=0)
    plot.set_range(1.0, 2.0)
    assert plot.crop()
    assert len(plot.time) == 100
    x0, x1 = plot.x_range() or (0.0, 0.0)
    assert x0 == pytest.approx(1.0) and x1 == pytest.approx(1.99)  # the old view had no data left


def test_zero_offset_of_ticked_raw_parameters_in_one_step(plot: TimePlot, model: ProjectModel) -> None:
    status: list[str] = []
    plot.status_message.connect(status.append)
    plot.add_parameters([BRIDGE, COSINE, SUM, LOAD])
    plot.set_range(2.0, 3.0)
    plot.range_panel.set_checked(LOAD, False)

    assert plot.zero_offset(Statistic.MEAN)

    assert len(model.journal_entries()) == 2
    project = model.project
    assert project is not None
    assert [op.parameters for op in project.journal] == [(BRIDGE,), (COSINE,)]
    assert all(isinstance(op, ZeroOffset) and op.value is not None for op in project.journal)
    assert status == [strings.RANGE_SKIPPED.format(f"«{SUM}»")]
    rows = {row.name: row.stats for row in plot.stats_rows()}
    bridge, load = rows[BRIDGE], rows[LOAD]
    assert bridge is not None and bridge.mean == pytest.approx(0.0, abs=1e-12)
    assert load is not None and load.mean != pytest.approx(0.0)


def test_zero_offset_is_all_or_nothing(plot: TimePlot, model: ProjectModel) -> None:
    received = messages(model)
    plot.add_parameters([COSINE, BRIDGE])
    plot.set_range(1.0, 1.1)  # the bridge has only NaN there
    assert not plot.zero_offset(Statistic.MEDIAN)
    assert model.journal_entries() == ()
    assert [m.title for m in received] == [strings.ERROR_APPLY]


def test_zero_offset_and_spectrum_need_a_ticked_parameter(plot: TimePlot) -> None:
    status: list[str] = []
    plot.status_message.connect(status.append)
    plot.add_parameters([BRIDGE])
    plot.set_range(1.0, 2.0)
    plot.range_panel.set_checked(BRIDGE, False)
    assert not plot.zero_offset(Statistic.MEAN)
    assert not plot.request_spectrum()
    assert status == [strings.RANGE_NOTHING_CHECKED] * 2


def test_spectrum_and_calibration_requests(plot: TimePlot) -> None:
    spectra: list[tuple[object, object]] = []
    ranges: list[tuple[float, float]] = []
    plot.spectrum_requested.connect(lambda names, r: spectra.append((names, r)))
    plot.calibration_range_requested.connect(lambda a, b: ranges.append((a, b)))
    assert not plot.request_spectrum() and not plot.send_to_calibration()

    plot.add_parameters([BRIDGE, LOAD])
    plot.set_range(1.0, 2.0)
    plot.range_panel.spectrum_button.click()
    assert spectra == [((BRIDGE, LOAD), (1.0, 2.0))]
    assert not plot.range_panel.calibration_button.isEnabled()  # until there is a calibration panel
    assert plot.send_to_calibration()
    assert ranges == [(1.0, 2.0)]


def test_range_actions_without_a_range_do_nothing(plot: TimePlot, model: ProjectModel) -> None:
    plot.add_parameters([BRIDGE])
    assert not plot.cut(CutMode.GAP)
    assert not plot.crop()
    assert not plot.zero_offset(Statistic.MEAN)
    assert model.journal_entries() == ()


# --- view, time axis, menus, export ---------------------------------------------------------------------


def test_auto_range_shows_the_whole_record(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, LOAD])
    view = plot.view(1)
    view.setXRange(1.0, 1.5, padding=0)
    view.enableAutoRange()
    assert plot.x_range() == pytest.approx((0.0, 3.99))
    assert view.autoRangeEnabled()[0] is False
    view.setXRange(1.0, 1.5, padding=0)
    view.autoRange()
    assert plot.x_range() == pytest.approx((0.0, 3.99))
    view.setXRange(1.0, 1.5, padding=0)
    plot.action_show_all.trigger()
    assert plot.x_range() == pytest.approx((0.0, 3.99))


def test_clock_time_labels(qtbot: QtBot) -> None:
    model = ProjectModel()
    model.set_project(make_project(t0=43200.0, clock=True))
    plot = TimePlot(model)
    qtbot.addWidget(plot)
    plot.add_parameters([BRIDGE, LOAD])
    axis = plot.plots[-1].getAxis("bottom")
    assert isinstance(axis, TimeAxisItem) and axis.clock
    assert plot.action_clock.isEnabled() and plot.action_clock.isChecked()
    plot.move_crosshair(43201.5)
    assert plot.crosshair_values()[strings.VALUES_TIME] == "12:00:01.5"

    plot.action_clock.trigger()
    assert not plot.clock and not axis.clock
    assert plot.crosshair_values()[strings.VALUES_TIME] == "43201.5"


def test_seconds_project_cannot_show_clock_time(plot: TimePlot) -> None:
    assert not plot.action_clock.isEnabled()
    plot.set_clock(True)
    assert not plot.clock


def test_context_menu_offers_removal(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, LOAD])
    view = plot.view(1)
    assert isinstance(view, TimeViewBox)
    texts = [action.text() for action in plot.context_menu(view).actions()]
    assert strings.PLOT_REMOVE_TRACE.format(LOAD) in texts
    assert strings.PLOT_REMOVE_TRACE.format(BRIDGE) not in texts
    plot.set_mode(PlotMode.OVERLAY)
    overlay = plot.view(0)
    assert isinstance(overlay, TimeViewBox)
    texts = [action.text() for action in plot.context_menu(overlay).actions()]
    assert {strings.PLOT_REMOVE_TRACE.format(n) for n in (BRIDGE, LOAD)} <= set(texts)
    removal = next(
        a for a in plot.context_menu(overlay).actions() if a.text() == strings.PLOT_REMOVE_TRACE.format(LOAD)
    )
    removal.trigger()
    assert plot.traces == (BRIDGE,)


def test_values_panel_removes_selected_traces(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE, LOAD])
    plot.values_table.selectRow(2)
    plot._remove_selected()
    assert plot.traces == (BRIDGE,)


def test_export_png_and_svg(plot: TimePlot, tmp_path: Path) -> None:
    status: list[str] = []
    failures: list[UserMessage] = []
    plot.status_message.connect(status.append)
    plot.message.connect(failures.append)
    plot.add_parameters([BRIDGE, LOAD])
    plot.set_range(1.0, 2.0)

    png, svg = tmp_path / "график.png", tmp_path / "график.svg"
    assert plot.export_image(png)
    assert plot.export_image(svg)
    assert png.read_bytes().startswith(b"\x89PNG")
    text = svg.read_text(encoding="utf-8")
    assert "<svg" in text and ("polyline" in text or "<path" in text)
    assert status == [
        strings.STATUS_IMAGE_SAVED.format(png.name),
        strings.STATUS_IMAGE_SAVED.format(svg.name),
    ]

    assert not plot.export_image(tmp_path / "нет папки" / "x.png")
    assert not plot.export_image(tmp_path / "нет папки" / "x.svg")
    assert [m.title for m in failures] == [
        strings.IMAGE_ERROR_TITLE.format("x.png"),
        strings.IMAGE_ERROR_TITLE.format("x.svg"),
    ]
    with pytest.raises(ValueError, match="PNG or SVG"):
        plot.export_image(tmp_path / "x.jpg")


def test_export_dialog_adds_the_suffix(
    plot: TimePlot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from grad.ui.plots import common

    chosen = tmp_path / "вид"
    monkeypatch.setattr(common.QFileDialog, "getSaveFileName", lambda *args: (str(chosen), ""))
    plot.add_parameters([LOAD])
    plot.action_export_png.trigger()
    assert (tmp_path / "вид.png").is_file()
    monkeypatch.setattr(common.QFileDialog, "getSaveFileName", lambda *args: ("", ""))
    plot.action_export_svg.trigger()
    assert not (tmp_path / "вид.svg").exists()


def test_curves_use_peak_downsampling_and_clip_to_view(plot: TimePlot) -> None:
    plot.add_parameters([BRIDGE])
    curve = plot.curve(BRIDGE)
    assert isinstance(curve, pg.PlotDataItem)
    assert curve.opts["autoDownsample"] and curve.opts["downsampleMethod"] == "peak"
    assert curve.opts["clipToView"]
