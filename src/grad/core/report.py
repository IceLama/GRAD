"""The calibration protocol: one self-contained HTML page about a project and its calibrations.

`protocol_html` builds the page from a project, its working data and chosen calibration results: project
information, the processing log, the formulas, and per calibration its inputs, equation, coefficients,
statistics, warnings and plots. Core draws nothing and holds no user-facing text: the caller passes the plots
as PNG bytes (embedded as `data:` URIs) and the headings in the user's language as `ProtocolText`. Every user
text (parameter names, formulas, file names) is escaped. Numbers are shown by significant digits; stored
values are never changed. `write_protocol` writes the page atomically.
"""

import base64
import contextlib
import html
import math
import os
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from grad.core.calibration import CalibrationResult, Provenance, format_equation
from grad.core.errors import ExportError, GradFileError
from grad.core.pipeline import WorkingData
from grad.core.project import Project

ENCODING = "utf-8"
#: Seconds in a day, for clock-time ranges.
_DAY = 86400.0


@dataclass(frozen=True, slots=True)
class ProtocolText:
    """Headings and labels of the protocol in the user's language. Templates use `str.format` fields."""

    lang: str
    """Language of the page, for `<html lang>`, e.g. "ru"."""
    title: str
    """Page title and top heading; `{}` is the project title."""
    generated: str
    """`{}` is the date and time the protocol was made."""
    project: str
    project_title: str
    source_files: str
    sample_rate: str
    hertz: str
    """A frequency; `{}` is the number of hertz."""
    sample_rate_unknown: str
    time_column: str
    time_column_none: str
    rows: str
    duration: str
    seconds: str
    """A duration; `{}` is the number of seconds."""
    created: str
    modified: str
    processing_log: str
    processing_log_empty: str
    formulas: str
    formulas_empty: str
    formula_name: str
    formula_text: str
    formula_unit: str
    formula_status: str
    formula_ok: str
    formula_legacy: str
    """Status of a GRAD v1 formula kept as text; `{}` is why."""
    formula_error: str
    """`{}` is the error."""
    calibrations: str
    calibrations_empty: str
    calibration: str
    """Heading of one calibration; fields `number` and `target`."""
    stale: str
    """Note on a result computed from an earlier state of the project."""
    target: str
    regressors: str
    intercept: str
    yes: str
    no: str
    time_range: str
    whole_record: str
    fitted_at: str
    equation: str
    coefficients: str
    coefficient: str
    value: str
    std_error: str
    ci_low: str
    ci_high: str
    vif: str
    intercept_name: str
    statistics: str
    r_squared: str
    r_squared_uncentered: str
    """R² of a fit without intercept, measured around zero."""
    adj_r_squared: str
    residual_std: str
    max_abs_residual: str
    reduced_error: str
    condition_number: str
    n_used: str
    n_dropped: str
    warnings: str
    warning_texts: Mapping[str, str] = field(default_factory=dict)
    """`CalibrationWarning` value -> its text; unknown codes are shown as they are."""


@dataclass(frozen=True, slots=True)
class ProtocolImage:
    """A plot for the protocol: PNG bytes and a caption."""

    caption: str
    png: bytes


@dataclass(frozen=True, slots=True)
class ProtocolCalibration:
    """A calibration result and its plots."""

    result: CalibrationResult
    images: Sequence[ProtocolImage] = ()


def protocol_html(
    project: Project,
    working: WorkingData,
    calibrations: Sequence[ProtocolCalibration],
    text: ProtocolText,
    *,
    generated: datetime,
    sig: int = 6,
) -> str:
    """The protocol as a complete HTML document (UTF-8, no external resources).

    `working` must be the working data of `project` as it is now. A calibration whose provenance differs from
    the project's current state is marked with `text.stale`. Raises `ExportError` for arguments of the wrong
    kind or `sig` below 1.
    """
    if not isinstance(project, Project):
        raise ExportError(f"Expected a project, got {type(project).__name__}.")
    if not isinstance(working, WorkingData):
        raise ExportError(f"Expected the working data of the project, got {type(working).__name__}.")
    if isinstance(sig, bool) or not isinstance(sig, int) or sig < 1:
        raise ExportError(f"Significant digits must be a whole number, at least 1, got {sig!r}.")
    for item in calibrations:
        if not isinstance(item, ProtocolCalibration):
            raise ExportError(f"Expected a calibration for the protocol, got {type(item).__name__}.")
    page = _Page(project, working, text, sig)
    return page.render(calibrations, generated)


