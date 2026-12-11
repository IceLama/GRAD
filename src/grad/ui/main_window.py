"""The GRAD main window: parameter list, plot tabs, processing log, menus."""

import os
import platform
from collections.abc import Sequence
from dataclasses import replace
from enum import Enum
from pathlib import Path

import PySide6
from PySide6.QtCore import QSettings, Qt, QUrl, qVersion
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStyle,
    QTabBar,
    QTabWidget,
    QWidget,
)

from grad import __version__
from grad.core.fileformat import FILE_SUFFIX
from grad.core.loaders.base import ColumnKind, PreviewResult
from grad.core.loaders.csv import CsvOptions
from grad.ui import strings
from grad.ui.icons import icon
from grad.ui.panels.parameter_list import ParameterPanel, ParameterRow
from grad.ui.panels.processing_log import ProcessingLogPanel
from grad.ui.plots.spectrum import SpectrumPlot
from grad.ui.plots.time_plot import TimePlot
from grad.ui.plots.xy_plot import XYPlot
from grad.ui.project_model import ProjectModel, UserMessage
from grad.ui.settings import RecentFiles

GEOMETRY_KEY = "window/geometry"
STATE_KEY = "window/state"
FOLDER_KEY = "window/last_folder"
SAMPLE_RATE_KEY = "import/sample_rate_hz"
#: Lower-case column names taken for time when a CSV is loaded, unless the user picks another.
TIME_COLUMN_NAMES = ("time", "время", "t", "время, с", "time, s", "t, s", "t, с")

type PlotWidget = TimePlot | XYPlot | SpectrumPlot


class SaveChoice(Enum):
    """Answer to "Save changes?"."""

    SAVE = "save"
    DISCARD = "discard"
    CANCEL = "cancel"


