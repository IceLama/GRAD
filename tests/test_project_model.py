import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from grad.core import errors
from grad.core.calibration import Provenance, fit
from grad.core.errors import GradError
from grad.core.loaders.csv import CsvOptions
from grad.core.operations import CutRange, ShiftSamples, ZeroOffset
from grad.core.project import Project, ProjectMeta
from grad.ui import strings
from grad.ui.project_model import ERROR_KINDS, ProjectModel, UserMessage, user_message
from grad.ui.protocol import protocol_text

if TYPE_CHECKING:
    from conftest import GradprojFactory


class Recorder:
    """Records the model's signals in order."""

    def __init__(self, model: ProjectModel) -> None:
        self.events: list[str] = []
        self.dirty: list[bool] = []
        self.messages: list[UserMessage] = []
        model.project_changed.connect(lambda: self.events.append("project"))
        model.file_changed.connect(lambda: self.events.append("file"))
        model.journal_changed.connect(lambda: self.events.append("journal"))
        model.data_changed.connect(lambda: self.events.append("data"))
        model.dirty_changed.connect(self._on_dirty)
        model.error.connect(self.messages.append)

    def _on_dirty(self, dirty: bool) -> None:
        self.events.append("dirty")
        self.dirty.append(dirty)

    def clear(self) -> None:
        self.events.clear()
        self.dirty.clear()
        self.messages.clear()


@pytest.fixture
def model(qtbot: QtBot) -> ProjectModel:
    return ProjectModel()


@pytest.fixture
def recorder(model: ProjectModel) -> Recorder:
    return Recorder(model)


