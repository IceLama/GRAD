"""File > New from files: pick a loader and files, set its options against a live preview, load a project.

Page 1 picks the loader (CSV, a TNWorks set, a GRAD v1 file) and its files. Page 2 is a form bound to the
loader's options with a preview of the first parsed rows, the warnings, editable units and the sample rate
(prefilled from the estimate). When the preview fails on the file's structure, the file's raw lines are shown
with the error. Finishing loads the project here, so a load error stays on the page; `project` then holds the
new, unsaved project with the edited units.
"""

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from grad.core.errors import GradError, LegacyFormatError, SourceFormatError
from grad.core.loaders.base import (
    DecimalSeparator,
    Encoding,
    Loader,
    LoadWarning,
    NonNumericPolicy,
    PreviewResult,
    WarningCode,
    peek_lines,
)
from grad.core.loaders.csv import CsvLoader, CsvOptions, Delimiter, TimeFormat
from grad.core.loaders.legacy_grad import LegacyGradLoader, LegacyGradOptions
from grad.core.loaders.tnworks import HeaderMode, TnworksLoader, TnworksOptions
from grad.core.project import Project
from grad.ui import strings
from grad.ui.dialogs.options_form import FieldKind, FieldSpec, OptionsForm
from grad.ui.dialogs.preview_model import PreviewModel
from grad.ui.project_model import user_message

PREVIEW_ROWS = 50
#: Lines of the file shown when the preview fails.
RAW_LINES = 200
#: Delay between an edit of the options and the new preview, in milliseconds.
PREVIEW_DELAY_MS = 200
#: Lower-case column names taken for time when a CSV is first previewed, unless the user picks another.
TIME_COLUMN_NAMES = ("time", "время", "t", "время, с", "time, s", "t, s", "t, с")

LOADER_KEY = "import/loader"
TNWORKS_ENCODING_KEY = "import/tnworks_encoding"

ERROR_LINE = QColor(255, 205, 205)


class LoaderKind(StrEnum):
    CSV = "csv"
    TNWORKS = "tnworks"
    LEGACY = "legacy"


@dataclass(frozen=True, slots=True)
class LoaderSpec:
    kind: LoaderKind
    title: str
    hint: str
    file_filter: str
    multiple: bool
    loader: Loader[Any]
    defaults: Callable[[], Any]
    fields: tuple[FieldSpec, ...]


_ENCODINGS = (
    (strings.ENCODING_UTF8, Encoding.UTF8),
    (strings.ENCODING_CP1251, Encoding.CP1251),
    (strings.ENCODING_CP866, Encoding.CP866),
    (strings.ENCODING_KOI8R, Encoding.KOI8_R),
)
_DECIMALS = (
    (strings.OPTION_AUTO, DecimalSeparator.AUTO),
    (strings.DECIMAL_POINT, DecimalSeparator.POINT),
    (strings.DECIMAL_COMMA, DecimalSeparator.COMMA),
)
_RATE = FieldSpec(
    "sample_rate_hz", strings.OPTION_SAMPLE_RATE, FieldKind.RATE, tooltip=strings.OPTION_RATE_TOOLTIP
)


def _non_numeric(drop_label: str) -> FieldSpec:
    return FieldSpec(
        "non_numeric",
        strings.OPTION_NON_NUMERIC,
        FieldKind.CHOICE,
        (
            (strings.NON_NUMERIC_ERROR, NonNumericPolicy.ERROR),
            (strings.NON_NUMERIC_NAN, NonNumericPolicy.NAN),
            (drop_label, NonNumericPolicy.DROP),
        ),
        strings.OPTION_NON_NUMERIC_TOOLTIP,
    )


