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
ACTION_EXPORT = "&Экспорт данных…"
ACTION_EXPORT_PROTOCOL = "Протокол &градуировки…"
MENU_RECENT = "&Недавние проекты"
RECENT_EMPTY = "Пусто"
ACTION_CLEAR_RECENT = "Очистить список"
ACTION_QUIT = "В&ыход"

MENU_EDIT = "&Правка"
ACTION_UNDO = "&Отменить"
ACTION_UNDO_NAMED = "&Отменить: {}"
ACTION_REDO = "&Повторить"
ACTION_REDO_NAMED = "&Повторить: {}"

MENU_DATA = "&Данные"
ACTION_SHIFT = "&Сдвинуть отсчёты…"
ACTION_SHIFT_TIP = "Сдвинуть выбранные исходные параметры на целое число отсчётов"

MENU_ANALYSIS = "&Анализ"
ACTION_CALIBRATION = "&Градуировка"
ACTION_CALIBRATION_TIP = "Открыть вкладку градуировки"

MENU_HELP = "&Справка"
ACTION_ABOUT = "&О программе"
ACTION_OPEN_LOG_FOLDER = "Папка &журнала ошибок"

ABOUT_TITLE = "О программе GRAD"
ABOUT_TEXT = "<b>GRAD {version}</b><p>{description}</p><p>Python {python}, Qt {qt}, PySide6 {pyside}</p>"

# --- docks and panels -----------------------------------------------------------------------------------

DOCK_PARAMETERS = "Параметры"
DOCK_PROCESSING_LOG = "Журнал обработки"
DOCK_FORMULAS = "Формулы"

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
COPY_TABLE = "Копировать"
COPY_TABLE_TOOLTIP = "Скопировать таблицу в буфер обмена (для Excel и текстовых редакторов)"
STATUS_COPIED = "Скопировано в буфер обмена"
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

# --- formulas panel -------------------------------------------------------------------------------------

FORMULA_COLUMNS = ("Параметр", "Формула", "Ед. изм.", "Состояние")
FORMULA_NAME_LABEL = "Имя:"
FORMULA_NAME_PLACEHOLDER = "Имя нового параметра"
FORMULA_UNIT_LABEL = "Ед. изм.:"
FORMULA_UNIT_PLACEHOLDER = "кН, мкм/м, …"
FORMULA_TEXT_LABEL = "Формула:"
FORMULA_TEXT_PLACEHOLDER = "Например: (`Мост 1` + `Мост 2`) / 2"
FORMULA_TEXT_TOOLTIP = (
    "Имена с пробелами, точками и другими знаками заключайте в обратные кавычки: `Мост 1.T`.\n"
    "Ctrl+Пробел — подсказка имён и функций, Ctrl+Enter — применить."
)
FORMULA_NEW = "Новая"
FORMULA_APPLY = "Применить"
FORMULA_APPLY_TOOLTIP = "Добавить или изменить формулу (Ctrl+Enter)"
FORMULA_DELETE = "Удалить"
FORMULA_STATUS_OK = "вычислена"
FORMULA_STATUS_LEGACY = "формула GRAD v1: перепишите"
FORMULA_STATUS_LEGACY_TOOLTIP = "Формула GRAD v1 не переведена: {}. Перепишите её в редакторе."
FORMULA_STATUS_ERROR = "ошибка: {}"
FORMULA_HINT = "Выберите формулу в таблице или нажмите «Новая»."
FORMULA_CHECK_OK = "Формула верна."
FORMULA_CHECK_ERROR = "Ошибка: {}"
FORMULA_CHECK_UNKNOWN = "Таких параметров пока нет: {}. Формула будет вычислена, когда они появятся."
FORMULA_USES = "Использует: {}"
FORMULA_USED_BY = "Используется в: {}"
FORMULA_DELETE_TITLE = "Удалить формулу"
FORMULA_DELETE_TEXT = "Удалить параметр «{}» и его формулу?"

# --- calibration panel ----------------------------------------------------------------------------------

