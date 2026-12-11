"""The import wizard: loader choice, options bound to the form, live preview, units, sample rate, loading."""

import math
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QComboBox, QLineEdit
from pytestqt.qtbot import QtBot

from grad.core.loaders.base import ColumnKind, DecimalSeparator, Encoding, WarningCode
from grad.core.loaders.csv import CsvOptions, Delimiter, TimeFormat
from grad.core.loaders.tnworks import TnworksOptions
from grad.core.project import ParameterSource
from grad.ui import strings
from grad.ui.dialogs import import_wizard as wizard_module
from grad.ui.dialogs.import_wizard import ImportWizard, LoaderKind, warning_text
from grad.ui.dialogs.options_form import FieldKind, FieldSpec, OptionsForm, format_rate, parse_rate
from grad.ui.dialogs.preview_model import PreviewModel
from grad.ui.settings import open_settings
from test_legacy_grad import write_v1_grad

COMMA_CSV = "Время;Мост 1.T;p q\n0;1,5;2\n0,5;2,5;3\n1;3,5;4\n1,5;4,25;5\n"


@pytest.fixture
def settings(tmp_path: Path) -> QSettings:
    return open_settings(tmp_path / "settings")


@pytest.fixture
def wizard(qtbot: QtBot, settings: QSettings) -> ImportWizard:
    widget = ImportWizard(settings)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def write(tmp_path: Path, text: str, name: str = "запись.csv", encoding: str = "utf-8") -> Path:
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return path


def go_to_options(wizard: ImportWizard, kind: LoaderKind, paths: list[Path]) -> None:
    wizard.show()  # a wizard starts on its first page when shown
    wizard.set_kind(kind)
    wizard.set_paths(paths)
    assert wizard.files_page.isComplete()
    wizard.next()
    assert wizard.currentPage() is wizard.options_page


def preview_values(wizard: ImportWizard, column: str) -> list[str]:
    model = wizard.preview_model
    index = model.names().index(column)
    return [model.data(model.index(row, index)) for row in range(1, model.rowCount())]


# --- CSV ------------------------------------------------------------------------------------------------


def test_comma_decimal_csv_is_imported(wizard: ImportWizard, tmp_path: Path) -> None:
    path = write(tmp_path, COMMA_CSV)
    go_to_options(wizard, LoaderKind.CSV, [path])

    form = wizard.form()
    preview = wizard.preview
    assert preview is not None
    assert preview.options.decimal is DecimalSeparator.COMMA
    assert preview.options.delimiter is Delimiter.SEMICOLON
    assert form.value("time_column") == "Время"  # a column named like time is taken first
    decimal_box = form.widgets["decimal"]
    assert isinstance(decimal_box, QComboBox)
    assert decimal_box.itemText(0) == strings.OPTION_AUTO_DETECTED.format(
        strings.OPTION_AUTO, strings.DECIMAL_COMMA
    )
    rate = form.widgets["sample_rate_hz"]
    assert isinstance(rate, QLineEdit)
    assert rate.text() == "2" and not rate.isEnabled()  # estimated from the time column and locked
    assert preview_values(wizard, "Мост 1.T") == ["1.5", "2.5", "3.5", "4.25"]
    assert wizard.options_page.warnings.item(0).text() == strings.IMPORT_NO_WARNINGS
    assert wizard.options_page.isComplete()

    wizard.preview_model.set_unit("Мост 1.T", "мВ")
    assert wizard.validateCurrentPage()
    project = wizard.project
    assert project is not None
    assert project.meta.time_column == "Время"
    assert project.meta.sample_rate_hz == 2.0
    assert project.raw["Мост 1.T"].tolist() == [1.5, 2.5, 3.5, 4.25]
    assert project.raw["p q"].tolist() == [2.0, 3.0, 4.0, 5.0]
    assert project.parameters["Мост 1.T"].unit == "мВ"
    assert project.parameters["p q"].unit == ""
    assert wizard.paths == [path]


