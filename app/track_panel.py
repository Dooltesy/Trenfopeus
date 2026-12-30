from PyQt6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.cover_art import cover_stem_keys, delete_auto_cover_for_track
from app.icon_packs import (
    ALL_TRACKS_ICON_FILENAME,
    DEFAULT_ICON_PACK,
    QUEUE_ICON_FILENAME,
    normalize_icon_pack,
    resolve_icon_file,
)
from app.localization import language_signals, tr
from app.paths import BASE_DIR
from app.right_click_button import RightClickButton
from app.settings import Settings
from app.settings_window import SettingsWindow
from app.storage import NO_TAG_NAME, QUEUE_SECTION, Library
from app.tag_row import TagButton, TagRowContent, TagRowScrollArea
from app.tags_popup import TagsPopup, TrackTagsPopup
from app.tags_storage import TagsStore
from app.theme import (
    DEFAULT_COLORS,
    current_color,
    current_hover_color,
    current_pressed_color,
    theme_signals,
)
from app.theme_icons import ThemeIconButton
from app.track_list import TrackListWidget
from app.track_list_footer import TRACK_LIST_FOOTER_HEIGHT, TrackListFooter

CONTROLS_AREA_HEIGHT = 90
CONTROL_BUTTON_SIZE = 30
QUEUE_BUTTON_SIZE = 30
TRACK_PANEL_MIN_WIDTH = 270
# Метка «x/y» второго ряда: ширина НЕ фиксирована — это ширина текста плюс
# QUEUE_POSITION_LABEL_PADDING справа, поэтому более длинный «x/y» (например 10/240)
# сам раздвигает ряд и толкает поле поиска. В layout метка не входит: геометрию считает
# _SecondRowWidget.apply_geometry (ручная раскладка, чтобы ряд не распирал панель).
QUEUE_POSITION_LABEL_PADDING = 10
# Длительность подсветки цвета текста счётчика очереди при добавлении трека (мс)
QUEUE_POSITION_FLASH_MS = 1000
# Зазоры ручной геометрии второго ряда: поля контейнера (сверху/снизу/слева/справа)
# и зазор между полем поиска и правым блоком кнопок.
SECOND_ROW_MARGIN = 10
SECOND_ROW_GAP = 10
# Крестик очистки внутри поля поиска: сторона кнопки и отступ от правого края поля.
# Размер фиксированный, поэтому padding-right поля в styles.qss = 26 px (20 + запас),
# чтобы текст не уходил под крестик.
SEARCH_CLEAR_BUTTON_SIZE = 20
SEARCH_CLEAR_BUTTON_MARGIN = 5


def format_queue_position(position: int | None, total: int) -> str:
    """Текст метки «x/y» позиции играющей записи в очереди (общий для панели и PiP).

    Правила: `total` не int (bool исключён) или `<= 0` → пустая строка (метки нет);
    `position` не int (bool исключён), `None` или вне `0..total-1` → `str(total)`
    (длина очереди известна, а какая запись играет — нет); иначе `"x/y"` (1-based).
    """
    if isinstance(total, bool) or not isinstance(total, int) or total <= 0:
        return ""
    if (
        isinstance(position, bool)
        or not isinstance(position, int)
        or position < 0
        or position >= total
    ):
        return str(total)
    return f"{position + 1}/{total}"


def build_status_texts(
    missing: list[int], new: list[int], unassigned: list[int]
) -> tuple[str, str]:
    """Собирает текст и подсказку статус-блока футера на текущем языке.

    Склонений нет: нейтральные формы с `{count}` (одна форма для любого числа).
    Порядок частей текста и строк подсказки — отсутствующие → новые →
    нераспределённые. Пустые группы не попадают ни в текст, ни в подсказку.
    """
    parts: list[str] = []
    if missing:
        parts.append(tr("footer.status.missing", count=len(missing)))
    if new:
        parts.append(tr("footer.status.new", count=len(new)))
    if unassigned:
        parts.append(tr("footer.status.unassigned", count=len(unassigned)))
    text = ", ".join(parts)
    tooltip_lines: list[str] = []
    if missing:
        tooltip_lines.append(
            tr("footer.tooltip.missing", numbers=", ".join(str(n) for n in missing))
        )
    if new:
        tooltip_lines.append(
            tr("footer.tooltip.new", numbers=", ".join(str(n) for n in new))
        )
    if unassigned:
        tooltip_lines.append(
            tr(
                "footer.tooltip.unassigned",
                numbers=", ".join(str(n) for n in unassigned),
            )
        )
    return text, "\n".join(tooltip_lines)