CALIBRATION_TAB = "Градуировка"
CALIBRATION_TARGET = "Отклик:"
CALIBRATION_TARGET_TOOLTIP = "Параметр, который выражается через аргументы (например, сигнал моста)"
CALIBRATION_REGRESSORS = "Аргументы:"
CALIBRATION_REGRESSORS_TOOLTIP = "Отметьте параметры, через которые выражается отклик (например, нагрузки)"
CALIBRATION_WHOLE = "Вся запись"
CALIBRATION_WHOLE_TOOLTIP = "Использовать всю запись; снимите флажок, чтобы задать участок"
CALIBRATION_FROM = "с"
CALIBRATION_TO = "по"
CALIBRATION_TIME_TOOLTIP = "Время в секундах (12,5) или время суток ЧЧ:ММ:СС.ссс; конец участка не входит"
CALIBRATION_FROM_PLOT = "Участок с графика"
CALIBRATION_FROM_PLOT_TOOLTIP = "Взять участок, выделенный на графике по времени"
CALIBRATION_NO_PLOT_RANGE = "Выделите участок на графике по времени"
CALIBRATION_BAD_TIME = "«{}» — не время: введите секунды или ЧЧ:ММ:СС"
CALIBRATION_NEED_INPUTS = "Выберите отклик и отметьте хотя бы один аргумент"
CALIBRATION_INTERCEPT = "Свободный член"
CALIBRATION_INTERCEPT_TOOLTIP = "Добавить в уравнение постоянное слагаемое"
CALIBRATION_RUN = "Вычислить"
CALIBRATION_RUN_TOOLTIP = "Вычислить коэффициенты методом наименьших квадратов"
CALIBRATION_DONE = "Градуировка вычислена: {}"
CALIBRATION_NO_RESULT = "Задайте отклик, аргументы и участок и нажмите «Вычислить»"
CALIBRATION_EQUATION = "Уравнение:"
CALIBRATION_SIG_PREFIX = "Знаков: "
CALIBRATION_SIG_TOOLTIP = "Число значащих цифр при показе; сохранённые значения не округляются"
CALIBRATION_COPY_EQUATION = "Копировать"
CALIBRATION_COPY_EQUATION_TOOLTIP = "Скопировать уравнение; его правую часть можно вставить в формулу"
CALIBRATION_COPY_TOOLTIP = "Скопировать коэффициенты и статистику с полной точностью"
CALIBRATION_COEFFICIENT_COLUMNS = ("Член", "Значение", "Ст. ошибка", "95% ДИ: от", "95% ДИ: до", "VIF")
CALIBRATION_STATS_COLUMNS = ("Показатель", "Значение")
CALIBRATION_INTERCEPT_NAME = "свободный член"
CALIBRATION_R2 = "R²"
CALIBRATION_R2_UNCENTERED = "R² (относительно нуля)"
CALIBRATION_ADJ_R2 = "Скорректированный R²"
CALIBRATION_RESIDUAL_STD = "СКО остатков"
CALIBRATION_MAX_RESIDUAL = "Наибольший |остаток|"
CALIBRATION_REDUCED_ERROR = "Наибольшая приведённая погрешность, %"
CALIBRATION_CONDITION = "Число обусловленности"
CALIBRATION_N_USED = "Точек использовано"
CALIBRATION_N_DROPPED = "Точек отброшено (пропуски)"
CALIBRATION_CONDITION_HIGH = "Больше {}: аргументы почти линейно зависимы, коэффициенты определены плохо"
CALIBRATION_VIF_HIGH = "Больше {}: аргумент почти выражается через другие аргументы"
#: `CalibrationWarning` value -> its text.
CALIBRATION_WARNING_TEXTS = {
    "multicollinearity": (
        "Мультиколлинеарность: аргументы (или аргумент и свободный член) меняются согласованно, "
        "коэффициенты определены плохо."
    ),
    "too_few_points": "Мало точек: оценки ненадёжны.",
    "infinite_values": "Строки с бесконечными значениями пропущены; вероятно, в формуле деление на ноль.",
}
CALIBRATION_STALE = (
    "Результат получен по прежнему состоянию проекта "
    "(журнал обработки или исходные файлы с тех пор изменились)."
)
CALIBRATION_PLOT_FAILED = "Не удалось построить графики градуировки"
CALIBRATION_SAVE = "Сохранить в проект"
CALIBRATION_SAVE_TOOLTIP = "Сохранить результат в проект; он попадёт в протокол"
CALIBRATION_SAVED_STATUS = "Градуировка сохранена в проект"
CALIBRATION_SAVED = "Сохранённые градуировки"
CALIBRATION_SAVED_ITEM = "{number}. {equation} (R² = {r2})"
CALIBRATION_SAVED_STALE = " — по прежним данным"
CALIBRATION_REMOVE = "Удалить"
CALIBRATION_REMOVE_TOOLTIP = "Удалить выбранную градуировку из проекта"
CALIBRATION_REMOVE_TITLE = "Удалить градуировку"
CALIBRATION_REMOVE_TEXT = "Удалить градуировку {} из проекта?"
CALIBRATION_RESIDUAL_PLOT = "Остатки по времени"
CALIBRATION_FITTED_PLOT = "Измеренное и вычисленное"
CALIBRATION_RESIDUAL_AXIS = "Остаток: {}"
CALIBRATION_FITTED_AXIS = "Вычислено: {}"
CALIBRATION_MEASURED_AXIS = "Измерено: {}"