CSV_FIELDS = (
    FieldSpec(
        "delimiter",
        strings.OPTION_DELIMITER,
        FieldKind.CHOICE,
        (
            (strings.OPTION_AUTO, Delimiter.AUTO),
            (strings.DELIMITER_SEMICOLON, Delimiter.SEMICOLON),
            (strings.DELIMITER_COMMA, Delimiter.COMMA),
            (strings.DELIMITER_TAB, Delimiter.TAB),
            (strings.DELIMITER_WHITESPACE, Delimiter.WHITESPACE),
        ),
    ),
    FieldSpec("decimal", strings.OPTION_DECIMAL, FieldKind.CHOICE, _DECIMALS),
    FieldSpec(
        "encoding",
        strings.OPTION_ENCODING,
        FieldKind.CHOICE,
        ((strings.OPTION_AUTO, Encoding.AUTO), *_ENCODINGS),
    ),
    FieldSpec(
        "header_row", strings.OPTION_HEADER_ROW, FieldKind.ROW, tooltip=strings.OPTION_HEADER_ROW_TOOLTIP
    ),
    FieldSpec("units_row", strings.OPTION_UNITS_ROW, FieldKind.ROW, tooltip=strings.OPTION_UNITS_ROW_TOOLTIP),
    FieldSpec(
        "skip_rows", strings.OPTION_SKIP_ROWS, FieldKind.COUNT, tooltip=strings.OPTION_SKIP_ROWS_TOOLTIP
    ),
    FieldSpec(
        "time_column", strings.OPTION_TIME_COLUMN, FieldKind.COLUMN, ((strings.OPTION_TIME_NONE, None),)
    ),
    FieldSpec(
        "time_format",
        strings.OPTION_TIME_FORMAT,
        FieldKind.CHOICE,
        (
            (strings.TIME_FORMAT_SECONDS, TimeFormat.SECONDS),
            (strings.TIME_FORMAT_HMS, TimeFormat.HMS),
            (strings.TIME_FORMAT_DATETIME, TimeFormat.DATETIME),
        ),
    ),
    FieldSpec(
        "datetime_format",
        strings.OPTION_DATETIME_FORMAT,
        FieldKind.TEXT,
        (
            (strings.DATETIME_ISO, None),
            (strings.DATETIME_RUSSIAN_MS, "%d.%m.%Y %H:%M:%S.%f"),
            (strings.DATETIME_RUSSIAN, "%d.%m.%Y %H:%M:%S"),
        ),
        strings.OPTION_DATETIME_FORMAT_TOOLTIP,
    ),
    _RATE,
    _non_numeric(strings.NON_NUMERIC_DROP_COLUMN),
)

TNWORKS_FIELDS = (
    FieldSpec(
        "encoding", strings.OPTION_ENCODING, FieldKind.CHOICE, _ENCODINGS, strings.OPTION_TNWORKS_ENCODING
    ),
    FieldSpec("decimal", strings.OPTION_DECIMAL, FieldKind.CHOICE, _DECIMALS),
    FieldSpec(
        "header",
        strings.OPTION_TNWORKS_HEADER,
        FieldKind.CHOICE,
        (
            (strings.OPTION_AUTO, HeaderMode.AUTO),
            (strings.TNWORKS_HEADER_PRESENT, HeaderMode.PRESENT),
            (strings.TNWORKS_HEADER_ABSENT, HeaderMode.ABSENT),
        ),
    ),
    _RATE,
    FieldSpec(
        "truncate_to_shortest",
        strings.OPTION_TRUNCATE,
        FieldKind.FLAG,
        tooltip=strings.OPTION_TRUNCATE_TOOLTIP,
    ),
    _non_numeric(strings.NON_NUMERIC_DROP_FILE),
)

LEGACY_FIELDS = (
    FieldSpec(
        "rebuild_time",
        strings.OPTION_REBUILD_TIME,
        FieldKind.FLAG,
        tooltip=strings.OPTION_REBUILD_TIME_TOOLTIP,
    ),
    _RATE,
)