class _SecondRowWidget(QWidget):
    """Второй ряд панели: метка «x/y», поле поиска и правый блок кнопок — вручную.

    Принципиально БЕЗ QLayout: ряд не должен вносить вклад в минимальную ширину панели
    (TRACK_PANEL_MIN_WIDTH=270 остаётся), иначе длинный ряд кнопок распёр бы панель.
    Дети репарентятся на контейнер, позиции и z-order считает apply_geometry().
    Исключение — крестик очистки поиска: он остаётся ребёнком QLineEdit (не
    репарентен и не входит в цикл), ряд лишь выставляет ему геометрию внутри поля.
    """

    def __init__(
        self,
        queue_position_label: QLabel,
        search_input: QLineEdit,
        right_controls: QWidget,
        search_clear_button: QPushButton,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("secondRowArea")
        # высота ряда: кнопка 30 + поля по 10 — те же 50 px, что были у QHBoxLayout с margins
        self.setFixedHeight(CONTROL_BUTTON_SIZE + 2 * SECOND_ROW_MARGIN)
        self._queue_position_label = queue_position_label
        self._search_input = search_input
        self._right_controls = right_controls
        self._search_clear_button = search_clear_button
        for widget in (queue_position_label, search_input, right_controls):
            widget.setParent(self)
        # setParent() гасит видимость ребёнка, а поиск и правый блок больше никто явно не
        # показывает: без show() они могли бы остаться скрытыми до конца жизни окна.
        # Метку не трогаем — её видимостью владеет TrackPanel._sync_queue_position_visibility.
        # Крестик поиска НЕ репарентен и в цикл выше не входит: он остаётся ребёнком
        # search_input, а его видимостью владеет TrackPanel._on_search_text_changed.
        search_input.show()
        right_controls.show()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.apply_geometry()

    def apply_geometry(self) -> None:
        """Ручная раскладка ряда: метка слева, правый блок справа, поиск в остатке.

        Ширина правого блока читается из его sizeHint ПОСЛЕ invalidate()+activate() его
        layout. В блоке два ребёнка: группа воспроизведения (Sort/Shuffle/Loop) и кнопка
        «Tags», поэтому ширина = sizeHint группы + SECOND_ROW_GAP + 30 = 110 px, когда
        «Sort» скрыт (2×30 + 10 + 10 + 30), и 150 px, когда «Sort» виден
        (3×30 + 2×10 + 10 + 30). Ширина метки НЕ константа: текст + 10 px справа, поэтому
        длинный «x/y» толкает поле поиска. Видимость метки — по isHidden(), а НЕ
        isVisible(): до первого показа окна isVisible() ложно у всех виджетов.

        Нехватка места: поиск сжимается не ниже своего minimumSizeHint и уезжает под
        метку/правый блок — тогда перекрытие решает z-order: поиск внизу, метка над ним
        (её фон непрозрачен и совпадает с фоном #listControlsArea), правый блок над меткой.
        """
        width = self.width()
        if width <= 0:
            return  # до первой раскладки контейнер нулевой: считать нечего
        margin = SECOND_ROW_MARGIN
        gap = SECOND_ROW_GAP
        row_top = SECOND_ROW_MARGIN
        row_height = CONTROL_BUTTON_SIZE

        right_layout = self._right_controls.layout()
        if right_layout is not None:
            # видимость групп только что изменилась — sizeHint считается после активации
            right_layout.invalidate()
            right_layout.activate()
        right_width = self._right_controls.sizeHint().width()
        right_x = width - margin - right_width

        # Ширина метки не статична: ширина текста + 10 px справа. ensurePolished() нужен,
        # чтобы sizeHint считался уже стилизованным шрифтом (QSS font-size 11px, padding 0),
        # а не дефолтным — иначе метка дёргалась бы при первом показе окна.
        label_visible = not self._queue_position_label.isHidden()
        if label_visible:
            self._queue_position_label.ensurePolished()
            label_width = (
                self._queue_position_label.sizeHint().width()
                + QUEUE_POSITION_LABEL_PADDING
            )
        else:
            label_width = 0

        label_x = margin
        # правый край метки уже включает 10 px справа от текста — отдельного зазора нет
        search_left = label_x + label_width
        search_right = right_x - gap
        search_width = search_right - search_left

        search_min_width = self._search_input.minimumSizeHint().width()
        if search_width < search_min_width:
            # места нет: поиск уходит под метку/правый блок, но не уже своего минимума
            search_width = search_min_width
            search_left = search_right - search_width
            if search_left < margin:
                search_left = margin  # прижали к левому полю — правый край уйдёт под блок

        self._queue_position_label.setGeometry(
            label_x, row_top, label_width, row_height
        )
        self._search_input.setGeometry(
            search_left, row_top, max(0, search_width), row_height
        )
        self._right_controls.setGeometry(right_x, row_top, right_width, row_height)

        # Крестик — ребёнок поля поиска (координаты внутри QLineEdit): прижимаем к правому
        # краю с отступом SEARCH_CLEAR_BUTTON_MARGIN и центрируем по высоте ряда.
        clear_size = SEARCH_CLEAR_BUTTON_SIZE
        clear_x = max(0, self._search_input.width() - clear_size - SEARCH_CLEAR_BUTTON_MARGIN)
        clear_y = max(0, (row_height - clear_size) // 2)
        self._search_clear_button.setGeometry(clear_x, clear_y, clear_size, clear_size)
        self._search_clear_button.raise_()

        # Z-order каждый раз заново: поиск внизу, метка над ним, правый блок выше всех.
        self._search_input.lower()
        self._queue_position_label.raise_()
        self._right_controls.raise_()


class TrackPanel(QWidget):
    """Правая панель: сверху область управления списком (90 px), ниже — список треков.

    Вторая строка одна, без режимов: слева метка «x/y» и поле поиска, справа
    [Sort][Shuffle][Loop][Tags] — «Tags» последняя. Настройки в эту строку больше
    не встраиваются: их открывает кнопка «Settings» в шапке окна, а показывает
    отдельное окно `SettingsWindow` (единственный экземпляр, `_settings_window`).
    """

    # проброс trackPlayRequested списка: клик «Включить трек» на обложке строки
    # (id трека, номер строки 1-based — в Queue id может дублироваться)
    trackPlayRequested = pyqtSignal(str, int)
    # проброс trackPlaylistRequested: клик «Плейлист отсюда» на обложке строки
    trackPlaylistRequested = pyqtSignal(str, int)
    # проброс queueRemoveRequested: «Убрать из Очереди» на обложке строки Queue (индекс очереди)
    queueRemoveRequested = pyqtSignal(int)
    # проброс queueRemoveManyRequested: пакетное «Убрать из Очереди» из футера
    # (индексы очереди по возрастанию, без дублей)
    queueRemoveManyRequested = pyqtSignal(list)
    # ПКМ по «Добавить в Очередь» на обложке строки: track_id — вставить сразу после
    # активной записи очереди
    queueNextRequested = pyqtSignal(str)
    # ПКМ по «Убрать из Очереди» на обложке строки Queue: индекс этой строки —
    # переместить её сразу после активной записи
    queueMoveNextRequested = pyqtSignal(int)
    # ПКМ по первой batch-кнопке футера вне Queue: выбранные id — вставить после активной
    queueAddNextManyRequested = pyqtSignal(list)
    # ПКМ по первой batch-кнопке футера в Queue: индексы выделенных строк — переместить
    # блоком сразу после активной
    queueMoveNextManyRequested = pyqtSignal(list)
    # проброс queueReordered: строка Queue переставлена (source, new_index)
    queueReordered = pyqtSignal(int, int)
    # проброс queueMultiReordered: групповой перенос блока строк Queue
    # (старые индексы по возрастанию, позиция после изъятия)
    queueMultiReordered = pyqtSignal(list, int)
    # любые метаданные трека изменены (название/описание/теги): MainWindow обновляет now playing
    trackMetaChanged = pyqtSignal(str)
    # глобальное хранилище тегов изменилось (тег удалён каскадом): перечитать now playing
    tagsStoreChanged = pyqtSignal()
    # новое checked-состояние кнопки «Цикл Плейлиста» (клик checkable-кнопки)
    playlistLoopToggled = pyqtSignal(bool)
    # включён/выключен режим Loop+Shuffle (ПКМ по Loop включает, снятие Shuffle/Loop выключает)
    loopShuffleToggled = pyqtSignal(bool)
    # нажата «Перемешать»: MainWindow заменяет очередь видимым составом в случайном порядке
    shuffleRequested = pyqtSignal()
    # Queue: пункт «Скрыть/Из Скрытых» на строке (track_id, queue_index) — наверх
    queueHideRequested = pyqtSignal(str, int)
    # Queue: пункт «В Архив» на строке (track_id, queue_index) — наверх
    queueArchiveRequested = pyqtSignal(str, int)
    # состав очереди изменился (добавление/удаление из списка или футера): MainWindow
    # пересчитывает метку «x/y» второго ряда
    queueCompositionChanged = pyqtSignal()
    # трек реально добавлен в очередь — подсветить счётчик «x/y» на 1 секунду
    queueTrackAdded = pyqtSignal()
    # горячие клавиши изменены/сброшены в окне настроек (шаг 119): MainWindow
    # перезагружает привязки PlaybackHotkeys без пересоздания движка
    hotkeysChanged = pyqtSignal()
    # интервал автоповтора переключения тегов по клавише изменён в настройках
    tagKeySwitchIntervalApplied = pyqtSignal(int)
    # интервал автоповтора переключения треков по клавише изменён в настройках
    trackKeySwitchIntervalApplied = pyqtSignal(int)

    def __init__(self, library: Library, tags_store: TagsStore, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("trackPanel")
        # без атрибута QSS-фон #trackPanel не закрасится (наследник QWidget)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(TRACK_PANEL_MIN_WIDTH)
        self._library = library
        self._tags_store = tags_store
        self._tags_popup: TagsPopup | None = None
        self._track_tags_popup: TrackTagsPopup | None = None
        # окно настроек: одно на панель, создаётся лениво при первом «Настройки»
        self._settings_window: SettingsWindow | None = None
        # текст метки «x/y» (позиция играющей записи в очереди): пустая строка — метка
        # скрыта. Видимость зависит ТОЛЬКО от него.
        self._queue_position_text: str = ""
        # Миниплеер (шаг 78): флаг компактной вертикальной раскладки. В mini панель
        # прячет tagsButton/Sort, а controls_area/list/footer показывает по высоте
        # (см. _apply_mini_vertical_layout).
        self._mini_mode: bool = False
        # сессионная память последнего открытого пользовательского тега (шаг 128):
        # только в памяти экземпляра, в файлы не пишется
        self._last_tag_name: str | None = None
        # режим Loop+Shuffle (шаг 99): включается ПКМ по Loop, активны обе кнопки
        self._loop_shuffle_enabled: bool = False
        # пользовательские настройки: единый файл settings.json в BASE_DIR, один экземпляр
        # на панель. Загружаем ДО создания кнопок и списка — стартовые скорости списка
        # уже из файла (defaults, если файла нет; старый legacy-файл мигрируется здесь)
        self._settings = Settings(BASE_DIR / "settings.json")
        self._settings.load()
        # пак иконок (шаг 101): из настроек или StandartIcons по умолчанию
        self._icon_pack: str = (
            normalize_icon_pack(self._settings.icon_pack) or DEFAULT_ICON_PACK
        )

        self.controls_area = QWidget()
        self.controls_area.setObjectName("listControlsArea")
        self.controls_area.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.controls_area.setFixedHeight(CONTROLS_AREA_HEIGHT)

        self.queue_button = ThemeIconButton(
            resolve_icon_file(self._icon_pack, QUEUE_ICON_FILENAME),
            CONTROL_BUTTON_SIZE,
        )
        self.queue_button.setObjectName("queueButton")
        self.queue_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.queue_button.setToolTip(tr("track_panel.tooltip.queue"))

        self.all_tracks_button = ThemeIconButton(
            resolve_icon_file(self._icon_pack, ALL_TRACKS_ICON_FILENAME),
            CONTROL_BUTTON_SIZE,
        )
        self.all_tracks_button.setObjectName("allTracksButton")
        self.all_tracks_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.all_tracks_button.setToolTip(tr("track_panel.tooltip.all_tracks"))

        self.archive_button = QPushButton("archive")
        self.archive_button.setObjectName("archiveButton")
        self.archive_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)

        self.no_tags_button = QPushButton("No Tags")
        self.no_tags_button.setObjectName("noTagsButton")
        self.no_tags_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.no_tags_button.setToolTip(tr("track_panel.tooltip.no_tags"))

        self.tagsButton = QPushButton("Tags")
        self.tagsButton.setObjectName("tagsButton")
        self.tagsButton.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.tagsButton.setToolTip(tr("track_panel.tooltip.edit_tags"))

        # второй ряд: пустые кнопки 30×30 под будущие иконки (назначение — в tooltip)
        self.playlist_loop_button = RightClickButton("Loop")
        self.playlist_loop_button.setObjectName("playlistLoopButton")
        self.playlist_loop_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.playlist_loop_button.setCheckable(True)
        self.playlist_loop_button.setChecked(False)
        self.playlist_loop_button.setToolTip(tr("track_panel.tooltip.playlist_loop"))
        # clicked(bool) checkable-кнопки передаёт новое checked-состояние — это и есть
        # аргумент playlistLoopToggled. setChecked(...) извне clicked НЕ эмитит.
        self.playlist_loop_button.clicked.connect(self._on_playlist_loop_clicked)
        # ПКМ по Loop включает режим Loop+Shuffle (активны обе кнопки)
        self.playlist_loop_button.rightClicked.connect(self._on_playlist_loop_right_clicked)

        # ручная сортировка внутри открытого тега/No Tag: одна кнопка-тумблер, видна ТОЛЬКО
        # в теговой вкладке (включая No Tags); checked — из данных (library.is_manual_sort)
        self.manual_sort_button = QPushButton("Sort")
        self.manual_sort_button.setObjectName("manualSortButton")
        self.manual_sort_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.manual_sort_button.setCheckable(True)
        self.manual_sort_button.setChecked(False)
        self.manual_sort_button.setToolTip(tr("track_panel.tooltip.manual_sort_off"))
        self.manual_sort_button.hide()  # старт — обычная секция: кнопка скрыта
        # clicked (не toggled): переключение режима — осознанный клик, setChecked из синка
        # не должен запускать запись в library.json
        self.manual_sort_button.clicked.connect(self._on_manual_sort_toggled)

        self.shuffle_button = QPushButton("Shuffle")
        self.shuffle_button.setObjectName("playlistShuffleButton")
        self.shuffle_button.setFixedSize(CONTROL_BUTTON_SIZE, CONTROL_BUTTON_SIZE)
        self.shuffle_button.setCheckable(True)
        self.shuffle_button.setChecked(False)
        self.shuffle_button.setToolTip(tr("track_panel.tooltip.shuffle"))
        # Checked у Shuffle — только индикатор режима Loop+Shuffle; вне режима
        # обработчик возвращает False и эмитит разовую перемешку shuffleRequested.
        self.shuffle_button.clicked.connect(self._on_shuffle_clicked)

        # поле поиска во втором ряду: дебаунс 200 мс → track_list.set_search
        self.search_input = QLineEdit()
        self.search_input.setObjectName("trackSearchInput")
        self.search_input.setFixedHeight(CONTROL_BUTTON_SIZE)
        self.search_input.setPlaceholderText(tr("track_panel.search.placeholder"))
        self.search_input.textChanged.connect(self._on_search_text_changed)
        # Esc в сфокусированном поле поиска снимает только фокус (шаг 131):
        # текст, дебаунс и применённый фильтр сохраняются
        self.search_input.installEventFilter(self)
        # Крестик очистки — ребёнок ПОЛЯ (не второго ряда): живёт внутри QLineEdit, в
        # ручной раскладке ряда не участвует, ширину панели не меняет. Геометрию ему
        # ставит _SecondRowWidget.apply_geometry на каждом resize. Старт — скрыт.
        self.search_clear_button = QPushButton("✕", self.search_input)
        self.search_clear_button.setObjectName("trackSearchClearButton")
        self.search_clear_button.setFixedSize(
            SEARCH_CLEAR_BUTTON_SIZE, SEARCH_CLEAR_BUTTON_SIZE
        )
        self.search_clear_button.setFlat(True)
        self.search_clear_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.search_clear_button.setToolTip(tr("track_panel.tooltip.search_clear"))
        self.search_clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_clear_button.hide()
        self.search_clear_button.clicked.connect(self._on_search_clear_clicked)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._apply_search)

        # Метка «x/y» (позиция играющей записи в очереди и длина очереди). В layout НЕ
        # входит и фиксированной ширины НЕ имеет: ширину считает _SecondRowWidget.
        # apply_geometry как «ширина текста + QUEUE_POSITION_LABEL_PADDING», поэтому
        # длинный x/y раздвигает метку и толкает поле поиска. Старт — пустой текст, скрыта.
        self.queue_position_label = QLabel("")
        self.queue_position_label.setObjectName("queuePositionLabel")
        # AlignLeft: текст начинается ровно в QUEUE_POSITION_LABEL_PADDING (10 px) от
        # левого края панели, а не центрируется в «лишних» пикселях ширины
        self.queue_position_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        # без атрибута непрозрачный фон из QSS не закрасится (наследник QWidget):
        # фон обязан перекрывать поле поиска при тесной панели
        self.queue_position_label.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, True
        )
        self.queue_position_label.hide()
        # таймер подсветки цвета текста счётчика очереди (single-shot)
        self._queue_position_flash_timer = QTimer(self)
        self._queue_position_flash_timer.setSingleShot(True)
        self._queue_position_flash_timer.timeout.connect(
            lambda: self.queue_position_label.setStyleSheet("")
        )

        # ряд кнопок прижат к верху области: [Queue 25×25][all tracks][No Tags][теги… + archive в скролл-области];
        # правое поле 10 px — край скролл-области (точка клиппинга ряда) за 5 px до края listControlsArea
        self.buttons_row = QHBoxLayout()
        self.buttons_row.setContentsMargins(10, 10, 10, 0)
        self.buttons_row.setSpacing(10)
        self.buttons_row.addWidget(self.queue_button)  # Queue — строго первым в ряду
        self.buttons_row.addWidget(self.all_tracks_button)
        self.buttons_row.addWidget(self.no_tags_button)

        self.tags_content = TagRowContent()
        self.tags_content.setObjectName("tagScrollContent")
        # ВАЖНО: НЕ ставить tags_content атрибут WA_StyledBackground — он прозрачный,
        # иначе закрасит прямоугольник поверх фона listControlsArea
        self.content_layout = QHBoxLayout(self.tags_content)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(10)
        self.content_layout.addWidget(self.archive_button)  # archive живёт в конце ряда тегов
        self.content_layout.addStretch(1)                   # archive прижат влево к последнему тегу

        self.tags_scroll = TagRowScrollArea()
        self.tags_scroll.attach_content(self.tags_content)
        # стартовая скорость прокрутки ряда тегов колесом мыши (шаг 107) — из settings
        self.tags_scroll.set_wheel_scroll_speed(self._settings.tag_row_wheel_speed)
        self.buttons_row.addWidget(self.tags_scroll, 1)
        self.tags_content.tagMoveRequested.connect(self._on_tag_move_requested)

        self._tag_buttons: dict[str, QPushButton] = {}
        self._refresh_tag_buttons()

        area_layout = QVBoxLayout(self.controls_area)
        area_layout.setContentsMargins(0, 0, 0, 0)
        area_layout.setSpacing(2)
        area_layout.addLayout(self.buttons_row)
        self.tagsButton.clicked.connect(lambda: self._open_tags_popup())

        # группа воспроизведения: прозрачный контейнер (WA_StyledBackground не ставим),
        # высота = высоте кнопок, чтобы контейнер не сжимал их при тесном втором ряду
        self.playback_controls = QWidget()
        self.playback_controls.setObjectName("playbackControlsGroup")
        self.playback_controls.setFixedHeight(CONTROL_BUTTON_SIZE)
        playback_layout = QHBoxLayout(self.playback_controls)
        playback_layout.setContentsMargins(0, 0, 0, 0)
        # зазор = SECOND_ROW_GAP: Shuffle↔Loop ровно 10 (manual_sort в том же layout)
        playback_layout.setSpacing(SECOND_ROW_GAP)
        playback_layout.addWidget(self.manual_sort_button)
        playback_layout.addWidget(self.shuffle_button)
        playback_layout.addWidget(self.playlist_loop_button)

        # правый блок второго ряда: [playbackControlsGroup][Tags]. Прозрачный:
        # WA_StyledBackground НЕ ставим, своего фона нет. Фиксированная высота —
        # кнопки 30×30 не сжимаются. Ширина = sizeHint: 110 px без «Sort», 150 px с ним.
        self.right_controls = QWidget()
        self.right_controls.setObjectName("rightControlsGroup")
        self.right_controls.setFixedHeight(CONTROL_BUTTON_SIZE)
        right_layout = QHBoxLayout(self.right_controls)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(SECOND_ROW_GAP)
        # «Редактировать теги» стоит там, где раньше стояла «Настройки» — последней справа
        right_layout.addWidget(self.playback_controls)
        right_layout.addWidget(self.tagsButton)

        # ряд 2: [метка x/y][Поиск][правый блок] — РУЧНАЯ геометрия без QLayout
        # (см. _SecondRowWidget): зазоры 10 даёт геометрия, а не layout.
        self.second_row = _SecondRowWidget(
            self.queue_position_label,
            self.search_input,
            self.right_controls,
            self.search_clear_button,
        )
        area_layout.addWidget(self.second_row)

        area_layout.addStretch(1)

        self.track_list = TrackListWidget(library, section="all", tags_store=tags_store)
        # стартовые скорости drag-автопрокрутки — из настроек (defaults, если файла нет)
        self.track_list.set_auto_scroll_speeds(
            self._settings.speed_1, self._settings.speed_2
        )
        # стартовая скорость прокрутки колесом мыши (шаг 106) — из settings.json
        self.track_list.set_wheel_scroll_speed(self._settings.track_list_wheel_speed)
        # группы тегов на скроллбаре (шаг 108): флаг показа и размер группы
        self.track_list.set_tag_groups_scrollbar_enabled(
            self._settings.show_tag_groups_on_scrollbar
        )
        self.track_list.set_tag_group_size(self._settings.tag_group_size)
        # стартовое значение настройки — из settings.json: «Перейти к треку» помечал
        # найденный трек новым (по умолчанию True — прежнее поведение)
        self.track_list.set_mark_found_enabled(self._settings.mark_found_track)
        # автоскролл активного трека (шаг 78): флаг только запоминается, прокрутки
        # при старте нет — она случится при следующей активации трека
        self.track_list.set_auto_scroll_active_track(
            self._settings.auto_scroll_active_track
        )
        # стартовые цвета иконок разделов: список уже знает секцию (all, без тега)
        self._refresh_section_icons()

        # футер — производная от списка: считает строки и сумму длительностей открытой вкладки
        self.footer = TrackListFooter()
        # стартовый режим: список уже выполнил populate() в своём __init__, сигнал тогда
        # слушать было некому — синхронизируем подписи кнопок футера напрямую
        self._sync_footer_mode(self.track_list.view_mode)
        self.track_list.listContentChanged.connect(self._refresh_footer)
        # флаги new/hidden/missing изменились точечно, без пересборки списка —
        # футеру нужно пересчитать только статус-блок (сводка не меняется)
        self.track_list.trackFlagsChanged.connect(self._refresh_status)
        # список уже выполнил populate() в своём __init__ — сигнал тогда слушать было некому
        self._refresh_footer()

        panel_layout = QVBoxLayout(self)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)
        panel_layout.addWidget(self.controls_area)
        panel_layout.addWidget(self.track_list, stretch=1)
        panel_layout.addWidget(self.footer)  # высота фиксирована внутри футера

        self.queue_button.clicked.connect(lambda: self.track_list.set_section(QUEUE_SECTION))
        self.all_tracks_button.clicked.connect(lambda: self.track_list.set_section("all"))
        self.archive_button.clicked.connect(lambda: self.track_list.set_section("archive"))
        self.no_tags_button.clicked.connect(lambda: self.track_list.set_tag_filter(NO_TAG_NAME))
        self.track_list.rowTagsRequested.connect(self._open_track_tags_popup)
        # inline-правка названия/описания строки: точечное обновление живых строк + now playing
        self.track_list.trackMetaEdited.connect(self._on_track_meta_changed)
        self.track_list.trackPlayRequested.connect(self.trackPlayRequested.emit)
        self.track_list.trackPlaylistRequested.connect(self.trackPlaylistRequested.emit)
        self.track_list.queueRemoveRequested.connect(self.queueRemoveRequested.emit)
        self.track_list.queueRemoveManyRequested.connect(self.queueRemoveManyRequested.emit)
        # ПКМ по кнопке очереди: только проброс наверх, мутаций в панели нет
        self.track_list.queueNextRequested.connect(self.queueNextRequested.emit)
        self.track_list.queueMoveNextRequested.connect(self.queueMoveNextRequested.emit)
        self.track_list.queueMoveNextManyRequested.connect(
            self.queueMoveNextManyRequested.emit
        )
        # режим вкладки определяет подписи/действия batch-кнопок футера
        self.track_list.viewModeChanged.connect(self._sync_footer_mode)
        # иконки All Tracks/Queue: активный раздел и hover/pressed по теме
        self.track_list.viewModeChanged.connect(self._refresh_section_icons)
        # переключение тегов (шаг 128): запоминаем открытый тег и центрируем его кнопку
        self.track_list.viewModeChanged.connect(self._on_track_view_mode_changed)
        theme_signals.themeChanged.connect(self._refresh_section_icons)
        self.track_list.queueReordered.connect(self.queueReordered.emit)
        self.track_list.queueMultiReordered.connect(self.queueMultiReordered.emit)
        # пасстхру сигналов Queue-контекстного меню наверх (MainWindow решит судьбу активной записи)
        self.track_list.queueHideRequested.connect(self.queueHideRequested.emit)
        self.track_list.queueArchiveRequested.connect(self.queueArchiveRequested.emit)
        # «Перейти к треку» из ПКМ-попапа при поиске: панель сама чистит поле и просит
        # список снять фильтр и прокрутить; наружу (MainWindow) сигнал не пробрасывается
        self.track_list.gotoTrackRequested.connect(self._on_goto_track_requested)
        # состав очереди изменился внутри списка (добавили в очередь/удалили трек) —
        # пробрасываем наверх ОДНИМ коннектом: MainWindow пересчитает метку «x/y»
        self.track_list.queueCompositionChanged.connect(
            self.queueCompositionChanged.emit
        )
        self.track_list.queueTrackAdded.connect(self.queueTrackAdded.emit)
        # мультивыделение → футер
        self.track_list.selectionChanged.connect(self._on_selection_changed)
        self.footer.selectAllToggled.connect(self.track_list.toggle_select_all)
        self.footer.addQueueRequested.connect(self._on_footer_add_queue)
        # ПКМ по той же первой кнопке: вне Queue — после активного, в Queue — перенос строк
        self.footer.addQueueNextRequested.connect(self._on_footer_add_queue_next)
        self.footer.moveQueueNextRequested.connect(self._on_footer_move_queue_next)
        self.footer.removeQueueRequested.connect(self._on_footer_remove_queue)
        self.footer.deleteRequested.connect(self._on_footer_delete)
        self.footer.editTagsRequested.connect(self._on_footer_edit_tags)
        self.footer.hideRequested.connect(self._on_footer_hide)
        self.footer.archiveRequested.connect(self._on_footer_archive)

        # финальный расчёт геометрии ряда (до первого показа ширина контейнера нулевая —
        # реальные числа придут из resizeEvent)
        self.second_row.apply_geometry()

        # Живое переключение языка: тултипы/placeholder/статус по сохранённому состоянию
        # (ничего не эмитит и не пишет в настройки; видимость/checked не меняются).
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def eventFilter(self, obj, event) -> bool:
        """Esc в сфокусированном поле поиска снимает фокус и потребляет событие.

        Реагирует только на собственное поле поиска (`obj is self.search_input`):
        текст, `_search_timer`/`_search_text`/список/курсор/выделение/скролл не
        трогаются, очистка — отдельное действие крестика/перехода к треку.
        """
        if (
            obj is self.search_input
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and self.search_input.hasFocus()
        ):
            self.search_input.clearFocus()
            return True
        return super().eventFilter(obj, event)

    # --- Локализация: живое переключение языка ---

    def _update_manual_sort_tooltip(self) -> None:
        """Тултип «Sort» по текущему checked-состоянию (без смены checked/видимости)."""
        key = (
            "track_panel.tooltip.manual_sort_on"
            if self.manual_sort_button.isChecked()
            else "track_panel.tooltip.manual_sort_off"
        )
        self.manual_sort_button.setToolTip(tr(key))

    def retranslate(self, *_args) -> None:
        """Обновляет все переводимые тултипы/placeholder панели и статус-блок футера."""
        self.queue_button.setToolTip(tr("track_panel.tooltip.queue"))
        self.all_tracks_button.setToolTip(tr("track_panel.tooltip.all_tracks"))
        self.no_tags_button.setToolTip(tr("track_panel.tooltip.no_tags"))
        self.tagsButton.setToolTip(tr("track_panel.tooltip.edit_tags"))
        self.playlist_loop_button.setToolTip(tr("track_panel.tooltip.playlist_loop"))
        self._update_manual_sort_tooltip()
        self.shuffle_button.setToolTip(tr("track_panel.tooltip.shuffle"))
        self.search_input.setPlaceholderText(tr("track_panel.search.placeholder"))
        self.search_clear_button.setToolTip(tr("track_panel.tooltip.search_clear"))
        self._refresh_status()

    # --- Миниплеер (шаг 78) ---

    def set_mini_mode(self, enabled: bool) -> None:
        """Переключает панель в компактную раскладку Миниплеера и обратно.

        В mini прячутся кнопка «Tags» и «Sort» (режим ручной сортировки в данных не
        меняется), футер показывает только «В Очередь», список/футер/панель
        управления видимы по высоте окна (см. `_apply_mini_vertical_layout`).
        Ни `populate()`, ни выделение, ни активный трек, ни прокрутка не трогаются.
        """
        enabled = bool(enabled)
        if enabled == self._mini_mode:
            return
        self._mini_mode = enabled
        if enabled:
            # поп-апы тегов и незавершённые inline-правки строк не должны висеть над
            # компактной панелью/уехать вместе со скрывшимися строками
            if self._tags_popup is not None:
                self._tags_popup.close()
            if self._track_tags_popup is not None:
                self._track_tags_popup.close()
            self.track_list.cancel_inline_edits()
            self.tagsButton.hide()
            # Sort не показывается в mini; checked-состояние — собственность тега
            self.manual_sort_button.hide()
            self.footer.set_mini_mode(True)
            self.track_list.set_mini_mode(True)
            # В mini панель обязана разрешать высоту меньше суммы фиксированных
            # детей (90 + 50), иначе окно не сожмётся до 110 px.
            self.setMinimumHeight(0)
            self._refresh_second_row_geometry()
            self._apply_mini_vertical_layout()
            self.updateGeometry()
            return
        self.tagsButton.show()
        self._sync_manual_sort_button()
        self.footer.set_mini_mode(False)
        self.track_list.set_mini_mode(False)
        # выход из mini: обычная видимость всех трёх зон (каждая могла быть скрыта
        # вертикальным коллапсом)
        self.controls_area.show()
        self.track_list.show()
        self.footer.show()
        self.setMinimumHeight(0)
        self._refresh_second_row_geometry()
        self.updateGeometry()

    def _apply_mini_vertical_layout(self) -> None:
        """Единственная точка видимости controls_area/list/footer в mini.

        Порог — высота ПАНЕЛИ (`self.height()`): панель управления появляется с
        90 px, футер — с 140 px (90 + 50), список живёт только там, где есть футер.
        Поэтому при 110 px окна (10 px панели) видна только полоска фона, за которую
        тянут нижнюю грань; при сжатии порядок исчезновения обратный: список → футер
        → панель управления.
        """
        if not self._mini_mode:
            return
        height = self.height()
        controls_visible = height >= CONTROLS_AREA_HEIGHT
        footer_visible = height >= CONTROLS_AREA_HEIGHT + TRACK_LIST_FOOTER_HEIGHT
        list_visible = footer_visible
        self.controls_area.setVisible(controls_visible)
        self.footer.setVisible(footer_visible)
        self.track_list.setVisible(list_visible)

    def minimumSizeHint(self) -> QSize:
        """В mini минимальная высота панели — 0: иначе окно не сожмётся до 110.

        Фиксированные дети (controls_area 90 + footer 50) дают layout-минимум 140,
        и без этого переопределения QMainWindow не позволил бы окну стать ниже.
        Ширина остаётся панельной (TRACK_PANEL_MIN_WIDTH), чтобы панель не
        распирала ряд кнопок меньше 270 px.
        """
        if self._mini_mode:
            return QSize(TRACK_PANEL_MIN_WIDTH, 0)
        return super().minimumSizeHint()

    def resizeEvent(self, event) -> None:
        """В mini пересчитывает вертикальный коллапс на каждом изменении высоты."""
        super().resizeEvent(event)
        if self._mini_mode:
            self._apply_mini_vertical_layout()

    def close_transient_ui(self) -> None:
        """Закрывает поп-апы тегов и отменяет inline-правки строк.

        Вызывается MainWindow при входе в mini и при закрытии окна: правка/попап
        не должны пережить исчезновение строк или смерть окна.
        """
        if self._tags_popup is not None:
            self._tags_popup.close()
        if self._track_tags_popup is not None:
            self._track_tags_popup.close()
        self.track_list.cancel_inline_edits()

    @property
    def settings(self) -> Settings:
        """Единственный экземпляр Settings панели (только чтение).

        Второй store не создаётся: иначе два экземпляра перезаписывали бы settings.json.
        """
        return self._settings

    def set_icon_pack(self, pack: object) -> None:
        """Применяет пак иконок к кнопкам Queue/All Tracks (в Settings не пишет).

        Невалидное имя трактуется как DEFAULT_ICON_PACK; отсутствующий SVG в паке
        заменяется одноимённым файлом из StandartIcons (resolve_icon_file). После
        смены путей иконки перерисовываются цветами текущей темы/активности.
        """
        normalized = normalize_icon_pack(pack) or DEFAULT_ICON_PACK
        self._icon_pack = normalized
        self.queue_button.set_svg_path(
            resolve_icon_file(self._icon_pack, QUEUE_ICON_FILENAME)
        )
        self.all_tracks_button.set_svg_path(
            resolve_icon_file(self._icon_pack, ALL_TRACKS_ICON_FILENAME)
        )
        self._refresh_section_icons()

    # --- Окно настроек ---

    def open_settings_window(self) -> None:
        """Открывает единственное окно настроек (лениво создаёт его при первом вызове).

        Окну передаются те же экземпляры Settings/Library/TagsStore, что и панели:
        второй store не создаётся, Library.load() не вызывается. Скорости и импорт
        шаблона возвращаются сигналами окна — панель применяет их к списку.
        """
        if self._settings_window is None:
            self._settings_window = SettingsWindow(
                self._settings,
                self._library,
                self._tags_store,
                parent=self.window(),
            )
            self._settings_window.scrollSpeedsApplied.connect(
                self._on_settings_speeds_applied
            )
            # скорость прокрутки колесом мыши (шаг 106): список применяет сразу
            self._settings_window.trackListWheelSpeedApplied.connect(
                self._on_settings_track_list_wheel_speed_applied
            )
            # скорость прокрутки ряда тегов колесом мыши (шаг 107): применяется сразу
            self._settings_window.tagRowWheelSpeedApplied.connect(
                self._on_settings_tag_row_wheel_speed_applied
            )
            # группы тегов на скроллбаре (шаг 108): применяются к списку сразу
            self._settings_window.tagGroupsScrollbarChanged.connect(
                self._on_settings_tag_groups_scrollbar_changed
            )
            # импорт шаблона: пересборка списка + кнопки тегов + состояние «Sort»
            self._settings_window.orderApplied.connect(self._on_order_applied)
            # «Отмечать найденный трек»: список применяет настройку сразу (шаг 72)
            self._settings_window.markFoundChanged.connect(self._on_mark_found_changed)
            # автоскролл активного трека (шаг 78): включение «на лету» без прокрутки
            self._settings_window.autoScrollChanged.connect(
                self._on_auto_scroll_changed
            )
            # смена пака иконок (шаг 102): сразу применяется к кнопкам панели
            self._settings_window.iconPackChanged.connect(self.set_icon_pack)
            # горячие клавиши изменены/сброшены (шаг 119): проброс в MainWindow
            self._settings_window.hotkeysChanged.connect(self.hotkeysChanged)
            # интервалы переключения тегов/треков по клавише: проброс в MainWindow
            self._settings_window.tagKeySwitchIntervalApplied.connect(
                self.tagKeySwitchIntervalApplied
            )
            self._settings_window.trackKeySwitchIntervalApplied.connect(
                self.trackKeySwitchIntervalApplied
            )
        self._settings_window.open_window()

    def _on_settings_speeds_applied(self, speed_1: int, speed_2: int) -> None:
        """Скорости сохранены в окне настроек: список применит их к следующему тику."""
        self.track_list.set_auto_scroll_speeds(speed_1, speed_2)

    def _on_settings_track_list_wheel_speed_applied(self, speed: int) -> None:
        """Скорость колеса списка сохранена в окне настроек (шаг 106): применить сразу."""
        self.track_list.set_wheel_scroll_speed(speed)

    def _on_settings_tag_row_wheel_speed_applied(self, speed: int) -> None:
        """Скорость колеса ряда тегов сохранена в окне (шаг 107): применить сразу."""
        self.tags_scroll.set_wheel_scroll_speed(speed)

    def _on_settings_tag_groups_scrollbar_changed(
        self, enabled: bool, size: int
    ) -> None:
        """Группы тегов на скроллбаре изменены в окне (шаг 108): применить сразу."""
        self.track_list.set_tag_groups_scrollbar_enabled(enabled)
        self.track_list.set_tag_group_size(size)

    def _on_mark_found_changed(self, enabled: bool) -> None:
        """Настройка изменена в окне, список применяет сразу: без перезапуска и populate.

        set_mark_found_enabled только запоминает флаг: текущие строки, выделение и
        уже стоящие обводки new не трогаются, следующее «Перейти к треку» сработает
        по новому значению.
        """
        self.track_list.set_mark_found_enabled(enabled)

    def _on_auto_scroll_changed(self, enabled: bool) -> None:
        """Автоскролл активного трека изменён в настройках: список применяет сразу.

        `set_auto_scroll_active_track` только запоминает флаг: ни populate(), ни
        немедленной прокрутки, ни сигналов; прокрутка случится при следующей
        активации/смене активного трека.
        """
        self.track_list.set_auto_scroll_active_track(enabled)

    # --- Вторая строка ---

    def _refresh_second_row_geometry(self) -> None:
        """Пересчитывает геометрию второй строки после смены видимости кнопок.

        Порядок важен: сначала активируется layout группы воспроизведения (иначе
        sizeHint правого блока посчитается по старой видимости), затем layout правого
        блока, и только потом apply_geometry ряда читает его width/sizeHint. Правый
        блок меняет ширину при появлении/скрытии кнопки «Sort»; без этого он держал
        бы старую ширину, пока геометрию не пересчитают снова.
        """
        playback_layout = self.playback_controls.layout()
        if playback_layout is not None:
            playback_layout.invalidate()
            playback_layout.activate()
        right_layout = self.right_controls.layout()
        if right_layout is not None:
            right_layout.invalidate()
            right_layout.activate()
        self.second_row.apply_geometry()

    # --- Метка «x/y» очереди ---

    def set_queue_position(self, position: int | None, total: int) -> None:
        """Метка «x/y» второго ряда: позиция играющей записи в очереди и длина очереди.

        Текст строит модульная `format_queue_position` (единое правило с PiP-полосой):
        «x/y» при известной позиции; при неизвестной позиции — только число треков;
        пустая очередь — пустая строка и скрытая метка. После смены текста/видимости —
        пересчёт геометрии ряда (ширина метки меняет ширину поиска).
        """
        text = format_queue_position(position, total)
        self._queue_position_text = text
        self.queue_position_label.setText(text)
        self._sync_queue_position_visibility()
        self.second_row.apply_geometry()

    def flash_queue_position(self, duration_ms: int = QUEUE_POSITION_FLASH_MS) -> None:
        """Кратковременно окрашивает текст счётчика «x/y» в cS-activeButton.

        Меняется только color (фон из QSS сохраняется). Повторный вызов заново
        ставит цвет и перезапускает single-shot таймер сброса stylesheet.
        """
        color = current_color("cS-activeButton") or DEFAULT_COLORS.get(
            "cS-activeButton", "#E2E2B6"
        )
        self.queue_position_label.setStyleSheet(f"color: {color};")
        self._queue_position_flash_timer.start(duration_ms)

    def _sync_queue_position_visibility(self) -> None:
        """Единственная точка видимости метки «x/y»: пустой текст → скрыта."""
        self.queue_position_label.setVisible(bool(self._queue_position_text))

    def _refresh_footer(self) -> None:
        """Пересчитывает футер по видимому составу списка (число строк + сумма длительностей).
        После set_summary дополнительно синхронизирует счётчик/кнопки с текущим выделением:
        у update_duration listContentChanged приходит без populate(), и счётчик мог бы
        откатиться с selected_count на total_count."""
        count, total_ms = self.track_list.visible_summary()
        self.footer.set_summary(count, total_ms)
        self._on_selection_changed(
            len(self.track_list._selected_items), len(self.track_list._visible_ids)
        )

    # --- Поиск ---

    def _on_search_text_changed(self, text: str) -> None:
        """Текст поля: крестик виден при ЛЮБОМ непустом тексте (включая пробелы),
        затем перезапуск дебаунса 200 мс."""
        self.search_clear_button.setVisible(bool(text))
        self._search_timer.start()  # перезапуск: применим через 200 мс тишины

    def focus_search(self) -> None:
        """Публичный вход по горячей клавише S: фокус и выделение текста в поле поиска.

        Скрытое/недоступное поле (fullscreen, mini с погашенной панелью управления,
        скрытое окно) — тихий no-op: фокус и содержимое не меняются.
        """
        if not self.search_input.isVisible() or not self.search_input.isEnabled():
            return
        self.search_input.setFocus()
        self.search_input.selectAll()

    def _on_search_clear_clicked(self) -> None:
        """Крестик: мгновенно сбросить фильтр, не дожидаясь дебаунса 200 мс.

        `_search_timer.stop()` гасит уже ожидающий дебаунс, blockSignals на `clear()`
        не даёт запустить его заново (textChanged не эмитится), поэтому кнопка прячется
        вручную. `set_search("")` применяет сброс немедленно — пересборка ровно одна,
        без ожидания тишины; фокус возвращается в поле поиска.
        """
        self._search_timer.stop()
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self.search_clear_button.hide()
        self.track_list.set_search("")
        self.search_input.setFocus()

    def _apply_search(self) -> None:
        self.track_list.set_search(self.search_input.text())

    def _on_goto_track_requested(self, track_id: str, queue_index: object) -> None:
        """«Перейти к треку»: очищает поле поиска и передаёт прокрутку списку.

        `_search_timer.stop()` обязателен: ожидающий дебаунс иначе выстрелил бы вторым
        применением поиска уже после сброса фильтра. Сигналы поля заблокированы на время
        `clear()` — `textChanged` не эмитится, поэтому таймер не запускается заново, а
        плейсхолдер «Поиск» виден сразу. Сам `set_search("")` панель НЕ зовёт: сброс
        фильтра, флаг new и прокрутку делает `reveal_track` — пересборка ровно одна.
        Крестик прячем вручную: textChanged из-за blockSignals не сработает.
        """
        self._search_timer.stop()
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self.search_clear_button.hide()
        # bool — подкласс int, но индексом строки Queue быть не может
        if isinstance(queue_index, int) and not isinstance(queue_index, bool):
            normalized: int | None = queue_index
        else:
            normalized = None
        self.track_list.reveal_track(track_id, normalized)
        # reveal_track ставит new=True без пересборки списка — статус-блок обязан
        # увидеть новый флаг сразу
        self._refresh_status()

    # --- Мультивыделение: реакция футера ---

    def _on_selection_changed(self, selected: int, total: int) -> None:
        """Передаёт в футер счётчик + агрегаты по выделению: скрыты ли ВСЕ выделенные,
        лежат ли ВСЕ выделенные в Архиве — от этого зависят тексты/действия кнопок
        «H/U» и «A/R»; и сумму duration_ms выделенных СТРОК для trackTotalDurationLabel.
        При selected == 0 — база: футер сам восстановит total_duration из set_summary."""
        if selected > 0:
            ids = self.track_list.selected_track_ids()
            tracks = [self._library.get(tid) for tid in ids]
            tracks = [t for t in tracks if t is not None]
            all_hidden = bool(tracks) and all(t.hidden for t in tracks)
            all_archived = bool(tracks) and all(t.section == "archive" for t in tracks)
            selected_duration = self.track_list.selected_duration_ms()
        else:
            all_hidden = False
            all_archived = False
            selected_duration = 0
        self.footer.set_selection_state(
            selected, total, all_hidden, all_archived, selected_duration
        )
        # выделение могло снять new у треков без listContentChanged — статус-блок
        # пересчитывается здесь же, это покрывает и populate() через _refresh_footer
        self._refresh_status()

    def _refresh_status(self) -> None:
        """Единственная точка сборки текста/подсказки статус-блока футера.

        Классификация ИСКЛЮЧАЮЩАЯ, приоритет «отсутствующие → новые →
        нераспределённые»: трек попадает ровно в одну группу. Номера — из открытого
        списка (1-based), а не position из library.json. is_track_missing делает
        is_file(): вызывается только здесь и только по видимому снимку, повторно
        по строкам QListWidget не ходим.
        """
        ids = self.track_list.visible_track_ids()
        missing: list[int] = []
        new: list[int] = []
        unassigned: list[int] = []
        for number, track_id in enumerate(ids, start=1):  # number = номер строки (1-based)
            track = self._library.get(track_id)
            if track is None:
                continue
            # Порядок проверок фиксирован: first match wins.
            if self._library.is_track_missing(track_id):
                missing.append(number)
                continue
            if track.new:
                new.append(number)
                continue
            if track.hidden and not track.tags:
                unassigned.append(number)
        # Текст и подсказка — через нейтральные ключи (без склонений), порядок
        # missing → new → unassigned сохраняет build_status_texts.
        text, tooltip = build_status_texts(missing, new, unassigned)
        self.footer.set_status(text, tooltip)



    def _sync_footer_mode(self, mode: str) -> None:
        """Режим вкладки списка → режим подписей/действий batch-кнопок футера + кнопка «Sort»
        (она зависит от той же открытой вкладки: видна только в теге/No Tag)."""
        self.footer.set_view_mode(mode)
        self._sync_manual_sort_button()

    def _refresh_section_icons(self) -> None:
        """Цвета иконок Queue/All Tracks по открытому разделу и текущей теме.

        Активность строго точная: Queue — `track_list.shows_queue()`, All Tracks —
        `section == "all"` И `tag_filter is None` (No Tags/тег/Архив не активны).
        Активная иконка красится в cS-activeButton, неактивная — в cS-buttons;
        hover/pressed — производные цвета. Нет цвета в кэше — fallback DEFAULT_COLORS.
        """
        queue_active = self.track_list.shows_queue()
        all_tracks_active = (
            self.track_list.section == "all"
            and self.track_list.tag_filter is None
        )
        for button, active in (
            (self.queue_button, queue_active),
            (self.all_tracks_button, all_tracks_active),
        ):
            base = "cS-activeButton" if active else "cS-buttons"
            normal = current_color(base) or DEFAULT_COLORS[base]
            button.set_colors(
                normal,
                current_hover_color(base),
                current_pressed_color(base),
            )

    def _sync_manual_sort_button(self) -> None:
        """Кнопка «Sort»: видна только при открытой теговой вкладке (включая No Tags),
        checked — из данных (library.is_manual_sort), tooltip — по состоянию.

        Появление/скрытие кнопки меняет sizeHint группы воспроизведения, поэтому сразу
        после смены видимости ряд пересчитывается (`_refresh_second_row_geometry`) —
        иначе правый блок сохранял старую ширину и вторая строка ехала.
        В mini (шаг 78) кнопка не показывается никогда, а checked можно не трогать:
        режим — собственность тега и восстанавливается при выходе из mini.
        """
        if self._mini_mode:
            self.manual_sort_button.hide()
            self._refresh_second_row_geometry()
            return
        key = self.track_list.tag_filter
        if key is None:
            self.manual_sort_button.hide()
            self.manual_sort_button.setChecked(False)  # режим — собственность тега, не памяти
            self._refresh_second_row_geometry()
            return
        enabled = self._library.is_manual_sort(key)
        self.manual_sort_button.setChecked(enabled)
        self._update_manual_sort_tooltip()
        self.manual_sort_button.show()
        self._refresh_second_row_geometry()

    def _on_manual_sort_toggled(self, checked: bool) -> None:
        """Клик по «Sort»: переключает режим в library.json и пересобирает список с сохранением
        прокрутки. Изменения нет (set_manual_sort вернул False) — populate не зовём."""
        key = self.track_list.tag_filter
        if key is None:
            return
        changed = self._library.set_manual_sort(key, checked)
        if changed:
            self.track_list.populate(preserve_scroll=True)
        self._sync_manual_sort_button()

    def toggle_manual_sort(self) -> None:
        """Публичный вход по горячей клавише Y: переключить ручную сортировку
        открытой теговой вкладки тем же путём, что клик по «Sort».

        Вне теговой вкладки (обычная/Очередь/Архив) — no-op. В mini кнопка «Sort»
        скрыта, но режим — собственность тега: данные переключаются, кнопка не
        показывается.
        """
        key = self.track_list.tag_filter
        if key is None:
            return
        self._on_manual_sort_toggled(not self._library.is_manual_sort(key))

    # --- Действия списка/футера по горячим клавишам (шаг 127) ---

    def run_list_action(self, action_id: str) -> None:
        """Публичный вход list_* действий: делегирует списку треков."""
        if not isinstance(action_id, str):
            return
        self.track_list.run_list_action(action_id)

    def run_footer_action(self, action_id: str) -> None:
        """Публичный вход footer_* действий поверх существующих кнопок/методов футера."""
        if not isinstance(action_id, str):
            return
        if self._mini_mode and action_id in (
            "footer_edit_tags",
            "footer_hide_track",
            "footer_archive_track",
        ):
            return
        if not self.track_list.selected_track_ids():
            return
        if action_id == "footer_move_up":
            self.track_list.move_selected_tracks(-1)
        elif action_id == "footer_move_down":
            self.track_list.move_selected_tracks(1)
        elif action_id == "footer_add_queue":
            if self.track_list.view_mode == "queue":
                self._on_footer_remove_queue()
            else:
                self._on_footer_add_queue()
        elif action_id == "footer_add_queue_next":
            if self.track_list.view_mode == "queue":
                self._on_footer_move_queue_next()
            else:
                self._on_footer_add_queue_next()
        elif action_id == "footer_edit_tags":
            self._on_footer_edit_tags()
        elif action_id == "footer_hide_track":
            if self.track_list.view_mode == "archive":
                self._on_footer_delete()
            else:
                self._on_footer_hide()
        elif action_id == "footer_archive_track":
            self._on_footer_archive()

    # --- Loop+Shuffle (шаг 99) ---

    def set_loop_shuffle_enabled(self, enabled: bool) -> None:
        """Программно приводит Loop/Shuffle к режиму Loop+Shuffle (или снимает его).

        enabled=True: включает режим (как ПКМ по Loop) — обе кнопки checked,
        эмитит playlistLoopToggled(True) и loopShuffleToggled(True); в активном режиме no-op.
        enabled=False при активном режиме: снимает Loop и Shuffle (как клик по Loop off),
        эмитит playlistLoopToggled(False) и loopShuffleToggled(False); вне режима no-op.
        """
        enabled = bool(enabled)
        if enabled:
            if self._loop_shuffle_enabled:
                return
            self._loop_shuffle_enabled = True
            for button in (self.playlist_loop_button, self.shuffle_button):
                button.blockSignals(True)
                button.setChecked(True)
                button.blockSignals(False)
            self.playlistLoopToggled.emit(True)
            self.loopShuffleToggled.emit(True)
            return
        if not self._loop_shuffle_enabled:
            return
        self._loop_shuffle_enabled = False
        for button in (self.playlist_loop_button, self.shuffle_button):
            button.blockSignals(True)
            button.setChecked(False)
            button.blockSignals(False)
        self.playlistLoopToggled.emit(False)
        self.loopShuffleToggled.emit(False)

    def _on_playlist_loop_right_clicked(self) -> None:
        """ПКМ по Loop: включает режим Loop+Shuffle (идемпотентно, без дублей сигналов)."""
        self.set_loop_shuffle_enabled(True)

    def shuffle_playlist(self) -> None:
        """Публичный вход по горячей клавише X: то же, что клик по «Перемешать».

        В режиме Loop+Shuffle снимает только режим (Loop остаётся), вне режима —
        разовая перемешка очереди видимым составом без фиксации checked.
        """
        self.shuffle_button.click()

    def toggle_playlist_loop(self) -> None:
        """Публичный вход по горячей клавише Z: то же, что клик по «Цикл Плейлиста».

        Включает/выключает цикл плейлиста; снятие активного Loop+Shuffle снимает
        и Shuffle, как обычный клик по Loop.
        """
        self.playlist_loop_button.click()

    def _on_playlist_loop_clicked(self, checked: bool) -> None:
        """Клик по Loop: шлёт playlistLoopToggled; снятие Loop сбрасывает и Shuffle."""
        checked = bool(checked)
        self.playlistLoopToggled.emit(checked)
        if not checked and self._loop_shuffle_enabled:
            self._loop_shuffle_enabled = False
            self.shuffle_button.blockSignals(True)
            self.shuffle_button.setChecked(False)
            self.shuffle_button.blockSignals(False)
            self.loopShuffleToggled.emit(False)

    def _on_shuffle_clicked(self, checked: bool) -> None:
        """Клик по Shuffle: в режиме Loop+Shuffle снимает только режим (Loop остаётся),
        вне режима — прежняя разовая перемешка без фиксации checked."""
        if self._loop_shuffle_enabled:
            if not checked:
                self._loop_shuffle_enabled = False
                self.loopShuffleToggled.emit(False)
            return
        self.shuffle_button.blockSignals(True)
        self.shuffle_button.setChecked(False)
        self.shuffle_button.blockSignals(False)
        self.shuffleRequested.emit()

    def _on_footer_remove_queue(self) -> None:
        """«Из Очереди» из футера: панель ничего не мутирует — список эмитит индексы строк,
        решение и воспроизведение остаются за MainWindow."""
        self.track_list.remove_selected_from_queue()

    def _on_footer_delete(self) -> None:
        """«Удалить» из футера Архива: удаляет выделенные треки из библиотеки одним save()
        (как ПКМ→«Удалить» в Архиве). Файлы на диске НЕ трогаются.

        После успешного remove_tracks у каждого удалённого трека чистится ТОЛЬКО его
        автоматическая обложка (manifest Covers/.auto_covers.json); ручная обложка и
        обложка другого трека с тем же stem (protected_stems) не трогаются. Если
        remove_tracks бросил — cleanup не выполняется.
        """
        ids = self.track_list.selected_track_ids()
        if not ids:
            return
        # до удаления: пути и заголовки нужны для поиска автоматических обложек
        removed = [
            track
            for track in (self._library.get(track_id) for track_id in ids)
            if track is not None
        ]
        try:
            self._library.remove_tracks(ids)
        except (KeyError, ValueError):
            return
        # обложку другого трека с тем же stem файла не трогаем (после удаления)
        protected_stems = {
            cover_stem_keys(t.path, t.display_title)[0].casefold()
            for t in self._library.tracks()
            if cover_stem_keys(t.path, t.display_title)
        }
        for track in removed:
            delete_auto_cover_for_track(
                track.path, track.display_title, protected_stems
            )
        # очередь могла уменьшиться (удалённые треки выброшены из неё) — метка «x/y»
        self.queueCompositionChanged.emit()
        self.track_list.populate(preserve_scroll=True)

    def _on_footer_add_queue(self) -> None:
        ids = self.track_list.selected_track_ids()
        if not ids:
            return
        try:
            changed = self._library.move_to_queue_end_many(ids)
        except (KeyError, ValueError):
            return
        if changed:
            # состав очереди реально изменился — пересчитать метку «x/y» на панели
            self.queueCompositionChanged.emit()
            self.queueTrackAdded.emit()
        if self.track_list.shows_queue():
            self.track_list.populate(preserve_scroll=True)  # порядок в Queue мог измениться
        # в остальных вкладках визуально ничего не поменялось — populate не нужен

    def _on_footer_add_queue_next(self) -> None:
        """ПКМ по «В Очередь» вне Queue: выбранные id — сразу после активной записи.

        Панель ничего не мутирует и не знает про активную запись: собирает id выделения
        (уникальные, в визуальном порядке) и эмитит queueAddNextManyRequested — якорь,
        фильтрацию и save() делает MainWindow.
        """
        ids = self.track_list.selected_track_ids()
        if not ids:
            return
        self.queueAddNextManyRequested.emit(ids)

    def _on_footer_move_queue_next(self) -> None:
        """ПКМ по первой batch-кнопке в Queue: список сам эмитит реальные индексы строк,
        решение и воспроизведение остаются за MainWindow."""
        self.track_list.move_selected_from_queue_next()

    def _on_footer_hide(self) -> None:
        """Тумблер «Скрыть»/«Из Скрытых»: если ВСЕ выделенные скрыты — снимаем флаг
        (Из Скрытых), иначе — ставим hidden=True всем (уже скрытым — идемпотентно,
        set_hidden_many их не трогает, save один раз на реальное изменение)."""
        ids = self.track_list.selected_track_ids()
        if not ids:
            return
        tracks = [self._library.get(tid) for tid in ids]
        tracks = [t for t in tracks if t is not None]
        if not tracks:
            return
        all_hidden = all(t.hidden for t in tracks)
        target_hidden = not all_hidden  # все скрыты → снимаем; иначе → ставим True
        try:
            self._library.set_hidden_many(ids, target_hidden)
        except (KeyError, ValueError):
            return
        self.track_list.populate(preserve_scroll=True)


    def _on_footer_archive(self) -> None:
        """Тумблер «В Архив»/«Из Архива»: если ВСЕ выделенные в Архиве — возвращаем
        их в All Tracks (restore_tracks, один save), иначе — архивируем
        (archive_tracks, уже архивные пропускаются — один save)."""
        ids = self.track_list.selected_track_ids()
        if not ids:
            return
        tracks = [self._library.get(tid) for tid in ids]
        tracks = [t for t in tracks if t is not None]
        if not tracks:
            return
        all_archived = all(t.section == "archive" for t in tracks)
        try:
            if all_archived:
                self._library.restore_tracks(ids)
            else:
                self._library.archive_tracks(ids)
        except (KeyError, ValueError):
            return
        self.track_list.populate(preserve_scroll=True)


    def _on_footer_edit_tags(self) -> None:
        ids = self.track_list.selected_track_ids()
        if not ids:
            return
        popup = self._ensure_track_tags_popup()
        anchor = self.footer.edit_tags_button.mapToGlobal(QPoint(0, 0))
        popup.open_for_many(ids, anchor)

    def _on_multi_track_tags_changed(self, track_ids: list[str]) -> None:
        """Batch-правка тегов: пересобрать список (чипы, тег-вкладки, No Tags) и
        попросить MainWindow обновить now playing для каждого затронутого id.
        Скролл сохраняется: назначение тегов — не смена вкладки."""
        self.track_list.populate(preserve_scroll=True)
        for tid in track_ids:
            self.trackMetaChanged.emit(tid)

    def _refresh_tag_buttons(self) -> None:
        """Пересобирает кнопки тегов в скролл-области (перед archive) по текущему хранилищу.

        Горизонтальный скролл ряда сохраняется: пересборка (в том числе из
        `TrackTagsPopup.tagsChanged` при простом открытии окна тегов трека) не должна
        отбрасывать ряд к началу. setValue клампится сам, если тегов стало меньше.
        """
        scroll_value = self.tags_scroll.horizontalScrollBar().value()
        for button in self._tag_buttons.values():
            self.content_layout.removeWidget(button)
            button.deleteLater()
        self._tag_buttons.clear()
        for i, tag in enumerate(self._tags_store.tags()):
            button = TagButton(tag)
            button.clicked.connect(
                lambda checked=False, tag_name=tag.name: self._on_tag_button_clicked(tag_name)
            )
            self.content_layout.insertWidget(i, button)  # перед archive_button
            self._tag_buttons[tag.name] = button
        self.content_layout.activate()
        self.tags_scroll.horizontalScrollBar().setValue(scroll_value)


    def _user_tag_names(self) -> list[str]:
        """Имена только пользовательских тегов в порядке ряда/хранилища."""
        return [
            tag.name for tag in self._tags_store.tags() if tag.name != NO_TAG_NAME
        ]

    def _center_tag_button(self, tag_name: str) -> None:
        button = self._tag_buttons.get(tag_name)
        if button is None:
            return
        self.tags_scroll.center_on_widget(button)

    def _on_track_view_mode_changed(self, *_args) -> None:
        """Любое открытие теговой вкладки (в т.ч. не через кнопку) запоминает тег
        и центрирует его кнопку; No Tags/All/Queue/Архив память не трогают."""
        tag_name = self.track_list.tag_filter
        if tag_name is None or tag_name == NO_TAG_NAME:
            return
        if tag_name not in self._user_tag_names():
            return
        self._last_tag_name = tag_name
        self._center_tag_button(tag_name)

    def open_tag(self, tag_name: str) -> None:
        """Публичный вход: открыть пользовательский тег, запомнить в сессии и
        отцентрировать его кнопку в ряду. Неизвестный/системный тег — no-op."""
        names = self._user_tag_names()
        if tag_name == NO_TAG_NAME or tag_name not in names:
            return
        self.track_list.set_tag_filter(tag_name)
        self._last_tag_name = tag_name
        self._center_tag_button(tag_name)

    def select_next_tag(self) -> None:
        """Shift→: следующий пользовательский тег по порядку ряда с циклом.

        Нет запомненного/его нет в списке — первый; иначе следующий после него.
        """
        self._switch_tag(1)

    def select_previous_tag(self) -> None:
        """Shift←: предыдущий пользовательский тег по порядку ряда с циклом.

        Нет запомненного/его нет в списке — последний; иначе предыдущий.
        """
        self._switch_tag(-1)

    def _switch_tag(self, step: int) -> None:
        names = self._user_tag_names()
        if not names:
            return
        last = self._last_tag_name
        if last in names:
            index = names.index(last)
            target = names[(index + step) % len(names)]
        else:
            target = names[0] if step > 0 else names[-1]
        self.open_tag(target)

    def _on_tag_move_requested(self, tag_name: str, target_index: int) -> None:
        """Тег перетащен на новую позицию: сохраняем порядок и пересобираем кнопки.

        tagsStoreChanged/trackMetaChanged НЕ эмитим: перестановка не меняет чипы
        now playing (они идут по track.tags) и не трогает треки.
        """
        if self._tags_store.move_tag(tag_name, target_index):
            self._refresh_tag_buttons()


    def open_tags_popup(self) -> None:
        """Публичный вход по горячей клавише T: открыть попап тегов как клик по Tags.

        В mini кнопка Tags скрыта: якорем служит видимая панель управления, а если
        она погашена вертикальным коллапсом — сама панель. В обычном окне якорь
        прежний (tagsButton), поведение не меняется.
        """
        if self._mini_mode:
            anchor = self.controls_area if self.controls_area.isVisible() else self
        else:
            anchor = self.tagsButton
        self._open_tags_popup(anchor)

    def _open_tags_popup(self, anchor: QWidget | None = None) -> None:
        if self._tags_popup is None:
            self._tags_popup = TagsPopup(self._library, self._tags_store, parent=self.window())
            self._tags_popup.tagsChanged.connect(self._on_tags_changed)
            self._tags_popup.tagDeleted.connect(self._on_tag_deleted)
            # переименование: каскад по библиотеке уже сделан в TagsPopup, панели нужно
            # перевести открытую тег-вкладку на новое имя
            self._tags_popup.tagRenamed.connect(self._on_tag_renamed)
        self._tags_popup.open_below(anchor if anchor is not None else self.tagsButton)

    def _on_order_applied(self) -> None:
        self.track_list.populate()
        self._refresh_tag_buttons()      # импорт мог досоздать теги и сменить их цвета
        self._sync_manual_sort_button()  # v3-импорт мог заменить ручное состояние открытого тега
        # цвета существующих тегов могли измениться — чипы now playing обязаны перекраситься
        self.tagsStoreChanged.emit()

    def _on_tag_button_clicked(self, tag_name: str) -> None:
        """Показывает теговую вкладку — копию треков All Tracks и Архива с этим тегом.
        Тумблера нет: повторный клик переустанавливает тот же фильтр, возврат — кнопкой all tracks.
        Клик мышью идёт общим путём open_tag: фильтр, сессионная память, центрирование."""
        self.open_tag(tag_name)

    def _ensure_track_tags_popup(self) -> TrackTagsPopup:
        """Лениво создаёт окно тегов трека (один инстанс на панель) и подключает его сигналы."""
        if self._track_tags_popup is None:
            self._track_tags_popup = TrackTagsPopup(self._library, self._tags_store, parent=self.window())
            # добавление/удаление тега из окна трека должно пересобирать кнопки тегов панели
            self._track_tags_popup.tagsChanged.connect(self._refresh_tag_buttons)
            # назначение/снятие тега у трека: чипы строки, состав открытой вкладки, No Tags
            self._track_tags_popup.trackTagsChanged.connect(self._on_track_tags_changed)
            self._track_tags_popup.multiTrackTagsChanged.connect(self._on_multi_track_tags_changed)
            # каскадное удаление тега: чистка вкладки, списка и now playing
            self._track_tags_popup.tagDeleted.connect(self._on_tag_deleted)
            # переименование из окна тегов трека: у этого попапа tagsChanged подключён
            # только к кнопкам, поэтому список и now playing обновляет отдельный слот
            self._track_tags_popup.tagRenamed.connect(self._on_track_tag_renamed)
        return self._track_tags_popup

    def _open_track_tags_popup(self, track_id: str, anchor_global: QPoint) -> None:
        """Открывает окно тегов трека в точке двойного клика по строке тегов в списке."""
        self._ensure_track_tags_popup().open_at(track_id, anchor_global)

