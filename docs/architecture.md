# GRAD v2 architecture

## Goals

- Load flight-test recordings (text/CSV now, other formats later) into one project.
- Derive new parameters with formulas and inspect raw and derived parameters on time plots.
- Compute strain-gauge calibration coefficients by single and multiple linear regression.
- Never lose information: raw data stays intact, every change can be undone, results keep full precision.
- Keep the data logic testable without a GUI.

## Layers

| Layer | Package | Rules |
|---|---|---|
| Core | `grad.core` | Pure Python + numpy/pandas/scipy/statsmodels. **No Qt imports.** Owns the data model, loaders, formula interpreter, pipeline, project I/O and regression. Raises `GradError` subclasses with messages fit to show the user. |
| Loaders | `grad.core.loaders` | One module per source format behind a common `Loader` interface: `preview` parses the first rows and reports detected options (encoding, delimiter, decimal separator, time column) and warnings; `load` returns a `Project`. Values that are not numbers are reported, never kept as text silently. Formats: delimited text (`csv`), TNWorks single-parameter files (`tnworks`) and GRAD v1 `.grad` files (`legacy_grad`, see [GRAD v1 files](#grad-v1-files)). `peek_lines` reads a file's first lines as text even when `preview` cannot parse it. `merge` combines loaded projects (one after another, or side by side). |
| Export | `grad.core.export`, `grad.core.report` | Writes working data to CSV for other tools and the calibration protocol to HTML. See [Export](#export). |
| UI | `grad.ui` | PySide6 + pyqtgraph. Calls core, renders results, collects user intent. **Never mutates data directly**: it asks core to append an operation. Panels in `ui.panels`, plot widgets in `ui.plots`, dialogs in `ui.dialogs`, user-facing Russian text in `ui/strings.py`. |
| Resources | `grad.resources` | Icons and other assets, loaded with `importlib.resources`. |

Dependencies point one way: `ui -> core`. Core never imports from `ui`, and nothing imports from `legacy/`.

## Data model

A project consists of:

- **Raw data**: the columns as loaded. Immutable after load; stored once.
- **Metadata**: source file info, time column name, sample rate (given or derived from the time column),
  time origin, units, and anything else describing the recording. Nothing about the recording is hardcoded.
  The time column is always float64 seconds; clock times (`HH:MM:SS`, date and time) are converted to seconds
  since midnight, and the calendar date of that midnight, when the source has one, is the time origin.
  The `clock_time` flag records that the time column holds such clock time, so plots can label the time of day;
  it is false for plain seconds and for projects without a time column. Merging inputs whose time columns
  disagree on it is refused when their times are combined (one after another, or side by side on time).
- **Parameters**: the list of parameter names with per-parameter info (origin raw/derived, unit, display name).
- **Journal**: an ordered list of operations (e.g. rename, delete parameter, time shift, cut range,
  fill gaps). Each operation is a small serialisable record with its arguments, not a data snapshot.
  Values an operation computes from the data when it is appended (e.g. the offset removed by a zero-offset
  correction) are stored in the record too, so a replay reproduces exactly what the user saw.
- **Formulas**: a mapping `parameter name -> expression` that defines **derived** parameters only.
  Formulas never overwrite raw parameters. Expressions are parsed into an AST and evaluated by our own
  interpreter with a whitelist of functions; user text is never passed to `eval`/`exec`. See
  [Formulas](#formulas). Formula edits are changes to this mapping, not journal operations.
- **Calibrations**: saved regression setups and their results (inputs, range, coefficients, statistics).

## Formulas

A formula is one expression in a subset of Python syntax, parsed with `ast.parse(mode="eval")` and checked
node by node; anything not listed here is refused with the offending token and its position in the text.

- **Values**: numbers; parameter names, bare when they are identifiers, otherwise in backticks
  (`` `Ny.1` ``, `` `M изг` ``; a backtick inside a name is written twice). Constants `pi` and `e`. A bare
  name that is a Python keyword, `pi`, `e` or starts with `__` needs backticks to mean a parameter.
- **Operators**: `+ - * / ** %`, unary minus, comparisons (chains like `0 < x < 1` allowed), `& | ~` for
  element-wise logic on conditions, parentheses. `and`/`or`/`not` are refused with a hint to use `& | ~`.
  `&` and `|` bind tighter than comparisons, as in Python, so their operands must be conditions: the error
  for `a > 0 & b < 1` asks for parentheses.
- **Functions** (numpy, element-wise): `sin cos tan arcsin arccos arctan arctan2 sinh cosh tanh sqrt abs exp
  log log10 floor ceil round(x, n) min(a, b) max(a, b) clip(x, lo, hi) where(cond, a, b) deg2rad rad2deg`,
  and `between(t1, t2)`, the mask `t1 <= time < t2` over the working time axis.
- **Evaluation**: float64 arrays, scalars broadcast, IEEE results (division by zero gives inf or NaN, NaN
  propagates through `min`/`max`), no rounding. A condition used as a value counts as 1.0 or 0.0.
- **Dependencies** come from the names a formula refers to. Formulas are evaluated in topological order, so
  the order they were added in does not matter. Adding or changing a formula is refused if its text does not
  parse, if it targets a raw parameter, or if it refers to itself or closes a cycle (the error shows the
  cycle path). Unknown names are allowed at that point, so a formula may be added before the one it uses.
- **Evaluation errors are per formula**: a formula that cannot be evaluated (unknown name, cycle in a loaded
  file, text that does not parse) and every formula depending on it are left out of the working data and
  listed with their errors; all other formulas are still computed.
- **Rename** of a parameter rewrites every formula that refers to it, changing only the name in place.
- **Legacy formulas**: GRAD v1 formulas (pandas `eval` text such as `A + B`, or Python statements
  `data.loc[:, 'X'] = np.where(...)` that v1 ran through `exec`) are translated into this syntax where the
  meaning carries over exactly; v1's `>`/`<=` time bounds are kept as written rather than rewritten with
  `between`. A v1 formula that cannot be translated is kept as text, flagged as legacy, never evaluated, and
  reported as an error so the UI can show it for manual translation.
- **Editing support**: `highlight(text)` splits any text, finished or not, into spans (number, parameter name,
  quoted name, function, constant, keyword, operator, bracket, error) for the editor's colours; it never raises,
  so the editor never re-implements the language. `check_formula(formulas, name, text, original=...)` tries an
  edit on the (immutable) formula set without applying it and returns the error (with its position), the names
  the text uses, those that are not defined yet (allowed, shown as a warning) and the formulas that use `name`.

### GRAD v1 files

`LegacyGradLoader` reads a v1 `.grad` file into a project behind the common loader interface. Every v1 column
without a formula is raw. A column with a formula becomes a derived parameter defined by the translated
formula, and the values v1 stored for it are dropped, since the formula recomputes them from the raw inputs
(v1 had also rounded them). Those stored values are kept as a raw parameter `<name> (v1)` only where they are
needed: as the previous values a v1 statement keeps (`np.where(..., data['X'])`), when the formula could not
be translated or would close a cycle (it then stays as v1 text, flagged as legacy, and `preview` lists it with
the reason so the user can rewrite it), or when the translated formula cannot be evaluated on the file's
columns (it refers to a column the file lacks, directly or through another formula). A formula on the time column is ignored with a warning. A `Time`
column that v1 generated (whole second + sample index / 1000) is rebuilt as `start + i / fs` unless the options
say to keep it.

## Pipeline

```
raw data + time ──> apply journal (in order) ──> evaluate formulas (dependency order) ──> working data
```

- Working data is always *computed*: `working = pipeline(raw, journal, formulas)`. It is a cache, never saved.
  It holds the data, the time axis, the processing log (one line per journal operation) and the errors of
  formulas that could not be evaluated.
- The time axis is the time column, or `i / sample_rate` when there is none. Operations transform data and
  time together: cutting a range removes rows from both, splicing the cut shifts the time of later rows.
  While the journal runs, the time column is not an ordinary parameter: operations cannot target it, and it
  is written back from the time axis afterwards.
- Every operation has `apply(data, time) -> (data, time)`, a one-line Russian description for the
  processing log (it lives with the operation in core, so the log reads the same wherever it is shown) and
  `to_dict`/`from_dict` for `project.json`.
- **Undo** drops the last journal operation; **redo** appends it again. Appending a new operation clears the
  redo list, which is kept in memory only. An operation that fails on the current data is refused with an
  error and never enters the journal.
- Journal results are cached per journal prefix, so undo, redo and appending one operation recompute at most
  one operation instead of replaying the whole journal.
- Formulas are evaluated after the journal, in topological order of their references, over the working
  data (the time column included); cycles and unknown names are reported as errors naming the parameter,
  not as silent failures.
- Values are never rounded in storage or computation. Rounding happens only at display time, by
  significant digits (e.g. `.6g`).

## Calibration and analysis

Calibrations and analyses read the working data; they never change it and are not journal operations.
Time ranges are half-open, `t1 <= t < t2`, as for journal operations and `between`; no range means the whole
record.

**Calibration** (`grad.core.calibration.fit`) is an ordinary least squares fit (statsmodels OLS) of a target
parameter on one or more regressors, with or without an intercept.

- Rows with NaN or ±inf in any used column are left out and counted (`n_used`, `n_dropped`). Since ±inf
  usually means a formula divided by zero, a fit that dropped such rows carries a warning saying so.
- A fit is refused with an error, rather than returning meaningless numbers, when: a name is unknown or
  repeated, or the target is also a regressor; the range has no samples; there are no more usable rows than
  coefficients; regressors (with the intercept, if any) are exactly collinear; the target is constant.
  Every number in a result is therefore finite, which project.json requires.
- The result holds the inputs (target, regressors, intercept flag, range), each coefficient with its standard
  error and 95% confidence interval, R² and adjusted R², the residual standard deviation, the largest absolute
  residual, also as a percentage of the target's range over the used rows (the reduced error), the condition
  number, the VIF of each regressor when there are two or more, `n_used` and `n_dropped`, warnings, the time
  of the fit and its provenance: the journal length and the source files at fit time. A result is a snapshot;
  later edits to the journal or formulas do not change it.
- With an intercept, R² is measured around the mean of the target. Without one, it is measured around zero
  (the statsmodels and Excel LINEST convention), so the two are not comparable; the result says which.
- The condition number is that of the design matrix with each column scaled to unit length, so it does not
  depend on units (load in N or kN gives the same number). VIF is computed from the regressors with their
  means removed (the standard VIF), with or without an intercept.
- Warnings: condition number above 1e3 or any VIF above 10 means multicollinearity; fewer than 10 used rows
  means too few points. Warnings never stop a fit.
- `fitted_values(result, working)` evaluates a result's coefficients on working data over the result's range
  and returns time, measured, fitted and residual values of the rows a fit would use, for residual and
  measured-versus-fitted plots. On the data the fit was made from, the residuals match the fit's to rounding.
- The equation is written as formula text (names quoted as formulas quote them, numbers by significant
  digits, never fixed decimals), so a calibration can become a derived parameter without retyping it.

**Analysis** (`grad.core.analysis`):

- `range_stats`: min, max, mean, standard deviation (ddof = 1, stated in the result), RMS and the number of
  values over a range. Every sample weighs the same, whatever the time step. NaN values are ignored and
  counted; a range without samples or without values is an error.
- `spectrum`: single-sided amplitude spectrum by FFT (one window over the whole range) or Welch (averaged
  windowed segments), with window and detrending choices. Amplitudes are corrected for the window's coherent
  gain, so a sine of amplitude A peaks at about A with either method. The sample rate comes from project
  metadata; an unknown sample rate, NaN in the range, or time steps in the range that do not match 1/fs (a gap,
  a repeated sample, a wrong sample rate) are errors.

## Project file `.gradproj`

A ZIP archive (stored, no compression; parquet is already compressed) containing:

- `raw.parquet`: the raw data exactly as loaded, column names preserved (Cyrillic, dots and spaces allowed).
- `project.json`: `schema_version`, `meta`, `parameters`, `formulas`, `journal`, `calibrations`.
  Each journal entry is `{"op": "<kind>", ...arguments}`; an entry of unknown kind makes the file unreadable
  instead of being dropped, because skipping an operation would silently change the data.
  `formulas` maps each derived parameter to its formula text; a legacy (untranslated v1) formula is stored
  as `{"legacy": "<v1 text>"}` so the flag survives saving.
  `calibrations` is a list of calibration results in their JSON form. A damaged entry makes the file
  unreadable; fields this version does not know are kept and written back.

Opening a project reads both entries and runs the pipeline. `schema_version` allows forward migrations.
CSV is used only for import and export, never as the project format.

## Export

`grad.core.export.export_csv` writes the working data (journal and formulas applied) to a CSV file that the
CSV loader reads back with its default options and gets the same numbers:

- UTF-8 with a byte order mark (so spreadsheet programs detect Cyrillic names), one header row of parameter
  names, quoted only where a name needs it. The delimiter is `;` (default), `,` or a tab and the decimal
  separator `.` (default) or `,`; a comma cannot be both. An optional second header row holds the units (read
  back with the units row set to line 2).
- Time comes first: the project's time column, or a column named `Time` built from the time axis when the
  project has none (`Time (2)` and so on if a parameter already has that name). Then the chosen parameters
  in the order given, or every parameter. The time column is never written twice.
- An optional half-open time range `t1 <= t < t2` limits the rows; a range without samples is refused.
- Values are written with the shortest text that reads back as the same float64 (no rounding), NaN as an
  empty field, infinities as `inf` and `-inf`.
- Unknown or repeated parameters, an empty choice and names with line breaks are refused with `ExportError`.
  The file is written atomically, like project files.

**Calibration protocol** (`grad.core.report`): `protocol_html` builds one self-contained HTML page from a
project, its working data and chosen calibration results: project information (title, source files, sample rate,
time column, rows, duration), the processing log, the formulas with their units and errors, and per calibration
its inputs, equation, coefficient table, statistics, warnings and plots. Core draws nothing: the UI renders the
plots to PNG and passes the bytes, which are embedded as `data:` URIs, and the Russian headings, which live in
`ui/strings.py`. Every user text (names, formulas, file names) is escaped. Numbers are shown by significant
digits. A result whose provenance differs from the project's current state is marked as computed from earlier
data. `write_protocol` writes the page atomically.

## Application shell

`grad.ui.app.main` (the `grad` command) starts the Qt application with one `MainWindow`.

- **Project model**: `ui.project_model.ProjectModel` is a `QObject` adapter over the current core `Project`.
  It subscribes to the project and turns its changes into Qt signals: `project_changed` (another project or
  none), `data_changed` (working data must be read again), `journal_changed` (journal or redo list),
  `dirty_changed(bool)` and `file_changed` (Save as). It caches the working data. Its methods call core;
  a `GradError` becomes a `UserMessage` (a Russian heading chosen by action and error type, with core's
  English message under it) sent by the `error` signal, and the method returns False. Other exceptions
  are bugs and are not caught there.
- **Main window**: parameter list (left dock), plot tabs (centre; see [Plots](#plots)), formulas (bottom
  dock), processing log with Undo/Redo (right dock).
  Opening, creating or closing with unsaved changes asks Save / Don't save / Cancel. Save on a project
  without a file runs Save as; cancelling it, or a failed save, cancels the whole action. The current project
  is replaced only after the new one has loaded.
- **Unhandled exceptions**: `sys.excepthook` and `threading.excepthook` write the traceback to a rotating log
  (`logs/grad.log` in the user data folder, `QStandardPaths.AppDataLocation`) and show an error dialog with
  the message and a button that copies the details. The dialog is not blocking, and errors that arrive while
  it is open are added to it, so an exception in a slot never closes the application.
- **Settings** (recent files, window layout, last import and export choices) live in `settings.ini` in the
  same user data folder.
- **Import wizard** (File > New from files): page 1 picks the loader and its files; page 2 is a form bound to
  the loader's options with a live preview of the first 50 parsed rows (each column's kind, cells that are not
  numbers highlighted, warnings listed), editable units and the sample rate prefilled from the estimate. When
  `preview` fails on the file's structure the raw lines are shown with the error. Finishing loads the project in
  the wizard, so a load error is shown there; the current project is replaced only after that, and after
  "Save changes?".
- **Data menu**: Shift samples moves the selected raw parameters by N samples (`ShiftSamples`, one journal
  step; time and derived parameters are skipped with a note); the parameter list's context menu offers it too.
- **Formulas panel** (dock): the derived parameters with expression, unit and status (OK, the error, or a v1
  formula to rewrite) and an editor with highlighting from core `highlight`, completion of parameter names
  (quoted where needed), functions and constants, live validation through core `check_formula` with the error
  position underlined, and the names the formula uses and is used by.
- **Calibration panel** (one tab per window, from the Analysis menu or a time plot's Send to calibration):
  target, regressors, range (typed in seconds or as clock time, or a time plot's selection), intercept. It shows the equation by
  significant digits with a copy button, the coefficient table, the statistics with values over the core limits
  highlighted, the warnings, residuals against time and measured against fitted (with y = x), saves results to
  the project and lists, shows and deletes saved ones.
- **Copying tables** (range statistics, coefficients) puts tab-separated text and an HTML table on the
  clipboard. Numbers keep full precision (the shortest text that reads back as the same float64) and use the
  system locale's decimal separator, so spreadsheet programs read them as numbers.
- **Export dialogs**: CSV export picks parameters, the whole record or a range, the delimiter, the decimal
  separator and the units row; the protocol export picks the saved calibrations to include and the significant
  digits of its numbers.

## Plots

Plot widgets live in `grad.ui.plots`. They read `ProjectModel.working()` and change data only by appending
operations through `ProjectModel`, and they redraw by themselves on `data_changed`, keeping the view; there is
never a "redraw" button or message. Plots open as tabs of the main window: a project opens with one empty
time plot, the «Графики» menu opens more time and XY plots, and a time plot's range opens spectrum tabs.
Tabs are not saved in the project yet.

- **Time plot** (`time_plot.py`): time on X from the working data's time axis (`Project.time()` after the
  journal, so cut and cropped data line up). Stacked mode puts one row per parameter, with X axes linked and
  each row's Y axis labelled with name and unit; overlay mode puts several parameters on one Y axis with a
  legend. Parameters are added by dropping them from the parameter list. A trace whose parameter is missing
  from the working data (formula error, removed) stays listed, empty, with the reason, and comes back with
  the data. With `clock_time` set the time axis is labelled `HH:MM:SS`; a toggle switches to seconds.
- **Large records**: every curve uses pyqtgraph's clip-to-view and peak downsampling. Above a few points per
  pixel the curve is also fed from a min/max pyramid (`decimation.py`, numpy only) built once per data change,
  so a pan or zoom never touches every sample; every local minimum and maximum stays visible. This is display
  only: stored values are never changed, and readouts use the full data.
- **Crosshair**: one vertical line across all rows; a value panel shows the time and each parameter's value at
  the nearest sample, also before the first and after the last sample (the end sample is shown).
- **Range**: right-drag or the toolbar button selects a half-open range `t1 <= t < t2` on every row. A side
  panel shows core `range_stats` for each parameter; a range without values shows core's message in that row.
  Range actions append journal operations: Cut (gap or splice) and Crop act on every parameter; Zero offset
  acts on the ticked parameters, one `ZeroOffset` each, all checked before any is appended. Spectrum opens a
  spectrum tab; Send to calibration hands the range to the calibration panel.
- **XY plot** (`xy_plot.py`): one parameter against another as points, with an optional fitted line from a
  saved calibration result whose target and single regressor are the plotted parameters. Only points in view
  are drawn, one per point-sized pixel square once there are many, and the plot says when points are left out.
- **Spectrum** (`spectrum.py`): core `spectrum` of each chosen parameter over the range, linear or log
  amplitude, with the peak frequency and amplitude; errors (no sample rate, a gap) are shown in the tab.
- Plots export the current view to PNG and SVG.

## Packaging and release

GRAD ships to Windows users as a PyInstaller one-folder bundle: `GRAD.exe` next to an `_internal` folder,
zipped. Nothing is installed and nothing is written next to the exe; settings and logs stay in the user data
folder as when running from source.

- **Spec**: `packaging/grad.spec`, built with `uv run --group build pyinstaller packaging/grad.spec`. The entry
  script `packaging/launcher.py` only calls `grad.ui.app.main`. The bundle is windowed (no console), without
  UPX, and carries a Windows version resource made from the package version.
- **What the bundle must carry**, because it is found at run time rather than by import analysis: the files in
  `grad.resources` (still read through `importlib.resources`), the `grad` package metadata (`grad.__version__`
  reads `importlib.metadata`; without it the exe would report `0+unknown`), and the Qt plugins of the modules
  in use, which PyInstaller's PySide6 hooks add. The spec fails the build when the Windows platform plugin is
  missing.
- **Icon**: `packaging/grad.ico`, made from `grad/resources/icons/logo.png` by `tools/make_icon.py`.
- **Release** (`.github/workflows/release.yml`): a tag `v2.*` runs the CI checks, checks that the tag names the
  package version (`v2.0.0`, or `v2.0.0-rc.1` for a pre-release of it), builds on Windows, starts the built exe
  on a generated project (`tools/smoke_test_bundle.py` checks the log and the recent-projects list), zips it as
  `GRAD-<version>-windows-x64.zip` and attaches it to a GitHub Release whose notes are the version's section of
  `CHANGELOG.md`. A tag with a suffix makes a pre-release. Run by hand, the workflow builds without releasing.

## What this design removes from v1

| v1 problem | v2 answer |
|---|---|
| Formulas stored inside the data as an extra `__Формулы__` column, row *i* holding the formula of column *i*. Breaks when there are more columns than rows and when columns are reordered or deleted. | Formulas live in `project.json`, keyed by parameter name. |
| Formulas recompute values in place, including over raw parameters; no undo ("НЕ ДОБАВЛЯТЬ ФОРМУЛЫ В ИСХОДНЫЕ ПАРАМЕТРЫ!"). Logical formulas run through `exec`. | Raw data is immutable, formulas only define new parameters, every change is a journal operation, undo is built in. Formulas go through a whitelisted AST interpreter. |
| One global DataFrame (`MainCode.data`) mutated from any window, so windows go out of sync or crash. | Core owns the project; UI requests operations and redraws from working data. |
| Separate conversion step: import CSV, write a `.grad` text file, then open it. | Loaders read source files directly into a project; saving writes `.gradproj`. |
| Sample rate hardcoded to 128 Hz in plot code. | Sample rate and time column are project metadata. |
| Results rounded with `np.round(..., 6)` when formulas are applied. | No rounding of stored or computed values; display-only formatting by significant digits. |
| `except Exception: return False` everywhere, hiding the cause. | Specific `GradError` subclasses with user-readable messages. |

## Later: live telemetry (not designed yet)

A live telemetry source may be added later as another loader that feeds a ring buffer instead of a
fixed raw table. It is out of scope for now; the only constraint today is to keep loaders behind a
common interface so a streaming source can be added without touching formulas or plots.