def test_units_typed_in_the_preview_are_kept_across_previews(wizard: ImportWizard, tmp_path: Path) -> None:
    path = write(tmp_path, "t;a;b\nс;В;\n0;1;2\n1;3;4\n2;5;6\n")
    go_to_options(wizard, LoaderKind.CSV, [path])
    form = wizard.form()
    form.set_value("units_row", 1)
    wizard.refresh_preview()
    model = wizard.preview_model
    assert model.units() == {"t": "с", "a": "В", "b": ""}
    model.setData(model.index(0, model.names().index("b")), "кН", Qt.ItemDataRole.EditRole)
    form.set_value("delimiter", Delimiter.SEMICOLON)
    wizard.refresh_preview()
    assert model.units()["b"] == "кН"
    assert wizard.load()
    assert wizard.project is not None
    assert {n: p.unit for n, p in wizard.project.parameters.items()} == {"t": "с", "a": "В", "b": "кН"}


def test_without_a_time_column_the_sample_rate_is_asked(wizard: ImportWizard, tmp_path: Path) -> None:
    path = write(tmp_path, "a;b\n1;2\n3;4\n5;6\n")
    go_to_options(wizard, LoaderKind.CSV, [path])
    form = wizard.form()
    rate = form.widgets["sample_rate_hz"]
    assert isinstance(rate, QLineEdit)
    assert form.value("time_column") is None
    assert rate.isEnabled() and rate.text() == ""
    texts = [wizard.options_page.warnings.item(i).text() for i in range(wizard.options_page.warnings.count())]
    assert texts[0].startswith(strings.LOAD_WARNING_KINDS["no_sample_rate"] + ": ")

    assert not wizard.load()  # no time base
    assert wizard.options_page.error.isVisibleTo(wizard)
    assert strings.KIND_TIME_BASE in wizard.options_page.error.text()

    rate.setText("12,5")
    wizard.refresh_preview()
    assert wizard.load()
    assert wizard.project is not None
    assert wizard.project.meta.sample_rate_hz == 12.5
    assert wizard.project.time().tolist() == [0.0, 0.08, 0.16]


def test_structure_errors_show_the_file_lines(wizard: ImportWizard, tmp_path: Path) -> None:
    path = write(tmp_path, "a;b\n1;2\n3;4;5\n6;7\n")
    go_to_options(wizard, LoaderKind.CSV, [path])
    wizard.form().set_value("delimiter", Delimiter.SEMICOLON)
    wizard.refresh_preview()

    page = wizard.options_page
    assert wizard.preview is None and wizard.preview_error is not None
    assert not page.isComplete()
    assert page.error.isVisibleTo(wizard)
    assert strings.IMPORT_PREVIEW_FAILED in page.error.text()
    assert page.tabs.currentWidget() is page.raw
    assert page.raw.toPlainText().splitlines() == ["a;b", "1;2", "3;4;5", "6;7"]
    [selection] = page.raw.extraSelections()
    assert selection.cursor.blockNumber() == 2  # line 3 of the file
    assert wizard.preview_model.rowCount() == 0

    wizard.form().set_value("delimiter", Delimiter.AUTO)
    wizard.refresh_preview()
    assert wizard.preview is not None
    assert not page.error.isVisibleTo(wizard)


def test_text_cells_are_highlighted_and_the_policy_applies(wizard: ImportWizard, tmp_path: Path) -> None:
    path = write(tmp_path, "t;a;b\n0;1;x\n1;2;3\n2;3;4\n")
    go_to_options(wizard, LoaderKind.CSV, [path])
    model = wizard.preview_model
    assert model.bad_rows("b") == {0}
    column = model.names().index("b")
    assert model.data(model.index(1, column), Qt.ItemDataRole.ToolTipRole) == strings.PREVIEW_BAD_VALUE
    warning = wizard.options_page.warnings.item(0)
    assert warning.text().startswith(strings.LOAD_WARNING_KINDS["non_numeric"])
    assert warning.data(Qt.ItemDataRole.UserRole) == "b"

    assert not wizard.load()  # stops on text by default
    assert strings.KIND_NON_NUMERIC in wizard.options_page.error.text()
    wizard.form().set_value("non_numeric", wizard_module.NonNumericPolicy.NAN)
    wizard.refresh_preview()
    assert wizard.load()
    assert wizard.project is not None
    assert np.isnan(wizard.project.raw["b"].to_numpy()[0])