# --- Публичный вход для двойного клика по строке тегов в now playing (единственный экземпляр попапа) ---

    def open_track_tags_at(self, track_id: str, anchor_global: QPoint) -> None:
        """Публичный вход из now playing (двойной клик по строке тегов): открывает окно
        тегов трека в глобальной точке клика, переиспользуя единственный экземпляр
        TrackTagsPopup."""
        if not track_id:
            return
        self._ensure_track_tags_popup().open_at(track_id, anchor_global)

    def _on_track_tags_changed(self, track_id: str) -> None:
        """Теги трека изменены: пересобираем список (чипы, теговая вкладка, No Tags) и
        сообщаем MainWindow — он обновит чипы now playing, если трек играет.
        Скролл сохраняется: список не должен прыгать в начало."""
        self.track_list.populate(preserve_scroll=True)
        self.trackMetaChanged.emit(track_id)

    def _on_track_meta_changed(self, track_id: str) -> None:
        """Название/описание сохранены: точечно обновляем строки (без пересборки списка,
        прокрутка сохраняется) и сообщаем MainWindow про now playing."""
        track = self._library.get(track_id)
        if track is None:
            return
        self.track_list.update_track_meta(track_id, track.display_title, track.description)
        self.trackMetaChanged.emit(track_id)

    def refresh_track_meta(self, track_id: str) -> None:
        """Публичный вход: метаданные трека сохранены (inline-правка из now playing).

        Панель точечно обновляет живые строки списка и эмитит trackMetaChanged —
        существующий слот окна обновит инфо-блок now playing.
        """
        self._on_track_meta_changed(track_id)

    def _on_tag_renamed(self, old_name: str, new_name: str) -> None:
        """Тег переименован; ссылки у треков, tag_positions и _manual_sort уже перенесены
        в Library.rename_tag_in_all (каскад запускает TagsPopup).

        Кнопки тегов, список и чипы now playing пересобраны раньше — сигналом tagsChanged
        из populate() попапа. Здесь только открытая теговая вкладка: если она была на
        старом имени, остаётся открытой, но уже под новым. set_tag_filter сам эмитит
        viewModeChanged → _sync_footer_mode → _sync_manual_sort_button, поэтому «Sort»
        переключается на новое имя без отдельных вызовов.
        """
        if self._last_tag_name == old_name:
            self._last_tag_name = new_name
        if self.track_list.tag_filter == old_name:
            self.track_list.set_tag_filter(new_name)

    def _on_track_tag_renamed(self, old_name: str, new_name: str) -> None:
        """Переименование тега из окна тегов трека (кнопка строки/now playing).

        У `TrackTagsPopup` сигнал `tagsChanged` подключён только к `_refresh_tag_buttons`
        (чтобы простое открытие окна не пересобирало список), поэтому `tagsChanged` из
        `populate()` НЕ обновляет строки и чипы. Здесь панель сама пересобирает список
        (чипы тегов у треков) и эмитит `tagsStoreChanged` — MainWindow обновит now playing.
        Открытая тег-вкладка, как и в основном попапе, переезжает на новое имя.
        """
        if self._last_tag_name == old_name:
            self._last_tag_name = new_name
        if self.track_list.tag_filter == old_name:
            self.track_list.set_tag_filter(new_name)
        else:
            self.track_list.populate(preserve_scroll=True)
        self.tagsStoreChanged.emit()

    def _on_tag_deleted(self, tag_name: str) -> None:
        """Тег удалён глобально. Переключение вкладки, если она была открыта на удалённом теге.
        Пересборка списка и обновление now playing происходят в _on_tags_changed."""
        if self._last_tag_name == tag_name:
            self._last_tag_name = None
        if self.track_list.tag_filter == tag_name:
            self.track_list.set_section("all")

    def _on_tags_changed(self) -> None:
        """Изменен глобальный список тегов (добавление, переименование, смена цвета).
        Обновляем кнопки на панели, пересобираем список треков (сохраняя вертикальный
        скролл — состав вкладки мог не поменяться) и сообщаем MainWindow, чтобы он
        обновил чипы в Now Playing."""
        self._refresh_tag_buttons()
        self.track_list.populate(preserve_scroll=True)
        self.tagsStoreChanged.emit()

