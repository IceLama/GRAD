import json
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest
from scipy import stats

from grad.core.calibration import (
    CONDITION_NUMBER_LIMIT,
    MIN_POINTS,
    VIF_LIMIT,
    CalibrationResult,
    CalibrationWarning,
    Coefficient,
    Provenance,
    fit,
    fitted_values,
    format_equation,
    format_expression,
)
from grad.core.errors import CalibrationError, GradError
from grad.core.operations import Crop
from grad.core.pipeline import WorkingData, compute
from grad.core.project import Project, ProjectMeta

if TYPE_CHECKING:
    from conftest import FlightDataFactory, SyntheticFlight

ODD_NAMES = {"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge 2 (raw).v"}


def frame(**columns: Any) -> pd.DataFrame:
    return pd.DataFrame({name: np.asarray(values, dtype=np.float64) for name, values in columns.items()})


def flight_project(flight: "SyntheticFlight", **meta: Any) -> Project:
    return Project(flight.data, ProjectMeta(time_column=flight.time, **meta))


def fit_project(project: Project, target: str, regressors: list[str], **options: Any) -> CalibrationResult:
    return fit(compute(project), target, regressors, provenance=Provenance.of(project), **options)


def reference_ols(y: np.ndarray, x: np.ndarray, intercept: bool) -> dict[str, Any]:
    """OLS statistics computed directly with numpy, to check the statsmodels-based fit against."""
    design = np.column_stack([x, np.ones(len(y))]) if intercept else x
    n, k = design.shape
    beta, *_ = np.linalg.lstsq(design, y, rcond=None)
    residual = y - design @ beta
    ssr = float(residual @ residual)
    sst = float(((y - y.mean()) ** 2).sum()) if intercept else float((y**2).sum())
    r_squared = 1.0 - ssr / sst
    adj = 1.0 - (1.0 - r_squared) * ((n - 1) if intercept else n) / (n - k)
    sigma2 = ssr / (n - k)
    std_errors = np.sqrt(np.diag(sigma2 * np.linalg.inv(design.T @ design)))
    t_crit = stats.t.ppf(0.975, n - k)
    scaled = design / np.linalg.norm(design, axis=0)
    return {
        "beta": beta,
        "std_errors": std_errors,
        "ci": np.column_stack([beta - t_crit * std_errors, beta + t_crit * std_errors]),
        "r_squared": r_squared,
        "adj_r_squared": adj,
        "residual_std": math.sqrt(sigma2),
        "max_abs_residual": float(np.max(np.abs(residual))),
        "reduced_error_pct": 100.0 * float(np.max(np.abs(residual))) / float(np.ptp(y)),
        "condition_number": float(np.linalg.cond(scaled)),
    }


def reference_vif(x: np.ndarray) -> list[float]:
    centered = x - x.mean(axis=0)
    result = []
    for j in range(x.shape[1]):
        others = np.delete(centered, j, axis=1)
        beta, *_ = np.linalg.lstsq(others, centered[:, j], rcond=None)
        residual = centered[:, j] - others @ beta
        r_squared = 1.0 - float(residual @ residual) / float(centered[:, j] @ centered[:, j])
        result.append(1.0 / (1.0 - r_squared))
    return result


def make_result(**changes: Any) -> CalibrationResult:
    values: dict[str, Any] = {
        "target": "Мост 1.T",
        "regressors": ("Нагрузка, кН",),
        "intercept": True,
        "t_range": (36000.0, 36060.5),
        "coefficients": (
            Coefficient("Нагрузка, кН", 0.00200012345, 1.5e-7, (0.0020000, 0.0020003)),
            Coefficient(None, -0.0499731, 1.2e-4, (-0.0502, -0.0497)),
        ),
        "r_squared": 0.9991,
        "adj_r_squared": 0.9990,
        "residual_std": 0.0101,
        "max_abs_residual": 0.0402,
        "reduced_error_pct": 2.01,
        "condition_number": 2.83,
        "n_used": 3828,
        "n_dropped": 12,
        "warnings": (),
        "timestamp": datetime(2026, 12, 11, 1, 30, 15, 123456, tzinfo=UTC),
        "provenance": Provenance(3, ("полёт 1.csv", "полёт 1 (часть 2).csv")),
    }
    values.update(changes)
    return CalibrationResult(**values)


# --- recovering known coefficients ----------------------------------------------------------------------