def test_clock_time_column(wizard: ImportWizard, tmp_path: Path) -> None:
    path = write(tmp_path, "Время;a\n10:00:00.000;1\n10:00:00.250;2\n10:00:00.500;3\n")
    go_to_options(wizard, LoaderKind.CSV, [path])
    form = wizard.form()
    assert not form.widgets["datetime_format"].isEnabled()
    form.set_value("time_format", TimeFormat.HMS)
    wizard.refresh_preview()
    assert wizard.preview is not None
    assert wizard.preview.columns["Время"] is ColumnKind.TIME
    assert wizard.load()
    assert wizard.project is not None
    assert wizard.project.meta.clock_time
    assert wizard.project.meta.sample_rate_hz == 4.0


# --- TNWorks and GRAD v1 --------------------------------------------------------------------------------


def test_tnworks_set(wizard: ImportWizard, tmp_path: Path, settings: QSettings) -> None:
    folder = tmp_path / "Полёт 7"
    folder.mkdir()
    a = write(folder, "Нагрузка на шток, кН\n1,5\n2,5\n3\n", "Нагрузка.txt", "cp1251")
    b = write(folder, "Мост 1 (передний)\n0,125\n0\n-1\n", "Мост 1.T.txt", "cp1251")
    go_to_options(wizard, LoaderKind.TNWORKS, [a, b])
    form = wizard.form()
    assert form.value("encoding") is Encoding.CP1251
    assert wizard.preview is not None
    assert wizard.preview.options.decimal is DecimalSeparator.COMMA
    assert not wizard.load()  # TNWorks files have no time: the rate must be given
    rate = form.widgets["sample_rate_hz"]
    assert isinstance(rate, QLineEdit)
    rate.setText("128")
    wizard.refresh_preview()
    assert wizard.load()
    project = wizard.project
    assert project is not None
    assert project.raw_columns == ("Нагрузка", "Мост 1.T")
    assert project.raw["Нагрузка"].tolist() == [1.5, 2.5, 3.0]
    assert project.meta.sample_rate_hz == 128.0
    assert settings.value(wizard_module.LOADER_KEY) == "tnworks"
    assert settings.value(wizard_module.TNWORKS_ENCODING_KEY) == "cp1251"


def test_a_single_file_loader_keeps_one_file(wizard: ImportWizard, tmp_path: Path) -> None:
    a, b = write(tmp_path, "1\n", "a.txt"), write(tmp_path, "2\n", "b.txt")
    wizard.set_kind(LoaderKind.TNWORKS)
    wizard.set_paths([a, b])
    assert wizard.files_page.isComplete()
    wizard.set_kind(LoaderKind.CSV)
    assert wizard.paths == [a]
    assert wizard.files_page.files.count() == 1


def test_legacy_file_lists_formulas_to_rewrite(wizard: ImportWizard, tmp_path: Path) -> None:
    path = tmp_path / "Полёт v1.grad"
    n = 12
    write_v1_grad(
        path,
        {
            "Time": [i / 4 for i in range(n)],
            "a": [float(i) for i in range(n)],
            "b": [2.0 * i for i in range(n)],
            "c": [3.0 * i for i in range(n)],
        },
        {2: "a * 2", 3: "np.where(a > 1, a, 0) @ b"},
    )
    go_to_options(wizard, LoaderKind.LEGACY, [path])
    page = wizard.options_page
    assert page.formulas.isVisibleTo(wizard)
    items = [page.formulas.item(i) for i in range(page.formulas.count())]
    assert [item.data(Qt.ItemDataRole.UserRole) for item in items] == ["c"]
    assert items[0].text().startswith("c: ")

    assert wizard.load()
    project = wizard.project
    assert project is not None
    assert project.parameters["b"].source is ParameterSource.DERIVED
    assert project.formulas["b"].text == "a * 2"
    assert project.formulas["c"].legacy
    assert "c (v1)" in project.raw_columns