LOADERS: dict[LoaderKind, LoaderSpec] = {
    LoaderKind.CSV: LoaderSpec(
        LoaderKind.CSV,
        strings.LOADER_CSV,
        strings.LOADER_CSV_HINT,
        f"{strings.FILTER_TEXT_DATA};;{strings.FILTER_ALL}",
        False,
        CsvLoader(),
        CsvOptions,
        CSV_FIELDS,
    ),
    LoaderKind.TNWORKS: LoaderSpec(
        LoaderKind.TNWORKS,
        strings.LOADER_TNWORKS,
        strings.LOADER_TNWORKS_HINT,
        f"{strings.FILTER_TNWORKS};;{strings.FILTER_ALL}",
        True,
        TnworksLoader(),
        lambda: TnworksOptions(encoding=Encoding.CP1251),
        TNWORKS_FIELDS,
    ),
    LoaderKind.LEGACY: LoaderSpec(
        LoaderKind.LEGACY,
        strings.LOADER_LEGACY,
        strings.LOADER_LEGACY_HINT,
        f"{strings.FILTER_LEGACY};;{strings.FILTER_ALL}",
        False,
        LegacyGradLoader(),
        LegacyGradOptions,
        LEGACY_FIELDS,
    ),
}


def warning_text(warning: LoadWarning) -> str:
    """A loader warning for the list: what kind of problem it is in Russian, then core's message."""
    kind = strings.LOAD_WARNING_KINDS.get(warning.code.value, "")
    return f"{kind}: {warning.message}" if kind else warning.message


class FilesPage(QWizardPage):
    """Page 1: the loader and its files."""

    def __init__(self, wizard: "ImportWizard") -> None:
        super().__init__()
        self._wizard = wizard
        self.setTitle(strings.IMPORT_FILES_TITLE)
        self.setSubTitle(strings.IMPORT_FILES_SUBTITLE)
        self.buttons: dict[LoaderKind, QRadioButton] = {}
        layout = QVBoxLayout(self)
        for kind, spec in LOADERS.items():
            button = QRadioButton(spec.title)
            button.setToolTip(spec.hint)
            button.toggled.connect(self._on_kind)
            self.buttons[kind] = button
            layout.addWidget(button)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.files = QListWidget()
        self.files.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(self.files, 1)
        row = QHBoxLayout()
        self.choose = QPushButton(strings.IMPORT_CHOOSE_FILES)
        self.choose.clicked.connect(self._choose)
        row.addWidget(self.choose)
        row.addStretch(1)
        layout.addLayout(row)

    def kind(self) -> LoaderKind:
        return next((kind for kind, button in self.buttons.items() if button.isChecked()), LoaderKind.CSV)

    def _on_kind(self, checked: bool) -> None:
        if not checked:
            return
        spec = LOADERS[self.kind()]
        self.hint.setText(spec.hint)
        paths = self._wizard.paths
        if not spec.multiple and len(paths) > 1:
            self._wizard.set_paths(paths[:1])
        self.completeChanged.emit()

    def _choose(self) -> None:
        spec = LOADERS[self.kind()]
        folder = self._wizard.folder
        if spec.multiple:
            names, _ = QFileDialog.getOpenFileNames(
                self, strings.DIALOG_NEW_FROM_FILES, folder, spec.file_filter
            )
        else:
            name, _ = QFileDialog.getOpenFileName(
                self, strings.DIALOG_NEW_FROM_FILES, folder, spec.file_filter
            )
            names = [name] if name else []
        if names:
            self._wizard.set_paths([Path(n) for n in names])

    def show_paths(self, paths: Sequence[Path]) -> None:
        self.files.clear()
        for path in paths:
            item = QListWidgetItem(path.name)
            item.setToolTip(os.fspath(path))
            self.files.addItem(item)
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        paths = self._wizard.paths
        return bool(paths) and (LOADERS[self.kind()].multiple or len(paths) == 1)