def write_csv(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# --- opening --------------------------------------------------------------------------------------------


def test_starts_without_project(model: ProjectModel) -> None:
    assert model.project is None
    assert not model.has_project
    assert model.path is None
    assert not model.dirty
    assert model.working() is None
    assert model.journal_entries() == ()
    assert model.redo_entries() == ()
    assert model.undo_description() is None
    assert not model.can_undo and not model.can_redo


def test_open_generated_project(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    path = gradproj_factory(journal=[ShiftSamples(["Мост 1.T"], 2)])

    assert model.open(path)

    assert recorder.events == ["project", "file", "journal", "data"]
    assert recorder.messages == []
    assert model.path == path.absolute()
    assert model.display_name == "Полёт 12.gradproj"
    assert not model.dirty
    project = model.project
    assert project is not None
    assert list(project.parameters) == [
        "Time", "sine", "noise", "Нагрузка, кН", "Мост 1.T", "bridge 2 (raw).v", "Сумма мостов"
    ]  # fmt: skip
    working = model.working()
    assert working is not None
    assert "Сумма мостов" in working.df.columns
    assert model.journal_entries() == (project.journal[0].describe(),)


def test_working_data_is_cached_until_a_change(
    model: ProjectModel, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    first = model.working()
    assert model.working() is first

    assert model.apply(CutRange(1.0, 2.0))
    second = model.working()
    assert second is not first
    assert second is not None and first is not None
    assert len(second.time) < len(first.time)


@pytest.mark.parametrize("damage", ["missing", "not a zip", "unsupported version"])
def test_failed_open_keeps_the_current_project(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory", tmp_path: Path, damage: str
) -> None:
    good = gradproj_factory()
    model.open(good)
    current = model.project
    recorder.clear()

    bad = tmp_path / "плохой файл.gradproj"
    if damage == "not a zip":
        bad.write_bytes(b"not a zip at all")
    elif damage == "unsupported version":
        with zipfile.ZipFile(good) as source, zipfile.ZipFile(bad, "w") as target:
            for item in source.infolist():
                data = source.read(item)
                if item.filename == "project.json":
                    data = data.replace(b'"schema_version": 1', b'"schema_version": 999')
                target.writestr(item, data)

    assert not model.open(bad)

    assert model.project is current
    assert model.path == good.absolute()
    assert recorder.events == []
    [message] = recorder.messages
    assert message.title == strings.ERROR_OPEN.format("плохой файл.gradproj")
    assert "плохой файл.gradproj" in message.detail
    if damage == "unsupported version":
        assert message.text == strings.KIND_UNSUPPORTED_VERSION
    elif damage == "not a zip":
        assert message.text == strings.KIND_PROJECT_FILE


def test_set_project_none_closes(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    project = model.project
    assert project is not None
    model.apply(CutRange(1.0, 2.0))
    recorder.clear()

    model.close()

    assert model.project is None and model.path is None and not model.dirty
    assert recorder.events == ["project", "file", "journal", "data", "dirty"]
    assert recorder.dirty == [False]
    # The old project no longer reaches the model.
    project.undo()
    assert recorder.events == ["project", "file", "journal", "data", "dirty"]


# --- CSV ------------------------------------------------------------------------------------------------


def test_load_csv_makes_a_new_unsaved_project(
    model: ProjectModel, recorder: Recorder, tmp_path: Path
) -> None:
    path = write_csv(tmp_path / "запись 1.csv", "Время;Мост 1.T;p q\n0;1.5;-2\n0.5;2.5;\n1;3.5;4e3\n")

    preview = model.preview_csv(path, CsvOptions())
    assert preview is not None
    assert list(preview.columns) == ["Время", "Мост 1.T", "p q"]

    assert model.load_csv(path, CsvOptions(time_column="Время"))
    assert model.path is None
    assert model.dirty
    assert recorder.dirty == [True]
    assert model.display_name == strings.NEW_PROJECT_TITLED.format("запись 1")
    project = model.project
    assert project is not None
    np.testing.assert_array_equal(project.raw["p q"], [-2.0, np.nan, 4000.0])


def test_load_csv_errors_become_messages(model: ProjectModel, recorder: Recorder, tmp_path: Path) -> None:
    path = write_csv(tmp_path / "text.csv", "t;a\n0;1\n1;abc\n")
    numbers = write_csv(tmp_path / "numbers.csv", "t;a\n0;1\n1;2\n")

    assert not model.load_csv(path, CsvOptions(time_column="t"))
    assert not model.load_csv(numbers, CsvOptions())  # no time column and no sample rate
    assert model.preview_csv(tmp_path / "missing.csv", CsvOptions()) is None

    assert model.project is None
    assert [m.text for m in recorder.messages] == [
        strings.KIND_NON_NUMERIC,
        strings.KIND_TIME_BASE,
        strings.KIND_FILE,
    ]
    assert recorder.messages[0].title == strings.ERROR_LOAD_DATA.format("text.csv")
    assert "abc" in recorder.messages[0].detail


# --- journal --------------------------------------------------------------------------------------------


def test_apply_undo_redo_follow_the_journal(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    recorder.clear()
    shift = ShiftSamples(["Мост 1.T", "bridge 2 (raw).v"], 3)
    cut = CutRange(1.0, 1.5)

    assert model.apply(shift)
    assert recorder.events == ["journal", "data", "dirty"]
    assert recorder.dirty == [True]
    assert model.apply(cut)
    assert model.journal_entries() == (shift.describe(), cut.describe())
    assert model.undo_description() == cut.describe()

    recorder.clear()
    assert model.undo()
    assert recorder.events == ["journal", "data"]
    assert model.journal_entries() == (shift.describe(),)
    assert model.redo_entries() == (cut.describe(),)
    assert model.redo_description() == cut.describe()
    assert model.can_undo and model.can_redo

    assert model.redo()
    assert model.journal_entries() == (shift.describe(), cut.describe())
    assert model.redo_entries() == ()


def test_refused_operation_leaves_the_journal(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    recorder.clear()

    assert not model.apply(ShiftSamples(["нет такого"], 1))
    assert not model.undo()
    assert not model.redo()

    assert model.journal_entries() == ()
    assert recorder.events == []
    assert [m.title for m in recorder.messages] == [
        strings.ERROR_APPLY,
        strings.ERROR_UNDO,
        strings.ERROR_REDO,
    ]
    assert [m.text for m in recorder.messages] == [
        strings.KIND_OPERATION,
        strings.KIND_JOURNAL,
        strings.KIND_JOURNAL,
    ]
    assert "нет такого" in recorder.messages[0].detail


def test_apply_all_is_one_change_or_none(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    recorder.clear()
    ops = [ZeroOffset("Мост 1.T", 0.0, 1.0), ZeroOffset("bridge 2 (raw).v", 0.0, 1.0)]

    assert model.apply_all(ops)
    assert recorder.events == ["journal", "data", "dirty"]
    assert len(model.journal_entries()) == 2

    recorder.clear()
    assert not model.apply_all([ZeroOffset("Мост 1.T", 0.0, 1.0), ZeroOffset("нет такого", 0.0, 1.0)])
    assert len(model.journal_entries()) == 2
    assert recorder.events == []
    assert [m.title for m in recorder.messages] == [strings.ERROR_APPLY]
    assert "нет такого" in recorder.messages[0].detail


def test_calibration_changes_are_signalled(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    project, working = model.project, model.working()
    assert project is not None and working is not None
    changes: list[str] = []
    model.calibrations_changed.connect(lambda: changes.append("calibrations"))
    recorder.clear()
    result = fit(working, "Мост 1.T", ["bridge 2 (raw).v"], provenance=Provenance.of(project))

    project.add_calibration(result)
    assert changes == ["calibrations"]
    assert recorder.events == ["dirty"]  # the working data does not depend on calibrations
    project.remove_calibration(0)
    assert changes == ["calibrations", "calibrations"]

    model.close()
    assert changes == ["calibrations", "calibrations"]


def test_methods_need_a_project(model: ProjectModel) -> None:
    with pytest.raises(RuntimeError, match="No project"):
        model.apply(CutRange(0.0, 1.0))
    with pytest.raises(RuntimeError, match="No project"):
        model.apply_all([CutRange(0.0, 1.0)])
    with pytest.raises(RuntimeError, match="No project"):
        model.save_as("x.gradproj")


# --- saving ---------------------------------------------------------------------------------------------


def test_save_as_switches_the_file(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory", tmp_path: Path
) -> None:
    original = gradproj_factory()
    model.open(original)
    model.apply(CutRange(1.0, 2.0))
    before = original.read_bytes()
    recorder.clear()
    target = tmp_path / "копия проекта.gradproj"

    assert model.save_as(target)

    assert recorder.events == ["dirty", "file"]
    assert recorder.dirty == [False]
    assert model.path == target.absolute()
    assert model.display_name == "копия проекта.gradproj"
    assert original.read_bytes() == before
    # Later saves go to the new file.
    model.apply(CutRange(2.0, 2.5))
    assert model.save()
    reopened = ProjectModel()
    assert reopened.open(target)
    assert reopened.project is not None
    assert len(reopened.project.journal) == 2


def test_failed_save_keeps_file_and_dirty_flag(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory", tmp_path: Path
) -> None:
    path = gradproj_factory()
    model.open(path)
    model.apply(CutRange(1.0, 2.0))
    recorder.clear()

    assert not model.save_as(tmp_path / "нет папки" / "x.gradproj")

    assert model.path == path.absolute()
    assert model.dirty
    assert recorder.events == []
    [message] = recorder.messages
    assert message.text == strings.KIND_FILE
    assert message.title == strings.ERROR_SAVE.format("x.gradproj")


def test_save_without_file_is_a_programming_error(model: ProjectModel, tmp_path: Path) -> None:
    model.set_project(Project(pd.DataFrame({"a": [1.0, 2.0]}), ProjectMeta(sample_rate_hz=1.0)))
    with pytest.raises(RuntimeError, match="save_as"):
        model.save()


# --- export ---------------------------------------------------------------------------------------------


def test_export_writes_time_and_chosen_parameters(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory", tmp_path: Path
) -> None:
    model.open(gradproj_factory())
    target = tmp_path / "экспорт.csv"

    assert model.export_csv(target, ["Сумма мостов", "Нагрузка, кН"])

    header = target.read_text(encoding="utf-8-sig").splitlines()[0]
    assert header == "Time;Сумма мостов;Нагрузка, кН"
    assert not recorder.messages

    assert not model.export_csv(target, ["нет такого"])
    assert recorder.messages[-1].text == strings.KIND_EXPORT


def test_export_options_reach_the_file(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory", tmp_path: Path
) -> None:
    model.open(gradproj_factory())
    target = tmp_path / "участок.csv"
    assert model.export_csv(
        target, ["Нагрузка, кН"], delimiter=",", decimal=".", t_range=(1.0, 1.2), units_row=True
    )
    assert target.read_text(encoding="utf-8-sig").splitlines() == [
        'Time,"Нагрузка, кН"',
        "с,кН",
        "1.0,250.0",
        "1.0625,250.0",
        "1.125,250.0",
        "1.1875,500.0",
    ]
    assert not model.export_csv(target, None, delimiter=",", decimal=",")
    assert recorder.messages[-1].text == strings.KIND_EXPORT


# --- formulas, units, calibrations ----------------------------------------------------------------------


def test_formula_edits(model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory") -> None:
    model.open(gradproj_factory())
    project = model.project
    assert project is not None
    recorder.clear()

    assert model.add_formula("Разность", "`Мост 1.T` - `bridge 2 (raw).v`", "мВ")
    assert project.parameters["Разность"].unit == "мВ"
    assert "data" in recorder.events
    assert not model.add_formula("Разность", "1")  # taken
    assert recorder.messages[-1].title == strings.ERROR_FORMULA.format("Разность")
    assert recorder.messages[-1].text == strings.KIND_FORMULA

    assert model.edit_formula("Разность", "Разность.мостов", "`Мост 1.T` - 2 * `bridge 2 (raw).v`", "В")
    assert list(project.formulas) == ["Сумма мостов", "Разность.мостов"]
    assert project.formulas["Разность.мостов"].text == "`Мост 1.T` - 2 * `bridge 2 (raw).v`"
    assert project.parameters["Разность.мостов"].unit == "В"
    assert not model.edit_formula("Разность.мостов", "x", "x + 1", "")  # refers to itself: nothing changes
    assert list(project.formulas) == ["Сумма мостов", "Разность.мостов"]

    assert model.set_unit("sine", "В")
    assert project.parameters["sine"].unit == "В"
    assert not model.set_unit("нет такого", "В")
    assert recorder.messages[-1].title == strings.ERROR_UNIT.format("нет такого")

    assert model.remove_formula("Разность.мостов")
    assert not model.remove_formula("Разность.мостов")
    assert list(project.formulas) == ["Сумма мостов"]


def test_fit_and_saved_calibrations(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory"
) -> None:
    model.open(gradproj_factory())
    project, working = model.project, model.working()
    assert project is not None and working is not None
    recorder.clear()

    result = model.fit("Мост 1.T", ["Нагрузка, кН"], (0.5, 3.5), True)
    assert result is not None
    expected = fit(working, "Мост 1.T", ["Нагрузка, кН"], (0.5, 3.5), True, provenance=Provenance.of(project))
    assert result.coefficients == expected.coefficients
    assert model.is_current(result)

    assert model.fit("Мост 1.T", ["нет такого"], None, True) is None
    assert recorder.messages[-1].title == strings.ERROR_FIT
    assert recorder.messages[-1].text == strings.KIND_CALIBRATION

    assert model.add_calibration(result)
    assert project.calibrations == (result,)
    assert model.apply(ZeroOffset("Мост 1.T", 0.0, 1.0))
    assert not model.is_current(result)
    assert not model.remove_calibration(3)
    assert recorder.messages[-1].title == strings.ERROR_REMOVE_CALIBRATION
    assert model.remove_calibration(0)
    assert project.calibrations == ()
    model.close()
    assert not model.is_current(result)


def test_protocol_is_written(
    model: ProjectModel, recorder: Recorder, gradproj_factory: "GradprojFactory", tmp_path: Path
) -> None:
    model.open(gradproj_factory())
    target = tmp_path / "протокол.html"
    assert model.export_protocol(target, [], protocol_text(), sig=4)
    assert "<h1>" in target.read_text(encoding="utf-8")
    assert not model.export_protocol(tmp_path / "нет папки" / "p.html", [], protocol_text())
    assert recorder.messages[-1].title == strings.ERROR_PROTOCOL.format("p.html")
    assert not model.export_protocol(target, [], protocol_text(), sig=0)
    assert recorder.messages[-1].text == strings.KIND_EXPORT


# --- working data that cannot be computed ---------------------------------------------------------------


def test_working_data_error_is_reported_once(model: ProjectModel, recorder: Recorder, tmp_path: Path) -> None:
    project = Project(pd.DataFrame({"a": [1.0, 2.0, 3.0]}))  # neither a time column nor a sample rate
    model.set_project(project)

    assert model.working() is None
    assert model.working() is None
    [message] = recorder.messages
    assert message.title == strings.ERROR_COMPUTE
    assert message.text == strings.KIND_TIME_BASE
    # Export is asked for by the user, so it says again why it cannot run.
    assert not model.export_csv(tmp_path / "x.csv")
    assert [m.title for m in recorder.messages] == [
        strings.ERROR_COMPUTE,
        strings.ERROR_EXPORT.format("x.csv"),
    ]
    assert recorder.messages[1].text == strings.KIND_TIME_BASE
    assert not (tmp_path / "x.csv").exists()

    # A change makes the model try again.
    project.update_meta(sample_rate_hz=2.0)
    assert model.working() is not None


def test_an_action_that_computes_the_working_data_first_reports_once(
    model: ProjectModel, recorder: Recorder
) -> None:
    model.set_project(Project(pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": [2.0, 4.0, 6.0]})))
    assert model.fit("a", ["b"], None, True) is None
    [message] = recorder.messages
    assert message.title == strings.ERROR_COMPUTE
    assert model.fit("a", ["b"], None, True) is None
    assert [m.title for m in recorder.messages] == [strings.ERROR_COMPUTE, strings.ERROR_FIT]


# --- messages -------------------------------------------------------------------------------------------


def test_every_core_error_has_a_russian_meaning() -> None:
    error_classes = [
        cls
        for cls in vars(errors).values()
        if isinstance(cls, type) and issubclass(cls, GradError) and cls is not GradError
    ]
    for cls in error_classes:
        assert any(base in ERROR_KINDS for base in cls.__mro__), cls.__name__


def test_most_specific_meaning_wins(tmp_path: Path) -> None:
    unsupported = errors.UnsupportedVersionError(tmp_path / "a.gradproj", 9, 1)
    damaged = errors.ProjectFileError("broken", tmp_path / "a.gradproj")
    cycle = errors.FormulaCycleError(("a", "b", "a"), parameter="a")

    assert user_message("t", unsupported).text == strings.KIND_UNSUPPORTED_VERSION
    assert user_message("t", damaged).text == strings.KIND_PROJECT_FILE
    assert user_message("t", cycle) == UserMessage("t", strings.KIND_FORMULA, str(cycle))
    assert user_message("t", GradError("plain")).text == strings.KIND_OTHER
