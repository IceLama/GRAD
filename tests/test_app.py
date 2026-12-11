import logging
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPushButton
from pytestqt.qtbot import QtBot

import grad
from grad.core.operations import CutRange
from grad.ui import app as app_module
from grad.ui import strings
from grad.ui.app import (
    ExceptionHook,
    close_logging,
    main,
    restore_arguments,
    run,
    setup_logging,
    shield_arguments,
)
from grad.ui.icons import ICON_NAMES, icon
from grad.ui.main_window import MainWindow
from grad.ui.settings import open_settings

if TYPE_CHECKING:
    from conftest import GradprojFactory


@pytest.fixture
def log_file(tmp_path: Path) -> Iterator[Path]:
    path = setup_logging(tmp_path / "logs")
    yield path
    close_logging()


@contextmanager
def installed(hook: ExceptionHook) -> Iterator[ExceptionHook]:
    """Install `hook` for the duration of the block. Called inside the test body, because pytest replaces
    `threading.excepthook` around each test phase."""
    hook.install()
    try:
        yield hook
    finally:
        hook.uninstall()
        if hook.dialog is not None:
            hook.dialog.close()


def raise_runtime_error() -> None:
    raise RuntimeError("сломалось в слоте")


# --- error log ------------------------------------------------------------------------------------------


def test_log_rotates(tmp_path: Path) -> None:
    folder = tmp_path / "данные пользователя" / "logs"
    path = setup_logging(folder, max_bytes=2_000, backup_count=2)
    try:
        child = logging.getLogger("grad.ui.test")  # any `grad.*` logger ends up in the file
        for number in range(200):
            child.info("строка %d %s", number, "x" * 40)
    finally:
        close_logging()

    assert path == folder / "grad.log"
    assert sorted(p.name for p in folder.iterdir()) == ["grad.log", "grad.log.1", "grad.log.2"]
    assert "строка 199" in path.read_text(encoding="utf-8")
    assert all(p.stat().st_size <= 2_000 for p in folder.iterdir())


def test_log_names_the_versions(log_file: Path) -> None:
    text = log_file.read_text(encoding="utf-8")
    assert f"GRAD {grad.__version__} started" in text
    assert "PySide6" in text


def test_setting_up_the_log_again_replaces_it(tmp_path: Path) -> None:
    first = setup_logging(tmp_path / "a")
    second = setup_logging(tmp_path / "b")
    try:
        logging.getLogger("grad").warning("только во втором")
    finally:
        close_logging()
    assert "только во втором" not in first.read_text(encoding="utf-8")
    assert "только во втором" in second.read_text(encoding="utf-8")
    assert not [h for h in logging.getLogger("grad").handlers if h.get_name() == app_module._HANDLER_NAME]


def test_log_folder_that_cannot_be_created(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a folder", encoding="utf-8")
    with pytest.raises(OSError):
        setup_logging(blocker / "logs")


# --- exception hook -------------------------------------------------------------------------------------


@pytest.mark.qt_no_exception_capture
def test_exception_in_a_slot_shows_the_dialog_and_the_app_keeps_running(qtbot: QtBot, log_file: Path) -> None:
    button = QPushButton("кнопка")
    qtbot.addWidget(button)
    button.show()
    clicks: list[int] = []
    button.clicked.connect(lambda: clicks.append(1))
    button.clicked.connect(raise_runtime_error)

    with installed(ExceptionHook(log_file)) as hook:
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: hook.dialog is not None and hook.dialog.isVisible())
        dialog = hook.dialog
        assert dialog is not None
        assert dialog.message_label.text() == "RuntimeError: сломалось в слоте"
        assert "raise_runtime_error" in dialog.details_edit.toPlainText()
        assert dialog.log_label.text() == strings.CRASH_LOG.format(log_file)
        assert not dialog.count_label.isVisible()
        log = log_file.read_text(encoding="utf-8")
        assert "Unhandled exception" in log and "сломалось в слоте" in log and "raise_runtime_error" in log

        # The application goes on: the button still works, and a second error joins the same dialog.
        QTimer.singleShot(0, raise_runtime_error)
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: dialog.count == 3)
        assert hook.dialog is dialog
        assert len(clicks) == 2
        assert button.isVisible()
        assert dialog.count_label.isVisible()
        assert dialog.count_label.text() == strings.CRASH_MORE.format(3)
        assert dialog.details_edit.toPlainText().count("RuntimeError: сломалось в слоте") == 3

        dialog.copy_details()
        copied = QGuiApplication.clipboard().text()
        assert copied.startswith(f"GRAD {grad.__version__}\n")
        assert str(log_file) in copied
        assert copied.count("raise_runtime_error") == 3
        assert dialog.copy_button.text() == strings.CRASH_COPIED

        # Once closed, the next error opens a new dialog.
        dialog.reject()
        qtbot.waitUntil(lambda: hook.dialog is None)
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: hook.dialog is not None and hook.dialog.isVisible())
        assert hook.dialog is not None and hook.dialog.count == 1


