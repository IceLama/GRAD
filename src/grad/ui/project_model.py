"""`ProjectModel`: the Qt side of the current core `Project`.

The UI never changes a project itself. It calls `ProjectModel`, which calls core and reports back with
signals. A `GradError` from core becomes a `UserMessage` sent with the `error` signal, and the method returns
False; anything else is a bug and goes up to the exception hook.
"""

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from grad.core import errors, fileformat, pipeline
from grad.core.errors import GradError
from grad.core.export import export_csv
from grad.core.loaders.base import PreviewResult
from grad.core.loaders.csv import CsvOptions, load_csv, preview_csv
from grad.core.operations import Operation
from grad.core.pipeline import WorkingData
from grad.core.project import Project, ProjectChange
from grad.ui import strings

#: What each kind of core error means, for the user. Looked up along the exception's class hierarchy, so the
#: most specific entry wins (an unsupported version is reported as such, not as a damaged file).
ERROR_KINDS: dict[type[GradError], str] = {
    errors.UnsupportedVersionError: strings.KIND_UNSUPPORTED_VERSION,
    errors.ProjectFileError: strings.KIND_PROJECT_FILE,
    errors.LegacyFormatError: strings.KIND_LEGACY_FORMAT,
    errors.NonNumericDataError: strings.KIND_NON_NUMERIC,
    errors.SourceFormatError: strings.KIND_SOURCE_FORMAT,
    errors.GradFileError: strings.KIND_FILE,
    errors.LoaderOptionsError: strings.KIND_LOADER_OPTIONS,
    errors.TimeBaseError: strings.KIND_TIME_BASE,
    errors.OperationError: strings.KIND_OPERATION,
    errors.JournalError: strings.KIND_JOURNAL,
    errors.FormulaError: strings.KIND_FORMULA,
    errors.ExportError: strings.KIND_EXPORT,
    errors.MergeError: strings.KIND_MERGE,
    errors.LengthMismatchError: strings.KIND_LENGTH_MISMATCH,
    errors.CalibrationError: strings.KIND_CALIBRATION,
    errors.AnalysisError: strings.KIND_ANALYSIS,
    errors.ProjectValidationError: strings.KIND_PROJECT_VALIDATION,
}

_DATA_CHANGES = frozenset(
    {ProjectChange.JOURNAL, ProjectChange.FORMULAS, ProjectChange.PARAMETERS, ProjectChange.META}
)


@dataclass(frozen=True, slots=True)
class UserMessage:
    """A core error as the user sees it."""

    title: str
    """What failed, e.g. "Не удалось открыть проект «a.gradproj»"."""
    text: str
    """What this kind of error means, in Russian."""
    detail: str
    """Core's own message (in English): names the file, parameter or value at fault."""


def user_message(title: str, error: GradError) -> UserMessage:
    """`error` as a message headed `title`."""
    kind = next(
        (ERROR_KINDS[cls] for cls in type(error).__mro__ if cls in ERROR_KINDS),
        strings.KIND_OTHER,
    )
    return UserMessage(title=title, text=kind, detail=str(error))


