from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PySide6.QtCore import SIGNAL, QSettings
from PySide6.QtWidgets import QMessageBox, QTabWidget
from pytestqt.qtbot import QtBot

from grad.core import fileformat
from grad.core.loaders.csv import CsvOptions, load_csv
from grad.core.operations import CutRange, ShiftSamples
from grad.core.project import ParameterSource, Project
from grad.ui import main_window as main_window_module
from grad.ui import strings
from grad.ui.dialogs.export_dialog import ExportOptions
from grad.ui.main_window import MainWindow, SaveChoice
from grad.ui.panels.calibration_panel import CalibrationPanel
from grad.ui.plots.spectrum import SpectrumPlot
from grad.ui.plots.time_plot import TimePlot
from grad.ui.plots.xy_plot import XYPlot
from grad.ui.settings import open_settings

if TYPE_CHECKING:
    from conftest import GradprojFactory

PARAMETERS = ["Time", "sine", "noise", "Нагрузка, кН", "Мост 1.T", "bridge 2 (raw).v", "Сумма мостов"]


@pytest.fixture
def settings(tmp_path: Path) -> QSettings:
    return open_settings(tmp_path / "data")


@pytest.fixture
def window(qtbot: QtBot, settings: QSettings, tmp_path: Path) -> Iterator[MainWindow]:
    widget = MainWindow(settings, log_dir=tmp_path / "data" / "logs")

    def unexpected() -> SaveChoice:
        raise AssertionError("asked to save changes, but the test did not expect it")

    # A real "Save changes?" box would block the test run; tests that expect it replace this.
    widget._ask_save_changes = unexpected  # type: ignore[method-assign]
    widget.show()
    qtbot.waitExposed(widget)
    yield widget
    # Not closed by qtbot.addWidget: it closes widgets before fixtures end, and the project must go first
    # so that closing does not ask about unsaved changes.
    widget.model.close()
    widget.close()
    widget.deleteLater()


def answer_save_prompt(
    monkeypatch: pytest.MonkeyPatch, window: MainWindow, *answers: SaveChoice
) -> list[str]:
    """Make "Save changes?" return `answers` in turn; the returned list records each time it was asked."""
    asked: list[str] = []
    queue = list(answers)

    def ask() -> SaveChoice:
        asked.append(window.model.display_name)
        return queue.pop(0)

    monkeypatch.setattr(window, "_ask_save_changes", ask)
    return asked


def answer_path(
    monkeypatch: pytest.MonkeyPatch, window: MainWindow, method: str, path: Path | None
) -> list[int]:
    calls: list[int] = []

    def ask() -> Path | None:
        calls.append(1)
        return path

    monkeypatch.setattr(window, method, ask)
    return calls


def visible_boxes(window: MainWindow) -> list[QMessageBox]:
    return [box for box in window.findChildren(QMessageBox) if box.isVisible()]


def action_texts(window: MainWindow) -> list[str]:
    menus = (
        window.file_menu,
        window.edit_menu,
        window.data_menu,
        window.plots_menu,
        window.analysis_menu,
        window.help_menu,
    )
    return [action.text() for menu in menus for action in menu.actions() if not action.isSeparator()]


def log_entries(window: MainWindow) -> list[tuple[str, bool]]:
    return window.log_panel.entries()


# --- the window -----------------------------------------------------------------------------------------