def test_fit_recovers_the_synthetic_bridges(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=64.0, duration=60.0)
    project = flight_project(flight)
    for bridge, truth in flight.bridges.items():
        result = fit_project(project, bridge, [flight.load])
        gain, offset = result.coefficient(flight.load), result.intercept_coefficient
        assert offset is not None
        assert gain.value == pytest.approx(truth.gain, rel=1e-3)
        assert offset.value == pytest.approx(truth.offset, abs=1e-3)
        assert gain.ci95[0] < truth.gain < gain.ci95[1]
        assert offset.ci95[0] < truth.offset < offset.ci95[1]
        assert result.residual_std == pytest.approx(truth.noise_std, rel=0.05)
        assert result.r_squared > 0.999
        assert (result.n_used, result.n_dropped) == (3840, 0)
        assert result.warnings == ()
        assert result.vif == {}
        assert gain.vif is None and offset.vif is None


def test_fit_recovers_the_inverse_calibration(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(bridge_noise_std=1e-4)
    project = flight_project(flight)
    bridge = flight.bridge_columns[0]
    truth = flight.bridges[bridge]
    result = fit_project(project, flight.load, [bridge])
    assert result.coefficient(bridge).value == pytest.approx(1.0 / truth.gain, rel=1e-4)
    assert result.intercept_coefficient is not None
    assert result.intercept_coefficient.value == pytest.approx(-truth.offset / truth.gain, abs=0.05)


def test_fit_recovers_two_regressors(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(sine_hz=0.7, noise_std=1.0)
    project = flight_project(flight)
    project.add_formula("y", "3 * sine + 0.002 * load + 0.01 * noise + 1.5")
    result = fit_project(project, "y", ["sine", "load"])
    assert result.coefficient("sine").value == pytest.approx(3.0, rel=1e-3)
    assert result.coefficient("load").value == pytest.approx(0.002, rel=1e-3)
    assert result.intercept_coefficient is not None
    assert result.intercept_coefficient.value == pytest.approx(1.5, abs=1e-3)
    assert set(result.vif) == {"sine", "load"}
    assert all(1.0 <= vif < 1.1 for vif in result.vif.values())
    assert result.warnings == ()


def test_fit_is_exact_on_noise_free_data(flight_data_factory: "FlightDataFactory") -> None:
    project = flight_project(flight_data_factory(sine_hz=0.3))
    project.add_formula("y", "-1.25 * sine + 4e-3 * load - 7")
    result = fit_project(project, "y", ["sine", "load"])
    assert [c.value for c in result.coefficients] == pytest.approx([-1.25, 4e-3, -7.0], rel=1e-10)
    assert result.r_squared == pytest.approx(1.0)
    assert result.max_abs_residual < 1e-9


# --- statistics against numpy ---------------------------------------------------------------------------


@pytest.mark.parametrize("intercept", [True, False])
def test_statistics_match_a_direct_numpy_computation(
    flight_data_factory: "FlightDataFactory", intercept: bool
) -> None:
    flight = flight_data_factory(sine_hz=0.4, bridge_noise_std=0.05, nan_gaps=[(5.0, 7.5)])
    project = flight_project(flight)
    target, regressors = flight.bridge_columns[0], [flight.load, "sine"]
    result = fit_project(project, target, regressors, t_range=(2.0, 50.0), intercept=intercept)

    data = flight.data
    rows = (data[flight.time] >= 2.0) & (data[flight.time] < 50.0)
    used = rows & data[[target, *regressors]].notna().all(axis=1)
    y = data.loc[used, target].to_numpy()
    x = data.loc[used, regressors].to_numpy()
    expected = reference_ols(y, x, intercept)

    n_used, n_in_range = int(np.sum(used)), int(np.sum(rows))
    assert result.n_used == n_used
    assert result.n_dropped == n_in_range - n_used == 160
    assert [c.value for c in result.coefficients] == pytest.approx(expected["beta"], rel=1e-9)
    assert [c.std_error for c in result.coefficients] == pytest.approx(expected["std_errors"], rel=1e-9)
    assert [b for c in result.coefficients for b in c.ci95] == pytest.approx(expected["ci"].ravel(), rel=1e-9)
    for key in ("r_squared", "adj_r_squared", "residual_std", "max_abs_residual", "reduced_error_pct"):
        assert getattr(result, key) == pytest.approx(expected[key], rel=1e-9), key
    assert result.condition_number == pytest.approx(expected["condition_number"], rel=1e-9)
    assert list(result.vif.values()) == pytest.approx(reference_vif(x), rel=1e-9)
    assert result.r_squared_centered is intercept


def test_fit_without_intercept(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(bridge_offsets=(0.0, 0.0))
    project = flight_project(flight)
    bridge = flight.bridge_columns[0]
    result = fit_project(project, bridge, [flight.load], intercept=False)

    assert not result.intercept
    assert result.intercept_coefficient is None
    assert [c.name for c in result.coefficients] == [flight.load]
    assert result.coefficient(flight.load).value == pytest.approx(flight.bridges[bridge].gain, rel=1e-3)
    assert not result.r_squared_centered
    y = flight.data[bridge].to_numpy()
    x = flight.data[[flight.load]].to_numpy()
    assert result.r_squared == pytest.approx(reference_ols(y, x, intercept=False)["r_squared"], rel=1e-12)
    assert format_equation(result) == f"bridge_1 = {result.coefficients[0].value:.6g} * load"


def test_condition_number_does_not_depend_on_units(flight_data_factory: "FlightDataFactory") -> None:
    project = flight_project(flight_data_factory())
    project.add_formula("load_kN", "load / 1000")
    in_newtons = fit_project(project, "bridge_1", ["load"])
    in_kilonewtons = fit_project(project, "bridge_1", ["load_kN"])
    assert in_kilonewtons.condition_number == pytest.approx(in_newtons.condition_number, rel=1e-9)
    assert in_kilonewtons.coefficients[0].value == pytest.approx(1000 * in_newtons.coefficients[0].value)
    assert in_kilonewtons.r_squared == pytest.approx(in_newtons.r_squared, rel=1e-12)


# --- rows and ranges ------------------------------------------------------------------------------------


def test_fit_drops_and_counts_rows_with_nan(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=32.0, nan_gaps=[(10.0, 12.0), (30.0, 30.5)], nan_channels=["bridge_2"])
    project = flight_project(flight)
    with_gaps = fit_project(project, "bridge_2", ["load"])
    assert (with_gaps.n_used, with_gaps.n_dropped) == (1920 - 80, 80)
    in_range = fit_project(project, "bridge_2", ["load"], t_range=(5.0, 31.0))
    assert (in_range.n_used, in_range.n_dropped) == (26 * 32 - 80, 80)
    without = fit_project(project, "bridge_1", ["load"])
    assert (without.n_used, without.n_dropped) == (1920, 0)
    assert CalibrationWarning.INFINITE_VALUES not in with_gaps.warnings


def test_fit_drops_rows_with_inf_and_warns(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(load_levels=(0.0, 250.0, 500.0, 750.0))
    project = flight_project(flight)
    project.add_formula("мост с выбросами", "where(load == 250, 1 / (load - 250), bridge_1)")
    result = fit_project(project, "мост с выбросами", ["load"])
    assert result.n_dropped == int(np.sum(flight.data["load"] == 250.0)) == 960
    assert CalibrationWarning.INFINITE_VALUES in result.warnings
    assert result.coefficient("load").value == pytest.approx(flight.bridges["bridge_1"].gain, rel=1e-3)


def test_fit_uses_a_half_open_range_on_time_of_day(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=64.0, duration=30.0, t0=36000.0)
    project = flight_project(flight)
    result = fit_project(project, "bridge_1", ["load"], t_range=(36004.0, 36026.0))
    assert result.t_range == (36004.0, 36026.0)
    assert result.n_used == 22 * 64
    assert fit_project(project, "bridge_1", ["load"]).t_range is None


def test_fit_on_uneven_time() -> None:
    time = [0.0, 0.1, 0.15, 1.0, 2.5, 2.6, 4.0, 7.0, 7.01, 9.0, 12.0, 20.0]
    x = np.arange(12.0)
    y = 3.0 * x + 1.0 + np.array([1, -1, 2, -2, 0, 1, -1, 0, 2, -2, 1, -1]) * 1e-3
    project = Project(frame(t=time, x=x, y=y), ProjectMeta(time_column="t"))
    result = fit_project(project, "y", ["x"], t_range=(0.1, 9.0))
    assert result.n_used == 8
    assert result.coefficient("x").value == pytest.approx(3.0, rel=1e-3)
    assert CalibrationWarning.TOO_FEW_POINTS in result.warnings


def test_fit_after_journal_operations_uses_the_working_data(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=32.0, duration=20.0)
    project = flight_project(flight, source_files=("полёт 1.csv",))
    before = fit_project(project, "bridge_1", ["load"])
    project.apply(Crop(0.0, 10.0))
    after = fit_project(project, "bridge_1", ["load"])
    assert (before.n_used, after.n_used) == (640, 320)
    assert before.provenance == Provenance(0, ("полёт 1.csv",))
    assert after.provenance == Provenance(1, ("полёт 1.csv",))


def test_fit_with_more_columns_than_rows() -> None:
    raw = frame(y=[1.0, 3.1, 4.9], x1=[0.0, 1.0, 2.0], x2=[5.0, 1.0, 4.0], x3=[1.0, 1.0, 2.0], x4=[0, 0, 0])
    project = Project(raw, ProjectMeta(sample_rate_hz=1.0))
    result = fit_project(project, "y", ["x1"])
    assert result.n_used == 3
    assert CalibrationWarning.TOO_FEW_POINTS in result.warnings
    with pytest.raises(CalibrationError, match="4 coefficient\\(s\\) needs at least 5"):
        fit_project(project, "y", ["x1", "x2", "x3"])


def test_fit_warns_about_too_few_points() -> None:
    x = np.arange(float(MIN_POINTS))
    y = 2.0 * x + 1.0 + np.tile([1e-3, -1e-3], MIN_POINTS // 2)
    project = Project(frame(x=x, y=y), ProjectMeta(sample_rate_hz=1.0))
    assert CalibrationWarning.TOO_FEW_POINTS not in fit_project(project, "y", ["x"]).warnings
    short = fit_project(project, "y", ["x"], t_range=(0.0, MIN_POINTS - 1.0))
    assert short.n_used == MIN_POINTS - 1
    assert short.warnings == (CalibrationWarning.TOO_FEW_POINTS,)


def test_fit_warns_about_multicollinearity(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory()
    project = flight_project(flight)
    result = fit_project(project, flight.load, list(flight.bridge_columns))
    assert CalibrationWarning.MULTICOLLINEARITY in result.warnings
    assert all(vif > VIF_LIMIT for vif in result.vif.values())


def test_condition_number_alone_triggers_the_multicollinearity_warning() -> None:
    # One regressor, so no VIF; time of day varies little against its mean, so it is nearly the intercept.
    time = 36000.0 + np.arange(100.0) / 10
    y = 0.5 * (time - 36000.0) + np.tile([1e-3, -1e-3], 50)
    project = Project(frame(t=time, y=y), ProjectMeta(time_column="t"))
    result = fit_project(project, "y", ["t"])
    assert result.condition_number > CONDITION_NUMBER_LIMIT
    assert result.vif == {}
    assert result.warnings == (CalibrationWarning.MULTICOLLINEARITY,)
    assert fit_project(project, "y", ["t"], intercept=False).condition_number == 1.0


def test_fit_with_odd_names_and_its_equation_as_a_formula(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(names=ODD_NAMES, nan_gaps=[(3.0, 4.0)])
    project = flight_project(flight)
    target, load = ODD_NAMES["bridge_1"], ODD_NAMES["load"]
    result = fit_project(project, target, [load])
    gain, offset = result.coefficients
    assert format_equation(result) == f"`Мост 1.T` = {gain.value:.6g} * `Нагрузка, кН` + {offset.value:.6g}"

    project.add_formula("Мост 1.T, расчёт", format_expression(result, sig=17))
    working = compute(project)
    expected = gain.value * working.df[load] + offset.value
    assert working.formula_errors == {}
    np.testing.assert_allclose(working.df["Мост 1.T, расчёт"], expected, rtol=1e-15)


# --- refused fits ---------------------------------------------------------------------------------------


@pytest.fixture
def working(flight_data_factory: "FlightDataFactory") -> WorkingData:
    project = flight_project(flight_data_factory(fs=16.0, duration=20.0))
    project.add_formula("сломанная", "нет_такого + load")
    project.add_formula("зависит от сломанной", "сломанная * 2")
    return compute(project)


def fit_working(working: WorkingData, target: Any, regressors: Any, **options: Any) -> CalibrationResult:
    return fit(working, target, regressors, provenance=Provenance(0), **options)


@pytest.mark.parametrize(
    ("target", "regressors", "message"),
    [
        ("bridge_1", [], "name at least one parameter"),
        ("bridge_1", "load", "list of parameter names"),
        ("bridge_1", ["load", "load"], "named more than once: 'load'"),
        ("bridge_1", ["load", ""], "non-empty parameter name"),
        ("", ["load"], "non-empty parameter name"),
        (None, ["load"], "non-empty parameter name"),
        ("load", ["load"], "both the target and a regressor"),
        ("нет такого", ["load"], "no parameter named 'нет такого'"),
        ("bridge_1", ["load", "нет.такого"], "no parameter named 'нет.такого'"),
        ("bridge_1", ["сломанная"], "'сломанная' has no values because its formula has an error"),
        ("зависит от сломанной", ["load"], "'зависит от сломанной' has no values"),
    ],
)
def test_fit_refuses_bad_names(working: WorkingData, target: Any, regressors: Any, message: str) -> None:
    with pytest.raises(CalibrationError, match=message) as info:
        fit_working(working, target, regressors)
    assert isinstance(info.value, GradError)


def test_fit_refuses_bad_arguments(working: WorkingData) -> None:
    with pytest.raises(CalibrationError, match="working data"):
        fit(working.df, "bridge_1", ["load"], provenance=Provenance(0))  # type: ignore[arg-type]
    with pytest.raises(CalibrationError, match="intercept flag"):
        fit_working(working, "bridge_1", ["load"], intercept=1)
    with pytest.raises(CalibrationError, match="provenance"):
        fit(working, "bridge_1", ["load"], provenance=None)  # type: ignore[arg-type]
    with pytest.raises(CalibrationError, match="must be before its end"):
        fit_working(working, "bridge_1", ["load"], t_range=(5.0, 1.0))


def test_fit_refuses_an_empty_range(working: WorkingData) -> None:
    with pytest.raises(CalibrationError, match=r"no samples in \[100, 200\) s"):
        fit_working(working, "bridge_1", ["load"], t_range=(100.0, 200.0))


def test_fit_refuses_too_few_usable_rows(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=4.0, duration=10.0, nan_gaps=[(0.0, 9.5)], nan_channels=["bridge_1"])
    project = flight_project(flight)
    with pytest.raises(CalibrationError, match="Only 2 of the 40 rows .* needs at least 3"):
        fit_project(project, "bridge_1", ["load"])
    with pytest.raises(CalibrationError, match="Only 0 of the 4 rows"):
        fit_project(project, "bridge_1", ["load"], t_range=(1.0, 2.0))


def test_fit_refuses_a_constant_target(
    working: WorkingData, flight_data_factory: "FlightDataFactory"
) -> None:
    project = flight_project(flight_data_factory())
    with pytest.raises(CalibrationError, match="'load' is constant \\(0\\)"):
        fit_project(project, "load", ["bridge_1"], t_range=(0.0, 5.0))


@pytest.mark.parametrize(
    ("formula", "intercept", "message"),
    [
        ("2 * bridge_1 + 1", True, "'bridge_1', 'x', the intercept are linearly dependent"),
        ("-3 * bridge_1", False, "'bridge_1', 'x' are linearly dependent"),
        ("bridge_1 + 5", False, "'bridge_1', 'x' differ only by constants"),
        (
            "bridge_1 * 0 + 3",
            True,
            "'x' is constant over the rows used in the whole record, so it cannot be told",
        ),
        (
            "bridge_1 * 0 + 3",
            False,
            "'x' is constant over the rows used in the whole record. Without an intercept",
        ),
        ("bridge_1 * 0", True, "'x' is 0 in every row used"),
    ],
)
def test_fit_refuses_exactly_collinear_regressors(
    flight_data_factory: "FlightDataFactory", formula: str, intercept: bool, message: str
) -> None:
    project = flight_project(flight_data_factory())
    project.add_formula("x", formula)
    with pytest.raises(CalibrationError, match=message):
        fit_project(project, "load", ["bridge_1", "x"], intercept=intercept)


def test_constant_regressor_without_intercept_alone_is_a_valid_fit() -> None:
    project = Project(frame(x=[2.0] * 12, y=np.arange(12.0)), ProjectMeta(sample_rate_hz=1.0))
    result = fit_project(project, "y", ["x"], intercept=False)
    assert result.coefficient("x").value == pytest.approx(5.5 / 2.0)


# --- equation -------------------------------------------------------------------------------------------


def test_format_equation_uses_significant_digits() -> None:
    result = make_result()
    assert format_equation(result) == "`Мост 1.T` = 0.00200012 * `Нагрузка, кН` - 0.0499731"
    assert format_equation(result, sig=3) == "`Мост 1.T` = 0.002 * `Нагрузка, кН` - 0.05"
    assert format_expression(result, sig=12) == "0.00200012345 * `Нагрузка, кН` - 0.0499731"


def test_format_equation_signs_and_magnitudes() -> None:
    result = make_result(
        target="y",
        regressors=("a", "b.c", "pi"),
        coefficients=(
            Coefficient("a", -1234567.89, 1.0, (-1234569.0, -1234566.0), vif=1.2),
            Coefficient("b.c", 0.0, 1.0, (-1.0, 1.0), vif=1.3),
            Coefficient("pi", 1.5e-12, 1e-13, (1.4e-12, 1.6e-12), vif=1.1),
            Coefficient(None, -7.0, 0.1, (-7.2, -6.8)),
        ),
    )
    assert format_equation(result) == "y = -1.23457e+06 * a + 0 * `b.c` + 1.5e-12 * `pi` - 7"


def test_format_equation_refuses_bad_digit_counts() -> None:
    for sig in (0, -1, 2.5, True, "6"):
        with pytest.raises(CalibrationError, match="Significant digits"):
            format_equation(make_result(), sig=sig)  # type: ignore[arg-type]


# --- result -----------------------------------------------------------------------------------------------


def test_result_records_when_the_fit_was_made(working: WorkingData) -> None:
    started = datetime.now(UTC)
    result = fit_working(working, "bridge_1", ["load"])
    assert started <= result.timestamp <= datetime.now(UTC)
    assert result.timestamp.tzinfo is not None


def test_result_round_trips_through_json() -> None:
    result = make_result(warnings=(CalibrationWarning.MULTICOLLINEARITY, "code from a newer GRAD"))
    text = json.dumps(result.to_dict(), ensure_ascii=False, allow_nan=False)
    loaded = CalibrationResult.from_dict(json.loads(text))
    assert loaded == result
    assert loaded.warnings == (CalibrationWarning.MULTICOLLINEARITY, "code from a newer GRAD")
    assert isinstance(loaded.warnings[0], CalibrationWarning)
    assert loaded.timestamp == datetime(2026, 12, 11, 1, 30, 15, 123456, tzinfo=UTC)


def test_fitted_result_round_trips_through_json(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(names=ODD_NAMES)
    project = flight_project(flight)
    result = fit_project(
        project, ODD_NAMES["load"], [ODD_NAMES["bridge_1"], ODD_NAMES["bridge_2"]], t_range=(1, 50)
    )
    text = json.dumps(result.to_dict(), ensure_ascii=False, allow_nan=False)
    assert CalibrationResult.from_dict(json.loads(text)) == result


def test_json_form() -> None:
    document = make_result(t_range=None).to_dict()
    assert document == {
        "target": "Мост 1.T",
        "regressors": ["Нагрузка, кН"],
        "intercept": True,
        "t_range": None,
        "coefficients": [
            {
                "name": "Нагрузка, кН",
                "value": 0.00200012345,
                "std_error": 1.5e-7,
                "ci95": [0.002, 0.0020003],
                "vif": None,
            },
            {"name": None, "value": -0.0499731, "std_error": 1.2e-4, "ci95": [-0.0502, -0.0497], "vif": None},
        ],
        "r_squared": 0.9991,
        "adj_r_squared": 0.9990,
        "residual_std": 0.0101,
        "max_abs_residual": 0.0402,
        "reduced_error_pct": 2.01,
        "condition_number": 2.83,
        "n_used": 3828,
        "n_dropped": 12,
        "warnings": [],
        "timestamp": "2026-12-11T01:30:15.123456+00:00",
        "provenance": {"journal_length": 3, "source_files": ["полёт 1.csv", "полёт 1 (часть 2).csv"]},
    }


def test_unknown_json_fields_are_kept() -> None:
    document = make_result().to_dict()
    document["model"] = {"kind": "ols", "robust": False}
    document["coefficients"][0]["t_value"] = 12.5
    document["provenance"]["formulas"] = {"y": "x + 1"}
    loaded = CalibrationResult.from_dict(document)
    assert loaded.extra == {"model": {"kind": "ols", "robust": False}}
    assert loaded.coefficients[0].extra == {"t_value": 12.5}
    assert loaded.provenance.extra == {"formulas": {"y": "x + 1"}}
    assert loaded.to_dict() == document
    document["model"]["robust"] = True
    assert loaded.extra["model"]["robust"] is False


def test_result_accessors() -> None:
    result = make_result()
    assert result.coefficient("Нагрузка, кН") is result.coefficients[0]
    assert result.intercept_coefficient is result.coefficients[1]
    with pytest.raises(CalibrationError, match="'нет' is not a regressor"):
        result.coefficient("нет")


def test_provenance_of_a_project(flight_data_factory: "FlightDataFactory") -> None:
    project = flight_project(flight_data_factory(duration=10.0), source_files=("a.csv", "б.txt"))
    assert Provenance.of(project) == Provenance(0, ("a.csv", "б.txt"))
    project.apply(Crop(1.0, 5.0))
    project.apply(Crop(2.0, 4.0))
    assert Provenance.of(project).journal_length == 2


def test_result_is_immutable() -> None:
    result = make_result()
    with pytest.raises(AttributeError):
        result.r_squared = 0.5  # type: ignore[misc]
    assert isinstance(result.regressors, tuple)
    assert isinstance(make_result(regressors=["Нагрузка, кН"]).regressors, tuple)


VALID_VIF = {"vif": 1.5}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"r_squared": math.nan}, "r_squared must be a finite number"),
        ({"condition_number": math.inf}, "condition_number must be a finite number"),
        ({"condition_number": 0.5}, "condition_number must be at least 1"),
        ({"residual_std": -1.0}, "residual_std must be at least 0"),
        ({"r_squared": "0.9"}, "r_squared must be a number"),
        ({"target": ""}, "target must be a non-empty"),
        ({"target": "Нагрузка, кН"}, "both the target and a regressor"),
        ({"regressors": ()}, "name at least one"),
        ({"intercept": 1}, "intercept flag"),
        ({"t_range": (5.0, 1.0)}, "must be before its end"),
        ({"intercept": False}, "coefficients are for 'Нагрузка, кН', the intercept, expected 'Нагрузка, кН'"),
        ({"n_used": 2}, "2 rows used cannot determine 2 coefficients"),
        ({"n_used": -1}, "rows used must be a non-negative"),
        ({"n_dropped": 1.0}, "rows dropped must be a non-negative"),
        ({"warnings": "too_few_points"}, "list of codes"),
        ({"warnings": (1,)}, "warnings must be strings"),
        ({"timestamp": datetime(2026, 12, 11)}, "time zone"),
        ({"timestamp": "2026-12-11T00:00:00+00:00"}, "time zone"),
        ({"provenance": {"journal_length": 0}}, "provenance must be a Provenance"),
        ({"extra": {"r_squared": 1.0}}, "reserved keys: r_squared"),
        ({"coefficients": ()}, "coefficients are for nothing"),
        ({"coefficients": "ab"}, "coefficients must be a list"),
        ({"coefficients": (1.0, 2.0)}, "every coefficient must be a Coefficient"),
    ],
)
def test_invalid_results_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(CalibrationError, match=message):
        make_result(**changes)


def test_vif_must_match_the_number_of_regressors() -> None:
    gain, offset = make_result().coefficients
    with pytest.raises(CalibrationError, match="cannot have a VIF in a fit with 1 regressor"):
        make_result(coefficients=(replace(gain, vif=1.5), offset))
    second = Coefficient("x", 1.0, 0.1, (0.8, 1.2))
    with pytest.raises(CalibrationError, match="'Нагрузка, кН' needs a VIF in a fit with 2 regressor"):
        make_result(regressors=("Нагрузка, кН", "x"), coefficients=(gain, replace(second, vif=2.0), offset))
    with pytest.raises(CalibrationError, match="intercept has no variance inflation factor"):
        replace(offset, vif=1.0)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"std_error": -1e-9}, "standard error must be at least 0"),
        ({"value": math.nan}, "value must be a finite number"),
        ({"ci95": (2.0, 1.0)}, "lower bound first"),
        ({"ci95": (1.0,)}, "pair of numbers"),
        ({"ci95": (1.0, math.inf)}, "finite"),
        ({"name": ""}, "non-empty parameter name"),
        ({"vif": -1.0}, "VIF must be at least 0"),
    ],
)
def test_invalid_coefficients_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(CalibrationError, match=message):
        Coefficient(**{"name": "x", "value": 1.0, "std_error": 0.1, "ci95": (0.8, 1.2), **changes})


