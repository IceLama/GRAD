"""Calibration: least squares fit of one parameter on others, and the result that the project keeps.

`fit` regresses a target parameter of the working data on one or more regressors by ordinary least squares
(statsmodels OLS), over a half-open time range `t1 <= t < t2` or the whole record. It returns a
`CalibrationResult`: the inputs, every coefficient with its standard error and 95% confidence interval, the
fit statistics, the diagnostics of multicollinearity, warnings, and the provenance of the data. A result is a
snapshot; later changes to the journal or formulas do not change it. `format_equation` writes it as formula
text.

A fit is refused with `CalibrationError` rather than returning meaningless numbers, so every number in a
result is finite and the result can be stored in project.json. The rules are described in
docs/architecture.md, "Calibration and analysis".
"""

import copy
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Self

import numpy as np

from grad.core.analysis import TimeRange, check_time_range, describe_range, range_mask
from grad.core.errors import CalibrationError
from grad.core.formulas import quote_name
from grad.core.pipeline import WorkingData

if TYPE_CHECKING:
    from grad.core.project import Project

#: Above this condition number (of the design matrix with unit-length columns) a fit warns of
#: multicollinearity.
CONDITION_NUMBER_LIMIT = 1e3
#: Above this variance inflation factor of any regressor a fit warns of multicollinearity.
VIF_LIMIT = 10.0
#: Below this number of used rows a fit warns that it has too few points.
MIN_POINTS = 10
#: Confidence level of the coefficient intervals.
CONFIDENCE = 0.95


class CalibrationWarning(StrEnum):
    """Something about a fit the user should know. Warnings never stop a fit."""

    MULTICOLLINEARITY = "multicollinearity"
    """The condition number is above `CONDITION_NUMBER_LIMIT` or a VIF is above `VIF_LIMIT`: the regressors
    (or a regressor and the intercept) move together, so the coefficients are poorly determined."""
    TOO_FEW_POINTS = "too_few_points"
    """Fewer than `MIN_POINTS` rows were used."""
    INFINITE_VALUES = "infinite_values"
    """Rows with ±inf in a used parameter were left out; that usually means a formula divided by zero."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --- validation helpers ---------------------------------------------------------------------------------


def _frozen_extra(extra: object, known: frozenset[str], owner: str) -> Mapping[str, Any]:
    """Deep-copy unknown JSON fields so later edits to the source cannot reach the result."""
    if not isinstance(extra, Mapping):
        raise CalibrationError(f"{owner}: extra fields must be a mapping, got {extra!r}.")
    clash = sorted(known & extra.keys())
    if clash:
        raise CalibrationError(f"{owner}: extra fields use reserved keys: {', '.join(clash)}.")
    return MappingProxyType(copy.deepcopy(dict(extra)))


def _finite(value: object, what: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CalibrationError(f"{what} must be a number, got {value!r}.")
    number = float(value)
    if not math.isfinite(number):
        raise CalibrationError(f"{what} must be a finite number, got {value!r}.")
    if minimum is not None and number < minimum:
        raise CalibrationError(f"{what} must be at least {minimum:g}, got {number!r}.")
    return number


def _count(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CalibrationError(f"{what} must be a non-negative whole number, got {value!r}.")
    return value


def _name(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise CalibrationError(f"{what} must be a non-empty parameter name, got {value!r}.")
    return value


def _names(value: object, what: str) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise CalibrationError(f"{what} must be a list of parameter names, got {value!r}.")
    names = tuple(_name(name, what) for name in value)
    if not names:
        raise CalibrationError(f"{what}: name at least one parameter.")
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise CalibrationError(
            f"{what}: parameter(s) named more than once: {', '.join(map(repr, repeated))}."
        )
    return names


def _pair(value: object, what: str) -> tuple[float, float]:
    if isinstance(value, str) or not isinstance(value, Sequence) or len(value) != 2:
        raise CalibrationError(f"{what} must be a pair of numbers, got {value!r}.")
    low, high = (_finite(v, what) for v in value)
    if low > high:
        raise CalibrationError(f"{what} must have its lower bound first, got {value!r}.")
    return low, high


# --- provenance -----------------------------------------------------------------------------------------

#: Keys of the JSON form of `Provenance` that the dataclass owns.
PROVENANCE_KEYS: frozenset[str] = frozenset({"journal_length", "source_files"})


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where the data of a fit came from: the state of the project when it was fitted."""

    journal_length: int
    """Number of journal operations applied to the raw data."""
    source_files: tuple[str, ...] = ()
    """The project's source files."""
    extra: Mapping[str, Any] = field(default_factory=dict, hash=False)
    """Fields of the JSON form this GRAD does not know; kept for round trips."""

    def __post_init__(self) -> None:
        _count(self.journal_length, "Provenance: journal length")
        files = self.source_files
        if (
            isinstance(files, str)
            or not isinstance(files, Sequence)
            or not all(isinstance(f, str) for f in files)
        ):
            raise CalibrationError(f"Provenance: source files must be a list of strings, got {files!r}.")
        object.__setattr__(self, "source_files", tuple(files))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, PROVENANCE_KEYS, "Provenance"))

    @classmethod
    def of(cls, project: "Project") -> Self:
        """The provenance of data computed from `project` as it is now."""
        return cls(journal_length=len(project.journal), source_files=project.meta.source_files)

    def to_dict(self) -> dict[str, Any]:
        return {"journal_length": self.journal_length, "source_files": list(self.source_files), **self.extra}

    @classmethod
    def from_dict(cls, data: object) -> Self:
        """Rebuild a provenance from its JSON form. Raises `CalibrationError` if it is invalid."""
        obj = _object(data, "Provenance")
        return cls(
            journal_length=_required(obj, "journal_length", "Provenance"),
            source_files=_required(obj, "source_files", "Provenance"),
            extra={k: v for k, v in obj.items() if k not in PROVENANCE_KEYS},
        )