def write_protocol(content: str, path: str | os.PathLike[str]) -> None:
    """Write the protocol `content` to `path` atomically. Raises `GradFileError` if it cannot be written; an
    existing file is then left as it was."""
    target = Path(path)
    temp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(temp, "x", encoding=ENCODING, newline="\n") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, target)
    except BaseException as exc:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        if isinstance(exc, OSError):
            reason = exc.strerror or str(exc) or type(exc).__name__
            raise GradFileError(f"Could not write the protocol to {target}: {reason}", target) from exc
        raise


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


_STYLE = """
body { font-family: "Segoe UI", Arial, sans-serif; font-size: 11pt; margin: 2em; color: #111; }
h1 { font-size: 16pt; } h2 { font-size: 14pt; margin-top: 1.6em; } h3 { font-size: 12pt; }
table { border-collapse: collapse; margin: 0.5em 0; }
th, td { border: 1px solid #999; padding: 3px 8px; text-align: left; vertical-align: top; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.note { color: #8a4b00; } .error { color: #a00000; } .equation { font-family: Consolas, monospace; }
figure { display: inline-block; margin: 0.5em 1em 0.5em 0; } img { max-width: 100%; }
ol.log li { margin: 0.1em 0; }
"""


class _Page:
    def __init__(self, project: Project, working: WorkingData, text: ProtocolText, sig: int) -> None:
        self.project = project
        self.working = working
        self.text = text
        self.sig = sig
        self.provenance = Provenance.of(project)

    def number(self, value: float) -> str:
        return f"{value:.{self.sig}g}"

    def time(self, seconds: float) -> str:
        if not self.project.meta.clock_time or not math.isfinite(seconds):
            return f"{seconds:.10g}"
        day, rest = divmod(seconds, _DAY)
        hours, rest = divmod(rest, 3600.0)
        minutes, secs = divmod(rest, 60.0)
        clock = f"{int(hours):02d}:{int(minutes):02d}:{secs:06.3f}"
        return clock if day == 0 else f"{clock} ({int(day):+d})"

    def render(self, calibrations: Sequence[ProtocolCalibration], generated: datetime) -> str:
        t = self.text
        title = t.title.format(self.project.meta.title)
        parts = [
            "<!DOCTYPE html>",
            f'<html lang="{_e(t.lang)}">',
            "<head>",
            '<meta charset="utf-8">',
            f"<title>{_e(title)}</title>",
            f"<style>{_STYLE}</style>",
            "</head>",
            "<body>",
            f"<h1>{_e(title)}</h1>",
            f"<p>{_e(t.generated.format(generated.strftime('%Y-%m-%d %H:%M:%S')))}</p>",
            self.project_section(),
            self.log_section(),
            self.formulas_section(),
            f"<h2>{_e(t.calibrations)}</h2>",
        ]
        if not calibrations:
            parts.append(f"<p>{_e(t.calibrations_empty)}</p>")
        for number, item in enumerate(calibrations, start=1):
            parts.append(self.calibration_section(number, item))
        parts += ["</body>", "</html>", ""]
        return "\n".join(parts)

    def project_section(self) -> str:
        t, meta = self.text, self.project.meta
        time = np.asarray(self.working.time, dtype=np.float64)
        finite = time[np.isfinite(time)]
        duration = float(finite[-1] - finite[0]) if finite.size else 0.0
        rate = (
            t.hertz.format(self.number(meta.sample_rate_hz)) if meta.sample_rate_hz else t.sample_rate_unknown
        )
        rows = [
            (t.project_title, _e(meta.title)),
            (t.source_files, "<br>".join(_e(f) for f in meta.source_files) or "—"),
            (t.time_column, _e(meta.time_column) if meta.time_column else _e(t.time_column_none)),
            (t.sample_rate, _e(rate)),
            (t.rows, str(len(time))),
            (t.duration, _e(t.seconds.format(self.number(duration)))),
            (t.created, _e(meta.created.strftime("%Y-%m-%d %H:%M:%S"))),
            (t.modified, _e(meta.modified.strftime("%Y-%m-%d %H:%M:%S"))),
        ]
        body = "\n".join(f"<tr><th>{_e(label)}</th><td>{value}</td></tr>" for label, value in rows)
        return f"<h2>{_e(t.project)}</h2>\n<table>\n{body}\n</table>"

    def log_section(self) -> str:
        t = self.text
        if not self.working.log:
            return f"<h2>{_e(t.processing_log)}</h2>\n<p>{_e(t.processing_log_empty)}</p>"
        items = "\n".join(f"<li>{_e(line)}</li>" for line in self.working.log)
        return f'<h2>{_e(t.processing_log)}</h2>\n<ol class="log">\n{items}\n</ol>'

    def formulas_section(self) -> str:
        t = self.text
        formulas = self.project.formulas
        if not formulas:
            return f"<h2>{_e(t.formulas)}</h2>\n<p>{_e(t.formulas_empty)}</p>"
        header = "".join(
            f"<th>{_e(label)}</th>"
            for label in (t.formula_name, t.formula_text, t.formula_unit, t.formula_status)
        )
        rows = []
        for name, formula in formulas.items():
            error = self.working.formula_errors.get(name)
            if error is None:
                status = _e(t.formula_ok)
            elif formula.legacy:
                status = f'<span class="error">{_e(t.formula_legacy.format(error.reason))}</span>'
            else:
                status = f'<span class="error">{_e(t.formula_error.format(error))}</span>'
            param = self.project.parameters.get(name)
            unit = param.unit if param is not None else ""
            rows.append(
                f'<tr><td>{_e(name)}</td><td class="equation">{_e(formula.text)}</td>'
                f"<td>{_e(unit)}</td><td>{status}</td></tr>"
            )
        body = "\n".join(rows)
        return f"<h2>{_e(t.formulas)}</h2>\n<table>\n<tr>{header}</tr>\n{body}\n</table>"

    def calibration_section(self, number: int, item: ProtocolCalibration) -> str:
        t, r = self.text, item.result
        parts = [f"<h3>{_e(t.calibration.format(number=number, target=r.target))}</h3>"]
        if r.provenance != self.provenance:
            parts.append(f'<p class="note">{_e(t.stale)}</p>')
        if r.t_range is None:
            where = t.whole_record
        else:
            where = f"{self.time(r.t_range[0])} – {self.time(r.t_range[1])}"
        inputs = [
            (t.target, r.target),
            (t.regressors, ", ".join(r.regressors)),
            (t.intercept, t.yes if r.intercept else t.no),
            (t.time_range, where),
            (t.fitted_at, r.timestamp.strftime("%Y-%m-%d %H:%M:%S %Z").strip()),
        ]
        parts.append(
            "<table>\n"
            + "\n".join(f"<tr><th>{_e(label)}</th><td>{_e(value)}</td></tr>" for label, value in inputs)
            + "\n</table>"
        )
        parts.append(
            f'<p>{_e(t.equation)}: <span class="equation">{_e(format_equation(r, self.sig))}</span></p>'
        )

        header = "".join(
            f"<th>{_e(label)}</th>"
            for label in (t.coefficient, t.value, t.std_error, t.ci_low, t.ci_high, t.vif)
        )
        rows = []
        for c in r.coefficients:
            cells = [
                _e(t.intercept_name if c.name is None else c.name),
                *(
                    f'<td class="num">{self.number(v)}</td>'
                    for v in (c.value, c.std_error, c.ci95[0], c.ci95[1])
                ),
                f'<td class="num">{self.number(c.vif) if c.vif is not None else "—"}</td>',
            ]
            rows.append(f"<tr><td>{cells[0]}</td>{''.join(cells[1:])}</tr>")
        parts.append(
            f"<h4>{_e(t.coefficients)}</h4>\n<table>\n<tr>{header}</tr>\n" + "\n".join(rows) + "\n</table>"
        )

        stats = [
            (t.r_squared if r.r_squared_centered else t.r_squared_uncentered, self.number(r.r_squared)),
            (t.adj_r_squared, self.number(r.adj_r_squared)),
            (t.residual_std, self.number(r.residual_std)),
            (t.max_abs_residual, self.number(r.max_abs_residual)),
            (t.reduced_error, self.number(r.reduced_error_pct)),
            (t.condition_number, self.number(r.condition_number)),
            (t.n_used, str(r.n_used)),
            (t.n_dropped, str(r.n_dropped)),
        ]
        parts.append(
            f"<h4>{_e(t.statistics)}</h4>\n<table>\n"
            + "\n".join(f'<tr><th>{_e(label)}</th><td class="num">{_e(v)}</td></tr>' for label, v in stats)
            + "\n</table>"
        )
        if r.warnings:
            items = "\n".join(f"<li>{_e(t.warning_texts.get(code, code))}</li>" for code in r.warnings)
            parts.append(f'<h4>{_e(t.warnings)}</h4>\n<ul class="note">\n{items}\n</ul>')
        for image in item.images:
            data = base64.b64encode(image.png).decode("ascii")
            parts.append(
                f'<figure><img src="data:image/png;base64,{data}" alt="{_e(image.caption)}">'
                f"<figcaption>{_e(image.caption)}</figcaption></figure>"
            )
        return "\n".join(parts)