def test_window_opens_empty(window: MainWindow) -> None:
    assert window.isVisible()
    assert window.windowTitle() == "GRAD"
    assert not window.isWindowModified()
    assert window.parameter_dock.windowTitle() == strings.DOCK_PARAMETERS
    assert window.log_dock.windowTitle() == strings.DOCK_PROCESSING_LOG
    assert window.formulas_dock.windowTitle() == strings.DOCK_FORMULAS
    assert window.parameter_dock.isVisible() and window.log_dock.isVisible()
    assert window.formulas_dock.isVisible()
    assert isinstance(window.centralWidget(), QTabWidget)
    assert window.plot_tabs.count() == 1
    assert window.plot_tabs.tabText(0) == strings.PLOTS_TAB
    assert window.plots_placeholder.text() == strings.NO_PROJECT_PLACEHOLDER
    assert window.plots() == []
    assert action_texts(window) == [
        strings.ACTION_NEW_FROM_FILES,
        strings.ACTION_OPEN,
        strings.MENU_RECENT,
        strings.ACTION_SAVE,
        strings.ACTION_SAVE_AS,
        strings.ACTION_EXPORT,
        strings.ACTION_EXPORT_PROTOCOL,
        strings.ACTION_QUIT,
        strings.ACTION_UNDO,
        strings.ACTION_REDO,
        strings.ACTION_SHIFT,
        strings.ACTION_NEW_TIME_PLOT,
        strings.ACTION_NEW_XY_PLOT,
        strings.ACTION_CLOSE_PLOT,
        strings.ACTION_CALIBRATION,
        strings.ACTION_ABOUT,
        strings.ACTION_OPEN_LOG_FOLDER,
    ]
    for action in (
        window.action_save,
        window.action_save_as,
        window.action_export,
        window.action_export_protocol,
        window.action_shift,
        window.action_calibration,
        window.action_undo,
        window.action_new_time_plot,
        window.action_new_xy_plot,
        window.action_close_plot,
    ):
        assert not action.isEnabled()
    assert window.action_new_from_files.isEnabled() and window.action_open.isEnabled()
    assert not window.action_open.icon().isNull()
    assert window.parameter_panel.visible_names() == []
    assert log_entries(window) == []
    assert [a.text() for a in window.recent_menu.actions()] == [strings.RECENT_EMPTY]