# --- shift samples --------------------------------------------------------------------------------------

SHIFT_TITLE = "Сдвиг отсчётов"
SHIFT_PARAMETERS = "Параметры: {}"
SHIFT_COUNT = "Сдвиг:"
SHIFT_SAMPLES_SUFFIX = " отсч."
SHIFT_DIRECTION = "Направление:"
SHIFT_EARLIER = "Раньше (отбросить первые отсчёты)"
SHIFT_EARLIER_TOOLTIP = "Параметры отстают: сдвинуть их к началу записи, последний отсчёт повторяется в конце"
SHIFT_LATER = "Позже (повторить первый отсчёт)"
SHIFT_LATER_TOOLTIP = "Параметры опережают: сдвинуть их к концу записи, первый отсчёт повторяется в начале"
SHIFT_DURATION = "Это:"
SHIFT_SECONDS = "{} с"
SHIFT_NO_SAMPLE_RATE = "частота регистрации не задана"
SHIFT_NOTHING_SELECTED = "Выберите в списке исходные параметры, которые нужно сдвинуть."
SHIFT_SKIPPED = "Сдвигаются только исходные параметры. Пропущены: {}"

# --- export ---------------------------------------------------------------------------------------------

EXPORT_TITLE = "Экспорт данных в CSV"
EXPORT_PARAMETERS = "Параметры (время записывается первым столбцом):"
EXPORT_ALL = "Все"
EXPORT_NONE = "Ни одного"
EXPORT_WHOLE = "Вся запись"
EXPORT_SELECTION = "Выделенный участок"
EXPORT_SELECTION_TOOLTIP = "Взять участок, выделенный на графике по времени"
EXPORT_DELIMITER = "Разделитель столбцов:"
EXPORT_DECIMAL = "Десятичный разделитель:"
EXPORT_DELIMITER_NAMES = {";": "точка с запятой ( ; )", ",": "запятая ( , )", "\t": "табуляция"}
EXPORT_DECIMAL_NAMES = {".": "точка ( . )", ",": "запятая ( , )"}
EXPORT_UNITS_ROW = "Строка единиц измерения"
EXPORT_UNITS_ROW_TOOLTIP = "Второй строкой записать единицы измерения; GRAD читает такой файл обратно"
EXPORT_OK = "Сохранить…"
EXPORT_NOTHING_CHOSEN = "Отметьте хотя бы один параметр"
EXPORT_SAME_SEPARATORS = "Разделитель столбцов и десятичный разделитель не могут оба быть запятой"
EXPORT_BAD_RANGE = "Начало участка должно быть раньше конца"

