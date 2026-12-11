"""Application entry point (`grad` command), the error log and the handler for unhandled exceptions."""

import argparse
import logging
import platform
import sys
import threading
import traceback
from collections.abc import Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType

import PySide6
from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot, qVersion
from PySide6.QtWidgets import QApplication

from grad import __version__
from grad.ui import strings
from grad.ui.error_dialog import ErrorDialog
from grad.ui.icons import icon
from grad.ui.main_window import MainWindow
from grad.ui.settings import LOG_FOLDER, open_settings, user_data_dir

LOGGER_NAME = "grad"
LOG_FILE = "grad.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 5
_HANDLER_NAME = "grad-rotating-log"

logger = logging.getLogger(LOGGER_NAME)


# --- error log ------------------------------------------------------------------------------------------


def setup_logging(log_dir: Path, *, max_bytes: int = LOG_MAX_BYTES, backup_count: int = LOG_BACKUPS) -> Path:
    """Log the `grad` logger to `log_dir/grad.log`, rotated at `max_bytes` with `backup_count` old files.

    Replaces a log set up earlier. Returns the log file. Raises `OSError` if the folder cannot be created or
    the file cannot be opened.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE
    handler = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    close_logging()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.info(
        "GRAD %s started: Python %s, Qt %s, PySide6 %s, %s",
        __version__,
        platform.python_version(),
        qVersion(),
        PySide6.__version__,
        platform.platform(),
    )
    return log_file


def close_logging() -> None:
    """Stop logging to the file set up by `setup_logging` and close it."""
    for handler in list(logger.handlers):
        if handler.get_name() == _HANDLER_NAME:
            logger.removeHandler(handler)
            handler.close()


# --- unhandled exceptions -------------------------------------------------------------------------------


class ExceptionHook(QObject):
    """Handles exceptions nobody caught: logs the traceback and shows it in an `ErrorDialog`.

    `install` makes it `sys.excepthook` (exceptions in slots and event handlers end up there) and
    `threading.excepthook`. The dialog is shown from the event loop through a queued signal, so it works for
    exceptions in any thread and never opens in the middle of a paint or a model reset. While it is open,
    further errors are added to it. Create the hook in the GUI thread.
    """

    _reported = Signal(str, str)

    def __init__(self, log_file: Path | None, *, log_problem: str | None = None) -> None:
        super().__init__()
        self._log_file = log_file
        self._log_problem = log_problem
        self._dialog: ErrorDialog | None = None
        self._dialog_failed = False
        self._previous: tuple[object, object] | None = None
        self._reported.connect(self._show, Qt.ConnectionType.QueuedConnection)

    @property
    def dialog(self) -> ErrorDialog | None:
        """The error dialog while it is open."""
        return self._dialog

    def install(self) -> None:
        if self._previous is None:
            self._previous = (sys.excepthook, threading.excepthook)
        sys.excepthook = self.handle
        threading.excepthook = self._handle_thread

    def uninstall(self) -> None:
        """Put back the hooks that were there before `install`."""
        if self._previous is None:
            return
        previous_sys, previous_thread = self._previous
        if sys.excepthook == self.handle:
            sys.excepthook = previous_sys  # type: ignore[assignment]
        if threading.excepthook == self._handle_thread:
            threading.excepthook = previous_thread  # type: ignore[assignment]
        self._previous = None

    def handle(self, exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
        """`sys.excepthook`: log the exception and report it to the user."""
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        details = "".join(traceback.format_exception(exc_type, exc, tb))
        logger.error("Unhandled exception\n%s", details.rstrip())
        if sys.stderr is not None:  # None under pythonw
            sys.stderr.write(details)
        message = traceback.format_exception_only(exc_type, exc)[-1].strip()
        self._reported.emit(message, details)

    def _handle_thread(self, args: threading.ExceptHookArgs) -> None:
        if issubclass(args.exc_type, SystemExit):
            return  # as the default threading.excepthook does
        exc = args.exc_value if args.exc_value is not None else args.exc_type()
        self.handle(args.exc_type, exc, args.exc_traceback)

    @Slot(str, str)
    def _show(self, message: str, details: str) -> None:
        if self._dialog_failed:
            return
        try:
            if self._dialog is None:
                dialog = ErrorDialog(self._log_file, self._log_problem)
                dialog.finished.connect(self._forget_dialog)
                self._dialog = dialog
            self._dialog.add_error(message, details)
            self._dialog.show()
            self._dialog.raise_()
            self._dialog.activateWindow()
        except Exception:
            # Last resort: an error here would come back through this hook and loop forever. The traceback
            # goes to the log, and from now on errors are only logged.
            self._dialog_failed = True
            logger.exception("The error dialog could not be shown; further errors are only logged")

    @Slot()
    def _forget_dialog(self) -> None:
        if self._dialog is not None:
            self._dialog.deleteLater()
            self._dialog = None


# --- entry point ----------------------------------------------------------------------------------------

#: Stands in for a non-ASCII argument while Qt reads the command line. `<` and `>` cannot be in a Windows
#: file name, so no real argument looks like it.
ARGUMENT_PLACEHOLDER = "<grad-argument-{}>"


def shield_arguments(arguments: Sequence[str]) -> tuple[list[str], dict[str, str]]:
    """`arguments` with every non-ASCII one replaced by a placeholder, and the placeholders' originals.

    PySide6 hands the arguments to Qt as UTF-8, but Qt on Windows decodes them with the ANSI code page, so a
    Cyrillic project path (`grad Полёт.gradproj`, or a file dropped on GRAD.exe) came back from
    `QApplication.arguments()` garbled and could not be opened. Qt only needs to recognise its own options,
    which are ASCII; `restore_arguments` turns what it leaves back into the original text. A Qt option whose
    value is not ASCII (such as `-stylesheet Стиль.qss`) gets the placeholder instead of its value.
    """
    shielded: list[str] = []
    originals: dict[str, str] = {}
    for index, argument in enumerate(arguments):
        if argument.isascii():
            shielded.append(argument)
        else:
            placeholder = ARGUMENT_PLACEHOLDER.format(index)
            originals[placeholder] = argument
            shielded.append(placeholder)
    return shielded, originals


def restore_arguments(arguments: Sequence[str], originals: dict[str, str]) -> list[str]:
    """`arguments` (what Qt left of the `shield_arguments` list) with the placeholders put back."""
    return [originals.get(argument, argument) for argument in arguments]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="grad", description=strings.CLI_DESCRIPTION)
    parser.add_argument("project", nargs="?", type=Path, help=strings.CLI_PROJECT_HELP)
    parser.add_argument("--version", action="store_true", help=strings.CLI_VERSION_HELP)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run GRAD with command-line arguments `argv` (default: `sys.argv[1:]`) and return the exit code."""
    return run(sys.argv[1:] if argv is None else argv)