def test_invalid_provenance_is_refused() -> None:
    with pytest.raises(CalibrationError, match="journal length"):
        Provenance(-1)
    with pytest.raises(CalibrationError, match="journal length"):
        Provenance(True)  # type: ignore[arg-type]
    with pytest.raises(CalibrationError, match="source files"):
        Provenance(0, "a.csv")  # type: ignore[arg-type]
    with pytest.raises(CalibrationError, match="source files"):
        Provenance(0, ("a.csv", 1))  # type: ignore[arg-type]


def _without(document: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in document.items() if k != key}


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda d: _without(d, "r_squared"), "Calibration: 'r_squared' is missing"),
        (lambda d: _without(d, "t_range"), "'t_range' is missing"),
        (lambda d: {**d, "coefficients": {}}, "'coefficients' must be a list"),
        (lambda d: {**d, "coefficients": [1.0, 2.0]}, "Coefficient must be a JSON object"),
        (
            lambda d: {**d, "coefficients": [_without(d["coefficients"][0], "value"), d["coefficients"][1]]},
            "'value' is missing",
        ),
        (lambda d: {**d, "timestamp": 5}, "'timestamp' must be a string"),
        (lambda d: {**d, "timestamp": "11.12.2026"}, "not an ISO 8601"),
        (lambda d: {**d, "timestamp": "2026-12-11T01:30:00"}, "time zone"),
        (lambda d: {**d, "provenance": []}, "Provenance must be a JSON object"),
        (lambda d: {**d, "provenance": {"source_files": []}}, "'journal_length' is missing"),
        (lambda d: {**d, "t_range": [1.0]}, "pair"),
        (lambda d: {**d, "regressors": ["Нагрузка, кН", "x"]}, "coefficients are for"),
        (lambda d: {**d, "n_used": 1.5}, "rows used"),
        (lambda d: ["not", "an", "object"], "Calibration must be a JSON object"),
    ],
)
def test_damaged_json_is_refused(damage: Any, message: str) -> None:
    with pytest.raises(CalibrationError, match=message):
        CalibrationResult.from_dict(damage(make_result().to_dict()))


