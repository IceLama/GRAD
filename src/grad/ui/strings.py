"""User-facing text of the GRAD window, in Russian.

Every string a user can see in the UI lives here; widgets import it from this module. Templates use
`str.format` fields, named where there is more than one.
"""

APP_NAME = "GRAD"
APP_DESCRIPTION = "Обработка данных лётных испытаний и градуировка тензометрических датчиков."

# --- command line ---------------------------------------------------------------------------------------

CLI_DESCRIPTION = "GRAD: обработка данных лётных испытаний."
CLI_PROJECT_HELP = "файл проекта .gradproj, который нужно открыть"
CLI_VERSION_HELP = "показать версию и выйти"
VERSION_LINE = "GRAD {}"

# --- window title ---------------------------------------------------------------------------------------

#: `[*]` is where Qt shows `*` while the project has unsaved changes.
WINDOW_TITLE = "{name}[*] — GRAD"
NEW_PROJECT = "Новый проект"
NEW_PROJECT_TITLED = "{} (новый проект)"

# --- menus and actions ----------------------------------------------------------------------------------

MENU_FILE = "&Файл"
ACTION_NEW_FROM_FILES = "&Новый проект из файлов…"
ACTION_OPEN = "&Открыть проект…"
ACTION_SAVE = "&Сохранить"
ACTION_SAVE_AS = "Сохранить &как…"
ACTION_EXPORT = "&Экспорт…"
MENU_RECENT = "&Недавние проекты"
RECENT_EMPTY = "Пусто"
ACTION_CLEAR_RECENT = "Очистить список"
ACTION_QUIT = "В&ыход"

MENU_EDIT = "&Правка"
ACTION_UNDO = "&Отменить"
ACTION_UNDO_NAMED = "&Отменить: {}"
ACTION_REDO = "&Повторить"
ACTION_REDO_NAMED = "&Повторить: {}"

MENU_HELP = "&Справка"
ACTION_ABOUT = "&О программе"
ACTION_OPEN_LOG_FOLDER = "Папка &журнала ошибок"

ABOUT_TITLE = "О программе GRAD"
ABOUT_TEXT = "<b>GRAD {version}</b><p>{description}</p><p>Python {python}, Qt {qt}, PySide6 {pyside}</p>"

# --- docks and panels -----------------------------------------------------------------------------------

DOCK_PARAMETERS = "Параметры"
DOCK_PROCESSING_LOG = "Журнал обработки"

FILTER_PLACEHOLDER = "Фильтр по имени"
COLUMN_NAME = "Параметр"
COLUMN_UNIT = "Ед. изм."
COLUMN_KIND = "Тип"
KIND_RAW = "исх."
KIND_DERIVED = "форм."
KIND_RAW_TOOLTIP = "Исходный параметр, загружен из файла"
KIND_DERIVED_TOOLTIP = "Производный параметр, вычисляется по формуле"
FORMULA_ERROR_TOOLTIP = "Формула не вычислена: {}"

LOG_EMPTY = "Операций пока нет"
LOG_UNDONE_TOOLTIP = "Отменено. «Повторить» вернёт эту операцию."

PLOTS_TAB = "Графики"
PLOTS_PLACEHOLDER = "Нет открытых графиков. Создайте новый в меню «Графики»."
NO_PROJECT_PLACEHOLDER = "Откройте проект или создайте новый из файла данных (меню «Файл»)."

# --- plots ----------------------------------------------------------------------------------------------

MENU_PLOTS = "&Графики"
ACTION_NEW_TIME_PLOT = "Новый график по времени"
ACTION_NEW_XY_PLOT = "Новый график X–Y"
ACTION_CLOSE_PLOT = "Закрыть вкладку"
TIME_PLOT_TAB = "График {}"
XY_PLOT_TAB = "X–Y {}"
SPECTRUM_TAB = "Спектр: {}"

NO_VALUE = "—"
CLOCK_DAY = "{day:+d} сут. {time}"
AXIS_SECONDS = "Время, с"
AXIS_CLOCK = "Время"

PLOT_STACKED = "Стопкой"
PLOT_STACKED_TOOLTIP = "Каждый параметр на своей оси, оси времени связаны"
PLOT_OVERLAY = "Наложением"
PLOT_OVERLAY_TOOLTIP = "Параметры на одной оси с легендой"
PLOT_SELECT_RANGE = "Выделить участок"
PLOT_SELECT_RANGE_TOOLTIP = "Выделить участок. Можно также провести по графику правой кнопкой мыши."
PLOT_CLOCK = "Время суток"
PLOT_CLOCK_TOOLTIP = "Подписывать ось времени временем суток (ЧЧ:ММ:СС)"
PLOT_CLOCK_UNAVAILABLE = "Время в этом проекте — секунды, а не время суток"
PLOT_SHOW_ALL = "Показать всё"
PLOT_SHOW_ALL_TOOLTIP = "Показать всю запись"
PLOT_EXPORT_PNG = "PNG…"
PLOT_EXPORT_PNG_TOOLTIP = "Сохранить текущий вид графика в PNG"
PLOT_EXPORT_SVG = "SVG…"
PLOT_EXPORT_SVG_TOOLTIP = "Сохранить текущий вид графика в SVG"
PLOT_CLEAR = "Очистить"
PLOT_CLEAR_TOOLTIP = "Убрать все параметры с графика"
PLOT_DROP_HINT = "Перетащите параметры из списка на график"
PLOT_REMOVE_TRACE = "Убрать «{}» с графика"
PLOT_REMOVE_SELECTED = "Убрать с графика"
PLOT_NO_DATA = "{name}: нет данных ({reason})"
PLOT_REASON_FORMULA = "формула не вычислена: {}"
PLOT_REASON_NO_PARAMETER = "параметра нет в проекте"
PLOT_REASON_NO_WORKING_DATA = "рабочие данные не вычислены"

