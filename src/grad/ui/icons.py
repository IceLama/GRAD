"""Icons from `grad.resources`, loaded with `importlib.resources` so they work from any working directory and
from an installed wheel."""

from functools import cache
from importlib import resources

from PySide6.QtGui import QIcon, QPixmap

#: Icon names, i.e. file names in `grad/resources/icons` without `.png`.
ICON_NAMES: tuple[str, ...] = ("copy", "export", "help", "logo", "new_from_files", "open", "save", "save_as")


@cache
def icon(name: str) -> QIcon:
    """The icon `name` (one of `ICON_NAMES`). Needs a running QGuiApplication."""
    if name not in ICON_NAMES:
        raise KeyError(f"Unknown icon {name!r}; known icons: {', '.join(ICON_NAMES)}.")
    data = resources.files("grad.resources").joinpath("icons", f"{name}.png").read_bytes()
    pixmap = QPixmap()
    if not pixmap.loadFromData(data, "PNG"):
        raise ValueError(f"Icon {name!r} is not a readable PNG image.")
    return QIcon(pixmap)