def test_timestamp_keeps_its_time_zone() -> None:
    moscow = timezone(timedelta(hours=3))
    result = make_result(timestamp=datetime(2026, 12, 11, 4, 30, tzinfo=moscow))
    loaded = CalibrationResult.from_dict(result.to_dict())
    assert loaded.timestamp.utcoffset() == timedelta(hours=3)
    assert loaded == result


# --- fitted values ------------------------------------------------------------------------------------


def test_fitted_values_match_the_fit_residuals(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=32.0, duration=20.0, names=ODD_NAMES, nan_gaps=[(3.0, 4.0)])
    project = flight_project(flight)
    working = compute(project)
    result = fit(
        working,
        ODD_NAMES["bridge_1"],
        [ODD_NAMES["load"], ODD_NAMES["bridge_2"]],
        t_range=(1.0, 15.0),
        provenance=Provenance.of(project),
    )
    values = fitted_values(result, working)
    assert len(values) == result.n_used
    time = working.time
    expected_time = time[(time >= 1.0) & (time < 15.0) & ~((time >= 3.0) & (time < 4.0))]
    assert values.time.tolist() == expected_time.tolist()
    assert (
        values.measured.tolist()
        == working.df[ODD_NAMES["bridge_1"]].to_numpy()[np.isin(time, expected_time)].tolist()
    )
    assert (values.residual == values.measured - values.fitted).all()
    assert float(np.max(np.abs(values.residual))) == pytest.approx(result.max_abs_residual, rel=1e-9)
    dof = result.n_used - len(result.coefficients)
    assert math.sqrt(float(values.residual @ values.residual) / dof) == pytest.approx(
        result.residual_std, rel=1e-9
    )


