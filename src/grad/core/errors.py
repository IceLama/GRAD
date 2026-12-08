"""Exceptions raised by GRAD core.

Every error core reports to the user is a `GradError` subclass. Messages are plain English sentences that
name the file, parameter or value at fault; the UI may show them as is or map the exception type (and its
attributes) to localized text.
"""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType


class GradError(Exception):
    """Base class for all errors core reports to the user."""


class ProjectValidationError(GradError):
    """Project data or metadata breaks an invariant (wrong dtype, duplicate name, unknown time column...)."""


class TimeBaseError(GradError):
    """The project has neither a time column nor a sample rate, so time cannot be computed."""


class GradFileError(GradError):
    """A file could not be read or written: missing, no permission, disk full and the like."""

    def __init__(self, message: str, path: str | os.PathLike[str]) -> None:
        super().__init__(message)
        self.path = Path(path)


class ProjectFileError(GradFileError):
    """A `.gradproj` file is damaged or does not follow the project file format."""


class UnsupportedVersionError(ProjectFileError):
    """A `.gradproj` file was written by a newer GRAD with a schema this version cannot read."""

    def __init__(self, path: str | os.PathLike[str], found: int, supported: int) -> None:
        super().__init__(
            f"Project file {Path(path).name} has schema version {found}, but this GRAD reads versions up to "
            f"{supported}. Open it with a newer GRAD.",
            path,
        )
        self.found = found
        self.supported = supported


class LegacyFormatError(GradFileError):
    """A GRAD v1 `.grad` file cannot be read: bad header, non-numeric value, wrong encoding..."""

    def __init__(
        self,
        message: str,
        path: str | os.PathLike[str],
        *,
        column: str | None = None,
        line: int | None = None,
    ) -> None:
        super().__init__(message, path)
        self.column = column
        self.line = line


class LoaderOptionsError(GradError):
    """Loader options are invalid or contradict each other: negative row, unknown encoding, no files..."""


class SourceFormatError(GradFileError):
    """A source file (CSV, TNWorks text...) cannot be read with the given options.

    For example: the text cannot be decoded, a line has the wrong number of fields, the header row is past
    the end of the file, or two columns have the same name. `line` is 1-based, as text editors count lines.
    """

    def __init__(
        self,
        message: str,
        path: str | os.PathLike[str],
        *,
        column: str | None = None,
        line: int | None = None,
    ) -> None:
        super().__init__(message, path)
        self.column = column
        self.line = line


#: A bad value as (1-based line number, text as written in the file).
BadSample = tuple[int, str]


class NonNumericDataError(SourceFormatError):
    """Columns of a source file hold values that are not numbers.

    `samples` maps each such column to a few of its bad values, `counts` to the number of bad values.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        samples: Mapping[str, Sequence[BadSample]],
        counts: Mapping[str, int],
    ) -> None:
        parts = []
        for column, column_samples in samples.items():
            examples = ", ".join(f"line {line}: {text!r}" for line, text in column_samples)
            parts.append(f"{column!r} ({counts[column]} value(s), e.g. {examples})")
        super().__init__(
            f"{Path(path).name}: values that are not numbers in column(s) {'; '.join(parts)}. "
            "Load them as empty values (NaN) or leave these columns out.",
            path,
            column=next(iter(samples), None),
            line=min((line for s in samples.values() for line, _ in s), default=None),
        )
        self.samples = MappingProxyType({column: tuple(s) for column, s in samples.items()})
        self.counts = MappingProxyType(dict(counts))


class LengthMismatchError(GradError):
    """Inputs that must have the same number of rows do not. `lengths` maps each input to its row count."""

    def __init__(self, message: str, lengths: Mapping[str, int]) -> None:
        super().__init__(message)
        self.lengths = MappingProxyType(dict(lengths))


class MergeError(GradError):
    """Projects cannot be merged: different columns, time columns, sample rates or time values."""


class OperationError(GradError):
    """A journal operation has invalid arguments or cannot be applied to the current data.

    For example: an unknown parameter, a shift as long as the recording, a time range without samples.
    """


class JournalError(GradError):
    """The journal cannot do what was asked: nothing to undo or redo, or an entry in an unknown format."""
