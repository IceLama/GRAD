"""Look and export shared by the plot widgets."""

import os
from pathlib import Path
from typing import Any

import pyqtgraph as pg
from PySide6.QtCore import QRectF, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgGenerator
from PySide6.QtWidgets import QFileDialog, QGraphicsItem, QWidget

from grad.ui import strings
from grad.ui.project_model import UserMessage

#: Trace colours, used in turn: a categorical palette that stays apart on a white background.
TRACE_COLORS: tuple[str, ...] = (
    "#1f77b4",
    "#d62728",
    "#2ca02c",
    "#9467bd",
    "#ff7f0e",
    "#17becf",
    "#8c564b",
    "#e377c2",
    "#7f7f7f",
    "#bcbd22",
)

_configured = False


def configure_pyqtgraph() -> None:
    """Black on white, like printed flight-test plots; no antialiasing, which costs speed on long records."""
    global _configured
    if not _configured:
        pg.setConfigOptions(background="w", foreground="k", antialias=False)
        _configured = True


def trace_color(index: int) -> QColor:
    return QColor(TRACE_COLORS[index % len(TRACE_COLORS)])


class MenuViewBox(pg.ViewBox):
    """A view whose right-click menu is the widget's own, in Russian, instead of pyqtgraph's English one."""

    context_menu_requested = Signal(object, object)
    """this view, screen position (QPoint)."""

    def raiseContextMenu(self, ev: Any) -> None:
        self.context_menu_requested.emit(self, ev.screenPos().toPoint())


IMAGE_SUFFIXES = (".png", ".svg")
#: PNG images are drawn at this multiple of the screen size, so lines and text stay sharp.
PNG_SCALE = 2


def ask_image_path(parent: QWidget, folder: str, suffix: str) -> Path | None:
    """Ask where to save the plot as `suffix` (".png" or ".svg"); None if cancelled."""
    file_filter = strings.FILTER_SVG if suffix == ".svg" else strings.FILTER_PNG
    path, _ = QFileDialog.getSaveFileName(parent, strings.DIALOG_EXPORT_IMAGE, folder, file_filter)
    if not path:
        return None
    target = Path(path)
    return target if target.suffix.lower() == suffix else target.with_name(target.name + suffix)


def export_image(item: QGraphicsItem, path: Path) -> UserMessage | None:
    """Write `item` (a plot layout) as it is shown now to `path`, PNG or SVG by suffix.

    Returns a message to show if the file could not be written, else None. The scene is painted straight into
    the file: pyqtgraph's own SVG exporter cannot read the paths Qt 6 writes.
    """
    suffix = path.suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise ValueError(f"Images are saved as PNG or SVG, not {path.suffix!r}.")
    scene = item.scene()
    if scene is None:
        raise ValueError("The item to export is not shown.")
    source = item.sceneBoundingRect()
    size = source.size().toSize()
    target = QRectF(0, 0, size.width(), size.height())
    failure = UserMessage(
        strings.IMAGE_ERROR_TITLE.format(path.name),
        strings.KIND_FILE,
        f"Could not write the image to {path}.",
    )
    if suffix == ".svg":
        generator = QSvgGenerator()
        generator.setFileName(os.fspath(path))
        generator.setSize(size)
        generator.setViewBox(target)
        generator.setTitle(path.stem)
        painter = QPainter()
        if not painter.begin(generator):
            return failure
        scene.render(painter, target, source)
        painter.end()
        return None if path.is_file() else failure
    # Opaque format: painting into a non-premultiplied ARGB image is many times slower.
    image = QImage(size * PNG_SCALE, QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(PNG_SCALE)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    scene.render(painter, target, source)
    painter.end()
    return None if image.save(os.fspath(path)) else failure  # PNG, by the suffix