# --- result ---------------------------------------------------------------------------------------------

#: Keys of the JSON form of `Coefficient` that the dataclass owns.
COEFFICIENT_KEYS: frozenset[str] = frozenset({"name", "value", "std_error", "ci95", "vif"})


@dataclass(frozen=True, slots=True)
class Coefficient:
    """One coefficient of a fit: a regressor's factor, or the intercept."""

    name: str | None
    """The regressor; `None` for the intercept."""
    value: float
    std_error: float
    ci95: tuple[float, float]
    """95% confidence interval `(low, high)`."""
    vif: float | None = None
    """Variance inflation factor of the regressor, for fits with two or more regressors; `None` otherwise and
    for the intercept."""
    extra: Mapping[str, Any] = field(default_factory=dict, hash=False)
    """Fields of the JSON form this GRAD does not know; kept for round trips."""

    def __post_init__(self) -> None:
        label = "the intercept" if self.name is None else repr(_name(self.name, "Coefficient name"))
        what = f"Coefficient of {label}"
        object.__setattr__(self, "value", _finite(self.value, f"{what}: value"))
        object.__setattr__(self, "std_error", _finite(self.std_error, f"{what}: standard error", minimum=0.0))
        object.__setattr__(self, "ci95", _pair(self.ci95, f"{what}: confidence interval"))
        if self.vif is not None:
            if self.name is None:
                raise CalibrationError("The intercept has no variance inflation factor.")
            object.__setattr__(self, "vif", _finite(self.vif, f"{what}: VIF", minimum=0.0))
        object.__setattr__(self, "extra", _frozen_extra(self.extra, COEFFICIENT_KEYS, what))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "std_error": self.std_error,
            "ci95": list(self.ci95),
            "vif": self.vif,
            **self.extra,
        }

    @classmethod
    def from_dict(cls, data: object) -> Self:
        """Rebuild a coefficient from its JSON form. Raises `CalibrationError` if it is invalid."""
        obj = _object(data, "Coefficient")
        return cls(
            name=_required(obj, "name", "Coefficient"),
            value=_required(obj, "value", "Coefficient"),
            std_error=_required(obj, "std_error", "Coefficient"),
            ci95=_required(obj, "ci95", "Coefficient"),
            vif=obj.get("vif"),
            extra={k: v for k, v in obj.items() if k not in COEFFICIENT_KEYS},
        )


