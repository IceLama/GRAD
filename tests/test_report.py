import base64
import dataclasses
import html
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest

from grad.core.calibration import CalibrationWarning, Provenance, fit, format_equation
from grad.core.errors import ExportError, GradFileError
from grad.core.formulas import FormulaSet
from grad.core.operations import CutRange, ShiftSamples, ZeroOffset
from grad.core.pipeline import compute
from grad.core.project import Project, ProjectMeta
from grad.core.report import ProtocolCalibration, ProtocolImage, ProtocolText, protocol_html, write_protocol

if TYPE_CHECKING:
    from conftest import FlightDataFactory

ODD_NAMES = {"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge <2> & (raw).v"}
GENERATED = datetime(2026, 12, 11, 9, 30, 0, tzinfo=UTC)
PNG = b"\x89PNG\r\n\x1a\nfake image bytes"


def text(**changes: Any) -> ProtocolText:
    """Protocol labels: each field's own name, so tests can find them in the page."""
    values: dict[str, Any] = {f.name: f"[{f.name}]" for f in dataclasses.fields(ProtocolText)}
    values.update(
        lang="ru",
        title="Protocol: {}",
        generated="Made {}",
        hertz="{} Hz",
        seconds="{} s",
        formula_legacy="v1, rewrite: {}",
        formula_error="error: {}",
        calibration="Calibration {number}: {target}",
        warning_texts={CalibrationWarning.TOO_FEW_POINTS.value: "Too few points"},
    )
    values.update(changes)
    return ProtocolText(**values)


def project_with_everything(factory: "FlightDataFactory") -> Project:
    flight = factory(fs=16.0, duration=10.0, names=ODD_NAMES, nan_gaps=[(2.0, 2.5)])
    formulas = FormulaSet(
        {"Сумма.мостов": "`Мост 1.T` + `bridge <2> & (raw).v`", "Ошибка": "нет_такого * 2"},
        raw_names=flight.data.columns,
    ).add("Старая", "data.loc[:, 'X'] = 1", legacy=True)
    meta = ProjectMeta(
        title="Полёт <12>",
        time_column="Time",
        sample_rate_hz=16.0,
        source_files=("C:/данные/полёт 12.csv",),
    )
    project = Project(flight.data, meta, formulas=formulas)
    project.update_parameter("Сумма.мостов", unit="мВ/В")
    project.apply(ShiftSamples(("Мост 1.T",), 2))
    project.apply(ZeroOffset("Нагрузка, кН", 0.0, 1.0))
    return project


def calibration(project: Project, **options: Any) -> ProtocolCalibration:
    working = compute(project)
    result = fit(working, "Мост 1.T", [ODD_NAMES["load"]], provenance=Provenance.of(project), **options)
    return ProtocolCalibration(result, (ProtocolImage("Остатки <по времени>", PNG),))


def test_protocol_has_every_section(flight_data_factory: "FlightDataFactory") -> None:
    project = project_with_everything(flight_data_factory)
    item = calibration(project, t_range=(1.0, 9.0))
    page = protocol_html(project, compute(project), [item], text(), generated=GENERATED)

    assert page.startswith("<!DOCTYPE html>") and page.rstrip().endswith("</html>")
    assert '<html lang="ru">' in page and '<meta charset="utf-8">' in page
    assert "<title>Protocol: Полёт &lt;12&gt;</title>" in page
    assert "Made 2026-12-11 09:30:00" in page
    for label in ("[project]", "[source_files]", "[processing_log]", "[formulas]", "[calibrations]"):
        assert label in page
    assert "C:/данные/полёт 12.csv" in page
    assert "16 Hz" in page and "<td>160</td>" in page
    # Processing log, from the journal.
    log = compute(project).log
    assert len(log) == 2
    for line in log:
        assert f"<li>{html.escape(line)}</li>" in page
    assert page.count('<ol class="log">') == 1
    # Formulas: text escaped, unit, status of each kind.
    assert "`Мост 1.T` + `bridge &lt;2&gt; &amp; (raw).v`" in page
    assert "мВ/В" in page and "[formula_ok]" in page
    assert "error: " in page and "нет_такого" in page
    assert "v1, rewrite: " in page and "data.loc[:, &#x27;X&#x27;] = 1" in page
    # Calibration.
    result = item.result
    assert "Calibration 1: Мост 1.T" in page
    assert html.escape(format_equation(result)) in page
    assert f"{result.coefficient(ODD_NAMES['load']).value:.6g}" in page
    assert f"{result.r_squared:.6g}" in page and f"{result.condition_number:.6g}" in page
    assert "[intercept_name]" in page and "1 – 9" in page
    assert "[stale]" not in page
    images = re.findall(r'src="data:image/png;base64,([^"]+)"', page)
    assert [base64.b64decode(data) for data in images] == [PNG]
    assert 'alt="Остатки &lt;по времени&gt;"' in page
    assert "<script" not in page


