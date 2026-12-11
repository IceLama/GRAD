import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PySide6.QtCore import QSettings

import grad
import smoke_test_bundle as smoke

if TYPE_CHECKING:
    from conftest import GradprojFactory

# Runs GRAD from source as the bundle would run: `run(argv, data_dir=...)` keeps the user data folder in the
# test's temporary folder on every OS.
REAL_APP = (
    "import sys; from pathlib import Path; from grad.ui.app import run; "
    "sys.exit(run(sys.argv[2:], data_dir=Path(sys.argv[1])))"
)

# Stands in for a bundle: argv = data dir, project, mode. Writes what GRAD writes, or misbehaves on purpose.
FAKE_APP = """
import sys, time
from pathlib import Path
from PySide6.QtCore import QSettings
data_dir, project, mode = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
if mode == "exit":
    sys.exit(3)
(data_dir / "logs").mkdir(parents=True, exist_ok=True)
version = "0+unknown" if mode == "no-metadata" else sys.argv[4]
with open(data_dir / "logs" / "grad.log", "a", encoding="utf-8") as log:
    log.write(f"2026-12-11 10:00:00,000 INFO grad: GRAD {version} started: Python 3.12\\n")
    if mode == "crash-on-start":
        log.write("2026-12-11 10:00:01,000 ERROR grad: Unhandled exception\\nTraceback ...\\n")
if mode != "no-recent":
    settings = QSettings(str(data_dir / "settings.ini"), QSettings.Format.IniFormat)
    settings.setValue("recent_projects", [project])
    settings.sync()
if mode == "crash-later":
    time.sleep(0.3)
    sys.exit(1)
if mode == "error-later":
    time.sleep(0.3)
    with open(data_dir / "logs" / "grad.log", "a", encoding="utf-8") as log:
        log.write("2026-12-11 10:00:02,000 ERROR grad: Unhandled exception\\nTraceback ...\\n")
time.sleep(60)
"""


def fake(data_dir: Path, project: Path, mode: str, version: str = "9.9.9") -> list[str]:
    return [sys.executable, "-c", FAKE_APP, os.fspath(data_dir), os.fspath(project), mode, version]


@pytest.fixture
def project(gradproj_factory: "GradprojFactory") -> Path:
    return gradproj_factory("Полёт, 1. test.gradproj")


# --- helpers ----------------------------------------------------------------------------------------------


def test_default_data_dir_per_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert smoke.default_data_dir("win32", {"APPDATA": r"C:\Users\Тест\AppData\Roaming"}) == (
        Path(r"C:\Users\Тест\AppData\Roaming") / "GRAD"
    )
    assert smoke.default_data_dir("linux", {"XDG_DATA_HOME": "/data home"}) == Path("/data home/GRAD")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert smoke.default_data_dir("linux", {}) == tmp_path / ".local" / "share" / "GRAD"
    assert smoke.default_data_dir("linux", {"XDG_DATA_HOME": ""}) == tmp_path / ".local" / "share" / "GRAD"
    assert smoke.default_data_dir("darwin", {}) == tmp_path / "Library" / "Application Support" / "GRAD"


def test_default_data_dir_needs_appdata_on_windows() -> None:
    with pytest.raises(smoke.SmokeTestFailed, match="APPDATA"):
        smoke.default_data_dir("win32", {})


def test_log_problems() -> None:
    log = (
        "2026-12-11 10:00:00,000 INFO grad: GRAD 2.0.0 started\n"
        "2026-12-11 10:00:01,000 ERROR grad: Unhandled exception\n"
        "Traceback (most recent call last):\n"
        "2026-12-11 10:00:02,000 INFO grad: ERRORS in a parameter name are not errors\n"
    )
    assert smoke.log_problems(log) == ["2026-12-11 10:00:01,000 ERROR grad: Unhandled exception"]
    assert smoke.log_problems("") == []
    assert smoke.log_problems("2026-12-11 10:00:00,000 CRITICAL grad: boom") != []