VALUES_PARAMETER = "Параметр"
VALUES_VALUE = "Значение"
VALUES_TIME = "Время"

DIALOG_EXPORT_IMAGE = "Сохранить изображение графика"
FILTER_PNG = "Изображение PNG (*.png)"
FILTER_SVG = "Рисунок SVG (*.svg)"
STATUS_IMAGE_SAVED = "Изображение сохранено: {}"
IMAGE_ERROR_TITLE = "Не удалось сохранить изображение «{}»"

RANGE_TITLE = "Участок: {start} – {end}, длительность {duration} с"
RANGE_COLUMNS = ("Параметр", "Мин.", "Макс.", "Среднее", "СКО", "СКЗ", "N", "Пропуски")
RANGE_COLUMN_TOOLTIPS = (
    "Отмеченные параметры: для вычитания смещения и спектра",
    "Наименьшее значение",
    "Наибольшее значение",
    "Среднее значение",
    "Среднеквадратическое отклонение (выборочное, ddof = 1)",
    "Среднеквадратическое значение (RMS)",
    "Число значений на участке",
    "Пустые значения (NaN); в статистику не входят",
)
RANGE_CUT = "Вырезать"
RANGE_CUT_GAP = "С разрывом по времени"
RANGE_CUT_GAP_TOOLTIP = "Остальные отсчёты сохраняют своё время"
RANGE_CUT_SPLICE = "Со сшивкой по времени"
RANGE_CUT_SPLICE_TOOLTIP = "Последующие отсчёты сдвигаются по времени к началу участка"
RANGE_CROP = "Оставить участок"
RANGE_CROP_TOOLTIP = "Удалить все отсчёты вне участка"
RANGE_ZERO = "Вычесть"
RANGE_ZERO_TOOLTIP = "Вычесть из отмеченных параметров их среднее или медиану на участке"
RANGE_ZERO_MEAN = "Среднее на участке"
RANGE_ZERO_MEDIAN = "Медиану на участке"
RANGE_SPECTRUM = "Спектр"
RANGE_SPECTRUM_TOOLTIP = "Спектр отмеченных параметров на участке"
RANGE_CALIBRATION = "В градуировку"
RANGE_CALIBRATION_TOOLTIP = "Передать участок в панель градуировки"
RANGE_CALIBRATION_UNAVAILABLE = "Панель градуировки появится в следующей версии"
RANGE_CLEAR = "Снять выделение"
RANGE_CLEAR_TOOLTIP = "Снять выделение участка (Esc)"
RANGE_NOTHING_CHECKED = "Отметьте параметры в таблице участка"
RANGE_SKIPPED = (
    "Смещение вычитается только из исходных параметров; у производных измените формулу. Пропущены: {}"
)
RANGE_NO_STATS = "Статистика не вычислена: {}"

SPECTRUM_METHOD = "Метод:"
SPECTRUM_FFT = "БПФ (одно окно)"
SPECTRUM_WELCH = "Уэлч (усреднение)"
SPECTRUM_LOG = "Логарифмическая шкала"
SPECTRUM_LOG_TOOLTIP = "Амплитуда в логарифмическом масштабе"
SPECTRUM_AXIS_FREQUENCY = "Частота, Гц"
SPECTRUM_AXIS_AMPLITUDE = "Амплитуда"
SPECTRUM_COLUMNS = ("Параметр", "Частота пика, Гц", "Амплитуда пика", "Разрешение, Гц")
SPECTRUM_ERROR = "Спектр не вычислен: {}"

XY_X = "X:"
XY_Y = "Y:"
XY_WHOLE = "Вся запись"
XY_WHOLE_TOOLTIP = "Точки всей записи; снимите флажок, чтобы задать диапазон времени"
XY_FROM = "с"
XY_TO = "по"
XY_SECONDS = " с"
XY_FIT = "Линия:"
XY_FIT_NONE = "Без линии"
XY_FIT_ITEM = "{equation} (R² = {r2})"
XY_FIT_MULTI_TOOLTIP = "Линию можно построить только для градуировки с одним аргументом"
XY_FIT_LEGEND = "Градуировка: {}"
XY_POINTS = "Точек: {}"
XY_IN_VIEW = "Точек: {total}, в виде {in_view}"
XY_THINNED = "Точек: {total}, в виде {in_view}, нарисовано {shown} (по одной на клетку {cell}×{cell} пикс.)"
XY_NO_DATA = "Нет данных: {}"
XY_REASON_NO_POINTS = "в диапазоне нет строк, где есть оба значения"
XY_REASON_NO_SELECTION = "выберите параметры X и Y"