#: Keys of the JSON form of `CalibrationResult` that the dataclass owns.
RESULT_KEYS: frozenset[str] = frozenset(
    {
        "target",
        "regressors",
        "intercept",
        "t_range",
        "coefficients",
        "r_squared",
        "adj_r_squared",
        "residual_std",
        "max_abs_residual",
        "reduced_error_pct",
        "condition_number",
        "n_used",
        "n_dropped",
        "warnings",
        "timestamp",
        "provenance",
    }
)


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    """The result of `fit`: inputs, coefficients, statistics, diagnostics, warnings and provenance.

    Every number is finite. Immutable; `to_dict` and `from_dict` convert it to and from its project.json form.
    """

    target: str
    regressors: tuple[str, ...]
    intercept: bool
    """Whether the fit has an intercept (a constant term)."""
    t_range: TimeRange | None
    """The half-open time range `t1 <= t < t2` the fit used; `None` for the whole record."""
    coefficients: tuple[Coefficient, ...]
    """One per regressor, in the order of `regressors`, then the intercept, if any."""
    r_squared: float
    """R²: around the mean of the target with an intercept, around zero without one (`r_squared_centered`)."""
    adj_r_squared: float
    """R² adjusted for the number of coefficients, on the same basis as `r_squared`."""
    residual_std: float
    """Standard deviation of the residuals: `sqrt(sum(residual²) / (n_used - number of coefficients))`."""
    max_abs_residual: float
    """Largest absolute residual, in the unit of the target."""
    reduced_error_pct: float
    """`max_abs_residual` as a percentage of the target's range (max - min) over the used rows."""
    condition_number: float
    """Condition number of the design matrix with each column scaled to unit length; independent of units."""
    n_used: int
    """Rows in the range with a finite value in every used parameter."""
    n_dropped: int
    """Rows in the range left out for NaN or ±inf in a used parameter."""
    warnings: tuple[str, ...]
    """`CalibrationWarning` values; codes from a newer GRAD are kept as plain strings."""
    timestamp: datetime
    """When the fit was made; timezone-aware."""
    provenance: Provenance
    extra: Mapping[str, Any] = field(default_factory=dict, hash=False)
    """Fields of the JSON form this GRAD does not know; kept for round trips."""

    def __post_init__(self) -> None:
        target = _name(self.target, "Calibration target")
        regressors = _names(self.regressors, "Calibration regressors")
        if target in regressors:
            raise CalibrationError(f"Calibration: {target!r} cannot be both the target and a regressor.")
        object.__setattr__(self, "regressors", regressors)
        if not isinstance(self.intercept, bool):
            raise CalibrationError(
                f"Calibration: the intercept flag must be true or false, got {self.intercept!r}."
            )
        object.__setattr__(self, "t_range", check_time_range(self.t_range, CalibrationError))
        self._check_coefficients()
        for attr, minimum in (
            ("r_squared", None),
            ("adj_r_squared", None),
            ("residual_std", 0.0),
            ("max_abs_residual", 0.0),
            ("reduced_error_pct", 0.0),
            ("condition_number", 1.0),
        ):
            object.__setattr__(
                self, attr, _finite(getattr(self, attr), f"Calibration: {attr}", minimum=minimum)
            )
        n_used = _count(self.n_used, "Calibration: rows used")
        _count(self.n_dropped, "Calibration: rows dropped")
        if n_used <= len(self.coefficients):
            raise CalibrationError(
                f"Calibration: {n_used} rows used cannot determine {len(self.coefficients)} coefficients."
            )
        warnings = self.warnings
        if isinstance(warnings, str) or not isinstance(warnings, Sequence):
            raise CalibrationError(f"Calibration: warnings must be a list of codes, got {warnings!r}.")
        if not all(isinstance(code, str) for code in warnings):
            raise CalibrationError(f"Calibration: warnings must be strings, got {warnings!r}.")
        known = {member.value: member for member in CalibrationWarning}
        object.__setattr__(self, "warnings", tuple(known.get(code, code) for code in warnings))
        if not isinstance(self.timestamp, datetime) or self.timestamp.utcoffset() is None:
            raise CalibrationError(
                "Calibration: the time of the fit must be a datetime with a time zone, "
                f"got {self.timestamp!r}."
            )
        if not isinstance(self.provenance, Provenance):
            raise CalibrationError(f"Calibration: provenance must be a Provenance, got {self.provenance!r}.")
        object.__setattr__(self, "extra", _frozen_extra(self.extra, RESULT_KEYS, "Calibration"))

    def _check_coefficients(self) -> None:
        coefficients = self.coefficients
        if isinstance(coefficients, str) or not isinstance(coefficients, Sequence):
            raise CalibrationError(f"Calibration: coefficients must be a list, got {coefficients!r}.")
        coefficients = tuple(coefficients)
        if not all(isinstance(c, Coefficient) for c in coefficients):
            raise CalibrationError("Calibration: every coefficient must be a Coefficient.")
        expected: tuple[str | None, ...] = (*self.regressors, None) if self.intercept else self.regressors
        names = tuple(c.name for c in coefficients)
        if names != expected:
            raise CalibrationError(
                f"Calibration: coefficients are for {_terms(names)}, expected {_terms(expected)}."
            )
        with_vif = len(self.regressors) >= 2
        for c in coefficients:
            if c.name is not None and (c.vif is not None) != with_vif:
                need = "needs" if with_vif else "cannot have"
                raise CalibrationError(
                    f"Calibration: the coefficient of {c.name!r} {need} a VIF in a fit with "
                    f"{len(self.regressors)} regressor(s)."
                )
        object.__setattr__(self, "coefficients", coefficients)

    # --- read access ----------------------------------------------------------------------------------

    @property
    def r_squared_centered(self) -> bool:
        """True if R² is measured around the mean of the target (with an intercept), False if around zero."""
        return self.intercept

    @property
    def intercept_coefficient(self) -> Coefficient | None:
        """The intercept, or `None` for a fit without one."""
        return self.coefficients[-1] if self.intercept else None

    def coefficient(self, regressor: str) -> Coefficient:
        """The coefficient of `regressor`. Raises `CalibrationError` if it is not a regressor of this fit."""
        for c in self.coefficients:
            if c.name == regressor:
                return c
        raise CalibrationError(f"{regressor!r} is not a regressor of this calibration.")

    @property
    def vif(self) -> Mapping[str, float]:
        """Regressor -> variance inflation factor; empty for a fit with one regressor."""
        return MappingProxyType(
            {c.name: c.vif for c in self.coefficients if c.name is not None and c.vif is not None}
        )

    # --- JSON form ------------------------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """The JSON form kept in project.json."""
        return {
            "target": self.target,
            "regressors": list(self.regressors),
            "intercept": self.intercept,
            "t_range": list(self.t_range) if self.t_range is not None else None,
            "coefficients": [c.to_dict() for c in self.coefficients],
            "r_squared": self.r_squared,
            "adj_r_squared": self.adj_r_squared,
            "residual_std": self.residual_std,
            "max_abs_residual": self.max_abs_residual,
            "reduced_error_pct": self.reduced_error_pct,
            "condition_number": self.condition_number,
            "n_used": self.n_used,
            "n_dropped": self.n_dropped,
            "warnings": [str(code) for code in self.warnings],
            "timestamp": self.timestamp.isoformat(),
            "provenance": self.provenance.to_dict(),
            **self.extra,
        }

    @classmethod
    def from_dict(cls, data: object) -> Self:
        """Rebuild a result from its JSON form. Raises `CalibrationError` if it is invalid."""
        obj = _object(data, "Calibration")
        timestamp = _required(obj, "timestamp", "Calibration")
        if not isinstance(timestamp, str):
            raise CalibrationError(f"Calibration: 'timestamp' must be a string, got {timestamp!r}.")
        try:
            parsed = datetime.fromisoformat(timestamp)
        except ValueError:
            raise CalibrationError(
                f"Calibration: 'timestamp' is not an ISO 8601 date and time: {timestamp!r}."
            ) from None
        coefficients = _required(obj, "coefficients", "Calibration")
        if not isinstance(coefficients, list):
            raise CalibrationError(f"Calibration: 'coefficients' must be a list, got {coefficients!r}.")
        return cls(
            target=_required(obj, "target", "Calibration"),
            regressors=_required(obj, "regressors", "Calibration"),
            intercept=_required(obj, "intercept", "Calibration"),
            t_range=_required(obj, "t_range", "Calibration"),
            coefficients=tuple(Coefficient.from_dict(c) for c in coefficients),
            r_squared=_required(obj, "r_squared", "Calibration"),
            adj_r_squared=_required(obj, "adj_r_squared", "Calibration"),
            residual_std=_required(obj, "residual_std", "Calibration"),
            max_abs_residual=_required(obj, "max_abs_residual", "Calibration"),
            reduced_error_pct=_required(obj, "reduced_error_pct", "Calibration"),
            condition_number=_required(obj, "condition_number", "Calibration"),
            n_used=_required(obj, "n_used", "Calibration"),
            n_dropped=_required(obj, "n_dropped", "Calibration"),
            warnings=_required(obj, "warnings", "Calibration"),
            timestamp=parsed,
            provenance=Provenance.from_dict(_required(obj, "provenance", "Calibration")),
            extra={k: v for k, v in obj.items() if k not in RESULT_KEYS},
        )


