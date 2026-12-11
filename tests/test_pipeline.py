from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

import numpy as np
import pandas as pd
import pytest

from grad.core import pipeline
from grad.core.errors import OperationError, TimeBaseError
from grad.core.operations import (
    Crop,
    CutMode,
    CutRange,
    Interpolate,
    InterpolationMethod,
    Operation,
    ShiftSamples,
    Statistic,
    ZeroOffset,
)
from grad.core.pipeline import MAX_CACHED_STATES, WorkingData, compute
from grad.core.project import Project, ProjectMeta

if TYPE_CHECKING:
    from conftest import FlightDataFactory, SyntheticFlight

ODD_NAMES = {"load": "Нагрузка, кН", "bridge_1": "Мост 1.T", "bridge_2": "bridge 2 (raw).v"}


def make_flight(factory: "FlightDataFactory") -> "SyntheticFlight":
    return factory(fs=64.0, duration=4.0, names=ODD_NAMES, nan_gaps=[(1.0, 1.25)], nan_channels=["bridge_1"])


def make_project(flight: "SyntheticFlight") -> Project:
    return Project(flight.data, ProjectMeta(time_column=flight.time, sample_rate_hz=flight.fs))


def assert_same(a: WorkingData, b: WorkingData) -> None:
    """Bit-exact equality of two working data results."""
    pd.testing.assert_frame_equal(a.df, b.df, check_exact=True)
    assert a.time.view(np.uint64).tolist() == b.time.view(np.uint64).tolist()
    assert a.log == b.log


#: Every kind of operation, valid on `make_flight` data in this order.
SEQUENCE: list[Operation] = [
    ShiftSamples(["Мост 1.T", "bridge 2 (raw).v"], 3),
    ZeroOffset("bridge 2 (raw).v", 0.0, 0.5, Statistic.MEDIAN),
    Interpolate(["Мост 1.T"], InterpolationMethod.PCHIP),
    CutRange(2.0, 2.5, CutMode.SPLICE),
    Crop(0.25, 3.0),
    CutRange(0.5, 0.75),
    ShiftSamples(["Нагрузка, кН"], -2),
]


# --- results --------------------------------------------------------------------------------------------


def test_empty_journal_gives_the_raw_data(flight_data_factory: "FlightDataFactory") -> None:
    flight = make_flight(flight_data_factory)
    working = compute(make_project(flight))
    pd.testing.assert_frame_equal(working.df, flight.data, check_exact=True)
    assert working.time.tolist() == flight.data[flight.time].tolist()
    assert not working.time.flags.writeable
    assert working.log == ()


def test_raw_data_is_unchanged_after_any_sequence(flight_data_factory: "FlightDataFactory") -> None:
    flight = make_flight(flight_data_factory)
    snapshot = flight.data.copy(deep=True)
    project = make_project(flight)

    for op in SEQUENCE:
        project.apply(op)
        compute(project)
    for _ in range(3):
        project.undo()
        compute(project)
    project.redo()
    project.apply(Interpolate())
    working = compute(project)

    # Changing the working data must not reach the project or the cache either.
    working.df.loc[0, "Мост 1.T"] = 1e9
    working.df["noise"] = 0.0
    with pytest.raises(ValueError, match="read-only"):
        working.time[0] = -1.0

    pd.testing.assert_frame_equal(project.raw, snapshot, check_exact=True)
    pd.testing.assert_frame_equal(flight.data, snapshot, check_exact=True)
    assert compute(project).df.loc[0, "Мост 1.T"] != 1e9
    assert_same(compute(project), compute(Project(snapshot, project.meta, journal=project.journal)))


@pytest.mark.parametrize("op", SEQUENCE, ids=lambda op: op.kind)
def test_undo_restores_the_previous_output_exactly(
    flight_data_factory: "FlightDataFactory", op: Operation
) -> None:
    project = make_project(make_flight(flight_data_factory))
    project.apply(ShiftSamples(["noise"], 1))
    before = compute(project)

    project.apply(op)
    after = compute(project)
    assert len(after.log) == 2

    project.undo()
    assert_same(compute(project), before)
    project.redo()
    assert_same(compute(project), after)


def test_time_column_follows_the_time_axis(flight_data_factory: "FlightDataFactory") -> None:
    flight = make_flight(flight_data_factory)
    project = make_project(flight)
    project.apply(CutRange(1.0, 2.0, CutMode.SPLICE))
    working = compute(project)

    assert list(working.df.columns) == list(flight.data.columns)
    assert working.df[flight.time].tolist() == working.time.tolist()
    np.testing.assert_allclose(np.diff(working.time), 1 / 64, rtol=0, atol=1e-12)
    assert len(working.time) == 3 * 64


@pytest.mark.parametrize(
    "op", [ShiftSamples(["Time"], 1), ZeroOffset("Time", 0.0, 1.0), Interpolate(["Time", "noise"])]
)
def test_operations_cannot_target_the_time_column(
    flight_data_factory: "FlightDataFactory", op: Operation
) -> None:
    project = make_project(make_flight(flight_data_factory))
    with pytest.raises(OperationError, match="'Time' is the time column"):
        project.apply(op)
    assert project.journal == ()


def test_interpolating_everything_leaves_time_alone(flight_data_factory: "FlightDataFactory") -> None:
    flight = make_flight(flight_data_factory)
    project = make_project(flight)
    project.apply(Interpolate())
    working = compute(project)
    assert not working.df.isna().any().any()
    assert working.df[flight.time].tolist() == flight.data[flight.time].tolist()


