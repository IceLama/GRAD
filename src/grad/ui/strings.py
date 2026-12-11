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
PLOTS_PLACEHOLDER = "Здесь будут графики по времени."
NO_PROJECT_PLACEHOLDER = "Откройте проект или создайте новый из файла данных (меню «Файл»)."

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
