"""Окно «Настройки»: все пользовательские настройки плеера на одной странице.

Окно отдельное, безрамочное и немодальное (top-level `QWidget` с флагами
Window | FramelessWindowHint), а НЕ `Qt.Popup`: попап держит захват мыши и глушит
модальный цикл нативных диалогов — `QFileDialog.getOpenFileName` с родителем-попапом
возвращается мгновенно с пустым путём. Из-за этого же не нужен прежний обходной путь
«закрыть попап → показать диалог → вернуть попап на место».

Внутри четыре вкладки: «Информация» пока пустая, «Визуал» — язык, паки иконок,
темы и группы тегов на скроллбаре, «Параметры» — скорости drag-автопрокрутки,
файлы сортировки и переключатели поведения, «Горячие Клавиши» (шаг 117) — захват
клавиш/сочетаний по категориям, подсказки конфликтов и сброс к дефолтам.
Логика скоростей/файлов/тем переехала сюда из трёх прежних попапов (скорости,
файлы сортировки, темы), сами попапы удалены; данные — переданные экземпляры
Settings, Library и TagsStore, второй store здесь не создаётся.

Наружу окно отдаёт только намерения: `scrollSpeedsApplied(int, int)` (панель передаёт
скорости в список), `orderApplied()` (панель пересобирает список после импорта шаблона),
`markFoundChanged(bool)` (шаг 72), `autoScrollChanged(bool)` (шаг 78) и
`tagGroupsScrollbarChanged(bool, int)` (шаг 108).
Тема по-прежнему применяется через `QApplication.instance()`, сохранение — атомарно в
theme.json (дебаунс 300 мс + досохранение в hideEvent).
"""

import json
import logging
import os
import re
from pathlib import Path