class OptionsPage(QWizardPage):
    """Page 2: options, preview, warnings, units, sample rate."""

    def __init__(self, wizard: "ImportWizard") -> None:
        super().__init__()
        self._wizard = wizard
        self.setTitle(strings.IMPORT_OPTIONS_TITLE)
        self.setSubTitle(strings.IMPORT_OPTIONS_SUBTITLE)
        self.setFinalPage(True)

        self.forms = QStackedWidget()
        self.form_widgets: dict[LoaderKind, OptionsForm] = {}
        for kind, spec in LOADERS.items():
            form = OptionsForm(spec.fields)
            form.changed.connect(self._wizard.schedule_preview)
            self.form_widgets[kind] = form
            self.forms.addWidget(form)

        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error.setStyleSheet("color: #a00000;")
        self.error.hide()

        self.table = QTableView()
        self.table.setModel(self._wizard.preview_model)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setDefaultSectionSize(110)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.table, strings.IMPORT_TAB_PARSED)
        self.tabs.addTab(self.raw, strings.IMPORT_TAB_RAW)

        self.warnings = QListWidget()
        self.warnings.setWordWrap(True)
        self.warnings.itemClicked.connect(self._select_warned_column)
        self.formulas_label = QLabel(strings.IMPORT_LEGACY_FORMULAS)
        self.formulas_label.setWordWrap(True)
        self.formulas = QListWidget()
        self.formulas.setWordWrap(True)

        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.addWidget(self.forms)
        side_layout.addStretch(1)

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.addWidget(QLabel(strings.IMPORT_WARNINGS))
        bottom_layout.addWidget(self.warnings, 1)
        bottom_layout.addWidget(self.formulas_label)
        bottom_layout.addWidget(self.formulas, 1)

        right = QSplitter(Qt.Orientation.Vertical)
        right.addWidget(self.tabs)
        right.addWidget(bottom)
        right.setStretchFactor(0, 3)
        right.setStretchFactor(1, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(side)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)

        layout = QVBoxLayout(self)
        layout.addWidget(self.error)
        layout.addWidget(splitter, 1)

    def form(self) -> OptionsForm:
        return self.form_widgets[self._wizard.kind()]

    def initializePage(self) -> None:
        self._wizard.start_options()

    def validatePage(self) -> bool:
        return self._wizard.load()

    def isComplete(self) -> bool:
        return self._wizard.preview is not None

    def _select_warned_column(self, item: QListWidgetItem) -> None:
        name = item.data(Qt.ItemDataRole.UserRole)
        names = self._wizard.preview_model.names()
        if name in names:
            self.tabs.setCurrentWidget(self.table)
            self.table.selectColumn(names.index(name))


