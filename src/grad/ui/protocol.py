"""What the UI adds to core's calibration protocol: the Russian headings and the plots as PNG images."""

from collections.abc import Sequence

from grad.core.calibration import CalibrationResult, CalibrationWarning, fitted_values
from grad.core.errors import GradError
from grad.core.pipeline import WorkingData
from grad.core.project import Project
from grad.core.report import ProtocolCalibration, ProtocolImage, ProtocolText
from grad.ui import strings
from grad.ui.plots.calibration_plots import CalibrationPlots


def protocol_text() -> ProtocolText:
    """The protocol's headings and labels, from `ui.strings`."""
    return ProtocolText(
        lang="ru",
        title=strings.PROTOCOL_PAGE_TITLE,
        generated=strings.PROTOCOL_GENERATED,
        project=strings.PROTOCOL_PROJECT,
        project_title=strings.PROTOCOL_PROJECT_TITLE,
        source_files=strings.PROTOCOL_SOURCE_FILES,
        sample_rate=strings.PROTOCOL_SAMPLE_RATE,
        hertz=strings.PROTOCOL_HERTZ,
        sample_rate_unknown=strings.PROTOCOL_SAMPLE_RATE_UNKNOWN,
        time_column=strings.PROTOCOL_TIME_COLUMN,
        time_column_none=strings.PROTOCOL_TIME_COLUMN_NONE,
        rows=strings.PROTOCOL_ROWS,
        duration=strings.PROTOCOL_DURATION,
        seconds=strings.PROTOCOL_SECONDS,
        created=strings.PROTOCOL_CREATED,
        modified=strings.PROTOCOL_MODIFIED,
        processing_log=strings.DOCK_PROCESSING_LOG,
        processing_log_empty=strings.LOG_EMPTY,
        formulas=strings.PROTOCOL_FORMULAS,
        formulas_empty=strings.PROTOCOL_FORMULAS_EMPTY,
        formula_name=strings.FORMULA_COLUMNS[0],
        formula_text=strings.FORMULA_COLUMNS[1],
        formula_unit=strings.FORMULA_COLUMNS[2],
        formula_status=strings.FORMULA_COLUMNS[3],
        formula_ok=strings.FORMULA_STATUS_OK,
        formula_legacy=strings.FORMULA_STATUS_LEGACY_TOOLTIP,
        formula_error=strings.FORMULA_STATUS_ERROR,
        calibrations=strings.PROTOCOL_CALIBRATIONS_HEADING,
        calibrations_empty=strings.PROTOCOL_CALIBRATIONS_EMPTY,
        calibration=strings.PROTOCOL_CALIBRATION,
        stale=strings.CALIBRATION_STALE,
        target=strings.CALIBRATION_TARGET.rstrip(":"),
        regressors=strings.CALIBRATION_REGRESSORS.rstrip(":"),
        intercept=strings.CALIBRATION_INTERCEPT,
        yes=strings.PROTOCOL_YES,
        no=strings.PROTOCOL_NO,
        time_range=strings.PROTOCOL_TIME_RANGE,
        whole_record=strings.CALIBRATION_WHOLE,
        fitted_at=strings.PROTOCOL_FITTED_AT,
        equation=strings.CALIBRATION_EQUATION.rstrip(":"),
        coefficients=strings.PROTOCOL_COEFFICIENTS,
        coefficient=strings.CALIBRATION_COEFFICIENT_COLUMNS[0],
        value=strings.CALIBRATION_COEFFICIENT_COLUMNS[1],
        std_error=strings.CALIBRATION_COEFFICIENT_COLUMNS[2],
        ci_low=strings.CALIBRATION_COEFFICIENT_COLUMNS[3],
        ci_high=strings.CALIBRATION_COEFFICIENT_COLUMNS[4],
        vif=strings.CALIBRATION_COEFFICIENT_COLUMNS[5],
        intercept_name=strings.CALIBRATION_INTERCEPT_NAME,
        statistics=strings.PROTOCOL_STATISTICS,
        r_squared=strings.CALIBRATION_R2,
        r_squared_uncentered=strings.CALIBRATION_R2_UNCENTERED,
        adj_r_squared=strings.CALIBRATION_ADJ_R2,
        residual_std=strings.CALIBRATION_RESIDUAL_STD,
        max_abs_residual=strings.CALIBRATION_MAX_RESIDUAL,
        reduced_error=strings.CALIBRATION_REDUCED_ERROR,
        condition_number=strings.CALIBRATION_CONDITION,
        n_used=strings.CALIBRATION_N_USED,
        n_dropped=strings.CALIBRATION_N_DROPPED,
        warnings=strings.PROTOCOL_WARNINGS,
        warning_texts={
            code.value: strings.CALIBRATION_WARNING_TEXTS[code.value] for code in CalibrationWarning
        },
    )


def parameter_label(project: Project, name: str) -> str:
    """`name, unit`, or the name alone if it has no unit."""
    param = project.parameters.get(name)
    return f"{name}, {param.unit}" if param is not None and param.unit else name


def protocol_calibrations(
    project: Project, working: WorkingData, results: Sequence[CalibrationResult]
) -> list[ProtocolCalibration]:
    """`results` with their residual and measured-vs-fitted plots, drawn off screen from `working`.

    A result that cannot be evaluated on the working data any more (a parameter was removed) goes in without
    plots.
    """
    plots = CalibrationPlots()
    items: list[ProtocolCalibration] = []
    try:
        for result in results:
            try:
                values = fitted_values(result, working)
            except GradError:
                items.append(ProtocolCalibration(result))
                continue
            plots.set_values(values, parameter_label(project, result.target), project.meta.clock_time)
            images = tuple(ProtocolImage(caption, png) for caption, png in plots.render_pngs())
            items.append(ProtocolCalibration(result, images))
    finally:
        plots.deleteLater()
    return items
