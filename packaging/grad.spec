# PyInstaller spec for the GRAD bundle: one folder, windowed. Build from the repository root:
#
#     uv sync --group build
#     uv run --group build pyinstaller packaging/grad.spec --noconfirm
#
# Output: dist/GRAD/GRAD.exe (GRAD on Linux) with its files in dist/GRAD/_internal. The release workflow
# (.github/workflows/release.yml) zips that folder. Design notes: docs/architecture.md, "Packaging and release".
#
# PyInstaller runs this file with SPECPATH, DISTPATH, Analysis, PYZ, EXE and COLLECT defined.

import sys
from importlib.metadata import metadata
from pathlib import Path

from packaging.version import Version
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = Path(SPECPATH).parent
APP_NAME = "GRAD"

# The installed `grad` distribution gives the version for the exe's file properties. The same metadata is
# copied into the bundle below, because grad.__version__ reads it at run time.
GRAD_METADATA = metadata("grad")
VERSION = GRAD_METADATA["Version"]
DESCRIPTION = GRAD_METADATA["Summary"]

# The Qt platform plugin GRAD cannot start without, per build platform.
PLATFORM_PLUGIN = {"win32": "qwindows.dll", "linux": "libqxcb.so", "darwin": "libqcocoa.dylib"}

# Modules GRAD never uses that would otherwise be pulled in by optional imports of its dependencies.
EXCLUDES = [
    "tkinter",
    "_tkinter",
    "matplotlib",
    "IPython",
    "jedi",
    "pytest",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "OpenGL",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
]


def version_resource():
    """The Windows version resource (Explorer > Properties > Details) for `VERSION`."""
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    numbers = (Version(VERSION).release + (0, 0, 0, 0))[:4]
    strings = {
        "CompanyName": APP_NAME,
        # Task Manager and the "Open with" list show FileDescription as the program's name.
        "FileDescription": APP_NAME,
        "Comments": DESCRIPTION,
        "FileVersion": VERSION,
        "InternalName": APP_NAME,
        "OriginalFilename": f"{APP_NAME}.exe",
        "ProductName": APP_NAME,
        "ProductVersion": VERSION,
    }
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1),
        kids=[
            StringFileInfo([StringTable("040904B0", [StringStruct(k, v) for k, v in strings.items()])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )


def check_platform_plugin(binaries):
    """Stop the build if the Qt platform plugin for this OS is not among the collected `binaries`."""
    plugin = PLATFORM_PLUGIN.get(sys.platform)
    if plugin is None:
        return
    found = any(Path(dest).parts[-2:] == ("platforms", plugin) for dest, _, _ in binaries)
    if not found:
        raise SystemExit(f"The Qt platform plugin platforms/{plugin} was not collected; the bundle would not start.")


a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    datas=collect_data_files("grad") + copy_metadata("grad"),
    excludes=EXCLUDES,
    noarchive=False,
)
check_platform_plugin(a.binaries)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    icon=str(ROOT / "packaging" / "grad.ico"),
    version=version_resource() if sys.platform == "win32" else None,
    console=False,
    upx=False,
    strip=False,
    debug=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name=APP_NAME,
    upx=False,
    strip=False,
)