from PyQt6.QtCore import (
    QEvent,
    QPoint,
    QRect,
    QSignalBlocker,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QGuiApplication,
    QIntValidator,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app import hotkeys_config, orders
from app.color_picker_popup import ColorPickerPopup
from app.hotkeys_config import (
    ACTIONS,
    ACTIONS_BY_ID,
    CATEGORY_ORDER,
    CATEGORY_POPUPS,
    CATEGORY_TITLE_KEYS,
    CATEGORY_TRACK_LIST,
    HOTKEY_CONFLICT,
    HOTKEY_CROSS,
    HOTKEY_OK,
    action_allows_digits,
    actions_for_category,
    analyze_hotkeys,
    canonicalize_action_combo,
    canonicalize_combo,
    combo_from_vk,
    display_combo,
    is_customized,
    is_footer_action,
    load_hotkeys,
    reset_action,
    reset_all_hotkeys,
    save_hotkeys,
    vk_to_token,
)
from app.file_reveal import open_folder
from app.icon_packs import DEFAULT_ICON_PACK, available_icon_packs, normalize_icon_pack
from app.localization import (
    available_languages,
    current_language,
    language_signals,
    set_language,
    tr,
)
from app.orders import ORDERS_DIR, OrderFileError
from app.paths import BASE_DIR, DEFAULT_THEME, ICONS_DIR, LANGUAGES_DIR
from app.popup_geometry import clamp_popup_position
from app.popup_navigation import PopupNavigator
from app.resize_edges import ResizeEdge, install_resize_edges, update_edge_geometries
from app.settings import (
    DEFAULT_SCROLL_SPEED_1,
    DEFAULT_SCROLL_SPEED_2,
    DEFAULT_TAG_GROUP_SIZE,
    DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS,
    DEFAULT_TAG_ROW_WHEEL_SPEED,
    DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS,
    DEFAULT_TRACK_LIST_WHEEL_SPEED,
    MAX_KEY_SWITCH_INTERVAL_MS,
    MAX_SCROLL_SPEED,
    MAX_TAG_GROUP_SIZE,
    MIN_KEY_SWITCH_INTERVAL_MS,
    MIN_SCROLL_SPEED,
    MIN_TAG_GROUP_SIZE,
    Settings,
)
from app.storage import Library
from app.tags_storage import TagsStore
from app.theme import (
    DEFAULT_HOVER_STATE,
    HOVER_STATE_KEYS,
    HOVER_STATE_VALUES,
    apply_theme,
    load_colors,
    normalize_theme,
    save_colors,
)

# --- Геометрия окна и страницы ---

SETTINGS_WINDOW_WIDTH = 820      # стартовый размер окна
SETTINGS_WINDOW_HEIGHT = 760
SETTINGS_WINDOW_MIN_WIDTH = 500  # минимум окна: страница ниже прокручивается вертикально
SETTINGS_WINDOW_MIN_HEIGHT = 300
# Шапка = крестик 30 + по 10 px отступа от краёв сверху и снизу (HEADER_MARGIN)
WINDOW_HEADER_HEIGHT = 50
HEADER_MARGIN = 10               # отступ крестика от краёв шапки (справа/сверху/снизу)
CONTENT_MARGIN = 12              # поля страницы «Настройки»
SECTION_SPACING = 10             # зазор ВНУТРИ блока: заголовок → его строка(и)
SECTION_GAP = 24                 # зазор МЕЖДУ блоками настроек (менять здесь)
SWATCH_ROW_SPACING = 6           # между строками свотчей в левом столбце тем
SWATCH_LABEL_GAP = 12            # зазор между подписью элемента и её свотчем
THEME_LABEL_COLUMN_WIDTH = 128     # минимум под подписи элементов в сетке редактора тем
THEME_HINT_COLUMN_WIDTH = 150      # фиксированная ширина правого столбца (тумблеры)
THEME_NAME_INPUT_WIDTH = 300       # фиксированная ширина поля «Название шаблона»
SPEED_FIELD_WIDTH = 160            # фиксированная ширина полей скоростей
# шаг 148: скорости переключения тегов/треков по клавише в UI — шаги/с (1..100,
# дефолт 10), внутри settings хранит интервал автоповтора в мс (10..1000).
KEY_SWITCH_SPEED_MIN = 1
KEY_SWITCH_SPEED_MAX = 100
DEFAULT_KEY_SWITCH_SPEED = 10
LANGUAGE_COMBO_WIDTH = 300         # фиксированная ширина списка языков
THEME_CARD_SIZE = 140            # карточка-превью шаблона
THEME_DELETE_BUTTON_HEIGHT = 25
THEME_CARD_GAP = 8               # зазор между карточками в горизонтальном ряду
# 140 превью + 2+2 поля контейнера + 2 зазор + 25 кнопка = 171: высота карточки
# одинакова у всех, поэтому кнопка удаления и растяжка взаимозаменяемы
THEME_ITEM_HEIGHT = 171
# Высота ряда шаблонов ФИКСИРОВАНА: с размером окна меняется только ширина ряда
THEMES_ROW_HEIGHT = 190
THEMES_SCROLL_STEP_PX = 40       # шаг горизонтальной прокрутки ряда тем на одно деление колеса
IMPORT_THEME_BUTTON_WIDTH = 30   # узкая вертикальная кнопка «Импортировать» слева от ряда

# --- Общие размеры полей и цветов (перенесены из старых попапов) ---

FIELD_HEIGHT = 30        # высота всех полей ввода и кнопок в окне
FIELD_LABEL_GAP = 3      # зазор между подписью и её полем (2–4 px)
SWATCH_SIZE = 30         # размер свотча цвета элемента темы
# Ширина редактора тем: 128 (подписи) + 12 + 30 (свотч) + 12 + 150 (тумблеры) = 332
THEME_EDITOR_WIDTH = (
    THEME_LABEL_COLUMN_WIDTH
    + SWATCH_LABEL_GAP
    + SWATCH_SIZE
    + SWATCH_LABEL_GAP
    + THEME_HINT_COLUMN_WIDTH
)
PREVIEW_DEBOUNCE_MS = 100  # дебаунс применения стиля: палитра эмитит на каждый mousemove
SAVE_DEBOUNCE_MS = 300     # дебаунс записи theme.json
RESET_ALL_HOTKEYS_TAB_INDEX = 3   # вкладка «Горячие Клавиши» (последняя)
RESET_ALL_HOTKEYS_GAP = 10        # отступ кнопки сброса всех клавиш от правого края вкладки
RESET_ALL_HOTKEYS_RIGHT_MARGIN = 4  # запас до правого края self._tabs при сужении окна
RESET_ALL_HOTKEYS_MIN_WIDTH = 120   # меньше — кнопку не показать без наложения на вкладки

STANDART_FILE_NAME = "standart.json"
HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

REQUIRED_KEYS: list[str] = [
    "cS-background",
    "cS-backElements",
    "cS-buttons",
    "cS-activeButton",
    "cS-text",
    "cS-notAccent",
]

# Порядок отображения свотчей в левом столбце (свой, не из standart):
# (переменная темы, ключ перевода подписи)
ELEMENT_ROWS: list[tuple[str, str]] = [
    ("cS-background", "settings.themes.element_background"),
    ("cS-backElements", "settings.themes.element_elements"),
    ("cS-text", "settings.themes.element_text"),
    ("cS-buttons", "settings.themes.element_buttons"),
    ("cS-activeButton", "settings.themes.element_active_buttons"),
    ("cS-notAccent", "settings.themes.element_other"),
]

# --- Горячие клавиши (шаг 117): соответствие Qt.Key → Windows VK ---
# Нужно как запасной путь, когда событие синтезировано (QKeyEvent без nativeVirtualKey):
# реальные события сначала берут event.nativeVirtualKey().
_HOTKEY_QT_KEY_TO_VK: dict[int, int] = {
    int(Qt.Key.Key_Space): 0x20,
    int(Qt.Key.Key_Escape): 0x1B,
    int(Qt.Key.Key_Return): 0x0D,
    int(Qt.Key.Key_Enter): 0x0D,
    int(Qt.Key.Key_Tab): 0x09,
    int(Qt.Key.Key_Backspace): 0x08,
    int(Qt.Key.Key_Insert): 0x2D,
    int(Qt.Key.Key_Delete): 0x2E,
    int(Qt.Key.Key_Home): 0x24,
    int(Qt.Key.Key_End): 0x23,
    int(Qt.Key.Key_PageUp): 0x21,
    int(Qt.Key.Key_PageDown): 0x22,
    int(Qt.Key.Key_Left): 0x25,
    int(Qt.Key.Key_Up): 0x26,
    int(Qt.Key.Key_Right): 0x27,
    int(Qt.Key.Key_Down): 0x28,
}
for _hotkey_f_index in range(1, 25):
    _hotkey_f_key = getattr(Qt.Key, f"Key_F{_hotkey_f_index}", None)
    if _hotkey_f_key is not None:
        _HOTKEY_QT_KEY_TO_VK[int(_hotkey_f_key)] = 0x70 + _hotkey_f_index - 1
for _hotkey_mod_name, _hotkey_mod_vk in (
    ("Key_Control", 0x11),
    ("Key_Shift", 0x10),
    ("Key_Alt", 0x12),
    ("Key_AltGr", 0x12),
    ("Key_Meta", 0x5B),
    ("Key_Super_L", 0x5B),
    ("Key_Super_R", 0x5C),
):
    _hotkey_mod_key = getattr(Qt.Key, _hotkey_mod_name, None)
    if _hotkey_mod_key is not None:
        _HOTKEY_QT_KEY_TO_VK[int(_hotkey_mod_key)] = _hotkey_mod_vk
del _hotkey_f_index, _hotkey_f_key, _hotkey_mod_name, _hotkey_mod_vk, _hotkey_mod_key
# Шаг 124: OEM-клавиши символов : ? > (физические VK 0xBA/0xBF/0xBE) для
# синтезированных событий без nativeVirtualKey; Shift берётся из modifiers.
for _hotkey_sym_name, _hotkey_sym_vk in (
    ("Key_Semicolon", 0xBA),
    ("Key_Colon", 0xBA),
    ("Key_Slash", 0xBF),
    ("Key_Question", 0xBF),
    ("Key_Less", 0xBE),
    ("Key_Greater", 0xBE),
    ("Key_Period", 0xBE),
):
    _hotkey_sym_key = getattr(Qt.Key, _hotkey_sym_name, None)
    if _hotkey_sym_key is not None:
        _HOTKEY_QT_KEY_TO_VK[int(_hotkey_sym_key)] = _hotkey_sym_vk
del _hotkey_sym_name, _hotkey_sym_vk, _hotkey_sym_key


class ThemePreviewWidget(QWidget):
    """Карточка-превью темы 140×140 с кастомной отрисовкой.

    Эмитит clicked(theme_name) по ЛКМ. Цвета берёт из переданного словаря
    (копия colors из _loaded_themes, а не ссылка на шаблон на диске).
    """

    clicked = pyqtSignal(str)

    def __init__(
        self,
        colors: dict,
        theme_name: str,
        border_color: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._colors = colors
        self._theme_name = theme_name
        self._border_color = border_color
        self.setFixedSize(140, 140)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # шаг 140: карточка — кастомный клавиатурный кандидат PopupNavigator
        self.setProperty("popupNavigable", True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def popup_activate(self) -> None:
        """Enter с клавиатуры: тот же путь, что и ЛКМ (clicked → _on_theme_clicked)."""
        self.clicked.emit(self._theme_name)

    def set_border_color(self, color: str) -> None:
        """Меняет цвет рамки карточки. Ранний return при совпадении —
        чтобы не вызывать update() на каждый тик дебаунса превью."""
        if self._border_color == color:
            return
        self._border_color = color
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._theme_name)
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        colors = self._colors

        # Фон карточки
        painter.fillRect(QRect(0, 0, 140, 140), QColor(colors["cS-background"]))
        # Верхняя часть (шапка)
        painter.fillRect(QRect(0, 0, 140, 40), QColor(colors["cS-backElements"]))
        # Правая полоса
        painter.fillRect(QRect(120, 40, 20, 100), QColor(colors["cS-notAccent"]))
        # Верхние квадраты 20×20
        painter.fillRect(QRect(10, 10, 20, 20), QColor(colors["cS-activeButton"]))
        painter.fillRect(QRect(40, 10, 20, 20), QColor(colors["cS-buttons"]))
        painter.fillRect(QRect(70, 10, 20, 20), QColor(colors["cS-buttons"]))
        # Средний блок
        painter.fillRect(QRect(10, 50, 70, 20), QColor(colors["cS-activeButton"]))
        painter.fillRect(QRect(90, 50, 20, 20), QColor(colors["cS-buttons"]))
        # Нижние прямоугольники (имитация текста)
        painter.fillRect(QRect(10, 80, 70, 20), QColor(colors["cS-text"]))
        painter.fillRect(QRect(10, 110, 70, 20), QColor(colors["cS-text"]))
        # Нижние квадраты (имитация кнопок)
        painter.fillRect(QRect(90, 80, 20, 20), QColor(colors["cS-buttons"]))
        painter.fillRect(QRect(90, 110, 20, 20), QColor(colors["cS-buttons"]))
        # Обводка карточки (цвет cS-buttons ТЕКУЩЕЙ темы, а не шаблона)
        painter.setPen(QPen(QColor(self._border_color), 1))
        painter.drawRect(QRect(0, 0, 139, 139))
        painter.end()


class LanguageComboBox(QComboBox):
    """Выпадающий список языков: перед показом списка эмитит popupOpening.

    Окно настроек по этому сигналу заново сканирует папку Languages, чтобы
    пользовательские *.txt, добавленные при открытом окне, сразу были в списке.
    """

    popupOpening = pyqtSignal()

    def showPopup(self) -> None:
        self.popupOpening.emit()
        super().showPopup()


class IconPackComboBox(LanguageComboBox):
    """Выпадающий список паков иконок: перед показом эмитит popupOpening.

    Окно настроек по этому сигналу заново сканирует папку Icons, чтобы
    пользовательские папки, добавленные при открытом окне, сразу были в списке.
    """


class HoverModeSelector(QWidget):
    """Тумблер-сегмент из двух кнопок: «Затемнение» / «Осветление».

    QButtonGroup(exclusive=True) держит ровно один выбранный сегмент. Клик по уже
    выбранному сегменту ничего не меняет и modeChanged не эмитит. set_mode() гасит
    сигналы кнопок (QSignalBlocker) и не эмитит modeChanged; невалидное значение — dark.
    """

    modeChanged = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._mode = DEFAULT_HOVER_STATE
        self.setObjectName("hoverModeSelector")
        self.setFixedSize(THEME_HINT_COLUMN_WIDTH, FIELD_HEIGHT)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._dark_button = QPushButton(tr("settings.themes.hover_dark"))
        self._dark_button.setObjectName("hoverModeDarkButton")
        self._light_button = QPushButton(tr("settings.themes.hover_light"))
        self._light_button.setObjectName("hoverModeLightButton")
        for button in (self._dark_button, self._light_button):
            button.setCheckable(True)
            button.setFixedHeight(FIELD_HEIGHT)
            layout.addWidget(button, 1)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.addButton(self._dark_button, 0)
        self._group.addButton(self._light_button, 1)
        # clicked(bool) передаёт checked: в лямбду принимаем его и игнорируем
        self._dark_button.clicked.connect(
            lambda checked=False: self._on_clicked("dark")
        )
        self._light_button.clicked.connect(
            lambda checked=False: self._on_clicked("light")
        )
        self.set_mode(DEFAULT_HOVER_STATE)

    def retranslate(self) -> None:
        """Обновляет подписи сегментов на текущем языке (режим не меняется)."""
        self._dark_button.setText(tr("settings.themes.hover_dark"))
        self._light_button.setText(tr("settings.themes.hover_light"))

    def mode(self) -> str:
        """Текущее значение: "dark" | "light"."""
        return self._mode

    def set_mode(self, mode: str) -> None:
        """Программно выставляет режим; сигналов не эмитит."""
        normalized = mode if mode in HOVER_STATE_VALUES else DEFAULT_HOVER_STATE
        self._mode = normalized
        dark_block = QSignalBlocker(self._dark_button)
        light_block = QSignalBlocker(self._light_button)
        try:
            self._dark_button.setChecked(normalized == "dark")
            self._light_button.setChecked(normalized == "light")
        finally:
            del dark_block, light_block

    def _on_clicked(self, mode: str) -> None:
        """Клик пользователя: эмит только при реальной смене режима."""
        if mode == self._mode:
            return
        self._mode = mode
        self.modeChanged.emit(mode)


class _SettingsHeader(QWidget):
    """Шапка окна настроек: заголовок, растяжка и крестик.

    Перетаскивание — системный move-loop (startSystemMove), как у TitleBar:
    своя геометрия и «доснап» не нужны, оконный менеджер справляется сам.
    """

    closeRequested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsWindowHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(WINDOW_HEADER_HEIGHT)

        layout = QHBoxLayout(self)
        # крестик отступает от краёв ровно на HEADER_MARGIN: по бокам — поля layout,
        # сверху/снизу — центрирование в шапке высотой кнопка + 2×HEADER_MARGIN
        layout.setContentsMargins(HEADER_MARGIN, 0, HEADER_MARGIN, 0)
        layout.setSpacing(8)

        self.title_label = QLabel(tr("settings.header.title"))
        self.title_label.setObjectName("settingsWindowTitle")
        # без этого ЛКМ по тексту забирает QLabel и перетаскивание за шапку не начнётся
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)

        self._close_button = QPushButton("✕")
        self._close_button.setObjectName("settingsWindowCloseButton")
        self._close_button.setFixedSize(FIELD_HEIGHT, FIELD_HEIGHT)
        self._close_button.setFlat(True)
        self._close_button.setToolTip(tr("settings.header.close_tooltip"))
        # clicked(bool) передаёт аргумент: лямбда с checked=False принимает его сама
        self._close_button.clicked.connect(
            lambda checked=False: self.closeRequested.emit()
        )
        layout.addWidget(self._close_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def retranslate(self) -> None:
        """Обновляет заголовок и подсказку крестика на текущем языке."""
        self.title_label.setText(tr("settings.header.title"))
        self._close_button.setToolTip(tr("settings.header.close_tooltip"))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self.window().windowHandle()
            if handle is not None:
                handle.startSystemMove()
            event.accept()
        else:
            super().mousePressEvent(event)


class _WrapLabel(QLabel):
    """QLabel с переносом по словам, не раздувающий ряд минимальной шириной.

    У обычного QLabel с wordWrap минимальная ширина всё равно зависит от
    текста и может вытолкнуть строку горячих клавиш за viewport; здесь
    минимальная ширина по горизонтали обнуляется, высота считается по
    переносу (heightForWidth).
    """

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        if self.wordWrap():
            hint.setWidth(0)
        return hint


class ThemesRowScrollArea(QScrollArea):
    """Горизонтальный ряд карточек тем: своя полоса прокрутки и колесо мыши.

    Вертикальная прокрутка выключена насовсем — ряд однострочный, поэтому колесо
    крутит его по горизонтали (приём как у TagRowScrollArea в app/tag_row.py).
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("themesRowScrollArea")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Вьюпорт QScrollArea по умолчанию заливается палитрой QPalette::Base (белой) —
        # та же готча, что была у страницы настроек до шага 69.2. Поэтому вьюпорт
        # обесцвечен (прозрачный фон в QSS по #themesRowViewport), а цвет ряда
        # @cS-background рисует контент #themesRowContent, которому задан
        # WA_StyledBackground: фон обязан приходить из QSS, а не из палитры.
        self.viewport().setAutoFillBackground(False)
        self.viewport().setObjectName("themesRowViewport")

        # свой скроллбар ставим через setHorizontalScrollBar: иначе QSS #themesRowScrollBar
        # не применится (прокрутка Qt создаёт его сама без objectName)
        horizontal_bar = QScrollBar(Qt.Orientation.Horizontal)
        horizontal_bar.setObjectName("themesRowScrollBar")
        self.setHorizontalScrollBar(horizontal_bar)

        content = QWidget()
        content.setObjectName("themesRowContent")
        # Фон ряда теперь рисует ИМЕННО контент (цвет @cS-background из QSS), поэтому
        # WA_StyledBackground обязателен: без атрибута QSS-фон наследника QWidget не
        # закрасится, и сквозь прозрачный вьюпорт снова просвечивал бы белый Base.
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._themes_layout = QHBoxLayout(content)
        self._themes_layout.setContentsMargins(0, 0, 0, 0)
        self._themes_layout.setSpacing(THEME_CARD_GAP)
        self._themes_layout.addStretch(1)  # карточки вставляются ПЕРЕД растяжкой
        self.setWidget(content)

    @property
    def themes_layout(self) -> QHBoxLayout:
        """Layout контента ряда: карточки вставляет и пересобирает хозяин окна."""
        return self._themes_layout

    def wheelEvent(self, event: QWheelEvent) -> None:
        notches = event.angleDelta().y() / 120
        scrollbar = self.horizontalScrollBar()
        scrollbar.setValue(scrollbar.value() - round(notches) * THEMES_SCROLL_STEP_PX)
        event.accept()


class SettingsWindow(QWidget):
    """Окно настроек: четыре вкладки — Информация, Визуал, Параметры, Горячие Клавиши.

    Экземпляр один на панель треков: панель создаёт окно лениво и открывает его
    повторно (open_window) вместо повторного конструирования. Данные — переданные
    Settings/Library/TagsStore, второй store не создаётся, Library.load() не зовётся.
    """

    # новые применённые скорости (после клампа, из store): панель передаёт их в список
    scrollSpeedsApplied = pyqtSignal(int, int)
    # шаблон успешно импортирован: панель пересобирает список, кнопки тегов и «Sort»
    orderApplied = pyqtSignal()
    # «Отмечать найденный трек» изменено: панель передаёт значение в список (шаг 72).
    # Значение — уже из store, после записи: строка «Найти и пометить» применяется сразу.
    markFoundChanged = pyqtSignal(bool)
    # шаг 78: «Автоскролл активного трека» изменён; несёт значение ИЗ STORE после записи
    autoScrollChanged = pyqtSignal(bool)
    # шаг 102: пак иконок изменён в окне; несёт значение ИЗ STORE после записи
    iconPackChanged = pyqtSignal(str)
    # шаг 106: скорость прокрутки списка колесом мыши изменена; значение ИЗ STORE
    trackListWheelSpeedApplied = pyqtSignal(int)
    # шаг 107: скорость прокрутки ряда тегов колесом мыши изменена; значение ИЗ STORE
    tagRowWheelSpeedApplied = pyqtSignal(int)
    # шаг 108: группы тегов на скроллбаре изменены; несёт (show, size) ИЗ STORE
    tagGroupsScrollbarChanged = pyqtSignal(bool, int)
    # шаг 117: горячие клавиши изменены пользователем и записаны в hotkeys.txt
    hotkeysChanged = pyqtSignal()
    # интервал автоповтора переключения тегов по клавише изменён; значение ИЗ STORE
    tagKeySwitchIntervalApplied = pyqtSignal(int)
    # интервал автоповтора переключения треков по клавише изменён; значение ИЗ STORE
    trackKeySwitchIntervalApplied = pyqtSignal(int)

    def __init__(
        self,
        settings: Settings,
        library: Library,
        tags_store: TagsStore,
        parent=None,
        *,
        hotkeys_path: Path | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint,
        )
        self._settings = settings
        self._library = library
        self._tags_store = tags_store
        # шаг 117: путь к hotkeys.txt; None — актуальный HOTKEYS_PATH на момент вызова
        self._hotkeys_path = (
            Path(hotkeys_path)
            if hotkeys_path is not None
            else Path(hotkeys_config.HOTKEYS_PATH)
        )
        self._hotkeys: dict[str, str] = load_hotkeys(self._hotkeys_path)
        self._hotkey_rows: dict[str, dict[str, QWidget]] = {}
        self._hotkey_category_titles: dict[str, QLabel] = {}
        self._hotkey_action_labels: dict[str, QLabel] = {}
        self._hotkey_footer_note: QLabel | None = None
        self._hotkey_popups_note: QLabel | None = None
        self._hotkey_capture_action: str | None = None
        self._hotkey_pending_combo: str | None = None
        self._hotkey_held: list[tuple[int | None, int]] = []
        self._hotkey_modifiers_down: set[str] = set()
        self._hotkey_capture_filter_installed: bool = False
        self.setObjectName("settingsWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # пустой список обязателен ДО resize: resizeEvent может прийти раньше,
        # чем ручки будут созданы, и update_edge_geometries просто ничего не сделает
        self._edges: list[ResizeEdge] = []
        # app-level фильтр «клик вне окна закрывает»: ставится в showEvent, снимается
        # в hideEvent (иначе висящий фильтр ловил бы клики по главному окну)
        self._outside_click_filter: bool = False
        # отложенное закрытие по клику вне окна: нельзя закрывать окно (и снимать фильтр)
        # прямо внутри вызова фильтра — иначе повторное открытие тем же кликом ломается.
        # Таймер — ребёнок окна: он умрёт вместе с ним и не выстрелит в удалённый объект.
        self._outside_close_pending: bool = False
        self._outside_close_timer = QTimer(self)
        self._outside_close_timer.setSingleShot(True)
        self._outside_close_timer.timeout.connect(self._close_after_outside_press)
        self.resize(SETTINGS_WINDOW_WIDTH, SETTINGS_WINDOW_HEIGHT)
        self.setMinimumSize(SETTINGS_WINDOW_MIN_WIDTH, SETTINGS_WINDOW_MIN_HEIGHT)

        # --- Состояние тем (перенесено из прежнего попапа тем) ---
        # 10 ключей: 6 цветов + 4 режима наведения (шаг 81)
        self._current_colors: dict[str, str] = normalize_theme(load_colors())
        self._loaded_themes: list[dict] = []
        self._preview_widgets: list[ThemePreviewWidget] = []
        self._swatches: dict[str, QPushButton] = {}
        # базовый цвет → HoverModeSelector (4 тумблера в правом столбце «Тем»)
        self._hover_selectors: dict[str, HoverModeSelector] = {}
        # ссылки на переводимые виджеты для retranslate()
        self._element_labels: dict[str, QLabel] = {}
        self._speed_labels: dict[str, QLabel] = {}
        self._hover_header_label: QLabel | None = None
        self._picker_target: str | None = None
        # Имена шаблонов, скрытых в текущей сессии (страховка на случай, если файл удалить
        # не удалось). Успешное удаление убирает шаблон и с диска — см. _on_remove_theme.
        self._removed_themes: set[str] = set()
        # Отложенное восстановление горизонтального скролла ряда: пересборка обнуляет
        # диапазон, поэтому значение возвращается в singleShot(0), после пересчёта layout.
        # _themes_scroll_pending защищает от серии быстрых пересборок (вторая не прочитает
        # уже сброшенный 0), _themes_scroll_generation — анти-гонка устаревших вызовов.
        self._themes_scroll_pending: int | None = None
        self._themes_scroll_generation: int = 0

        self._picker_popup = ColorPickerPopup(self)
        self._picker_popup.colorSelected.connect(self._on_picker_color_selected)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._flush_save)

        # Отдельный таймер на применение стиля: ColorPickerPopup эмитит colorSelected
        # на КАЖДЫЙ mousemove внутри SV-квадрата/ползунка, а app.setStyleSheet()
        # переполировывает все виджеты приложения — без дебаунса drag в палитре «жуётся».
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._apply_preview)

        self._build_layout()
        # шаг 136: клавиатурная навигация по окну настроек (стрелки/Enter/Esc/1-4)
        self._popup_navigator = PopupNavigator(
            self,
            on_cancel=self.close,
            candidate_provider=self._popup_candidates,
            tab_actions={
                "popup_tab_info": lambda: self._activate_popup_tab(0),
                "popup_tab_visual": lambda: self._activate_popup_tab(1),
                "popup_tab_parameters": lambda: self._activate_popup_tab(2),
                "popup_tab_hotkeys": lambda: self._activate_popup_tab(3),
            },
            hotkeys_path=self._hotkeys_path,
        )
        self._tabs.currentChanged.connect(self._on_settings_tab_changed)
        # живое переключение языка: смена глобального языка перерисовывает все
        # статические тексты окна без перезапуска и без записи в settings.json
        language_signals.languageChanged.connect(self._on_language_changed)
        self._refresh_language_combo()
        self._refresh_icon_combo()
        self.retranslate()

        # ручки изменения размера: полосы поверх контента, геометрия — сразу, чтобы
        # до первого resizeEvent они уже лежали по краям окна
        self._edges = install_resize_edges(self)
        update_edge_geometries(self, self._edges)

    # --- Сборка каркаса ---

    def _build_layout(self) -> None:
        """Шапка + вкладки: «Информация», «Визуал», «Параметры», «Горячие Клавиши»."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._header = _SettingsHeader()
        self._header.closeRequested.connect(self.close)
        layout.addWidget(self._header)

        self._tabs = QTabWidget()
        self._tabs.setObjectName("settingsTabs")

        # пустые страницы — действительно без детей: никаких заглушек-подписей
        info_page = QWidget()
        info_page.setObjectName("settingsInfoPage")
        visual_page = self._build_visual_page()
        parameters_page = self._build_parameters_page()
        hotkeys_page = self._build_hotkeys_page()

        self._tabs.addTab(info_page, tr("settings.tabs.info"))
        self._tabs.addTab(visual_page, tr("settings.tabs.visual"))
        self._tabs.addTab(parameters_page, tr("settings.tabs.parameters"))
        self._tabs.addTab(hotkeys_page, tr("settings.tabs.hotkeys"))
        layout.addWidget(self._tabs, 1)

        # Кнопка «Вернуть по умолчанию все клавиши» в строке вкладок справа от
        # вкладки «Горячие Клавиши»: дочерняя у self._tabs, а не у tabBar, иначе
        # QTabBar обрезает её по своей ширине (~сумма вкладок). Геометрия — вручную.
        self._reset_all_hotkeys_button = QPushButton(
            tr("settings.hotkeys.reset_all"), self._tabs
        )
        self._reset_all_hotkeys_button.setObjectName("resetAllHotkeysButton")
        self._reset_all_hotkeys_button.setVisible(False)
        self._reset_all_hotkeys_button.clicked.connect(
            lambda checked=False: self._on_reset_all_hotkeys()
        )
        self._update_reset_all_hotkeys_button()

    def _build_scrollable_page(self, page_object_name: str) -> tuple[QWidget, QVBoxLayout]:
        """Прокручиваемая страница-колонка (скролл только вертикальный).

        Элементы внутри не меняют размер от размера окна: фиксированные ширины/высоты
        у полей и кнопок; по ширине тянется только список шаблонов тем, по высоте — ничего
        (внизу страницы растяжка). Прокрутка — потому что минимальная высота окна
        маленькая (SETTINGS_WINDOW_MIN_HEIGHT).
        """
        page = QWidget()
        page.setObjectName(page_object_name)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("settingsPageScrollArea")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # фон страницы рисует КОНТЕНТ, а не вьюпорт: у QScrollArea вьюпорт по умолчанию
        # заливается палитрой Base (белый) — без этих двух строк страница была белой
        viewport = scroll.viewport()
        viewport.setObjectName("settingsPageViewport")
        viewport.setAutoFillBackground(False)
        # свой скроллбар ставим через setVerticalScrollBar: QSS красит его по objectName
        # (тот же стиль, что у списка треков, — #settingsScrollBar в styles.qss)
        vertical_bar = QScrollBar(Qt.Orientation.Vertical)
        vertical_bar.setObjectName("settingsScrollBar")
        scroll.setVerticalScrollBar(vertical_bar)

        content = QWidget()
        content.setObjectName("settingsPageContent")
        # Контент непрозрачен и получает цвет @cS-backElements из QSS: так белый Base
        # вьюпорта не просвечивает ни при какой прокрутке/высоте окна
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(CONTENT_MARGIN, CONTENT_MARGIN, CONTENT_MARGIN, CONTENT_MARGIN)
        # зазор между БЛОКАМИ настроек (SECTION_GAP), внутри блока — SECTION_SPACING
        layout.setSpacing(SECTION_GAP)
        scroll.setWidget(content)
        page_layout.addWidget(scroll)
        return page, layout

    def _build_visual_page(self) -> QWidget:
        """Страница «Визуал»: язык, паки иконок, темы и группы тегов по порядку."""
        page, layout = self._build_scrollable_page("settingsVisualPage")
        # секция смены языка — строго первая на странице (шаг 88)
        layout.addWidget(self._build_language_section())
        # секция смены пака иконок — сразу после языка (шаг 102)
        layout.addWidget(self._build_icons_section())
        layout.addLayout(self._build_themes_section())
        # группы тегов на скроллбаре (шаг 108) — после тем, перед растяжкой
        layout.addWidget(self._build_tag_groups_section())
        # высота страницы фиксирована содержимым: лишнее место окна остаётся внизу,
        # а не растягивает ряд шаблонов по высоте
        layout.addStretch(1)
        return page

    def _build_parameters_page(self) -> QWidget:
        """Страница «Параметры»: скорости прокрутки, сортировка (Orders), поведение."""
        page, layout = self._build_scrollable_page("settingsParametersPage")
        layout.addWidget(self._build_speeds_section())
        # секция скорости прокрутки колесом мыши (шаг 106) — сразу после
        # «Скорость прокрутки списка, перемещая треки»
        layout.addWidget(self._build_wheel_list_speed_section())
        # секция скорости прокрутки ряда тегов колёсиком мыши (шаг 107) — сразу
        # после секции скорости колеса списка треков
        layout.addWidget(self._build_wheel_tag_row_speed_section())
        # интервалы автоповтора переключения тегов/треков по клавише — перед Orders
        layout.addWidget(self._build_tag_key_switch_interval_section())
        layout.addWidget(self._build_track_key_switch_interval_section())
        layout.addWidget(self._build_orders_section())
        # секция поведения (шаг 72) — в самом низу, перед растяжкой: у неё нет своего
        # заголовка, она идёт последним блоком страницы «Параметры»
        layout.addWidget(self._build_behavior_checkboxes())
        layout.addStretch(1)
        return page

    # --- Страница «Горячие Клавиши» (шаг 117) ---

    def _build_hotkeys_page(self) -> QWidget:
        """Страница «Горячие Клавиши»: три категории строго в порядке CATEGORY_ORDER."""
        page, layout = self._build_scrollable_page("settingsHotkeysPage")
        for category in CATEGORY_ORDER:
            layout.addWidget(self._build_hotkeys_category_section(category))
        layout.addStretch(1)
        self._refresh_hotkey_rows()
        return page

    def _build_hotkeys_category_section(self, category: str) -> QWidget:
        """Секция категории: заголовок и строки действий (area-switch первым).

        Шаг 124: в track_list перед первым footer-действием добавляется подпись
        о приоритете клавиш футера в режиме выделения треков.
        """
        section = QWidget()
        section.setObjectName("hotkeysCategorySection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        title = self._section_title(tr(CATEGORY_TITLE_KEYS[category]))
        self._hotkey_category_titles[category] = title
        layout.addWidget(title)
        footer_note_added = False
        for action in actions_for_category(category):
            if (
                category == CATEGORY_TRACK_LIST
                and not footer_note_added
                and is_footer_action(action)
            ):
                footer_note = QLabel(
                    tr("settings.hotkeys.footer_priority_note")
                )
                footer_note.setObjectName("hotkeysFooterNote")
                footer_note.setWordWrap(True)
                layout.addWidget(footer_note)
                self._hotkey_footer_note = footer_note
                footer_note_added = True
            layout.addWidget(self._build_hotkey_row(action))
        if category == CATEGORY_POPUPS:
            # Шаг 134: нередактируемая памятка о фиксированных Esc/Enter.
            popups_note = QLabel(tr("settings.hotkeys.popups.fixed_note"))
            popups_note.setObjectName("hotkeysPopupsFixedNote")
            popups_note.setWordWrap(True)
            layout.addWidget(popups_note)
            self._hotkey_popups_note = popups_note
        return section

    def _build_hotkey_row(self, action) -> QWidget:
        """Строка действия: захват, описание, сброс и подсказка в один ряд.

        Шаг 121: контейнер строки — QFrame (#hotkeyRow) с обводкой конфликтов.
        Ряд горизонтальный: кнопка захвата (180 px), подпись действия, кнопка
        сброса, подсказка и растяжка в конце. Подпись и подсказка переносятся
        по словам, поэтому при узком окне и видимом вертикальном скроллбаре
        строка не становится шире viewport, а высота строки растёт; кнопки
        захвата и сброса стоят в одном ряду на одной высоте.
        """
        row_widget = QFrame()
        row_widget.setObjectName("hotkeyRow")
        row_widget.setProperty("hotkeyState", HOTKEY_OK)
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(8, 6, 8, 6)
        row_layout.setSpacing(SECTION_SPACING)

        capture_button = QPushButton(
            display_combo(
                self._hotkeys[action.id],
                allow_digits=action_allows_digits(action.id),
            )
        )
        capture_button.setObjectName("hotkeyCaptureButton")
        capture_button.setFixedSize(180, FIELD_HEIGHT)
        capture_button.setProperty("hotkeyCapturing", "false")
        capture_button.clicked.connect(
            lambda checked=False, action_id=action.id: self._begin_hotkey_capture(action_id)
        )
        row_layout.addWidget(capture_button, 0, Qt.AlignmentFlag.AlignTop)

        action_label = _WrapLabel(tr(action.title_key))
        action_label.setObjectName("hotkeyActionLabel")
        action_label.setWordWrap(True)
        label_policy = QSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        label_policy.setHeightForWidth(True)
        action_label.setSizePolicy(label_policy)
        row_layout.addWidget(action_label, 0, Qt.AlignmentFlag.AlignTop)
        self._hotkey_action_labels[action.id] = action_label

        reset_button = QPushButton(tr("settings.hotkeys.reset"))
        reset_button.setObjectName("hotkeyResetButton")
        reset_button.setFixedHeight(FIELD_HEIGHT)
        reset_button.clicked.connect(
            lambda checked=False, action_id=action.id: self._on_hotkey_reset(action_id)
        )
        row_layout.addWidget(reset_button, 0, Qt.AlignmentFlag.AlignTop)

        hint_label = _WrapLabel("")
        hint_label.setObjectName("hotkeyHintLabel")
        hint_label.setWordWrap(True)
        hint_policy = QSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        hint_policy.setHeightForWidth(True)
        hint_label.setSizePolicy(hint_policy)
        hint_label.setVisible(False)
        row_layout.addWidget(hint_label, 0, Qt.AlignmentFlag.AlignTop)
        row_layout.addStretch(1)

        self._hotkey_rows[action.id] = {
            "row": row_widget,
            "widget": row_widget,
            "button": capture_button,
            "label": action_label,
            "reset": reset_button,
            "hint": hint_label,
        }
        return row_widget

    def _hotkey_capture_display_text(self, action_id: str) -> str:
        """Текст кнопки захвата: prompt/кандидат во время захвата, иначе комбинация."""
        allow_digits = action_allows_digits(action_id)
        if self._hotkey_capture_action == action_id:
            if self._hotkey_pending_combo is not None:
                return display_combo(
                    self._hotkey_pending_combo, allow_digits=allow_digits
                )
            return tr("settings.hotkeys.capture_prompt")
        return display_combo(
            self._hotkeys.get(action_id, ""), allow_digits=allow_digits
        )

    @staticmethod
    def _set_hotkey_dynamic_property(
        widget: QWidget, name: str, value: str
    ) -> None:
        """Выставляет dynamic property и переполировывает виджет для QSS."""
        widget.setProperty(name, value)
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)
        widget.update()

    def _refresh_hotkey_rows(self) -> None:
        """Пересчитывает конфликты и обновляет ВСЕ строки страницы горячих клавиш."""
        statuses = analyze_hotkeys(self._hotkeys)
        for action in ACTIONS:
            row = self._hotkey_rows.get(action.id)
            if row is None:
                continue
            action_id = action.id
            state = statuses.get(action_id, HOTKEY_OK)
            # шаг 121: обводка конфликтов — на контейнере строки, не на кнопке
            self._set_hotkey_dynamic_property(row["row"], "hotkeyState", state)
            button = row["button"]
            button.setText(self._hotkey_capture_display_text(action_id))
            capturing = self._hotkey_capture_action == action_id
            self._set_hotkey_dynamic_property(
                button, "hotkeyCapturing", "true" if capturing else "false"
            )

            hint = row["hint"]
            if state == HOTKEY_CROSS:
                hint.setText(tr("settings.hotkeys.cross_hint"))
                hint.setVisible(True)
            elif state == HOTKEY_CONFLICT:
                hint.setText(tr("settings.hotkeys.conflict_hint"))
                hint.setVisible(True)
            else:
                hint.setText("")
                hint.setVisible(False)

            row["reset"].setText(tr("settings.hotkeys.reset"))
            row["reset"].setVisible(is_customized(self._hotkeys, action_id))
            label = self._hotkey_action_labels.get(action_id)
            if label is not None:
                label.setText(tr(action.title_key))
        self._update_reset_all_hotkeys_button()

    def _update_reset_all_hotkeys_button(self) -> None:
        """Показывает/скрывает и позиционирует кнопку сброса всех клавиш в строке вкладок."""
        button = getattr(self, "_reset_all_hotkeys_button", None)
        tabs = getattr(self, "_tabs", None)
        if button is None or tabs is None:
            return
        has_custom = any(is_customized(self._hotkeys, action.id) for action in ACTIONS)
        button.setText(tr("settings.hotkeys.reset_all"))
        tab_bar = tabs.tabBar()
        rect = tab_bar.tabRect(RESET_ALL_HOTKEYS_TAB_INDEX)
        if rect.isNull():
            button.setVisible(False)
            return
        button.ensurePolished()
        origin = tab_bar.mapTo(tabs, rect.topLeft())
        # origin уже включает rect.x(): правый край вкладки в координатах tabs —
        # origin.x() + rect.width() - 1, поэтому +1+gap даёт ширину + gap
        x = origin.x() + rect.width() + RESET_ALL_HOTKEYS_GAP
        y = origin.y()
        height = rect.height()
        width = button.sizeHint().width()
        # При сужении окна кнопка не должна вылезать за правый край tabs:
        # сжимаем ширину до доступной, а если места совсем нет — скрываем.
        available = tabs.width() - x - RESET_ALL_HOTKEYS_RIGHT_MARGIN
        visible = has_custom and available >= RESET_ALL_HOTKEYS_MIN_WIDTH
        width = min(width, max(0, available))
        button.setVisible(visible)
        button.setGeometry(x, y, width, height)
        button.raise_()

    def _on_reset_all_hotkeys(self) -> None:
        """Сброс всех действий к дефолтам, запись hotkeys.txt и уведомление панели."""
        if self._hotkey_capture_action is not None:
            self._end_hotkey_capture()
        previous = dict(self._hotkeys)
        reset_all_hotkeys(self._hotkeys)
        saved = save_hotkeys(self._hotkeys, self._hotkeys_path)
        if not saved:
            self._hotkeys.clear()
            self._hotkeys.update(previous)
            self._refresh_hotkey_rows()
            self._update_reset_all_hotkeys_button()
            return
        self._refresh_hotkey_rows()
        self._reload_popup_bindings()
        self._update_reset_all_hotkeys_button()
        self.hotkeysChanged.emit()

    def _on_hotkey_reset(self, action_id: str) -> None:
        """Сброс действия к дефолту, запись hotkeys.txt и уведомление панели."""
        if action_id not in ACTIONS_BY_ID:
            return
        if self._hotkey_capture_action is not None:
            self._end_hotkey_capture()
        previous = self._hotkeys.get(action_id)
        reset_action(self._hotkeys, action_id)
        saved = save_hotkeys(self._hotkeys, self._hotkeys_path)
        if not saved and previous is not None:
            self._hotkeys[action_id] = previous
        self._refresh_hotkey_rows()
        if saved:
            self._reload_popup_bindings()
            self.hotkeysChanged.emit()

    # --- Захват клавиши/сочетания (шаг 117) ---

    def _begin_hotkey_capture(self, action_id: str) -> None:
        """Включает режим захвата клавиатуры для действия action_id."""
        if action_id not in ACTIONS_BY_ID:
            return
        if self._hotkey_capture_action is not None:
            self._end_hotkey_capture()
        self._hotkey_capture_action = action_id
        self._hotkey_pending_combo = None
        self._hotkey_held = []
        self._hotkey_modifiers_down = set()
        # шаг 136: на время захвата навигатор не перехватывает клавиши
        self._popup_navigator.clear_selection()
        self._popup_navigator.set_suspended(True)
        self._install_hotkey_capture_filter()
        self._refresh_hotkey_rows()

    def _end_hotkey_capture(self) -> None:
        """Завершает захват (без сохранения) и снимает фильтр клавиатуры."""
        self._hotkey_capture_action = None
        self._hotkey_pending_combo = None
        self._hotkey_held = []
        self._hotkey_modifiers_down = set()
        self._remove_hotkey_capture_filter()
        # шаг 136: возвращаем клавиатурную навигацию после захвата
        self._popup_navigator.set_suspended(False)

    def _cancel_hotkey_capture(self) -> None:
        """Esc/скрытие/потеря фокуса: отменить захват и вернуть текущие тексты."""
        if self._hotkey_capture_action is None:
            return
        self._end_hotkey_capture()
        self._refresh_hotkey_rows()

    def _confirm_hotkey_capture(self) -> None:
        """Enter: сохранить pending-кандидат, обновить все строки и эмитнуть сигнал."""
        action_id = self._hotkey_capture_action
        if action_id is None:
            return
        pending = self._hotkey_pending_combo
        canonical = (
            canonicalize_action_combo(action_id, pending)
            if isinstance(pending, str)
            else None
        )
        if canonical is None:
            # валидного кандидата нет — ничего не сохраняем, остаёмся в захвате
            return
        previous = self._hotkeys.get(action_id)
        self._hotkeys[action_id] = canonical
        saved = save_hotkeys(self._hotkeys, self._hotkeys_path)
        if not saved:
            if previous is not None:
                self._hotkeys[action_id] = previous
            self._end_hotkey_capture()
            self._refresh_hotkey_rows()
            return
        self._end_hotkey_capture()
        self._refresh_hotkey_rows()
        self._reload_popup_bindings()
        self.hotkeysChanged.emit()

    @staticmethod
    def _hotkey_event_vk(event: QKeyEvent) -> int | None:
        """Windows VK события: nativeVirtualKey, иначе запасное сопоставление Qt.Key."""
        try:
            native = int(event.nativeVirtualKey())
        except (TypeError, ValueError):
            native = 0
        if native > 0:
            return native
        try:
            key = int(event.key())
        except (TypeError, ValueError):
            return None
        if 0x41 <= key <= 0x5A or 0x30 <= key <= 0x39:
            return key
        return _HOTKEY_QT_KEY_TO_VK.get(key)

    @staticmethod
    def _hotkey_modifier_token(vk: int | None) -> str | None:
        """Токен модификатора (ctrl/alt/shift/meta) по VK или None."""
        if vk in (0x5B, 0x5C):
            return "meta"
        if vk in (0x11, 0xA2, 0xA3):
            return "ctrl"
        if vk in (0x12, 0xA4, 0xA5):
            return "alt"
        if vk in (0x10, 0xA0, 0xA1):
            return "shift"
        return None

    def _hotkey_candidate(
        self, meta: bool, ctrl: bool, alt: bool, shift: bool
    ) -> str | None:
        """Кандидат из удерживаемых клавиш и модификаторов (None — невалидно)."""
        if meta or not self._hotkey_held or len(self._hotkey_held) > 2:
            return None
        vks: list[int] = []
        for vk, _key_id in self._hotkey_held:
            if vk is None:
                return None
            vks.append(vk)
        action_id = self._hotkey_capture_action
        allow_digits = (
            action_allows_digits(action_id) if action_id is not None else False
        )
        return combo_from_vk(
            vks,
            ctrl=ctrl,
            alt=alt,
            shift=shift,
            meta=meta,
            allow_digits=allow_digits,
        )

    def _update_capture_button_text(self) -> None:
        """Обновляет текст только активной кнопки захвата (prompt/кандидат)."""
        action_id = self._hotkey_capture_action
        if action_id is None:
            return
        row = self._hotkey_rows.get(action_id)
        if row is not None:
            row["button"].setText(self._hotkey_capture_display_text(action_id))

    def _handle_hotkey_key_press(self, event: QKeyEvent) -> None:
        """KeyPress в режиме захвата: Esc/Enter/модификаторы/обычные клавиши."""
        if event.isAutoRepeat():
            return
        try:
            key = int(event.key())
        except (TypeError, ValueError):
            key = 0
        vk = self._hotkey_event_vk(event)
        token = vk_to_token(vk) if vk is not None else None
        if key == int(Qt.Key.Key_Escape) or token == "Esc":
            self._cancel_hotkey_capture()
            return
        if key in (int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)) or token == "Enter":
            self._confirm_hotkey_capture()
            return
        modifier_token = self._hotkey_modifier_token(vk)
        if modifier_token is not None:
            self._hotkey_modifiers_down.add(modifier_token)
            return

        key_id = vk if vk is not None else -key
        if key_id not in [held_id for _held_vk, held_id in self._hotkey_held]:
            self._hotkey_held.append((vk, key_id))

        modifiers = event.modifiers()
        meta = bool(modifiers & Qt.KeyboardModifier.MetaModifier) or (
            "meta" in self._hotkey_modifiers_down
        )
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier) or (
            "ctrl" in self._hotkey_modifiers_down
        )
        alt = bool(modifiers & Qt.KeyboardModifier.AltModifier) or (
            "alt" in self._hotkey_modifiers_down
        )
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier) or (
            "shift" in self._hotkey_modifiers_down
        )
        candidate = self._hotkey_candidate(meta, ctrl, alt, shift)
        self._hotkey_pending_combo = candidate
        self._update_capture_button_text()

    def _handle_hotkey_key_release(self, event: QKeyEvent) -> None:
        """KeyRelease в режиме захвата: снять удержание, pending не сбрасываем."""
        if event.isAutoRepeat():
            return
        try:
            key = int(event.key())
        except (TypeError, ValueError):
            key = 0
        vk = self._hotkey_event_vk(event)
        modifier_token = self._hotkey_modifier_token(vk)
        if modifier_token is not None:
            self._hotkey_modifiers_down.discard(modifier_token)
            return
        key_id = vk if vk is not None else -key
        self._hotkey_held = [
            (held_vk, held_id)
            for held_vk, held_id in self._hotkey_held
            if held_id != key_id
        ]

    def _install_hotkey_capture_filter(self) -> None:
        """Ставит app-level фильтр на время захвата (не дублируя фильтр клика вне)."""
        app = QApplication.instance()
        if app is not None and not self._hotkey_capture_filter_installed:
            if not self._outside_click_filter:
                app.installEventFilter(self)
            self._hotkey_capture_filter_installed = True

    def _remove_hotkey_capture_filter(self) -> None:
        """Снимает app-level фильтр захвата (если его не держит фильтр клика вне)."""
        app = QApplication.instance()
        if app is not None and self._hotkey_capture_filter_installed:
            if not self._outside_click_filter:
                app.removeEventFilter(self)
            self._hotkey_capture_filter_installed = False

    def _section_title(self, text: str) -> QLabel:
        """Заголовок секции: один objectName на все три заголовка."""
        title = QLabel(text)
        title.setObjectName("settingsSectionTitle")
        return title

    def _build_language_section(self) -> QWidget:
        """Секция 0 (самая первая): выбор языка интерфейса и папка языков."""
        section = QWidget()
        section.setObjectName("settingsLanguageSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._language_section_title = self._section_title(
            tr("settings.language.section_title")
        )
        layout.addWidget(self._language_section_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        self._language_combo = LanguageComboBox()
        self._language_combo.setObjectName("settingsLanguageComboBox")
        self._language_combo.setEditable(False)
        self._language_combo.setFixedSize(LANGUAGE_COMBO_WIDTH, FIELD_HEIGHT)
        self._language_combo.setToolTip(tr("settings.language.combo_tooltip"))
        # перед показом списка папка языков пересканируется заново
        self._language_combo.popupOpening.connect(self._refresh_language_combo)
        # activated — только осознанный выбор пользователя; программное заполнение
        # (и blockSignals при refresh) язык не переключает
        self._language_combo.activated.connect(self._on_language_selected)
        row.addWidget(self._language_combo)

        self._language_open_button = QPushButton(
            tr("settings.language.open_folder")
        )
        self._language_open_button.setObjectName("openLanguagesFolderButton")
        self._language_open_button.setFixedHeight(FIELD_HEIGHT)
        self._language_open_button.setToolTip(
            tr("settings.language.open_folder_tooltip")
        )
        self._language_open_button.clicked.connect(
            lambda checked=False: self._reveal_folder(LANGUAGES_DIR)
        )
        row.addWidget(self._language_open_button)
        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _build_icons_section(self) -> QWidget:
        """Секция смены пака иконок: список папок Icons и открытие папки Icons."""
        section = QWidget()
        section.setObjectName("settingsIconsSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._icons_section_title = self._section_title(
            tr("settings.icons.section_title")
        )
        layout.addWidget(self._icons_section_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        self._icon_combo = IconPackComboBox()
        self._icon_combo.setObjectName("settingsIconsComboBox")
        self._icon_combo.setEditable(False)
        self._icon_combo.setFixedSize(LANGUAGE_COMBO_WIDTH, FIELD_HEIGHT)
        self._icon_combo.setToolTip(tr("settings.icons.combo_tooltip"))
        # перед показом списка папка Icons пересканируется заново
        self._icon_combo.popupOpening.connect(self._refresh_icon_combo)
        # activated — только осознанный выбор пользователя; программное заполнение
        # (и blockSignals при refresh) пак иконок не меняет
        self._icon_combo.activated.connect(self._on_icon_selected)
        row.addWidget(self._icon_combo)

        self._icons_open_button = QPushButton(tr("settings.icons.open_folder"))
        self._icons_open_button.setObjectName("openIconsFolderButton")
        self._icons_open_button.setFixedHeight(FIELD_HEIGHT)
        self._icons_open_button.setToolTip(
            tr("settings.icons.open_folder_tooltip")
        )
        self._icons_open_button.clicked.connect(
            lambda checked=False: self._reveal_folder(ICONS_DIR)
        )
        row.addWidget(self._icons_open_button)
        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _refresh_language_combo(self) -> None:
        """Перезаполняет список языков из свежего скана Languages/*.txt.

        Сигналы комбобокса глушатся: обновление списка не должно восприниматься
        как выбор пользователя. Текущий язык приложения не меняется; если его файла
        в списке нет — выбор сбрасывается на сохранённый ранее пункт или на -1.
        """
        current_key = current_language()
        previous_key = self._language_combo.currentData()
        blocked = self._language_combo.blockSignals(True)
        try:
            self._language_combo.clear()
            for info in available_languages():
                self._language_combo.addItem(info.display_name, info.key)
            index = -1
            if current_key is not None:
                index = self._language_combo.findData(current_key)
            if index < 0 and isinstance(previous_key, str) and previous_key:
                index = self._language_combo.findData(previous_key)
            self._language_combo.setCurrentIndex(index)
        finally:
            self._language_combo.blockSignals(blocked)

    def _on_language_selected(self, index: int) -> None:
        """Пользователь выбрал язык: сохранить в settings.json и переключить UI."""
        if index < 0:
            return
        key = self._language_combo.itemData(index)
        if not isinstance(key, str) or not key:
            self._refresh_language_combo()
            return
        self._settings.set_language(key)
        if not set_language(key):
            # файл исчез между сканом и выбором — просто перечитываем список
            self._refresh_language_combo()
            return
        self._refresh_language_combo()

    def _refresh_icon_combo(self) -> None:
        """Перезаполняет список паков иконок из свежего скана папок Icons.

        Сигналы комбобокса глушатся: обновление списка не должно восприниматься
        как выбор пользователя. Сохранённый пак выбирается, если его папка есть;
        иначе сохраняется прежний выбор, затем — StandartIcons, затем -1.
        """
        current = normalize_icon_pack(self._settings.icon_pack) or DEFAULT_ICON_PACK
        previous = self._icon_combo.currentData()
        blocked = self._icon_combo.blockSignals(True)
        try:
            self._icon_combo.clear()
            for name in available_icon_packs():
                self._icon_combo.addItem(name, name)
            index = self._icon_combo.findData(current)
            if index < 0 and isinstance(previous, str) and previous:
                index = self._icon_combo.findData(previous)
            if index < 0:
                index = self._icon_combo.findData(DEFAULT_ICON_PACK)
            self._icon_combo.setCurrentIndex(index)
        finally:
            self._icon_combo.blockSignals(blocked)

    def _on_icon_selected(self, index: int) -> None:
        """Пользователь выбрал пак иконок: сохранить в settings.json и сообщить панели."""
        if index < 0:
            return
        key = self._icon_combo.itemData(index)
        if not isinstance(key, str) or not key:
            self._refresh_icon_combo()
            return
        self._settings.set_icon_pack(key)
        self._refresh_icon_combo()
        self.iconPackChanged.emit(self._settings.icon_pack)

    def _on_language_changed(self, *_args) -> None:
        """Глобальный язык изменён: перерисовать тексты окна без перезапуска."""
        self.retranslate()

    def retranslate(self) -> None:
        """Расставляет все статические тексты/подсказки окна на текущем языке.

        Ничего не пишет в settings.json, не меняет выбранные значения/тему/скролл
        и не эмитит собственные сигналы окна.
        """
        self._header.retranslate()
        self._tabs.setTabText(0, tr("settings.tabs.info"))
        self._tabs.setTabText(1, tr("settings.tabs.visual"))
        self._tabs.setTabText(2, tr("settings.tabs.parameters"))
        self._tabs.setTabText(3, tr("settings.tabs.hotkeys"))
        if getattr(self, "_reset_all_hotkeys_button", None) is not None:
            self._reset_all_hotkeys_button.setText(
                tr("settings.hotkeys.reset_all")
            )
            self._update_reset_all_hotkeys_button()

        self._language_section_title.setText(tr("settings.language.section_title"))
        self._language_combo.setToolTip(tr("settings.language.combo_tooltip"))
        self._language_open_button.setText(tr("settings.language.open_folder"))
        self._language_open_button.setToolTip(
            tr("settings.language.open_folder_tooltip")
        )

        self._icons_section_title.setText(tr("settings.icons.section_title"))
        self._icon_combo.setToolTip(tr("settings.icons.combo_tooltip"))
        self._icons_open_button.setText(tr("settings.icons.open_folder"))
        self._icons_open_button.setToolTip(
            tr("settings.icons.open_folder_tooltip")
        )

        self._speeds_section_title.setText(tr("settings.speeds.section_title"))
        self._speed_labels["scrollSpeed1Label"].setText(
            tr("settings.speeds.scroll_speed")
        )
        self._speed_labels["scrollSpeed2Label"].setText(
            tr("settings.speeds.edge_scroll_speed")
        )
        speed_tooltip = tr("settings.speeds.field_tooltip")
        self.speed1_input.setToolTip(speed_tooltip)
        self.speed2_input.setToolTip(speed_tooltip)
        self._save_button.setText(tr("settings.speeds.save"))

        self._wheel_list_speed_title.setText(
            tr("settings.wheel_list_speed.section_title")
        )
        self._speed_labels["wheelListSpeedLabel"].setText(
            tr("settings.wheel_list_speed.label")
        )
        self.wheel_list_speed_input.setToolTip(
            tr("settings.wheel_list_speed.tooltip")
        )
        self._wheel_list_speed_save_button.setText(tr("settings.speeds.save"))

        self._wheel_tag_row_speed_title.setText(
            tr("settings.wheel_tag_row_speed.section_title")
        )
        self._speed_labels["wheelTagRowSpeedLabel"].setText(
            tr("settings.wheel_tag_row_speed.label")
        )
        self.wheel_tag_row_speed_input.setToolTip(
            tr("settings.wheel_tag_row_speed.tooltip")
        )
        self._wheel_tag_row_speed_save_button.setText(tr("settings.speeds.save"))

        self._tag_key_switch_title.setText(
            tr("settings.tag_key_switch.section_title")
        )
        self._speed_labels["tagKeySwitchIntervalLabel"].setText(
            tr("settings.tag_key_switch.label")
        )
        self.tag_key_switch_interval_input.setToolTip(
            tr("settings.tag_key_switch.tooltip")
        )
        self._tag_key_switch_save_button.setText(tr("settings.speeds.save"))

        self._track_key_switch_title.setText(
            tr("settings.track_key_switch.section_title")
        )
        self._speed_labels["trackKeySwitchIntervalLabel"].setText(
            tr("settings.track_key_switch.label")
        )
        self.track_key_switch_interval_input.setToolTip(
            tr("settings.track_key_switch.tooltip")
        )
        self._track_key_switch_save_button.setText(tr("settings.speeds.save"))

        self._orders_section_title.setText(tr("settings.orders.section_title"))
        self._export_order_button.setText(tr("settings.orders.export"))
        self._import_order_button.setText(tr("settings.orders.import"))
        self._open_orders_folder_button.setText(tr("settings.orders.open_folder"))
        self._open_orders_folder_button.setToolTip(
            tr("settings.orders.open_folder_tooltip")
        )

        self._themes_section_title.setText(tr("settings.themes.section_title"))
        self._theme_name_input.setPlaceholderText(
            tr("settings.themes.name_placeholder")
        )
        self._export_theme_button.setText(tr("settings.themes.export"))
        self._open_themes_folder_button.setText(
            tr("settings.themes.open_folder")
        )
        self._open_themes_folder_button.setToolTip(
            tr("settings.themes.open_folder_tooltip")
        )
        self._import_theme_button.setText(tr("settings.themes.import"))
        self._import_theme_button.setToolTip(tr("settings.themes.import_tooltip"))
        if self._hover_header_label is not None:
            self._hover_header_label.setText(tr("settings.themes.hover_header"))
        for variable, label_key in ELEMENT_ROWS:
            label = self._element_labels.get(variable)
            if label is not None:
                label.setText(tr(label_key))
        for selector in self._hover_selectors.values():
            selector.retranslate()

        self.tag_groups_scrollbar_checkbox.setText(
            tr("settings.tag_groups.show_on_scrollbar")
        )
        self.tag_groups_scrollbar_checkbox.setToolTip(
            tr("settings.tag_groups.show_tooltip")
        )
        self.tag_group_size_input.setToolTip(
            tr("settings.tag_groups.size_tooltip")
        )
        self.tag_group_size_save_button.setText(tr("settings.speeds.save"))

        self.mark_found_checkbox.setText(tr("settings.behavior.mark_found"))
        self.mark_found_checkbox.setToolTip(
            tr("settings.behavior.mark_found_tooltip")
        )
        self.reset_width_checkbox.setText(tr("settings.behavior.reset_width"))
        self.reset_width_checkbox.setToolTip(
            tr("settings.behavior.reset_width_tooltip")
        )
        self.auto_scroll_checkbox.setText(tr("settings.behavior.auto_scroll"))
        self.auto_scroll_checkbox.setToolTip(
            tr("settings.behavior.auto_scroll_tooltip")
        )
        self.keep_pin_between_modes_checkbox.setText(
            tr("settings.behavior.keep_pin")
        )
        self.keep_pin_between_modes_checkbox.setToolTip(
            tr("settings.behavior.keep_pin_tooltip")
        )

        # шаг 117: заголовки категорий, названия действий, подсказки и prompt захвата
        for category, title in self._hotkey_category_titles.items():
            title.setText(tr(CATEGORY_TITLE_KEYS[category]))
        if self._hotkey_footer_note is not None:
            self._hotkey_footer_note.setText(
                tr("settings.hotkeys.footer_priority_note")
            )
        if self._hotkey_popups_note is not None:
            self._hotkey_popups_note.setText(
                tr("settings.hotkeys.popups.fixed_note")
            )
        self._refresh_hotkey_rows()

        # «Удалить шаблон» создаётся в _rebuild_theme_cards: если карточки уже
        # загружены, пересобираем их (скролл сохраняет сама пересборка)
        if self._loaded_themes:
            self._rebuild_theme_cards()

    def _build_speeds_section(self) -> QWidget:
        """Секция 1: две скорости drag-автопрокрутки + «Сохранить»."""
        section = QWidget()
        section.setObjectName("settingsSpeedsSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        # заголовок секции — дословно: речь о прокрутке при перетаскивании треков
        self._speeds_section_title = self._section_title(
            tr("settings.speeds.section_title")
        )
        layout.addWidget(self._speeds_section_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        validator_1 = QIntValidator(MIN_SCROLL_SPEED, MAX_SCROLL_SPEED, self)
        self.speed1_input = self._build_speed_field(
            "scrollSpeed1Label",
            tr("settings.speeds.scroll_speed"),
            "scrollSpeed1Input",
            DEFAULT_SCROLL_SPEED_1,
            validator_1,
            row,
        )
        validator_2 = QIntValidator(MIN_SCROLL_SPEED, MAX_SCROLL_SPEED, self)
        self.speed2_input = self._build_speed_field(
            "scrollSpeed2Label",
            tr("settings.speeds.edge_scroll_speed"),
            "scrollSpeed2Input",
            DEFAULT_SCROLL_SPEED_2,
            validator_2,
            row,
        )

        self._save_button = QPushButton(tr("settings.speeds.save"))
        self._save_button.setObjectName("scrollSettingsSaveButton")
        self._save_button.setFixedHeight(FIELD_HEIGHT)
        self._save_button.clicked.connect(lambda checked=False: self._on_save_speeds())
        # кнопка сразу за полями (растяжки перед ней нет), по линии полей — AlignBottom
        row.addWidget(self._save_button, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)  # остаток ширины уходит вправо, элементы не растягиваются
        layout.addLayout(row)
        return section

    def _build_wheel_list_speed_section(self) -> QWidget:
        """Секция 1b (шаг 106): скорость прокрутки списка колёсиком мыши + «Сохранить»."""
        section = QWidget()
        section.setObjectName("settingsWheelListSpeedSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._wheel_list_speed_title = self._section_title(
            tr("settings.wheel_list_speed.section_title")
        )
        layout.addWidget(self._wheel_list_speed_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        validator = QIntValidator(MIN_SCROLL_SPEED, MAX_SCROLL_SPEED, self)
        self.wheel_list_speed_input = self._build_speed_field(
            "wheelListSpeedLabel",
            tr("settings.wheel_list_speed.label"),
            "wheelListSpeedInput",
            DEFAULT_TRACK_LIST_WHEEL_SPEED,
            validator,
            row,
            tooltip_key="settings.wheel_list_speed.tooltip",
        )

        self._wheel_list_speed_save_button = QPushButton(tr("settings.speeds.save"))
        self._wheel_list_speed_save_button.setObjectName("wheelListSpeedSaveButton")
        self._wheel_list_speed_save_button.setFixedHeight(FIELD_HEIGHT)
        self._wheel_list_speed_save_button.clicked.connect(
            lambda checked=False: self._on_save_track_list_wheel_speed()
        )
        row.addWidget(
            self._wheel_list_speed_save_button, 0, Qt.AlignmentFlag.AlignBottom
        )
        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _build_wheel_tag_row_speed_section(self) -> QWidget:
        """Секция 1c (шаг 107): скорость прокрутки ряда тегов колёсиком мыши."""
        section = QWidget()
        section.setObjectName("settingsWheelTagRowSpeedSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._wheel_tag_row_speed_title = self._section_title(
            tr("settings.wheel_tag_row_speed.section_title")
        )
        layout.addWidget(self._wheel_tag_row_speed_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        validator = QIntValidator(MIN_SCROLL_SPEED, MAX_SCROLL_SPEED, self)
        self.wheel_tag_row_speed_input = self._build_speed_field(
            "wheelTagRowSpeedLabel",
            tr("settings.wheel_tag_row_speed.label"),
            "wheelTagRowSpeedInput",
            DEFAULT_TAG_ROW_WHEEL_SPEED,
            validator,
            row,
            tooltip_key="settings.wheel_tag_row_speed.tooltip",
        )

        self._wheel_tag_row_speed_save_button = QPushButton(
            tr("settings.speeds.save")
        )
        self._wheel_tag_row_speed_save_button.setObjectName(
            "wheelTagRowSpeedSaveButton"
        )
        self._wheel_tag_row_speed_save_button.setFixedHeight(FIELD_HEIGHT)
        self._wheel_tag_row_speed_save_button.clicked.connect(
            lambda checked=False: self._on_save_tag_row_wheel_speed()
        )
        row.addWidget(
            self._wheel_tag_row_speed_save_button, 0, Qt.AlignmentFlag.AlignBottom
        )
        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _build_speed_field(
        self,
        label_name: str,
        label_text: str,
        input_name: str,
        default_value: int,
        validator: QIntValidator,
        row: QHBoxLayout,
        tooltip_key: str = "settings.speeds.field_tooltip",
    ) -> QLineEdit:
        """Одна группа «подпись + поле» в строке скоростей: зазор внутри группы меньше общего."""
        group = QVBoxLayout()
        group.setContentsMargins(0, 0, 0, 0)
        group.setSpacing(FIELD_LABEL_GAP)

        label = QLabel(label_text)
        label.setObjectName(label_name)
        self._speed_labels[label_name] = label
        group.addWidget(label)

        field = QLineEdit()
        field.setObjectName(input_name)
        field.setFixedSize(SPEED_FIELD_WIDTH, FIELD_HEIGHT)  # размер не зависит от окна
        field.setValidator(validator)
        field.setToolTip(tr(tooltip_key))
        # подсказка в пустом поле — значение по умолчанию из app/settings.py, а не литерал
        field.setPlaceholderText(str(default_value))
        group.addWidget(field)

        row.addLayout(group)
        return field

    def _build_tag_key_switch_interval_section(self) -> QWidget:
        """Секция: скорость переключения тегов по клавише (шагов в секунду)."""
        section = QWidget()
        section.setObjectName("tagKeySwitchIntervalSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._tag_key_switch_title = self._section_title(
            tr("settings.tag_key_switch.section_title")
        )
        layout.addWidget(self._tag_key_switch_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        validator = QIntValidator(
            KEY_SWITCH_SPEED_MIN, KEY_SWITCH_SPEED_MAX, self
        )
        self.tag_key_switch_interval_input = self._build_speed_field(
            "tagKeySwitchIntervalLabel",
            tr("settings.tag_key_switch.label"),
            "tagKeySwitchIntervalInput",
            DEFAULT_KEY_SWITCH_SPEED,
            validator,
            row,
            tooltip_key="settings.tag_key_switch.tooltip",
        )
        self.tag_key_switch_interval_input.installEventFilter(self)
        self.tag_key_switch_interval_input.returnPressed.connect(
            self._on_save_tag_key_switch_interval
        )

        self._tag_key_switch_save_button = QPushButton(tr("settings.speeds.save"))
        self._tag_key_switch_save_button.setObjectName("tagKeySwitchIntervalSaveButton")
        self._tag_key_switch_save_button.setFixedHeight(FIELD_HEIGHT)
        self._tag_key_switch_save_button.clicked.connect(
            lambda checked=False: self._on_save_tag_key_switch_interval()
        )
        row.addWidget(
            self._tag_key_switch_save_button, 0, Qt.AlignmentFlag.AlignBottom
        )
        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _build_track_key_switch_interval_section(self) -> QWidget:
        """Секция: скорость переключения треков по клавише (шагов в секунду)."""
        section = QWidget()
        section.setObjectName("trackKeySwitchIntervalSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._track_key_switch_title = self._section_title(
            tr("settings.track_key_switch.section_title")
        )
        layout.addWidget(self._track_key_switch_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        validator = QIntValidator(
            KEY_SWITCH_SPEED_MIN, KEY_SWITCH_SPEED_MAX, self
        )
        self.track_key_switch_interval_input = self._build_speed_field(
            "trackKeySwitchIntervalLabel",
            tr("settings.track_key_switch.label"),
            "trackKeySwitchIntervalInput",
            DEFAULT_KEY_SWITCH_SPEED,
            validator,
            row,
            tooltip_key="settings.track_key_switch.tooltip",
        )
        self.track_key_switch_interval_input.installEventFilter(self)
        self.track_key_switch_interval_input.returnPressed.connect(
            self._on_save_track_key_switch_interval
        )

        self._track_key_switch_save_button = QPushButton(tr("settings.speeds.save"))
        self._track_key_switch_save_button.setObjectName(
            "trackKeySwitchIntervalSaveButton"
        )
        self._track_key_switch_save_button.setFixedHeight(FIELD_HEIGHT)
        self._track_key_switch_save_button.clicked.connect(
            lambda checked=False: self._on_save_track_key_switch_interval()
        )
        row.addWidget(
            self._track_key_switch_save_button, 0, Qt.AlignmentFlag.AlignBottom
        )
        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _build_orders_section(self) -> QWidget:
        """Секция 2: экспорт/импорт шаблона сортировки (кнопки прижаты влево)."""
        section = QWidget()
        section.setObjectName("settingsOrdersSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)
        self._orders_section_title = self._section_title(
            tr("settings.orders.section_title")
        )
        layout.addWidget(self._orders_section_title)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        self._export_order_button = QPushButton(tr("settings.orders.export"))
        self._export_order_button.setObjectName("exportOrderButton")
        self._export_order_button.setFixedHeight(FIELD_HEIGHT)
        self._export_order_button.clicked.connect(
            lambda checked=False: self._on_export_order()
        )
        row.addWidget(self._export_order_button)

        self._import_order_button = QPushButton(tr("settings.orders.import"))
        self._import_order_button.setObjectName("importOrderButton")
        self._import_order_button.setFixedHeight(FIELD_HEIGHT)
        self._import_order_button.clicked.connect(
            lambda checked=False: self._on_import_order()
        )
        row.addWidget(self._import_order_button)

        self._open_orders_folder_button = QPushButton(
            tr("settings.orders.open_folder")
        )
        self._open_orders_folder_button.setObjectName("openOrdersFolderButton")
        self._open_orders_folder_button.setFixedHeight(FIELD_HEIGHT)
        self._open_orders_folder_button.setToolTip(
            tr("settings.orders.open_folder_tooltip")
        )
        self._open_orders_folder_button.clicked.connect(
            lambda checked=False: self._on_open_orders_folder()
        )
        row.addWidget(self._open_orders_folder_button)

        row.addStretch(1)
        layout.addLayout(row)
        return section

    def _build_themes_section(self) -> QVBoxLayout:
        """Секция 3: редактор цветов/режимов наведения, ниже — имя шаблона и ряд тем.

        Редактор фиксированной ширины и прижат влево: от размера окна он не зависит.
        """
        section = QVBoxLayout()
        section.setContentsMargins(0, 0, 0, 0)
        section.setSpacing(SECTION_SPACING)
        self._themes_section_title = self._section_title(
            tr("settings.themes.section_title")
        )
        section.addWidget(self._themes_section_title)

        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(SECTION_SPACING)
        columns.addWidget(self._build_theme_editor())
        columns.addStretch(1)  # редактор стоит слева, его ширина фиксирована
        section.addLayout(columns)

        # имя шаблона + экспорт текущих цветов под этим именем: поле фиксированной
        # ширины, кнопка сразу за ним
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(SECTION_SPACING)
        self._theme_name_input = QLineEdit()
        self._theme_name_input.setObjectName("themeNameInput")
        self._theme_name_input.setPlaceholderText(
            tr("settings.themes.name_placeholder")
        )
        self._theme_name_input.setFixedSize(THEME_NAME_INPUT_WIDTH, FIELD_HEIGHT)
        name_row.addWidget(self._theme_name_input)

        self._export_theme_button = QPushButton(tr("settings.themes.export"))
        self._export_theme_button.setObjectName("exportThemeButton")
        self._export_theme_button.setFixedHeight(FIELD_HEIGHT)
        self._export_theme_button.clicked.connect(
            lambda checked=False: self._on_export_theme_clicked()
        )
        name_row.addWidget(self._export_theme_button)

        self._open_themes_folder_button = QPushButton(
            tr("settings.themes.open_folder")
        )
        self._open_themes_folder_button.setObjectName("openThemesFolderButton")
        self._open_themes_folder_button.setFixedHeight(FIELD_HEIGHT)
        self._open_themes_folder_button.setToolTip(
            tr("settings.themes.open_folder_tooltip")
        )
        self._open_themes_folder_button.clicked.connect(
            lambda checked=False: self._on_open_themes_folder()
        )
        name_row.addWidget(self._open_themes_folder_button)
        name_row.addStretch(1)
        section.addLayout(name_row)

        # импорт шаблона из файла + горизонтальный ряд готовых шаблонов.
        # Ряд тем — единственный элемент, который меняется вместе с окном, и только
        # по ширине: высота у него фиксированная (THEMES_ROW_HEIGHT).
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        self._import_theme_button = QPushButton(tr("settings.themes.import"))
        self._import_theme_button.setObjectName("importThemeButton")
        self._import_theme_button.setFixedWidth(IMPORT_THEME_BUTTON_WIDTH)
        self._import_theme_button.setToolTip(tr("settings.themes.import_tooltip"))
        # кнопка вертикальная: растягивается на высоту ряда тем, текст по центру
        self._import_theme_button.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding
        )
        self._import_theme_button.clicked.connect(
            lambda checked=False: self._on_import_theme_clicked()
        )
        row.addWidget(self._import_theme_button)

        self._themes_scroll = ThemesRowScrollArea()
        # высота ФИКСИРОВАНА (меняется только ширина вместе с окном)
        self._themes_scroll.setFixedHeight(THEMES_ROW_HEIGHT)
        self._themes_layout = self._themes_scroll.themes_layout
        row.addWidget(self._themes_scroll, 1)

        section.addLayout(row)
        return section

    def _build_theme_editor(self) -> QWidget:
        """Единый редактор тем: подписи + свотчи + тумблеры в ОДНОЙ сетке.

        QGridLayout общий: подписи/свотчи занимают строки 0…5 в порядке ELEMENT_ROWS,
        заголовок «При наведении или нажатии» — строки 0–1 третьего столбца
        (rowSpan=2, AlignLeft | AlignBottom), а 4 тумблера — строки 2…5, то есть
        ровно напротив «Текст», «Кнопки», «Активные кнопки», «Прочее».
        Ширина редактора фиксирована: 128 + 12 + 30 + 12 + 150 = 332 px.
        """
        editor = QWidget()
        editor.setObjectName("themeEditor")
        editor.setFixedWidth(THEME_EDITOR_WIDTH)
        grid = QGridLayout(editor)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(SWATCH_LABEL_GAP)
        grid.setVerticalSpacing(SWATCH_ROW_SPACING)

        for row_index, (variable, label_key) in enumerate(ELEMENT_ROWS):
            label = QLabel(tr(label_key))
            label.setObjectName("themeElementLabel")
            label.setMinimumWidth(THEME_LABEL_COLUMN_WIDTH)
            self._element_labels[variable] = label
            grid.addWidget(
                label, row_index, 0,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )

            swatch = QPushButton("")
            swatch.setObjectName("themeColorSwatch")
            swatch.setFixedSize(SWATCH_SIZE, SWATCH_SIZE)
            swatch.setFlat(True)
            # лямбда с ловушкой var — иначе все свотчи сошлются на последнюю переменную
            swatch.clicked.connect(
                lambda checked=False, var=variable: self._on_swatch_clicked(var)
            )
            grid.addWidget(
                swatch, row_index, 1,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            self._swatches[variable] = swatch

        self._hover_header_label = QLabel(tr("settings.themes.hover_header"))
        self._hover_header_label.setObjectName("themeHoverHeader")
        self._hover_header_label.setFixedWidth(THEME_HINT_COLUMN_WIDTH)
        self._hover_header_label.setWordWrap(True)
        self._hover_header_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom
        )
        grid.addWidget(
            self._hover_header_label, 0, 2, 2, 1,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
        )

        # 4 тумблера строго в строках «Текст»/«Кнопки»/«Активные кнопки»/«Прочее»
        for row_index, (variable, _label_key) in enumerate(ELEMENT_ROWS):
            state_key = HOVER_STATE_KEYS.get(variable)
            if state_key is None:
                continue
            selector = HoverModeSelector()
            selector.set_mode(
                self._current_colors.get(state_key, DEFAULT_HOVER_STATE)
            )
            selector.modeChanged.connect(
                lambda mode, base=variable: self._on_hover_mode_changed(base, mode)
            )
            self._hover_selectors[variable] = selector
            grid.addWidget(
                selector, row_index, 2,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )

        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 0)
        grid.setColumnStretch(2, 0)
        return editor

    def _build_behavior_checkboxes(self) -> QWidget:
        """Последний блок страницы «Параметры» (шаг 72; 3-й переключатель — шаг 78, 4-й — шаг 85).

        Заголовка секции нет намеренно: это не группа настроек с названием, а четыре
        независимых переключателя. Отступы layout'а нулевые, зазор — SECTION_SPACING,
        поэтому блок не выбивается из общего ритма страницы (SECTION_GAP задаёт
        layout страницы). Все обработчики — только запись в store + перечитывание:
        store остаётся источником истины.
        """
        section = QWidget()
        section.setObjectName("settingsBehaviorSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_SPACING)

        self.mark_found_checkbox = QCheckBox(tr("settings.behavior.mark_found"))
        self.mark_found_checkbox.setObjectName("settingsMarkFoundCheckBox")
        self.mark_found_checkbox.setToolTip(
            tr("settings.behavior.mark_found_tooltip")
        )
        self.mark_found_checkbox.toggled.connect(self._on_mark_found_toggled)
        layout.addWidget(self.mark_found_checkbox)

        self.reset_width_checkbox = QCheckBox(tr("settings.behavior.reset_width"))
        self.reset_width_checkbox.setObjectName("settingsResetWidthCheckBox")
        self.reset_width_checkbox.setToolTip(
            tr("settings.behavior.reset_width_tooltip")
        )
        self.reset_width_checkbox.toggled.connect(self._on_reset_width_toggled)
        layout.addWidget(self.reset_width_checkbox)

        self.auto_scroll_checkbox = QCheckBox(tr("settings.behavior.auto_scroll"))
        self.auto_scroll_checkbox.setObjectName("settingsAutoScrollCheckBox")
        self.auto_scroll_checkbox.setToolTip(
            tr("settings.behavior.auto_scroll_tooltip")
        )
        self.auto_scroll_checkbox.toggled.connect(self._on_auto_scroll_toggled)
        layout.addWidget(self.auto_scroll_checkbox)

        # шаг 85: Pin общий для обычного окна и Миниплеера или свой у каждого режима
        self.keep_pin_between_modes_checkbox = QCheckBox(
            tr("settings.behavior.keep_pin")
        )
        self.keep_pin_between_modes_checkbox.setObjectName(
            "settingsKeepPinBetweenModesCheckBox"
        )
        self.keep_pin_between_modes_checkbox.setToolTip(
            tr("settings.behavior.keep_pin_tooltip")
        )
        self.keep_pin_between_modes_checkbox.toggled.connect(
            self._on_keep_pin_between_modes_toggled
        )
        layout.addWidget(self.keep_pin_between_modes_checkbox)
        return section

    def _build_tag_groups_section(self) -> QWidget:
        """Секция «Группы тегов на скроллбаре» (шаг 108): чекбокс, поле размера и «Сохранить».

        Строка без заголовка: слева чекбокс «Отображать группы тегов на скроллбаре»,
        справа поле размера группы и кнопка «Сохранить» (применяется по Enter или
        кнопке, не по editingFinished).
        """
        section = QWidget()
        section.setObjectName("settingsTagGroupsSection")
        row = QHBoxLayout(section)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SECTION_SPACING)

        self.tag_groups_scrollbar_checkbox = QCheckBox(
            tr("settings.tag_groups.show_on_scrollbar")
        )
        self.tag_groups_scrollbar_checkbox.setObjectName(
            "settingsTagGroupsScrollBarCheckBox"
        )
        self.tag_groups_scrollbar_checkbox.setToolTip(
            tr("settings.tag_groups.show_tooltip")
        )
        self.tag_groups_scrollbar_checkbox.toggled.connect(
            self._on_tag_groups_scrollbar_toggled
        )
        row.addWidget(self.tag_groups_scrollbar_checkbox)

        self.tag_group_size_input = QLineEdit()
        self.tag_group_size_input.setObjectName("settingsTagGroupSizeInput")
        self.tag_group_size_input.setFixedSize(64, FIELD_HEIGHT)
        self.tag_group_size_input.setPlaceholderText(str(DEFAULT_TAG_GROUP_SIZE))
        self.tag_group_size_input.setValidator(
            QIntValidator(MIN_TAG_GROUP_SIZE, MAX_TAG_GROUP_SIZE, self)
        )
        self.tag_group_size_input.setToolTip(
            tr("settings.tag_groups.size_tooltip")
        )
        # QLineEdit с валидатором не эмитит returnPressed для пустого/внедиапазонного
        # текста — фильтр окна досылает Enter в returnPressed для этих случаев
        self.tag_group_size_input.installEventFilter(self)
        self.tag_group_size_input.returnPressed.connect(
            self._on_tag_group_size_submitted
        )
        row.addWidget(self.tag_group_size_input)

        self.tag_group_size_save_button = QPushButton(tr("settings.speeds.save"))
        self.tag_group_size_save_button.setObjectName(
            "settingsTagGroupSizeSaveButton"
        )
        self.tag_group_size_save_button.setFixedHeight(FIELD_HEIGHT)
        self.tag_group_size_save_button.clicked.connect(
            lambda checked=False: self._on_tag_group_size_submitted()
        )
        row.addWidget(self.tag_group_size_save_button)
        row.addStretch(1)
        return section

    # --- Клавиатурная навигация (шаг 136) ---

    def _popup_candidates(self) -> list[QWidget]:
        """Интерактивные виджеты только ТЕКУЩЕЙ вкладки (без скрытых страниц)."""
        page = self._tabs.currentWidget()
        if page is None:
            return []
        result: list[QWidget] = []
        for widget in page.findChildren(QWidget):
            standard = isinstance(
                widget, (QAbstractButton, QComboBox, QLineEdit, QAbstractSpinBox)
            )
            custom = False
            if not standard:
                # шаг 140: кастомные кликабельные виджеты (ThemePreviewWidget)
                try:
                    flag = widget.property("popupNavigable")
                    custom = flag is True or flag == "true" or callable(
                        getattr(widget, "popup_activate", None)
                    )
                except RuntimeError:
                    custom = False
            if not standard and not custom:
                continue
            if isinstance(widget, QLineEdit):
                parent = widget.parentWidget()
                nested = False
                while parent is not None:
                    if isinstance(parent, (QAbstractSpinBox, QComboBox)):
                        nested = True
                        break
                    parent = parent.parentWidget()
                if nested:
                    continue
            result.append(widget)
        return result

    def _on_settings_tab_changed(self, _index: int) -> None:
        """Смена вкладки (мышью или клавишей) сбрасывает выбор навигатора."""
        navigator = getattr(self, "_popup_navigator", None)
        if navigator is not None:
            navigator.clear_selection()

    def _activate_popup_tab(self, index: int) -> None:
        """Переход на вкладку по действию popup_tab_* (сброс выбора)."""
        if 0 <= index < self._tabs.count():
            self._tabs.setCurrentIndex(index)
            self._popup_navigator.clear_selection()

    def _reload_popup_bindings(self) -> None:
        """Перечитывает popup-привязки из hotkeys.txt после правки/сброса."""
        navigator = getattr(self, "_popup_navigator", None)
        if navigator is not None:
            navigator.reload_bindings()

    # --- Публичный API ---

    def open_window(self) -> None:
        """Показывает окно с актуальными данными поверх центра главного окна.

        Перечитывает цвета и шаблоны с диска, перезаполняет скорости и пересобирает
        карточки тем: окно живёт дольше одного показа, а темы/настройки могли
        измениться (импорт, правка theme.json вручную).
        """
        # Открытие отменяет отложенное закрытие: клик по кнопке «Settings» в шапке
        # главного окна сам является «кликом вне окна» — без этого окно закрылось бы
        # сразу после повторного открытия.
        self._outside_close_pending = False
        self._outside_close_timer.stop()
        # шаг 136: актуальные popup-привязки из hotkeys.txt на каждый показ
        self._reload_popup_bindings()
        self._current_colors = normalize_theme(load_colors())
        self._refresh_swatches()
        self._fill_hover_modes()
        self._load_themes_from_disk()
        self._ensure_standart_loaded()
        self._rebuild_theme_cards()
        self._fill_speed_fields()
        self._fill_track_list_wheel_speed_field()
        self._fill_tag_row_wheel_speed_field()
        self._fill_tag_key_switch_interval_field()
        self._fill_track_key_switch_interval_field()
        # чекбоксы поведения — из store при каждом открытии (значения могли измениться
        # не здесь): внутри _fill_behavior_checkboxes стоит blockSignals, иначе
        # setChecked написал бы файл настроек прямо при открытии окна
        self._fill_behavior_checkboxes()
        self._fill_tag_groups_controls()
        # языковые файлы могли добавиться/удалиться, пока окно было закрыто
        self._refresh_language_combo()
        # папки паков иконок могли добавиться/удалиться, пока окно было закрыто
        self._refresh_icon_combo()
        self._tabs.setCurrentIndex(1)  # всегда открываемся на вкладке «Визуал»

        parent = self.parentWidget()
        if parent is not None:
            # anchor — центр главного окна: по нему clamp выберет ЕГО монитор
            center = parent.mapToGlobal(parent.rect().center())
            clamp_popup_position(
                self,
                center.x() - self.width() // 2,
                center.y() - self.height() // 2,
                anchor=center,
            )
        else:
            # родителя нет (окно-сирота): центр рабочей области основного экрана
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                center = screen.availableGeometry().center()
                clamp_popup_position(
                    self,
                    center.x() - self.width() // 2,
                    center.y() - self.height() // 2,
                )
        self.show()
        self.raise_()
        self.activateWindow()

    # --- Темы: режимы наведения (шаг 81) ---

    def _fill_hover_modes(self) -> None:
        """Ставит 4 тумблера по self._current_colors, ничего не сохраняя в файл.

        Вызывается при каждом открытии окна и после выбора карточки шаблона:
        у каждого шаблона свои 4 значения, тумблеры обязаны им соответствовать.
        """
        for base, selector in self._hover_selectors.items():
            state_key = HOVER_STATE_KEYS.get(base)
            if state_key is None:
                continue
            selector.set_mode(
                self._current_colors.get(state_key, DEFAULT_HOVER_STATE)
            )

    def _on_hover_mode_changed(self, base: str, mode: str) -> None:
        """Пользователь переключил тумблер: запись в состояние темы + дебаунс.

        Отдельного сигнала наружу нет: apply_theme эмитит themeChanged, иконки
        разделов обновляются сами.
        """
        state_key = HOVER_STATE_KEYS.get(base)
        if state_key is None:
            return
        normalized = mode if mode in HOVER_STATE_VALUES else DEFAULT_HOVER_STATE
        if self._current_colors.get(state_key) == normalized:
            return
        self._current_colors[state_key] = normalized
        self._preview_timer.start()
        self._save_timer.start()

    # --- Скорости прокрутки ---

    def _fill_speed_fields(self) -> None:
        """Поля скоростей = текущие значения store (единственный источник истины)."""
        self.speed1_input.setText(str(self._settings.speed_1))
        self.speed2_input.setText(str(self._settings.speed_2))

    def _on_save_speeds(self) -> None:
        """Сохраняет обе скорости и отдаёт их наружу; невалидный ввод — откат полей.

        Пустое/непарсящееся поле: ничего не сохраняем, поля возвращаются к текущим
        значениям store, окно остаётся открытым, сигнал не эмитится.
        """
        try:
            speed_1 = int(self.speed1_input.text().strip())
            speed_2 = int(self.speed2_input.text().strip())
        except (TypeError, ValueError):
            self._fill_speed_fields()
            return
        # страховка даже при валидаторе: кламп в тот же диапазон, что и в store
        speed_1 = max(MIN_SCROLL_SPEED, min(speed_1, MAX_SCROLL_SPEED))
        speed_2 = max(MIN_SCROLL_SPEED, min(speed_2, MAX_SCROLL_SPEED))
        self._settings.set_speeds(speed_1, speed_2)
        # store — источник истины после клампа: перечитываем и показываем как есть
        self._fill_speed_fields()
        self.scrollSpeedsApplied.emit(self._settings.speed_1, self._settings.speed_2)

    def _fill_track_list_wheel_speed_field(self) -> None:
        """Поле скорости колеса = текущее значение store (источник истины, шаг 106)."""
        self.wheel_list_speed_input.setText(
            str(self._settings.track_list_wheel_speed)
        )

    def _on_save_track_list_wheel_speed(self) -> None:
        """Сохраняет скорость колеса списка и отдаёт её наружу (шаг 106).

        Пустое/непарсящееся поле: ничего не сохраняем, поле возвращается к значению
        store, сигнал не эмитится. Иначе кламп в [MIN; MAX], запись в store,
        перечитывание поля из store и trackListWheelSpeedApplied(значение из store).
        """
        try:
            speed = int(self.wheel_list_speed_input.text().strip())
        except (TypeError, ValueError):
            self._fill_track_list_wheel_speed_field()
            return
        speed = max(MIN_SCROLL_SPEED, min(speed, MAX_SCROLL_SPEED))
        self._settings.set_track_list_wheel_speed(speed)
        # store — источник истины после клампа: перечитываем и показываем как есть
        self._fill_track_list_wheel_speed_field()
        self.trackListWheelSpeedApplied.emit(
            self._settings.track_list_wheel_speed
        )

    def _fill_tag_row_wheel_speed_field(self) -> None:
        """Поле скорости колеса ряда тегов = значение store (шаг 107)."""
        self.wheel_tag_row_speed_input.setText(
            str(self._settings.tag_row_wheel_speed)
        )

    def _on_save_tag_row_wheel_speed(self) -> None:
        """Сохраняет скорость колеса ряда тегов и отдаёт её наружу (шаг 107).

        Пустое/непарсящееся поле: ничего не сохраняем, поле возвращается к значению
        store, сигнал не эмитится. Иначе кламп в [MIN; MAX], запись в store,
        перечитывание поля из store и tagRowWheelSpeedApplied(значение из store).
        """
        try:
            speed = int(self.wheel_tag_row_speed_input.text().strip())
        except (TypeError, ValueError):
            self._fill_tag_row_wheel_speed_field()
            return
        speed = max(MIN_SCROLL_SPEED, min(speed, MAX_SCROLL_SPEED))
        self._settings.set_tag_row_wheel_speed(speed)
        # store — источник истины после клампа: перечитываем и показываем как есть
        self._fill_tag_row_wheel_speed_field()
        self.tagRowWheelSpeedApplied.emit(
            self._settings.tag_row_wheel_speed
        )

    def _fill_tag_key_switch_interval_field(self) -> None:
        """Поле скорости переключения тегов (шагов/с) = значение store."""
        interval = max(1, self._settings.tag_key_switch_interval)
        speed = max(
            KEY_SWITCH_SPEED_MIN,
            min(KEY_SWITCH_SPEED_MAX, round(1000 / interval)),
        )
        self.tag_key_switch_interval_input.setText(str(speed))

    def _on_save_tag_key_switch_interval(self) -> None:
        """Сохраняет скорость переключения тегов по клавише и отдаёт её наружу.

        Пустое/непарсящееся поле: ничего не сохраняем, поле возвращается к значению
        store, сигнал не эмитится. Иначе int шагов/с, кламп 1..100, перевод в
        интервал мс = max(10, min(1000, round(1000 / speed))), запись в store,
        перечитывание поля из store (снова шаги/с) и
        tagKeySwitchIntervalApplied(значение из store, мс).
        """
        try:
            speed = int(self.tag_key_switch_interval_input.text().strip())
        except (TypeError, ValueError):
            self._fill_tag_key_switch_interval_field()
            return
        speed = max(KEY_SWITCH_SPEED_MIN, min(speed, KEY_SWITCH_SPEED_MAX))
        interval_ms = max(
            MIN_KEY_SWITCH_INTERVAL_MS,
            min(round(1000 / speed), MAX_KEY_SWITCH_INTERVAL_MS),
        )
        self._settings.set_tag_key_switch_interval(interval_ms)
        self._fill_tag_key_switch_interval_field()
        self.tagKeySwitchIntervalApplied.emit(
            self._settings.tag_key_switch_interval
        )

    def _fill_track_key_switch_interval_field(self) -> None:
        """Поле скорости переключения треков (шагов/с) = значение store."""
        interval = max(1, self._settings.track_key_switch_interval)
        speed = max(
            KEY_SWITCH_SPEED_MIN,
            min(KEY_SWITCH_SPEED_MAX, round(1000 / interval)),
        )
        self.track_key_switch_interval_input.setText(str(speed))

    def _on_save_track_key_switch_interval(self) -> None:
        """Сохраняет скорость переключения треков по клавише и отдаёт её наружу.

        Пустое/непарсящееся поле: ничего не сохраняем, поле возвращается к значению
        store, сигнал не эмитится. Иначе int шагов/с, кламп 1..100, перевод в
        интервал мс = max(10, min(1000, round(1000 / speed))), запись в store,
        перечитывание поля из store (снова шаги/с) и
        trackKeySwitchIntervalApplied(значение из store, мс).
        """
        try:
            speed = int(self.track_key_switch_interval_input.text().strip())
        except (TypeError, ValueError):
            self._fill_track_key_switch_interval_field()
            return
        speed = max(KEY_SWITCH_SPEED_MIN, min(speed, KEY_SWITCH_SPEED_MAX))
        interval_ms = max(
            MIN_KEY_SWITCH_INTERVAL_MS,
            min(round(1000 / speed), MAX_KEY_SWITCH_INTERVAL_MS),
        )
        self._settings.set_track_key_switch_interval(interval_ms)
        self._fill_track_key_switch_interval_field()
        self.trackKeySwitchIntervalApplied.emit(
            self._settings.track_key_switch_interval
        )

    # --- Группы тегов на скроллбаре (шаг 108) ---

    def _fill_tag_groups_controls(self) -> None:
        """Чекбокс и поле размера = текущие значения store; blockSignals без записи.

        Окно открывается повторно, значения могли измениться не здесь — store
        остаётся единственным источником истины. Сигналы чекбокса глушатся вокруг
        setChecked, иначе открытие окна писало бы settings.json.
        """
        blocked = self.tag_groups_scrollbar_checkbox.blockSignals(True)
        try:
            self.tag_groups_scrollbar_checkbox.setChecked(
                self._settings.show_tag_groups_on_scrollbar
            )
        finally:
            self.tag_groups_scrollbar_checkbox.blockSignals(blocked)
        self.tag_group_size_input.setText(str(self._settings.tag_group_size))

    def _on_tag_groups_scrollbar_toggled(self, checked: bool) -> None:
        """Чекбокс групп тегов переключён (шаг 108): запись в store и сигнал наверх.

        Поле размера не сбрасывается: несохранённый ввод остаётся до Enter/«Сохранить».
        Наружу отдаётся пара ЗНАЧЕНИЙ ИЗ STORE после записи.
        """
        self._settings.set_show_tag_groups_on_scrollbar(bool(checked))
        blocked = self.tag_groups_scrollbar_checkbox.blockSignals(True)
        try:
            self.tag_groups_scrollbar_checkbox.setChecked(
                self._settings.show_tag_groups_on_scrollbar
            )
        finally:
            self.tag_groups_scrollbar_checkbox.blockSignals(blocked)
        self.tagGroupsScrollbarChanged.emit(
            self._settings.show_tag_groups_on_scrollbar,
            self._settings.tag_group_size,
        )

    def _on_tag_group_size_submitted(self) -> None:
        """Enter в поле размера группы или кнопка «Сохранить» (шаг 108/112): сохранить, клампнуть, отдать пару.

        Пустое/нечисловое значение → DEFAULT_TAG_GROUP_SIZE (5). Валидное число
        клампится в [MIN_TAG_GROUP_SIZE; MAX_TAG_GROUP_SIZE]. После записи поле
        показывает значение ИЗ STORE; наружу эмитится (show, size) из store.
        """
        text = self.tag_group_size_input.text().strip()
        try:
            size = int(text)
        except (TypeError, ValueError):
            size = DEFAULT_TAG_GROUP_SIZE
        else:
            size = max(MIN_TAG_GROUP_SIZE, min(size, MAX_TAG_GROUP_SIZE))
        self._settings.set_tag_group_size(size)
        self.tag_group_size_input.setText(str(self._settings.tag_group_size))
        self.tagGroupsScrollbarChanged.emit(
            self._settings.show_tag_groups_on_scrollbar,
            self._settings.tag_group_size,
        )

    # --- Поведение: чекбоксы (шаг 72) ---

    def _fill_behavior_checkboxes(self) -> None:
        """Чекбоксы = текущие значения store; blockSignals — чтобы не писать файл.

        Окно открывается повторно, а настройки могли измениться не здесь: store —
        единственный источник истины, поэтому чекбоксы каждый раз перечитываются.
        Сигналы глушатся вокруг setChecked: иначе программная установка вызвала бы
        toggled → запись в settings.json прямо при открытии окна.
        """
        mark_blocked = self.mark_found_checkbox.blockSignals(True)
        reset_blocked = self.reset_width_checkbox.blockSignals(True)
        auto_blocked = self.auto_scroll_checkbox.blockSignals(True)
        keep_pin_blocked = self.keep_pin_between_modes_checkbox.blockSignals(True)
        try:
            self.mark_found_checkbox.setChecked(self._settings.mark_found_track)
            self.reset_width_checkbox.setChecked(self._settings.reset_track_list_width)
            self.auto_scroll_checkbox.setChecked(
                self._settings.auto_scroll_active_track
            )
            self.keep_pin_between_modes_checkbox.setChecked(
                self._settings.keep_pin_between_modes
            )
        finally:
            self.mark_found_checkbox.blockSignals(mark_blocked)
            self.reset_width_checkbox.blockSignals(reset_blocked)
            self.auto_scroll_checkbox.blockSignals(auto_blocked)
            self.keep_pin_between_modes_checkbox.blockSignals(keep_pin_blocked)

    def _on_mark_found_toggled(self, checked: bool) -> None:
        """«Отмечать найденный трек» переключено: запись в store и сигнал наверх.

        После set_mark_found_track чекбокс перечитывается из store (источник истины;
        значение могло не записаться при OSError — тогда в памяти оно всё равно
        применено). Наружу отдаётся ЗНАЧЕНИЕ ИЗ STORE, а не checked чекбокса.
        """
        self._settings.set_mark_found_track(bool(checked))
        self._fill_behavior_checkboxes()
        self.markFoundChanged.emit(self._settings.mark_found_track)

    def _on_auto_scroll_toggled(self, checked: bool) -> None:
        """«Автоскролл активного трека» переключён: запись в store и сигнал наверх.

        После set_auto_scroll_active_track чекбокс перечитывается из store (источник
        истины; значение могло не записаться при OSError — в памяти оно всё равно
        применено). Наружу отдаётся ЗНАЧЕНИЕ ИЗ STORE, а не checked чекбокса.
        """
        self._settings.set_auto_scroll_active_track(bool(checked))
        self._fill_behavior_checkboxes()
        self.autoScrollChanged.emit(self._settings.auto_scroll_active_track)

    def _on_reset_width_toggled(self, checked: bool) -> None:
        """«Сбрасывать ширину списка треков» переключено: запись в store.

        Сигнал наружу не нужен: настройка читается при старте (MainWindow), в текущей
        сессии сплиттер не двигается. Чекбокс перечитывается из store, как и у
        предыдущего переключателя.
        """
        self._settings.set_reset_track_list_width(bool(checked))
        self._fill_behavior_checkboxes()

    def _on_keep_pin_between_modes_toggled(self, checked: bool) -> None:
        """«Сохранять закрепление окна между режимами» переключено: запись в store.

        Сигнал наружу не нужен (образец _on_reset_width_toggled): настройка читается
        из store при переходах в/из Миниплеера и при кликах Pin. Чекбокс
        перечитывается из store, как и у остальных переключателей.
        """
        self._settings.set_keep_pin_between_modes(bool(checked))
        self._fill_behavior_checkboxes()

    # --- Файлы сортировки ---

    def _on_export_order(self) -> None:
        """Выгружает шаблон текущей сортировки в Orders/; окно не закрывается."""
        template = orders.snapshot_library(self._library, self._tags_store)
        try:
            orders.write_order_file(template, ORDERS_DIR)
        except OSError:
            QMessageBox.warning(
                self,
                tr("settings.orders.section_title"),
                tr("settings.orders.export_failed"),
            )
            return

    def _on_import_order(self) -> None:
        """Загружает шаблон сортировки; окно не закрывается — это не Qt.Popup.

        Родитель диалога — само окно настроек: обходной путь «скрыть попап → показать
        диалог → вернуть попап» не нужен, окно остаётся на месте.
        """
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("settings.orders.import_dialog_title"),
            str(ORDERS_DIR),
            tr("settings.orders.import_dialog_filter"),
        )
        if not path:
            return
        try:
            template = orders.read_order_file(Path(path))
            orders.apply_order(template, self._library, self._tags_store)
        except OrderFileError as e:
            QMessageBox.warning(
                self,
                tr("settings.orders.section_title"),
                tr("settings.orders.import_failed") + "\n" + str(e),
            )
            return
        except (ValueError, KeyError) as e:
            # reorder/apply_order теоретически может отказать по данным: необработанное
            # исключение в слоте PyQt6 уронило бы процесс — показываем то же предупреждение
            QMessageBox.warning(
                self,
                tr("settings.orders.section_title"),
                tr("settings.orders.import_failed") + "\n" + str(e),
            )
            return
        self.orderApplied.emit()

    def _on_open_orders_folder(self) -> None:
        """Открывает папку Orders в Проводнике (состояние окна не меняется)."""
        self._reveal_folder(ORDERS_DIR)

    def _on_open_themes_folder(self) -> None:
        """Открывает папку Themes в Проводнике (состояние окна не меняется)."""
        self._reveal_folder(BASE_DIR / "Themes")

    def _reveal_folder(self, folder: Path) -> None:
        """Открывает служебную папку в Проводнике; исключений наружу не бросает.

        Папку могли удалить в рантайме — создаём её заново (портативность), при OSError
        только предупреждаем. Состояние/поля окна настроек не меняются.
        """
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            logging.warning("Не удалось создать папку %s", folder)
            return
        if not open_folder(folder):
            logging.warning("Не удалось открыть папку в Проводнике: %s", folder)

    # --- Шаблоны тем: чтение с диска ---

    def _load_themes_from_disk(self) -> None:
        """Перечитывает BASE_DIR/Themes/*.json в self._loaded_themes.

        - очищает список;
        - читает каждый *.json (utf-8-sig — файлы с BOM не роняют json.loads);
        - пропускает файлы, не прошедшие _validate_theme_colors;
        - standart.json ставит первым (если он есть на диске).
        """
        self._loaded_themes = []
        themes_dir = BASE_DIR / "Themes"
        if not themes_dir.is_dir():
            return

        loaded: list[dict] = []
        for path in sorted(themes_dir.glob("*.json")):
            # Шаблоны, скрытые в текущей сессии: файл уже удалён (_on_remove_theme),
            # но если удалить не удалось — фильтр не даёт ему появиться до перезапуска.
            if path.name in self._removed_themes:
                continue
            try:
                colors = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                logging.warning("Не удалось прочитать тему %s", path)
                continue
            if not self._validate_theme_colors(colors):
                logging.warning("Невалидная тема %s", path)
                continue
            # карточка несёт 10 ключей: недостающие/битые режимы — «Затемнение»
            loaded.append({"name": path.name, "colors": normalize_theme(colors)})

        # standart.json всегда первым, остальные — в прежнем порядке
        standart = [t for t in loaded if t["name"] == STANDART_FILE_NAME]
        others = [t for t in loaded if t["name"] != STANDART_FILE_NAME]
        self._loaded_themes = standart + others

    def _ensure_standart_loaded(self) -> None:
        """Гарантирует, что standart.json — первый элемент списка тем."""
        if any(t["name"] == STANDART_FILE_NAME for t in self._loaded_themes):
            return
        try:
            colors = json.loads(DEFAULT_THEME.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self._loaded_themes.insert(
            0,
            {"name": STANDART_FILE_NAME, "colors": normalize_theme(colors)},
        )

    @staticmethod
    def _validate_theme_colors(colors) -> bool:
        """6 обязательных ключей, каждый — строка вида #RRGGBB."""
        if not isinstance(colors, dict):
            return False
        for key in REQUIRED_KEYS:
            if key not in colors:
                return False
            if not isinstance(colors[key], str):
                return False
            if not HEX_RE.match(colors[key]):
                return False
        return True

    # --- Шаблоны тем: ряд карточек ---

    def _clear_theme_cards(self) -> None:
        """Убирает карточки ряда: виджеты — deleteLater(), растяжка исчезает сама."""
        while self._themes_layout.count():
            item = self._themes_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Сразу скрываем снимаемую карточку: до отложенного deleteLater
                # она ещё существует и не должна оставаться видимым выбором
                # клавиатурного навигатора (шаг 140).
                widget.hide()
                widget.deleteLater()
        self._preview_widgets = []

    def _rebuild_theme_cards(self) -> None:
        """Пересобирает горизонтальный ряд карточек шаблонов с сохранением скролла."""
        # Значение скролла снимается ДО очистки: после неё диапазон уже нулевой.
        # Если пересборка идёт второй раз подряд, пока восстановление не выполнилось,
        # сохраняется первое (настоящее) значение, а не уже сброшенный ноль.
        if self._themes_scroll_pending is None:
            self._themes_scroll_pending = self._themes_scroll.horizontalScrollBar().value()
        self._themes_scroll_generation += 1
        generation = self._themes_scroll_generation

        self._clear_theme_cards()
        self._themes_layout.addStretch(1)  # карточки вставляются перед этой растяжкой

        # Рамка карточки = cS-buttons ТЕКУЩЕЙ темы (не шаблона).
        border = self._current_colors.get("cS-buttons", "#6EACDA")
        for theme in self._loaded_themes:
            card = QWidget()
            card.setObjectName("themeCard")
            # высота у всех карточек одна: у standart вместо кнопки удаления стоит растяжка
            card.setFixedHeight(THEME_ITEM_HEIGHT)
            # 148 = карточка THEME_CARD_SIZE + поля 2+2 и 4 px запаса под обводку
            card.setFixedWidth(THEME_CARD_SIZE + 8)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(2, 2, 2, 2)
            card_layout.setSpacing(2)

            preview = ThemePreviewWidget(theme["colors"], theme["name"], border)
            self._preview_widgets.append(preview)
            preview.clicked.connect(self._on_theme_clicked)
            card_layout.addWidget(preview)

            if theme["name"] != STANDART_FILE_NAME:
                delete_button = QPushButton(tr("settings.themes.delete"))
                delete_button.setObjectName("themeDeleteButton")
                delete_button.setFixedHeight(THEME_DELETE_BUTTON_HEIGHT)
                delete_button.clicked.connect(
                    lambda checked=False, name=theme["name"]: self._on_remove_theme(name)
                )
                card_layout.addWidget(delete_button)
            else:
                card_layout.addStretch(1)  # высота контейнеров одинакова

            self._themes_layout.insertWidget(self._themes_layout.count() - 1, card)

        # отложенно: сразу после пересборки range ещё не пересчитан
        QTimer.singleShot(0, lambda gen=generation: self._restore_themes_scroll(gen))

    def _restore_themes_scroll(self, generation: int) -> None:
        """Возвращает горизонтальный скролл ряда тем после пересборки.

        generation отсекает устаревший вызов: если за время до срабатывания прошла
        более свежая пересборка, восстанавливает именно она.
        """
        if generation != self._themes_scroll_generation:
            return
        if self._themes_scroll_pending is None:
            return
        scrollbar = self._themes_scroll.horizontalScrollBar()
        scrollbar.setValue(min(self._themes_scroll_pending, scrollbar.maximum()))
        self._themes_scroll_pending = None

    # --- Свотчи и выбор цвета ---

    def _refresh_swatches(self) -> None:
        """Перекрашивает свотчи: фон — цвет элемента, обводка — cS-buttons текущей темы."""
        border_color = self._current_colors.get("cS-buttons", "#6EACDA")
        for variable, swatch in self._swatches.items():
            color = self._current_colors.get(variable, "#FFFFFF")
            swatch.setStyleSheet(
                f"background-color: {color}; border: 1px solid {border_color};"
            )

    def _on_swatch_clicked(self, variable: str) -> None:
        """Клик по свотчу: палитра открывается прямо под ним."""
        sender = self.sender()
        if not isinstance(sender, QPushButton):
            return
        self._picker_target = variable
        current = self._current_colors.get(variable, "#FFFFFF")
        self._picker_popup.set_color(current)
        anchor = sender.mapToGlobal(QPoint(0, 0))
        clamp_popup_position(
            self._picker_popup,
            anchor.x(),
            anchor.y() + sender.height() + 4,
            anchor=anchor,
        )
        self._picker_popup.show()

    def _on_picker_color_selected(self, hex_color: str) -> None:
        if self._picker_target is None:
            return
        # Mouse jitter: ColorPickerPopup эмитит на каждый mousemove, даже если
        # пиксель под курсором не сменился и HEX тот же. Не дёргаем ни превью,
        # ни save, ни перерисовку свотча зря.
        if self._current_colors.get(self._picker_target) == hex_color:
            return
        self._current_colors[self._picker_target] = hex_color
        self._refresh_swatches()
        # Превью с дебаунсом (см. _preview_timer): сам setStyleSheet дорогой,
        # поэтому применяем только когда пользователь «замер» на цвете.
        self._preview_timer.start()
        self._save_timer.start()

    def _apply_preview(self) -> None:
        """Слот _preview_timer: применяет текущие цвета к приложению."""
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, self._current_colors)
        self._update_preview_borders()

    def _flush_save(self) -> None:
        """Слот _save_timer: атомарная запись theme.json (всегда нормализованной)."""
        save_colors(normalize_theme(self._current_colors))

    def _update_preview_borders(self) -> None:
        """Перекрашивает рамки всех карточек цветом cS-buttons текущей темы."""
        border = self._current_colors.get("cS-buttons", "#6EACDA")
        for widget in self._preview_widgets:
            widget.set_border_color(border)

    # --- Действия с шаблонами тем ---

    def _on_theme_clicked(self, name: str) -> None:
        """Клик по карточке: шаблон становится текущей темой (цвета — копией)."""
        theme = next((t for t in self._loaded_themes if t["name"] == name), None)
        if theme is None:
            return
        # КОПИЯ: правка свотчей не должна портить шаблон в списке. Нормализация
        # добавляет 4 режима наведения (у старого шаблона их нет — «Затемнение»).
        self._current_colors = normalize_theme(theme["colors"])
        self._fill_hover_modes()
        # Гасим отложенные превью/save от предыдущего drag по палитре —
        # иначе таймеры сработают уже с цветами темы, что бессмысленно
        self._preview_timer.stop()
        self._save_timer.stop()
        save_colors(self._current_colors)
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, self._current_colors)
        self._refresh_swatches()
        self._update_preview_borders()

    def _on_remove_theme(self, name: str) -> None:
        """«Удалить шаблон»: файл темы удаляется с диска, шаблон не воскресает при старте.

        Удаление файла — единственный способ убрать шаблон навсегда: список шаблонов
        наполняется только вручную (импорт/экспорт) и чтением `Themes/*.json`, никакого
        авто-восстановления нет. Если файл удалить не удалось (занят/нет прав), шаблон
        всё равно скрывается в текущей сессии через `_removed_themes`, в лог — warning.
        """
        if name == STANDART_FILE_NAME:
            return
        # страховка на случай, если файл удалить не получится: хотя бы скрыть в сессии
        self._removed_themes.add(name)
        try:
            (BASE_DIR / "Themes" / name).unlink()
        except FileNotFoundError:
            pass  # файла уже нет — цель достигнута
        except OSError:
            logging.warning("Не удалось удалить файл темы %s", name)
        self._load_themes_from_disk()
        self._rebuild_theme_cards()

    def _sanitize_theme_name(self, raw: str) -> str:
        """Имя файла шаблона из ввода: без недопустимых символов, без .json, без «...»."""
        raw = raw.strip()
        for ch in '<>:"/\\|?*':
            raw = raw.replace(ch, "")
        if raw.lower().endswith(".json"):
            raw = raw[:-5]
        if not raw:
            return ""
        if not raw.strip("."):
            return ""
        return raw

    def _on_export_theme_clicked(self) -> None:
        """Экспорт 6 цветов + 4 режимов в Themes/<имя>.json (атомарно).

        Порядок стабильный: REQUIRED_KEYS, затем значения HOVER_STATE_KEYS.
        """
        file_name = self._sanitize_theme_name(self._theme_name_input.text()) + ".json"
        if file_name == ".json":  # пустое имя после чистки
            return
        target = BASE_DIR / "Themes" / file_name
        try:
            normalized = normalize_theme(self._current_colors)
            ordered = {key: normalized[key] for key in REQUIRED_KEYS}
            for state_key in HOVER_STATE_KEYS.values():
                ordered[state_key] = normalized[state_key]
            tmp = target.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(ordered, indent=4, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, target)
        except OSError:
            logging.warning("Не удалось записать %s", target)
            return

        # Экспорт под тем же именем «оживляет» ранее убранный шаблон
        self._removed_themes.discard(file_name)
        existing = next((t for t in self._loaded_themes if t["name"] == file_name), None)
        if existing is not None:
            existing["colors"] = dict(ordered)
        else:
            self._loaded_themes.append({"name": file_name, "colors": dict(ordered)})
        self._rebuild_theme_cards()
        self._theme_name_input.clear()

    def _on_import_theme_clicked(self) -> None:
        """Импорт шаблона из файла: чтение, валидация, атомарное копирование в Themes/."""
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            tr("settings.themes.import_dialog_title"),
            str(BASE_DIR / "Themes"),
            tr("settings.themes.import_dialog_filter"),
        )
        if not path_str:
            return
        try:
            # utf-8-sig — как в orders.read_order_file: файл с BOM иначе
            # падает на json.JSONDecodeError и импорт молча no-op'ится
            content = Path(path_str).read_text(encoding="utf-8-sig")
            colors = json.loads(content)
        except (OSError, json.JSONDecodeError):
            logging.warning("Не удалось прочитать тему %s", path_str)
            return
        if not self._validate_theme_colors(colors):
            logging.warning("Невалидная тема %s", path_str)
            return

        file_name = Path(path_str).name
        target = BASE_DIR / "Themes" / file_name
        tmp = target.with_suffix(".tmp")
        try:
            # атомарное копирование в Themes/ (tmp + os.replace)
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, target)
        except OSError:
            logging.warning("Не удалось скопировать тему %s", target)
            return
        # Импорт под тем же именем «оживляет» ранее убранный шаблон
        self._removed_themes.discard(file_name)
        # Перечитываем список с диска — новый шаблон уже там
        self._load_themes_from_disk()
        self._rebuild_theme_cards()

    # --- Жизненный цикл окна ---

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._install_outside_click_filter()
        # шаг 136: навигатор активен только пока окно показано
        self._reload_popup_bindings()
        self._popup_navigator.attach()
        self._update_reset_all_hotkeys_button()
        # после показа tabBar окончательно раскладывает вкладки — уточняем геометрию
        QTimer.singleShot(0, self._update_reset_all_hotkeys_button)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        update_edge_geometries(self, self._edges)
        self._update_reset_all_hotkeys_button()

    def hideEvent(self, event) -> None:
        # шаг 117: скрытие окна отменяет незавершённый захват клавиши без сохранения
        self._cancel_hotkey_capture()
        # Досохраняем и ДОприменяем, если таймеры ещё тикали на момент закрытия:
        # без этого последний выбранный цвет мог остаться только в свотче,
        # но не в стилях приложения / не в theme.json.
        if self._preview_timer.isActive():
            self._preview_timer.stop()
            self._apply_preview()
        if self._save_timer.isActive():
            self._save_timer.stop()
            save_colors(normalize_theme(self._current_colors))
        # фильтр «клик вне окна» живёт только пока окно видимо
        self._outside_close_pending = False
        self._outside_close_timer.stop()
        self._remove_outside_click_filter()
        # шаг 136: скрытое окно не перехватывает навигационные клавиши
        self._popup_navigator.detach()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        # шаг 117: закрытие окна также отменяет захват клавиши без сохранения
        self._cancel_hotkey_capture()
        # шаг 136: закрытие снимает навигатор с app-level фильтра
        self._popup_navigator.detach()
        super().closeEvent(event)

    def focusOutEvent(self, event) -> None:
        # шаг 117: потеря фокуса окном отменяет захват клавиши без сохранения
        self._cancel_hotkey_capture()
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    # --- Закрытие кликом вне окна ---

    def _install_outside_click_filter(self) -> None:
        """Ставит app-level фильтр мыши, пока окно показано (идемпотентно)."""
        app = QApplication.instance()
        if app is not None and not self._outside_click_filter:
            if not self._hotkey_capture_filter_installed:
                app.installEventFilter(self)
            self._outside_click_filter = True

    def _remove_outside_click_filter(self) -> None:
        """Снимает app-level фильтр мыши при скрытии окна (идемпотентно)."""
        app = QApplication.instance()
        if app is not None and self._outside_click_filter:
            if not self._hotkey_capture_filter_installed:
                app.removeEventFilter(self)
            self._outside_click_filter = False

    def eventFilter(self, obj, event) -> bool:
        """Клик мышью вне окна закрывает его — как попап, оставаясь обычным окном.

        Окно намеренно НЕ `Qt.Popup` (иначе глохнут нативные `QFileDialog`), поэтому
        поведение «клик вне закрывает» реализовано здесь, а не флагом окна.
        Во время захвата горячей клавиши (шаг 117) фильтр также перехватывает и
        потребляет все KeyPress/KeyRelease.
        """
        if self._hotkey_capture_action is not None:
            event_type = event.type()
            if event_type == QEvent.Type.KeyPress:
                self._handle_hotkey_key_press(event)
                return True
            if event_type == QEvent.Type.KeyRelease:
                self._handle_hotkey_key_release(event)
                return True
        if (
            obj is getattr(self, "tag_group_size_input", None)
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            if not self.tag_group_size_input.hasAcceptableInput():
                # валидатор 1..1000 не даёт QLineEdit эмитить returnPressed для
                # пустого/внедиапазонного/нечислового текста — применяем по Enter сами
                self.tag_group_size_input.returnPressed.emit()
                return True
        if (
            obj
            in (
                getattr(self, "tag_key_switch_interval_input", None),
                getattr(self, "track_key_switch_interval_input", None),
            )
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            if not obj.hasAcceptableInput():
                # валидатор 1..100 не даёт QLineEdit эмитить returnPressed для
                # пустого/внедиапазонного/нечислового текста — применяем по Enter сами
                obj.returnPressed.emit()
                return True
        if event.type() == QEvent.Type.MouseButtonPress and self._is_outside_press(event):
            # закрываем отложенно: клик сначала должен дойти до своего виджета, а сам
            # фильтр нельзя снимать внутри собственного вызова (это делает hideEvent)
            self._outside_close_pending = True
            self._outside_close_timer.start()
        return super().eventFilter(obj, event)

    def _close_after_outside_press(self) -> None:
        """Отложенное закрытие: отменяется, если окно успели открыть/показать заново."""
        if not self._outside_close_pending:
            return
        self._outside_close_pending = False
        if self.isVisible():
            self.close()
    def _is_outside_press(self, event) -> bool:
        """True, только если нажатие реально пришлось вне окна и вне его диалогов.

        Модальный диалог (`QFileDialog`/`QMessageBox`) и своя палитра — не «клик вне
        окна»: иначе окно закрывалось бы в момент открытия диалога.
        """
        if not self.isVisible() or not isinstance(event, QMouseEvent):
            return False
        app = QApplication.instance()
        if app is not None:
            if app.activeModalWidget() is not None:
                return False
            if app.activePopupWidget() is not None:
                return False
        point = event.globalPosition().toPoint()
        return not self.frameGeometry().contains(point)
