# GRAD

Desktop tool for flight-test data: load recordings, derive parameters with formulas, inspect them on
time plots, and compute strain-gauge calibration coefficients by regression.

![GRAD main window: parameter list, a stacked time plot with a selected range and its statistics, the processing log and the formulas panel](docs/images/main-window.png)

- **Load** delimited text files (any delimiter, decimal comma, Windows-1251 and other encodings, time in
  seconds, as time of day or as date and time), TNWorks file sets and GRAD v1 `.grad` files, with a live
  preview.
- **Derive** new parameters with formulas in a small, safe expression language (`where`, `between`,
  trigonometry and more), with highlighting, completion and live checks.
- **Inspect** long records on fast time plots: stacked or overlaid, crosshair readout, range statistics,
  cut, crop and zero offset on a range, spectrum, XY plots.
- **Calibrate** strain gauges by single or multiple linear regression, with coefficient statistics, residual
  plots and an HTML calibration protocol.
- **Never lose data**: the loaded data stays unchanged, every change to it can be undone, values are never
  rounded.

The user interface and the [user guide](docs/user-guide.md) are in Russian.

## Download

Windows 10 (1809+) or 11, 64-bit: download `GRAD-<version>-windows-x64.zip` from the
[latest release](https://github.com/IceLama/GRAD/releases/latest), extract it and run `GRAD.exe`. No
installation is needed. The exe is not signed, so on first start Windows SmartScreen asks for confirmation
(**More info** → **Run anyway**).

What changed in each version: [CHANGELOG.md](CHANGELOG.md).

## Run from source

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 if it is missing.

```bash
uv sync
```

```bash
uv run grad
```

Try it on a generated 2-hour, 100 Hz flight (10 parameters, 720,000 samples each; add `--clock` for a
time-of-day time column), then drop parameters from the list onto the plot:

```bash
uv run python tools/make_test_project.py --hours 2 --rate 100 --out flight.gradproj
```

```bash
uv run grad flight.gradproj
```

Run the checks:

```bash
uv run ruff check
```

```bash
uv run pyright
```

```bash
uv run pytest
```

## Build and release

Build the bundle (one folder, `dist/GRAD`) on the platform it is for:

```bash
uv sync --group build
```

```bash
uv run --group build pyinstaller packaging/grad.spec --noconfirm
```

Releases are made by GitHub Actions (`.github/workflows/release.yml`). Set the version in `pyproject.toml`,
add its section to `CHANGELOG.md`, then push a tag `v<version>` (or `v<version>-rc.1` for a pre-release).
The workflow runs the checks, builds the Windows bundle, starts it on a test project, and attaches
`GRAD-<version>-windows-x64.zip` to a GitHub Release. Details: [docs/architecture.md](docs/architecture.md),
"Packaging and release".

## Layout

- `src/grad/core`: data logic, no Qt.
- `src/grad/ui`: PySide6 + pyqtgraph interface.
- `packaging/`: PyInstaller spec, launcher and the Windows icon.
- `tools/`: developer scripts: `make_test_project.py` (generated test data), `make_icon.py` (the Windows icon
  from the logo), `smoke_test_bundle.py` (checks a built bundle).
- `docs/architecture.md`: design of v2. `docs/user-guide.md`: user guide (Russian).
- `legacy/`: GRAD v1 (PyQt5), kept for reference only, tagged `v1.0`. Its user manual is
  `legacy/README.md`.
