"""Read TNWorks exports: one text file per parameter, one value per line.

A set of files becomes one project and each file's stem becomes its column name. A file may start with a
header line (the parameter's name or a description); with `HeaderMode.AUTO` the first non-blank line is a
header if it is not a number. The header text is kept as the parameter's description. All files must have
the same number of values unless `truncate_to_shortest` is set. There is no time column, so the sample rate
must be given. The encoding must be given too: these files are short and mostly digits, too little text to
detect it from.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

import numpy as np
import pandas as pd

from grad.core.errors import (
    LengthMismatchError,
    LoaderOptionsError,
    NonNumericDataError,
    SourceFormatError,
    TimeBaseError,
)
from grad.core.loaders.base import (
    NA_TOKENS,
    BadValue,
    ColumnKind,
    DecimalSeparator,
    Encoding,
    LoadWarning,
    NonNumericPolicy,
    PathArg,
    PreviewResult,
    WarningCode,
    as_paths,
    build_project,
    check_n_rows,
    check_sample_rate,
    coerce_enum,
    decode,
    number_pattern,
    parse_numbers,
    read_bytes,
    resolve_sample_rate,
    samples_of,
    split_lines,
)
from grad.core.project import Project

#: Values per file used to detect the decimal separator.
DETECTION_ROWS = 200


class HeaderMode(StrEnum):
    AUTO = "auto"
    """The first non-blank line is a header if it is not a number."""
    PRESENT = "present"
    ABSENT = "absent"


@dataclass(frozen=True, slots=True)
class TnworksOptions:
    encoding: Encoding
    """Text encoding of the files; must be given (no detection)."""
    decimal: DecimalSeparator = DecimalSeparator.AUTO
    header: HeaderMode = HeaderMode.AUTO
    sample_rate_hz: float | None = None
    """Samples per second; required to load."""
    truncate_to_shortest: bool = False
    """Cut every file to the shortest one's length instead of refusing files of unequal length."""
    non_numeric: NonNumericPolicy = NonNumericPolicy.ERROR
    """What `load` does with values that are not numbers."""

    def __post_init__(self) -> None:
        def put(name: str, value: object) -> None:
            object.__setattr__(self, name, value)

        encoding = coerce_enum(Encoding, self.encoding, "encoding")
        if encoding is Encoding.AUTO:
            raise LoaderOptionsError("Choose the encoding of the TNWorks files; it is not detected.")
        put("encoding", encoding)
        put("decimal", coerce_enum(DecimalSeparator, self.decimal, "decimal separator"))
        put("header", coerce_enum(HeaderMode, self.header, "header mode"))
        put("non_numeric", coerce_enum(NonNumericPolicy, self.non_numeric, "non-numeric policy"))
        put("sample_rate_hz", check_sample_rate(self.sample_rate_hz))
        if not isinstance(self.truncate_to_shortest, bool):
            raise LoaderOptionsError("'Truncate to the shortest file' must be true or false.")


@dataclass
class _File:
    path: Path
    lines: list[str]
    header: str | None
    texts: list[str]
    """Data values as written, blank lines left out."""
    line_numbers: list[int]
    """1-based line number of each value."""

    @property
    def name(self) -> str:
        return self.path.stem


def _is_value(text: str, patterns: Sequence) -> bool:
    stripped = text.strip()
    return stripped in NA_TOKENS or any(p.fullmatch(stripped) for p in patterns)


def _read_file(path: Path, options: TnworksOptions) -> _File:
    text, _ = decode(read_bytes(path), options.encoding, path)
    lines = split_lines(text)
    content = [(i + 1, line) for i, line in enumerate(lines) if line.strip()]
    header: str | None = None
    if content:
        first = content[0][1]
        any_number = (number_pattern(DecimalSeparator.POINT), number_pattern(DecimalSeparator.COMMA))
        if options.header is HeaderMode.PRESENT or (
            options.header is HeaderMode.AUTO and not _is_value(first, any_number)
        ):
            header = first.strip()
            content = content[1:]
    return _File(path, lines, header, [t for _, t in content], [n for n, _ in content])


def _detect_decimal(files: Sequence[_File], decimal: DecimalSeparator) -> DecimalSeparator:
    if decimal is not DecimalSeparator.AUTO:
        return decimal
    sample = [t.strip() for f in files for t in f.texts[:DETECTION_ROWS]]
    sample = [t for t in sample if t not in NA_TOKENS]

    def share(candidate: DecimalSeparator) -> int:
        pattern = number_pattern(candidate)
        return sum(pattern.fullmatch(t) is not None for t in sample)

    return (
        DecimalSeparator.COMMA
        if share(DecimalSeparator.COMMA) > share(DecimalSeparator.POINT)
        else (DecimalSeparator.POINT)
    )


def _read_all(
    paths: PathArg | Sequence[PathArg], options: TnworksOptions
) -> tuple[list[_File], TnworksOptions]:
    files = [_read_file(path, options) for path in as_paths(paths)]
    seen: dict[str, Path] = {}
    for f in files:
        if f.name in seen:
            raise SourceFormatError(
                f"{seen[f.name]} and {f.path} would both become parameter {f.name!r}; rename one of them.",
                f.path,
                column=f.name,
            )
        seen[f.name] = f.path
    headers = {f.header is not None for f in files}
    resolved_header = options.header
    if options.header is HeaderMode.AUTO and len(headers) == 1:
        resolved_header = HeaderMode.PRESENT if headers.pop() else HeaderMode.ABSENT
    resolved = replace(options, decimal=_detect_decimal(files, options.decimal), header=resolved_header)
    return files, resolved


