"""Start a built GRAD bundle on a project and check that it really runs.

    uv run python tools/make_test_project.py --hours 0.1 --out smoke.gradproj
    uv run python tools/smoke_test_bundle.py dist/GRAD/GRAD.exe smoke.gradproj

The release workflow runs this on the Windows bundle before zipping it. A windowed exe has no console, so the
check reads what GRAD leaves in its user data folder instead:

- the log (`logs/grad.log`) gains the line `GRAD <version> started`: the exe starts, the Qt platform plugin
  loads, and the package metadata that gives the version was bundled;
- the project becomes the first entry of the recent-projects list in `settings.ini`: the window was built and
  the project file (parquet inside a ZIP) was read;
- no unhandled exception is logged, and the process is still running a few seconds later.

Then the process is stopped. The user data folder is GRAD's own (`%APPDATA%/GRAD` on Windows,
`$XDG_DATA_HOME/GRAD` or `~/.local/share/GRAD` elsewhere) unless `--data-dir` names the folder the command
writes to. Running it on your own account adds the project to your recent list. Exit code 0 means the bundle
passed, 1 that it failed (the reason is printed).
"""

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

#: Default seconds to wait for the log line and the recent entry; the first start of a fresh bundle on a CI
#: runner can be slow while antivirus scans it.
DEFAULT_TIMEOUT_S = 120.0
#: Default seconds the process must keep running after the project opened.
DEFAULT_SETTLE_S = 5.0
POLL_S = 0.25
APP_FOLDER = "GRAD"
LOG_FILE = Path("logs") / "grad.log"
SETTINGS_FILE = "settings.ini"
RECENT_KEY = "recent_projects"
#: Text in the log that means the run failed (see `grad.ui.app`).
ERROR_MARKERS = ("Unhandled exception", " ERROR ", " CRITICAL ")


class SmokeTestFailed(Exception):
    """The bundle did not pass; the message says why."""


@dataclass
class Observation:
    """What the smoke test has seen so far."""

    log: str = ""
    recent: list[Path] = field(default_factory=list)


def default_data_dir(platform: str = sys.platform, env: Mapping[str, str] = os.environ) -> Path:
    """GRAD's user data folder (`QStandardPaths.AppDataLocation` for the application name GRAD)."""
    if platform == "win32":
        appdata = env.get("APPDATA")
        if not appdata:
            raise SmokeTestFailed(
                "APPDATA is not set, so GRAD's user data folder is unknown; pass --data-dir."
            )
        return Path(appdata) / APP_FOLDER
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_FOLDER
    data_home = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data_home) / APP_FOLDER


def started_line(version: str) -> str:
    """The text GRAD logs when it starts (`grad.ui.app.setup_logging`)."""
    return f"GRAD {version} started"


def log_problems(log: str) -> list[str]:
    """The lines of `log` that report an error."""
    return [line for line in log.splitlines() if any(marker in line for marker in ERROR_MARKERS)]


def read_log(log_file: Path, offset: int) -> str:
    """The text written to `log_file` after its first `offset` bytes ("" while it does not exist)."""
    try:
        with log_file.open("rb") as stream:
            stream.seek(offset)
            data = stream.read()
    except FileNotFoundError:
        return ""
    return data.decode("utf-8", errors="replace")


def read_recent(settings_file: Path) -> list[Path]:
    """The recent-projects list of a GRAD `settings.ini`, newest first ([] while it does not exist)."""
    if not settings_file.is_file():
        return []
    from PySide6.QtCore import QSettings  # only here, so the rest needs no Qt

    value = QSettings(os.fspath(settings_file), QSettings.Format.IniFormat).value(RECENT_KEY, [])
    # An INI file gives back a one-item list as a plain string, and an empty list as None.
    items = [value] if isinstance(value, str) else list(value) if isinstance(value, list | tuple) else []
    return [Path(item) for item in items if isinstance(item, str) and item]