def test_fitted_values_without_intercept_and_on_uneven_time() -> None:
    time = [0.0, 0.1, 0.15, 1.0, 2.5, 2.6, 4.0, 7.0, 7.01, 9.0, 12.0, 20.0]
    x = np.arange(12.0)
    y = 3.0 * x + np.array([1, -1, 2, -2, 0, 1, -1, 0, 2, -2, 1, -1]) * 1e-3
    project = Project(frame(t=time, x=x, y=y), ProjectMeta(time_column="t"))
    working = compute(project)
    result = fit_project(project, "y", ["x"], intercept=False)
    values = fitted_values(result, working)
    assert values.fitted.tolist() == (result.coefficient("x").value * x).tolist()
    assert values.time.tolist() == time


def test_fitted_values_on_changed_data_and_errors(flight_data_factory: "FlightDataFactory") -> None:
    flight = flight_data_factory(fs=16.0, duration=10.0)
    project = flight_project(flight)
    result = fit_project(project, "bridge_1", ["load"], t_range=(2.0, 8.0))
    project.apply(Crop(0.0, 5.0))
    shorter = fitted_values(result, compute(project))
    assert shorter.time.min() >= 2.0 and shorter.time.max() < 5.0
    project.apply(Crop(0.0, 1.0))
    with pytest.raises(CalibrationError, match="No row in"):
        fitted_values(result, compute(project))
    other = Project(frame(t=[0.0, 1.0], z=[1.0, 2.0]), ProjectMeta(time_column="t"))
    with pytest.raises(CalibrationError, match="no parameter named 'bridge_1'"):
        fitted_values(result, compute(other))
    with pytest.raises(CalibrationError, match="calibration result"):
        fitted_values("result", compute(other))  # type: ignore[arg-type]
    with pytest.raises(CalibrationError, match="working data"):
        fitted_values(result, project)  # type: ignore[arg-type]


def test_fitted_values_skip_nan_and_inf_rows() -> None:
    x = np.array([0.0, 1.0, np.nan, 3.0, 4.0, np.inf, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0])
    y = 2.0 * np.nan_to_num(x, posinf=0.0) + 1.0 + np.tile([1e-3, -1e-3], 6)
    project = Project(frame(x=x, y=y), ProjectMeta(sample_rate_hz=2.0))
    result = fit_project(project, "y", ["x"])
    values = fitted_values(result, compute(project))
    assert len(values) == 10 == result.n_used
    assert values.time.tolist() == [0.0, 0.5, 1.5, 2.0, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5]