@pytest.mark.qt_no_exception_capture
def test_exception_in_a_window_action_keeps_the_window(
    qtbot: QtBot,
    log_file: Path,
    tmp_path: Path,
    gradproj_factory: "GradprojFactory",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = MainWindow(open_settings(tmp_path / "data"))
    window.show()
    assert window.open_path(gradproj_factory())
    assert window.model.apply(CutRange(1.0, 2.0))

    def broken_undo() -> bool:
        raise ZeroDivisionError("division by zero in undo")

    monkeypatch.setattr(window.model, "undo", broken_undo)
    with installed(ExceptionHook(log_file)) as hook:
        window.action_undo.trigger()
        qtbot.waitUntil(lambda: hook.dialog is not None and hook.dialog.isVisible())
        assert hook.dialog is not None
        assert "ZeroDivisionError: division by zero in undo" in hook.dialog.message_label.text()

    assert window.isVisible()
    assert window.model.apply(CutRange(2.0, 2.5))
    assert len(window.log_panel.entries()) == 2
    window.model.close()
    window.close()
    window.deleteLater()


@pytest.mark.qt_no_exception_capture
def test_exception_in_a_thread_is_shown(qtbot: QtBot, log_file: Path) -> None:
    def work() -> None:
        raise ValueError("ошибка в потоке")

    with installed(ExceptionHook(log_file)) as hook:
        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        qtbot.waitUntil(lambda: hook.dialog is not None and hook.dialog.isVisible())
        assert hook.dialog is not None
        assert hook.dialog.message_label.text() == "ValueError: ошибка в потоке"
    assert "ошибка в потоке" in log_file.read_text(encoding="utf-8")


@pytest.mark.qt_no_exception_capture
def test_dialog_that_cannot_be_built_does_not_loop(
    qtbot: QtBot, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[int] = []

    class BrokenDialog:
        def __init__(self, *args: object) -> None:
            built.append(1)
            raise TypeError("dialog is broken")

    monkeypatch.setattr(app_module, "ErrorDialog", BrokenDialog)
    with installed(ExceptionHook(log_file)) as hook:
        QTimer.singleShot(0, raise_runtime_error)
        qtbot.waitUntil(lambda: "could not be shown" in log_file.read_text(encoding="utf-8"))
        QTimer.singleShot(0, raise_runtime_error)
        qtbot.wait(50)
        assert hook.dialog is None
    assert built == [1]
    assert log_file.read_text(encoding="utf-8").count("Unhandled exception") == 2  # both errors are logged


def test_keyboard_interrupt_goes_to_the_default_hook(
    qtbot: QtBot, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[type[BaseException]] = []
    monkeypatch.setattr(sys, "__excepthook__", lambda kind, exc, tb: seen.append(kind))
    hook = ExceptionHook(log_file)

    hook.handle(KeyboardInterrupt, KeyboardInterrupt(), None)
    qtbot.wait(20)

    assert seen == [KeyboardInterrupt]
    assert hook.dialog is None


def test_uninstall_puts_back_the_previous_hooks(qtbot: QtBot) -> None:
    before = (sys.excepthook, threading.excepthook)
    hook = ExceptionHook(None, log_problem="no log")
    hook.install()
    assert sys.excepthook == hook.handle
    hook.install()  # twice is harmless
    hook.uninstall()
    assert (sys.excepthook, threading.excepthook) == before
    hook.uninstall()
    assert (sys.excepthook, threading.excepthook) == before


@pytest.mark.qt_no_exception_capture
def test_dialog_without_a_log(qtbot: QtBot) -> None:
    with installed(ExceptionHook(None, log_problem="/нет/доступа: Permission denied")) as hook:
        QTimer.singleShot(0, raise_runtime_error)
        qtbot.waitUntil(lambda: hook.dialog is not None)
        assert hook.dialog is not None
        assert hook.dialog.log_label.text() == strings.CRASH_NO_LOG.format("/нет/доступа: Permission denied")


# --- entry point ----------------------------------------------------------------------------------------


def test_version(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["grad", "--version"])
    assert main() == 0
    assert capsys.readouterr().out == f"GRAD {grad.__version__}\n"


def test_help_and_bad_options_need_no_window(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as help_exit:
        run(["--help"])
    assert help_exit.value.code == 0
    assert strings.CLI_PROJECT_HELP in capsys.readouterr().out

    # Qt options before --version are not mistaken for the project file.
    assert run(["-platform", "offscreen", "--version"]) == 0
    assert capsys.readouterr().out == f"GRAD {grad.__version__}\n"


def test_non_ascii_arguments_are_shielded_from_qt() -> None:
    project = r"C:\Данные\Полёт 12, v1.0.gradproj"
    arguments = ["C:\\Пользователи\\GRAD.exe", "-platform", "offscreen", project, "plain.gradproj", "日本"]
    shielded, originals = shield_arguments(arguments)
    assert all(argument.isascii() for argument in shielded)
    assert shielded[1:3] == ["-platform", "offscreen"] and shielded[4] == "plain.gradproj"
    assert restore_arguments(shielded, originals) == arguments

    # Qt takes out its own options and leaves the rest in order.
    left_by_qt = [shielded[0], shielded[3], shielded[4], shielded[5]]
    assert restore_arguments(left_by_qt[1:], originals) == [project, "plain.gradproj", "日本"]


def test_ascii_arguments_pass_unchanged() -> None:
    arguments = ["grad", "-style", "fusion", "C:\\data\\flight 1.gradproj"]
    assert shield_arguments(arguments) == (arguments, {})
    assert shield_arguments([]) == ([], {})
    assert restore_arguments(["x"], {}) == ["x"]


def test_run_opens_the_window_with_a_project(
    qtbot: QtBot, tmp_path: Path, gradproj_factory: "GradprojFactory"
) -> None:
    path = gradproj_factory()
    hooks_before = (sys.excepthook, threading.excepthook)
    seen: dict[str, object] = {}
    timer = QTimer()
    timer.setInterval(10)

    def check() -> None:
        windows = [w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow) and w.isVisible()]
        seen["checks"] = int(seen.get("checks", 0)) + 1  # type: ignore[call-overload]
        if windows and (windows[0].model.has_project or seen["checks"] > 300):  # type: ignore[operator]
            timer.stop()
            seen["title"] = windows[0].windowTitle()
            seen["excepthook"] = sys.excepthook
            windows[0].close()
            QApplication.quit()

    timer.timeout.connect(check)
    timer.start()

    assert run([str(path)], data_dir=tmp_path / "data") == 0

    assert seen["title"] == "Полёт 12.gradproj[*] — GRAD"
    assert seen["excepthook"] != hooks_before[0]
    assert (sys.excepthook, threading.excepthook) == hooks_before
    log = (tmp_path / "data" / "logs" / "grad.log").read_text(encoding="utf-8")
    assert "started" in log and "GRAD closed" in log
    assert (tmp_path / "data" / "settings.ini").exists()  # recent projects and window layout


# --- resources ------------------------------------------------------------------------------------------


def test_icons_load(qtbot: QtBot) -> None:
    for name in ICON_NAMES:
        assert not icon(name).isNull(), name
    with pytest.raises(KeyError, match="nope"):
        icon("nope")


def test_every_icon_file_is_used() -> None:
    folder = resources.files("grad.resources").joinpath("icons")
    files = sorted(item.name for item in folder.iterdir() if item.name.endswith(".png"))
    assert files == sorted(f"{name}.png" for name in ICON_NAMES)


def test_strings_are_not_empty() -> None:
    texts = {
        name: value for name, value in vars(strings).items() if name.isupper() and isinstance(value, str)
    }
    assert texts
    assert all(value.strip() for value in texts.values())
    assert "[*]" in strings.WINDOW_TITLE