PROTOCOL_TITLE = "Протокол градуировки"
PROTOCOL_CALIBRATIONS = "Градуировки для протокола:"
PROTOCOL_NO_CALIBRATIONS = (
    "В проекте нет сохранённых градуировок. Протокол будет содержать сведения о проекте, журнал обработки и "
    "формулы."
)
PROTOCOL_SIG = "Значащих цифр:"
PROTOCOL_PAGE_TITLE = "Протокол градуировки: {}"
PROTOCOL_GENERATED = "Составлен {}"
PROTOCOL_PROJECT = "Проект"
PROTOCOL_PROJECT_TITLE = "Название"
PROTOCOL_SOURCE_FILES = "Исходные файлы"
PROTOCOL_SAMPLE_RATE = "Частота регистрации"
PROTOCOL_HERTZ = "{} Гц"
PROTOCOL_SAMPLE_RATE_UNKNOWN = "не задана"
PROTOCOL_TIME_COLUMN = "Столбец времени"
PROTOCOL_TIME_COLUMN_NONE = "нет (время по частоте регистрации)"
PROTOCOL_ROWS = "Отсчётов"
PROTOCOL_DURATION = "Длительность"
PROTOCOL_SECONDS = "{} с"
PROTOCOL_CREATED = "Создан"
PROTOCOL_MODIFIED = "Изменён"
PROTOCOL_FORMULAS = "Формулы"
PROTOCOL_FORMULAS_EMPTY = "Формул нет"
PROTOCOL_CALIBRATIONS_HEADING = "Градуировки"
PROTOCOL_CALIBRATIONS_EMPTY = "Градуировки не выбраны"
PROTOCOL_CALIBRATION = "Градуировка {number}: {target}"
PROTOCOL_YES = "да"
PROTOCOL_NO = "нет"
PROTOCOL_TIME_RANGE = "Участок"
PROTOCOL_FITTED_AT = "Вычислена"
PROTOCOL_COEFFICIENTS = "Коэффициенты"
PROTOCOL_STATISTICS = "Статистика"
PROTOCOL_WARNINGS = "Предупреждения"

# --- file dialogs ---------------------------------------------------------------------------------------

DIALOG_OPEN_PROJECT = "Открыть проект"
DIALOG_SAVE_PROJECT = "Сохранить проект"
DIALOG_NEW_FROM_FILES = "Новый проект из файла данных"
DIALOG_EXPORT = "Экспорт данных"
DIALOG_PROTOCOL = "Сохранить протокол градуировки"
FILTER_PROJECTS = "Проекты GRAD (*.gradproj)"
FILTER_TEXT_DATA = "Текстовые данные (*.csv *.txt *.dat)"
FILTER_CSV = "CSV (*.csv)"
FILTER_HTML = "Страница HTML (*.html *.htm)"
FILTER_TNWORKS = "Файлы TNWorks (*.txt *.dat *.csv)"
FILTER_LEGACY = "Файлы GRAD v1 (*.grad)"
FILTER_ALL = "Все файлы (*)"

# --- import wizard --------------------------------------------------------------------------------------

IMPORT_TITLE = "Новый проект из файлов"
IMPORT_FILES_TITLE = "Файлы данных"
IMPORT_FILES_SUBTITLE = "Выберите формат и файлы. Исходные файлы не изменяются."
IMPORT_CHOOSE_FILES = "Выбрать файлы…"
IMPORT_OPTIONS_TITLE = "Настройки загрузки"
IMPORT_OPTIONS_SUBTITLE = (
    "Проверьте разбор по первым строкам. Единицы измерения можно исправить в первой строке таблицы."
)
IMPORT_TAB_PARSED = "Разобранные данные"
IMPORT_TAB_RAW = "Строки файла"
IMPORT_WARNINGS = "Предупреждения:"
IMPORT_NO_WARNINGS = "Предупреждений нет"
IMPORT_LEGACY_FORMULAS = (
    "Формулы GRAD v1, которые не удалось перевести (перепишите их в панели «Формулы»; "
    "значения, сохранённые в v1, загружаются как «имя (v1)»):"
)
IMPORT_LEGACY_FORMULA_ITEM = "{name}: {reason}"
IMPORT_NO_LEGACY_FORMULAS = "Все формулы переведены"
IMPORT_PREVIEW_FAILED = "Файл не удаётся разобрать с этими настройками"
IMPORT_LOAD_FAILED = "Не удалось загрузить данные"
IMPORT_FINISH = "Создать проект"