class ImportWizard(QWizard):
    """The import wizard. After `exec()` returns Accepted, `project` holds the new project."""

    def __init__(
        self, settings: QSettings | None = None, folder: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(strings.IMPORT_TITLE)
        self.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.setButtonText(QWizard.WizardButton.FinishButton, strings.IMPORT_FINISH)
        self.setButtonText(QWizard.WizardButton.BackButton, strings.BUTTON_BACK)
        self.setButtonText(QWizard.WizardButton.NextButton, strings.BUTTON_NEXT)
        self.setButtonText(QWizard.WizardButton.CancelButton, strings.BUTTON_CANCEL)
        self.resize(1100, 720)
        self._settings = settings
        self.folder = folder
        self.paths: list[Path] = []
        self.preview: PreviewResult[Any] | None = None
        self.preview_error: GradError | None = None
        self.project: Project | None = None
        self._options_kind: LoaderKind | None = None
        self._guessed_time = False
        self.preview_model = PreviewModel(self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self.refresh_preview)

        self.files_page = FilesPage(self)
        self.options_page = OptionsPage(self)
        self.addPage(self.files_page)
        self.addPage(self.options_page)

        stored = (
            settings.value(LOADER_KEY, LoaderKind.CSV.value) if settings is not None else LoaderKind.CSV.value
        )
        kind = LoaderKind(stored) if stored in {k.value for k in LoaderKind} else LoaderKind.CSV
        self.files_page.buttons[kind].setChecked(True)

    # --- page 1 -------------------------------------------------------------------------------------

    def kind(self) -> LoaderKind:
        return self.files_page.kind()

    def set_kind(self, kind: LoaderKind) -> None:
        self.files_page.buttons[kind].setChecked(True)

    def set_paths(self, paths: Sequence[str | os.PathLike[str]]) -> None:
        self.paths = [Path(p) for p in paths]
        if self.paths:
            self.folder = os.fspath(self.paths[0].parent)
        self._options_kind = None  # new files: start the options again
        self.files_page.show_paths(self.paths)

    # --- page 2 -------------------------------------------------------------------------------------

    def form(self) -> OptionsForm:
        return self.options_page.form()

    def start_options(self) -> None:
        """Show the current loader's form with its default options (kept if the loader and files did not
        change) and preview."""
        kind = self.kind()
        self.options_page.forms.setCurrentWidget(self.options_page.form_widgets[kind])
        self.options_page.formulas_label.setVisible(kind is LoaderKind.LEGACY)
        self.options_page.formulas.setVisible(kind is LoaderKind.LEGACY)
        if self._options_kind is not kind:
            self._options_kind = kind
            self._guessed_time = False
            self.form().set_options(self._defaults(kind))
        self.refresh_preview()

    def _defaults(self, kind: LoaderKind) -> Any:
        options = LOADERS[kind].defaults()
        if self._settings is None:
            return options
        if kind is LoaderKind.TNWORKS:
            stored = self._settings.value(TNWORKS_ENCODING_KEY, "")
            if stored in {e.value for e in Encoding if e is not Encoding.AUTO}:
                options = replace(options, encoding=Encoding(str(stored)))
        return options

    def schedule_preview(self) -> None:
        self._timer.start()

    def current_options(self) -> Any:
        """The options in the form. Raises `LoaderOptionsError` if they are invalid."""
        return self.form().options()

    def refresh_preview(self) -> None:
        """Preview the files with the options in the form, now."""
        self._timer.stop()
        spec = LOADERS[self.kind()]
        form = self.form()
        self.preview = None
        self.preview_error = None
        try:
            options = self.current_options()
            preview = spec.loader.preview(self.paths, options, PREVIEW_ROWS)
        except GradError as exc:
            self.preview_error = exc
            self._show_error(exc)
            return
        if spec.kind is LoaderKind.CSV and not self._guessed_time:
            self._guessed_time = True
            guess = self._time_guess(preview)
            if guess is not None and options.time_column is None:
                form.set_columns([str(n) for n in preview.head.columns])
                form.set_value("time_column", guess)
                self.refresh_preview()
                return
        self.preview = preview
        self._show_preview(preview)

    def _time_guess(self, preview: PreviewResult[Any]) -> str | None:
        return next(
            (str(name) for name in preview.head.columns if str(name).strip().casefold() in TIME_COLUMN_NAMES),
            None,
        )

    def _show_preview(self, preview: PreviewResult[Any]) -> None:
        page = self.options_page
        form = self.form()
        page.error.hide()
        self.preview_model.set_preview(preview)
        page.raw.setPlainText("\n".join(preview.lines))
        page.raw.setExtraSelections([])
        if page.tabs.currentWidget() is page.raw:
            page.tabs.setCurrentWidget(page.table)
        kind = self.kind()
        if kind is LoaderKind.CSV:
            form.set_columns([str(n) for n in preview.head.columns])
            resolved: CsvOptions = preview.options
            chosen = form.value("delimiter")
            form.set_auto_hint(
                "delimiter",
                strings.DELIMITER_NAMES[resolved.delimiter.value] if chosen is Delimiter.AUTO else None,
            )
            form.set_auto_hint(
                "encoding", resolved.encoding.value if form.value("encoding") is Encoding.AUTO else None
            )
            form.set_field_enabled("datetime_format", form.value("time_format") is TimeFormat.DATETIME)
        if kind in (LoaderKind.CSV, LoaderKind.TNWORKS):
            decimal = preview.options.decimal
            detected = (
                strings.DECIMAL_NAMES[decimal.value]
                if form.value("decimal") is DecimalSeparator.AUTO
                else None
            )
            form.set_auto_hint("decimal", detected)
        estimate = preview.sample_rate.sample_rate_hz if preview.sample_rate is not None else None
        form.set_estimated_rate("sample_rate_hz", estimate)

        page.warnings.clear()
        page.formulas.clear()
        for warning in preview.warnings:
            if warning.code is WarningCode.LEGACY_FORMULA:
                item = QListWidgetItem(
                    strings.IMPORT_LEGACY_FORMULA_ITEM.format(name=warning.column, reason=warning.message)
                )
                item.setData(Qt.ItemDataRole.UserRole, warning.column)
                page.formulas.addItem(item)
                continue
            item = QListWidgetItem(warning_text(warning))
            item.setData(Qt.ItemDataRole.UserRole, warning.column)
            page.warnings.addItem(item)
        if page.warnings.count() == 0:
            page.warnings.addItem(strings.IMPORT_NO_WARNINGS)
        if page.formulas.count() == 0:
            page.formulas.addItem(strings.IMPORT_NO_LEGACY_FORMULAS)
        page.completeChanged.emit()

    def _show_error(self, error: GradError) -> None:
        page = self.options_page
        message = user_message(strings.IMPORT_PREVIEW_FAILED, error)
        page.error.setText(f"{message.title}. {message.text}\n{strings.ERROR_DETAIL.format(message.detail)}")
        page.error.show()
        self.preview_model.set_preview(None)
        page.warnings.clear()
        page.formulas.clear()
        line = error.line if isinstance(error, SourceFormatError | LegacyFormatError) else None
        self._show_raw_lines(line)
        page.completeChanged.emit()

    def _show_raw_lines(self, error_line: int | None) -> None:
        page = self.options_page
        if not self.paths:
            page.raw.setPlainText("")
            return
        encoding: Any = Encoding.AUTO
        try:
            value = self.form().value("encoding") if "encoding" in self.form().widgets else Encoding.AUTO
            encoding = value if isinstance(value, Encoding) else Encoding.AUTO
            lines, _ = peek_lines(self.paths[0], encoding, max(RAW_LINES, (error_line or 0) + 10))
        except GradError as exc:
            page.raw.setPlainText(str(exc))
            page.tabs.setCurrentWidget(page.raw)
            return
        page.raw.setPlainText("\n".join(lines))
        selections: list[QTextEdit.ExtraSelection] = []
        if error_line is not None and 1 <= error_line <= len(lines):
            block = page.raw.document().findBlockByNumber(error_line - 1)
            selection = QTextEdit.ExtraSelection()
            fmt = QTextCharFormat()
            fmt.setBackground(ERROR_LINE)
            fmt.setProperty(QTextCharFormat.Property.FullWidthSelection, True)
            selection.format = fmt  # type: ignore[misc]
            cursor = QTextCursor(block)
            selection.cursor = cursor  # type: ignore[misc]
            selections.append(selection)
            page.raw.setTextCursor(cursor)
        page.raw.setExtraSelections(selections)
        page.tabs.setCurrentWidget(page.raw)

    # --- finishing ----------------------------------------------------------------------------------

    def load(self) -> bool:
        """Load the project with the current options and units. False (the error shown) if it fails."""
        spec = LOADERS[self.kind()]
        try:
            options = self.current_options()
            project = spec.loader.load(self.paths, options)
            units = self.preview_model.units()
            for name, param in project.parameters.items():
                unit = units.get(name)
                if unit is not None and unit != param.unit:
                    project.update_parameter(name, unit=unit)
        except GradError as exc:
            page = self.options_page
            message = user_message(strings.IMPORT_LOAD_FAILED, exc)
            page.error.setText(
                f"{message.title}. {message.text}\n{strings.ERROR_DETAIL.format(message.detail)}"
            )
            page.error.show()
            return False
        self.project = project
        self._remember(spec.kind, options)
        return True

    def _remember(self, kind: LoaderKind, options: Any) -> None:
        if self._settings is None:
            return
        self._settings.setValue(LOADER_KEY, kind.value)
        if kind is LoaderKind.TNWORKS:
            self._settings.setValue(TNWORKS_ENCODING_KEY, options.encoding.value)