def same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _observe(data_dir: Path, log_offset: int) -> Observation:
    return Observation(read_log(data_dir / LOG_FILE, log_offset), read_recent(data_dir / SETTINGS_FILE))


def _opened(seen: Observation, project: Path, version: str) -> bool:
    return started_line(version) in seen.log and bool(seen.recent) and same_file(seen.recent[0], project)


def _fail(reason: str, seen: Observation) -> SmokeTestFailed:
    tail = "\n".join(seen.log.splitlines()[-30:])
    return SmokeTestFailed(f"{reason}\n--- log ---\n{tail}" if tail else f"{reason} (nothing was logged)")


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def smoke_test(
    command: Sequence[str],
    project: Path,
    *,
    version: str,
    data_dir: Path,
    timeout: float = DEFAULT_TIMEOUT_S,
    settle: float = DEFAULT_SETTLE_S,
    env: Mapping[str, str] | None = None,
) -> Observation:
    """Run `command` (which must open `project`) and check it as described in the module docstring.

    Returns what was seen; raises `SmokeTestFailed` with the reason and the end of the log otherwise. The
    process is stopped in any case.
    """
    if not project.is_file():
        raise SmokeTestFailed(f"The project {project} does not exist.")
    log_file = data_dir / LOG_FILE
    log_offset = log_file.stat().st_size if log_file.is_file() else 0
    process = subprocess.Popen(
        list(command),
        env=None if env is None else dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + timeout
        seen = _observe(data_dir, log_offset)
        while True:
            if log_problems(seen.log):
                raise _fail("GRAD logged an error while starting.", seen)
            if _opened(seen, project, version):
                break
            code = process.poll()
            if code is not None:
                raise _fail(f"GRAD exited with code {code} before the project opened.", seen)
            if time.monotonic() > deadline:
                if started_line(version) not in seen.log:
                    raise _fail(
                        f"After {timeout:g} s, {log_file} has no line {started_line(version)!r}.", seen
                    )
                raise _fail(
                    f"After {timeout:g} s, {project} is not the first recent project in "
                    f"{data_dir / SETTINGS_FILE}.",
                    seen,
                )
            time.sleep(POLL_S)
            seen = _observe(data_dir, log_offset)

        time.sleep(settle)
        seen = _observe(data_dir, log_offset)
        if log_problems(seen.log):
            raise _fail("GRAD logged an error after opening the project.", seen)
        code = process.poll()
        if code is not None:
            raise _fail(f"GRAD exited with code {code} within {settle:g} s of opening the project.", seen)
        return seen
    finally:
        _stop(process)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start a built GRAD bundle on a project and check it runs.")
    parser.add_argument("exe", type=Path, help="the bundle's executable, e.g. dist/GRAD/GRAD.exe")
    parser.add_argument("project", type=Path, help="a .gradproj file for the exe to open")
    parser.add_argument(
        "--version", help="the version the exe must log (default: the installed grad version)"
    )
    parser.add_argument("--data-dir", type=Path, help="GRAD's user data folder (default: the platform's)")
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="seconds to wait for the start"
    )
    parser.add_argument("--settle", type=float, default=DEFAULT_SETTLE_S, help="seconds it must keep running")
    args = parser.parse_args(argv)

    if args.version is None:
        from grad import __version__

        args.version = __version__
    project = args.project.absolute()
    try:
        data_dir = args.data_dir if args.data_dir is not None else default_data_dir()
        if not args.exe.is_file():
            raise SmokeTestFailed(f"The executable {args.exe} does not exist.")
        smoke_test(
            [os.fspath(args.exe.absolute()), os.fspath(project)],
            project,
            version=args.version,
            data_dir=data_dir,
            timeout=args.timeout,
            settle=args.settle,
        )
    except SmokeTestFailed as exc:
        print(f"Smoke test failed: {exc}", file=sys.stderr)
        return 1
    print(f"Smoke test passed: GRAD {args.version} started, opened {project.name} and kept running.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