# --- file dialogs ---------------------------------------------------------------------------------------

DIALOG_OPEN_PROJECT = "Открыть проект"
DIALOG_SAVE_PROJECT = "Сохранить проект"
DIALOG_NEW_FROM_FILES = "Новый проект из файла данных"
DIALOG_EXPORT = "Экспорт данных"
FILTER_PROJECTS = "Проекты GRAD (*.gradproj)"
FILTER_TEXT_DATA = "Текстовые данные (*.csv *.txt *.dat)"
FILTER_CSV = "CSV (*.csv)"
FILTER_ALL = "Все файлы (*)"

# --- loading a CSV --------------------------------------------------------------------------------------

TIME_COLUMN_TITLE = "Столбец времени"
TIME_COLUMN_PROMPT = "Какой столбец файла «{}» содержит время в секундах?"
TIME_COLUMN_NONE = "Нет столбца времени (задать частоту регистрации)"
SAMPLE_RATE_TITLE = "Частота регистрации"
SAMPLE_RATE_PROMPT = "Частота регистрации, Гц:"

# --- unsaved changes ------------------------------------------------------------------------------------

UNSAVED_TITLE = "Несохранённые изменения"
UNSAVED_TEXT = "Сохранить изменения в «{}»?"
UNSAVED_INFO = "Если не сохранить, изменения будут потеряны."
BUTTON_SAVE = "Сохранить"
BUTTON_DISCARD = "Не сохранять"
BUTTON_CANCEL = "Отмена"

# --- status bar -----------------------------------------------------------------------------------------

STATUS_SAVED = "Проект сохранён: {}"
STATUS_EXPORTED = "Данные экспортированы: {}"
STATUS_TIMEOUT_MS = 5000

# --- recent files ---------------------------------------------------------------------------------------

RECENT_MISSING_TITLE = "Файл не найден"
RECENT_MISSING_TEXT = "Файл «{}» не найден. Он удалён из списка недавних проектов."

# --- errors reported by core (GradError) ----------------------------------------------------------------

ERROR_OPEN = "Не удалось открыть проект «{}»"
ERROR_SAVE = "Не удалось сохранить проект в «{}»"
ERROR_LOAD_DATA = "Не удалось загрузить данные из «{}»"
ERROR_EXPORT = "Не удалось экспортировать данные в «{}»"
ERROR_APPLY = "Не удалось выполнить операцию"
ERROR_UNDO = "Не удалось отменить операцию"
ERROR_REDO = "Не удалось повторить операцию"
ERROR_COMPUTE = "Не удалось вычислить рабочие данные"

#: What a core error means, by kind; `ui.project_model` maps each `GradError` subclass to one of these.
KIND_UNSUPPORTED_VERSION = "Файл создан более новой версией GRAD."
KIND_PROJECT_FILE = "Файл проекта повреждён или имеет неверный формат."
KIND_LEGACY_FORMAT = "Файл GRAD v1 не удаётся прочитать."
KIND_NON_NUMERIC = "В файле есть значения, которые не являются числами."
KIND_SOURCE_FORMAT = "Файл не удаётся прочитать с этими настройками."
KIND_FILE = "Ошибка чтения или записи файла."
KIND_LOADER_OPTIONS = "Неверные настройки загрузки."
KIND_TIME_BASE = "Не задано время: нужен столбец времени или частота регистрации."
KIND_OPERATION = "Операцию нельзя применить к текущим данным."
KIND_JOURNAL = "Журнал обработки не может выполнить это действие."
KIND_FORMULA = "Ошибка в формуле."
KIND_EXPORT = "Набор параметров для экспорта задан неверно."
KIND_MERGE = "Файлы нельзя объединить."
KIND_LENGTH_MISMATCH = "Данные разной длины."
KIND_CALIBRATION = "Градуировку нельзя вычислить."
KIND_ANALYSIS = "Анализ нельзя выполнить."
KIND_PROJECT_VALIDATION = "Данные проекта не прошли проверку."
KIND_OTHER = "Действие не выполнено."
#: Shown before core's own message, which is in English.
ERROR_DETAIL = "Сообщение программы: {}"

# --- unhandled exceptions -------------------------------------------------------------------------------

CRASH_TITLE = "Ошибка — GRAD"
CRASH_HEADING = "В программе произошла ошибка"
CRASH_EXPLANATION = (
    "GRAD продолжает работать, но последнее действие могло не выполниться. "
    "Чтобы сообщить об ошибке, скопируйте подробности и отправьте их разработчику."
)
CRASH_MORE = "Ошибок с момента открытия окна: {}"
CRASH_LOG = "Подробности записаны в журнал: {}"
CRASH_NO_LOG = "Журнал ошибок недоступен: {}"
CRASH_COPY = "Копировать подробности"
CRASH_COPIED = "Скопировано"
CRASH_CLOSE = "Закрыть"
