"""Small questions to the user with Russian button text (Qt's own translations are not installed)."""

from PySide6.QtWidgets import QDialogButtonBox, QMessageBox, QWidget

from grad.ui import strings


def confirm_delete(parent: QWidget | None, title: str, text: str, action: str) -> bool:
    """Ask before deleting something; `action` labels the button that deletes. Cancel is the default."""
    box = QMessageBox(QMessageBox.Icon.Question, title, text, QMessageBox.StandardButton.NoButton, parent)
    delete = box.addButton(action, QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(strings.BUTTON_CANCEL, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is delete


def ok_cancel_buttons(ok_text: str = strings.BUTTON_OK) -> QDialogButtonBox:
    """OK and Cancel buttons labelled in Russian."""
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    ok, cancel = (
        buttons.button(QDialogButtonBox.StandardButton.Ok),
        buttons.button(QDialogButtonBox.StandardButton.Cancel),
    )
    if ok is not None:
        ok.setText(ok_text)
    if cancel is not None:
        cancel.setText(strings.BUTTON_CANCEL)
    return buttons