def _object(data: object, owner: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise CalibrationError(f"{owner} must be a JSON object, got {data!r}.")
    return data


def _required(obj: Mapping[str, Any], key: str, owner: str) -> Any:
    if key not in obj:
        raise CalibrationError(f"{owner}: {key!r} is missing.")
    return obj[key]


def _terms(names: Sequence[str | None]) -> str:
    return ", ".join("the intercept" if name is None else repr(name) for name in names) or "nothing"


# --- fitting --------------------------------------------------------------------------------------------


def fit(
    working_data: WorkingData,
    target: str,
    regressors: Sequence[str],
    t_range: TimeRange | None = None,
    intercept: bool = True,
    *,
    provenance: Provenance,
) -> CalibrationResult:
    """Fit `target = sum(coefficient * regressor) [+ intercept]` by ordinary least squares.

    Uses the rows of `working_data` with `t1 <= time < t2` (every row if `t_range` is `None`) that have a
    finite value in the target and every regressor; the others are counted in `n_dropped`. `provenance` is the
    state of the project the working data was computed from, `Provenance.of(project)`.

    Raises `CalibrationError` if a name is unknown or repeated, the target is also a regressor, the range is
    invalid or has no samples, there are no more usable rows than coefficients, the target is constant, or the
    regressors (with the intercept, if any) are exactly collinear.
    """
    if not isinstance(working_data, WorkingData):
        raise CalibrationError(f"Expected the working data of a project, got {type(working_data).__name__}.")
    target, names = _check_names(working_data, target, regressors)
    if not isinstance(intercept, bool):
        raise CalibrationError(f"The intercept flag must be True or False, got {intercept!r}.")
    if not isinstance(provenance, Provenance):
        raise CalibrationError(f"Expected the provenance of the data, got {provenance!r}.")
    checked = check_time_range(t_range, CalibrationError)
    where = describe_range(checked)

    in_range = range_mask(working_data.time, checked)
    n_in_range = int(in_range.sum())
    if n_in_range == 0:
        raise CalibrationError(f"There are no samples in {where}.")
    df = working_data.df
    columns = [df[name].to_numpy(dtype=np.float64)[in_range] for name in (target, *names)]
    data = np.column_stack(columns)
    usable = np.isfinite(data).all(axis=1)
    had_inf = bool(np.isinf(data).any())
    n_used = int(usable.sum())
    n_terms = len(names) + intercept
    if n_used <= n_terms:
        raise CalibrationError(
            f"Only {n_used} of the {n_in_range} rows in {where} have a value in the target and every "
            f"regressor; a fit with {n_terms} coefficient(s) needs at least {n_terms + 1}."
        )
    y = data[usable, 0]
    x = data[usable, 1:]
    y_range = float(np.max(y) - np.min(y))
    if y_range == 0:
        raise CalibrationError(
            f"{target!r} is constant ({y[0]:.6g}) over the rows used in {where}; there is nothing to fit."
        )
    design = np.column_stack([x, np.ones(n_used)]) if intercept else x
    terms: tuple[str | None, ...] = (*names, None) if intercept else names
    condition_number = _condition_number(design, terms, where)
    vif = _vif(x, names, where) if len(names) >= 2 else None

    # statsmodels takes over a second to import, so it is loaded on the first fit, not with grad.core.
    from statsmodels.regression.linear_model import OLS

    model = OLS(y, design, hasconst=intercept).fit()
    params = np.asarray(model.params, dtype=np.float64)
    std_errors = np.asarray(model.bse, dtype=np.float64)
    intervals = np.asarray(model.conf_int(alpha=1.0 - CONFIDENCE), dtype=np.float64)
    max_abs_residual = float(np.max(np.abs(np.asarray(model.resid, dtype=np.float64))))

    warnings: list[CalibrationWarning] = []
    if condition_number > CONDITION_NUMBER_LIMIT or (vif is not None and float(np.max(vif)) > VIF_LIMIT):
        warnings.append(CalibrationWarning.MULTICOLLINEARITY)
    if n_used < MIN_POINTS:
        warnings.append(CalibrationWarning.TOO_FEW_POINTS)
    if had_inf:
        warnings.append(CalibrationWarning.INFINITE_VALUES)

    try:
        return CalibrationResult(
            target=target,
            regressors=names,
            intercept=intercept,
            t_range=checked,
            coefficients=tuple(
                Coefficient(
                    name=term,
                    value=float(params[i]),
                    std_error=float(std_errors[i]),
                    ci95=(float(intervals[i, 0]), float(intervals[i, 1])),
                    vif=float(vif[i]) if vif is not None and term is not None else None,
                )
                for i, term in enumerate(terms)
            ),
            r_squared=float(model.rsquared),
            adj_r_squared=float(model.rsquared_adj),
            residual_std=math.sqrt(float(model.mse_resid)),
            max_abs_residual=max_abs_residual,
            reduced_error_pct=100.0 * max_abs_residual / y_range,
            condition_number=condition_number,
            n_used=n_used,
            n_dropped=n_in_range - n_used,
            warnings=tuple(warnings),
            timestamp=_utc_now(),
            provenance=provenance,
        )
    except CalibrationError as exc:
        raise CalibrationError(
            f"The fit of {target!r} over {where} is numerically unstable and gave unusable numbers ({exc}). "
            "Leave out regressors that move together."
        ) from exc


def _check_names(
    working_data: WorkingData, target: object, regressors: object
) -> tuple[str, tuple[str, ...]]:
    checked_target = _name(target, "The target")
    names = _names(regressors, "Regressors")
    if checked_target in names:
        raise CalibrationError(f"{checked_target!r} cannot be both the target and a regressor.")
    for name in (checked_target, *names):
        if name in working_data.df.columns:
            continue
        error = working_data.formula_errors.get(name)
        if error is not None:
            raise CalibrationError(f"{name!r} has no values because its formula has an error: {error}")
        raise CalibrationError(f"There is no parameter named {name!r}.")
    return checked_target, names


def _dependent(matrix: np.ndarray, terms: Sequence[str | None]) -> tuple[np.ndarray, list[str | None]]:
    """Singular values of `matrix` and, if its columns are linearly dependent, the terms involved."""
    _, singular, vt = np.linalg.svd(matrix, full_matrices=False)
    tolerance = singular[0] * max(matrix.shape) * np.finfo(np.float64).eps
    if singular[-1] > tolerance:
        return singular, []
    null = np.abs(vt[-1])
    return singular, [term for term, weight in zip(terms, null, strict=True) if weight > 1e-6 * null.max()]


def _condition_number(design: np.ndarray, terms: Sequence[str | None], where: str) -> float:
    """Condition number of `design` with unit-length columns; raises if the columns are exactly collinear."""
    lengths = np.linalg.norm(design, axis=0)
    zero = [term for term, length in zip(terms, lengths, strict=True) if length == 0]
    if zero:
        raise CalibrationError(f"{_terms(zero)} is 0 in every row used in {where}; leave it out.")
    singular, dependent = _dependent(design / lengths, terms)
    if dependent:
        if len(dependent) == 2 and None in dependent:
            (name,) = (term for term in dependent if term is not None)
            raise CalibrationError(
                f"{name!r} is constant over the rows used in {where}, so it cannot be told apart from the "
                "intercept; leave it out."
            )
        raise CalibrationError(
            f"The regressors are exactly collinear over the rows used in {where}: {_terms(dependent)} are "
            "linearly dependent. Leave one of them out."
        )
    return float(singular[0] / singular[-1])


def _vif(x: np.ndarray, names: Sequence[str], where: str) -> np.ndarray:
    """Variance inflation factor of each column of `x`, from the columns with their means removed."""
    centered = x - x.mean(axis=0)
    spread = np.linalg.norm(centered, axis=0)
    constant = [name for name, value in zip(names, spread, strict=True) if value == 0]
    if constant:
        raise CalibrationError(
            f"{_terms(constant)} is constant over the rows used in {where}. Without an intercept a constant "
            "regressor acts as one; fit with an intercept and leave it out."
        )
    standardized = centered / spread
    _, dependent = _dependent(standardized, names)
    if dependent:
        raise CalibrationError(
            f"{_terms(dependent)} differ only by constants over the rows used in {where}, so their variance "
            "inflation factors are infinite. Fit with an intercept, or leave one of them out."
        )
    correlation = standardized.T @ standardized
    return np.diag(np.linalg.inv(correlation))


@dataclass(frozen=True, slots=True, eq=False)
class FitValues:
    """A calibration evaluated on working data: the rows a fit over the result's range would use."""

    time: np.ndarray
    measured: np.ndarray
    """The target's values."""
    fitted: np.ndarray
    """The equation's values: `sum(coefficient * regressor) [+ intercept]`."""
    residual: np.ndarray
    """`measured - fitted`."""

    def __len__(self) -> int:
        return len(self.time)


def fitted_values(result: CalibrationResult, working_data: WorkingData) -> FitValues:
    """Evaluate `result`'s equation on `working_data` over the result's range.

    Uses the rows with `t1 <= time < t2` (every row without a range) that have a finite value in the target
    and every regressor, as `fit` does; on the data the result was fitted on, the residuals match the fit's
    to rounding. Values are float64 and never rounded. Raises `CalibrationError` if a parameter has no values
    in the working data or no row of the range is usable.
    """
    if not isinstance(result, CalibrationResult):
        raise CalibrationError(f"Expected a calibration result, got {type(result).__name__}.")
    if not isinstance(working_data, WorkingData):
        raise CalibrationError(f"Expected the working data of a project, got {type(working_data).__name__}.")
    _check_names(working_data, result.target, result.regressors)
    where = describe_range(result.t_range)
    in_range = range_mask(working_data.time, result.t_range)
    df = working_data.df
    columns = [df[name].to_numpy(dtype=np.float64)[in_range] for name in (result.target, *result.regressors)]
    data = np.column_stack(columns) if columns[0].size else np.empty((0, len(columns)))
    usable = np.isfinite(data).all(axis=1)
    if not usable.any():
        raise CalibrationError(
            f"No row in {where} has a value in {result.target!r} and every regressor, so the calibration "
            "cannot be evaluated."
        )
    time = np.asarray(working_data.time, dtype=np.float64)[in_range][usable]
    measured = data[usable, 0]
    fitted = np.zeros(len(measured), dtype=np.float64)
    for index, name in enumerate(result.regressors, start=1):
        fitted += result.coefficient(name).value * data[usable, index]
    intercept = result.intercept_coefficient
    if intercept is not None:
        fitted += intercept.value
    return FitValues(time=time, measured=measured, fitted=fitted, residual=measured - fitted)


# --- equation -------------------------------------------------------------------------------------------


def format_expression(result: CalibrationResult, sig: int = 6) -> str:
    """The right-hand side of the fitted equation as formula text, e.g. `0.00200012 * load + 0.0499731`.

    Coefficients are written with `sig` significant digits (never a fixed number of decimals) and names are
    quoted as formulas quote them, so the text can define a derived parameter as it is.
    """
    if isinstance(sig, bool) or not isinstance(sig, int) or sig < 1:
        raise CalibrationError(f"Significant digits must be a whole number, at least 1, got {sig!r}.")
    text = ""
    for c in result.coefficients:
        magnitude = f"{abs(c.value):.{sig}g}"
        term = magnitude if c.name is None else f"{magnitude} * {quote_name(c.name)}"
        negative = c.value < 0
        if not text:
            text = f"-{term}" if negative else term
        else:
            text += f" {'-' if negative else '+'} {term}"
    return text


def format_equation(result: CalibrationResult, sig: int = 6) -> str:
    """The fitted equation, e.g. `` `Мост 1` = 0.00200012 * load + 0.0499731 ``; see `format_expression`."""
    return f"{quote_name(result.target)} = {format_expression(result, sig)}"