def test_project_without_time_column_uses_the_sample_rate() -> None:
    data = pd.DataFrame({"Мост 1.T": np.arange(12.0), "b c.d": np.arange(12.0) * 2})
    project = Project(data, ProjectMeta(sample_rate_hz=4.0))
    assert compute(project).time.tolist() == (np.arange(12) / 4.0).tolist()

    project.apply(Crop(1.0, 2.0))
    working = compute(project)
    assert working.time.tolist() == [1.0, 1.25, 1.5, 1.75]  # time stamps are kept, not restarted at zero
    assert list(working.df.columns) == ["Мост 1.T", "b c.d"]
    assert working.df["Мост 1.T"].tolist() == [4.0, 5.0, 6.0, 7.0]

    project.apply(CutRange(1.25, 1.5))
    assert compute(project).time.tolist() == [1.0, 1.5, 1.75]


def test_no_time_base() -> None:
    project = Project(pd.DataFrame({"a": [1.0, 2.0]}))
    with pytest.raises(TimeBaseError):
        compute(project)
    with pytest.raises(TimeBaseError):
        project.apply(ShiftSamples(["a"], 1))
    assert project.journal == ()


def test_more_columns_than_rows() -> None:
    names = ["Time", *(f"канал {i}.x" for i in range(11))]
    data = pd.DataFrame(np.arange(36.0).reshape(3, 12), columns=names)
    data["Time"] = [0.0, 0.5, 1.0]
    data.loc[1, "канал 2.x"] = np.nan
    project = Project(data, ProjectMeta(time_column="Time"))
    project.apply(Interpolate())
    project.apply(ShiftSamples(["канал 0.x"], 2))
    project.apply(CutRange(0.5, 1.0, CutMode.SPLICE))
    working = compute(project)
    assert working.time.tolist() == [0.0, 0.5]
    assert working.df["канал 0.x"].tolist() == [25.0, 25.0]
    assert working.df["канал 2.x"].tolist() == [3.0, 27.0]


def test_log_lists_the_operations_in_order(flight_data_factory: "FlightDataFactory") -> None:
    project = make_project(make_flight(flight_data_factory))
    for op in SEQUENCE:
        project.apply(op)
    log = compute(project).log
    assert log == tuple(op.describe() for op in project.journal)
    assert log[1].startswith("Вычитание медианы «bridge 2 (raw).v» на участке [0; 0.5) с: ")


def test_failing_journal_operation_is_reported_with_its_place(
    flight_data_factory: "FlightDataFactory",
) -> None:
    flight = make_flight(flight_data_factory)
    journal = [Crop(0.0, 1.0), ShiftSamples(["Мост 1.T"], 64), ShiftSamples(["noise"], 1)]
    project = Project(flight.data, ProjectMeta(time_column=flight.time), journal=journal)
    with pytest.raises(
        OperationError, match=r"Journal operation 2 of 3 \(shift_samples\) cannot be applied: .*64 rows"
    ):
        compute(project)


# --- caching --------------------------------------------------------------------------------------------

CALLS: list[int] = []


@dataclass(frozen=True, slots=True)
class Mark(Operation):
    """Counts how often it is applied."""

    tag: int
    kind: ClassVar[str] = "test_mark"

    def apply(self, df: pd.DataFrame, time: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
        CALLS.append(self.tag)
        return df, time

    def describe(self) -> str:
        return f"метка {self.tag}"


@pytest.fixture
def calls() -> Iterator[list[int]]:
    CALLS.clear()
    yield CALLS
    CALLS.clear()


def test_undo_redo_and_append_reuse_cached_results(
    flight_data_factory: "FlightDataFactory", calls: list[int]
) -> None:
    project = make_project(make_flight(flight_data_factory))
    for tag in (1, 2, 3):
        project.apply(Mark(tag))
        compute(project)
    assert calls == [1, 2, 3]  # each append applies only the new operation

    project.undo()
    compute(project)
    project.redo()
    compute(project)
    project.undo()
    project.apply(Mark(4))
    compute(project)
    assert calls == [1, 2, 3, 4]
    assert compute(project).log == ("метка 1", "метка 2", "метка 4")


def test_cache_is_bounded_and_follows_the_undo_line(
    flight_data_factory: "FlightDataFactory", calls: list[int]
) -> None:
    project = make_project(make_flight(flight_data_factory))
    for tag in range(20):
        project.apply(Mark(tag))
    assert calls == list(range(20))
    states = pipeline._caches[project].states
    assert len(states) <= MAX_CACHED_STATES

    project.undo()
    project.undo()
    compute(project)
    project.apply(Mark(99))
    compute(project)
    assert calls == [*range(20), 99]
    # The undone operations are off the new journal's line, so their results are dropped.
    states = pipeline._caches[project].states
    assert all(Mark(18) not in key for key in states)
    assert len(states) <= MAX_CACHED_STATES


def test_changing_the_time_base_recomputes(calls: list[int]) -> None:
    project = Project(pd.DataFrame({"a": [1.0, 2.0, 3.0]}), ProjectMeta(sample_rate_hz=1.0))
    project.apply(Mark(1))
    assert compute(project).time.tolist() == [0.0, 1.0, 2.0]
    project.update_meta(sample_rate_hz=2.0)
    assert compute(project).time.tolist() == [0.0, 0.5, 1.0]
    assert calls == [1, 1]