LOADER_CSV = "Текстовый файл (CSV, TXT)"
LOADER_CSV_HINT = "Один файл со столбцами, разделёнными точкой с запятой, запятой, табуляцией или пробелами."
LOADER_TNWORKS = "Набор файлов TNWorks"
LOADER_TNWORKS_HINT = (
    "Файлы одной записи TNWorks: по одному или несколько каналов в файле, общий отсчёт времени."
)
LOADER_LEGACY = "Файл GRAD v1 (.grad)"
LOADER_LEGACY_HINT = (
    "Файл прежней версии GRAD. Столбцы с формулами станут производными параметрами; формулы, которые "
    "нельзя перевести, будут показаны для переписывания."
)

OPTION_AUTO = "Автоматически"
OPTION_AUTO_DETECTED = "{} (найдено: {})"
OPTION_DELIMITER = "Разделитель столбцов:"
OPTION_DECIMAL = "Десятичный разделитель:"
OPTION_ENCODING = "Кодировка:"
OPTION_TNWORKS_ENCODING = "Кодировка файлов TNWorks (обычно Windows-1251)"
OPTION_TNWORKS_HEADER = "Заголовок файлов:"
OPTION_HEADER_ROW = "Строка имён:"
OPTION_HEADER_ROW_TOOLTIP = "Номер строки с именами столбцов, считая с 1 после пропущенных строк"
OPTION_UNITS_ROW = "Строка единиц:"
OPTION_UNITS_ROW_TOOLTIP = "Номер строки с единицами измерения; «нет», если её нет"
OPTION_ROW_NONE = "нет"
OPTION_SKIP_ROWS = "Пропустить строк:"
OPTION_SKIP_ROWS_TOOLTIP = "Сколько строк в начале файла пропустить (например, шапку прибора)"
OPTION_TIME_COLUMN = "Столбец времени:"
OPTION_TIME_NONE = "нет (по частоте регистрации)"
OPTION_TIME_FORMAT = "Формат времени:"
OPTION_DATETIME_FORMAT = "Формат даты и времени:"
OPTION_DATETIME_FORMAT_TOOLTIP = "Формат strftime, например %d.%m.%Y %H:%M:%S.%f; пусто — ISO 8601"
OPTION_SAMPLE_RATE = "Частота регистрации, Гц:"
OPTION_RATE_PLACEHOLDER = "не задана"
OPTION_RATE_TOOLTIP = "Нужна, если нет столбца времени; при столбце времени оценивается по нему"
OPTION_RATE_ESTIMATED = "Оценена по столбцу времени. Снимите блокировку, чтобы задать свою."
OPTION_NON_NUMERIC = "Нечисловые значения:"
OPTION_NON_NUMERIC_TOOLTIP = "Что делать со значениями, которые не являются числами"
OPTION_TRUNCATE = "Обрезать до самого короткого файла"
OPTION_TRUNCATE_TOOLTIP = "Если файлы разной длины, отбросить лишние отсчёты в конце длинных"
OPTION_REBUILD_TIME = "Пересчитать время по частоте"
OPTION_REBUILD_TIME_TOOLTIP = "Время, созданное GRAD v1, заменить на начало + i / частота"

