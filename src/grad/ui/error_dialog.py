"""The dialog shown for an unhandled exception: what happened, where it was logged, and the traceback."""

import platform
import sys
from datetime import datetime
from pathlib import Path

import PySide6
from PySide6.QtCore import Qt, QTimer, qVersion
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from grad import __version__
from grad.ui import strings
from grad.ui.icons import icon

SEPARATOR = "\n" + "-" * 72 + "\n"
COPIED_FEEDBACK_MS = 1500


def environment_report() -> str:
    """Versions and platform, the first lines of a copied error report."""
    return (
        f"GRAD {__version__}\n"
        f"Python {platform.python_version()} ({sys.executable})\n"
        f"Qt {qVersion()}, PySide6 {PySide6.__version__}\n"
        f"{platform.platform()}\n"
    )


class ErrorDialog(QDialog):
    """Lists the unhandled exceptions that happened since it was opened, newest message on top.

    Not blocking: it is shown with `show()`, so the code that reported the error goes on at once. More errors
    are added with `add_error` while it is open, instead of opening another dialog.
    """

    def __init__(self, log_file: Path | None, log_problem: str | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(strings.CRASH_TITLE)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.resize(640, 420)
        self._errors: list[tuple[str, str, str]] = []
        """(time, message, traceback) of each error, oldest first."""

        icon_label = QLabel()
        size = self.style().pixelMetric(QStyle.PixelMetric.PM_MessageBoxIconSize)
        icon_label.setPixmap(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxCritical).pixmap(size, size)
        )
        icon_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        heading = QLabel(f"<b>{strings.CRASH_HEADING}</b>")
        explanation = QLabel(strings.CRASH_EXPLANATION)
        explanation.setWordWrap(True)

        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.count_label = QLabel()
        self.count_label.hide()

        if log_file is not None:
            log_text = strings.CRASH_LOG.format(log_file)
        else:
            log_text = strings.CRASH_NO_LOG.format(log_problem or "")
        self.log_label = QLabel(log_text)
        self.log_label.setWordWrap(True)
        self.log_label.setTextFormat(Qt.TextFormat.PlainText)
        self.log_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.details_edit = QPlainTextEdit()
        self.details_edit.setReadOnly(True)
        self.details_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.details_edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))

        self.copy_button = QPushButton(icon("copy"), strings.CRASH_COPY)
        self.copy_button.clicked.connect(self.copy_details)
        buttons = QDialogButtonBox()
        buttons.addButton(self.copy_button, QDialogButtonBox.ButtonRole.ActionRole)
        close_button = buttons.addButton(strings.CRASH_CLOSE, QDialogButtonBox.ButtonRole.RejectRole)
        close_button.setDefault(True)
        buttons.rejected.connect(self.reject)

        text = QVBoxLayout()
        text.addWidget(heading)
        text.addWidget(explanation)
        text.addWidget(self.message_label)
        text.addWidget(self.count_label)
        top = QHBoxLayout()
        top.addWidget(icon_label)
        top.addLayout(text, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.log_label)
        layout.addWidget(self.details_edit, 1)
        layout.addWidget(buttons)

    @property
    def count(self) -> int:
        """Number of errors shown."""
        return len(self._errors)

    def add_error(self, message: str, details: str) -> None:
        """Show another error: `message` is the exception line, `details` the full traceback."""
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        self._errors.append((stamp, message, details.rstrip()))
        self.message_label.setText(message)
        self.count_label.setText(strings.CRASH_MORE.format(self.count))
        self.count_label.setVisible(self.count > 1)
        self.details_edit.setPlainText(SEPARATOR.join(f"{t}\n{d}" for t, _, d in reversed(self._errors)))

    def report(self) -> str:
        """The text "Copy details" puts on the clipboard: versions, log location and every traceback."""
        return (
            f"{environment_report()}{self.log_label.text()}\n{SEPARATOR}{self.details_edit.toPlainText()}\n"
        )

    def copy_details(self) -> None:
        QGuiApplication.clipboard().setText(self.report())
        self.copy_button.setText(strings.CRASH_COPIED)
        QTimer.singleShot(COPIED_FEEDBACK_MS, self, lambda: self.copy_button.setText(strings.CRASH_COPY))