def test_generated_project_opens(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    path = gradproj_factory()

    assert window.open_path(path)

    assert window.windowTitle() == "Полёт 12.gradproj[*] — GRAD"
    assert not window.isWindowModified()
    assert window.parameter_panel.visible_names() == PARAMETERS
    rows = {row.name: row for row in window.parameter_panel.model.rows()}
    assert rows["Нагрузка, кН"].unit == "кН"
    assert rows["Time"].unit == "с"
    assert rows["Сумма мостов"].source is ParameterSource.DERIVED
    assert rows["Мост 1.T"].source is ParameterSource.RAW
    assert all(row.error is None for row in rows.values())
    assert window.plot_tabs.indexOf(window.plots_placeholder) == -1
    [plot] = window.plots()
    assert isinstance(plot, TimePlot)
    assert window.plot_tabs.tabText(0) == strings.TIME_PLOT_TAB.format(1)
    assert window.action_save.isEnabled() and window.action_export.isEnabled()
    assert window.recent_paths() == [path.absolute()]


def test_formula_error_shows_in_the_list(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    window.open_path(gradproj_factory())
    project = window.model.project
    assert project is not None

    project.add_formula("Ошибка", "нет_такого * 2")  # as a later formula panel would, through core

    row = window.parameter_panel.model.rows()[-1]
    assert row.name == "Ошибка"
    assert row.error is not None and "нет_такого" in row.error


def test_undo_redo_follow_the_journal(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    window.open_path(gradproj_factory())
    shift = ShiftSamples(["Мост 1.T"], 3)
    cut = CutRange(1.0, 1.5)
    assert window.model.apply(shift)
    assert window.model.apply(cut)

    assert log_entries(window) == [(f"1. {shift.describe()}", False), (f"2. {cut.describe()}", False)]
    assert window.isWindowModified()
    assert window.action_undo.isEnabled() and not window.action_redo.isEnabled()
    assert window.action_undo.text() == strings.ACTION_UNDO_NAMED.format(cut.describe())

    window.action_undo.trigger()

    assert log_entries(window) == [(f"1. {shift.describe()}", False), (f"2. {cut.describe()}", True)]
    assert window.action_redo.isEnabled()
    assert window.action_redo.text() == strings.ACTION_REDO_NAMED.format(cut.describe())
    assert window.action_undo.text() == strings.ACTION_UNDO_NAMED.format(shift.describe())

    window.log_panel.undo_button.click()
    assert log_entries(window) == [(f"1. {shift.describe()}", True), (f"2. {cut.describe()}", True)]
    assert not window.action_undo.isEnabled()
    assert window.action_undo.text() == strings.ACTION_UNDO

    window.action_redo.trigger()
    window.log_panel.redo_button.click()
    assert log_entries(window) == [(f"1. {shift.describe()}", False), (f"2. {cut.describe()}", False)]
    assert not window.action_redo.isEnabled()

    # A new operation clears what could be redone.
    window.action_undo.trigger()
    assert window.model.apply(ShiftSamples(["sine"], -1))
    assert [undone for _, undone in log_entries(window)] == [False, False]
    assert not window.action_redo.isEnabled()


def test_journal_of_an_opened_file_is_shown(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    shift = ShiftSamples(["Мост 1.T"], 2)
    window.open_path(gradproj_factory(journal=[shift]))

    assert log_entries(window) == [(f"1. {shift.describe()}", False)]
    assert window.action_undo.isEnabled()
    assert not window.isWindowModified()


def test_core_error_is_shown_and_the_window_keeps_working(
    window: MainWindow, gradproj_factory: "GradprojFactory", tmp_path: Path
) -> None:
    window.open_path(gradproj_factory())
    broken = tmp_path / "сломан.gradproj"
    broken.write_bytes(b"not a project")

    assert not window.open_path(broken)

    [box] = visible_boxes(window)
    assert box.text() == strings.ERROR_OPEN.format("сломан.gradproj")
    assert strings.KIND_PROJECT_FILE in box.informativeText()
    assert "сломан.gradproj" in box.informativeText()
    assert window.windowTitle() == "Полёт 12.gradproj[*] — GRAD"
    box.accept()
    assert window.model.apply(CutRange(1.0, 2.0))


# --- unsaved changes ------------------------------------------------------------------------------------


def test_close_without_changes_does_not_ask(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    window.open_path(gradproj_factory())
    asked = answer_save_prompt(monkeypatch, window)

    assert window.close()
    assert asked == []


def test_close_cancel_keeps_the_window(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    path = gradproj_factory()
    window.open_path(path)
    window.model.apply(CutRange(1.0, 2.0))
    before = path.read_bytes()
    asked = answer_save_prompt(monkeypatch, window, SaveChoice.CANCEL)

    assert not window.close()

    assert asked == ["Полёт 12.gradproj"]
    assert window.isVisible()
    assert window.model.dirty
    assert path.read_bytes() == before


def test_close_discard_closes_without_saving(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    path = gradproj_factory()
    window.open_path(path)
    window.model.apply(CutRange(1.0, 2.0))
    before = path.read_bytes()
    answer_save_prompt(monkeypatch, window, SaveChoice.DISCARD)

    assert window.close()

    assert not window.isVisible()
    assert path.read_bytes() == before


def test_close_save_writes_the_file_then_closes(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    path = gradproj_factory()
    window.open_path(path)
    window.model.apply(CutRange(1.0, 2.0))
    answer_save_prompt(monkeypatch, window, SaveChoice.SAVE)
    dialog = answer_path(monkeypatch, window, "_ask_save_project_path", None)

    assert window.close()

    assert dialog == []  # the project has a file, so Save does not ask for one
    assert len(fileformat.load(path).journal) == 1


def test_close_save_of_a_new_project_asks_for_a_file(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    csv = tmp_path / "запись.csv"
    csv.write_text("t;a\n0;1\n1;2\n2;3\n", encoding="utf-8")
    assert window.model.load_csv(csv, CsvOptions(time_column="t"))
    assert window.windowTitle() == "запись (новый проект)[*] — GRAD"
    assert window.isWindowModified()

    # Cancelling Save as cancels closing.
    answer_save_prompt(monkeypatch, window, SaveChoice.SAVE, SaveChoice.SAVE)
    answer_path(monkeypatch, window, "_ask_save_project_path", None)
    assert not window.close()
    assert window.isVisible() and window.model.dirty

    target = tmp_path / "запись.gradproj"
    answer_path(monkeypatch, window, "_ask_save_project_path", target)
    assert window.close()
    assert fileformat.load(target).raw_columns == ("t", "a")


def test_close_with_failed_save_stays_open(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.open_path(gradproj_factory())
    window.model.apply(CutRange(1.0, 2.0))
    answer_save_prompt(monkeypatch, window, SaveChoice.SAVE)
    monkeypatch.setattr(window.model, "_path", tmp_path / "нет папки" / "x.gradproj")

    assert not window.close()

    assert window.isVisible() and window.model.dirty
    [box] = visible_boxes(window)
    assert box.text() == strings.ERROR_SAVE.format("x.gradproj")


def test_open_with_unsaved_changes(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    first = gradproj_factory("первый.gradproj")
    second = gradproj_factory("второй.gradproj")
    window.open_path(first)
    window.model.apply(CutRange(1.0, 2.0))
    asked = answer_save_prompt(monkeypatch, window, SaveChoice.CANCEL, SaveChoice.DISCARD)

    assert not window.open_path(second)
    assert window.model.path == first.absolute() and window.model.dirty

    assert window.open_path(second)
    assert window.model.path == second.absolute() and not window.model.dirty
    assert asked == ["первый.gradproj", "первый.gradproj"]
    assert len(fileformat.load(first).journal) == 0


def test_failed_open_after_discard_keeps_the_current_project(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = gradproj_factory()
    window.open_path(path)
    window.model.apply(CutRange(1.0, 2.0))
    answer_save_prompt(monkeypatch, window, SaveChoice.DISCARD)

    assert not window.open_path(tmp_path / "нет такого.gradproj")

    assert window.model.path == path.absolute()
    assert window.model.dirty
    assert window.model.journal_entries() == (CutRange(1.0, 2.0).describe(),)


def test_open_project_dialog_cancel_does_nothing(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    window.open_path(gradproj_factory())
    window.model.apply(CutRange(1.0, 2.0))
    asked = answer_save_prompt(monkeypatch, window)
    answer_path(monkeypatch, window, "_ask_open_project_path", None)

    window.action_open.trigger()

    assert asked == []
    assert window.model.dirty


# --- saving ---------------------------------------------------------------------------------------------


def test_save_as_switches_the_current_file(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original = gradproj_factory()
    window.open_path(original)
    window.model.apply(CutRange(1.0, 2.0))
    before = original.read_bytes()
    target = tmp_path / "Полёт 12 обработка.gradproj"
    answer_path(monkeypatch, window, "_ask_save_project_path", target)

    window.action_save_as.trigger()

    assert window.windowTitle() == "Полёт 12 обработка.gradproj[*] — GRAD"
    assert not window.isWindowModified()
    assert window.recent_paths()[0] == target.absolute()
    assert window.statusBar().currentMessage() == strings.STATUS_SAVED.format(target.name)

    window.model.apply(CutRange(2.0, 2.5))
    assert window.isWindowModified()
    window.action_save.trigger()
    assert not window.isWindowModified()
    assert len(fileformat.load(target).journal) == 2
    assert original.read_bytes() == before


def test_save_dialog_adds_the_suffix(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chosen = tmp_path / "без расширения"

    def fake_dialog(*args: object) -> tuple[str, str]:
        return str(chosen), strings.FILTER_PROJECTS

    monkeypatch.setattr(main_window_module.QFileDialog, "getSaveFileName", fake_dialog)

    assert window._ask_save_project_path() == tmp_path / "без расширения.gradproj"


# --- recent projects ------------------------------------------------------------------------------------


def test_recent_projects_menu(
    window: MainWindow, gradproj_factory: "GradprojFactory", settings: QSettings, tmp_path: Path
) -> None:
    first = gradproj_factory("первый.gradproj")
    second = gradproj_factory("второй.gradproj")
    window.open_path(first)
    window.open_path(second)

    entries = [a for a in window.recent_menu.actions() if a.data()]
    assert [Path(a.data()) for a in entries] == [second.absolute(), first.absolute()]
    assert entries[0].text() == "&1 второй.gradproj"

    entries[1].trigger()
    assert window.model.path == first.absolute()
    assert window.recent_paths() == [first.absolute(), second.absolute()]

    # Kept in the settings file for the next start.
    other = MainWindow(open_settings(tmp_path / "data"))
    assert other.recent_paths() == [first.absolute(), second.absolute()]
    other.deleteLater()

    second.unlink()
    [entry] = [a for a in window.recent_menu.actions() if a.data() and Path(a.data()) == second.absolute()]
    entry.trigger()
    [box] = visible_boxes(window)
    assert box.text() == strings.RECENT_MISSING_TITLE
    assert window.recent_paths() == [first.absolute()]
    assert window.model.path == first.absolute()

    clear = [a for a in window.recent_menu.actions() if a.text() == strings.ACTION_CLEAR_RECENT]
    clear[0].trigger()
    assert window.recent_paths() == []


# --- export ---------------------------------------------------------------------------------------------


def test_export_selected_parameters_or_all(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.open_path(gradproj_factory())
    target = tmp_path / "экспорт.csv"
    answer_path(monkeypatch, window, "_ask_export_path", target)
    chosen: list[ExportOptions | None] = [
        ExportOptions(("Мост 1.T", "Сумма мостов"), None),
        ExportOptions(None, (1.0, 1.25), delimiter="\t", decimal=",", units_row=True),
        None,  # the dialog is cancelled
    ]
    monkeypatch.setattr(window, "_ask_export_options", lambda: chosen.pop(0))

    window.action_export.trigger()
    assert target.read_text(encoding="utf-8-sig").splitlines()[0] == "Time;Мост 1.T;Сумма мостов"
    assert window.statusBar().currentMessage() == strings.STATUS_EXPORTED.format("экспорт.csv")

    window.action_export.trigger()
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "\t".join(PARAMETERS)
    assert lines[1].split("\t")[:4] == ["с", "", "", "кН"]
    assert [line.split("\t")[0] for line in lines[2:]] == ["1,0", "1,0625", "1,125", "1,1875"]

    target.unlink()
    assert not window.export()
    assert not target.exists()


# --- new project from files ---------------------------------------------------------------------------


@pytest.fixture
def csv_project(tmp_path: Path) -> Callable[[], Project]:
    def make() -> Project:
        path = tmp_path / "запись.csv"
        path.write_text("Мост 1.T;Время;p q\n1,5;0;2\n2,5;0,5;3\n3,5;1;4\n", encoding="utf-8")
        return load_csv(path, CsvOptions(time_column="Время"))

    return make


def test_new_project_from_the_import_wizard(
    window: MainWindow, csv_project: Callable[[], Project], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(window, "_run_import_wizard", csv_project)

    window.action_new_from_files.trigger()

    project = window.model.project
    assert project is not None
    assert project.meta.time_column == "Время"
    assert project.raw["Мост 1.T"].tolist() == [1.5, 2.5, 3.5]
    assert window.model.path is None
    assert window.windowTitle() == "запись (новый проект)[*] — GRAD"
    assert window.isWindowModified()
    assert window.parameter_panel.visible_names() == ["Мост 1.T", "Время", "p q"]


def test_new_project_cancelled_keeps_the_current_one(
    window: MainWindow,
    gradproj_factory: "GradprojFactory",
    csv_project: Callable[[], Project],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = gradproj_factory()
    window.open_path(current)
    window.model.apply(CutRange(1.0, 2.0))
    asked = answer_save_prompt(monkeypatch, window, SaveChoice.CANCEL, SaveChoice.DISCARD)

    monkeypatch.setattr(window, "_run_import_wizard", lambda: None)  # the wizard is cancelled
    assert not window.new_from_files()
    assert asked == []

    monkeypatch.setattr(window, "_run_import_wizard", csv_project)
    assert not window.new_from_files()  # "Save changes?" is cancelled
    assert window.model.path == current.absolute()
    assert window.model.dirty

    assert window.new_from_files()  # the changes are discarded
    assert window.model.path is None
    assert len(asked) == 2


# --- help and settings ----------------------------------------------------------------------------------


# --- plots ----------------------------------------------------------------------------------------------


def tab_texts(window: MainWindow) -> list[str]:
    return [window.plot_tabs.tabText(index) for index in range(window.plot_tabs.count())]


def test_new_and_closed_plot_tabs(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    window.open_path(gradproj_factory())
    assert window.action_new_time_plot.isEnabled() and window.action_close_plot.isEnabled()

    window.action_new_time_plot.trigger()
    window.action_new_xy_plot.trigger()
    assert tab_texts(window) == [
        strings.TIME_PLOT_TAB.format(1),
        strings.TIME_PLOT_TAB.format(2),
        strings.XY_PLOT_TAB.format(1),
    ]
    xy = window.plot_tabs.currentWidget()
    assert isinstance(xy, XYPlot)
    assert window.plot_tabs.tabsClosable()

    window.action_close_plot.trigger()
    assert tab_texts(window) == [strings.TIME_PLOT_TAB.format(1), strings.TIME_PLOT_TAB.format(2)]
    window.plot_tabs.tabCloseRequested.emit(0)
    window.close_current_plot()
    assert window.plots() == []
    assert tab_texts(window) == [strings.PLOTS_TAB]
    assert window.plots_placeholder.text() == strings.PLOTS_PLACEHOLDER
    assert not window.action_close_plot.isEnabled()
    window.close_current_plot()  # the hint tab stays
    assert tab_texts(window) == [strings.PLOTS_TAB]

    window.new_time_plot()
    assert tab_texts(window) == [strings.TIME_PLOT_TAB.format(3)]  # numbers are not reused


def test_closed_plot_stops_following_the_model(
    window: MainWindow, gradproj_factory: "GradprojFactory"
) -> None:
    window.open_path(gradproj_factory())
    model = window.model

    def receivers() -> tuple[int, int, int]:
        return (
            model.receivers(SIGNAL("project_changed()")),
            model.receivers(SIGNAL("data_changed()")),
            model.receivers(SIGNAL("calibrations_changed()")),
        )

    before = receivers()
    window.new_xy_plot()
    assert receivers() == (before[0] + 1, before[1] + 1, before[2] + 1)
    window.close_current_plot()
    assert receivers() == before
    window.close_plot(0)  # the time plot
    assert receivers() == (before[0] - 1, before[1] - 1, before[2])


def test_plot_tabs_follow_the_project(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    window.open_path(gradproj_factory())
    window.new_xy_plot()
    window.new_time_plot()
    assert len(window.plots()) == 3

    window.open_path(gradproj_factory(name="Полёт 13.gradproj"))
    assert tab_texts(window) == [strings.TIME_PLOT_TAB.format(1)]

    window.model.close()
    assert window.plots() == []
    assert tab_texts(window) == [strings.PLOTS_TAB]
    assert window.plots_placeholder.text() == strings.NO_PROJECT_PLACEHOLDER
    assert window.new_time_plot() is None and window.new_xy_plot() is None
    assert not window.action_new_time_plot.isEnabled()


def test_time_plot_opens_spectrum_and_reports_status(
    window: MainWindow, gradproj_factory: "GradprojFactory"
) -> None:
    window.open_path(gradproj_factory())
    [plot] = window.plots()
    assert isinstance(plot, TimePlot)
    plot.add_parameters(["sine", "Мост 1.T"])
    plot.set_range(0.5, 1.5)

    plot.request_spectrum()
    spectrum = window.plot_tabs.currentWidget()
    assert isinstance(spectrum, SpectrumPlot)
    assert spectrum.names == ("sine", "Мост 1.T")
    assert spectrum.t_range == (0.5, 1.5)
    assert window.plot_tabs.tabText(1) == strings.SPECTRUM_TAB.format("sine, Мост 1.T")
    assert window.plot_tabs.tabToolTip(1) == window.plot_tabs.tabText(1)

    plot.status_message.emit("проверка")
    assert window.statusBar().currentMessage() == "проверка"
    plot.calibration_range_requested.emit(0.5, 1.5)
    assert window.calibration_range == (0.5, 1.5)
    panel = window.plot_tabs.currentWidget()
    assert isinstance(panel, CalibrationPanel)
    assert panel.t_range() == (0.5, 1.5)


def test_plot_errors_are_shown(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window.open_path(gradproj_factory())
    shown: list[str] = []
    monkeypatch.setattr(window, "show_user_message", lambda message: shown.append(message.title))
    xy = window.new_xy_plot()
    assert xy is not None
    assert xy.export_folder == window._last_folder()
    assert not xy.export_image(tmp_path / "нет папки" / "x.png")
    assert shown == [strings.IMAGE_ERROR_TITLE.format("x.png")]
    assert xy.export_image(tmp_path / "x.png")
    assert xy.export_folder == str(tmp_path)


# --- calibration, shift, formulas ------------------------------------------------------------------------


def test_one_calibration_tab(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    assert window.open_calibration() is None  # no project
    window.open_path(gradproj_factory())
    window.action_calibration.trigger()
    panel = window.calibration_panel()
    assert isinstance(panel, CalibrationPanel)
    assert window.plot_tabs.tabText(window.plot_tabs.indexOf(panel)) == strings.CALIBRATION_TAB
    assert panel.export_folder == window._last_folder()
    window.plot_tabs.setCurrentIndex(0)
    assert window.open_calibration() is panel
    assert window.plot_tabs.currentWidget() is panel
    assert window.plots() and panel not in window.plots()
    assert window.action_close_plot.isEnabled()

    panel.status_message.emit("градуировка")
    assert window.statusBar().currentMessage() == "градуировка"

    model = window.model
    before = model.receivers(SIGNAL("calibrations_changed()"))
    window.close_current_plot()
    assert window.calibration_panel() is None
    assert model.receivers(SIGNAL("calibrations_changed()")) == before - 1

    window.close_plot(0)
    assert tab_texts(window) == [strings.PLOTS_TAB]
    window.open_calibration()
    assert tab_texts(window) == [strings.CALIBRATION_TAB]
    window.open_path(gradproj_factory(name="Полёт 13.gradproj"))
    assert window.calibration_panel() is None  # tabs follow the project


def test_plot_selection_feeds_the_calibration_range(
    window: MainWindow, gradproj_factory: "GradprojFactory"
) -> None:
    window.open_path(gradproj_factory())
    [first] = window.plots()
    assert isinstance(first, TimePlot)
    second = window.new_time_plot()
    assert second is not None
    assert window.plot_selection() is None
    first.set_range(1.0, 2.0)
    assert window.plot_selection() == (1.0, 2.0)
    second.set_range(2.5, 3.0)
    assert window.plot_selection() == (2.5, 3.0)  # the current tab first
    window.plot_tabs.setCurrentWidget(first)
    assert window.plot_selection() == (1.0, 2.0)

    panel = window.open_calibration()
    assert panel is not None
    panel.whole_check.setChecked(True)
    panel.from_plot_button.click()
    assert panel.t_range() == (1.0, 2.0)


def test_shift_selected_raw_parameters(
    window: MainWindow, gradproj_factory: "GradprojFactory", monkeypatch: pytest.MonkeyPatch
) -> None:
    window.open_path(gradproj_factory())
    asked: list[list[str]] = []
    answers: list[int | None] = [None, -3]

    def ask(names: list[str]) -> int | None:
        asked.append(list(names))
        return answers.pop(0)

    monkeypatch.setattr(window, "_ask_shift", ask)
    window.parameter_panel.select_names(["Сумма мостов", "Time"])
    assert not window.shift_selected()  # only a derived parameter and time
    [box] = visible_boxes(window)
    assert box.text() == strings.SHIFT_NOTHING_SELECTED
    box.close()
    assert asked == []

    window.parameter_panel.select_names(["Мост 1.T", "Сумма мостов", "sine"])
    assert window.action_shift in window.parameter_panel.view.actions()
    assert not window.shift_selected()  # cancelled
    window.action_shift.trigger()
    assert asked == [["sine", "Мост 1.T"]] * 2
    project = window.model.project
    assert project is not None
    assert project.journal == (ShiftSamples(("sine", "Мост 1.T"), -3),)
    assert window.statusBar().currentMessage() == strings.SHIFT_SKIPPED.format("Сумма мостов")


def test_formulas_dock_follows_the_project(window: MainWindow, gradproj_factory: "GradprojFactory") -> None:
    assert window.formulas_panel.names() == []
    window.open_path(gradproj_factory())
    assert window.formulas_panel.names() == ["Сумма мостов"]
    window.formulas_panel.new_formula()
    window.formulas_panel.name_edit.setText("Двойная")
    window.formulas_panel.editor.setPlainText("`Сумма мостов` * 2")
    assert window.formulas_panel.apply()
    assert "Двойная" in window.parameter_panel.visible_names()
    assert window.isWindowModified()


def test_about_box(window: MainWindow) -> None:
    window.action_about.trigger()
    [box] = visible_boxes(window)
    assert box.windowTitle() == strings.ABOUT_TITLE
    assert "GRAD" in box.text()


def test_layout_is_kept(window: MainWindow, settings: QSettings, tmp_path: Path) -> None:
    window.resize(900, 600)
    assert window.close()
    assert settings.value(main_window_module.GEOMETRY_KEY) is not None
    assert settings.value(main_window_module.STATE_KEY) is not None