class ProjectModel(QObject):
    """The current project (or none), its file, and its working data, cached.

    Signals:
    - `project_changed`: another project, or none, is now current.
    - `data_changed`: the working data must be read again (journal, formulas, parameters or metadata changed).
    - `journal_changed`: the journal or the redo list changed.
    - `dirty_changed(bool)`: the project got unsaved changes, or was saved.
    - `file_changed`: the project's file changed (open, Save as, new project).
    - `calibrations_changed`: a calibration result was added to or removed from the current project.
    - `error(UserMessage)`: a core error to show the user.

    A new current project emits all of them but `calibrations_changed` and `error`, `project_changed` first.
    """

    project_changed = Signal()
    data_changed = Signal()
    journal_changed = Signal()
    dirty_changed = Signal(bool)
    file_changed = Signal()
    calibrations_changed = Signal()
    error = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._project: Project | None = None
        self._path: Path | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._working: WorkingData | None = None
        self._working_error: GradError | None = None
        """Why the working data could not be computed, until the next change."""
        self._dirty = False

    # --- state --------------------------------------------------------------------------------------

    @property
    def project(self) -> Project | None:
        """The current project. Read it, but change it only through this model."""
        return self._project

    @property
    def has_project(self) -> bool:
        return self._project is not None

    @property
    def path(self) -> Path | None:
        """The project's file, or None for a project that was never saved."""
        return self._path

    @property
    def dirty(self) -> bool:
        """True if the current project has unsaved changes."""
        return self._dirty

    @property
    def display_name(self) -> str:
        """The file name, or for a project without a file its title marked as new."""
        if self._path is not None:
            return self._path.name
        title = self._project.meta.title if self._project is not None else ""
        return strings.NEW_PROJECT_TITLED.format(title) if title else strings.NEW_PROJECT

    def working(self) -> WorkingData | None:
        """The working data, computed once per change. None without a project, or if it cannot be computed
        (the error is reported once)."""
        if self._project is None:
            return None
        if self._working is None and self._working_error is None:
            try:
                self._working = pipeline.compute(self._project)
            except GradError as exc:
                self._working_error = exc
                self._report(strings.ERROR_COMPUTE, exc)
        return self._working

    @property
    def can_undo(self) -> bool:
        return self._project is not None and self._project.can_undo

    @property
    def can_redo(self) -> bool:
        return self._project is not None and self._project.can_redo

    def journal_entries(self) -> tuple[str, ...]:
        """The processing log: one line per applied operation, in order."""
        return tuple(op.describe() for op in self._project.journal) if self._project is not None else ()

    def redo_entries(self) -> tuple[str, ...]:
        """Undone operations, the one Redo brings back first."""
        return tuple(op.describe() for op in self._project.redo_journal) if self._project is not None else ()

    def undo_description(self) -> str | None:
        """What Undo would take back, or None."""
        journal = self._project.journal if self._project is not None else ()
        return journal[-1].describe() if journal else None

    def redo_description(self) -> str | None:
        """What Redo would bring back, or None."""
        entries = self.redo_entries()
        return entries[0] if entries else None

    # --- switching projects -------------------------------------------------------------------------

    def set_project(self, project: Project | None, path: str | os.PathLike[str] | None = None) -> None:
        """Make `project` (saved at `path`, if any) the current project; None closes the current one."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._project = project
        self._path = Path(path).absolute() if path is not None else None
        self._invalidate()
        if project is not None:
            self._unsubscribe = project.subscribe(self._on_project_change)
        self.project_changed.emit()
        self.file_changed.emit()
        self.journal_changed.emit()
        self.data_changed.emit()
        self._sync_dirty()

    def close(self) -> None:
        self.set_project(None)

    def open(self, path: str | os.PathLike[str]) -> bool:
        """Open the project file `path`. The current project stays if it cannot be read."""
        source = Path(path)
        try:
            project = fileformat.load(source)
        except GradError as exc:
            self._report(strings.ERROR_OPEN.format(source.name), exc)
            return False
        self.set_project(project, source)
        return True

    def preview_csv(
        self, path: str | os.PathLike[str], options: CsvOptions
    ) -> PreviewResult[CsvOptions] | None:
        """The first rows of the CSV file `path` read with `options`, or None if it cannot be read."""
        source = Path(path)
        try:
            return preview_csv(source, options)
        except GradError as exc:
            self._report(strings.ERROR_LOAD_DATA.format(source.name), exc)
            return None

    def load_csv(self, path: str | os.PathLike[str], options: CsvOptions) -> bool:
        """Make a new, unsaved project from the CSV file `path`. If loading fails, the current one stays."""
        source = Path(path)
        try:
            project = load_csv(source, options)
        except GradError as exc:
            self._report(strings.ERROR_LOAD_DATA.format(source.name), exc)
            return False
        self.set_project(project, None)
        return True

    # --- saving and export --------------------------------------------------------------------------

    def save(self) -> bool:
        """Save the project to its file. The project must have one (see `path`); otherwise use `save_as`."""
        if self._path is None:
            raise RuntimeError("The project has no file yet; save it with save_as.")
        return self.save_as(self._path)

    def save_as(self, path: str | os.PathLike[str]) -> bool:
        """Save the project to `path`, which becomes its file. On failure the file and the path stay as they
        were and the project stays dirty."""
        project = self._require()
        target = Path(path).absolute()
        try:
            fileformat.save(project, target)
        except GradError as exc:
            self._report(strings.ERROR_SAVE.format(target.name), exc)
            return False
        if target != self._path:
            self._path = target
            self.file_changed.emit()
        return True

    def export_csv(self, path: str | os.PathLike[str], parameters: Sequence[str] | None = None) -> bool:
        """Write the working data to the CSV file `path`: time, then `parameters` (None: all of them)."""
        project = self._require()
        target = Path(path)
        working = self.working()
        if working is None:
            # Asked for by the user, so say again why there is nothing to export.
            if self._working_error is not None:
                self._report(strings.ERROR_EXPORT.format(target.name), self._working_error)
            return False
        try:
            export_csv(working, target, time_column=project.meta.time_column, parameters=parameters)
        except GradError as exc:
            self._report(strings.ERROR_EXPORT.format(target.name), exc)
            return False
        return True

    # --- journal ------------------------------------------------------------------------------------

    def apply(self, op: Operation) -> bool:
        """Append `op` to the journal. Refused (False, with a message) if it cannot be applied."""
        project = self._require()
        try:
            project.apply(op)
        except GradError as exc:
            self._report(strings.ERROR_APPLY, exc)
            return False
        return True

    def apply_all(self, ops: Sequence[Operation]) -> bool:
        """Append `ops` in order as one change; if any cannot be applied, none is (False, with a message)."""
        project = self._require()
        try:
            project.apply_all(ops)
        except GradError as exc:
            self._report(strings.ERROR_APPLY, exc)
            return False
        return True

    def undo(self) -> bool:
        project = self._require()
        try:
            project.undo()
        except GradError as exc:
            self._report(strings.ERROR_UNDO, exc)
            return False
        return True

    def redo(self) -> bool:
        project = self._require()
        try:
            project.redo()
        except GradError as exc:
            self._report(strings.ERROR_REDO, exc)
            return False
        return True

    # --- internals ----------------------------------------------------------------------------------

    def _require(self) -> Project:
        if self._project is None:
            raise RuntimeError("No project is open.")
        return self._project

    def _report(self, title: str, error: GradError) -> None:
        self.error.emit(user_message(title, error))

    def _invalidate(self) -> None:
        self._working = None
        self._working_error = None

    def _on_project_change(self, change: ProjectChange) -> None:
        if change in _DATA_CHANGES:
            self._invalidate()
        if change is ProjectChange.JOURNAL:
            self.journal_changed.emit()
        if change in _DATA_CHANGES:
            self.data_changed.emit()
        if change is ProjectChange.CALIBRATIONS:
            self.calibrations_changed.emit()
        self._sync_dirty()

    def _sync_dirty(self) -> None:
        dirty = self._project is not None and self._project.dirty
        if dirty != self._dirty:
            self._dirty = dirty
            self.dirty_changed.emit(dirty)