def test_loader_choice_is_remembered(qtbot: QtBot, settings: QSettings, tmp_path: Path) -> None:
    first = ImportWizard(settings)
    qtbot.addWidget(first)
    path = write(tmp_path, COMMA_CSV)
    go_to_options(first, LoaderKind.CSV, [path])
    first.set_kind(LoaderKind.LEGACY)  # changed but not loaded: not remembered
    first.set_kind(LoaderKind.CSV)
    assert first.load()
    assert settings.value(wizard_module.LOADER_KEY) == "csv"

    settings.setValue(wizard_module.LOADER_KEY, "legacy")
    second = ImportWizard(settings)
    qtbot.addWidget(second)
    assert second.kind() is LoaderKind.LEGACY
    settings.setValue(wizard_module.LOADER_KEY, "unknown")
    third = ImportWizard(settings)
    qtbot.addWidget(third)
    assert third.kind() is LoaderKind.CSV


def test_warning_text_names_the_kind() -> None:
    from grad.core.loaders.base import LoadWarning

    assert warning_text(LoadWarning(WarningCode.EMPTY_COLUMN, "Column 'x' is empty.", "x")) == (
        f"{strings.LOAD_WARNING_KINDS['empty_column']}: Column 'x' is empty."
    )
    assert set(strings.LOAD_WARNING_KINDS) == {code.value for code in WarningCode}


# --- the options form and the preview model ---------------------------------------------------------------


def test_parse_and_format_rate() -> None:
    assert parse_rate("") is None and parse_rate("  ") is None
    assert parse_rate("12,5") == 12.5
    assert parse_rate("1 000") == 1000.0
    assert math.isnan(parse_rate("abc") or 0.0)
    assert format_rate(1 / 3) == "0.3333333333"


def test_options_form_round_trips_options(qtbot: QtBot) -> None:
    form = OptionsForm(wizard_module.CSV_FIELDS)
    qtbot.addWidget(form)
    options = CsvOptions(
        delimiter=Delimiter.TAB,
        decimal=DecimalSeparator.COMMA,
        header_row=2,
        units_row=None,
        skip_rows=3,
        time_column="t, с",
        time_format=TimeFormat.DATETIME,
        datetime_format="%d.%m.%Y %H:%M:%S",
        sample_rate_hz=None,
    )
    form.set_options(options)
    assert form.options() == options

    changed: list[int] = []
    form.changed.connect(lambda: changed.append(1))
    form.set_value("units_row", 0)
    form.set_value("datetime_format", "%H:%M")
    assert changed == [1, 1]
    assert form.options().units_row == 0
    assert form.options().datetime_format == "%H:%M"


def test_estimated_rate_is_read_back_exactly(qtbot: QtBot) -> None:
    form = OptionsForm((FieldSpec("sample_rate_hz", "fs", FieldKind.RATE),))
    qtbot.addWidget(form)
    form.set_options(TnworksOptions(encoding=Encoding.UTF8))
    estimate = 1 / 0.0078125001
    form.set_estimated_rate("sample_rate_hz", estimate)
    assert form.value("sample_rate_hz") == estimate  # not the 10 digits shown
    form.set_estimated_rate("sample_rate_hz", None)
    edit = form.widgets["sample_rate_hz"]
    assert isinstance(edit, QLineEdit)
    assert edit.isEnabled()
    edit.setText("50")
    assert form.value("sample_rate_hz") == 50.0


def test_preview_model_without_a_preview(qtbot: QtBot) -> None:
    model = PreviewModel()
    model.set_preview(None)
    assert model.rowCount() == 0 and model.columnCount() == 0
    assert model.units() == {}
