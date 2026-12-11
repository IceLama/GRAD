"""Exceptions raised by GRAD core.

Every error core reports to the user is a `GradError` subclass. Messages are plain English sentences that
name the file, parameter or value at fault; the UI may show them as is or map the exception type (and its
attributes) to localized text.
"""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Self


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


class FormulaError(GradError):
    """A formula cannot be parsed, uses something the formula language does not allow, or cannot be evaluated.

    `reason` is the problem alone, without the parameter or position. `parameter` names the derived parameter
    the formula defines, when known. `position` and `end` delimit the offending text as 0-based character
    offsets into the formula, ready for selecting it in an editor, and `token` is that text; the message shows
    the position 1-based, as editors count columns.
    """

    def __init__(
        self,
        reason: str,
        *,
        parameter: str | None = None,
        position: int | None = None,
        end: int | None = None,
        token: str | None = None,
    ) -> None:
        self.reason = reason
        self.parameter = parameter
        self.position = position
        self.end = end
        self.token = token
        super().__init__(self._compose())

    def _compose(self) -> str:
        text = self.reason
        if self.position is not None:
            text = f"{text} (character {self.position + 1})"
        if self.parameter is not None:
            return f"Formula for {self.parameter!r}: {text}."
        return f"{text[:1].upper()}{text[1:]}."

    def with_parameter(self, parameter: str) -> Self:
        """A copy of this error that names `parameter` as the formula's target."""
        error = type(self).__new__(type(self))
        error.__dict__.update(self.__dict__)
        error.parameter = parameter
        error.args = (error._compose(),)
        return error


class FormulaCycleError(FormulaError):
    """Formulas refer to each other in a cycle, or a formula refers to itself.

    `cycle` is the path of parameter names, starting and ending with the same name: `("a", "a")` for a formula
    that refers to itself, `("a", "b", "a")` when `a` uses `b` and `b` uses `a`.
    """

    def __init__(
        self,
        cycle: Sequence[str],
        *,
        parameter: str | None = None,
        position: int | None = None,
        end: int | None = None,
        token: str | None = None,
    ) -> None:
        self.cycle = tuple(cycle)
        if len(self.cycle) == 2:
            reason = f"{self.cycle[0]!r} refers to itself"
        else:
            reason = "formulas refer to each other in a cycle: " + " -> ".join(map(repr, self.cycle))
        super().__init__(reason, parameter=parameter, position=position, end=end, token=token)


class FormulaReferenceError(FormulaError):
    """A formula uses a parameter that does not exist, or one whose formula has an error, named `name`."""

    def __init__(
        self,
        reason: str,
        name: str,
        *,
        parameter: str | None = None,
        position: int | None = None,
        end: int | None = None,
        token: str | None = None,
    ) -> None:
        self.name = name
        super().__init__(reason, parameter=parameter, position=position, end=end, token=token)


class LegacyFormulaError(FormulaError):
    """A GRAD v1 formula that could not be translated; it is kept as text and never evaluated.

    `problem` says why the translation failed, if known.
    """

    def __init__(self, problem: str | None, *, parameter: str | None = None) -> None:
        self.problem = problem
        detail = f" ({problem})" if problem else ""
        super().__init__(
            f"it is a GRAD v1 formula that could not be translated{detail}; rewrite it in the new syntax",
            parameter=parameter,
        )


class CalibrationError(GradError):
    """A regression cannot be computed, or a calibration result is invalid.

    For example: an unknown or repeated parameter, a time range without samples, no more usable rows than
    coefficients, exactly collinear regressors, a constant target, or a damaged saved result.
    """


class AnalysisError(GradError):
    """Range statistics or a spectrum cannot be computed.

    For example: a time range without samples or values, an unknown sample rate, NaN in the range, or time
    steps that do not match the sample rate.
    """


class ExportError(GradError):
    """Data cannot be exported as asked: an unknown or repeated parameter, nothing chosen, a name with a line
    break."""