def run(argv: Sequence[str], *, data_dir: Path | None = None) -> int:
    """Run GRAD; `data_dir` replaces the user data folder (for tests).

    Qt's own options (such as `-platform offscreen`) are taken by Qt before GRAD reads the rest.
    """
    arguments = list(argv)
    # A first look without Qt, which needs a display: --help prints and exits here, --version is answered.
    early, _ = _parser().parse_known_args(arguments)
    if early.version:
        print(strings.VERSION_LINE.format(__version__))
        return 0

    QApplication.setApplicationName(strings.APP_NAME)
    QApplication.setApplicationVersion(__version__)
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        app = existing
    else:
        shielded, originals = shield_arguments([sys.argv[0] if sys.argv else "grad", *arguments])
        app = QApplication(shielded)
        arguments = restore_arguments(app.arguments()[1:], originals)  # what Qt left
    args = _parser().parse_args(arguments)
    app.setWindowIcon(icon("logo"))

    folder = data_dir if data_dir is not None else user_data_dir()
    log_dir = folder / LOG_FOLDER
    try:
        log_file, log_problem = setup_logging(log_dir), None
    except OSError as exc:
        log_file, log_problem = None, f"{log_dir}: {exc.strerror or exc}"

    hook = ExceptionHook(log_file, log_problem=log_problem)
    hook.install()
    try:
        window = MainWindow(open_settings(folder), log_dir=log_dir if log_file is not None else None)
        window.show()
        if args.project is not None:
            project = args.project
            QTimer.singleShot(0, window, lambda: window.open_path(project))
        return app.exec()
    finally:
        hook.uninstall()
        logger.info("GRAD closed")
        close_logging()


if __name__ == "__main__":
    sys.exit(main())
