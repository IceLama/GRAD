# GRAD

Desktop tool for flight-test data: load recordings, derive parameters with formulas, inspect them on
time plots, and compute strain-gauge calibration coefficients by regression.

**Status: v2 in development.** The application opens projects and CSV files and shows time, XY and
spectrum plots; formulas, calibration and the import dialog are still to come.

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
uv run pytest
```

## Layout

- `src/grad/core`: data logic, no Qt.
- `src/grad/ui`: PySide6 + pyqtgraph interface.
- `tools/`: developer scripts, e.g. `make_test_project.py` (generated test data).
- `docs/architecture.md`: design of v2.
- `legacy/`: GRAD v1 (PyQt5), kept for reference only, tagged `v1.0`. Its user manual is
  `legacy/README.md`.