_POLICY_NOTE = {
    NonNumericPolicy.ERROR: "Loading will fail unless they are loaded as NaN or the file is left out.",
    NonNumericPolicy.NAN: "They will be loaded as NaN.",
    NonNumericPolicy.DROP: "The file will be left out.",
}


def _length_message(lengths: dict[str, int]) -> str:
    return ", ".join(f"{name}: {n}" for name, n in lengths.items())


def preview_tnworks(
    paths: PathArg | Sequence[PathArg], options: TnworksOptions, n_rows: int = 50
) -> PreviewResult[TnworksOptions]:
    """Parse the first `n_rows` values of every file and report what was found, including unequal lengths."""
    n_rows = check_n_rows(n_rows)
    files, options = _read_all(paths, options)
    found: list[LoadWarning] = []
    head: dict[str, pd.Series] = {}
    kinds: dict[str, ColumnKind] = {}
    for f in files:
        texts = f.texts[:n_rows]
        values, bad = parse_numbers(texts, options.decimal)
        if bad:
            kinds[f.name] = ColumnKind.NON_NUMERIC
            head[f.name] = pd.Series(texts, dtype=object)
            samples = samples_of(bad, texts, f.line_numbers)
            examples = ", ".join(f"line {n}: {t!r}" for n, t in samples)
            found.append(
                LoadWarning(
                    WarningCode.NON_NUMERIC,
                    f"{f.path.name} has {len(bad)} value(s) that are not numbers in the first {len(texts)}, "
                    f"e.g. {examples}. {_POLICY_NOTE[options.non_numeric]}",
                    f.name,
                    samples,
                    len(bad),
                )
            )
        else:
            kinds[f.name] = ColumnKind.EMPTY if len(values) and np.isnan(values).all() else ColumnKind.NUMERIC
            head[f.name] = pd.Series(values)
            if kinds[f.name] is ColumnKind.EMPTY:
                found.append(
                    LoadWarning(
                        WarningCode.EMPTY_COLUMN, f"{f.path.name} has no values in the first rows.", f.name
                    )
                )

    lengths = {f.path.name: len(f.texts) for f in files}
    if len(set(lengths.values())) > 1:
        shortest = min(lengths.values())
        if options.truncate_to_shortest:
            dropped = sum(lengths.values()) - shortest * len(files)
            listed = _length_message(lengths)
            message = f"The files have different lengths ({listed}); all will be cut to {shortest}."
            found.append(LoadWarning(WarningCode.LENGTH_TRUNCATED, message, count=dropped))
        else:
            found.append(
                LoadWarning(
                    WarningCode.LENGTH_MISMATCH,
                    f"The files have different lengths ({_length_message(lengths)}). "
                    f"Loading will fail unless they are cut to the shortest ({shortest}).",
                )
            )
    found += resolve_sample_rate(None, options.sample_rate_hz, None)[1]

    rows = max((len(s) for s in head.values()), default=0)
    frame = pd.DataFrame(
        {name: s.reindex(pd.RangeIndex(rows)) for name, s in head.items()}, index=pd.RangeIndex(rows)
    )
    return PreviewResult(
        options=options,
        lines=tuple(files[0].lines[: (files[0].line_numbers[:n_rows] or [1])[-1]]),
        head=frame,
        columns=kinds,
        units={f.name: "" for f in files},
        sample_rate=None,
        warnings=tuple(found),
    )


def load_tnworks(paths: PathArg | Sequence[PathArg], options: TnworksOptions) -> Project:
    """Read a set of TNWorks files into a new project, one column per file.

    Raises `LengthMismatchError` for files of unequal length (unless `truncate_to_shortest`),
    `NonNumericDataError` for values that are not numbers (unless the policy allows them), `TimeBaseError`
    without a sample rate, `SourceFormatError` for undecodable files or clashing names and `GradFileError` if
    a file cannot be read.
    """
    files, options = _read_all(paths, options)
    lengths = {f.path.name: len(f.texts) for f in files}
    shortest = min(lengths.values())
    if len(set(lengths.values())) > 1 and not options.truncate_to_shortest:
        raise LengthMismatchError(
            f"The TNWorks files have different lengths: {_length_message(lengths)}. "
            f"Cut them to the shortest ({shortest}) to load them together.",
            lengths,
        )
    if options.sample_rate_hz is None:
        raise TimeBaseError("TNWorks files have no time column; enter the sample rate to load them.")

    data: dict[str, np.ndarray] = {}
    samples: dict[str, tuple[BadValue, ...]] = {}
    counts: dict[str, int] = {}
    first_bad: Path | None = None
    for f in files:
        texts = f.texts[:shortest]
        values, bad = parse_numbers(texts, options.decimal)
        if bad:
            first_bad = first_bad or f.path
            samples[f.name] = samples_of(bad, texts, f.line_numbers)
            counts[f.name] = len(bad)
            if options.non_numeric is NonNumericPolicy.DROP:
                continue
        data[f.name] = values
    if first_bad is not None and options.non_numeric is NonNumericPolicy.ERROR:
        raise NonNumericDataError(first_bad, samples, counts)

    return build_project(
        data,
        title=files[0].path.parent.name,
        sources=[f.path for f in files],
        sample_rate_hz=options.sample_rate_hz,
        descriptions={f.name: f.header for f in files if f.header is not None and f.name in data},
    )


class TnworksLoader:
    """`Loader` for TNWorks single-parameter text files."""

    def preview(
        self, paths: PathArg | Sequence[PathArg], options: TnworksOptions, n_rows: int = 50
    ) -> PreviewResult[TnworksOptions]:
        return preview_tnworks(paths, options, n_rows)

    def load(self, paths: PathArg | Sequence[PathArg], options: TnworksOptions) -> Project:
        return load_tnworks(paths, options)
