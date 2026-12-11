from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd
import pyqtgraph as pg
import pytest
from pytestqt.qtbot import QtBot

from grad.core.analysis import Spectrum, SpectrumMethod, spectrum
from grad.core.operations import CutMode, CutRange
from grad.core.project import Project, ProjectMeta
from grad.ui import strings
from grad.ui.plots import common
from grad.ui.plots.axes import format_value
from grad.ui.plots.spectrum import SpectrumPlot
from grad.ui.project_model import ProjectModel, UserMessage

SINE, GAPPY, BROKEN = "Мост 1.T", "b c.d", "Сломанная формула"
FS = 100.0
RANGE = (0.0, 10.0)


def make_project(n: int = 1500, fs: float | None = FS) -> Project:
    time = np.arange(n) / FS
    gappy = np.cos(2 * np.pi * 5.0 * time)
    gappy[50:60] = np.nan
    data = pd.DataFrame({"Время": time, SINE: 2.0 * np.sin(2 * np.pi * 10.0 * time) + 3.0, GAPPY: gappy})
    project = Project(data, ProjectMeta(time_column="Время", sample_rate_hz=fs), dirty=False)
    project.add_formula(BROKEN, "`нет такого` * 2")
    return project


@pytest.fixture
def model(qtbot: QtBot) -> ProjectModel:
    model = ProjectModel()
    model.set_project(make_project())
    return model


def open_spectrum(qtbot: QtBot, model: ProjectModel, names: list[str]) -> SpectrumPlot:
    widget = SpectrumPlot(model, names, RANGE)
    qtbot.addWidget(widget)
    widget.resize(800, 500)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


@pytest.fixture
def plot(qtbot: QtBot, model: ProjectModel) -> Iterator[SpectrumPlot]:
    yield open_spectrum(qtbot, model, [SINE])


def cell_text(widget: SpectrumPlot, row: int, column: int) -> str:
    item = widget.table.item(row, column)
    assert item is not None
    return item.text()


def curves(widget: SpectrumPlot) -> list[pg.PlotDataItem]:
    return [item for item in widget.plot.listDataItems() if isinstance(item, pg.PlotDataItem)]


def test_peak_of_a_known_sine(plot: SpectrumPlot) -> None:
    result = plot.results()[SINE]
    assert isinstance(result, Spectrum)
    frequency, amplitude = result.peak()
    assert frequency == pytest.approx(10.0)
    assert amplitude == pytest.approx(2.0, rel=1e-6)
    assert plot.peak_text(SINE) == (format_value(frequency), format_value(amplitude))
    assert cell_text(plot, 0, 3) == format_value(0.1)
    assert plot.range_label.text() == strings.RANGE_TITLE.format(start="0", end="10", duration="10")


def test_curve_matches_core_and_marks_the_peak(plot: SpectrumPlot, model: ProjectModel) -> None:
    working = model.working()
    assert working is not None
    expected = spectrum(working.df[SINE].to_numpy(), working.time, FS, RANGE)
    line, marker = curves(plot)
    x, y = line.getOriginalDataset()
    assert x is not None and y is not None
    np.testing.assert_array_equal(x, expected.frequency)
    np.testing.assert_array_equal(y, expected.amplitude)
    assert line.opts["autoDownsample"] and line.opts["downsampleMethod"] == "peak"
    assert line.opts["clipToView"]
    mx, my = marker.getOriginalDataset()
    assert mx is not None and my is not None
    assert (float(mx[0]), float(my[0])) == expected.peak()


def test_log_toggle(plot: SpectrumPlot) -> None:
    assert not plot.plot.ctrl.logYCheck.isChecked()
    plot.action_log.trigger()
    assert plot.plot.ctrl.logYCheck.isChecked()
    assert not plot.plot.ctrl.logXCheck.isChecked()
    plot.set_log(False)
    assert not plot.action_log.isChecked()
    assert not plot.plot.ctrl.logYCheck.isChecked()


