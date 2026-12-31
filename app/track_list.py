"""Панель списка треков с приёмом файлов перетаскиванием."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QMimeData,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QCursor,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QMouseEvent,
    QPainter,
    QPixmap,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.cover_art import cover_stem_keys, delete_auto_cover_for_track
from app.cover_loader import CoverLoader
from app.file_reveal import reveal_file
from app.inline_edit import InlineEdit
from app.localization import language_signals, tr
from app.right_click_button import RightClickButton
from app.settings import (
    DEFAULT_SCROLL_SPEED_1,
    DEFAULT_SCROLL_SPEED_2,
    DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR,
    DEFAULT_TAG_GROUP_SIZE,
    DEFAULT_TRACK_LIST_WHEEL_SPEED,
    MAX_SCROLL_SPEED,
    MAX_TAG_GROUP_SIZE,
    MIN_SCROLL_SPEED,
    MIN_TAG_GROUP_SIZE,
)
from app.storage import NO_TAG_NAME, QUEUE_SECTION, SECTIONS, Library, TrackRecord
from app.tag_row import TagButton
from app.tags_storage import TagRecord, TagsStore
from app.theme import current_hover_color
from app.track_actions_popup import TrackActionsPopup

ROW_HEIGHT = 63
ROW_GAP = 5                                # видимый зазор между треками (прозрачный хвост элемента)
ROW_INFO_RIGHT_MARGIN = 3                  # правый отступ инфоколонки строки от скроллбара
TRACK_ITEM_HEIGHT = ROW_HEIGHT + ROW_GAP
# Ленивая материализация строк: живые TrackRowWidget существуют только в окне видимости
# (видимые строки + запас сверху/снизу), остальные — только QListWidgetItem с sizeHint.
MATERIALIZE_MARGIN_ROWS = 8     # запас строк сверху/снизу от видимой области
MATERIALIZE_MIN_ROWS = 24       # сколько строк создать, пока viewport ещё нулевой (до первого показа)
# Период опроса позиции курсора: 30 мс ≈ 33 Гц — визуально незаметно, нагрузка ничтожна
# (QCursor.pos() + itemAt()), тем более что таймер работает только у видимого списка.
HOVER_SYNC_INTERVAL_MS = 30
ROW_NUMBER_WIDTH = 45      # блок номера трека, на всю высоту строки (63)
COVER_WIDTH = 112          # блок обложки 112×63 (высота = ROW_HEIGHT)
COVER_BUTTON_SIZE = 30     # кнопки на обложке (3 шт.)
COVER_BUTTON_SPACING = 5   # зазор между кнопками обложки (заглушка, 75+2×5=85 из 112)
COVER_TO_INFO_GAP = 10     # отступ обложка → информация
TITLE_LINE_HEIGHT = 18     # строка 1: название
INFO_LINE_HEIGHT = 18      # строка 2: длительность + описание (пока пустая)
INFO_PARTS_SPACING = 6     # отступ между длительностью и описанием
TAGS_LINE_HEIGHT = 15      # строка 3: теги
TAG_CHIP_SPACING = 10      # зазор между тегами — как на панели (content_layout панели = 10)
INDICATOR_ZONE_HEIGHT = 33                 # видимая высота зазора при наведении между треками
INDICATOR_ITEM_HEIGHT = INDICATOR_ZONE_HEIGHT - ROW_GAP   # 28: высота вставляемой строки-индикатора
INSERT_BAR_WIDTH = 434
INSERT_BAR_HEIGHT = 3
# Полоска центрируется в 33-пиксельной зоне; над индикатором может лежать 5-пиксельный хвост верхнего трека
INDICATOR_BAR_TOP = (INDICATOR_ZONE_HEIGHT - INSERT_BAR_HEIGHT) // 2 - ROW_GAP   # 10 — между треками
INDICATOR_BAR_TOP_AT_START = (INDICATOR_ZONE_HEIGHT - INSERT_BAR_HEIGHT) // 2    # 15 — над первым треком
APPEND_ZONE_WIDTH = 400
APPEND_ZONE_HEIGHT = 60
APPEND_ZONE_BOTTOM_OFFSET = 70             # зона поднята над нижним краем viewport, чтобы не накрывать последние строки
HIDDEN_ROW_OPACITY = 0.5                   # затемнение строки скрытого трека в обычном All Tracks
# Стрелки прокрутки к активному треку (дети TrackListWidget, не viewport)
SCROLL_INDICATOR_SIZE = 30            # сторона квадрата-стрелки, px
SCROLL_INDICATOR_LEFT_OFFSET = 86     # отступ от левой границы viewport, px
SCROLL_INDICATOR_TOP_OFFSET = 30      # отступ от верха viewport (верхняя) / от низа viewport (нижняя), px
SCROLL_INDICATOR_HOVER_OPACITY = 0.5  # полупрозрачность стрелки при наведении (1.0 — без изменений)
SCROLL_INDICATOR_ANIMATION_MS = 250   # длительность плавной прокрутки по клику на стрелку, мс

TRACK_MIME_TYPE = "application/x-trenfopeus-track-id"  # mime внутреннего перетаскивания строки трека
# mime перетаскивания строки в Queue: несёт ИНДЕКС очереди десятичной строкой UTF-8, а не id —
# в Queue один и тот же id может стоять в нескольких строках, позиция однозначна
QUEUE_MIME_TYPE = "application/x-trenfopeus-queue-index"
# mime ГРУППОВОГО переноса выделения: UTF-8 JSON {"version": 1, "kind": "tracks"|"queue",
# "values": [...]}; values идут в визуальном порядке сверху вниз — в Queue это индексы
# очереди, в остальных вкладках id треков. Одиночный перенос этот mime НЕ использует
SELECTION_MIME_TYPE = "application/x-trenfopeus-selection"
INTERNAL_DRAG_RIGHT_OFFSET_PX = 45          # картинка строки при внутреннем drag смещена на 45 px правее курсора

# Drag-автопрокрутка списка: две скоростные зоны у верхнего/нижнего края viewport.
# Геометрия зон и период таймера — литералы ниже; сами скорости (px за тик) литералами
# НЕ являются: значения по умолчанию и хранение — app/settings.py, в рантайме
# они лежат в полях _auto_scroll_speed_1/_auto_scroll_speed_2 и меняются из popup панели.
# Зона 2 (H2) лежит ВНУТРИ зоны 1 (H1) и начинается от самого края; остаток H1−H2 — скорость 1.
AUTO_SCROLL_ZONE_HEIGHT_1_PX = 200   # высота внешней зоны (скорость 1) от края viewport, px; внутри неё лежит зона 2
AUTO_SCROLL_ZONE_HEIGHT_2_PX = 100   # высота внутренней зоны (скорость 2) от самого края, px; остаток H1−H2 — скорость 1
AUTO_SCROLL_INTERVAL_MS = 100   # период таймера автопрокрутки во время drag, мс

ALLOWED_EXTENSIONS = frozenset({
    # аудио
    ".mp3", ".wav", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wma",
    # видео (клипы)
    ".mp4", ".mkv", ".avi", ".webm", ".mov", ".m4v",
})

# Заглушки пустого списка (шаг 71): показываются ТОЛЬКО при count() == 0, текст
# выбирается по приоритету поиск → тег/No Tag → секция. Тексты — через tr() по ключам
# track_list.empty.* (актуальный язык берётся в момент показа/смены языка).
EMPTY_PLACEHOLDER_MARGIN = 10   # отступ заглушки от краёв viewport (по 10 px с каждой стороны)
EMPTY_PLACEHOLDER_MIN_WIDTH = 100

class _ScrollIndicatorButton(QPushButton):
    """Квадратная кнопка-стрелка «прокрутить к активному треку».

    Живёт ребёнком TrackListWidget (не viewport) — не уезжает при скролле, позиция
    пересчитывается только при resize/активном треке. Полупрозрачность при наведении
    делается QGraphicsOpacityEffect: в QSS полупрозрачность @cS-activeButton недоступна.
    Своих сигналов нет: внешний код коннектится на стандартный QPushButton.clicked.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(SCROLL_INDICATOR_SIZE, SCROLL_INDICATOR_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        effect = QGraphicsOpacityEffect(self)
        effect.setOpacity(1.0)
        self.setGraphicsEffect(effect)
        self._effect = effect

    def enterEvent(self, event) -> None:
        self._effect.setOpacity(SCROLL_INDICATOR_HOVER_OPACITY)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._effect.setOpacity(1.0)
        super().leaveEvent(event)


@dataclass(frozen=True)
class TagGroupMark:
    """Отметка группы подряд идущих строк с одним тегом на вертикальном скроллбаре.

    slot_index — номер колонки (дорожки), slot_count — число колонок в компоненте
    пересечения по вертикали; колонки делят ширину скроллбара поровну.
    """

    start_row: int
    end_row: int          # exclusive
    tag_name: str
    color: str            # "#RRGGBB" из TagRecord.bg_color
    slot_index: int = 0
    slot_count: int = 1


def compute_tag_group_marks(
    row_tags: Sequence[Sequence[str]],
    tag_colors: Mapping[str, str],
    group_size: int,
) -> list[TagGroupMark]:
    """Считает отметки групп тегов по строкам текущего состава списка.

    Для каждого тега из tag_colors (порядок сохраняется) ищутся максимальные
    серии подряд идущих строк, где тег входит в теги строки, длиной >= group_size.
    Серии, пересекающиеся по вертикали (общие строки), разбиваются на компоненты
    пересечения; внутри компоненты серии раскладываются по минимальному числу
    колонок (slot_index из slot_count) и делят ширину скроллбара поровну.
    Непересекающиеся компоненты получают slot_count=1. Неизвестные имена тегов
    в строках игнорируются.
    """
    if not row_tags or not tag_colors:
        return []
    try:
        size = max(1, int(group_size))
    except (TypeError, ValueError):
        size = 1
    runs: list[tuple[int, int, str, str, int]] = []
    order = 0
    for tag_name, color in tag_colors.items():
        if not isinstance(tag_name, str) or not tag_name:
            continue
        if not isinstance(color, str) or not color:
            continue
        start: int | None = None
        for index, tags in enumerate(row_tags):
            if tag_name in tags:
                if start is None:
                    start = index
            elif start is not None:
                if index - start >= size:
                    runs.append((start, index, tag_name, color, order))
                    order += 1
                start = None
        if start is not None and len(row_tags) - start >= size:
            runs.append((start, len(row_tags), tag_name, color, order))
            order += 1
    runs.sort(key=lambda run: (run[0], run[1], run[4]))

    marks: list[TagGroupMark] = []
    index = 0
    while index < len(runs):
        component: list[tuple[int, int, str, str, int]] = []
        max_end = -1
        while index < len(runs):
            run = runs[index]
            if component and run[0] >= max_end:
                break
            component.append(run)
            if run[1] > max_end:
                max_end = run[1]
            index += 1

        lane_ends: list[int] = []
        lanes: list[int] = []
        for run in component:
            start_row, end_row = run[0], run[1]
            lane = next(
                (i for i, lane_end in enumerate(lane_ends) if lane_end <= start_row),
                len(lane_ends),
            )
            if lane == len(lane_ends):
                lane_ends.append(end_row)
            else:
                lane_ends[lane] = end_row
            lanes.append(lane)
        slot_count = len(lane_ends)
        for run, slot_index in zip(component, lanes):
            start_row, end_row, tag_name, color, _ = run
            marks.append(
                TagGroupMark(
                    start_row=start_row,
                    end_row=end_row,
                    tag_name=tag_name,
                    color=color,
                    slot_index=slot_index,
                    slot_count=slot_count,
                )
            )
    marks.sort(key=lambda mark: (mark.start_row, mark.end_row, mark.slot_index))
    return marks


class TrackScrollBar(QScrollBar):
    """Вертикальный скроллбар списка треков с отметками групп тегов на фоне.

    Отметки цветом bg_color тега рисуются под ползунком на всю ширину
    скроллбара, затем super() рисует прозрачную дорожку и скруглённый ползунок
    поверх них. Каждая марка занимает свою колонку (slot_index из slot_count)
    в компоненте пересечения. Цвета/размеры берутся из
    TrackListWidget.tag_group_marks() в момент отрисовки.
    """

    def __init__(self, owner: "TrackListWidget") -> None:
        super().__init__(Qt.Orientation.Vertical, owner)
        self._owner = owner

    def paintEvent(self, event) -> None:
        owner = self._owner
        if owner is not None:
            marks = owner.tag_group_marks()
            total_rows = len(owner._visible_row_tags)
            width, height = self.width(), self.height()
            if marks and total_rows > 0 and width > 0 and height > 0:
                painter = QPainter(self)
                for mark in marks:
                    color = QColor(mark.color)
                    if not color.isValid():
                        continue
                    top = mark.start_row * height // total_rows
                    bottom = mark.end_row * height // total_rows
                    if bottom <= top:
                        bottom = min(height, top + 1)
                    if top >= height:
                        continue
                    count = max(1, mark.slot_count)
                    left = width * mark.slot_index // count
                    right = width * (mark.slot_index + 1) // count
                    if right <= left:
                        continue
                    painter.fillRect(QRect(left, top, right - left, bottom - top), color)
                painter.end()
        super().paintEvent(event)


class TrackListWidget(QListWidget):
    """Список треков одной секции ('all' | 'archive'), вкладки Queue, теговой вкладки
    (фильтр по тегу) или вкладки No Tags (треки All Tracks без тегов), с приёмом
    медиафайлов drag&drop."""

    # track_id, глобальная точка двойного клика по строке тегов
    rowTagsRequested = pyqtSignal(str, QPoint)
    # id трека: название/описание сохранены inline-редактором строки (шаг 71) —
    # панель точечно обновляет живые строки и сообщает окну про now playing
    trackMetaEdited = pyqtSignal(str)
    # track_id + номер строки (1-based): клик «Включить трек» на обложке строки (любая вкладка)
    trackPlayRequested = pyqtSignal(str, int)
    # track_id + номер строки (1-based): клик «Плейлист отсюда» — очередь перезаписывается
    # видимым содержимым вкладки
    trackPlaylistRequested = pyqtSignal(str, int)
    # индекс очереди: клик «Убрать из Очереди» на обложке строки вкладки Queue
    queueRemoveRequested = pyqtSignal(int)
    # пакетное «Убрать из Очереди» из футера: реальные индексы строк по возрастанию, без дублей
    queueRemoveManyRequested = pyqtSignal(list)
    # ПКМ по «Добавить в Очередь» на обложке строки (любая вкладка, кроме Queue):
    # track_id — вставить сразу после активной записи очереди
    queueNextRequested = pyqtSignal(str)
    # ПКМ по «Убрать из Очереди» на обложке строки Queue: индекс этой строки —
    # переместить её сразу после активной записи (id может дублироваться)
    queueMoveNextRequested = pyqtSignal(int)
    # ПКМ по первой batch-кнопке футера в Queue: индексы выделенных строк по возрастанию —
    # переместить их блок сразу после активной записи
    queueMoveNextManyRequested = pyqtSignal(list)
    # режим открытой вкладки для футера: "default" | "queue" | "archive"
    viewModeChanged = pyqtSignal(str)
    # (source, new_index): строка Queue переставлена — MainWindow пересчитывает _queue_index
    queueReordered = pyqtSignal(int, int)
    # (старые индексы выделенных строк по возрастанию, позиция после изъятия):
    # групповой перенос блока в Queue — MainWindow пересчитывает _queue_index
    queueMultiReordered = pyqtSignal(list, int)
    # track_id: длительность неизвестна, нужно фоновое зондирование (duration_probe)
    durationProbeRequested = pyqtSignal(str)
    # видимый состав или длительности изменились — панель пересчитывает футер
    listContentChanged = pyqtSignal()
    # видимый состав или длительности изменились — панель пересчитывает футер
    listContentChanged = pyqtSignal()
    # изменились флаги new/hidden/missing у существующих строк без пересборки списка;
    # футеру нужно пересчитать статус-блок (сводка/счётчик при этом не меняются)
    trackFlagsChanged = pyqtSignal()
    # (выделено, всего видимых) — счётчик/кнопки футера
    selectionChanged = pyqtSignal(int, int)
    # id трека: курсор списка (отдельный от мультивыделения) перешёл на другую строку
    cursorChanged = pyqtSignal(str)
    # Queue: пункт «Скрыть/Из Скрытых» на строке (track_id, queue_index)
    queueHideRequested = pyqtSignal(str, int)
    # Queue: пункт «В Архив» на строке (track_id, queue_index)
    queueArchiveRequested = pyqtSignal(str, int)
    # «Перейти к треку» из ПКМ-попапа при активном поиске: track_id + реальный индекс
    # строки Queue (int) либо None для Archive/default. object обязателен: сигнал несёт None.
    # Панель ловит его сама, наверх (MainWindow) не пробрасывается.
    gotoTrackRequested = pyqtSignal(str, object)
    # состав очереди изменился из самого списка (добавление в очередь/удаление трека):
    # панель пробрасывает сигнал окну, чтобы метка «x/y» пересчиталась сразу
    queueCompositionChanged = pyqtSignal()
    # трек реально добавлен в очередь (ЛКМ/СКМ по строке) — для подсветки счётчика
    queueTrackAdded = pyqtSignal()

    def __init__(
        self,
        library: Library,
        section: str = "all",
        parent=None,
        tags_store: TagsStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.library = library
        self._tags_store = tags_store
        self.section = section
        self._tag_filter: str | None = None   # имя тега теговой вкладки; None — обычная секция
        # Позиции вертикального скроллбара по ключу раздела: у Queue/All/Архива/каждого
        # тега и No Tag своя прокрутка. Только память процесса, в JSON не пишется.
        # Поле обязано существовать до первого populate() в конструкторе.
        self._scroll_positions: dict[str, int] = {}
        # снимок id в порядке отрисовки — «Плейлист отсюда» берёт очередь ровно из него,
        # а не пересчитывает ветки populate() (иначе порядок мог бы разойтись с видимым)
        self._visible_ids: list[str] = []
        self._visible_ids: list[str] = []
        # теги строк текущего состава (в порядке отрисовки, с учётом поиска) — для отметок
        # групп тегов на скроллбаре; обязано существовать до первого populate()
        self._visible_row_tags: list[tuple[str, ...]] = []
        self._search_text: str = ""  # UI-состояние поиска; в JSON не пишется
        # «Перейти к треку» помечает найденный трек флагом new (обводка
        # #trackRowNewBorder) — настройка из settings.json (по умолчанию включена,
        # шаг 72). Меняется set_mark_found_enabled; уже стоящие флаги не снимаются.
        self._mark_found_enabled: bool = True
        # Миниплеер (шаг 78): в mini запрещены inline-правка названия/описания и
        # правка тегов двойным кликом, а ПКМ без поиска меню не открывает.
        self._mini_mode: bool = False
        # Автоскролл активного трека (шаг 78, центрирование — шаг 83): при смене
        # активного трека центрировать его строку во viewport. Меняется
        # set_auto_scroll_active_track (settings.json).
        self._auto_scroll_active_track: bool = True
        self._active_track_id: str | None = None  # id играющего трека: подсветка в любой вкладке
        self.setObjectName("trackList")
        # DropOnly: принимаем внешние дропы, своих строк не тащим; в Qt 6.12 setAcceptDrops(True)
        # принудительно ставит DropOnly, поэтому NoDragDrop с приёмом дропов несовместим.
        # Свои строки переставляются ручным QDrag из mousePressEvent (dragEnabled остаётся False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setAcceptDrops(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        # Кастомный вертикальный скроллбар: сам виджет получает objectName "trackScrollBar",
        # а дорожка (groove) и ползунок (handle) — внутренние сабконтролы QScrollBar, им
        # objectName задать нельзя: они стилизуются в QSS через ::groove и ::handle
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scrollbar = TrackScrollBar(self)
        scrollbar.setObjectName("trackScrollBar")
        self.setVerticalScrollBar(scrollbar)
        # Попиксельная прокрутка: value()/maximum() скроллбара и visualItemRect() меряются
        # в ОДНИХ единицах (px viewport). В режиме ScrollPerItem (по умолчанию) value()/
        # maximum() — строки, а visualItemRect() — px: формула _scroll_to_active смешивала
        # единицы и уезжала в начало/конец списка.
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setViewportMargins(0, 10, 0, 0)
        self._indicator_item: QListWidgetItem | None = None  # вставленная строка-индикатор зоны вставки
        self._target_row: int | None = None                  # реальный индекс вставки из последнего dragMove
        self._drag_active: bool = False          # над списком сейчас принимается drag (files или internal)
        self._drag_kind: str | None = None       # тип активного drag: "files" | "internal"
        self._press_track_id: str | None = None  # трек под ЛКМ в момент нажатия (кандидат на перенос)
        self._press_item: QListWidgetItem | None = None  # сама нажатая строка: в Queue id дублируется
        self._press_pos: QPoint | None = None    # точка нажатия ЛКМ (координаты viewport)
        # выделенные строки — ТОЛЬКО UI-состояние (в library.json не пишется): в Queue один
        # id стоит в нескольких строках, поэтому храним элементы списка, а не id. Множество
        # обязано существовать до первого populate() — populate() его очищает
        self._selected_items: list[QListWidgetItem] = []
        # Курсор списка (шаг 126) — отдельное от _selected_items item-based состояние.
        # _cursor_item — конкретная строка текущего состава (в Queue id дублируется);
        # память сессии (только память процесса, в JSON не пишется): последний выбранный
        # курсором трек и реальный индекс вхождения для Queue. Обязаны существовать до
        # первого populate() в конструкторе.
        self._cursor_item: QListWidgetItem | None = None
        self._cursor_track_id: str | None = None
        self._cursor_queue_index: int | None = None
        self._cursor_overlay_row: TrackRowWidget | None = None
        self._auto_scroll_timer = QTimer(self)
        self._auto_scroll_timer.setInterval(AUTO_SCROLL_INTERVAL_MS)
        self._auto_scroll_timer.timeout.connect(self._auto_scroll_tick)
        # Скорости (px за тик) — не литералы: defaults из app/settings.py, меняются
        # set_auto_scroll_speeds() из popup панели; геометрия зон/период не меняются
        self._auto_scroll_speed_1: int = DEFAULT_SCROLL_SPEED_1
        self._auto_scroll_speed_2: int = DEFAULT_SCROLL_SPEED_2
        # Скорость прокрутки колесом мыши (шаг 106): px за одно деление колеса;
        # меняется set_wheel_scroll_speed() из настроек, читается в wheelEvent
        self._wheel_scroll_speed: int = DEFAULT_TRACK_LIST_WHEEL_SPEED
        # Группы тегов на скроллбаре (шаги 108–109): флаг показа и размер группы из
        # настроек; отметки рисует TrackScrollBar.paintEvent, сеттеры обновляют скроллбар
        self._tag_groups_scrollbar_enabled: bool = (
            DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR
        )
        self._tag_group_size: int = DEFAULT_TAG_GROUP_SIZE
        self._append_zone = self._make_append_zone()
        # Заглушка пустого списка — ребёнок viewport: не уезжает со скроллом, прозрачна
        # для мыши (drag&drop и клики проходят сквозь). Текст и видимость — только
        # через _update_empty_placeholder(); создаётся до первого populate().
        self._empty_placeholder = QLabel(self.viewport())
        self._empty_placeholder.setObjectName("trackListEmptyPlaceholder")
        self._empty_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_placeholder.setWordWrap(True)
        self._empty_placeholder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self._empty_placeholder.hide()
        # QListWidget не пересчитывает ширину item-виджетов при изменении viewport:
        # ловим Resize viewport и растягиваем строки вручную
        self.viewport().installEventFilter(self)
        # Стрелки прокрутки к активному треку — дети TrackListWidget (не viewport):
        # не уезжают при скролле; видимость/позицию пересчитывает _update_scroll_indicators
        self._scroll_up_indicator = _ScrollIndicatorButton(self)
        self._scroll_up_indicator.setObjectName("trackListScrollUpIndicator")
        self._scroll_up_indicator.hide()
        self._scroll_up_indicator.clicked.connect(self._scroll_to_active)
        self._scroll_down_indicator = _ScrollIndicatorButton(self)
        self._scroll_down_indicator.setObjectName("trackListScrollDownIndicator")
        self._scroll_down_indicator.hide()
        self._scroll_down_indicator.clicked.connect(self._scroll_to_active)
        # Плавность прокрутки настраивается SCROLL_INDICATOR_ANIMATION_MS + OutCubic
        self._scroll_animation = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
        self._scroll_animation.setDuration(SCROLL_INDICATOR_ANIMATION_MS)
        self._scroll_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.verticalScrollBar().valueChanged.connect(self._update_scroll_indicators)
        # колесо/программный скролл уводит строку из-под курсора: hover пересчитывается
        # по геометрии на ближайшем тике таймера (или гаснет, если под курсором зазор)
        self.verticalScrollBar().valueChanged.connect(self._sync_hover_to_cursor)
        # прокрутка меняет окно видимости — материализуем вошедшие строки и уничтожаем ушедшие
        self.verticalScrollBar().valueChanged.connect(self._on_scroll_value_changed)
        # ПКМ по строке больше не открывает контекстное меню: попап из двух-четырёх кнопок
        # 30×30 (последняя — «Перейти к треку» — только при активном поиске).
        # Контекст (кто/где) фиксируется в момент открытия — как раньше захватывался
        # в лямбдах пунктов меню; queue_index тоже снимается при открытии.
        self._actions_popup: TrackActionsPopup | None = None
        self._action_scope: str | None = None       # "queue" | "archive" | "default"
        self._action_track_id: str | None = None
        self._action_queue_index: int | None = None
        # Единственный источник истины для hover — геометрия: раз в HOVER_SYNC_INTERVAL_MS
        # берём QCursor.pos(), переводим в координаты viewport и приводим оверлеи к строке
        # под курсором. Сигналов Enter/Leave и «залипших» tooltip здесь нет.
        self._hovered_row: TrackRowWidget | None = None
        self._hover_sync_timer: QTimer = QTimer(self)
        self._hover_sync_timer.setInterval(HOVER_SYNC_INTERVAL_MS)
        self._hover_sync_timer.timeout.connect(self._sync_hover_to_cursor)
        # таймер НЕ запускается в конструкторе: список ещё не показан, старт — в showEvent
        # Реестр ЖИВЫХ строк — единственный владелец для уничтожения. clear()/takeItem()
        # НЕ удаляют item-виджеты: виджет остаётся ребёнком viewport, поэтому строки
        # обязан удалять сам список (hide → removeItemWidget → deleteLater).
        self._rows: list[TrackRowWidget] = []
        # Строки по id: превью приходит по сигналу загрузчика и ставится во ВСЕ строки
        # этого id (в Queue один id стоит в нескольких строках)
        self._rows_by_track_id: dict[str, list[TrackRowWidget]] = {}
        # Отложенная партия превью: begin_batch уходит из критического пути populate(),
        # токен поколения отменяет партии от устаревших пересборок (клики по тегам)
        self._prefetch_tracks: list[TrackRecord] = []
        self._cover_generation: int = 0
        # Загрузчик превью знает только TrackRecord/id: ссылок на строки у него нет —
        # populate() уничтожает строки, и обращение к ним было бы крашем
        self._cover_loader = CoverLoader(self.library, self)
        self._cover_loader.coverReady.connect(self._on_cover_resolved)
        # Живое переключение языка: заглушка, тултипы живых строк, зона добавления.
        # Ни populate(), ни сброса выделения/скролла при смене языка нет.
        language_signals.languageChanged.connect(self._on_language_changed)
        self.populate()

    def _on_language_changed(self, *_args) -> None:
        """Сигнал смены языка: обновление текстов без пересборки списка."""
        self.retranslate()

    def retranslate(self, *_args) -> None:
        """Обновляет переводимые тексты списка на текущем языке.

        Заглушка пустого списка, зона «Добавить в конце плейлиста» и тултипы
        кнопок обложки у всех живых строк; подписи-глифы кнопок не трогаются.
        """
        self._update_empty_placeholder()
        self._append_zone.setText(tr("track_list.append_zone"))
        for row in list(self._rows):
            try:
                row.retranslate()
            except RuntimeError:
                pass  # строка уже удалена C++-стороной (deferred delete)

    def set_section(self, section: str) -> None:
        """Переключает список на другую секцию и перечитывает библиотеку."""
        if section not in SECTIONS and section != QUEUE_SECTION:
            raise ValueError(f"Неизвестная секция: {section!r}")
        # позиция уходящего раздела запоминается до populate(), возвратная — после
        self._remember_scroll_position()
        self.section = section
        self._tag_filter = None  # возврат из теговой вкладки в обычную секцию
        self.populate()
        self._restore_scroll_position()
        # после пересборки: футер обновляет режим уже по новому составу вкладки
        self.viewModeChanged.emit(self.view_mode)

    def set_tag_filter(self, tag_name: str) -> None:
        """Переключает список на теговую вкладку: треки All Tracks и Архива с тегом tag_name."""
        self._remember_scroll_position()
        self._tag_filter = tag_name
        self.populate()
        self._restore_scroll_position()
        self.viewModeChanged.emit(self.view_mode)

    def _view_key(self) -> str:
        """Ключ раздела для карты прокрутки: у каждого раздела/тега своя позиция.

        Теговая вкладка и No Tag — `"tag:<имя>"` (они не пересекаются с именами
        секций), Queue — `"queue"`, остальное — имя секции (`all`/`archive`).
        """
        if self._tag_filter is not None:
            return "tag:" + self._tag_filter
        if self.section == QUEUE_SECTION:
            return "queue"
        return self.section

    def _remember_scroll_position(self) -> None:
        """Запоминает текущую прокрутку для открытого раздела (только память)."""
        self._scroll_positions[self._view_key()] = self.verticalScrollBar().value()

    def _restore_scroll_position(self) -> None:
        """Возвращает прокрутку открытого раздела с клампом по новому `maximum()`.

        Клампнутое значение в карту НЕ пишется: иначе визит в короткий раздел
        навсегда испортил бы сохранённую позицию длинного. Анимация стрелок
        останавливается — иначе её тики перепишут восстановленное значение.
        """
        target = self._scroll_positions.get(self._view_key(), 0)
        target = max(0, min(target, self.verticalScrollBar().maximum()))
        self._scroll_animation.stop()
        self.verticalScrollBar().setValue(target)

    def shows_queue(self) -> bool:
        """True, если список сейчас показывает вкладку Queue без тегового фильтра
        (решение о перерисовке очереди извне, например из MainWindow)."""
        return self.section == QUEUE_SECTION and self._tag_filter is None

    @property
    def tag_filter(self) -> str | None:
        """Имя тега открытой теговой вкладки; None — обычная секция/Queue (только чтение)."""
        return self._tag_filter

    @property
    def view_mode(self) -> str:
        """Режим открытой вкладки для футера (только чтение).

        "queue" — Queue без тег-фильтра, "archive" — Архив без тег-фильтра,
        "default" — всё остальное (All Tracks, No Tags и любая теговая вкладка,
        в том числе теговая на Архиве). Область — ровно как у веток contextMenuEvent.
        """
        if self._tag_filter is not None:
            return "default"
        if self.section == QUEUE_SECTION:
            return "queue"
        if self.section == "archive":
            return "archive"
        return "default"

    def is_drag_active(self) -> bool:
        """True, пока над списком идёт drag (internal или files). MainWindow на это время
        откладывает автопереход: EndOfMedia во вложенном цикле QDrag успел бы запустить
        трек по СТАРОМУ порядку очереди до её перестановки."""
        return self._drag_active

    def visible_track_ids(self) -> list[str]:
        """Копия id в порядке отрисовки (снимок последнего populate()). Ветки не пересчитываются:
        снимок обязан совпадать с тем, что реально нарисовано, иначе «Плейлист отсюда»
        соберёт очередь не в том составе/порядке."""
        return list(self._visible_ids)

    def visible_summary(self) -> tuple[int, int]:
        """Агрегаты видимого состава: (число строк, сумма duration_ms).

        Источник — ровно снимок нарисованного (_visible_ids): ветки populate() не
        пересчитываются, библиотека повторно не фильтруется. Дубликаты в Queue считаются
        каждой строкой; неизвестная длительность (0) вклада не даёт.
        """
        total = 0
        for track_id in self._visible_ids:
            track = self.library.get(track_id)
            if track is not None:
                total += max(0, track.duration_ms)
        return (len(self._visible_ids), total)

    def set_active_track(self, track_id: str | None) -> None:
        """Точечно помечает ВСЕ строки с этим id как «открытые в NowPlayingArea».

        Без populate(): ни состав, ни прокрутка, ни выделение, ни футер не трогаются,
        сигналы (selectionChanged/listContentChanged) не эмитятся. В Queue один id может
        стоять в нескольких строках — подсвечиваются все вхождения. None снимает подсветку
        со всех строк. _active_track_id переживает populate(), поэтому при смене
        вкладок/секций/фильтра активный трек сразу подсвечен.
        """
        self._active_track_id = track_id
        for i in range(self.count()):
            item = self.item(i)
            if item is None or item is self._indicator_item:
                continue
            row = self.itemWidget(item)
            if row is None:
                continue
            active = item.data(Qt.ItemDataRole.UserRole) == track_id
            row.set_active(active)
        self._update_scroll_indicators()
        # Автоскролл (шаги 78/83): центрировать активную строку во viewport, если
        # он включён. Триггер — именно установка/смена активного трека, а не
        # populate(): ручную прокрутку после пересборки список не перебивает.
        if self._auto_scroll_active_track and track_id is not None:
            self._ensure_active_track_visible(track_id)

    def _ensure_active_track_visible(self, track_id: str) -> None:
        """Центрирует список на строке активного трека (шаги 78/83).

        Строка выбирается как у стрелок к активному — первое вхождение id
        (`_row_index_of_track(track_id, None)`; в Queue id дублируется), — и
        центрируется общей формулой `_scroll_to_row` (единственный источник
        формулы: та же, что у стрелок и «Перейти к треку»). Строка уже видна
        или в центре — всё равно центрируется. Список скрыт/нулевой viewport/
        окно свёрнуто/строки с id нет — тихий выход.
        """
        if not self.isVisible():
            return
        if self.viewport().height() <= 0:
            return
        window = self.window()
        if window is not None and window.isMinimized():
            return
        row = self._row_index_of_track(track_id, None)
        if row is None:
            return
        self._scroll_to_row(row)

    # --- Стрелки прокрутки к активному треку ---

    def _place_scroll_indicators(self) -> None:
        """Ставит стрелки у верхнего/нижнего края viewport (координаты TrackListWidget).

        viewport().geometry() уже учитывает setViewportMargins(0, 10, 0, 0): низ viewport
        совпадает с верхом футера, поэтому «30 px от низа viewport» = «30 px от футера».
        """
        vp_geo = self.viewport().geometry()
        left = vp_geo.left() + SCROLL_INDICATOR_LEFT_OFFSET
        up_top = vp_geo.top() + SCROLL_INDICATOR_TOP_OFFSET
        down_top = (
            vp_geo.top() + vp_geo.height()
            - SCROLL_INDICATOR_TOP_OFFSET - SCROLL_INDICATOR_SIZE
        )
        self._scroll_up_indicator.move(left, up_top)
        self._scroll_down_indicator.move(left, down_top)

    def _update_scroll_indicators(self) -> None:
        """Показывает ОДНУ стрелку, если активный трек есть, но вне viewport:
        вверх — трек выше, вниз — трек ниже. Если трек виден (хотя бы одно из его
        вхождений в Queue) или активного трека нет — обе стрелки скрыты.
        """
        self._place_scroll_indicators()
        if self._active_track_id is None:
            self._scroll_up_indicator.hide()
            self._scroll_down_indicator.hide()
            return
        rows: list[int] = []
        for i in range(self.count()):
            item = self.item(i)
            if item is None or item is self._indicator_item:
                continue
            if item.data(Qt.ItemDataRole.UserRole) == self._active_track_id:
                rows.append(i)
        if not rows:
            self._scroll_up_indicator.hide()
            self._scroll_down_indicator.hide()
            return
        vp_h = self.viewport().height()
        for r in rows:
            rect = self.visualItemRect(self.item(r))
            if rect.bottom() >= 0 and rect.top() < vp_h:
                self._scroll_up_indicator.hide()
                self._scroll_down_indicator.hide()
                return
        # ни одно вхождение не видно: ориентируемся на первое (порядок отрисовки)
        first_rect = self.visualItemRect(self.item(rows[0]))
        if first_rect.top() < 0:
            self._scroll_down_indicator.hide()
            self._scroll_up_indicator.show()
            self._scroll_up_indicator.raise_()
        else:
            self._scroll_up_indicator.hide()
            self._scroll_down_indicator.show()
            self._scroll_down_indicator.raise_()

    def _scroll_to_active(self, checked: bool = False) -> None:
        """Плавно прокручивает к активному треку (первое вхождение), центрируя по viewport.

        Список переведён в ScrollPerPixel: verticalScrollBar().value()/maximum() — пиксели,
        visualItemRect() — пиксели viewport, поэтому формула центрирования работает в одних
        единицах (в ScrollPerItem value()/maximum() были строками, а rect.top() — px).
        checked — аргумент QPushButton.clicked, игнорируется. Формула центрирования живёт
        в ОДНОМ месте — `_scroll_to_row` (её же используют «Перейти к треку» и
        автоскролл активного трека); анимация
        value скроллбара сама триггерит valueChanged → _update_scroll_indicators, и стрелка
        исчезнет, как только трек покажется. Плавность — SCROLL_INDICATOR_ANIMATION_MS + OutCubic.
        """
        if self._active_track_id is None:
            return
        row = self._row_index_of_track(self._active_track_id, None)
        if row is None:
            return
        self._scroll_to_row(row)

    def _scroll_to_row(self, row: int) -> None:
        """Плавно центрирует строку row во viewport (единый источник формулы).

        Её используют стрелки к активному (`_scroll_to_active`), автоскролл при
        смене активного трека (`_ensure_active_track_visible`) и «Перейти к треку».

        target = current + rect.top() − (vp_h − rect.height()) // 2, кламп [0, maximum()].
        visualItemRect() здесь же гарантирует актуальную раскладку: maximum() и геометрия
        строк обновляются синхронно после addItem с явным sizeHint — QTimer не нужен.
        Предыдущая анимация останавливается, затем задаются start/end и запуск.
        """
        item = self.item(row)
        if item is None:
            return
        rect = self.visualItemRect(item)
        current = self.verticalScrollBar().value()
        vp_h = self.viewport().height()
        target = current + rect.top() - (vp_h - rect.height()) // 2
        target = max(0, min(target, self.verticalScrollBar().maximum()))
        self._scroll_animation.stop()
        self._scroll_animation.setStartValue(current)
        self._scroll_animation.setEndValue(target)
        self._scroll_animation.start()

    # --- Курсор списка (шаг 126): отдельный от мультивыделения фокус-курсор ---

    def cursor_item(self) -> QListWidgetItem | None:
        """Элемент списка, на котором сейчас курсор; None — визуального курсора нет."""
        item = self._cursor_item
        if item is None or item is self._indicator_item:
            return None
        try:
            if self.row(item) < 0:
                return None
        except RuntimeError:
            return None
        return item

    def cursor_track_id(self) -> str | None:
        """id трека под курсором списка; None — курсора нет (память сессии не меняется)."""
        item = self.cursor_item()
        if item is None:
            return None
        track_id = item.data(Qt.ItemDataRole.UserRole)
        return track_id if isinstance(track_id, str) else None

    def select_prev_track(self) -> None:
        """Ctrl+Up: курсор на предыдущую строку текущего состава с циклом."""
        self._move_cursor(-1)

    def select_next_track(self) -> None:
        """Ctrl+Down: курсор на следующую строку текущего состава с циклом."""
        self._move_cursor(1)

    def _cursor_items(self) -> list[QListWidgetItem]:
        """Реальные строки текущего состава в визуальном порядке (без индикатора drag)."""
        items: list[QListWidgetItem] = []
        for index in range(self.count()):
            item = self.item(index)
            if item is None or item is self._indicator_item:
                continue
            if not isinstance(item.data(Qt.ItemDataRole.UserRole), str):
                continue
            items.append(item)
        return items

    def _find_cursor_item(self) -> QListWidgetItem | None:
        """Строка сохранённого в сессии трека в текущем составе; None — трека нет.

        В Queue вхождение различается по реальному индексу очереди (иначе — первое
        вхождение id). Память сессии метод только читает.
        """
        track_id = self._cursor_track_id
        if not isinstance(track_id, str):
            return None
        queue_mode = self._tag_filter is None and self.section == QUEUE_SECTION
        first: QListWidgetItem | None = None
        for item in self._cursor_items():
            if item.data(Qt.ItemDataRole.UserRole) != track_id:
                continue
            if first is None:
                first = item
            if (
                queue_mode
                and self._cursor_queue_index is not None
                and self._real_index_of_item(item) == self._cursor_queue_index
            ):
                return item
        return first

    def _set_cursor_item(
        self,
        item: QListWidgetItem | None,
        *,
        focus: bool = False,
        center: bool = False,
        update_memory: bool = True,
        emit_signal: bool = True,
    ) -> None:
        """Единая точка установки курсора: currentItem + память + оверлей + фокус/скролл.

        Курсор не трогает _selected_items и не эмитит selectionChanged. currentItem
        синхронизируется всегда (нативная рамка Qt). При center=False прокрутка не
        меняется даже если setCurrentItem попытается прокрутить к строке.
        """
        if item is None or item is self._indicator_item:
            return
        try:
            if self.row(item) < 0:
                return
        except RuntimeError:
            return
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track_id, str):
            return
        old_item = self._cursor_item
        self._cursor_item = item
        scrollbar = self.verticalScrollBar()
        old_scroll = scrollbar.value()
        if self.currentItem() is not item:
            self.setCurrentItem(item)
        if not center and scrollbar.value() != old_scroll:
            scrollbar.setValue(old_scroll)
        if update_memory:
            self._cursor_track_id = track_id
            if self._tag_filter is None and self.section == QUEUE_SECTION:
                self._cursor_queue_index = self._real_index_of_item(item)
            else:
                self._cursor_queue_index = None
        if focus:
            self.setFocus()
        self._sync_cursor_overlay()
        if center:
            row_index = self.row(item)
            if row_index >= 0:
                self._scroll_to_row(row_index)
        if emit_signal and old_item is not item:
            self.cursorChanged.emit(track_id)

    def _clear_visual_cursor(self) -> None:
        """Снимает визуальный курсор (память сессии сохраняется); скролл не меняет."""
        self._cursor_item = None
        scrollbar = self.verticalScrollBar()
        old_scroll = scrollbar.value()
        if self.currentItem() is not None or self.currentRow() != -1:
            self.setCurrentRow(-1)
        if scrollbar.value() != old_scroll:
            scrollbar.setValue(old_scroll)

    def _restore_cursor_after_populate(self) -> None:
        """Восстанавливает currentItem/оверлей по памяти сессии после populate().

        Если сохранённого трека нет в новом видимом составе — визуальный курсор
        очищается (чужая строка не выбирается), память сессии остаётся прежней.
        Фокус не перехватывается, прокрутка не меняется.
        """
        self._cursor_item = None
        item = self._find_cursor_item()
        if item is None:
            self._clear_visual_cursor()
            return
        self._set_cursor_item(
            item, focus=False, center=False, update_memory=False, emit_signal=True
        )

    def _move_cursor(self, step: int) -> None:
        """Общий шаг курсора по текущему составу с циклом; пусто/скрыто — no-op."""
        if not self.isVisible():
            return
        items = self._cursor_items()
        if not items:
            return
        current = self._find_cursor_item()
        if current is None:
            target = items[0] if step > 0 else items[-1]
        else:
            index = items.index(current)
            target = items[(index + step) % len(items)]
        self._set_cursor_item(
            target, focus=True, center=True, update_memory=True, emit_signal=True
        )

    def _cursor_row_widget(self) -> TrackRowWidget | None:
        """Живой виджет строки под курсором (None — строка не материализована)."""
        item = self.cursor_item()
        if item is None:
            return None
        row = self.itemWidget(item)
        return row if isinstance(row, TrackRowWidget) else None

    def _sync_cursor_overlay(self) -> None:
        """Курсор/выделение не показывают кнопки обложки: оверлей ведёт только hover."""
        return

    def _apply_cursor_overlay(self, row: TrackRowWidget | None) -> None:
        """Единственная точка видимости кнопок обложки: только у строки под мышью.

        Вызывается из _apply_hovered_row (таймер/прокрутка/show/hide/drag); курсор
        и выделение списка оверлей не трогают. Живой старый ряд скрывается, если
        он ещё не уничтожен (guard RuntimeError на deferred delete).
        """
        if row is self._cursor_overlay_row:
            return
        old = self._cursor_overlay_row
        self._cursor_overlay_row = row
        if old is not None:
            try:
                old.set_cover_hover(False)
            except RuntimeError:
                pass
        if row is not None:
            try:
                row.set_cover_hover(True)
            except RuntimeError:
                self._cursor_overlay_row = None

    def _select_cursor_on_click(self, item: QListWidgetItem | None) -> None:
        """ЛКМ по строке (тело/обложка/номер/кнопки): переносит курсор, не трогая выделение."""
        if item is None or item is self._indicator_item:
            return
        try:
            if self.row(item) < 0:
                return
        except RuntimeError:
            return
        self._set_cursor_item(item, focus=True, center=False, update_memory=True)

    def _on_row_play_clicked(self, item: QListWidgetItem, track_id: str, number: int) -> None:
        self._select_cursor_on_click(item)
        self.trackPlayRequested.emit(track_id, number)

    def _on_row_playlist_clicked(self, item: QListWidgetItem, track_id: str, number: int) -> None:
        self._select_cursor_on_click(item)
        self.trackPlaylistRequested.emit(track_id, number)

    def _on_row_queue_clicked(self, item: QListWidgetItem, track_id: str) -> None:
        self._select_cursor_on_click(item)
        self._on_row_add_to_queue(track_id)

    def _on_row_queue_remove_clicked(self, item: QListWidgetItem, queue_index: int) -> None:
        self._select_cursor_on_click(item)
        self.queueRemoveRequested.emit(queue_index)

    def _on_row_selection_clicked(self, item: QListWidgetItem, track_id: str, number: int) -> None:
        self._select_cursor_on_click(item)
        self._on_selection_toggle(track_id, number)

    def _hidden_dimming_active(self) -> bool:
        """True только в обычном All Tracks: там скрытые строки затемнены и не идут в Queue.
        No Tags, теговые вкладки, Архив и Queue ведут себя как раньше."""
        return self._tag_filter is None and self.section == "all"

    def set_search(self, text: str) -> None:
        """Устанавливает поисковый запрос и пересобирает список (пустой — без фильтра)."""
        text = (text or "").strip()
        if text == self._search_text:
            return
        self._search_text = text
        self.populate()

    def set_mark_found_enabled(self, enabled: bool) -> None:
        """Включает/выключает пометку найденного трека флагом new (шаг 72).

        Только присваивание флага `_mark_found_enabled`: ни populate(), ни сигналов, ни
        изменения выделения/активного трека/прокрутки. Значение читает `reveal_track`
        при следующем «Перейти к треку»; уже стоящие флаги new не снимаются.
        """
        self._mark_found_enabled = bool(enabled)

    def set_mini_mode(self, enabled: bool) -> None:
        """Флаг компактного режима Миниплеера (шаг 78).

        Только присваивание: НИ populate(), ни изменения выделения/активного трека/
        прокрутки. В mini контекстное меню без поиска не открывается, inline-правка
        названия/описания и правка тегов двойным кликом не начинаются.
        """
        self._mini_mode = bool(enabled)

    def set_auto_scroll_active_track(self, enabled: bool) -> None:
        """Включает/выключает автоскролл к активному треку (шаг 78).

        Только присваивание флага: ни populate(), ни прокрутки, ни сигналов. При
        включении «на лету» список не двигается — прокрутка случится при следующей
        установке/смене активного трека (`set_active_track`).
        """
        self._auto_scroll_active_track = bool(enabled)

    def set_tag_groups_scrollbar_enabled(self, enabled: bool) -> None:
        """Включает/выключает группы тегов на вертикальном скроллбаре (шаги 108–109).

        Только присваивание флага и перерисовка скроллбара (отметки рисует
        TrackScrollBar.paintEvent): ни populate(), ни сигналов, ни прокрутки/выделения.
        """
        self._tag_groups_scrollbar_enabled = bool(enabled)
        self.verticalScrollBar().update()

    def tag_group_marks(self) -> list[TagGroupMark]:
        """Отметки групп тегов для текущего состава списка (шаг 109).

        Пусто, если отрисовка выключена, нет хранилища тегов или строк. Цвета
        берутся из TagsStore.tags() в порядке хранилища (он же порядок слотов).
        """
        if not self._tag_groups_scrollbar_enabled:
            return []
        if self._tags_store is None or not self._visible_row_tags:
            return []
        tag_colors = {
            tag.name: tag.bg_color
            for tag in self._tags_store.tags()
            if tag.name and tag.bg_color
        }
        return compute_tag_group_marks(
            self._visible_row_tags, tag_colors, self._tag_group_size
        )

    def set_tag_group_size(self, size: int) -> None:
        """Задаёт размер группы подряд идущих треков с одним тегом (шаг 108).

        Не int (bool тоже не int) — значение не меняется. int — кламп в
        [MIN_TAG_GROUP_SIZE; MAX_TAG_GROUP_SIZE]. Только присваивание и перерисовка
        скроллбара: ни populate(), ни сигналов, ни прокрутки.
        """
        if isinstance(size, bool) or not isinstance(size, int):
            return
        self._tag_group_size = max(MIN_TAG_GROUP_SIZE, min(size, MAX_TAG_GROUP_SIZE))
        self.verticalScrollBar().update()

    def cancel_inline_edits(self) -> None:
        """Отменяет незавершённые inline-правки названия/описания во всех живых строках.

        Используется при входе в Миниплеер (строки могут исчезнуть/переехать) и при
        закрытии окна: редактор — ребёнок строки и иначе пережил бы её.
        """
        for row in list(self._rows):
            row.cancel_field_edit()

    @staticmethod
    def _matches_search(track: TrackRecord, query: str) -> bool:
        """casefold-поиск по display_title, настоящему имени файла, description и любому тегу.

        Настоящее имя файла (`PurePath(track.path).stem`) ищется ВСЕГДА — даже если его
        скрывает кастомное название: данные уже лежат в `TrackRecord.path`, в JSON ничего
        не дублируется. Расширение не матчится (`.mp3` не ищем) — источник истины тот же,
        что у `display_title` при пустом title. Пустой query — совпадает всегда.
        """
        q = query.casefold()
        if q in track.display_title.casefold():
            return True
        if q in PurePath(track.path).stem.casefold():
            return True
        if q in track.description.casefold():
            return True
        return any(q in tag.casefold() for tag in track.tags)

    def reveal_track(self, track_id: str, queue_index: int | None = None) -> None:
        """«Перейти к треку»: снимает поисковый фильтр, прокручивает к строке.

        Наблюдаемое поведение: поле поиска панели уже очищено (`TrackPanel`), список
        показывает полный состав, трек плавно центрируется во viewport. При включённой
        настройке «Отмечать найденный трек» (`_mark_found_enabled`) трек дополнительно
        получает обводку «новый» (#trackRowNewBorder). При выключенной настройке флаг
        new и эмит `trackFlagsChanged` НЕ выполняются, а ранее стоявшие флаги новизны
        не снимаются (их снимет только обычная логика выделения/скрытия). Сброс
        поискового фильтра, выбор строки для прокрутки и `_scroll_to_row` выполняются
        в любом случае. Строка НЕ выделяется, `_active_track_id` не меняется,
        `selectionChanged`/`viewModeChanged`/`listContentChanged` не эмитятся.

        Порядок операций важен:
        1) непустой `_search_text` → `set_search("")`: единственный `populate()` в цепочке,
           состояние UI приводится в согласованный вид даже если трек не найден;
        2) [только при включённой настройке] `Library.set_new_many([id], True)` — флаг
           пишется в JSON только при реальном изменении и ровно одним save();
        3) [только при включённой настройке] все живые строки этого id получают `set_new`
           (идемпотентно) — случай, когда пересборки не было (фильтр уже пуст) и строки
           существуют; `trackFlagsChanged` эмитится ДО ранних выходов по row_index: флаг
           new уже стоит, статус-блок должен пересчитаться даже если строка не нашлась;
        4) строка для прокрутки: точное вхождение `queue_index` (в Queue один id стоит
           в нескольких строках), иначе первое вхождение, иначе — без прокрутки.
           Анимация — общая `_scroll_to_row`: 250 мс, OutCubic.
        """
        if self._search_text:
            self.set_search("")  # сброс фильтра ДО проверки трека: ровно один populate()
        if not isinstance(track_id, str):
            return
        track = self.library.get(track_id)
        if track is None:
            return  # список уже без фильтра
        if self._mark_found_enabled:
            self.library.set_new_many([track_id], True)  # save() — только при изменении
            for row in self._rows_by_track_id.get(track_id, []):
                row.set_new(track.new)  # идемпотентно: закрывает случай без пересборки
            # эмит ДО ранних выходов по row_index: флаг new уже стоит, статус-блок
            # должен пересчитаться даже если строка не нашлась
            self.trackFlagsChanged.emit()
        row_index = self._row_index_of_track(track_id, queue_index)
        if row_index is None:
            row_index = self._row_index_of_track(track_id, None)
        if row_index is None:
            return
        self._scroll_to_row(row_index)

    def _row_index_of_track(self, track_id: str, queue_index: int | None) -> int | None:
        """View-индекс строки трека; queue_index сужает поиск до конкретного вхождения Queue.

        Строка-индикатор зоны вставки пропускается (у неё нет UserRole), None — не найдено.
        """
        for i in range(self.count()):
            item = self.item(i)
            if item is None or item is self._indicator_item:
                continue
            if item.data(Qt.ItemDataRole.UserRole) != track_id:
                continue
            if queue_index is not None and self._real_index_of_item(item) != queue_index:
                continue
            return i
        return None

    def selected_track_ids(self) -> list[str]:
        """Уникальные id выделенных в визуальном порядке (первое вхождение).
        В Queue один id стоит в нескольких строках — для batch берём один раз."""
        seen: set[str] = set()
        result: list[str] = []
        for item in self._selected_items_in_view_order():
            track_id = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(track_id, str) and track_id not in seen:
                seen.add(track_id)
                result.append(track_id)
        return result

    def remove_selected_from_queue(self) -> None:
        """Пакетное «Убрать из Очереди»: эмитит queueRemoveManyRequested с РЕАЛЬНЫМИ индексами
        выделенных строк (по возрастанию, без дублей). Ничего не мутирует — ни библиотеку,
        ни очередь, ни выделение: решение и воспроизведение за MainWindow.

        selected_track_ids() здесь не годится: он дедуплицирует id, а в Queue один id может
        стоять в нескольких строках — удалять нужно именно строки.
        """
        indices: set[int] = set()
        for item in self._selected_items_in_view_order():
            index = self._real_index_of_item(item)
            if index is None:
                continue
            indices.add(index)
        if not indices:
            return
        self.queueRemoveManyRequested.emit(sorted(indices))

    def move_selected_from_queue_next(self) -> None:
        """ПКМ по первой batch-кнопке футера в Queue: переместить выделенные строки сразу
        после активной записи.

        Собирает РЕАЛЬНЫЕ индексы выделенных строк (без дублей, по возрастанию) и эмитит
        queueMoveNextManyRequested. Ничего не мутирует — ни библиотеку, ни очередь, ни
        выделение: состав решает MainWindow (якорь там же). selected_track_ids() не
        годится: он дедуплицирует id, а в Queue один id может стоять в нескольких строках.
        """
        indices: set[int] = set()
        for item in self._selected_items_in_view_order():
            index = self._real_index_of_item(item)
            if index is None:
                continue
            indices.add(index)
        if not indices:
            return
        self.queueMoveNextManyRequested.emit(sorted(indices))

    def selected_duration_ms(self) -> int:
        """Сумма duration_ms по ВСЕМ выделенным строкам (в Queue дубликаты считаются
        каждой строкой — согласовано с visible_summary и счётчиком футера).
        Выделение хранится элементами списка, а не id, поэтому идём по _selected_items."""
        total = 0
        for item in self._selected_items:
            track_id = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(track_id, str):
                continue
            track = self.library.get(track_id)
            if track is not None:
                total += max(0, track.duration_ms)
        return total


    def toggle_select_all(self) -> None:
        """Если выделены ВСЕ видимые строки — снять выделение; иначе — выделить все."""
        real_count = self._real_count()
        if real_count == 0:
            self._notify_selection_changed()
            return
        all_selected = len(self._selected_items) >= real_count
        self._clear_selection()
        if not all_selected:
            for i in range(self.count()):
                item = self.item(i)
                if item is None or item is self._indicator_item:
                    continue
                self._set_item_selected(item, True)
        self._notify_selection_changed()

    def _notify_selection_changed(self) -> None:
        """Эмитит selectionChanged и — единая точка сброса флага new:
        все выделенные треки, у которых new=True, теряют флаг одним save();
        обводка гаснет без populate(). Вызывается после ЛЮБОГО изменения выделения
        (клик по номеру, Shift+клик, выделить всё, восстановление после переноса,
        конец populate()). При пустом выделении (populate) — no-op."""
        new_ids: list[str] = []
        seen: set[str] = set()
        for item in self._selected_items:
            tid = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(tid, str) or tid in seen:
                continue
            seen.add(tid)
            track = self.library.get(tid)
            if track is not None and track.new:
                new_ids.append(tid)
        if new_ids:
            try:
                changed = self.library.set_new_many(new_ids, False)
            except (KeyError, ValueError):
                changed = False
            if changed:
                changed_set = set(new_ids)
                for i in range(self.count()):
                    item = self.item(i)
                    if item is None or item is self._indicator_item:
                        continue
                    tid = item.data(Qt.ItemDataRole.UserRole)
                    if not isinstance(tid, str) or tid not in changed_set:
                        continue
                    row = self.itemWidget(item)
                    if row is not None:
                        row.set_new(False)
        self.selectionChanged.emit(len(self._selected_items), len(self._visible_ids))

    def update_hidden(self, track_id: str, hidden: bool) -> None:
        """Точечно обновляет затемнение строк с этим id (без populate(): прокрутка сохраняется).

        В обычном All Tracks hidden=True затемняет строку на 50%, hidden=False возвращает
        обычный вид; в остальных вкладках затемнения нет. Сводка футера не пересчитывается:
        скрытая строка остаётся в списке и учитывается в счётчике/сумме; статус-блок —
        сигналом trackFlagsChanged (hidden участвует в классификации).
        Синхронизирует обводку «новый трек» с фактическим флагом new в библиотеке:
        скрытие снимает new (storage.set_hidden), поэтому обводка гаснет без populate();
        «Из Скрытых» new не возвращает (обводка не появляется обратно).
        """
        dimmed = bool(hidden) and self._hidden_dimming_active()
        track = self.library.get(track_id)
        for i in range(self.count()):
            item = self.item(i)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != track_id:
                continue
            row = self.itemWidget(item)
            if row is not None:
                row.set_dimmed(dimmed)
                if track is not None:
                    row.set_new(track.new)  # идемпотентно — no-op, если флаг не менялся
        # сводка не меняется; статус-блок — сигналом (hidden влияет на классификацию)
        self.trackFlagsChanged.emit()

    def update_missing(self, track_id: str) -> None:
        """Точечно обновляет обводку «потерянный трек» у строк этого id (без populate()).

        Единственная точка точечного обновления: зовётся после успешного запуска
        (_on_player_track_changed) и после неуспешного (файл не найден). Выделение,
        активный трек, скролл, new не трогаются. Сводка футера не пересчитывается;
        статус-блок — сигналом trackFlagsChanged. Строк вне окна материализации сейчас
        нет — они посчитают состояние сами в _create_row.
        """
        if self.library.get(track_id) is None:
            return
        try:
            missing = self.library.is_track_missing(track_id)
        except KeyError:
            return  # гонка удаления: файл и строки не трогаем
        for row in self._rows_by_track_id.get(track_id, ()):
            row.set_missing(missing)
        # сводка не меняется; статус-блок — сигналом (missing влияет на классификацию)
        self.trackFlagsChanged.emit()

    # --- Hover оверлея обложки: единственный источник истины — позиция курсора ---

    def showEvent(self, event) -> None:
        """Список показан/возвращён (в т.ч. из fullscreen) — включаем опрос курсора.

        Сразу синхронизируемся: курсор мог уже стоять над списком в момент показа,
        Enter-события в этом случае не будет.
        """
        super().showEvent(event)
        self._materialize_window()  # до первого показа viewport нулевой: создаём min-окно
        self._sync_cursor_overlay()
        self._sync_hover_to_cursor()
        self._hover_sync_timer.start()
        # viewport получил реальный размер — заглушка пустого списка центрируется заново
        self._update_empty_placeholder()

    def hideEvent(self, event) -> None:
        """Список скрыт — не опрашиваем курсор и не оставляем видимый оверлей."""
        self._hover_sync_timer.stop()
        self._apply_hovered_row(None)
        self._apply_cursor_overlay(None)
        super().hideEvent(event)

    def _row_at_global(self, global_pos: QPoint) -> TrackRowWidget | None:
        """Строка-виджет, над ОБЛОЖКОЙ которой стоит глобальная точка курсора.

        None — курсора над обложкой строки нет: сравнение идёт по строке-виджету, а не
        по track_id (в Queue один id может стоять в нескольких строках). itemAt()
        попадает и в прозрачный зазор ROW_GAP внизу элемента, и в инфоколонку —
        поэтому единственное условие показа оверлея: точка внутри блока обложки
        (TrackRowWidget.is_cover_point). Номер строки, инфоколонка, теги и прозрачный
        зазор ROW_GAP оверлей не показывают; превью, оверлей и его кнопки — дети
        _cover, поэтому попадание в них даёт True.
        """
        viewport_pos = self.viewport().mapFromGlobal(global_pos)
        if not self.viewport().rect().contains(viewport_pos):
            return None  # курсор над скроллбаром, отступом viewport, панелью и т.п.
        item = self.itemAt(viewport_pos)
        if item is None:
            return None
        row = self.itemWidget(item)
        if not isinstance(row, TrackRowWidget):
            return None
        row_pos = row.mapFromGlobal(global_pos)
        if not row.is_cover_point(row_pos):
            return None  # курсор не над обложкой (зазор, номер, инфоколонка, кнопки)
        return row

    def _sync_hover_to_cursor(self) -> None:
        """Приводит оверлеи к состоянию «строка под курсором» (тик таймера/скролл).

        Ни сигналов, ни JSON, ни выделения/активного трека/скролла не трогает.
        """
        if not self.isVisible():
            self._apply_hovered_row(None)
            return
        if self._drag_active:
            # под призраком drag оверлей не «бегает» по строкам и не мигает;
            # после _end_drag_visuals() (флаг снят) ближайший тик восстановит его
            self._apply_hovered_row(None)
            return
        self._apply_hovered_row(self._row_at_global(QCursor.pos()))

    def _apply_hovered_row(self, row: TrackRowWidget | None) -> None:
        """Идемпотентно приводит hover-цвет текста и оверлей к строке row.

        Кнопки действий обложки видны только у строки под мышью (приоритет над
        курсором/выделением списка): единственная точка обоих эффектов — hover.
        set_text_hover() — точка hover-цвета номера/названия/описания.
        """
        self._apply_cursor_overlay(row)
        if row is self._hovered_row:
            return
        old = self._hovered_row
        self._hovered_row = row
        if old is not None:
            try:
                old.set_text_hover(False)
            except RuntimeError:
                pass
        if row is not None:
            try:
                row.set_text_hover(True)
            except RuntimeError:
                self._hovered_row = None

    def queue_composition_ids(self) -> list[str]:
        """Состав Queue для «Плейлист отсюда»/«Перемешать» в порядке _visible_ids.

        В обычном All Tracks скрытые треки (и пропавшие из библиотеки) исключаются;
        в No Tags, тегах, Архиве и Queue возвращается копия видимого состава без изменений.
        """
        ids = list(self._visible_ids)
        if not self._hidden_dimming_active():
            return ids
        composition: list[str] = []
        for track_id in ids:
            track = self.library.get(track_id)
            if track is not None and not track.hidden:
                composition.append(track_id)
        return composition

    def playlist_selection(self, track_id: str, number: int) -> tuple[list[str], int] | None:
        """Состав Queue и индекс запуска для «Плейлист отсюда»; None — запускать нечего.

        number — номер строки (1-based), по нему определяется кликнутая запись: в Queue
        один id может стоять несколько раз, поэтому индекс берётся по строке. В обычном
        All Tracks скрытые треки в состав не входят, НО кликнутый скрытый трек добавляется
        единственным исключением — на свою позицию по видимому порядку: «Плейлист отсюда»
        на скрытой строке обязан включить именно её.
        """
        ids = self.queue_composition_ids()
        row = number - 1
        if not 0 <= row < len(self._visible_ids) or self._visible_ids[row] != track_id:
            # номер строки устарел — ищем первое вхождение id в видимом снимке
            try:
                row = self._visible_ids.index(track_id)
            except ValueError:
                return None
        if not self._hidden_dimming_active():
            if not ids:
                return None
            # No Tags/теги/Архив/Queue: ids — та же последовательность, что и _visible_ids
            return (ids, row)
        track = self.library.get(track_id)
        if track is not None and not track.hidden:
            if not ids:
                return None
            try:
                return (ids, ids.index(track_id))
            except ValueError:
                pass  # трек выпал из состава между снимками — работаем как с обычным ниже
        if track is not None:
            # клик по СКРЫТОМУ треку: он единственный из скрытых попадает в очередь —
            # вставляем его на место кликнутой строки, порядок остальных сохраняется
            start = sum(1 for visible_id in self._visible_ids[:row] if visible_id in ids)
            return (ids[:start] + [track_id] + ids[start:], start)
        if not ids:
            return None
        # клик по треку, которого уже нет в библиотеке: состав без него
        start = sum(1 for visible_id in self._visible_ids[:row] if visible_id in ids)
        if start >= len(ids):
            start = len(ids) - 1  # ниже нескрытых нет — стартуем с последнего нескрытого
        return (ids, start)

    # --- Выделение строк (только UI-состояние, в library.json не попадает) ---

    def _on_selection_toggle(
        self, track_id: str, number: int, shift: bool | None = None
    ) -> None:
        """Клик по номеру строки: добавляет строку в выделение или снимает её.

        Строка ищется по номеру, а не по id: в Queue один id стоит в нескольких строках.
        UserRole сверяется с переданным id — защита от рассинхронизации номера и строки.
        populate() не вызывается (прокрутка не прыгает), в JSON ничего не пишется.
        Shift+клик при непустом выделении выделяет диапазон [min, max] по номерам
        строк между кликнутой и всеми ранее выделенными (selectionChanged — один раз).
        shift=None — обычный клик читает реальные модификаторы; bool — явный режим
        (горячие клавиши B/Shift+B не зависят от QApplication.keyboardModifiers()).
        """
        row_index = number - 1
        if not 0 <= row_index < self.count():
            return
        item = self.item(row_index)
        if item is None or item is self._indicator_item:
            return
        if item.data(Qt.ItemDataRole.UserRole) != track_id:
            # номер и содержимое разъехались: возвращаем кнопку к фактическому состоянию
            # строки (set_selected идемпотентен), ничего не выделяя
            row = self.itemWidget(item)
            if row is not None:
                row.set_selected(item in self._selected_items)
            return
        if shift is None:
            shift = bool(
                QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
            )
        else:
            shift = bool(shift)
        if shift and self._selected_items:
            selected_rows = [
                r for r in (self.row(it) for it in self._selected_items) if r >= 0
            ]
            if selected_rows:
                lo = min(selected_rows + [row_index])
                hi = max(selected_rows + [row_index])
                for r in range(lo, hi + 1):
                    it = self.item(r)
                    if it is not None and it is not self._indicator_item:
                        self._set_item_selected(it, True)
                self._notify_selection_changed()
                return
        self._set_item_selected(item, item not in self._selected_items)
        self._notify_selection_changed()

    def _set_item_selected(self, item: QListWidgetItem, selected: bool) -> None:
        """Единая точка изменения выделения: список вместо множества."""
        if selected:
            if item not in self._selected_items:
                self._selected_items.append(item)
        else:
            if item in self._selected_items:
                self._selected_items.remove(item)

        # Ниже оставляем старый код ИИ, который красит строку
        row = self.itemWidget(item)
        if row is not None:
            row.set_selected(selected)

    def _clear_selection(self) -> None:
        """Снимает визуал выделения со всех строк и очищает множество.

        Вызывается в начале populate(): строки всё равно пересоздаются, а старые
        элементы после clear() держать в множестве нельзя.
        """
        for item in list(self._selected_items):
            row = self.itemWidget(item)
            if row is not None:
                row.set_selected(False)
        self._selected_items.clear()

    def _selected_items_in_view_order(self) -> list[QListWidgetItem]:
        """Выделенные элементы в текущем визуальном порядке сверху вниз."""
        return sorted(self._selected_items, key=self.row)

    def _select_items_by_ids(self, track_ids: list[str]) -> None:
        """Восстанавливает выделение после populate() по id (секции, Архив, теги, No Tags).

        Нужно после успешного группового переноса: строки пересозданы, а выделение должно
        остаться на новых местах. В Queue не используется — там id дублируются.
        """
        wanted = set(track_ids)
        if not wanted:
            return
        for index in range(self.count()):
            item = self.item(index)
            if item is None or item is self._indicator_item:
                continue
            if item.data(Qt.ItemDataRole.UserRole) in wanted:
                self._set_item_selected(item, True)
        self._notify_selection_changed()

    def _select_rows(self, row_indices: range) -> None:
        """Восстанавливает выделение после populate() по номерам строк (с 0).

        Для Queue: индекс очереди совпадает с номером строки, поэтому после группового
        переноса выделяется непрерывный блок p..p+k-1. Невалидные номера пропускаются.
        """
        for index in row_indices:
            if not 0 <= index < self.count():
                continue
            item = self.item(index)
            if item is None or item is self._indicator_item:
                continue
            self._set_item_selected(item, True)
        self._notify_selection_changed()


    def _selection_drag_payload(self, item: QListWidgetItem) -> dict | None:
        """Payload нового mime-типа для группового переноса; None — переносить одну строку.

        Группа собирается только если нажатая строка уже выделена и выделено МИНИМУМ ДВЕ
        строки: иначе работает прежний одиночный перенос. В Queue values — реальные индексы
        очереди (id дублируются), в остальных вкладках — id треков; порядок визуальный.
        """
        if item not in self._selected_items or len(self._selected_items) < 2:
            return None
        queue_mode = self._tag_filter is None and self.section == QUEUE_SECTION
        values: list[int] | list[str] = []
        for selected in self._selected_items_in_view_order():
            if queue_mode:
                index = self._real_index_of_item(selected)
                if index is None:
                    continue
                values.append(index)
            else:
                track_id = selected.data(Qt.ItemDataRole.UserRole)
                if not isinstance(track_id, str):
                    continue
                values.append(track_id)
        if len(values) < 2:
            return None  # валидных строк меньше двух — откат к одиночному переносу
        return {"version": 1, "kind": "queue" if queue_mode else "tracks", "values": values}

    def populate(self, preserve_scroll: bool = False) -> None:
        """Очищает и заново заполняет список: в секции — треки секции, на вкладке Queue —
        треки очереди (ССЫЛКИ в порядке queue(), номера 1..N), на теговой вкладке —
        копия треков All Tracks и Архива, отфильтрованных по наличию тега; на вкладке
        No Tags — треки All Tracks без тегов.

        preserve_scroll=True — сохранить позицию просмотра после пересборки: запоминается
        верхняя видимая строка якорем (track_id, occurrence, offset_px) и восстанавливается
        на той же высоте. Если якорь исчез из нового состава (трек скрыли/архивировали/
        удалили), работает пиксельный фолбэк с клампом по maximum(). Смена секции/
        тег-фильтра/поиска и импорт шаблона скролл не сохраняют; футер и ПКМ-действия
        сохраняют; у дроп-ветвей своё ручное сохранение scroll_value до populate и
        setValue после — их не упрощать.

        Строки-виджеты ленивые: populate() создаёт только items с sizeHint, а
        TrackRowWidget'ы материализует _materialize_window() для окна видимости (+ запас).
        Живых строк — видимые + 2×MATERIALIZE_MARGIN_ROWS, не растёт от пересборки
        к пересборке; itemWidget() может быть None — это нормальное состояние.
        """
        scroll_value = self.verticalScrollBar().value() if preserve_scroll else 0
        # якорь — строго ДО любой мутации списка (clear()/remove/добавление строк)
        anchor = self._capture_view_anchor() if preserve_scroll else None
        self._clear_selection()  # строки всё равно пересоздаются: выделение сбрасывается
        self._target_row = None
        # сначала индикатор (он снимает и item, и контейнер), затем живые строки и items
        self._remove_insert_indicator()
        # старые строки сейчас будут уничтожены — ссылка на «наведённую» строку невалидна
        self._hovered_row = None
        self._cursor_item = None
        self._cursor_overlay_row = None
        self._destroy_all_rows()  # hide → removeItemWidget → deleteLater для каждой живой строки
        self.clear()  # только items: строк-виджетов уже нет
        if self._tag_filter is None and self.section == QUEUE_SECTION:
            tracks = [t for t in (self.library.get(i) for i in self.library.queue()) if t is not None]
        elif self._tag_filter is not None:
            # тег и No Tags: состав и порядок — из Library.tracks_for_tag (участники строго
            # section == "all"; при включённой ручной сортировке — её порядок, иначе глобальный)
            tracks = self.library.tracks_for_tag(self._tag_filter)
        else:
            tracks = self.library.tracks(self.section)
        # поиск — единая точка фильтра для ВСЕХ вкладок: _visible_ids сразу отфильтрован,
        # значит visible_summary/queue_composition_ids/playlist_selection/футер/выделение
        # автоматически работают по отфильтрованному составу
        if self._search_text:
            tracks = [t for t in tracks if self._matches_search(t, self._search_text)]
        self._visible_ids = [track.id for track in tracks]  # что реально нарисовано, в этом порядке
        self._visible_row_tags = [tuple(track.tags) for track in tracks]

        # Сначала только items с явным sizeHint — НИ ОДНОЙ строки. Строки создаст
        # _materialize_window() для окна видимости (+ запас), а не для всего состава.
        for track in tracks:
            item = QListWidgetItem()  # БЕЗ ТЕКСТА: название рисует QLabel строки, иначе текст
            # элемента виден сквозь прозрачный контейнер строки и двоится
            item.setSizeHint(QSize(0, TRACK_ITEM_HEIGHT))
            # UserRole обязателен: на нём завязаны drag, ПКМ-попап, _real_index_of
            item.setData(Qt.ItemDataRole.UserRole, track.id)
            self.addItem(item)  # строго ДО setItemWidget (готча 3)
        # якорь — ДО материализации: работает по item'ам с sizeHint, без строк
        if preserve_scroll:
            self._restore_view_anchor(anchor, scroll_value)
        # курсор восстанавливается по памяти сессии; прокрутка при этом не прыгает
        self._restore_cursor_after_populate()
        self._materialize_window()
        self._sync_item_widget_widths()  # теперь только для живых строк
        # футер считает число строк и сумму длительностей по этому же снимку
        self.listContentChanged.emit()
        self._notify_selection_changed()
        self._update_scroll_indicators()
        self._schedule_cover_prefetch(tracks)  # begin_batch — вне критического пути populate
        self._update_empty_placeholder()  # заглушка видна только при нуле строк
        self.verticalScrollBar().update()  # состав/поиск/вкладка изменились — перерисовать отметки

    # --- Заглушка пустого списка (шаг 71) ---

    def _empty_placeholder_text(self) -> str:
        """Текст заглушки по строгому приоритету: поиск → тег/No Tag → секция."""
        if self._search_text:
            return tr("track_list.empty.search")
        if self._tag_filter == NO_TAG_NAME:
            return tr("track_list.empty.no_tag")
        if self._tag_filter is not None:
            return tr("track_list.empty.tag")
        if self.section == QUEUE_SECTION:
            return tr("track_list.empty.queue")
        if self.section == "archive":
            return tr("track_list.empty.archive")
        return tr("track_list.empty.all")

    def _update_empty_placeholder(self) -> None:
        """Показывает заглушку только при нуле строк; иначе скрывает.

        Ширина — viewport минус отступы, высота — heightForWidth (wordWrap) либо
        adjustSize. В конце заглушка поднимается: она должна быть видна, а
        _append_zone.raise_() при drag по-прежнему возвращает зону вставки наверх.
        """
        label = self._empty_placeholder
        if self.count() != 0:
            label.hide()
            return
        label.setText(self._empty_placeholder_text())
        label.ensurePolished()
        viewport = self.viewport()
        width = max(
            EMPTY_PLACEHOLDER_MIN_WIDTH,
            viewport.width() - 2 * EMPTY_PLACEHOLDER_MARGIN,
        )
        label.setFixedWidth(width)
        height = label.heightForWidth(width)
        if height > 0:
            label.setFixedHeight(height)
        else:
            label.adjustSize()
        self._place_empty_placeholder()
        label.show()
        label.raise_()

    def _place_empty_placeholder(self) -> None:
        """Центрирует заглушку в viewport (координаты viewport)."""
        label = self._empty_placeholder
        viewport = self.viewport()
        label.move(
            (viewport.width() - label.width()) // 2,
            (viewport.height() - label.height()) // 2,
        )



    # --- Ленивая материализация строк (только окно видимости + запас) ---

    def _destroy_row(self, item: QListWidgetItem) -> None:
        """Уничтожает item-виджет строки и убирает её из реестров.

        clear()/takeItem() НЕ удаляют item-виджеты: созданный setItemWidget виджет
        остаётся ребёнком viewport. Поэтому строку удаляет сам список:
        hide() (немедленно — deferred delete во вложенном drag-цикле не выполняется),
        removeItemWidget() (отвязать вид от указателя), deleteLater().
        _hovered_row обнуляется ДО уничтожения: _apply_hovered_row держит ссылку,
        а обращение к удалённому C++ объекту — RuntimeError.
        """
        row = self.itemWidget(item)
        if not isinstance(row, TrackRowWidget):
            return  # строка-индикатор и прочие не-строки идут другим путём
        if self._hovered_row is row:
            self._hovered_row = None
        if self._cursor_overlay_row is row:
            self._cursor_overlay_row = None
        # Незавершённая inline-правка не должна пережить строку: редактор — ребёнок
        # строки/лейбла и при deferred delete остался бы висеть поверх списка
        row.cancel_field_edit()
        row.hide()
        self.removeItemWidget(item)
        try:
            self._rows.remove(row)
        except ValueError:
            pass
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(track_id, str):
            rows = self._rows_by_track_id.get(track_id)
            if rows is not None:
                try:
                    rows.remove(row)
                except ValueError:
                    pass
                if not rows:
                    del self._rows_by_track_id[track_id]
        row.deleteLater()

    def _destroy_all_rows(self) -> None:
        """Уничтожает ВСЕ живые строки и очищает реестры.

        Вызывается в populate() строго после _remove_insert_indicator() и строго до
        self.clear(): item'ы ещё нужны, чтобы найти их виджеты. Строку-индикатор не
        трогаем — её снимает _remove_insert_indicator().
        """
        for index in range(self.count()):
            item = self.item(index)
            if item is not None:
                self._destroy_row(item)
        self._rows.clear()
        self._rows_by_track_id.clear()
        self._hovered_row = None
        self._cursor_overlay_row = None

    def _visible_row_range(self) -> tuple[int, int] | None:
        """Диапазон item-индексов, которые нужно материализовать: видимые + запас.

        viewport-координаты: (1, 0) и (1, vp_h−1) — внутри viewport (отступ 10 px уже
        в viewport margins). Пока viewport нулевой (до первого показа/ресайза) —
        первые MATERIALIZE_MIN_ROWS строк.
        """
        count = self.count()
        if count == 0:
            return None
        vp_h = self.viewport().height()
        if vp_h <= 0:
            return (0, min(count - 1, MATERIALIZE_MIN_ROWS - 1))
        top = self.indexAt(QPoint(1, 0))
        bottom = self.indexAt(QPoint(1, vp_h - 1))
        first_row = top.row() if top.isValid() else 0
        last_row = bottom.row() if bottom.isValid() else count - 1
        return (
            max(0, first_row - MATERIALIZE_MARGIN_ROWS),
            min(count - 1, last_row + MATERIALIZE_MARGIN_ROWS),
        )

    def _materialize_window(self) -> None:
        """Идемпотентно приводит живые строки к окну видимости.

        Сначала уничтожает строки, ушедшие из окна (обход по возрастанию индексов),
        затем создаёт недостающие внутри окна. Вызывается из конца populate(),
        valueChanged скроллбара, Resize viewport, showEvent, индикатора вставки
        и _restore_view_anchor (через valueChanged).
        """
        rng = self._visible_row_range()
        if rng is None:
            return
        first, last = rng
        for index in range(self.count()):
            if first <= index <= last:
                continue
            item = self.item(index)
            if item is None or item is self._indicator_item:
                continue
            self._destroy_row(item)
        width = self.viewport().width()
        for index in range(first, last + 1):
            item = self.item(index)
            if item is None or item is self._indicator_item:
                continue
            if isinstance(self.itemWidget(item), TrackRowWidget):
                continue  # уже материализована
            row = self._create_row(item)
            if row is None:
                continue
            self.setItemWidget(item, row)  # строго после addItem (готча 3)
            if width > 0:
                row.setFixedWidth(width)  # иначе до _sync_item_widget_widths ширина неверна
        # зона «Добавить в конце плейлиста» живёт всё время drag: новые строки не должны
        # оказаться выше неё (autoscroll материализует строки под курсором)
        if self._append_zone.isVisible():
            self._append_zone.raise_()
        # пересозданная строка курсора получает оверлей, ушедшая из окна — теряет
        self._sync_cursor_overlay()

    def _create_row(self, item: QListWidgetItem) -> TrackRowWidget | None:
        """Собирает строку из TrackRecord + item + состояния списка.

        Строка создаётся не только в populate(), а при каждой прокрутке, поэтому
        обязана восстановить ВСЁ состояние: номер/queue_index, выделение, активность,
        «новый», описание, длительность, обложку. real_index — БЕЗ строки-индикатора:
        во время drag она сдвигает item-индексы, а номер строки и queue_index обязаны
        считаться по реальным строкам (иначе «Убрать из Очереди» удалит соседнюю запись).
        """
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track_id, str):
            return None
        track = self.library.get(track_id)
        if track is None:
            return None
        real_index = self._real_index_of_item(item)
        if real_index is None:
            real_index = self.row(item)
        queue_mode = self._tag_filter is None and self.section == QUEUE_SECTION
        row = TrackRowWidget(
            track,
            real_index + 1,
            in_queue=queue_mode,
            queue_index=real_index if queue_mode else None,
            # затемнение — только в обычном All Tracks; в остальных вкладках строка обычная
            dimmed=self._hidden_dimming_active() and track.hidden,
            tags_store=self._tags_store,
        )
        row.fieldEditRequested.connect(self._on_row_field_edit_requested)
        row.fieldEditCommitted.connect(self._on_row_field_edit_committed)
        row.tagsEditRequested.connect(self._on_row_tags_requested)
        # ЛКМ по кнопкам обложки/номеру ставит курсор списка на эту строку (шаг 126) и
        # выполняет прежнее действие; ПКМ по кнопке очереди курсор не обязан менять
        row.playRequested.connect(
            lambda tid, num, it=item: self._on_row_play_clicked(it, tid, num)
        )
        row.queueRequested.connect(
            lambda tid, it=item: self._on_row_queue_clicked(it, tid)
        )
        # ПКМ по кнопке очереди — только проброс: ни очередь, ни список не мутируются,
        # решение и перерисовка остаются за MainWindow
        row.queueNextRequested.connect(self.queueNextRequested.emit)
        row.queueMoveNextRequested.connect(self.queueMoveNextRequested.emit)
        row.queueRemoveRequested.connect(
            lambda index, it=item: self._on_row_queue_remove_clicked(it, index)
        )
        row.playlistRequested.connect(
            lambda tid, num, it=item: self._on_row_playlist_clicked(it, tid, num)
        )
        # клик по номеру строки: выделение блока (номер, а не id — в Queue id дублируется)
        row.selectionToggleRequested.connect(
            lambda tid, num, it=item: self._on_row_selection_clicked(it, tid, num)
        )
        # выделение — состояние item'а, а не строки: прокрутка не должна его терять
        row.set_selected(item in self._selected_items)
        row.set_active(track.id == self._active_track_id)
        row.set_new(track.new)
        # «Потерян» — производное состояние файловой системы, в JSON не пишется:
        # при пересоздании строки (прокрутка/смена вкладки) обводка восстанавливается
        # по текущему пути. KeyError невозможен: трек уже получен через library.get.
        row.set_missing(self.library.is_track_missing(track.id))
        row.set_description(track.description)
        if track.duration_ms > 0:
            row.set_duration(track.duration_ms)
        else:
            # зонд запрашивается в момент появления строки; повторные запросы
            # дедуплицируются в DurationProbe.request/_request_missing_durations
            self.durationProbeRequested.emit(track.id)
        # обложка — только из кэша, без чтения файла; промах поднимает трек в очереди
        pixmap = self._cover_loader.cached_pixmap(track)
        if pixmap is not None:
            row.set_cover(pixmap)
        else:
            self._cover_loader.prioritize(track)
        self._rows.append(row)
        self._rows_by_track_id.setdefault(track.id, []).append(row)
        return row

    def _on_scroll_value_changed(self, value: int) -> None:
        """valueChanged скроллбара → окно видимости могло сдвинуться."""
        self._materialize_window()

    def _schedule_cover_prefetch(self, tracks: list[TrackRecord]) -> None:
        """Откладывает begin_batch на следующий цикл событий с токеном поколения.

        Серия быстрых пересборок (клики по тегам) не запускает лишние партии:
        побеждает только последняя, устаревшие _request_covers выходят по токену.
        """
        self._prefetch_tracks = tracks
        self._cover_generation += 1
        generation = self._cover_generation
        QTimer.singleShot(0, lambda: self._request_covers(generation))

    def _request_covers(self, generation: int) -> None:
        """Ставит партию превью, если пересборка всё ещё актуальна."""
        if generation != self._cover_generation:
            return  # устаревшая пересборка — не грузим
        self._cover_loader.begin_batch(
            self._prefetch_tracks,
            self.window().devicePixelRatioF(),
            (COVER_WIDTH, ROW_HEIGHT),
        )

    def _capture_view_anchor(self) -> tuple[str, int, int] | None:
        """Снимает якорь верхней видимой строки: (track_id, occurrence, offset_px).

        occurrence — номер вхождения этого id среди строк выше якоря (0 — первое):
        в Queue один id стоит в нескольких строках, поэтому поиск по id вернул бы
        не тот ряд и якорь «уехал» бы. offset_px — visualItemRect(строки).top(),
        отступ верхней строки от верхней кромки viewport; лежит в
        (-TRACK_ITEM_HEIGHT, 0] (0 — ровно по краю, отрицательное — прокручена).
        Метод только читает: populate/сигналов/записи в JSON здесь нет.
        """
        if self.count() == 0:
            return None
        # x=1 безопасен: строки на всю ширину viewport, прозрачный ROW_GAP=5 — это
        # низ item, верхняя кромка viewport всегда внутри item
        idx = self.indexAt(QPoint(1, 0))
        if not idx.isValid():
            return None  # пустой список/невидимый viewport/нулевая высота
        item = self.item(idx.row())
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track_id, str):
            return None  # строка-индикатор и прочие не-треки
        rect = self.visualItemRect(item)
        offset = rect.top()
        # sanity-гейт от устаревшей геометрии (как в баге шага 52): indexAt и
        # visualItemRect разошлись — лучше пиксельный фолбэк, чем неверный прыжок
        if offset > 0 or offset <= -TRACK_ITEM_HEIGHT:
            return None
        occurrence = 0
        for row in range(idx.row()):
            other = self.item(row)
            if (
                other is not None
                and other.data(Qt.ItemDataRole.UserRole) == track_id
            ):
                occurrence += 1
        return (track_id, occurrence, offset)

    def _restore_view_anchor(
        self, anchor: tuple[str, int, int] | None, fallback_value: int
    ) -> None:
        """Возвращает позицию просмотра по якорю; None/исчез якорь — fallback_value.

        Строка ищется по точному (track_id, occurrence), а не по первому вхождению id:
        в Queue один id стоит в нескольких строках. Формула общая: rect.top() — координата
        viewport, value() + rect.top() — координата контента, поэтому
        target = value() + rect.top() - offset_px. maximum() и геометрия строк
        обновляются синхронно после addItem с явным sizeHint — QTimer не нужен.
        Если строка не найдена (якорь и был скрыт/архивирован/удалён) — пиксельный
        фолбэк: слот якоря занимает следующая строка. Анимация стрелок
        останавливается: иначе её тики перепишут финальное значение.
        """
        sb = self.verticalScrollBar()
        target = fallback_value
        if anchor is not None:
            track_id, occurrence, offset = anchor
            seen = 0
            for row in range(self.count()):
                item = self.item(row)
                if item is None or item.data(Qt.ItemDataRole.UserRole) != track_id:
                    continue
                if seen == occurrence:
                    target = sb.value() + self.visualItemRect(item).top() - offset
                    break
                seen += 1
        target = max(0, min(target, sb.maximum()))
        self._scroll_animation.stop()
        sb.setValue(target)


    def _on_cover_resolved(self, track_id: str, pixmap: QPixmap) -> None:
        """Готовое превью от CoverLoader: ставит его во ВСЕ строки этого id.

        В Queue один id стоит в нескольких строках — превью получают все. Загрузчик
        не хранит ссылок на строки: к моменту сигнала словарь содержит только строки
        текущего populate() (при пересборке он очищается ДО clear()).
        """
        for row in self._rows_by_track_id.get(track_id, ()):
            row.set_cover(pixmap)

    def _sync_item_widget_widths(self) -> None:
        """Ширина каждого item-виджета = ширине viewport.

        Нужно, потому что QListWidget не пересчитывает ширину item-виджетов при изменении
        viewport: без этого кнопки строки остаются за правым краем (диагностика шага 21).
        Вызывается в конце populate() и на каждый Resize viewport; populate() при ресайзе
        НЕ вызывается — пересобирается только ширина.
        """
        width = self.viewport().width()
        if width <= 0:
            return
        for i in range(self.count()):
            item = self.item(i)
            widget = self.itemWidget(item)
            if widget is None or widget.width() == width:
                continue
            widget.setFixedWidth(width)

    def eventFilter(self, obj, event: QEvent) -> bool:
        """Resize viewport → синхронизация ширин строк (например, после сжатия панели
        или появления вертикального скроллбара); стрелки прокрутки переставляются."""
        if obj is self.viewport() and event.type() == QEvent.Type.Resize:
            self._materialize_window()  # высота viewport изменилась — окно видимости другое
            self._sync_item_widget_widths()
            self._update_scroll_indicators()
            self._update_empty_placeholder()  # ширина/высота заглушки — от viewport
        return super().eventFilter(obj, event)

    def _has_allowed_file(self, urls: list[QUrl]) -> bool:
        """True, если среди URL есть локальный файл с разрешённым расширением."""
        for url in urls:
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in ALLOWED_EXTENSIONS:
                return True
        return False

    def _is_files_drag(self, mime: QMimeData) -> bool:
        """True, если mime несёт хотя бы один разрешённый медиафайл (drag из проводника)."""
        return mime.hasUrls() and self._has_allowed_file(mime.urls())

    def _is_internal_drag(self, mime: QMimeData) -> bool:
        """True, если mime несёт внутреннюю перестановку: id трека, индекс очереди (Queue)
        или групповой перенос выделения."""
        return (
            mime.hasFormat(TRACK_MIME_TYPE)
            or mime.hasFormat(QUEUE_MIME_TYPE)
            or mime.hasFormat(SELECTION_MIME_TYPE)
        )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._is_files_drag(event.mimeData()):
            kind = "files"
        elif self._is_internal_drag(event.mimeData()):
            kind = "internal"
        else:
            event.ignore()
            return
        event.acceptProposedAction()
        self._drag_active = True
        self._drag_kind = kind
        self._auto_scroll_timer.start()
        self._place_append_zone()
        self._append_zone.show()
        self._append_zone.raise_()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if not (self._is_files_drag(event.mimeData()) or self._is_internal_drag(event.mimeData())):
            event.ignore()
            return
        event.acceptProposedAction()
        self._update_drop_target(event.position().toPoint())

    def _update_drop_target(self, pos: QPoint) -> None:
        """Пересчитывает зону «Добавить в конце», строку-индикатор и _target_row для точки pos
        (координаты viewport). Вызывается из dragMoveEvent и после каждого тика автопрокрутки."""
        self._place_append_zone()
        self._append_zone.show()
        # internal: индикатор разрешён во ВСЕХ вкладках (All Tracks, Archive, Queue, теговая,
        # No Tags); files: только All Tracks без фильтра (как раньше); иначе — запрещён
        if self._drag_kind == "internal":
            indicator_allowed = True
        elif self._drag_kind == "files":
            indicator_allowed = self.section == "all" and self._tag_filter is None
        else:
            indicator_allowed = False
        if not indicator_allowed:
            self._remove_insert_indicator()
            self._target_row = None
            return
        if self._append_zone.geometry().contains(pos):
            target = self._real_count()  # зона «Добавить в конце плейлиста» → в самый конец
        else:
            view_row = self._view_insert_row(pos)
            indicator_row = self.row(self._indicator_item) if self._indicator_item is not None else -1
            target = view_row - 1 if view_row > indicator_row else view_row
        if target != self._target_row:
            self._target_row = target
            if 0 <= target < self._real_count():
                self._show_insert_indicator(target)
            else:
                self._remove_insert_indicator()

    def dropEvent(self, event: QDropEvent) -> None:
        """Файловый drag регистрирует пути в библиотеке; внутренний переставляет трек:
        в Queue — по ИНДЕКСАМ очереди (move_in_queue), в секциях — по id (set_position).
        Групповой drag выделения (SELECTION_MIME_TYPE) обрабатывается первой веткой —
        до одиночных QUEUE_MIME_TYPE/TRACK_MIME_TYPE, которые остались без изменений.
        Исходные файлы не копируются и не изменяются."""
        mime = event.mimeData()
        if mime.hasFormat(SELECTION_MIME_TYPE):
            event.acceptProposedAction()
            self._apply_selection_drop(mime)
            return
        if mime.hasFormat(QUEUE_MIME_TYPE):
            event.acceptProposedAction()
            if (self._tag_filter is None and self.section == QUEUE_SECTION
                    and self._target_row is not None):
                source: int | None
                try:
                    # mime несёт десятичную строку — битый payload не должен ломать drop
                    source = int(bytes(mime.data(QUEUE_MIME_TYPE)).decode("utf-8"))
                except ValueError:
                    source = None
                queue = self.library.queue()
                drop_row = self._target_row
                if source is not None and 0 <= source < len(queue) and 0 <= drop_row <= len(queue):
                    # строка вставки считается ДО изъятия: при переносе вниз сдвигаем на 1
                    new_index = drop_row - 1 if drop_row > source else drop_row
                    if 0 <= new_index < len(queue):
                        try:
                            self.library.move_in_queue(source, new_index)
                        except ValueError:
                            pass  # диапазон уже проверен: сбой гонки не должен съедать дроп
                        else:
                            # MainWindow пересчитает _queue_index по этому преобразованию,
                            # иначе «Убрать из Очереди» и автопереход смотрят на старый индекс
                            self.queueReordered.emit(source, new_index)
            # populate() сбрасывает скролл в верх — держим вид, как в ветке секций
            scroll_value = self.verticalScrollBar().value()
            self._end_drag_visuals()
            self.populate()
            self.verticalScrollBar().setValue(scroll_value)
            return
        if self._is_internal_drag(mime):
            track_id = bytes(mime.data(TRACK_MIME_TYPE)).decode("utf-8")
            if self._tag_filter is not None:
                # теговая вкладка / No Tags: отдельного хранилища в All Tracks нет — либо ручной
                # порядок секции (tag_positions), либо прежняя перестановка в общей сортировке
                event.acceptProposedAction()
                drop_row = self._target_row
                if self.library.is_manual_sort(self._tag_filter):
                    if drop_row is None:
                        self._end_drag_visuals()  # цель не определена — JSON зря не пишем
                        return
                    target = self._manual_target_index([track_id], drop_row)
                    if target is None:
                        self._end_drag_visuals()
                        return
                    try:
                        moved = self.library.move_manual_tracks(
                            self._tag_filter, [track_id], target
                        )
                    except (KeyError, ValueError):
                        self._end_drag_visuals()  # гонка не должна съедать дроп, но и не роняет его
                        return
                    if not moved:
                        self._end_drag_visuals()  # порядок не изменился: ни populate, ни записи
                        return
                    # populate() сбрасывает скролл в верх — сохраняем вид на момент дропа
                    scroll_value = self.verticalScrollBar().value()
                    self._end_drag_visuals()
                    self.populate()
                    self.verticalScrollBar().setValue(scroll_value)
                    return
                new_position = (
                    self._all_position_for_visible_drop(track_id, drop_row)
                    if drop_row is not None else None
                )
                track = self.library.get(track_id)
                old_position = (
                    track.position
                    if track is not None and track.section == "all" else None
                )
                if new_position is None or new_position == old_position:
                    # цель не определена или позиция не изменилась — JSON зря не пишем
                    self._end_drag_visuals()
                    return
                try:
                    self.library.set_position(track_id, new_position)
                except ValueError:
                    self._end_drag_visuals()  # гонка не должна съедать дроп, но и не роняет его
                    return
                # populate() сбрасывает скролл в верх — сохраняем вид на момент дропа
                scroll_value = self.verticalScrollBar().value()
                self._end_drag_visuals()
                self.populate()
                self.verticalScrollBar().setValue(scroll_value)
                return
            if self._target_row is not None:
                old_index = self._real_index_of(track_id)  # реальный индекс, индикатор не считается
                if old_index is not None:
                    target = self._target_row
                    new_position = target - 1 if target > old_index else target
                    try:
                        self.library.set_position(track_id, new_position)
                    except ValueError:
                        pass
            event.acceptProposedAction()
            # populate() сбрасывает скролл в верх списка — сохраняем вид на момент дропа
            # (значение построчного скроллбара: строка у верхнего края viewport)
            scroll_value = self.verticalScrollBar().value()
            self._end_drag_visuals()
            self.populate()
            self.verticalScrollBar().setValue(scroll_value)
            return
        target: int | None
        if self.section == "all" and self._tag_filter is None:
            target = self._target_row if self._target_row is not None else self._real_count()
        else:
            # Архив или теговая вкладка открыты: трек всегда в конец All Tracks
            target = None
        inserted = 0
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if not path.is_file() or path.suffix.lower() not in ALLOWED_EXTENSIONS:
                continue
            try:
                if target is None:
                    self.library.add_track(path)
                else:
                    self.library.add_track(path, position=target + inserted)
            except (ValueError, OSError):
                continue
            inserted += 1
        event.acceptProposedAction()
        self._end_drag_visuals()
        self.populate()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        """Драг покинул список или отменён (Esc): убрать зону и индикатор."""
        self._end_drag_visuals()
        super().dragLeaveEvent(event)

    def _end_drag_visuals(self) -> None:
        """Единый сброс после любого drag (дроп/уход/отмена): флаги, таймер, индикатор, зона."""
        self._drag_active = False
        self._drag_kind = None
        self._auto_scroll_timer.stop()
        self._target_row = None
        self._remove_insert_indicator()
        self._append_zone.hide()

    def set_auto_scroll_speeds(self, speed_1: int, speed_2: int) -> None:
        """Задаёт скорости drag-автопрокрутки в px за тик: внешняя зона и зона у края.

        Значение не int (bool тоже не int) — соответствующее поле не меняется.
        int — кламп в [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]. Только присваивание полей:
        ни сигналов, ни populate(), ни перезапуска таймера, ни изменения зон — следующий
        тик автопрокрутки уже читает новые числа.
        """
        if not isinstance(speed_1, bool) and isinstance(speed_1, int):
            self._auto_scroll_speed_1 = max(MIN_SCROLL_SPEED, min(speed_1, MAX_SCROLL_SPEED))
        if not isinstance(speed_2, bool) and isinstance(speed_2, int):
            self._auto_scroll_speed_2 = max(MIN_SCROLL_SPEED, min(speed_2, MAX_SCROLL_SPEED))

    def set_wheel_scroll_speed(self, speed: int) -> None:
        """Задаёт скорость прокрутки списка колесом мыши (px за деление колеса, шаг 106).

        Не int (bool тоже не int) — значение не меняется. int — кламп в
        [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]. Только присваивание поля: ни populate(),
        ни сигналов; следующее событие колеса уже читает новое значение.
        """
        if isinstance(speed, bool) or not isinstance(speed, int):
            return
        self._wheel_scroll_speed = max(MIN_SCROLL_SPEED, min(speed, MAX_SCROLL_SPEED))

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Колесо мыши: вертикальная прокрутка на _wheel_scroll_speed px за деление.

        dy == 0 (горизонталь/тачпад-pixelDelta) — штатная обработка QListWidget.
        Иначе delta_px = round(dy / 120 * скорость); setValue сам клампит диапазон.
        Отрицательный angleDelta().y() (колесо вниз) увеличивает value — как раньше.
        """
        dy = event.angleDelta().y()
        if dy == 0:
            super().wheelEvent(event)
            return
        delta_px = round(dy / 120.0 * self._wheel_scroll_speed)
        sb = self.verticalScrollBar()
        sb.setValue(sb.value() - delta_px)
        event.accept()

    def _auto_scroll_tick(self) -> None:
        """Автопрокрутка у краёв списка во время drag (файлового или внутреннего): колесо при
        OLE-drag в целевое приложение не доставляется, поэтому список листается, когда курсор
        стоит в зоне автопрокрутки у верхнего/нижнего края viewport. Зон две: внутренняя
        (вплотную к краю, высота AUTO_SCROLL_ZONE_HEIGHT_2_PX) — скорость 2, внешняя (от H2
        до H1) — скорость 1. Сами скорости приходят из настроек (self._auto_scroll_speed_1/2),
        период таймера и геометрия зон — литералы. Сначала проверяются ОБЕ скоростные зоны,
        затем обе обычные: иначе при малом viewport зона скорости 2 была бы недостижима.
        Верх — минус, низ — плюс."""
        if not self._drag_active:
            self._auto_scroll_timer.stop()
            return
        viewport = self.viewport()
        pos = viewport.mapFromGlobal(QCursor.pos())
        if not viewport.rect().contains(pos):
            return  # курсор вне viewport (над скроллбаром или другой областью окна)
        height = viewport.height()
        y = pos.y()
        step = 0
        # Порядок важен: сначала обе скоростные зоны (2), потом обе обычные (1).
        # При равных скоростях верхняя зона важнее нижней; при перекрытии зон (малый
        # viewport или H2 > H1) скорость 2 важнее скорости 1 — ничего не клампим.
        if y <= AUTO_SCROLL_ZONE_HEIGHT_2_PX:
            step = -self._auto_scroll_speed_2
        elif y >= height - AUTO_SCROLL_ZONE_HEIGHT_2_PX:
            step = self._auto_scroll_speed_2
        elif y <= AUTO_SCROLL_ZONE_HEIGHT_1_PX:
            step = -self._auto_scroll_speed_1
        elif y >= height - AUTO_SCROLL_ZONE_HEIGHT_1_PX:
            step = self._auto_scroll_speed_1
        if step == 0:
            return  # в середине списка автопрокрутка не нужна
        sb = self.verticalScrollBar()
        sb.setValue(sb.value() + step)  # setValue сам ограничивается диапазоном ползунка
        self._place_append_zone()       # зона «Добавить в конце» — ребёнок viewport, при прокрутке уезжает
        self._update_drop_target(pos)   # под курсором после прокрутки другие строки — цель пересчитать

    # --- Внутренняя перестановка треков мышью (ручной QDrag) ---

    def _handle_middle_body_click(self, item: QListWidgetItem) -> None:
        """Средняя кнопка по телу строки — зеркало кнопки In/out Queue на обложке.

        В открытом Queue удаляется ИМЕННО эта запись (существующий queueRemoveRequested,
        дальше штатная цепочка панели/MainWindow); в остальных вкладках трек добавляется
        в конец очереди через существующий _on_row_add_to_queue. Воспроизведение не
        запускается, выделение и now playing не меняются.
        """
        if self.shows_queue():
            index = self._real_index_of_item(item)
            if index is None:
                return
            self.queueRemoveRequested.emit(index)
            return
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track_id, str):
            return
        self._on_row_add_to_queue(track_id)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Средняя кнопка — только по «телу» строки (не обложка/кнопки/номер/теги и не
        # прозрачный зазор ROW_GAP). QPushButton игнорирует не-левую кнопку и событие
        # всплыло бы до списка, поэтому тело проверяется геометрически (is_body_point).
        # Состояние левого drag (_press_*) и выделение не трогаются.
        if event.button() == Qt.MouseButton.MiddleButton:
            item = self.itemAt(event.position().toPoint())
            if item is not None and item is not self._indicator_item:
                row = self.itemWidget(item)
                if isinstance(row, TrackRowWidget):
                    point = row.mapFrom(self.viewport(), event.position().toPoint())
                    if (0 <= point.x() < row.width() and 0 <= point.y() < ROW_HEIGHT
                            and row.is_body_point(point)):
                        self._handle_middle_body_click(item)
                        event.accept()
                        return
            # не по телу строки: действий нет, событие уходит дальше как раньше
            super().mousePressEvent(event)
            return
        # Захват строки разрешён во ВСЕХ вкладках: в теговой и No Tags payload — id трека,
        # в Queue — индекс строки (см. _start_internal_drag); Queue/Archive работают как раньше
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            # ЛКМ по строке (тело/пустая область обложки) ставит на неё курсор списка;
            # кнопки/номер приходят сюда своими сигналами через обёртки _on_row_*_clicked.
            self._select_cursor_on_click(item)
            # Клик ЛКМ по телу НЕвыделенной строки при непустом выделении — снимаем выделение.
            # Кнопки (номер, обложка, правка, «Добавить в Очередь», «Плейлист отсюда»,
            # «Включить трек», «Убрать из Очереди») событие потребляют сами — сюда их клик
            # не долетает, поэтому эта ветка срабатывает ТОЛЬКО на «теле» строки
            # (название, описание, теги-чипы, пустая область обложки). Клик по уже
            # выделенной строке выделение НЕ снимает — иначе сломался бы групповой drag.
            # _notify_selection_changed() обязателен: _clear_selection сигнал сам не эмитит,
            # а панели нужен selectionChanged(0, total), чтобы вернуть счётчик и длительность
            # к базе из последнего set_summary.
            if (
                item is not None
                and item is not self._indicator_item
                and item not in self._selected_items
                and self._selected_items
            ):
                self._clear_selection()
                self._notify_selection_changed()
            # Порядок важен: очистка ДО записи _press_*. _press_item остаётся этой же
            # (уже невыделенной) строкой — _selection_drag_payload вернёт None,
            # пойдёт одиночный drag конкретной строки.
            self._press_item = item
            self._press_track_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)


    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (self._press_track_id is not None and self._press_pos is not None
                and event.buttons() & Qt.MouseButton.LeftButton
                and (event.position().toPoint() - self._press_pos).manhattanLength()
                    >= QApplication.startDragDistance()):
            item, track_id, press_pos = self._press_item, self._press_track_id, self._press_pos
            # один drag за нажатие: обнуляем ДО exec(), иначе вложенный цикл drag увидит прежние поля
            self._press_item = None
            self._press_track_id = None
            self._press_pos = None
            if item is not None and self.library.get(track_id) is not None:
                self._start_internal_drag(item, press_pos)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._press_item = None
        self._press_track_id = None
        self._press_pos = None
        super().mouseReleaseEvent(event)

    def _start_internal_drag(self, item: QListWidgetItem, press_pos: QPoint) -> None:
        """QDrag с картинкой НАЖАТОЙ строки: pixmap смещён на 45 px правее курсора.
        item, а не id: в Queue один id стоит в нескольких строках, и снимок по id взялся бы
        с чужой строки. Если нажата уже выделенная строка и выделено минимум две, переносится
        ВЕСЬ выделенный блок (mime SELECTION_MIME_TYPE с JSON-payload); иначе работает прежний
        одиночный перенос (в Queue — индекс очереди, в остальных вкладках — id трека).
        exec блокирует (как OLE-drag из проводника): enter/move/drop этого же списка
        приходят из цикла exec; после возврата (дроп или Esc) dragLeave не гарантирован —
        снимаем эффекты сами."""
        rect = self.visualItemRect(item)
        pixmap = self.viewport().grab(rect)  # снимок строки с кнопками как есть
        mime = QMimeData()
        payload = self._selection_drag_payload(item)
        if payload is not None:
            mime.setData(
                SELECTION_MIME_TYPE,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
        elif self._tag_filter is None and self.section == QUEUE_SECTION:
            queue_index = self._real_index_of_item(item)
            if queue_index is None:
                return
            mime.setData(QUEUE_MIME_TYPE, str(queue_index).encode("utf-8"))
        else:
            track_id = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(track_id, str):
                return
            mime.setData(TRACK_MIME_TYPE, track_id.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(pixmap)
        in_row = press_pos - rect.topLeft()
        drag.setHotSpot(QPoint(in_row.x() - INTERNAL_DRAG_RIGHT_OFFSET_PX, in_row.y()))
        drag.exec(Qt.DropAction.MoveAction)
        self._end_drag_visuals()  # отмена/дроп вне списка — единый сброс

    def row_for_track(self, track_id: str) -> int | None:
        """View-индекс строки трека по id; None — нет в списке (строка-индикатор не имеет UserRole)."""
        for i in range(self.count()):
            item = self.item(i)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == track_id:
                return i
        return None

    def update_duration(self, track_id: str, duration_ms: int) -> None:
        """Обновляет длительность у ВСЕХ строк с этим id (в Queue трек может встречаться
        несколько раз), не пересобирая список — прокрутка и выделение сохраняются."""
        for i in range(self.count()):
            item = self.item(i)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != track_id:
                continue
            row = self.itemWidget(item)
            if row is not None:
                row.set_duration(duration_ms)
        # длительность в кэш уже записана вызывающим (Library.set_duration) — футер
        # пересчитывает сумму; повторный пересчёт без видимых изменений не вреден
        self.listContentChanged.emit()

    def update_track_meta(self, track_id: str, title: str, description: str) -> None:
        """Точечно обновляет название и описание у ВСЕХ строк с этим id (дубликаты в Queue),
        без populate(): прокрутка и состав списка сохраняются."""
        for i in range(self.count()):
            item = self.item(i)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != track_id:
                continue
            row = self.itemWidget(item)
            if row is not None:
                row.set_title(title)
                row.set_description(description)

    def _real_index_of(self, track_id: str) -> int | None:
        """Реальный индекс трека; строка-индикатор пропускается; None — не найден."""
        real_index = 0
        for i in range(self.count()):
            item = self.item(i)
            if item is self._indicator_item:
                continue
            if item.data(Qt.ItemDataRole.UserRole) == track_id:
                return real_index
            real_index += 1
        return None

    def _real_index_of_item(self, item: QListWidgetItem) -> int | None:
        """Реальный индекс КОНКРЕТНОЙ строки (в Queue нужна позиция нажатой строки, а не первого
        вхождения её id); строка-индикатор пропускается; None — элемент не в этом списке."""
        real_index = 0
        for i in range(self.count()):
            current = self.item(i)
            if current is self._indicator_item:
                continue
            if current is item:
                return real_index
            real_index += 1
        return None

    def _all_position_for_visible_drop(self, track_id: str, drop_row: int) -> int | None:
        """Позиция в полном списке All Tracks по индексу вставки drop_row в ВИДИМОМ списке.

        visible — снимок _visible_ids (то, что реально нарисовано): теговая вкладка и No Tags
        нарисованы подмножеством All Tracks, повторно фильтровать библиотеку нельзя. Опорой
        служит предыдущий ВИДИМЫЙ трек в полном списке: переставляется только перетаскиваемый
        трек, относительный порядок остальных сохраняется. None — трек не из All Tracks
        (например, аномальный архивный с тегом) или опорный трек не найден: операцию не выполняем.
        """
        visible = list(self._visible_ids)  # снимок того, что реально нарисовано
        all_tracks = self.library.tracks("all")
        all_index = {track.id: index for index, track in enumerate(all_tracks)}
        old = all_index.get(track_id)
        if old is None:
            return None
        n = len(visible)
        if n == 0:
            return None
        drop_row = max(0, min(drop_row, n))
        if drop_row == 0:
            anchor = all_index.get(visible[0])
        else:
            previous = all_index.get(visible[drop_row - 1])
            anchor = None if previous is None else previous + 1
        if anchor is None:
            return None
        # set_position трактует new_position ПОСЛЕ изъятия трека: если он был выше якоря,
        # индексы ниже сдвинутся на 1 после pop
        new_position = anchor - 1 if old < anchor else anchor
        return max(0, min(new_position, len(all_tracks) - 1))

    def _manual_target_index(self, track_ids: list[str], drop_row: int) -> int | None:
        """Позиция вставки блока в РУЧНОМ порядке открытого тега/No Tag для дропа на drop_row.

        visible — снимок _visible_ids (что реально нарисовано; поиск мог отфильтровать часть
        участников). p = drop_row − число перемещаемых строк выше точки дропа, кламп
        0..len(remaining_visible); p == 0 — в начало ручного порядка, иначе опора — предыдущий
        ВИДИМЫЙ трек после изъятия блока. Возвращаемый индекс — в списке участников ПОСЛЕ
        изъятия блока (так его трактует move_manual_tracks). None — вкладка без тег-фильтра
        или опоры нет в полном списке участников: операцию не выполняем.
        """
        key = self._tag_filter
        if key is None:
            return None
        visible = list(self._visible_ids)
        moving = set(track_ids)
        remaining_visible = [track_id for track_id in visible if track_id not in moving]
        drop_row = max(0, min(drop_row, len(visible)))
        p = drop_row - sum(1 for track_id in visible[:drop_row] if track_id in moving)
        p = max(0, min(p, len(remaining_visible)))
        if p == 0:
            return 0
        anchor = remaining_visible[p - 1]
        full = [track.id for track in self.library.tracks_for_tag(key)]
        remaining_full = [track_id for track_id in full if track_id not in moving]
        if anchor not in remaining_full:
            return None
        return remaining_full.index(anchor) + 1

    # --- Групповой перенос выделенного блока ---

    def _apply_selection_drop(self, mime: QMimeData) -> None:
        """Приём нового mime-типа: блок выделенных строк переносится одним движением.

        Любой сбой (битый payload, нет точки дропа, kind не совпадает с режимом вкладки,
        меньше двух элементов, не прошли проверки) — «ничего не делать»: событие уже
        принято, эффекты drag снимаются, populate() не вызывается и JSON не пишется.
        """
        payload = self._parse_selection_payload(mime)
        drop_row = self._target_row
        if payload is None or drop_row is None:
            self._end_drag_visuals()
            return
        kind, values = payload
        queue_mode = self._tag_filter is None and self.section == QUEUE_SECTION
        if queue_mode != (kind == "queue"):
            self._end_drag_visuals()  # kind чужого режима: дроп не применяем
            return
        if queue_mode:
            self._apply_queue_block_drop(values, drop_row)
        elif self._tag_filter is not None:
            self._apply_filtered_block_drop(values, drop_row)
        else:
            self._apply_section_block_drop(values, drop_row)

    @staticmethod
    def _parse_selection_payload(mime: QMimeData) -> tuple[str, list] | None:
        """Разбирает UTF-8 JSON нового mime-типа; None — payload битый или не по схеме.

        Проверки: корректный JSON-объект, version == 1, kind ∈ {tracks, queue},
        values — список минимум из двух элементов. Исключения наружу не выпускаются.
        """
        try:
            data = json.loads(bytes(mime.data(SELECTION_MIME_TYPE)).decode("utf-8"))
        except ValueError:
            return None  # сюда же JSONDecodeError и UnicodeDecodeError
        if not isinstance(data, dict):
            return None
        version = data.get("version")
        kind = data.get("kind")
        values = data.get("values")
        if not isinstance(version, int) or isinstance(version, bool) or version != 1:
            return None
        if kind not in ("tracks", "queue"):
            return None
        if not isinstance(values, list) or len(values) < 2:
            return None
        return (kind, values)

    @staticmethod
    def _block_target_position(
        selected_indices: list[int], drop_row: int, count: int
    ) -> int | None:
        """Позиция вставки блока в списке ПОСЛЕ изъятия выделенных строк.

        p = drop_row − число выделенных строк строго выше точки дропа (диапазон 0..count-k).
        Это сохраняет относительный порядок выделенных, делает блок непрерывным, а при дропе
        внутри диапазона выделения компактирует блок в точку дропа. None — дроп вне списка.
        """
        if not 0 <= drop_row <= count:
            return None
        return drop_row - sum(1 for index in selected_indices if index < drop_row)

    def _visible_indices_of(self, track_ids: list[str]) -> list[int] | None:
        """Индексы строк этих id в текущем видимом порядке (строка-индикатор не считается:
        _visible_ids — снимок нарисованных треков). None — id нет в списке или он повторён."""
        visible = list(self._visible_ids)
        indices: list[int] = []
        for track_id in track_ids:
            try:
                index = visible.index(track_id)
            except ValueError:
                return None
            if index in indices:
                return None
            indices.append(index)
        return indices

    def _apply_section_block_drop(self, values: list, drop_row: int) -> None:
        """All Tracks / Archive: блок переносится внутри своей секции (Library.move_tracks).

        Проверяется, что каждый id существует и лежит в открытой секции, иначе — no-op.
        При реальном изменении список пересобирается, прокрутка и выделение восстанавливаются.
        """
        track_ids: list[str] = []
        for value in values:
            if not isinstance(value, str) or value in track_ids:
                self._end_drag_visuals()
                return
            track = self.library.get(value)
            if track is None or track.section != self.section:
                self._end_drag_visuals()
                return
            track_ids.append(value)
        selected_indices = self._visible_indices_of(track_ids)
        if selected_indices is None:
            self._end_drag_visuals()
            return
        position = self._block_target_position(selected_indices, drop_row, self._real_count())
        if position is None:
            self._end_drag_visuals()
            return
        try:
            moved = self.library.move_tracks(track_ids, position)
        except (KeyError, ValueError):
            self._end_drag_visuals()  # гонка не должна съедать дроп, но и не роняет его
            return
        if not moved:
            self._end_drag_visuals()  # порядок не изменился: ни populate, ни записи в JSON
            return
        scroll_value = self.verticalScrollBar().value()
        self._end_drag_visuals()
        self.populate()
        self.verticalScrollBar().setValue(scroll_value)
        self._select_items_by_ids(track_ids)  # выделение остаётся на новых местах

    def _apply_filtered_block_drop(self, values: list, drop_row: int) -> None:
        """Теговая вкладка / No Tags: отдельного хранилища нет — блок переставляется либо
        в РУЧНОМ порядке секции (move_manual_tracks), либо, если ручной режим выключен,
        в общей сортировке All Tracks через _all_position_for_visible_block.

        Все выделенные треки обязаны быть в секции all, иначе — no-op без populate().
        """
        track_ids: list[str] = []
        for value in values:
            if not isinstance(value, str) or value in track_ids:
                self._end_drag_visuals()
                return
            track = self.library.get(value)
            if track is None or track.section != "all":
                self._end_drag_visuals()
                return
            track_ids.append(value)
        key = self._tag_filter
        if key is not None and self.library.is_manual_sort(key):
            target = self._manual_target_index(track_ids, drop_row)
            if target is None:
                self._end_drag_visuals()  # цель не определена — JSON зря не пишем
                return
            try:
                moved = self.library.move_manual_tracks(key, track_ids, target)
            except (KeyError, ValueError):
                self._end_drag_visuals()
                return
            if not moved:
                self._end_drag_visuals()
                return
            scroll_value = self.verticalScrollBar().value()
            self._end_drag_visuals()
            self.populate()
            self.verticalScrollBar().setValue(scroll_value)
            self._select_items_by_ids(track_ids)  # выделение остаётся на новых местах
            return
        target = self._all_position_for_visible_block(track_ids, drop_row)
        if target is None:
            self._end_drag_visuals()  # цель не определена — JSON зря не пишем
            return
        try:
            moved = self.library.move_tracks(track_ids, target)
        except (KeyError, ValueError):
            self._end_drag_visuals()
            return
        if not moved:
            self._end_drag_visuals()
            return
        scroll_value = self.verticalScrollBar().value()
        self._end_drag_visuals()
        self.populate()
        self.verticalScrollBar().setValue(scroll_value)
        self._select_items_by_ids(track_ids)

    def _apply_queue_block_drop(self, values: list, drop_row: int) -> None:
        """Queue: блок переносится ТОЛЬКО в очереди (Library.move_queue_indices).

        values — реальные индексы очереди: проверяются уникальность и диапазон. Секции,
        позиции, теги и файлы не трогаются. После успеха выделение восстанавливается на
        новых строках p..p+k-1, а MainWindow пересчитывает _queue_index по сигналу.
        """
        queue = self.library.queue()
        indices: list[int] = []
        for value in values:
            if not isinstance(value, int) or isinstance(value, bool):
                self._end_drag_visuals()
                return
            if value in indices or not 0 <= value < len(queue):
                self._end_drag_visuals()
                return
            indices.append(value)
        indices.sort()
        position = self._block_target_position(indices, drop_row, len(queue))
        if position is None:
            self._end_drag_visuals()
            return
        try:
            moved = self.library.move_queue_indices(indices, position)
        except ValueError:
            self._end_drag_visuals()
            return
        if not moved:
            self._end_drag_visuals()  # очередь та же: ни populate, ни записи в JSON
            return
        scroll_value = self.verticalScrollBar().value()
        self._end_drag_visuals()
        self.populate()
        self.verticalScrollBar().setValue(scroll_value)
        self._select_rows(range(position, position + len(indices)))
        self.queueMultiReordered.emit(indices, position)  # очередь уже изменена

    def _all_position_for_visible_block(self, track_ids: list[str], drop_row: int) -> int | None:
        """Позиция вставки в полном списке All Tracks для БЛОКА треков из видимой вкладки.

        visible — снимок _visible_ids (теговая вкладка и No Tags нарисованы подмножеством
        All Tracks, повторно фильтровать библиотеку нельзя). Опорой служит предыдущий
        ВИДИМЫЙ трек, оставшийся после изъятия блока: переставляется только блок, порядок
        остальных сохраняется. Возвращаемая позиция — ПОСЛЕ изъятия блока. None — выделенный
        трек не из All Tracks или якорь не найден: операцию не выполняем.
        """
        visible = list(self._visible_ids)
        all_tracks = self.library.tracks("all")
        all_index = {track.id: index for index, track in enumerate(all_tracks)}
        selected_positions: list[int] = []
        for track_id in track_ids:
            position = all_index.get(track_id)
            if position is None:
                return None  # архивация/гонка: трек не в All Tracks
            selected_positions.append(position)
        selected = set(track_ids)
        remaining = [track_id for track_id in visible if track_id not in selected]
        drop_row = max(0, min(drop_row, len(visible)))
        p_visible = drop_row - sum(
            1 for track_id in visible[:drop_row] if track_id in selected
        )
        if p_visible == 0:
            target = 0  # блок уходит в начало All Tracks
        else:
            if p_visible - 1 >= len(remaining):
                return None
            anchor = all_index.get(remaining[p_visible - 1])
            if anchor is None:
                return None
            # изъятие выделенных выше якоря сдвигает его влево на их количество
            removed_before = sum(1 for position in selected_positions if position <= anchor)
            target = anchor + 1 - removed_before
        if not 0 <= target <= len(all_tracks) - len(track_ids):
            return None
        return target

    # --- Зона вставки между треками и зона «Добавить в конце плейлиста» ---

    def _real_count(self) -> int:
        """Число реальных треков в списке (строка-индикатор не считается)."""
        return self.count() - (1 if self._indicator_item is not None else 0)

    def _view_insert_row(self, pos: QPoint) -> int:
        """View-индекс вставки для точки pos (координаты viewport): верхняя половина строки i —
        вставка перед ней, нижняя половина/зазор под ней — после; ниже последней строки — в конец."""
        for i in range(self.count()):
            if pos.y() < self.visualItemRect(self.item(i)).top() + ROW_HEIGHT / 2:
                return i
        return self.count()

    def _show_insert_indicator(self, view_row: int) -> None:
        """Показывает зону вставки: пустая строка 28 px на view_row растит зазор 5 → 33 px и сдвигает
        нижние строки; по центру зоны — полоска 434x3. На момент вызова старый индикатор уже снят,
        поэтому view-индексы совпадают с реальными."""
        self._remove_insert_indicator()
        item = QListWidgetItem()
        item.setSizeHint(QSize(0, INDICATOR_ITEM_HEIGHT))
        self.insertItem(view_row, item)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QFrame()
        bar.setObjectName("dropInsertBar")
        bar.setFixedSize(INSERT_BAR_WIDTH, INSERT_BAR_HEIGHT)
        bar_top = INDICATOR_BAR_TOP_AT_START if view_row == 0 else INDICATOR_BAR_TOP
        layout.addStretch(bar_top)
        layout.addWidget(bar, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(INDICATOR_ITEM_HEIGHT - bar_top - INSERT_BAR_HEIGHT)
        container.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setItemWidget(item, container)
        self._indicator_item = item
        self._append_zone.raise_()
        # индексирующая строка сдвинула item-индексы на 1 — окно видимости могло «поехать»
        self._materialize_window()

    def _remove_insert_indicator(self) -> None:
        """Убирает строку-индикатор вместе с её контейнером (раньше контейнер утекал)."""
        item = self._indicator_item
        if item is None:
            return
        widget = self.itemWidget(item)
        if widget is not None:
            widget.hide()  # прячем сразу: не ждём deferred delete, чтобы не отрисовался «призрак» полоски
            self.removeItemWidget(item)
            widget.deleteLater()
        self.takeItem(self.row(item))
        self._indicator_item = None
        # индексы сдвинулись обратно — приводим окно видимости в соответствие
        self._materialize_window()

    def _make_append_zone(self) -> QLabel:
        """Зона «Добавить в конце плейлиста» 400x60: прижата к низу окна списка, видна только во время drag."""
        zone = QLabel(tr("track_list.append_zone"), self.viewport())
        zone.setObjectName("addToEndZone")
        zone.setAlignment(Qt.AlignmentFlag.AlignCenter)
        zone.setFixedSize(APPEND_ZONE_WIDTH, APPEND_ZONE_HEIGHT)
        zone.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        zone.hide()
        return zone

    def _place_append_zone(self) -> None:
        """Ставит зону у низа окна списка (поднята на APPEND_ZONE_BOTTOM_OFFSET),
        по горизонтали — по центру (координаты viewport)."""
        self._append_zone.setGeometry(
            (self.viewport().width() - APPEND_ZONE_WIDTH) // 2,
            self.viewport().height() - APPEND_ZONE_HEIGHT - APPEND_ZONE_BOTTOM_OFFSET,
            APPEND_ZONE_WIDTH,
            APPEND_ZONE_HEIGHT,
        )

    # --- ПКМ по строке: две–четыре кнопки 30×30 вместо контекстного меню ---

    def _ensure_actions_popup(self) -> TrackActionsPopup:
        """Лениво создаёт попап действий (один экземпляр) и подписывает его сигнал."""
        if self._actions_popup is None:
            # parent — окно: попап top-level, но не останется без родителя и не будет собран GC
            self._actions_popup = TrackActionsPopup(parent=self.window())
            self._actions_popup.actionTriggered.connect(
                self._on_action_popup_triggered
            )
        return self._actions_popup

    def _on_action_popup_triggered(self, key: str) -> None:
        """Клик кнопки попапа: контекст считывается и сразу обнуляется (анти-реэнтранси)."""
        scope = self._action_scope
        track_id = self._action_track_id
        queue_index = self._action_queue_index
        self._action_scope = None
        self._action_track_id = None
        self._action_queue_index = None
        if track_id is None:
            return
        if key == "reveal_file":
            # общая ветка для всех разделов: только показывает файл, ничего не меняя
            self._reveal_track_file(track_id)
            return
        if key == "goto_track":
            # общая ветка для всех разделов: в Queue queue_index — номер ЭТОЙ строки
            # (в списке один id стоит несколько раз), в Archive/default — None. Панель
            # чистит поле поиска и прокручивает к строке сама.
            self.gotoTrackRequested.emit(track_id, queue_index)
            return
        if scope == "queue":
            if queue_index is None:
                return
            # индекс строки зафиксирован при открытии: в Queue один id стоит в нескольких строках
            if key == "toggle_hide":
                self.queueHideRequested.emit(track_id, queue_index)
            elif key == "archive":
                self.queueArchiveRequested.emit(track_id, queue_index)
            return
        if scope == "archive":
            if key == "delete":
                self._on_context_delete(track_id)
            elif key == "restore":
                self._on_context_from_archive(track_id)
            return
        # scope == "default": All Tracks, No Tags, теговая вкладка (в т.ч. на Архиве)
        if key == "toggle_hide":
            self._on_context_toggle_hidden(track_id)
        elif key == "archive":
            self._on_context_to_archive(track_id)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """ПКМ по строке: вместо меню открывает попап из одного-четырёх кнопок 30×30.

        В Миниплеере (шаг 78, `_mini_mode`) поведение урезано: без активного поиска
        меню не открывается вовсе, при поиске — ровно одно действие «Перейти к треку».

        Таблица действий по разделам:
        - Queue (без тегового фильтра) — «Скрыть/Из Скрытых» + «В Архив»: эмитит
          queueHideRequested/queueArchiveRequested с индексом ЭТОЙ строки (MainWindow
          решает судьбу играющей записи; скрытие/архивация активной убирает её и
          включает следующую);
        - Архив (без тегового фильтра) — «Удалить» + «Из Архива»: прямые методы Library;
        - остальные (All Tracks, No Tags, теговая вкладка, теговая на Архиве) —
          «Скрыть/Из Скрытых» + «В Архив»: прямые методы Library.
        Третья кнопка «Расположение файла» (`reveal_file`) есть во всех разделах и
        показывает файл трека в Проводнике, ничего не меняя в библиотеке.
        Последняя кнопка «Перейти к треку» появляется ТОЛЬКО при активном поиске
        (непустой применённый фильтр `_search_text`, а не сырой текст поля) и стоит
        СПРАВА от действий ветки; пока дебаунс 200 мс не сработал, фильтра ещё
        нет — кнопки нет. Подпись скрытия читает track.hidden в момент открытия; само
        действие, как и раньше, перечитывает состояние в существующих обработчиках.
        """
        item = self.itemAt(event.pos())
        if item is None:
            event.ignore()  # не по строке: ни попапа, ни всплывающего меню
            return
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track_id, str):
            event.ignore()
            return
        if self._mini_mode:
            # Миниплеер (шаг 78): без поиска меню не открывается вовсе; при активном
            # поиске доступно РОВНО одно действие — «Перейти к треку» (queue_index
            # считается как в обычной ветке: в Queue — индекс ЭТОЙ строки, иначе None).
            if not self._search_text:
                event.ignore()
                return
            queue_index = None
            if self._tag_filter is None and self.section == QUEUE_SECTION:
                queue_index = self._real_index_of_item(item)
                if queue_index is None:
                    event.ignore()
                    return
            self._action_scope = "default"
            self._action_track_id = track_id
            self._action_queue_index = queue_index
            self._ensure_actions_popup().open_at(
                event.globalPos(), [("goto_track", tr("track_list.action.goto_track"))]
            )
            event.accept()
            return
        queue_index: int | None = None
        if self._tag_filter is None and self.section == QUEUE_SECTION:
            track = self.library.get(track_id)
            queue_index = self._real_index_of_item(item)
            if track is None or queue_index is None:
                event.ignore()
                return
            scope = "queue"
            actions = [
                (
                    "toggle_hide",
                    tr("track_list.action.show_hidden")
                    if track.hidden
                    else tr("track_list.action.hide"),
                ),
                ("archive", tr("track_list.action.archive")),
                ("reveal_file", tr("track_list.action.reveal_file")),
            ]
        elif self.section == "archive" and self._tag_filter is None:
            scope = "archive"
            actions = [
                ("delete", tr("track_list.action.delete")),
                ("restore", tr("track_list.action.restore")),
                ("reveal_file", tr("track_list.action.reveal_file")),
            ]
        else:
            track = self.library.get(track_id)
            if track is None:
                event.ignore()  # нужен для подписи «Скрыть/Из Скрытых»
                return
            scope = "default"
            actions = [
                (
                    "toggle_hide",
                    tr("track_list.action.show_hidden")
                    if track.hidden
                    else tr("track_list.action.hide"),
                ),
                ("archive", tr("track_list.action.archive")),
                ("reveal_file", tr("track_list.action.reveal_file")),
            ]
        # последняя кнопка — только когда фильтр РЕАЛЬНО применён (непустой _search_text):
        # текст QLineEdit до срабатывания дебаунса 200 мс ещё не фильтр, кнопки нет
        if self._search_text:
            actions.append(("goto_track", tr("track_list.action.goto_track")))
        self._action_scope = scope
        self._action_track_id = track_id
        self._action_queue_index = queue_index
        self._ensure_actions_popup().open_at(event.globalPos(), actions)
        event.accept()

    def _reveal_track_file(self, track_id: str) -> None:
        """«Расположение файла»: Проводник с выделенным файлом трека.

        Только показывает файл: populate, выделение, прокрутка, JSON и сигналы не
        трогаются (is_track_missing — чистый запрос, путь не чинит). Файла нет —
        предупреждение вместо Проводника (иначе открылась бы «чужая» папка).
        """
        try:
            path = self.library.absolute_path(track_id)
        except KeyError:
            return
        window = self.window()
        if self.library.is_track_missing(track_id):
            QMessageBox.warning(
                window,
                tr("track_list.reveal.title"),
                "\n".join([tr("track_list.reveal.missing"), str(path)]),
            )
            return
        if not reveal_file(path):
            QMessageBox.warning(
                window,
                tr("track_list.reveal.title"),
                "\n".join([tr("track_list.reveal.failed"), str(path)]),
            )

    def _on_context_toggle_hidden(self, track_id: str) -> None:
        """«Скрыть»/«Из Скрытых»: переключает флаг в библиотеке и точечно обновляет
        затемнение строк, не пересобирая список (прокрутка сохраняется)."""
        track = self.library.get(track_id)
        if track is None:
            return
        new_value = not track.hidden
        self.library.set_hidden(track_id, new_value)
        self.update_hidden(track_id, new_value)

    def _on_context_delete(self, track_id: str) -> None:
        """Полностью удаляет трек из программы и library.json. Файл на диске НЕ трогаем:
        remove_track сам перенумеровывает позиции секции и атомарно сохраняет JSON.

        После успешного удаления чистится ТОЛЬКО автоматическая обложка трека
        (delete_auto_cover_for_track по манифесту Covers/.auto_covers.json): файл,
        заменённый пользователем вручную, и обложка, нужная другому треку
        (protected_stems), не удаляются. Если remove_track бросил — обложка не трогается.
        """
        track = self.library.get(track_id)  # до удаления: путь и заголовок нужны для обложки
        try:
            self.library.remove_track(track_id)
        except (KeyError, ValueError):
            return
        if track is not None:
            # обложку другого трека с тем же stem файла не трогаем (после удаления)
            protected_stems = {
                cover_stem_keys(t.path, t.display_title)[0].casefold()
                for t in self.library.tracks()
                if cover_stem_keys(t.path, t.display_title)
            }
            delete_auto_cover_for_track(
                track.path, track.display_title, protected_stems
            )
        # трек мог стоять в очереди — её состав и метка «x/y» на панели устарели
        self.queueCompositionChanged.emit()
        self.populate(preserve_scroll=True)

    def _on_row_field_edit_requested(self, row, track_id: str, field: str) -> None:
        """Двойной клик по названию/описанию строки: начинаем inline-правку.

        Исходный текст — кастомное название (может быть "") или описание; для пустого
        названия placeholder — настоящее имя файла. Строка сама показывает редактор.
        В mini (шаг 78) inline-правка запрещена: двойной клик ничего не делает.
        """
        if self._mini_mode:
            return
        track = self.library.get(track_id)
        if track is None:
            return
        if field == "title":
            text = track.title
            placeholder = PurePath(track.path).stem
        else:
            text = track.description
            placeholder = tr("track_list.description_placeholder")
        row.begin_field_edit(field, text, placeholder)

    def _on_row_tags_requested(self, track_id: str, global_pos: QPoint) -> None:
        """Двойной клик по строке тегов: в обычном режиме пробросить сигнал панели.

        В mini (шаг 78) правка тегов двойным кликом запрещена — тихий выход.
        """
        if self._mini_mode:
            return
        self.rowTagsRequested.emit(track_id, global_pos)

    def _on_row_field_edit_committed(self, track_id: str, field: str, value: str) -> None:
        """Inline-правка строки сохранена: пишем в библиотеку и эмитим trackMetaEdited.

        Панель по сигналу точечно обновит живые строки и сообщит окну про now playing;
        список здесь не пересобирается (прокрутка и выделение сохраняются).
        """
        if self.library.get(track_id) is None:
            return
        try:
            if field == "title":
                self.library.set_title(track_id, value)
            else:
                self.library.set_description(track_id, value)
        except (KeyError, ValueError):
            return
        self.trackMetaEdited.emit(track_id)

    def _on_row_add_to_queue(self, track_id: str) -> None:
        """«Добавить в Очередь»: все вхождения трека убираются, id встаёт один раз в конец.
        Плеер не вызывается — трек не начинает играть, now playing не меняется."""
        if self.library.get(track_id) is None:
            return
        before = list(self.library.queue())
        try:
            self.library.move_to_queue_end(track_id)
        except KeyError:
            return  # ключа нет — файл и очередь не тронуты, перерисовывать нечего
        after = list(self.library.queue())
        # состав очереди изменился (id перенесён одним вхождением в конец) — метка «x/y»
        # на панели должна пересчитаться сразу, до возможной пересборки списка
        self.queueCompositionChanged.emit()
        if after != before:
            self.queueTrackAdded.emit()
        if self.shows_queue():
            # открыт Queue → показываем перенос сразу; иначе его увидят при открытии вкладки
            self.populate(preserve_scroll=True)

    def _on_context_to_archive(self, track_id: str) -> None:
        """Отправляет трек в Архив и перечитывает список."""
        self.library.archive_track(track_id)
        self.populate(preserve_scroll=True)

    def _on_context_from_archive(self, track_id: str) -> None:
        """Возвращает трек из Архива на прежнее место и перечитывает список."""
        self.library.restore_track(track_id)
        self.populate(preserve_scroll=True)

    # --- Действия списка и футера по горячим клавишам (шаг 127) ---

    def _ensure_item_row(self, item: QListWidgetItem) -> TrackRowWidget | None:
        """Возвращает живую строку item, материализуя/прокручивая её при необходимости."""
        row = self.itemWidget(item)
        if isinstance(row, TrackRowWidget):
            return row
        try:
            self.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
        except RuntimeError:
            return None
        row = self.itemWidget(item)
        if isinstance(row, TrackRowWidget):
            return row
        try:
            if self.row(item) < 0:
                return None
            row = self._create_row(item)
        except RuntimeError:
            return None
        if row is None:
            return None
        self.setItemWidget(item, row)
        if self.viewport().width() > 0:
            row.setFixedWidth(self.viewport().width())
        return row

    def _cursor_number(self, item: QListWidgetItem) -> int | None:
        """1-based номер строки item для действий списка (None — строка не в списке)."""
        index = self._real_index_of_item(item)
        return None if index is None else index + 1

    def select_all_tracks(self) -> None:
        """M: выделить ВСЕ видимые строки (не тумблер; курсор не трогается)."""
        changed = False
        for index in range(self.count()):
            item = self.item(index)
            if item is None or item is self._indicator_item:
                continue
            if not isinstance(item.data(Qt.ItemDataRole.UserRole), str):
                continue
            if item not in self._selected_items:
                self._set_item_selected(item, True)
                changed = True
        if changed:
            self._notify_selection_changed()

    def clear_selection(self) -> None:
        """N: снять выделение со всех строк (курсор не трогается); пусто — no-op."""
        if not self._selected_items:
            return
        self._clear_selection()
        self._notify_selection_changed()

    def _section_position_for_visible_block(
        self, section: str, track_ids: list[str], drop_row: int
    ) -> int | None:
        """Позиция вставки блока в полной секции (Archive) по видимому drop_row."""
        visible = list(self._visible_ids)
        section_tracks = self.library.tracks(section)
        section_index = {track.id: index for index, track in enumerate(section_tracks)}
        selected_positions: list[int] = []
        for track_id in track_ids:
            position = section_index.get(track_id)
            if position is None:
                return None
            selected_positions.append(position)
        selected = set(track_ids)
        remaining = [track_id for track_id in visible if track_id not in selected]
        drop_row = max(0, min(drop_row, len(visible)))
        p_visible = drop_row - sum(
            1 for track_id in visible[:drop_row] if track_id in selected
        )
        if p_visible == 0:
            target = 0
        else:
            if p_visible - 1 >= len(remaining):
                return None
            anchor = section_index.get(remaining[p_visible - 1])
            if anchor is None:
                return None
            removed_before = sum(1 for position in selected_positions if position <= anchor)
            target = anchor + 1 - removed_before
        if not 0 <= target <= len(section_tracks) - len(track_ids):
            return None
        return target

    def _move_visible_items(
        self, items: list[QListWidgetItem], step: int, *, is_selection: bool
    ) -> None:
        """Общий перенос одного шага вверх/вниз для курсора или блока выделенных.

        Семантика как у Drag&Drop: Queue — по реальным индексам строк, тег/No Tag —
        move_manual_tracks или move_tracks по видимому составу, All/Archive — move_tracks
        в своей секции. Края и неизменившийся порядок — no-op без populate/сигналов/save.
        """
        if step not in (-1, 1) or not items:
            return
        visible_items = self._cursor_items()
        n = len(visible_items)
        if n == 0:
            return
        position_by_object = {id(item): index for index, item in enumerate(visible_items)}
        indices = sorted(
            position_by_object[id(item)]
            for item in items
            if id(item) in position_by_object
        )
        if len(indices) != len(items):
            return
        if step < 0:
            if indices[0] == 0:
                return
            drop_row = indices[0] - 1
        else:
            if indices[-1] == n - 1:
                return
            drop_row = min(indices[-1] + 2, n)

        cursor_before = self.cursor_item()
        cursor_before_id = (
            cursor_before.data(Qt.ItemDataRole.UserRole)
            if cursor_before is not None
            else None
        )
        had_focus = self.hasFocus()
        scroll_value = self.verticalScrollBar().value()

        if self.shows_queue():
            queue = self.library.queue()
            if not queue:
                return
            moving_real: list[int] = []
            for item in items:
                index = self._real_index_of_item(item)
                if index is None or not 0 <= index < len(queue):
                    return
                moving_real.append(index)
            moving_real.sort()
            if len(set(moving_real)) != len(moving_real):
                return
            visible_real: list[int] = []
            for item in visible_items:
                index = self._real_index_of_item(item)
                if index is None:
                    return
                visible_real.append(index)
            moving_set = set(moving_real)
            p_visible = self._block_target_position(indices, drop_row, n)
            if p_visible is None:
                return
            remaining_visible_real = [
                real_index
                for pos, real_index in enumerate(visible_real)
                if pos not in set(indices)
            ]
            remaining_full = [
                index for index in range(len(queue)) if index not in moving_set
            ]
            if not remaining_visible_real:
                target = 0 if p_visible <= 0 else len(remaining_full)
            elif p_visible <= 0:
                target = remaining_full.index(remaining_visible_real[0])
            elif p_visible >= len(remaining_visible_real):
                target = remaining_full.index(remaining_visible_real[-1]) + 1
            else:
                target = remaining_full.index(remaining_visible_real[p_visible])
            if not 0 <= target <= len(remaining_full):
                return
            old_order = list(range(len(queue)))
            remaining_old = [index for index in old_order if index not in moving_set]
            new_order = (
                remaining_old[:target] + moving_real + remaining_old[target:]
            )
            old_to_new = {old: new for new, old in enumerate(new_order)}
            try:
                moved = self.library.move_queue_indices(moving_real, target)
            except (KeyError, ValueError):
                return
            if not moved:
                return
            if cursor_before is not None:
                old_cursor_index = self._real_index_of_item(cursor_before)
                if old_cursor_index in old_to_new:
                    self._cursor_queue_index = old_to_new[old_cursor_index]
                    if isinstance(cursor_before_id, str):
                        self._cursor_track_id = cursor_before_id
            else:
                old_memory = self._cursor_queue_index
                if (
                    isinstance(old_memory, int)
                    and 0 <= old_memory < len(queue)
                    and queue[old_memory] == self._cursor_track_id
                    and old_memory in old_to_new
                ):
                    self._cursor_queue_index = old_to_new[old_memory]
            if is_selection:
                selected_new = {
                    old_to_new[index]
                    for index in moving_real
                    if index in old_to_new
                }
            else:
                selected_new = set()
                for selected_item in list(self._selected_items):
                    old_index = self._real_index_of_item(selected_item)
                    if old_index in old_to_new:
                        selected_new.add(old_to_new[old_index])
            self.populate()
            self.verticalScrollBar().setValue(scroll_value)
            if selected_new:
                for index in range(self.count()):
                    item = self.item(index)
                    if item is None or item is self._indicator_item:
                        continue
                    if self._real_index_of_item(item) in selected_new:
                        self._set_item_selected(item, True)
                self._notify_selection_changed()
            if had_focus:
                self.setFocus()
            self._sync_cursor_overlay()
            self.queueMultiReordered.emit(moving_real, target)
            return

        track_ids: list[str] = []
        for item in items:
            track_id = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(track_id, str) or track_id in track_ids:
                return
            track_ids.append(track_id)
        if self._tag_filter is not None:
            for track_id in track_ids:
                track = self.library.get(track_id)
                if track is None or track.section != "all":
                    return
            key = self._tag_filter
            if self.library.is_manual_sort(key):
                target = self._manual_target_index(track_ids, drop_row)
                if target is None:
                    return
                try:
                    moved = self.library.move_manual_tracks(key, track_ids, target)
                except (KeyError, ValueError):
                    return
            else:
                target = self._all_position_for_visible_block(track_ids, drop_row)
                if target is None:
                    return
                try:
                    moved = self.library.move_tracks(track_ids, target)
                except (KeyError, ValueError):
                    return
        else:
            section = self.section
            for track_id in track_ids:
                track = self.library.get(track_id)
                if track is None or track.section != section:
                    return
            if section == "all":
                target = self._all_position_for_visible_block(track_ids, drop_row)
            else:
                target = self._section_position_for_visible_block(
                    section, track_ids, drop_row
                )
            if target is None:
                return
            try:
                moved = self.library.move_tracks(track_ids, target)
            except (KeyError, ValueError):
                return
        if not moved:
            return
        if is_selection:
            restore_ids = list(track_ids)
        else:
            restore_ids = []
            for selected_item in self._selected_items_in_view_order():
                track_id = selected_item.data(Qt.ItemDataRole.UserRole)
                if isinstance(track_id, str) and track_id not in restore_ids:
                    restore_ids.append(track_id)
        if isinstance(cursor_before_id, str):
            self._cursor_track_id = cursor_before_id
        self._cursor_queue_index = None
        self.populate()
        self.verticalScrollBar().setValue(scroll_value)
        if restore_ids:
            self._select_items_by_ids(restore_ids)
        if had_focus:
            self.setFocus()
        self._sync_cursor_overlay()

    def move_cursor_track(self, step: int) -> None:
        """Shift+Up/Down без выделения: перенести строку курсора на шаг."""
        item = self.cursor_item()
        if item is None:
            return
        self._move_visible_items([item], step, is_selection=False)

    def move_selected_tracks(self, step: int) -> None:
        """Shift+Up/Down с выделением: перенести блок выделенных строк на шаг."""
        items = self._selected_items_in_view_order()
        if not items:
            return
        self._move_visible_items(items, step, is_selection=True)

    def run_list_action(self, action_id: str) -> None:
        """Диспетчер действий списка (шаг 127); неизвестные id и previous/next tag — no-op."""
        if not isinstance(action_id, str):
            return
        if self._mini_mode and action_id in (
            "list_edit_title",
            "list_edit_description",
            "list_edit_tags",
            "list_hide_track",
            "list_archive_track",
            "list_reveal_file",
            "list_goto_track",
        ):
            return
        if action_id == "list_select_all":
            self.select_all_tracks()
            return
        if action_id == "list_clear_selection":
            self.clear_selection()
            return
        item = self.cursor_item()
        track_id = self.cursor_track_id()
        if item is None or not isinstance(track_id, str):
            return
        if action_id in ("list_move_up", "list_move_down"):
            self._move_visible_items(
                [item], -1 if action_id == "list_move_up" else 1, is_selection=False
            )
            return
        if action_id in ("list_edit_title", "list_edit_description"):
            row = self._ensure_item_row(item)
            if row is None:
                return
            field = "title" if action_id == "list_edit_title" else "description"
            self._on_row_field_edit_requested(row, track_id, field)
            return
        if action_id == "list_edit_tags":
            row = self._ensure_item_row(item)
            if row is not None:
                tags_line = getattr(row, "_tags_line", None)
                if tags_line is not None and tags_line.width() > 0:
                    anchor = tags_line.mapToGlobal(
                        QPoint(tags_line.width() // 2, tags_line.height() // 2)
                    )
                else:
                    anchor = row.mapToGlobal(QPoint(row.width() // 2, ROW_HEIGHT // 2))
            else:
                anchor = self.viewport().mapToGlobal(
                    self.visualItemRect(item).center()
                )
            if anchor == QPoint(0, 0):
                anchor = self.viewport().mapToGlobal(QPoint(1, 1))
            self._on_row_tags_requested(track_id, anchor)
            return
        if action_id in ("list_toggle_selection", "list_range_selection"):
            number = self.row(item) + 1
            if number <= 0:
                return
            self._on_selection_toggle(
                track_id, number, shift=(action_id == "list_range_selection")
            )
            return
        if action_id == "list_add_queue":
            if self.shows_queue():
                queue_index = self._real_index_of_item(item)
                if queue_index is None or self.library.get(track_id) is None:
                    return
                self.queueRemoveRequested.emit(queue_index)
            else:
                if self.library.get(track_id) is None:
                    return
                self._on_row_add_to_queue(track_id)
            return
        if action_id == "list_add_queue_next":
            if self.shows_queue():
                queue_index = self._real_index_of_item(item)
                if queue_index is None or self.library.get(track_id) is None:
                    return
                self.queueMoveNextRequested.emit(queue_index)
            else:
                self.queueNextRequested.emit(track_id)
            return
        if action_id == "list_play_playlist":
            number = self._cursor_number(item)
            if number is not None:
                self.trackPlaylistRequested.emit(track_id, number)
            return
        if action_id == "list_play_track":
            number = self._cursor_number(item)
            if number is not None:
                self.trackPlayRequested.emit(track_id, number)
            return
        if action_id in ("list_hide_track", "list_archive_track"):
            mode = self.view_mode
            if mode == "queue":
                queue_index = self._real_index_of_item(item)
                if queue_index is None or self.library.get(track_id) is None:
                    return
                if action_id == "list_hide_track":
                    self.queueHideRequested.emit(track_id, queue_index)
                else:
                    self.queueArchiveRequested.emit(track_id, queue_index)
                return
            if mode == "archive":
                if action_id == "list_hide_track":
                    self._on_context_delete(track_id)
                else:
                    self._on_context_from_archive(track_id)
                return
            if action_id == "list_hide_track":
                self._on_context_toggle_hidden(track_id)
            else:
                self._on_context_to_archive(track_id)
            return
        if action_id == "list_reveal_file":
            self._reveal_track_file(track_id)
            return
        if action_id == "list_goto_track":
            queue_index = None
            if self.shows_queue():
                queue_index = self._real_index_of_item(item)
                if queue_index is None:
                    return
            self.gotoTrackRequested.emit(track_id, queue_index)
            return


class TrackRowWidget(QWidget):
    """Виджет строки трека: блок номера 45 px, блок обложки 112×63 с hover-оверлеем
    (кнопки «Добавить в Очередь», «Плейлист отсюда», «Включить трек») и инфоколонка из
    трёх строк (название / длительность+описание / теги-чипы).
    Колонки кнопок правки в строке больше нет — строки растянуты до скроллбара.
    Название — TrackRecord.display_title (кастомное или имя файла), вторая строка —
    длительность m:ss и описание трека, третья — теги-чипы (двойной клик — редактор тегов).
    Фон строки рисует QSS #trackRow (прозрачный), поэтому строке нужен WA_StyledBackground;
    выделение — динамическое свойство selected → #trackRow[selected="true"]."""

    fieldEditRequested = pyqtSignal(object, str, str)  # row + id трека + поле ("title"/"description")
    fieldEditCommitted = pyqtSignal(str, str, str)     # id трека + поле + сохранённый текст
    tagsEditRequested = pyqtSignal(str, QPoint)        # id трека + глобальная точка двойного клика
    playRequested = pyqtSignal(str, int)               # id трека + номер строки («Включить трек»)
    queueRequested = pyqtSignal(str)                   # id трека («Добавить в Очередь»)
    playlistRequested = pyqtSignal(str, int)           # id трека + номер строки («Плейлист отсюда»)
    queueRemoveRequested = pyqtSignal(int)             # индекс очереди («Убрать из Очереди»)
    queueNextRequested = pyqtSignal(str)               # id трека: ПКМ — вставить после активного
    queueMoveNextRequested = pyqtSignal(int)           # индекс строки Queue: ПКМ — переместить после активного
    selectionToggleRequested = pyqtSignal(str, int)    # id трека + номер строки (клик по номеру)

    def __init__(
        self,
        track: TrackRecord,
        number: int,
        in_queue: bool = False,
        queue_index: int | None = None,
        dimmed: bool = False,
        tags_store: TagsStore | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._tags_store = tags_store
        # objectName + WA_StyledBackground: без них QSS-фон #trackRow не закрасится
        self.setObjectName("trackRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._track_id = track.id
        self._number = number            # визуальный номер строки (с 1) — вторая половина сигналов кликов
        self._queue_index = queue_index  # индекс этой записи в library.queue(); None — строка вне Queue
        self._dimmed = False             # текущее состояние затемнения (скрытый трек в All Tracks)
        self._selected = False           # начальное состояние — строка не выделена
        self._active = False             # «открыт в NowPlayingArea» (независимо от _selected)
        self._text_hovered = False       # hover строки: цвет номера/названия/описания
        # Inline-правка названия/описания (шаг 71): редактор живёт поверх лейбла,
        # сам лейбл НЕ скрывается (непрозрачный фон даёт QSS #inlineFieldEditor)
        self._inline_editor: InlineEdit | None = None
        self._inline_field: str | None = None   # "title" | "description"

        # Блок номера: number уже визуальный (с 1), текст центрируется кнопкой сам;
        # кнопка checkable — клик выделяет/снимает строку, решение принимает список
        number_button = QPushButton(str(number))
        number_button.setObjectName("trackNumberButton")
        number_button.setFixedSize(ROW_NUMBER_WIDTH, ROW_HEIGHT)
        number_button.setCheckable(True)
        # clicked(bool) всегда передаёт аргумент — принимаем его в слоте кнопки
        number_button.clicked.connect(self._emit_selection_toggle)
        self._number_button = number_button

        # Блок обложки: пустой прямоугольник (красится QSS-заглушкой); у cover нет layout —
        # оверлей позиционируется абсолютно, размер фиксирован
        cover = QFrame()
        cover.setObjectName("trackCover")
        cover.setFixedSize(COVER_WIDTH, ROW_HEIGHT)
        # Блок обложки — «не тело строки» для среднего клика: is_body_point поднимается
        # по родителям и сравнивает с этим полем (любой ребёнок обложки тоже отсекается)
        self._cover = cover
        # Настоящее превью 112×63 поверх QSS-заглушки #trackCover. Label создаётся ДО
        # оверлея: иначе картинка перекрыла бы hover-кнопки (порядок детей = z-order).
        cover_view = QLabel(cover)
        cover_view.setObjectName("trackCoverImage")
        cover_view.setFixedSize(COVER_WIDTH, ROW_HEIGHT)
        cover_view.setGeometry(0, 0, COVER_WIDTH, ROW_HEIGHT)
        cover_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover_view.setScaledContents(False)
        cover_view.hide()  # показывается только когда загрузчик отдал pixmap
        self._cover_view = cover_view
        overlay = QWidget(cover)
        overlay.setObjectName("coverOverlay")
        overlay.setGeometry(0, 0, COVER_WIDTH, ROW_HEIGHT)
        # иначе QSS-фон у голого QWidget не закрасится (известная готча проекта)
        overlay.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        overlay_layout = QHBoxLayout(overlay)
        overlay_layout.setContentsMargins(0, 0, 0, 0)
        overlay_layout.setSpacing(COVER_BUTTON_SPACING)
        overlay_layout.addStretch(1)  # растяжки центрируют ряд кнопок, кнопки — по вертикали

        # Первая кнопка зависит от вкладки: в Queue — «Убрать из Очереди» (индекс строки,
        # а не id: дубликаты id в очереди допустимы), в остальных — «Добавить в Очередь».
        # RightClickButton: ПКМ по кнопке — отдельное действие (вставить/переместить сразу
        # после активного) и НЕ должна открывать ПКМ-меню строки (событие не всплывает).
        queue_button = RightClickButton("In/out Queue")
        if in_queue:
            queue_button.setObjectName("coverRemoveQueueButton")
            queue_button.setToolTip(tr("track_list.cover.remove_queue_tooltip"))
            queue_button.clicked.connect(self._emit_queue_remove)
            queue_button.rightClicked.connect(self._emit_queue_move_next)
        else:
            queue_button.setObjectName("coverQueueButton")
            queue_button.setToolTip(tr("track_list.cover.queue_tooltip"))
            queue_button.clicked.connect(
                lambda checked=False: self.queueRequested.emit(self._track_id)
            )
            queue_button.rightClicked.connect(
                lambda: self.queueNextRequested.emit(self._track_id)
            )
        queue_button.setFixedSize(COVER_BUTTON_SIZE, COVER_BUTTON_SIZE)
        self._queue_button = queue_button
        overlay_layout.addWidget(queue_button)

        playlist_button = QPushButton("Start Playlist")
        playlist_button.setObjectName("coverPlaylistButton")
        playlist_button.setFixedSize(COVER_BUTTON_SIZE, COVER_BUTTON_SIZE)
        playlist_button.setToolTip(tr("track_list.cover.playlist_tooltip"))
        # номер строки обязателен: в Queue один id может стоять в нескольких строках
        playlist_button.clicked.connect(
            lambda checked=False: self.playlistRequested.emit(self._track_id, self._number)
        )
        self._playlist_button = playlist_button
        overlay_layout.addWidget(playlist_button)

        play_button = QPushButton("Play")
        play_button.setObjectName("coverPlayButton")
        play_button.setFixedSize(COVER_BUTTON_SIZE, COVER_BUTTON_SIZE)
        play_button.setToolTip(tr("track_list.cover.play_tooltip"))
        play_button.clicked.connect(
            lambda checked=False: self.playRequested.emit(self._track_id, self._number)
        )
        self._play_button = play_button
        overlay_layout.addWidget(play_button)

        overlay_layout.addStretch(1)
        overlay.hide()  # виден только у строки-курсора — управляет TrackListWidget (set_cover_hover)
        self._cover_overlay = overlay

        # Инфоколонка: 18 + 18 + 15 = 51 из 63, остаток 12 px делится двумя stretch поровну —
        # строка 1 прижата к верху, строка 2 по центру, строка 3 к низу
        info_layout = QVBoxLayout()
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setSpacing(0)
        title_label = QLabel(track.display_title)
        title_label.setObjectName("trackTitleLabel")
        title_label.setFixedHeight(TITLE_LINE_HEIGHT)
        title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._title_label = title_label
        info_row = QWidget()
        info_row_layout = QHBoxLayout(info_row)
        info_row_layout.setContentsMargins(0, 0, 0, 0)
        info_row_layout.setSpacing(INFO_PARTS_SPACING)

        duration_label = QLabel("")
        duration_label.setObjectName("trackDurationLabel")
        duration_label.setFixedHeight(INFO_LINE_HEIGHT)
        duration_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        description_label = QLabel("")
        description_label.setObjectName("trackDescriptionLabel")
        description_label.setFixedHeight(INFO_LINE_HEIGHT)
        description_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        info_row_layout.addWidget(duration_label)
        info_row_layout.addWidget(description_label, 1)

        self._duration_label = duration_label
        self._description_label = description_label
        self._info_row = info_row
        self._duration_ms = 0
        self._description = ""
        duration_label.setVisible(False)
        # Двойной клик по названию/описанию — inline-правка: QLabel сам двойной клик
        # не принимает, поэтому фильтр ставится на обоих лейблах (сравнение по объекту)
        self._title_label.installEventFilter(self)
        self._description_label.installEventFilter(self)

        info_layout.addWidget(self._title_label)
        info_layout.addStretch(1)
        info_layout.addWidget(self._info_row)
        info_layout.addStretch(1)
        tags_line = self._build_tags_line(track)
        self._tags_line = tags_line
        info_layout.addWidget(tags_line)
        # Двойной клик по строке тегов — редактор тегов трека. Теги-чипы создаются
        # TagButton(tag, draggable=False), а у него WA_TransparentForMouseEvents, поэтому
        # событие мыши получает сама trackTagsLine; координаты для попапа всё равно
        # берутся из globalPosition().
        self._tags_line.installEventFilter(self)

        # Внешний лейаут строки: spacing 0, зазоры — явными addSpacing.
        # Нижний отступ вынесен в QSS (#trackRow margin-bottom: 5px), чтобы фон
        # выделения не закрашивал прозрачный зазор между треками.
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, ROW_INFO_RIGHT_MARGIN, ROW_GAP)
        outer.setSpacing(0)
        outer.addWidget(number_button)
        outer.addWidget(cover)  # обложка вплотную к номеру
        outer.addSpacing(COVER_TO_INFO_GAP)
        outer.addLayout(info_layout, 1)

        # Overlay-обводки строки: «новый трек» и «потерянный трек» — две НЕЗАВИСИМЫЕ
        # рамки поверх строки (не QSS-бордюр у #trackRow: у строки жёсткие 63 px раскладки,
        # добавление бордюра внутрь сломало бы компоновку). WA_TransparentForMouseEvents —
        # клики/hover проходят сквозь; геометрия 0,0,width,ROW_HEIGHT: зазор ROW_GAP внизу
        # не закрашивается, обводка не прилипает к соседней строке.
        new_border = QFrame(self)
        new_border.setObjectName("trackRowNewBorder")
        new_border.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        new_border.setGeometry(0, 0, self.width(), ROW_HEIGHT)
        new_border.hide()
        self._new_border = new_border
        self._new = False   # начальное состояние — обводки нет
        # Вторая рамка независима от первой: создаётся ПОСЛЕ _new_border (по умолчанию выше),
        # но фактический z-order при одновременных флагах задают set_new/set_missing.
        missing_border = QFrame(self)
        missing_border.setObjectName("trackRowMissingBorder")
        missing_border.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        missing_border.setGeometry(0, 0, self.width(), ROW_HEIGHT)
        missing_border.hide()
        self._missing_border = missing_border
        self._missing = False   # начальное состояние — обводки потерянного трека нет

        # Цели ПОЭЛЕМЕНТНОГО затемнения (см. _apply_dimming): активная скрытая невыделенная
        # строка затемняет всё, КРОМЕ названия, — поэтому _title_label в кортеж не входит.
        # info_row несёт в себе _duration_label и _description_label.
        self._dim_targets: tuple[QWidget, ...] = (
            number_button,
            cover,
            info_row,
            tags_line,
            new_border,
            missing_border,
        )

        # Hover больше не событийный: Enter/Leave строки и её детей не нужны — оверлей
        # обложки показывает/гасит только TrackListWidget по позиции курсора
        # (таймер HOVER_SYNC_INTERVAL_MS → _row_at_global → _apply_hovered_row).
        # эффект ставится после сборки детей: затемняет строку целиком, не влияя на клики/hover
        self.set_dimmed(dimmed)
        # поверх всех детей: сначала «новая», затем «потерянная» (при обоих флагах видна она)
        self._new_border.raise_()
        self._missing_border.raise_()

    def retranslate(self, *_args) -> None:
        """Обновляет тултипы кнопок обложки на текущем языке.

        Подписи-глифы («In/out Queue», «Start Playlist», «Play») не трогаются;
        кнопка очереди выбирает ключ по objectName (Queue или обычная строка).
        """
        if self._queue_button.objectName() == "coverRemoveQueueButton":
            self._queue_button.setToolTip(tr("track_list.cover.remove_queue_tooltip"))
        else:
            self._queue_button.setToolTip(tr("track_list.cover.queue_tooltip"))
        self._playlist_button.setToolTip(tr("track_list.cover.playlist_tooltip"))
        self._play_button.setToolTip(tr("track_list.cover.play_tooltip"))

    def _emit_queue_remove(self) -> None:
        """«Убрать из Очереди»: эмитит индекс ЭТОЙ записи очереди; вне Queue (None) — ничего."""
        if self._queue_index is not None:
            self.queueRemoveRequested.emit(self._queue_index)

    def _emit_queue_move_next(self) -> None:
        """ПКМ «Убрать из Очереди»: эмитит индекс ЭТОЙ записи; вне Queue (None) — ничего."""
        if self._queue_index is not None:
            self.queueMoveNextRequested.emit(self._queue_index)

    def _emit_selection_toggle(self, checked: bool = False) -> None:
        """Клик по номеру: сообщает списку (id, номер строки).

        Состояние строки меняет ТОЛЬКО список (через set_selected): сама кнопка ничего не
        решает, поэтому номер и выделение не могут разъехаться.
        """
        self.selectionToggleRequested.emit(self._track_id, self._number)

    # --- Inline-правка названия/описания (шаг 71) ---

    def eventFilter(self, obj, event) -> bool:
        """Двойной клик ЛКМ по названию/описанию — запрос inline-правки у списка;
        двойной клик по строке тегов — запрос редактора тегов (с глобальной точкой)."""
        if obj is self._title_label or obj is self._description_label:
            if (
                event.type() == QEvent.Type.MouseButtonDblClick
                and event.button() == Qt.MouseButton.LeftButton
            ):
                field = "title" if obj is self._title_label else "description"
                self.fieldEditRequested.emit(self, self._track_id, field)
                return True
        if obj is self._tags_line:
            if (
                event.type() == QEvent.Type.MouseButtonDblClick
                and event.button() == Qt.MouseButton.LeftButton
            ):
                # globalPosition() — только внутри мышиной ветки: у не-мышиного
                # события QMouseEvent-методов нет
                global_point = event.globalPosition().toPoint()
                self.tagsEditRequested.emit(self._track_id, global_point)
                return True
        return super().eventFilter(obj, event)

    def begin_field_edit(self, field: str, text: str, placeholder: str) -> bool:
        """Показывает inline-редактор поверх лейбла поля field (title/description).

        Лейбл НЕ скрывается: редактор с непрозрачным фоном рисуется поверх него.
        Шрифт и выравнивание копируются у лейбла. False — неизвестное поле.
        """
        if field not in ("title", "description"):
            return False
        if self._inline_editor is not None:
            self.cancel_field_edit()
        label = self._title_label if field == "title" else self._description_label
        editor = InlineEdit(label.parentWidget())
        editor.start(label.geometry(), text, placeholder)
        editor.setFont(label.font())
        editor.setAlignment(label.alignment())
        editor.committed.connect(self._on_inline_committed)
        editor.cancelled.connect(self._on_inline_cancelled)
        self._inline_editor = editor
        self._inline_field = field
        return True

    def cancel_field_edit(self) -> None:
        """Отменяет текущую inline-правку (без сохранения) и снимает ссылки."""
        editor = self._inline_editor
        if editor is None:
            return
        self._inline_editor = None
        self._inline_field = None
        editor.cancel()

    def _on_inline_committed(self, value: str) -> None:
        """Редактор сохранён: ссылки снимаются, текст уходит в fieldEditCommitted."""
        field = self._inline_field
        self._inline_editor = None
        self._inline_field = None
        if field is None:
            return
        self.fieldEditCommitted.emit(self._track_id, field, value)

    def _on_inline_cancelled(self) -> None:
        """Редактор отменён: ссылки снимаются, наружу ничего не эмитится."""
        self._inline_editor = None
        self._inline_field = None

    def set_selected(self, selected: bool) -> None:
        """Выделяет/снимает выделение строки: фон #trackRow[selected="true"], checked-номер
        и цвет названия #trackTitleLabel[selected="true"].

        Идемпотентно: повторный вызов с тем же значением не переполировывает строку, но
        кнопку синхронизирует всегда (страховка от рассинхронизации checked-состояния).
        Программный setChecked не эмитит clicked, то есть повторного toggle не будет.
        Затемнение пересобирает _apply_dimming: у скрытой активной строки ветка зависит от
        selected (выделенная темнеет целиком); для нескрытой строки это no-op. Сигналов нет.
        """
        selected = bool(selected)
        self._number_button.setChecked(selected)
        if self._selected == selected:
            return
        self._selected = selected
        # динамическое свойство + повторная полировка: иначе QSS не перечитает селектор
        self.setProperty("selected", selected)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        # Название красится отдельным селектором #trackTitleLabel[selected="true"]:
        # свойство ставится и на сам _title_label, и переполировывается он же — без этого
        # QSS не перечитает селектор по dynamic property на дочернем виджете
        self._title_label.setProperty("selected", selected)
        style.unpolish(self._title_label)
        style.polish(self._title_label)
        self._title_label.update()
        # Длительность выделенной строки тоже перекрашивается (QSS: #trackDurationLabel[selected="true"])
        self._duration_label.setProperty("selected", selected)
        style.unpolish(self._duration_label)
        style.polish(self._duration_label)
        self._duration_label.update()
        # ветка затемнения зависит от selected (скрытая активная выделенная темнеет целиком),
        # поэтому раскладку эффектов пересобираем: для нескрытой строки это no-op
        self._apply_dimming()
        # selected входит в условие hover-цвета: снять/вернуть inline-цвета сразу
        self._apply_text_hover()
        self.update()

    def set_active(self, active: bool) -> None:
        """Подсвечивает строку как «открытую в NowPlayingArea»: динамическое свойство
        active ставится только на _title_label и _duration_label (строку, описание и
        теги не трогаем — фон подсветки не касается). Идемпотентно по _active;
        свойство selected на тех же лейблах сосуществует (вызовы set_selected и
        set_active независимы, порядок не важен). Затемнение пересобирает _apply_dimming
        (у скрытой активной невыделенной строки название остаётся ярким); номер-кнопка
        и сигналы не трогаются.
        """
        active = bool(active)
        if self._active == active:
            return
        self._active = active
        style = self.style()
        for label in (self._title_label, self._duration_label):
            label.setProperty("active", active)
            style.unpolish(label)
            style.polish(label)
            label.update()
        # активная скрытая невыделенная строка темнеет поэлементно (название — нет),
        # поэтому раскладку эффектов пересобираем после смены _active
        self._apply_dimming()
        # active входит в условие hover-цвета: при наведении не «залипает» чужой цвет
        self._apply_text_hover()

    def _clear_child_dim_effects(self) -> None:
        """Снимает индивидуальные QGraphicsOpacityEffect у элементов строки (если они есть)."""
        for widget in self._dim_targets:
            if widget.graphicsEffect() is not None:
                widget.setGraphicsEffect(None)

    def _apply_dimming(self) -> None:
        """Единственная точка затемнения строки: общий эффект строки либо поэлементный.

        child_mode (скрытая АКТИВНАЯ НЕВЫДЕЛЕННАЯ строка): общий эффект строки снят,
        каждый элемент из _dim_targets затемняется своим QGraphicsOpacityEffect, а
        _title_label остаётся полностью непрозрачным (полная яркость и цвет
        @cS-activeButton). Во всех остальных случаях поведение прежнее: у нескрытой
        строки эффектов нет, у обычной скрытой (и у скрытой активной ВЫДЕЛЕННОЙ) —
        ОДИН общий эффект на всю строку.
        """
        child_mode = self._dimmed and self._active and not self._selected
        self._clear_child_dim_effects()
        if not self._dimmed:
            self.setGraphicsEffect(None)
            return
        if child_mode:
            self.setGraphicsEffect(None)  # общий эффект строки снят — название не темнеет
            for widget in self._dim_targets:
                effect = QGraphicsOpacityEffect(widget)
                effect.setOpacity(HIDDEN_ROW_OPACITY)
                widget.setGraphicsEffect(effect)
            return
        # обычная скрытая строка / скрытая активная выделенная: дочерние эффекты уже сняты,
        # общий эффект строки ставим только если его ещё нет (порядок вызовов не важен)
        if self.graphicsEffect() is None:
            effect = QGraphicsOpacityEffect(self)
            effect.setOpacity(HIDDEN_ROW_OPACITY)
            self.setGraphicsEffect(effect)

    def set_dimmed(self, dimmed: bool) -> None:
        """Затемняет строку на 50% или снимает затемнение (раскладку эффектов решает
        _apply_dimming). Строка остаётся кликабельной, draggable и с hover-кнопками:
        эффект прозрачности не перехватывает события мыши."""
        dimmed = bool(dimmed)
        if self._dimmed == dimmed:
            return
        self._dimmed = dimmed
        self._apply_dimming()

    def set_cover_hover(self, visible: bool) -> None:
        """Единственная точка показа/скрытия оверлея обложки.

        Вызывается ТОЛЬКО TrackListWidget (из `_apply_cursor_overlay`): оверлей с
        кнопками действий виден только у строки под курсором мыши (приоритет над
        курсором/выделением), поэтому две строки не могут «залипнуть» с кнопками
        одновременно. Сигналов не эмитит.
        """
        self._cover_overlay.setVisible(bool(visible))

    def set_text_hover(self, visible: bool) -> None:
        """Hover-цвет номера/названия/описания строки.

        Вызывается ТОЛЬКО TrackListWidget (из `_apply_hovered_row`): владелец hover
        остаётся один. Сигналов не эмитит, фон строки/длительность/теги не трогает.
        """
        visible = bool(visible)
        if self._text_hovered == visible:
            return
        self._text_hovered = visible
        self._apply_text_hover()

    def _apply_text_hover(self) -> None:
        """Inline-цвета hover или их снятие (возврат QSS-цветов).

        Активная и выделенная строка hover-цвет не получают: их название/длительность
        красятся QSS-селекторами [active]/[selected], поэтому inline-стили снимаются.
        """
        if self._text_hovered and not self._active and not self._selected:
            self._title_label.setStyleSheet(
                f"color: {current_hover_color('cS-text')};"
            )
            hover_not_accent = current_hover_color("cS-notAccent")
            self._description_label.setStyleSheet(
                f"color: {hover_not_accent};"
            )
            self._number_button.setStyleSheet(
                f"color: {hover_not_accent};"
            )
            return
        self._title_label.setStyleSheet("")
        self._description_label.setStyleSheet("")
        self._number_button.setStyleSheet("")

    def set_cover(self, pixmap: QPixmap | None) -> None:
        """Ставит настоящее превью в блок обложки (None — вернуть QSS-заглушку).

        pixmap уже нужного размера и с devicePixelRatio (готовит CoverLoader). Label
        лежит ПОД оверлеем, поэтому после показа картинки оверлей поднимаем защитно:
        hover-кнопки обязаны остаться сверху. set_dimmed (QGraphicsOpacityEffect)
        затемняет и картинку — отдельной обработки не нужно.
        """
        if pixmap is None:
            self._cover_view.clear()
            self._cover_view.hide()
            return
        self._cover_view.setPixmap(pixmap)
        self._cover_view.show()
        self._cover_overlay.raise_()

    def set_new(self, new: bool) -> None:
        """Показывает/скрывает обводку «новый трек». Идемпотентно по _new.
        Свойства selected/dimmed/active не затрагивает; QGraphicsOpacityEffect (dimmed)
        автоматически применяется и к рамке — скрытый новый трек получит
        полупрозрачную обводку 50%, это ожидаемо. При одновременном missing=True
        рамку «потерянного» возвращаем наверх: видна синяя, жёлтая ждёт под ней."""
        new = bool(new)
        if self._new == new:
            return
        self._new = new
        self._new_border.setVisible(new)
        if new:
            self._new_border.raise_()  # на случай, если порядок z-order был сбит
            if self._missing:
                self._missing_border.raise_()

    def set_missing(self, missing: bool) -> None:
        """Показывает/скрывает обводку «потерянный трек» (файла по сохранённому пути нет).
        Идемпотентно по _missing; selected/dimmed/active/new и сигналы не трогает.
        QGraphicsOpacityEffect (dimmed) применяется к обеим рамкам автоматически."""
        missing = bool(missing)
        if self._missing == missing:
            return
        self._missing = missing
        self._missing_border.setVisible(missing)
        if missing:
            self._missing_border.raise_()

    def is_body_point(self, point: QPoint) -> bool:
        """True, если точка (в координатах строки) — «тело» строки, а не обложка/кнопка.

        Точка вне видимых 63 px (в т.ч. прозрачный зазор ROW_GAP) — не тело. Клик по
        блоку обложки (и любому его ребёнку: превью, оверлей, hover-кнопки) и по любой
        QPushButton (номер строки, теги-чипы TagButton) — не тело.
        Прозрачные overlay-рамки — не кнопки и не обложка, поэтому тело за ними есть.
        """
        if not (0 <= point.x() < self.width() and 0 <= point.y() < ROW_HEIGHT):
            return False
        child = self.childAt(point)
        while child is not None and child is not self:
            if child is self._cover or isinstance(child, QPushButton):
                return False
            child = child.parentWidget()
        return True

    def is_cover_point(self, point: QPoint) -> bool:
        """True, если точка (в координатах строки) попадает на блок обложки.

        Единственный критерий hover-оверлея строки (§5.48): обложка — прямоугольник
        `_cover.geometry()`, а превью, оверлей и его кнопки — ДЕТИ `_cover`, поэтому
        попадание в них тоже даёт True. Номер строки, инфоколонка, теги и прозрачный
        зазор ROW_GAP в геометрию обложки не входят → False.
        """
        return self._cover.geometry().contains(point)

    def resizeEvent(self, event) -> None:
        """Обе рамки обводок растянуты на ширину строки и фиксированной высоты ROW_HEIGHT
        от верхнего края (зазор ROW_GAP внизу — прозрачный, рамки его не должны
        закрашивать: иначе обводка прилипнет к соседней строке). Незавершённая
        inline-правка следует за своим лейблом (ширина строки могла измениться)."""
        editor = self._inline_editor
        if editor is not None and self._inline_field is not None:
            label = (
                self._title_label
                if self._inline_field == "title"
                else self._description_label
            )
            editor.setGeometry(label.geometry())
        super().resizeEvent(event)
        self._new_border.setGeometry(0, 0, self.width(), ROW_HEIGHT)
        self._missing_border.setGeometry(0, 0, self.width(), ROW_HEIGHT)

    def set_duration(self, duration_ms: int) -> None:
        """Обновляет только длительность строки 2 (#trackDurationLabel): мс → m:ss.

        При duration_ms == 0 лейбл пуст и скрыт — зазор не остаётся, описание прижато влево.
        """
        self._duration_ms = duration_ms
        if duration_ms > 0:
            seconds = duration_ms // 1000
            self._duration_label.setText(f"{seconds // 60}:{seconds % 60:02d}")
            self._duration_label.setVisible(True)
        else:
            self._duration_label.setText("")
            self._duration_label.setVisible(False)

    def set_title(self, title: str) -> None:
        """Обновляет только название строки (точечно, без пересборки списка)."""
        self._title_label.setText(title)

    def set_description(self, description: str) -> None:
        """Обновляет только описание строки 2 (#trackDescriptionLabel); длительность сохраняется."""
        self._description = description
        self._description_label.setText(description)


    def _build_tags_line(self, track: TrackRecord) -> QWidget:
        """Третья строка инфоколонки: теги-чипы в порядке хранения track.tags.
        No Tag не показываем (вычисляемый системный тег, в track.tags его нет);
        трек без тегов (и все треки Архива) — пустая третья строка, это нормально."""
        line = QWidget()
        line.setObjectName("trackTagsLine")
        line.setFixedHeight(TAGS_LINE_HEIGHT)
        # КРИТИЧНО: перекрывает layout-минимум по высоте, чтобы много тегов не распирали
        # строку и не двигали кнопки
        line.setMinimumSize(0, TAGS_LINE_HEIGHT)
        # Ignored по горизонтали: сумма ширин чипов не должна раздувать минимум инфоколонки —
        # невлезающие чипы скрываются за правым краем line (дети обрезаются по границе родителя)
        line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(TAG_CHIP_SPACING)
        for tag_name in track.tags:  # только явные теги, в порядке хранения
            tag_record = self._find_tag_record(tag_name)
            if tag_record is None:
                continue
            chip = TagButton(tag_record, draggable=False)
            layout.addWidget(chip)
        layout.addStretch(1)
        return line

    def _find_tag_record(self, name: str) -> TagRecord | None:
        """Ищет TagRecord по имени в глобальном хранилище; None — хранилища нет или тег не найден."""
        if self._tags_store is None:
            return None
        for tag in self._tags_store.tags():
            if tag.name == name:
                return tag
        return None

    def showEvent(self, event) -> None:
        """Строка показана (старт, смена раздела/фильтра, drag, правка тегов) — фиксируем чипы."""
        super().showEvent(event)
        self._freeze_tag_widths()

    def _freeze_tag_widths(self) -> None:
        """Ширина чипа = его sizeHint: иначе QHBoxLayout сжимает чипы ниже естественной ширины
        и теги «плющатся» вместо того, чтобы уходить за правый край trackTagsLine.
        trackTagsLine при этом остаётся с политикой Ignored и минимумом 0: чипы переполняют
        контейнер и обрезаются его правой границей, кнопки строки не выталкиваются."""
        for chip in self._tags_line.findChildren(TagButton):
            chip.ensurePolished()
            width = chip.sizeHint().width()
            if chip.minimumWidth() == width and chip.maximumWidth() == width:
                continue
            chip.setFixedWidth(width)
