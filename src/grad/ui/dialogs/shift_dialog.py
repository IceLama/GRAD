"""Shift samples: move parameters earlier or later by a whole number of samples (`ShiftSamples`)."""

from collections.abc import Sequence

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QLabel,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from grad.ui import strings
from grad.ui.plots.axes import format_seconds
from grad.ui.questions import ok_cancel_buttons


class ShiftDialog(QDialog):
    """Ask how many samples to shift `names` by, and in which direction.

    `samples()` follows `ShiftSamples`: positive moves the parameters earlier (their first values are
    dropped), negative later.
    """

    def __init__(
        self, names: Sequence[str], n_rows: int, sample_rate_hz: float | None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(strings.SHIFT_TITLE)
        self._sample_rate = sample_rate_hz

        names_label = QLabel(strings.SHIFT_PARAMETERS.format(", ".join(names)))
        names_label.setWordWrap(True)
        self.count = QSpinBox()
        self.count.setRange(1, max(1, n_rows - 1))
        self.count.setSuffix(strings.SHIFT_SAMPLES_SUFFIX)
        self.earlier = QRadioButton(strings.SHIFT_EARLIER)
        self.earlier.setToolTip(strings.SHIFT_EARLIER_TOOLTIP)
        self.later = QRadioButton(strings.SHIFT_LATER)
        self.later.setToolTip(strings.SHIFT_LATER_TOOLTIP)
        self.later.setChecked(True)
        self.seconds = QLabel()

        form = QFormLayout()
        form.addRow(strings.SHIFT_COUNT, self.count)
        form.addRow(strings.SHIFT_DIRECTION, self.earlier)
        form.addRow("", self.later)
        form.addRow(strings.SHIFT_DURATION, self.seconds)

        buttons = ok_cancel_buttons()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(names_label)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.count.valueChanged.connect(self._update_seconds)
        self._update_seconds()

    def samples(self) -> int:
        """Samples to shift by: positive is earlier, negative later."""
        return self.count.value() if self.earlier.isChecked() else -self.count.value()

    def set_samples(self, samples: int) -> None:
        self.count.setValue(abs(samples))
        (self.earlier if samples > 0 else self.later).setChecked(True)

    def _update_seconds(self) -> None:
        if self._sample_rate is None:
            self.seconds.setText(strings.SHIFT_NO_SAMPLE_RATE)
        else:
            self.seconds.setText(
                strings.SHIFT_SECONDS.format(format_seconds(self.count.value() / self._sample_rate))
            )
