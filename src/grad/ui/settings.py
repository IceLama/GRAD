"""Where GRAD keeps its per-user files, and the recent-projects list.

Everything lives in the user data folder (`QStandardPaths.AppDataLocation`, e.g. `%APPDATA%/GRAD` on Windows,
`~/.local/share/GRAD` on Linux): `settings.ini` for settings and `logs/` for the error log.
"""

import os
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

from grad.ui import strings

SETTINGS_FILE = "settings.ini"
LOG_FOLDER = "logs"
MAX_RECENT = 10
RECENT_KEY = "recent_projects"


def user_data_dir() -> Path:
    """The user data folder of GRAD. Uses the application name, so call it after creating the QApplication."""
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    return Path(location) if location else Path.home() / f".{strings.APP_NAME.lower()}"


def open_settings(data_dir: Path) -> QSettings:
    """The settings stored in `settings.ini` in `data_dir`."""
    return QSettings(os.fspath(data_dir / SETTINGS_FILE), QSettings.Format.IniFormat)


class RecentFiles:
    """The most recently opened or saved projects, newest first, kept in `settings`."""

    def __init__(self, settings: QSettings, limit: int = MAX_RECENT) -> None:
        self._settings = settings
        self._limit = limit

    def paths(self) -> list[Path]:
        value = self._settings.value(RECENT_KEY, [])
        # An INI file gives back a one-item list as a plain string, and an empty list as None.
        if isinstance(value, str):
            items: list[object] = [value]
        elif isinstance(value, list | tuple):
            items = list(value)
        else:
            items = []
        return [Path(item) for item in items if isinstance(item, str) and item][: self._limit]

    def add(self, path: Path) -> None:
        """Put `path` first, removing an older entry for the same file."""
        path = path.absolute()
        self._store([path, *(p for p in self.paths() if not _same(p, path))])

    def remove(self, path: Path) -> None:
        self._store([p for p in self.paths() if not _same(p, path)])

    def clear(self) -> None:
        self._store([])

    def _store(self, paths: list[Path]) -> None:
        self._settings.setValue(RECENT_KEY, [os.fspath(p) for p in paths[: self._limit]])
        self._settings.sync()


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