class MainWindow(QMainWindow):
    """One window per application. All project changes go through `model`."""

    def __init__(
        self,
        settings: QSettings,
        *,
        model: ProjectModel | None = None,
        log_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.model = model if model is not None else ProjectModel(self)
        self._settings = settings
        self._recent = RecentFiles(settings)
        self._log_dir = log_dir
        self._plot_numbers = {TimePlot: 0, XYPlot: 0}
        self.calibration_range: tuple[float, float] | None = None
        """The last range a time plot sent to calibration, for the calibration panel."""
        self.resize(1200, 760)

        self._create_actions()
        self._create_menus()
        self._create_central()
        self._create_docks()
        self.statusBar()

        self.model.project_changed.connect(self._on_project_changed)
        self.model.file_changed.connect(self._update_title)
        self.model.dirty_changed.connect(self._update_title)
        self.model.journal_changed.connect(self._on_journal_changed)
        self.model.data_changed.connect(self._refresh_parameters)
        self.model.error.connect(self.show_user_message)

        self._restore_layout()
        self._update_recent_menu()
        self._on_project_changed()
        self._on_journal_changed()
        self._refresh_parameters()

    # --- construction -------------------------------------------------------------------------------

    def _action(
        self, text: str, slot: object, *, shortcut: QKeySequence | None = None, icon_name: str = ""
    ) -> QAction:
        action = QAction(text, self)
        if icon_name:
            action.setIcon(icon(icon_name))
        if shortcut is not None:
            action.setShortcut(shortcut)
        action.triggered.connect(slot)
        return action

    def _create_actions(self) -> None:
        key = QKeySequence.StandardKey
        self.action_new_from_files = self._action(
            strings.ACTION_NEW_FROM_FILES,
            self.new_from_files,
            shortcut=QKeySequence(key.New),
            icon_name="new_from_files",
        )
        self.action_open = self._action(
            strings.ACTION_OPEN, self.open_project, shortcut=QKeySequence(key.Open), icon_name="open"
        )
        self.action_save = self._action(
            strings.ACTION_SAVE, self.save, shortcut=QKeySequence(key.Save), icon_name="save"
        )
        self.action_save_as = self._action(
            strings.ACTION_SAVE_AS, self.save_as, shortcut=QKeySequence("Ctrl+Shift+S"), icon_name="save_as"
        )
        self.action_export = self._action(
            strings.ACTION_EXPORT, self.export, shortcut=QKeySequence("Ctrl+E"), icon_name="export"
        )
        self.action_quit = self._action(strings.ACTION_QUIT, self.close, shortcut=QKeySequence("Ctrl+Q"))
        self.action_quit.setMenuRole(QAction.MenuRole.QuitRole)

        self.action_undo = self._action(strings.ACTION_UNDO, self.undo, shortcut=QKeySequence(key.Undo))
        self.action_undo.setIcon(
            self._theme_icon(QIcon.ThemeIcon.EditUndo, QStyle.StandardPixmap.SP_ArrowBack)
        )
        self.action_redo = self._action(strings.ACTION_REDO, self.redo, shortcut=QKeySequence(key.Redo))
        self.action_redo.setIcon(
            self._theme_icon(QIcon.ThemeIcon.EditRedo, QStyle.StandardPixmap.SP_ArrowForward)
        )

        self.action_about = self._action(strings.ACTION_ABOUT, self.show_about, icon_name="help")
        self.action_about.setMenuRole(QAction.MenuRole.AboutRole)
        self.action_open_log_folder = self._action(strings.ACTION_OPEN_LOG_FOLDER, self.open_log_folder)
        self.action_open_log_folder.setEnabled(self._log_dir is not None)

        self.action_new_time_plot = self._action(
            strings.ACTION_NEW_TIME_PLOT, self.new_time_plot, shortcut=QKeySequence("Ctrl+T")
        )
        self.action_new_xy_plot = self._action(
            strings.ACTION_NEW_XY_PLOT, self.new_xy_plot, shortcut=QKeySequence("Ctrl+Shift+T")
        )
        self.action_close_plot = self._action(
            strings.ACTION_CLOSE_PLOT, self.close_current_plot, shortcut=QKeySequence(key.Close)
        )

    def _theme_icon(self, name: QIcon.ThemeIcon, fallback: QStyle.StandardPixmap) -> QIcon:
        themed = QIcon.fromTheme(name)
        return themed if not themed.isNull() else self.style().standardIcon(fallback)

    def _create_menus(self) -> None:
        menu_bar = self.menuBar()
        self.file_menu = menu_bar.addMenu(strings.MENU_FILE)
        self.file_menu.addAction(self.action_new_from_files)
        self.file_menu.addAction(self.action_open)
        self.recent_menu = QMenu(strings.MENU_RECENT, self)
        self.file_menu.addMenu(self.recent_menu)
        self.file_menu.addSeparator()
        self.file_menu.addAction(self.action_save)
        self.file_menu.addAction(self.action_save_as)
        self.file_menu.addSeparator()
        self.file_menu.addAction(self.action_export)
        self.file_menu.addSeparator()
        self.file_menu.addAction(self.action_quit)

        self.edit_menu = menu_bar.addMenu(strings.MENU_EDIT)
        self.edit_menu.addAction(self.action_undo)
        self.edit_menu.addAction(self.action_redo)

        self.plots_menu = menu_bar.addMenu(strings.MENU_PLOTS)
        self.plots_menu.addAction(self.action_new_time_plot)
        self.plots_menu.addAction(self.action_new_xy_plot)
        self.plots_menu.addSeparator()
        self.plots_menu.addAction(self.action_close_plot)

        self.help_menu = menu_bar.addMenu(strings.MENU_HELP)
        self.help_menu.addAction(self.action_about)
        self.help_menu.addAction(self.action_open_log_folder)

    def _create_central(self) -> None:
        self.plot_tabs = QTabWidget()
        self.plot_tabs.setDocumentMode(True)
        self.plot_tabs.setTabsClosable(True)
        self.plot_tabs.setMovable(True)
        self.plot_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.plot_tabs.tabCloseRequested.connect(self.close_plot)
        self.plot_tabs.currentChanged.connect(self._update_plot_actions)
        self.plots_placeholder = QLabel()
        self.plots_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.plots_placeholder.setWordWrap(True)
        self.plots_placeholder.setEnabled(False)
        self._show_placeholder(True)
        self.setCentralWidget(self.plot_tabs)

    def _create_docks(self) -> None:
        features = (
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )

        self.parameter_panel = ParameterPanel()
        self.parameter_dock = QDockWidget(strings.DOCK_PARAMETERS, self)
        self.parameter_dock.setObjectName("parameters")
        self.parameter_dock.setFeatures(features)
        self.parameter_dock.setWidget(self.parameter_panel)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.parameter_dock)

        self.log_panel = ProcessingLogPanel(self.action_undo, self.action_redo)
        self.log_dock = QDockWidget(strings.DOCK_PROCESSING_LOG, self)
        self.log_dock.setObjectName("processing_log")
        self.log_dock.setFeatures(features)
        self.log_dock.setWidget(self.log_panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.log_dock)

        self.resizeDocks([self.parameter_dock, self.log_dock], [320, 300], Qt.Orientation.Horizontal)

    # --- reacting to the model ----------------------------------------------------------------------

    def _on_project_changed(self) -> None:
        has_project = self.model.has_project
        for action in (self.action_save, self.action_save_as, self.action_export):
            action.setEnabled(has_project)
        self._close_all_plots()
        self._plot_numbers = dict.fromkeys(self._plot_numbers, 0)
        self.calibration_range = None
        if has_project:
            self.new_time_plot()
        self._update_plot_actions()
        self.parameter_panel.filter_edit.clear()
        self.parameter_panel.select_names(())
        self._update_title()

    def _update_title(self) -> None:
        if not self.model.has_project:
            self.setWindowModified(False)
            self.setWindowTitle(strings.APP_NAME)
            return
        self.setWindowTitle(strings.WINDOW_TITLE.format(name=self.model.display_name))
        self.setWindowModified(self.model.dirty)

    def _on_journal_changed(self) -> None:
        undo, redo = self.model.undo_description(), self.model.redo_description()
        self.action_undo.setText(strings.ACTION_UNDO_NAMED.format(undo) if undo else strings.ACTION_UNDO)
        self.action_redo.setText(strings.ACTION_REDO_NAMED.format(redo) if redo else strings.ACTION_REDO)
        self.action_undo.setEnabled(self.model.can_undo)
        self.action_redo.setEnabled(self.model.can_redo)
        self.log_panel.set_entries(self.model.journal_entries(), self.model.redo_entries())

    def _refresh_parameters(self) -> None:
        project = self.model.project
        if project is None:
            self.parameter_panel.set_rows(())
            return
        working = self.model.working()
        errors = working.formula_errors if working is not None else {}
        self.parameter_panel.set_rows(
            ParameterRow(
                name=param.name,
                unit=param.unit,
                source=param.source,
                description=param.description,
                error=str(errors[param.name]) if param.name in errors else None,
            )
            for param in project.parameters.values()
        )

    # --- plots --------------------------------------------------------------------------------------

    def plots(self) -> list[PlotWidget]:
        """The open plot tabs, in tab order."""
        widgets = (self.plot_tabs.widget(index) for index in range(self.plot_tabs.count()))
        return [widget for widget in widgets if isinstance(widget, TimePlot | XYPlot | SpectrumPlot)]

    def new_time_plot(self) -> TimePlot | None:
        """Open an empty time plot tab; parameters are dropped onto it from the parameter list."""
        if not self.model.has_project:
            return None
        plot = TimePlot(self.model)
        plot.spectrum_requested.connect(self.open_spectrum)
        plot.calibration_range_requested.connect(self._on_calibration_range)
        self._add_plot(plot, strings.TIME_PLOT_TAB.format(self._next_number(TimePlot)))
        return plot

    def new_xy_plot(self) -> XYPlot | None:
        if not self.model.has_project:
            return None
        plot = XYPlot(self.model)
        self._add_plot(plot, strings.XY_PLOT_TAB.format(self._next_number(XYPlot)))
        return plot

    def open_spectrum(self, names: Sequence[str], t_range: tuple[float, float]) -> SpectrumPlot:
        """Open a spectrum tab for `names` over `t_range` (from a time plot's selected range)."""
        plot = SpectrumPlot(self.model, names, t_range)
        self._add_plot(plot, strings.SPECTRUM_TAB.format(", ".join(names)))
        return plot

    def close_plot(self, index: int) -> None:
        widget = self.plot_tabs.widget(index)
        if not isinstance(widget, TimePlot | XYPlot | SpectrumPlot):
            return
        self.plot_tabs.removeTab(index)
        widget.detach()
        widget.deleteLater()
        if not self.plots():
            self._show_placeholder(True)
        self._update_plot_actions()

    def close_current_plot(self) -> None:
        self.close_plot(self.plot_tabs.currentIndex())

    def _close_all_plots(self) -> None:
        for index in reversed(range(self.plot_tabs.count())):
            self.close_plot(index)
        self._show_placeholder(True)

    def _next_number(self, kind: type[TimePlot] | type[XYPlot]) -> int:
        self._plot_numbers[kind] += 1
        return self._plot_numbers[kind]

    def _add_plot(self, plot: PlotWidget, title: str) -> None:
        plot.export_folder = self._last_folder()
        plot.status_message.connect(self._show_status)
        plot.message.connect(self.show_user_message)
        self._show_placeholder(False)
        index = self.plot_tabs.addTab(plot, title)
        self.plot_tabs.setTabToolTip(index, title)
        self.plot_tabs.setCurrentIndex(index)
        self._update_plot_actions()

    def _show_placeholder(self, show: bool) -> None:
        """Show the hint tab (no project, or no plots open), which cannot be closed, or take it away."""
        index = self.plot_tabs.indexOf(self.plots_placeholder)
        if not show:
            if index >= 0:
                self.plot_tabs.removeTab(index)
            return
        self.plots_placeholder.setText(
            strings.PLOTS_PLACEHOLDER if self.model.has_project else strings.NO_PROJECT_PLACEHOLDER
        )
        if index < 0:
            index = self.plot_tabs.addTab(self.plots_placeholder, strings.PLOTS_TAB)
            tab_bar = self.plot_tabs.tabBar()
            for side in (QTabBar.ButtonPosition.LeftSide, QTabBar.ButtonPosition.RightSide):
                button = tab_bar.tabButton(index, side)
                if button is not None:
                    button.hide()
                    tab_bar.setTabButton(index, side, None)

    def _update_plot_actions(self) -> None:
        has_project = self.model.has_project
        self.action_new_time_plot.setEnabled(has_project)
        self.action_new_xy_plot.setEnabled(has_project)
        current = self.plot_tabs.currentWidget()
        self.action_close_plot.setEnabled(isinstance(current, TimePlot | XYPlot | SpectrumPlot))

    def _on_calibration_range(self, start: float, end: float) -> None:
        self.calibration_range = (start, end)

    def _show_status(self, text: str) -> None:
        self.statusBar().showMessage(text, strings.STATUS_TIMEOUT_MS)

    def show_user_message(self, message: UserMessage) -> None:
        """Show a core error without blocking: the action that failed has already been refused."""
        detail = strings.ERROR_DETAIL.format(message.detail)
        self._inform(QMessageBox.Icon.Warning, message.title, f"{message.text}\n\n{detail}")

    def _inform(self, icon_kind: QMessageBox.Icon, text: str, informative: str = "") -> QMessageBox:
        box = QMessageBox(icon_kind, strings.APP_NAME, text, QMessageBox.StandardButton.Ok, self)
        box.setInformativeText(informative)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.open()
        return box

    # --- file actions -------------------------------------------------------------------------------

    def new_from_files(self) -> bool:
        """Ask for a CSV file and its time base, then make a new project from it."""
        path = self._ask_data_path()
        if path is None:
            return False
        preview = self.model.preview_csv(path, CsvOptions())
        if preview is None:
            return False
        options = self._ask_time_base(path, preview)
        if options is None or not self._confirm_discard():
            return False
        return self.model.load_csv(path, options)

    def open_project(self) -> bool:
        path = self._ask_open_project_path()
        return path is not None and self.open_path(path)

    def open_path(self, path: Path) -> bool:
        """Open the project file `path`, after asking to save unsaved changes."""
        if not self._confirm_discard():
            return False
        if not self.model.open(path):
            return False
        self._remember(path)
        return True

    def _open_recent(self, path: Path) -> None:
        if not path.is_file():
            self._recent.remove(path)
            self._update_recent_menu()
            self._inform(
                QMessageBox.Icon.Information,
                strings.RECENT_MISSING_TITLE,
                strings.RECENT_MISSING_TEXT.format(path),
            )
            return
        self.open_path(path)

    def save(self) -> bool:
        """Save to the project's file, or ask for one. True if the project was saved."""
        if not self.model.has_project:
            return False
        if self.model.path is None:
            return self.save_as()
        if not self.model.save():
            return False
        self._saved()
        return True

    def save_as(self) -> bool:
        """Ask for a file and save the project there; it becomes the project's file."""
        if not self.model.has_project:
            return False
        path = self._ask_save_project_path()
        if path is None or not self.model.save_as(path):
            return False
        self._saved()
        return True

    def _saved(self) -> None:
        path = self.model.path
        if path is not None:
            self._remember(path)
            self.statusBar().showMessage(strings.STATUS_SAVED.format(path.name), strings.STATUS_TIMEOUT_MS)

    def export(self) -> bool:
        """Export the selected parameters (all of them if none is selected) to a CSV file."""
        if not self.model.has_project:
            return False
        path = self._ask_export_path()
        if path is None:
            return False
        if not self.model.export_csv(path, self.parameter_panel.selected_names() or None):
            return False
        self._remember_folder(path)
        self.statusBar().showMessage(strings.STATUS_EXPORTED.format(path.name), strings.STATUS_TIMEOUT_MS)
        return True

    def undo(self) -> None:
        if self.model.can_undo:
            self.model.undo()

    def redo(self) -> None:
        if self.model.can_redo:
            self.model.redo()

    def _confirm_discard(self) -> bool:
        """True if the current project may be replaced or closed: no unsaved changes, the user chose not to
        save them, or they were saved. Cancel, a cancelled Save as or a failed save give False."""
        if not self.model.dirty:
            return True
        choice = self._ask_save_changes()
        if choice is SaveChoice.CANCEL:
            return False
        if choice is SaveChoice.DISCARD:
            return True
        return self.save()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._confirm_discard():
            event.ignore()
            return
        self._settings.setValue(GEOMETRY_KEY, self.saveGeometry())
        self._settings.setValue(STATE_KEY, self.saveState())
        self._settings.sync()
        event.accept()

    # --- help ---------------------------------------------------------------------------------------

    def show_about(self) -> None:
        text = strings.ABOUT_TEXT.format(
            version=__version__,
            description=strings.APP_DESCRIPTION,
            python=platform.python_version(),
            qt=qVersion(),
            pyside=PySide6.__version__,
        )
        box = self._inform(QMessageBox.Icon.NoIcon, text)
        box.setWindowTitle(strings.ABOUT_TITLE)
        box.setIconPixmap(icon("logo").pixmap(96, 96))

    def open_log_folder(self) -> None:
        if self._log_dir is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.fspath(self._log_dir)))

    # --- recent files and settings ------------------------------------------------------------------

    def _remember(self, path: Path) -> None:
        self._recent.add(path)
        self._remember_folder(path)
        self._update_recent_menu()

    def _remember_folder(self, path: Path) -> None:
        self._settings.setValue(FOLDER_KEY, os.fspath(path.absolute().parent))

    def _last_folder(self) -> str:
        value = self._settings.value(FOLDER_KEY, "")
        return value if isinstance(value, str) and value and Path(value).is_dir() else os.fspath(Path.home())

    def _update_recent_menu(self) -> None:
        self.recent_menu.clear()
        paths = self._recent.paths()
        for number, path in enumerate(paths, start=1):
            action = self.recent_menu.addAction(f"&{number % 10} {path.name}")
            action.setToolTip(os.fspath(path))
            action.setStatusTip(os.fspath(path))
            action.setData(os.fspath(path))
            action.triggered.connect(lambda _checked=False, p=path: self._open_recent(p))
        if not paths:
            self.recent_menu.addAction(strings.RECENT_EMPTY).setEnabled(False)
            return
        self.recent_menu.addSeparator()
        self.recent_menu.addAction(strings.ACTION_CLEAR_RECENT, self._clear_recent)

    def _clear_recent(self) -> None:
        self._recent.clear()
        self._update_recent_menu()

    def recent_paths(self) -> list[Path]:
        return self._recent.paths()

    def _restore_layout(self) -> None:
        geometry = self._settings.value(GEOMETRY_KEY)
        state = self._settings.value(STATE_KEY)
        if geometry is not None:
            self.restoreGeometry(geometry)  # type: ignore[arg-type]
        if state is not None:
            self.restoreState(state)  # type: ignore[arg-type]

    # --- questions to the user (replaced in tests) ----------------------------------------------------

    def _ask_save_changes(self) -> SaveChoice:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(strings.UNSAVED_TITLE)
        box.setText(strings.UNSAVED_TEXT.format(self.model.display_name))
        box.setInformativeText(strings.UNSAVED_INFO)
        save = box.addButton(strings.BUTTON_SAVE, QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton(strings.BUTTON_DISCARD, QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(strings.BUTTON_CANCEL, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save:
            return SaveChoice.SAVE
        if clicked is discard:
            return SaveChoice.DISCARD
        return SaveChoice.CANCEL

    def _ask_open_project_path(self) -> Path | None:
        filters = f"{strings.FILTER_PROJECTS};;{strings.FILTER_ALL}"
        name, _ = QFileDialog.getOpenFileName(self, strings.DIALOG_OPEN_PROJECT, self._last_folder(), filters)
        return Path(name) if name else None

    def _ask_save_project_path(self) -> Path | None:
        current = self.model.path
        if current is not None:
            start = current
        else:
            title = self.model.project.meta.title if self.model.project is not None else ""
            start = Path(self._last_folder()) / f"{title or strings.NEW_PROJECT}{FILE_SUFFIX}"
        name, _ = QFileDialog.getSaveFileName(
            self, strings.DIALOG_SAVE_PROJECT, os.fspath(start), strings.FILTER_PROJECTS
        )
        if not name:
            return None
        path = Path(name)
        return path if path.suffix.lower() == FILE_SUFFIX else path.with_name(path.name + FILE_SUFFIX)

    def _ask_data_path(self) -> Path | None:
        filters = f"{strings.FILTER_TEXT_DATA};;{strings.FILTER_ALL}"
        name, _ = QFileDialog.getOpenFileName(
            self, strings.DIALOG_NEW_FROM_FILES, self._last_folder(), filters
        )
        if not name:
            return None
        self._remember_folder(Path(name))
        return Path(name)

    def _ask_export_path(self) -> Path | None:
        base = self.model.path.stem if self.model.path is not None else self.model.display_name
        start = Path(self._last_folder()) / f"{base}.csv"
        name, _ = QFileDialog.getSaveFileName(
            self, strings.DIALOG_EXPORT, os.fspath(start), strings.FILTER_CSV
        )
        if not name:
            return None
        path = Path(name)
        return path if path.suffix else path.with_suffix(".csv")

    def _ask_time_base(self, path: Path, preview: PreviewResult[CsvOptions]) -> CsvOptions | None:
        """Ask which column holds time, or the sample rate if none does. None if the user cancels."""
        columns = [name for name, kind in preview.columns.items() if kind is not ColumnKind.EMPTY]
        items = [*columns, strings.TIME_COLUMN_NONE]
        guess = next((i for i, name in enumerate(columns) if name.strip().casefold() in TIME_COLUMN_NAMES), 0)
        choice, ok = QInputDialog.getItem(
            self, strings.TIME_COLUMN_TITLE, strings.TIME_COLUMN_PROMPT.format(path.name), items, guess, False
        )
        if not ok:
            return None
        if choice != strings.TIME_COLUMN_NONE:
            return replace(preview.options, time_column=choice, sample_rate_hz=None)
        stored = self._settings.value(SAMPLE_RATE_KEY, 1.0)
        try:
            default = float(stored)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            default = 1.0
        rate, ok = QInputDialog.getDouble(
            self, strings.SAMPLE_RATE_TITLE, strings.SAMPLE_RATE_PROMPT, default, 1e-6, 1e9, 6
        )
        if not ok:
            return None
        self._settings.setValue(SAMPLE_RATE_KEY, rate)
        return replace(preview.options, time_column=None, sample_rate_hz=rate)