def test_names_are_escaped_everywhere(flight_data_factory: "FlightDataFactory") -> None:
    project = project_with_everything(flight_data_factory)
    page = protocol_html(project, compute(project), [calibration(project)], text(), generated=GENERATED)
    assert "bridge <2>" not in page
    assert "Полёт <12>" not in page


def test_stale_results_and_warnings_are_marked(flight_data_factory: "FlightDataFactory") -> None:
    project = project_with_everything(flight_data_factory)
    early = calibration(project, t_range=(1.2, 1.7))  # 8 rows across a load step: too few points
    project.apply(CutRange(5.0, 6.0))
    page = protocol_html(project, compute(project), [early], text(), generated=GENERATED)
    assert "[stale]" in page
    assert "Too few points" in page


def test_unknown_warning_codes_are_shown_as_they_are(flight_data_factory: "FlightDataFactory") -> None:
    project = project_with_everything(flight_data_factory)
    item = calibration(project, t_range=(1.2, 1.7))
    page = protocol_html(project, compute(project), [item], text(warning_texts={}), generated=GENERATED)
    assert CalibrationWarning.TOO_FEW_POINTS.value in page


def test_significant_digits(flight_data_factory: "FlightDataFactory") -> None:
    project = project_with_everything(flight_data_factory)
    item = calibration(project)
    page = protocol_html(project, compute(project), [item], text(), generated=GENERATED, sig=3)
    assert f"{item.result.r_squared:.3g}" in page
    assert format_equation(item.result, 3) in page
    with pytest.raises(ExportError, match="Significant digits"):
        protocol_html(project, compute(project), [item], text(), generated=GENERATED, sig=0)


def test_project_without_time_column_formulas_or_calibrations() -> None:
    project = Project(pd.DataFrame({"x": [1.0, np.nan, 3.0]}), ProjectMeta(title="t", sample_rate_hz=2.0))
    page = protocol_html(project, compute(project), [], text(), generated=GENERATED)
    assert "[time_column_none]" in page and "2 Hz" in page and "1 s" in page
    assert "[processing_log_empty]" in page and "[formulas_empty]" in page and "[calibrations_empty]" in page
    timed = Project(pd.DataFrame({"t": [0.0, 1.0, 3.0]}), ProjectMeta(time_column="t"))
    assert "[sample_rate_unknown]" in protocol_html(timed, compute(timed), [], text(), generated=GENERATED)


def test_clock_time_ranges_and_empty_data() -> None:
    time = 3600.0 * 10 + np.arange(40) / 2
    x = np.arange(40.0)
    y = 2 * x + 1 + np.tile([1e-3, -1e-3], 20)
    project = Project(
        pd.DataFrame({"t": time, "x": x, "y": y}),
        ProjectMeta(time_column="t", clock_time=True, sample_rate_hz=2),
    )
    working = compute(project)
    result = fit(working, "y", ["x"], t_range=(36001.5, 36010.0), provenance=Provenance.of(project))
    page = protocol_html(project, working, [ProtocolCalibration(result)], text(), generated=GENERATED)
    assert "10:00:01.500 – 10:00:10.000" in page
    assert "<img" not in page
    empty = Project(pd.DataFrame({"t": np.empty(0)}), ProjectMeta(time_column="t"))
    assert "<td>0</td>" in protocol_html(empty, compute(empty), [], text(), generated=GENERATED)


def test_bad_arguments_are_refused(flight_data_factory: "FlightDataFactory") -> None:
    project = project_with_everything(flight_data_factory)
    working = compute(project)
    with pytest.raises(ExportError, match="project"):
        protocol_html(working, working, [], text(), generated=GENERATED)  # type: ignore[arg-type]
    with pytest.raises(ExportError, match="working data"):
        protocol_html(project, project, [], text(), generated=GENERATED)  # type: ignore[arg-type]
    with pytest.raises(ExportError, match="calibration for the protocol"):
        protocol_html(project, working, ["x"], text(), generated=GENERATED)  # type: ignore[list-item]


def test_write_protocol_is_atomic(tmp_path: Path) -> None:
    path = tmp_path / "протокол.html"
    write_protocol("<p>Привет</p>\n", path)
    assert path.read_text(encoding="utf-8") == "<p>Привет</p>\n"
    write_protocol("<p>second</p>", path)
    assert path.read_text(encoding="utf-8") == "<p>second</p>"
    assert [p.name for p in tmp_path.iterdir()] == ["протокол.html"]
    with pytest.raises(GradFileError, match="Could not write the protocol"):
        write_protocol("x", tmp_path / "нет папки" / "a.html")