def test_read_log_from_an_offset(tmp_path: Path) -> None:
    log = tmp_path / "grad.log"
    assert smoke.read_log(log, 0) == ""
    log.write_bytes("старый запуск\n".encode())
    offset = log.stat().st_size
    with log.open("ab") as stream:
        stream.write("новый запуск\n".encode())
    assert smoke.read_log(log, offset) == "новый запуск\n"
    assert smoke.read_log(log, 0) == "старый запуск\nновый запуск\n"


def test_read_recent(tmp_path: Path) -> None:
    settings_file = tmp_path / "settings.ini"
    assert smoke.read_recent(settings_file) == []
    settings = QSettings(os.fspath(settings_file), QSettings.Format.IniFormat)
    settings.setValue("recent_projects", ["/data/Полёт, 1. test.gradproj"])
    settings.sync()
    assert smoke.read_recent(settings_file) == [Path("/data/Полёт, 1. test.gradproj")]
    settings.setValue("recent_projects", ["/a b/1.gradproj", "/c/2.gradproj"])
    settings.sync()
    assert smoke.read_recent(settings_file) == [Path("/a b/1.gradproj"), Path("/c/2.gradproj")]
    settings.setValue("recent_projects", [])
    settings.sync()
    assert smoke.read_recent(settings_file) == []


# --- running ----------------------------------------------------------------------------------------------


def test_passes_on_grad_from_source(project: Path, tmp_path: Path) -> None:
    data_dir = tmp_path / "Данные GRAD"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    command = [sys.executable, "-c", REAL_APP, os.fspath(data_dir), os.fspath(project)]
    seen = smoke.smoke_test(
        command, project, version=grad.__version__, data_dir=data_dir, timeout=60, settle=1, env=env
    )
    assert smoke.started_line(grad.__version__) in seen.log
    assert smoke.same_file(seen.recent[0], project)


def test_passes_after_an_earlier_run_logged_errors(project: Path, tmp_path: Path) -> None:
    log = tmp_path / "logs" / "grad.log"
    log.parent.mkdir()
    log.write_text("2026-12-10 09:00:00,000 ERROR grad: Unhandled exception\n", encoding="utf-8")
    seen = smoke.smoke_test(
        fake(tmp_path, project, "ok"), project, version="9.9.9", data_dir=tmp_path, settle=0.5
    )
    assert smoke.log_problems(seen.log) == []


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("exit", "exited with code 3 before the project opened"),
        ("crash-on-start", "logged an error while starting"),
        ("crash-later", "exited with code 1 within"),
        ("error-later", "logged an error after opening"),
    ],
)
def test_fails_when_grad_misbehaves(project: Path, tmp_path: Path, mode: str, message: str) -> None:
    with pytest.raises(smoke.SmokeTestFailed, match=message):
        smoke.smoke_test(fake(tmp_path, project, mode), project, version="9.9.9", data_dir=tmp_path, settle=1)


def test_fails_without_the_version_line(project: Path, tmp_path: Path) -> None:
    # A bundle without the package metadata logs `GRAD 0+unknown started`.
    with pytest.raises(smoke.SmokeTestFailed, match="has no line 'GRAD 9.9.9 started'") as info:
        smoke.smoke_test(
            fake(tmp_path, project, "no-metadata"), project, version="9.9.9", data_dir=tmp_path, timeout=2
        )
    assert "GRAD 0+unknown started" in str(info.value)  # the end of the log is shown


def test_fails_when_the_project_does_not_open(project: Path, tmp_path: Path) -> None:
    with pytest.raises(smoke.SmokeTestFailed, match="is not the first recent project"):
        smoke.smoke_test(
            fake(tmp_path, project, "no-recent"), project, version="9.9.9", data_dir=tmp_path, timeout=2
        )


def test_fails_on_a_missing_project(tmp_path: Path) -> None:
    missing = tmp_path / "нет.gradproj"
    with pytest.raises(smoke.SmokeTestFailed, match="does not exist"):
        smoke.smoke_test(fake(tmp_path, missing, "ok"), missing, version="9.9.9", data_dir=tmp_path)


def test_main_reports_a_missing_exe(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exe = tmp_path / "GRAD.exe"
    assert smoke.main([os.fspath(exe), os.fspath(project), "--data-dir", os.fspath(tmp_path)]) == 1
    assert "does not exist" in capsys.readouterr().err