ENCODING_UTF8 = "UTF-8"
ENCODING_CP1251 = "Windows-1251"
ENCODING_CP866 = "DOS (CP866)"
ENCODING_KOI8R = "КОИ-8"
DECIMAL_POINT = "точка"
DECIMAL_COMMA = "запятая"
#: `DecimalSeparator` value -> its name.
DECIMAL_NAMES = {".": DECIMAL_POINT, ",": DECIMAL_COMMA}
DELIMITER_SEMICOLON = "точка с запятой"
DELIMITER_COMMA = "запятая"
DELIMITER_TAB = "табуляция"
DELIMITER_WHITESPACE = "пробелы"
#: `Delimiter` value -> its name.
DELIMITER_NAMES = {
    ";": DELIMITER_SEMICOLON,
    ",": DELIMITER_COMMA,
    "\t": DELIMITER_TAB,
    "whitespace": DELIMITER_WHITESPACE,
}
TIME_FORMAT_SECONDS = "секунды"
TIME_FORMAT_HMS = "время суток ЧЧ:ММ:СС"
TIME_FORMAT_DATETIME = "дата и время"
DATETIME_ISO = "ISO 8601 (2024-05-17 10:00:00)"
DATETIME_RUSSIAN_MS = "17.05.2024 10:00:00.000"
DATETIME_RUSSIAN = "17.05.2024 10:00:00"
NON_NUMERIC_ERROR = "остановить загрузку"
NON_NUMERIC_NAN = "заменить пропуском"
NON_NUMERIC_DROP_COLUMN = "убрать столбец"
NON_NUMERIC_DROP_FILE = "убрать файл"
TNWORKS_HEADER_PRESENT = "есть"
TNWORKS_HEADER_ABSENT = "нет"

PREVIEW_UNITS_ROW = "Ед. изм."
PREVIEW_UNITS_TOOLTIP = "Дважды щёлкните, чтобы изменить единицу измерения"
PREVIEW_BAD_VALUE = "Не число: при загрузке будет обработано по настройке «Нечисловые значения»"
#: `ColumnKind` value -> its short name in the preview header.
COLUMN_KINDS = {"numeric": "число", "time": "время", "non_numeric": "текст", "empty": "пусто"}
#: `WarningCode` value -> what kind of problem it is.
LOAD_WARNING_KINDS = {
    "non_numeric": "Нечисловые значения",
    "empty_column": "Пустой столбец",
    "unnamed_column": "Столбец без имени",
    "time_column_missing": "Нет столбца времени",
    "time_not_finite": "Пропуски во времени",
    "time_not_increasing": "Время не возрастает",
    "irregular_time": "Неравномерное время",
    "midnight_rollover": "Переход через полночь",
    "no_sample_rate": "Частота не задана",
    "sample_rate_mismatch": "Частота не совпадает",
    "length_mismatch": "Разная длина",
    "length_truncated": "Длина обрезана",
    "time_discontinuity": "Разрыв времени",
    "time_not_checked": "Время не проверено",
    "units_differ": "Разные единицы",
    "time_columns_differ": "Разное время",
    "no_formulas_column": "Нет формул",
    "unassigned_formulas": "Формулы без столбца",
    "v1_generated_time": "Время GRAD v1",
    "v1_derived": "Производный параметр",
    "legacy_formula": "Формула GRAD v1",
    "formula_on_time": "Формула у времени",
}

# --- unsaved changes ------------------------------------------------------------------------------------

UNSAVED_TITLE = "Несохранённые изменения"
UNSAVED_TEXT = "Сохранить изменения в «{}»?"
UNSAVED_INFO = "Если не сохранить, изменения будут потеряны."
BUTTON_SAVE = "Сохранить"
BUTTON_DISCARD = "Не сохранять"
BUTTON_CANCEL = "Отмена"
BUTTON_OK = "ОК"
BUTTON_BACK = "< Назад"
BUTTON_NEXT = "Далее >"

# --- status bar -----------------------------------------------------------------------------------------

STATUS_SAVED = "Проект сохранён: {}"
STATUS_EXPORTED = "Данные экспортированы: {}"
STATUS_PROTOCOL = "Протокол сохранён: {}"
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
ERROR_PROTOCOL = "Не удалось сохранить протокол в «{}»"
ERROR_FORMULA = "Не удалось изменить формулу «{}»"
ERROR_UNIT = "Не удалось изменить единицу измерения «{}»"
ERROR_FIT = "Не удалось вычислить градуировку"
ERROR_SAVE_CALIBRATION = "Не удалось сохранить градуировку в проект"
ERROR_REMOVE_CALIBRATION = "Не удалось удалить градуировку"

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
