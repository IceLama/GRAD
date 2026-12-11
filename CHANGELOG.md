# Changelog

All notable changes to GRAD are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The section of a version becomes the notes of its GitHub Release.

## [2.0.0] - 2026-12-11

GRAD 2 is a new program written from scratch (PySide6 and pyqtgraph instead of PyQt5 and matplotlib). It
reads GRAD 1 `.grad` files and saves projects in a new format, `.gradproj`. The Windows build needs no
installation: unzip it and run `GRAD.exe`.

### Added

- **Projects** (`.gradproj`): the loaded data, formulas, processing journal and saved calibrations in one file.
  The loaded data is never changed.
- **Processing journal with undo and redo** for every change to the data: cut a range (with a time gap or
  spliced), keep a range, subtract the mean or median of a range, shift samples.
- **Import wizard** with a live preview of the parsed rows and warnings:
  - delimited text files: any delimiter, decimal point or comma, UTF-8, Windows-1251, CP866 or KOI8-R, header,
    units and skipped rows, a time column in seconds, as time of day (HH:MM:SS) or as date and time, or no time
    column and a sample rate;
  - TNWorks file sets (one or several channels per file);
  - GRAD 1 `.grad` files, formulas included.
- **Formulas** define new parameters in a safe expression language: arithmetic, comparisons, `where`,
  `between`, `clip`, `min`, `max`, `round`, trigonometric and other functions. The editor highlights the text,
  completes parameter and function names and checks the formula while you type. GRAD 1 formulas, including
  `np.where` statements, are translated where the meaning carries over exactly.
- **Time plots**: stacked or overlaid, fast on long records (millions of samples), a crosshair with values, a
  time-of-day axis, range selection with statistics (min, max, mean, standard deviation, RMS, count, gaps) and
  actions on the range. Plots are saved as PNG or SVG.
- **Spectrum** (FFT or Welch) of the parameters on a range, with the peak frequency.
- **XY plots** with the line of a saved calibration.
- **Calibration**: single and multiple linear regression, with or without an intercept, on the whole record or
  a range taken from a time plot. Coefficients with standard errors, 95 % confidence intervals and VIF;
  R², residual statistics, condition number and warnings; residual and measured-against-fitted plots. Results
  are saved in the project.
- **Calibration protocol**: a self-contained HTML page with the project, journal, formulas and the chosen
  calibrations.
- **CSV export** of chosen parameters, for the whole record or a range, with a chosen delimiter, decimal
  separator and an optional units row.
- **Copying tables** (statistics, coefficients) to Excel keeps full precision and uses the system decimal
  separator.
- **Error handling**: an unexpected error opens a dialog with details to copy and is written to a log; the
  program keeps running.
- **Windows build** attached to each GitHub Release, and a user guide in Russian (`docs/user-guide.md`).

### Changed since GRAD 1

- Formulas are stored in the project by parameter name, not in an extra `__Формулы__` column of the data.
- A formula always defines a new parameter; the loaded parameters can no longer be overwritten, so the warning
  "НЕ ДОБАВЛЯТЬ ФОРМУЛЫ В ИСХОДНЫЕ ПАРАМЕТРЫ!" is no longer needed.
- A `Time` column is not required, and no sample rate is assumed: the time column and the sample rate are
  settings of the project.
- Values are never rounded when stored or computed; numbers are rounded only when shown, by significant
  digits.
- Projects are created directly from the source files; there is no separate import step that writes a
  `.grad` text file.
- Plots redraw by themselves after every change.

### Removed

- Python code in formulas (`data.loc[...]`, `np.` functions run through `exec`); use the formula language.

### Not yet in 2.0.0

- Filling gaps by interpolation and the values table of GRAD 1.
- Joining several text files one after another in the import wizard (TNWorks sets are supported).

[2.0.0]: https://github.com/IceLama/GRAD/releases/tag/v2.0.0