def test_method_switch_recomputes(plot: SpectrumPlot) -> None:
    fft = plot.results()[SINE]
    assert isinstance(fft, Spectrum) and fft.method is SpectrumMethod.FFT
    plot.method_box.setCurrentIndex(plot.method_box.findData(SpectrumMethod.WELCH))
    welch = plot.results()[SINE]
    assert plot.method is SpectrumMethod.WELCH
    assert isinstance(welch, Spectrum) and welch.method is SpectrumMethod.WELCH
    assert welch.peak()[0] == pytest.approx(10.0, abs=welch.resolution)
    plot.set_method(SpectrumMethod.FFT)
    assert plot.method_box.currentData() == SpectrumMethod.FFT
    assert plot.results()[SINE].method is SpectrumMethod.FFT  # type: ignore[union-attr]


def test_errors_are_shown_per_parameter(qtbot: QtBot, model: ProjectModel) -> None:
    widget = open_spectrum(qtbot, model, [GAPPY, SINE, BROKEN, "нет такого"])
    results = widget.results()
    assert isinstance(results[SINE], Spectrum)
    assert "NaN" in str(results[GAPPY])
    assert str(results[BROKEN]).startswith(strings.PLOT_REASON_FORMULA.split("{")[0])
    assert results["нет такого"] == strings.PLOT_REASON_NO_PARAMETER
    assert len(curves(widget)) == 2  # the good one and its peak marker
    assert cell_text(widget, 0, 1) == strings.SPECTRUM_ERROR.format(results[GAPPY])
    assert widget.table.columnSpan(0, 1) == widget.table.columnCount() - 1
    assert widget.table.columnSpan(1, 1) == 1


def test_unknown_sample_rate(qtbot: QtBot) -> None:
    model = ProjectModel()
    model.set_project(make_project(fs=None))
    widget = open_spectrum(qtbot, model, [SINE])
    assert "sample rate" in str(widget.results()[SINE])
    assert curves(widget) == []


def test_recomputes_on_data_changed(plot: SpectrumPlot, model: ProjectModel) -> None:
    assert isinstance(plot.results()[SINE], Spectrum)
    assert model.apply(CutRange(2.0, 3.0, CutMode.GAP))
    assert "evenly spaced" in str(plot.results()[SINE])  # the cut leaves a gap in time
    assert curves(plot) == []
    assert model.undo()
    assert isinstance(plot.results()[SINE], Spectrum)
    assert len(curves(plot)) == 2


def test_closed_project(plot: SpectrumPlot, model: ProjectModel) -> None:
    model.close()
    assert plot.results()[SINE] == strings.PLOT_REASON_NO_WORKING_DATA
    assert curves(plot) == []


def test_too_short_range_has_no_peak(qtbot: QtBot, model: ProjectModel) -> None:
    widget = SpectrumPlot(model, [SINE], (1.0, 1.015))
    qtbot.addWidget(widget)
    result = widget.results()[SINE]
    assert isinstance(result, Spectrum) and result.n == 2
    assert widget.peak_text(SINE) == (format_value(50.0), format_value(result.amplitude[1]))


def test_export(plot: SpectrumPlot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    status: list[str] = []
    failures: list[UserMessage] = []
    plot.status_message.connect(status.append)
    plot.message.connect(failures.append)
    png, svg = tmp_path / "спектр.png", tmp_path / "спектр.svg"
    assert plot.export_image(png)
    assert plot.export_image(svg)
    assert png.read_bytes().startswith(b"\x89PNG")
    assert "<svg" in svg.read_text(encoding="utf-8")
    assert status == [
        strings.STATUS_IMAGE_SAVED.format(png.name),
        strings.STATUS_IMAGE_SAVED.format(svg.name),
    ]
    assert not plot.export_image(tmp_path / "нет папки" / "x.png")
    assert [m.title for m in failures] == [strings.IMAGE_ERROR_TITLE.format("x.png")]

    chosen = tmp_path / "вид"
    monkeypatch.setattr(common.QFileDialog, "getSaveFileName", lambda *args: (str(chosen), ""))
    plot.action_export_svg.trigger()
    assert (tmp_path / "вид.svg").is_file()
