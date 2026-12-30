"""Picture in Picture (шаг 77): компактное 16:9-окно плеера поверх остальных.

Окно PiP — это ОБЫЧНОЕ главное окно, у которого скрыты шапка и панель треков, а
`NowPlayingArea` показывает только видео (инфо-блок, прогресс и панель кнопок
спрятаны). Управление переносится в две прозрачные top-level полосы поверх видео —
ровно как в fullscreen (`app/fullscreen_overlay.py`), потому что `video_area` —
нативный HWND-хост mpv: обычные Qt-виджеты под ним не видны (§5.96/§5.98).

Модуль держит ВСЕ PiP-виджеты, две полосы, свои кнопки/прогресс/инфо, константы и
публичный API `PipOverlay`. Главное окно только создаёт его, передаёт данные и
показывает/прячет полосы.
"""

import html

from PyQt6.QtCore import QObject, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QMouseEvent, QResizeEvent
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.fullscreen_overlay import FullscreenOverlayBar
from app.localization import language_signals, tr
from app.now_playing import ProgressTrack, format_time_pair
from app.resize_edges import (
    cursor_for_edges,
    edges_for_window_position,
    start_system_resize_at,
)
from app.tag_row import TagButton
from app.tags_storage import TagRecord
from app.track_list import TAG_CHIP_SPACING, TAGS_LINE_HEIGHT
from app.track_panel import format_queue_position

# --- Геометрия PiP -----------------------------------------------------------
# Пропорция окна: 16:9. Минимум подобран так, чтобы нижняя полоса с зазорами
# 10 px между кнопками и от краёв окна гарантированно влезала (см. ниже).
PIP_ASPECT_NUM = 16
PIP_ASPECT_DEN = 9
# Расстояние от КНОПОК (и других элементов) до края ОКНА — 10 px. Полоса стоит
# ВПЛОТНУЮ к краю окна (шаг 80), поэтому её внутренние поля и есть эти 10 px:
# видео и фон полосы идут до самого края, а интерфейс остаётся в 10 px от него.
# Между соседними кнопками/элементами — тоже 10 px, ровно один зазор (spacing
# layout'а = 0, зазоры ставятся явными addSpacing, чтобы они не удваивались).
PIP_WINDOW_EDGE_GAP = 10
PIP_BAR_PADDING = PIP_WINDOW_EDGE_GAP  # 10
PIP_ITEM_GAP = 10
PIP_BUTTON_SIZE = 30
# Справочные суммы групп (в layout используются явные зазоры).
PIP_TOP_SIDE_WIDTH = 2 * PIP_BUTTON_SIZE + PIP_ITEM_GAP  # 70: Mini + Back
# Слот таймкода: 50 px рассчитаны на текст «59:59/59:59» при 11 px (как
# #queuePositionLabel). Длинный таймкод (например, 1:02:33/1:02:33) может
# обрезаться справа — так решил пользователь (шаг 80).
PIP_TIME_SLOT_WIDTH = 50
PIP_CONTROLS_WIDTH = 4 * PIP_BUTTON_SIZE + 3 * PIP_ITEM_GAP  # 150: Loop..Mute
PIP_TITLE_HEIGHT = 16
PIP_DESCRIPTION_HEIGHT = 14
PIP_TAGS_HEIGHT = TAGS_LINE_HEIGHT  # 15
PIP_INFO_SPACING = 2
# 10 прогресс + 10 зазор + 30 кнопки + 10 нижнее поле полосы.
PIP_BOTTOM_HEIGHT = (
    ProgressTrack.TRACK_HEIGHT
    + PIP_ITEM_GAP
    + PIP_BUTTON_SIZE
    + PIP_BAR_PADDING
)  # 10 + 10 + 30 + 10 = 60

# Минимальное окно (шаг 78): ширина 270, высота 152 (16:9). Ширина полосы 270,
# content = 270 − 2*10 = 250. Нижняя строка (шаг 79.1, без «Стоп») требует
# 50 (время) + 10 + 4×30 (Loop/Prev/Next/Mute) + 3×10 (зазоры) = 210 px, группа
# кнопок центрируется в остатке; верхняя — 64 (метка) + 10 + инфо (96) +
# 10 + 30 (Mini) + 10 + 30 (Back) = 250, то есть инфо получает 96 px и влезает.
PIP_MIN_WIDTH = 270
PIP_MIN_HEIGHT = round(PIP_MIN_WIDTH * PIP_ASPECT_DEN / PIP_ASPECT_NUM)  # 152

# Таймеры режима: опрос курсора (показ/скрытие полос) и страховка выхода.
PIP_POLL_MS = 100
PIP_EXIT_FALLBACK_MS = 150

# Инвариант: горизонтальные layout'ы строк имеют spacing = 0, а зазоры 10 px
# ставятся явными addSpacing — иначе Qt добавил бы spacing с обеих сторон
# элемента, и расстояние стало бы 20 px. Поля полосы — PIP_BAR_PADDING (10 px).


class PipElidedLabel(QLabel):
    """Однострочный лейбл PiP: полный текст в подсказке, на экране — обрезка.

    Обычный QLabel без переноса сообщает ширину ПОЛНОГО текста как
    minimumSizeHint, и длинное название диктовало бы минимум всей PiP-полосы.
    Поэтому горизонтальная политика — Ignored, minimumSizeHint.width() == 0, а
    текст обрезается по фактической ширине (`ElideRight`) с запасом 2 px.
    """

    TEXT_MARGIN = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text: str = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_full_text(self, text: str) -> None:
        """Запоминает ПОЛНЫЙ текст, обновляет подсказку и применяет обрезку."""
        self._full_text = str(text)
        # Qt рисует tooltip как rich text, если строка похожа на HTML: название
        # трека может содержать «<», «&» и кавычки — экранируем.
        self.setToolTip(html.escape(self._full_text, quote=False))
        self.updateGeometry()
        self._apply_elide()

    def sizeHint(self) -> QSize:
        """Ширина — по полному тексту с запасом под обрезку, высота — штатная."""
        metrics = self.fontMetrics()
        width = max(
            metrics.horizontalAdvance(self._full_text),
            metrics.boundingRect(self._full_text).width(),
        )
        return QSize(width + self.TEXT_MARGIN, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        """Минимальная ширина 0: лейбл не должен диктовать минимум полосы."""
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        """Обрезает полный текст по фактической ширине лейбла (ElideRight).

        При нулевой ширине (до первой раскладки) показывается полный текст: иначе
        лейбл на миг показывал бы одно многоточие. setText — только при отличии,
        иначе updateGeometry мог бы уйти в цикл ресайза.
        """
        if self.width() <= 0:
            if self.text() != self._full_text:
                self.setText(self._full_text)
            return
        available = max(0, self.width() - self.TEXT_MARGIN)
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, available
        )
        if elided != self.text():
            self.setText(elided)


class PipTagsRow(QWidget):
    """Ряд чипов тегов в PiP: сколько влезет по ширине, остальное — «…».

    Чипы — `TagButton(tag, draggable=False)`: визуал тега общий с панелью и now
    playing, но клики/правка в PiP не нужны, поэтому кнопка прозрачна для мыши.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pipTagsArea")
        self.setFixedHeight(PIP_TAGS_HEIGHT)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._tags: list[TagRecord] = []
        self._chips: list[TagButton] = []
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(TAG_CHIP_SPACING)
        # Многоточие создаётся ОДИН раз и только скрывается/показывается: его ширину
        # учитывает _apply_fit при решении, сколько чипов оставить видимыми.
        self._ellipsis = QLabel("…")
        self._ellipsis.setObjectName("pipTagsEllipsis")
        self._ellipsis.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ellipsis.setFixedHeight(PIP_TAGS_HEIGHT)
        self._ellipsis.hide()
        self._layout.addStretch(1)
        self._layout.addWidget(self._ellipsis, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addStretch(1)
        self.setVisible(False)

    def set_tags(self, tags: list[TagRecord]) -> None:
        """Задаёт теги (пересоздаёт чипы) и подсказку с полным списком."""
        self._tags = list(tags or [])
        self.setToolTip(", ".join(tag.name for tag in self._tags))
        self._rebuild()
        self.setVisible(bool(self._tags))

    def _rebuild(self) -> None:
        """Пересобирает ряд: [stretch][чипы][«…»][stretch], spacing = TAG_CHIP_SPACING."""
        while self._layout.count() > 0:
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not self._ellipsis:
                widget.deleteLater()
        self._chips = []
        self._layout.addStretch(1)
        for tag in self._tags:
            chip = TagButton(tag, draggable=False)
            self._chips.append(chip)
            self._layout.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addWidget(self._ellipsis, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addStretch(1)
        self._apply_fit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_fit()

    def _visible_count(self, width: int, reserve: int) -> int:
        """Сколько первых чипов влезает в width с зазорами и запасом reserve.

        Кроме зазоров между чипами учитываются ДВА крайних зазора layout'а: они
        стоят между растяжкой и первым чипом и между последним видимым элементом и
        растяжкой. Без них последний чип вылезал бы за ряд на 10–20 px.
        """
        used = 2 * TAG_CHIP_SPACING
        count = 0
        for chip in self._chips:
            chip.ensurePolished()
            needed = chip.sizeHint().width()
            if count:
                needed += TAG_CHIP_SPACING
            if used + needed + reserve > width:
                break
            used += needed
            count += 1
        return count

    def _apply_fit(self) -> None:
        """Показывает столько чипов, сколько влезает; не все влезли — плюс «…».

        Ширина 0 (до первой раскладки) — виден весь ряд, многоточие скрыто; пустой
        список — скрыт весь виджет (см. set_tags).
        """
        width = self.width()
        if width <= 0:
            for chip in self._chips:
                chip.setVisible(True)
            self._ellipsis.hide()
            return
        if not self._chips:
            self._ellipsis.hide()
            return
        visible = self._visible_count(width, 0)
        if visible == len(self._chips):
            for chip in self._chips:
                chip.setVisible(True)
            self._ellipsis.hide()
            return
        ellipsis_width = self._ellipsis.sizeHint().width()
        visible = self._visible_count(width, TAG_CHIP_SPACING + ellipsis_width)
        for index, chip in enumerate(self._chips):
            chip.setVisible(index < visible)
        self._ellipsis.show()


class PipBar(FullscreenOverlayBar):
    """Общая база полос PiP: ресайз окна от края полосы и курсор края.

    Внешняя кайма полосы шириной `PIP_BAR_PADDING` (10 px) не занята детьми
    content (у content те же поля 10 px), поэтому нажатие по ней получает сам
    content — обычный QWidget, событие игнорирует, и оно всплывает в полосу.
    Здесь нажатие превращается в системный resize, а движение без кнопок — в
    курсор края. Content события НЕ потребляет.

    `mouseMoveEvent` работает без зажатой ЛКМ, поэтому у полосы включён
    mouse tracking; `leaveEvent` снимает курсор края, чтобы он не «залипал»
    на content (курсор родителя наследуется детьми).
    """

    def __init__(
        self, owner: QWidget | None = None, *, edge_at_bottom: bool = False
    ) -> None:
        super().__init__(owner, edge_at_bottom=edge_at_bottom)
        self._owner_window = owner
        self.setMouseTracking(True)  # курсор края — без нажатия

    def add_content(self, widget: QWidget) -> None:
        """Content занимает ВСЮ полосу (его поля — внутри), поэтому включаем ему
        mouse tracking: иначе движения над внешней каймой не дойдут до полосы
        (content — виджет под курсором) и курсор края не обновится. События
        content не потребляет: они всплывают в `mousePressEvent`/`mouseMoveEvent`.
        """
        widget.setMouseTracking(True)
        super().add_content(widget)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """ЛКМ по внешней кайме полосы — системный resize от края окна."""
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._owner_window is not None
        ):
            if start_system_resize_at(
                self._owner_window, event.globalPosition().toPoint()
            ):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Без зажатых кнопок — курсор края окна по глобальной точке."""
        if (
            event.buttons() == Qt.MouseButton.NoButton
            and self._owner_window is not None
        ):
            edges = edges_for_window_position(
                self._owner_window, event.globalPosition().toPoint()
            )
            if edges:
                self.setCursor(cursor_for_edges(edges))
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        """Ушли с каймы (в т.ч. на content) — вернуть обычный курсор."""
        self.unsetCursor()
        super().leaveEvent(event)


class PipTopBar(PipBar):
    """Верхняя полоса PiP: метка очереди, название/описание/теги, Mini/Back.

    Наследуется от `PipBar` (та, в свою очередь, от `FullscreenOverlayBar`),
    чтобы получить прозрачное top-level окно, градиентную подложку из темы и
    ресайз от края. Высота — по фактически видимым строкам инфо: только
    кнопки/название — 50, название+описание — 52, все три — 69.
    """

    returnRequested = pyqtSignal()
    # клик по «Mini» (шаг 78): переход в Миниплеер; кнопка в PiP всегда доступна,
    # потому что PiP без активного трека не существует
    miniPlayerRequested = pyqtSignal()

    def __init__(self, owner: QWidget | None = None) -> None:
        super().__init__(owner, edge_at_bottom=False)
        self.setObjectName("pipTopOverlay")
        self._has_title = False
        self._has_description = False
        self._has_tags = False

        self.content = QWidget()
        self.content.setObjectName("pipTopContent")
        self.add_content(self.content)
        content_layout = QHBoxLayout(self.content)
        content_layout.setContentsMargins(
            PIP_BAR_PADDING,
            PIP_BAR_PADDING,
            PIP_BAR_PADDING,
            PIP_BAR_PADDING,
        )
        content_layout.setSpacing(0)

        # Слева: метка «x/y». Зазор 10 px от кнопок/центра задаётся явным
        # addSpacing: spacing layout'а = 0, поэтому зазоры не удваиваются.
        self.pipQueueLabel = QLabel("")
        self.pipQueueLabel.setObjectName("pipQueueLabel")
        self.pipQueueLabel.setFixedWidth(64)
        self.pipQueueLabel.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.pipQueueLabel.hide()
        content_layout.addWidget(
            self.pipQueueLabel, 0, Qt.AlignmentFlag.AlignTop
        )
        content_layout.addSpacing(PIP_ITEM_GAP)

        # Центр: три строки, прижаты к верхней линии (10 px от края полосы —
        # ровно столько же от края окна, полоса стоит вплотную). Растяжек нет:
        # они добавляли бы лишние 2 px к высоте.
        self.pipCenterInfo = QWidget()
        self.pipCenterInfo.setObjectName("pipCenterInfo")
        self.pipCenterInfo.setMinimumWidth(0)
        self.pipCenterInfo.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        info_layout = QVBoxLayout(self.pipCenterInfo)
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setSpacing(PIP_INFO_SPACING)

        self.pipTitleLabel = PipElidedLabel()
        self.pipTitleLabel.setObjectName("pipTitleLabel")
        self.pipTitleLabel.setFixedHeight(PIP_TITLE_HEIGHT)
        title_font = self.pipTitleLabel.font()
        title_font.setPixelSize(12)
        self.pipTitleLabel.setFont(title_font)
        self.pipTitleLabel.hide()
        info_layout.addWidget(self.pipTitleLabel)

        self.pipDescriptionLabel = PipElidedLabel()
        self.pipDescriptionLabel.setObjectName("pipDescriptionLabel")
        self.pipDescriptionLabel.setFixedHeight(PIP_DESCRIPTION_HEIGHT)
        description_font = self.pipDescriptionLabel.font()
        description_font.setPixelSize(10)
        self.pipDescriptionLabel.setFont(description_font)
        self.pipDescriptionLabel.hide()
        info_layout.addWidget(self.pipDescriptionLabel)

        self.pipTagsArea = PipTagsRow()
        info_layout.addWidget(self.pipTagsArea)
        content_layout.addWidget(
            self.pipCenterInfo, 1, Qt.AlignmentFlag.AlignTop
        )
        content_layout.addSpacing(PIP_ITEM_GAP)

        # Справа: Mini и Back по 30×30 с зазором 10, прижаты к правому краю.
        self.pipMiniButton = QPushButton("Mini")
        self.pipMiniButton.setObjectName("pipMiniButton")
        self.pipMiniButton.setFixedSize(PIP_BUTTON_SIZE, PIP_BUTTON_SIZE)
        self.pipMiniButton.setFlat(True)
        self.pipMiniButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pipMiniButton.setToolTip(tr("pip.mini_tooltip"))
        # PiP без активного трека не существует, поэтому кнопка всегда доступна (шаг 78)
        self.pipMiniButton.clicked.connect(
            lambda checked=False: self.miniPlayerRequested.emit()
        )
        content_layout.addWidget(
            self.pipMiniButton, 0, Qt.AlignmentFlag.AlignTop
        )
        content_layout.addSpacing(PIP_ITEM_GAP)

        self.pipReturnButton = QPushButton("Back")
        self.pipReturnButton.setObjectName("pipReturnButton")
        self.pipReturnButton.setFixedSize(PIP_BUTTON_SIZE, PIP_BUTTON_SIZE)
        self.pipReturnButton.setFlat(True)
        self.pipReturnButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pipReturnButton.setToolTip(tr("pip.return_tooltip"))
        self.pipReturnButton.clicked.connect(
            lambda checked=False: self.returnRequested.emit()
        )
        content_layout.addWidget(
            self.pipReturnButton, 0, Qt.AlignmentFlag.AlignTop
        )

        self._recalc_height()
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def retranslate(self, *_args) -> None:
        """Обновляет подсказки верхней полосы PiP под текущий язык."""
        self.pipMiniButton.setToolTip(tr("pip.mini_tooltip"))
        self.pipReturnButton.setToolTip(tr("pip.return_tooltip"))

    def set_queue_text(self, text: str) -> None:
        """Метка «x/y»: пустая строка скрывает её (слот освобождается центру)."""
        text = str(text or "")
        self.pipQueueLabel.setText(text)
        self.pipQueueLabel.setVisible(bool(text))

    def set_track_info(
        self, title: str, description: str, tags: list[TagRecord]
    ) -> None:
        """Название, описание и теги; пустые строки/список скрываются."""
        title = str(title or "")
        description = str(description or "")
        tags = list(tags or [])
        self._has_title = bool(title)
        self._has_description = bool(description)
        self._has_tags = bool(tags)
        self.pipTitleLabel.set_full_text(title)
        self.pipTitleLabel.setVisible(self._has_title)
        self.pipDescriptionLabel.set_full_text(description)
        self.pipDescriptionLabel.setVisible(self._has_description)
        self.pipTagsArea.set_tags(tags)
        self.pipTagsArea.setVisible(self._has_tags)
        self._recalc_height()

    def clear_info(self) -> None:
        """Скрывает все инфо-строки (трека нет) и сжимает полосу до кнопок."""
        self._has_title = False
        self._has_description = False
        self._has_tags = False
        self.pipTitleLabel.set_full_text("")
        self.pipTitleLabel.hide()
        self.pipDescriptionLabel.set_full_text("")
        self.pipDescriptionLabel.hide()
        self.pipTagsArea.set_tags([])
        self.pipTagsArea.hide()
        self._recalc_height()

    def _recalc_height(self) -> None:
        """Высота по видимым строкам: max(30, сумма + зазоры 2) + 2*10.

        Примеры: только кнопки/название — 50, название+описание — 52, все три —
        69. Поля полосы 10 px равны отступу от края окна: полоса стоит вплотную
        к нему (шаг 80). Менять высоту полосы вправе только этот метод:
        остальные виджеты её не диктуют (у лейблов фиксированная высота, ряд
        тегов — Ignored по ширине).
        """
        rows: list[int] = []
        if self._has_title:
            rows.append(PIP_TITLE_HEIGHT)
        if self._has_description:
            rows.append(PIP_DESCRIPTION_HEIGHT)
        if self._has_tags:
            rows.append(PIP_TAGS_HEIGHT)
        content_height = sum(rows) + max(0, len(rows) - 1) * PIP_INFO_SPACING
        height = max(PIP_BUTTON_SIZE, content_height) + 2 * PIP_BAR_PADDING
        self.setFixedHeight(height)


class PipBottomBar(PipBar):
    """Нижняя полоса PiP: прогресс 10 + зазор 10 + строка 30 + поле 10 (высота 60).

    Строка: время 50 px слева, затем stretch и центрированная группа
    Loop/Prev/Next/Mute; «Стоп» в PiP нет (шаг 79.1). Все соседние кнопки
    разнесены ровно на 10 px, кнопки — в 10 px от краёв окна: полоса стоит
    вплотную к краю, её поля и есть этот отступ (шаг 80). Прогресс — свой
    `ProgressTrack`; превью кадра (`previewRequested`/`previewHidden`) НЕ
    подключается: в PiP его не показываем.
    """

    seekRequested = pyqtSignal(float)
    loopToggleRequested = pyqtSignal(bool)
    previousTrackRequested = pyqtSignal()
    nextTrackRequested = pyqtSignal()
    muteToggleRequested = pyqtSignal()

    def __init__(self, owner: QWidget | None = None) -> None:
        super().__init__(owner, edge_at_bottom=True)
        self.setObjectName("pipBottomOverlay")
        self.setFixedHeight(PIP_BOTTOM_HEIGHT)
        self._position_ms = 0
        self._duration_ms = 0
        self._volume_percent = 100
        self._muted = False
        self._loop_enabled = False

        self.content = QWidget()
        self.content.setObjectName("pipBottomContent")
        self.add_content(self.content)
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(
            PIP_BAR_PADDING, 0, PIP_BAR_PADDING, PIP_BAR_PADDING
        )
        content_layout.setSpacing(0)

        self.progress = ProgressTrack()
        # Конструктор ProgressTrack выставляет minimumWidth = NOW_PLAYING_MIN_WIDTH
        # (520): без сброса в 0 окно PiP не сузилось бы.
        self.progress.setMinimumWidth(0)
        self.progress.setFixedHeight(ProgressTrack.TRACK_HEIGHT)
        self.progress.seekRequested.connect(self.seekRequested.emit)
        content_layout.addWidget(self.progress)
        content_layout.addSpacing(PIP_ITEM_GAP)

        # Строка управления (шаг 79.1): [время][10][stretch][Loop][10][Prev]
        # [10][Next][10][Mute][stretch]. «Стоп» убран, поэтому четыре кнопки
        # центрируются в остатке ряда. Spacing = 0, зазоры — явными addSpacing,
        # поэтому между любыми двумя кнопками ровно 10 px (а не 20), время —
        # в 10 px от левого края.
        controls = QWidget()
        controls.setObjectName("pipControlsRow")
        controls.setFixedHeight(PIP_BUTTON_SIZE)
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(0)

        self.pipTimeLabel = QLabel(format_time_pair(0, 0))
        self.pipTimeLabel.setObjectName("pipTimeLabel")
        self.pipTimeLabel.setFixedWidth(PIP_TIME_SLOT_WIDTH)
        self.pipTimeLabel.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        time_font = self.pipTimeLabel.font()
        time_font.setPixelSize(11)
        self.pipTimeLabel.setFont(time_font)
        controls_layout.addWidget(
            self.pipTimeLabel, 0, Qt.AlignmentFlag.AlignVCenter
        )
        controls_layout.addSpacing(PIP_ITEM_GAP)
        controls_layout.addStretch(1)

        self.pipLoopButton = QPushButton("Loop")
        self.pipLoopButton.setObjectName("pipLoopButton")
        self.pipLoopButton.setFixedSize(PIP_BUTTON_SIZE, PIP_BUTTON_SIZE)
        self.pipLoopButton.setFlat(True)
        self.pipLoopButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pipLoopButton.setCheckable(True)
        self.pipLoopButton.setChecked(False)
        self.pipLoopButton.setToolTip(tr("pip.loop_tooltip"))
        # clicked(bool) checkable-кнопки передаёт новое checked-состояние
        self.pipLoopButton.clicked.connect(self.loopToggleRequested.emit)
        controls_layout.addWidget(
            self.pipLoopButton, 0, Qt.AlignmentFlag.AlignVCenter
        )
        controls_layout.addSpacing(PIP_ITEM_GAP)

        self.pipPrevButton = QPushButton("Prev")
        self.pipPrevButton.setObjectName("pipPrevButton")
        self.pipPrevButton.setFixedSize(PIP_BUTTON_SIZE, PIP_BUTTON_SIZE)
        self.pipPrevButton.setFlat(True)
        self.pipPrevButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pipPrevButton.setToolTip(tr("pip.previous_track_tooltip"))
        self.pipPrevButton.clicked.connect(
            lambda checked=False: self.previousTrackRequested.emit()
        )
        controls_layout.addWidget(
            self.pipPrevButton, 0, Qt.AlignmentFlag.AlignVCenter
        )
        controls_layout.addSpacing(PIP_ITEM_GAP)

        self.pipNextButton = QPushButton("Next")
        self.pipNextButton.setObjectName("pipNextButton")
        self.pipNextButton.setFixedSize(PIP_BUTTON_SIZE, PIP_BUTTON_SIZE)
        self.pipNextButton.setFlat(True)
        self.pipNextButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pipNextButton.setToolTip(tr("pip.next_track_tooltip"))
        self.pipNextButton.clicked.connect(
            lambda checked=False: self.nextTrackRequested.emit()
        )
        controls_layout.addWidget(
            self.pipNextButton, 0, Qt.AlignmentFlag.AlignVCenter
        )
        controls_layout.addSpacing(PIP_ITEM_GAP)

        self.pipMuteButton = QPushButton("")
        self.pipMuteButton.setObjectName("pipMuteButton")
        self.pipMuteButton.setFixedSize(PIP_BUTTON_SIZE, PIP_BUTTON_SIZE)
        self.pipMuteButton.setFlat(True)
        self.pipMuteButton.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pipMuteButton.setToolTip(tr("pip.mute_tooltip"))
        self.pipMuteButton.clicked.connect(
            lambda checked=False: self.muteToggleRequested.emit()
        )
        controls_layout.addWidget(
            self.pipMuteButton, 0, Qt.AlignmentFlag.AlignVCenter
        )
        # Кнопки Loop/Prev/Next/Mute центрируются в нижней полосе: после mute
        # растяжка добирает остаток, а «Стоп» в PiP больше нет.
        controls_layout.addStretch(1)

        content_layout.addWidget(controls)
        self._update_mute_button()
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def retranslate(self, *_args) -> None:
        """Обновляет подсказки нижней полосы PiP под текущий язык.

        Текст mute-кнопки (число/0) не меняется — только подсказка по `_muted`.
        """
        self.pipLoopButton.setToolTip(tr("pip.loop_tooltip"))
        self.pipPrevButton.setToolTip(tr("pip.previous_track_tooltip"))
        self.pipNextButton.setToolTip(tr("pip.next_track_tooltip"))
        self.pipMuteButton.setToolTip(
            tr("pip.unmute_tooltip")
            if self._muted
            else tr("pip.mute_tooltip")
        )

    # --- Данные полосы ---

    def set_progress(self, fraction: float) -> None:
        """Заполнение дорожки прогресса (делегирует в ProgressTrack)."""
        self.progress.set_fraction(fraction)

    def set_duration_ms(self, duration_ms: int) -> None:
        """Длительность для индикатора времени И для самого ProgressTrack.

        `ProgressTrack` хранит свою длительность отдельно: без этого вызова его
        `_duration_ms` остаётся 0, и клик по дорожке не перематывает (клик
        обрабатывается только при известной длительности).
        """
        self._duration_ms = max(0, int(duration_ms))
        self.progress.set_duration_ms(self._duration_ms)
        self._refresh_time_label()

    def set_position_ms(self, position_ms: int) -> None:
        """Позиция для индикатора времени (сигналов не эмитит)."""
        self._position_ms = max(0, int(position_ms))
        self._refresh_time_label()

    def _refresh_time_label(self) -> None:
        """Текст «прогресс/длительность» через общий format_time_pair."""
        position_ms = self._position_ms
        if self._duration_ms > 0:
            position_ms = min(position_ms, self._duration_ms)
        self.pipTimeLabel.setText(format_time_pair(position_ms, self._duration_ms))

    def set_loop_enabled(self, enabled: bool) -> None:
        """Синхронизация checkable-кнопки (setChecked НЕ эмитит clicked)."""
        self._loop_enabled = bool(enabled)
        self.pipLoopButton.setChecked(self._loop_enabled)

    def set_volume(self, percent: int) -> None:
        """Громкость 0..200; число на mute-кнопке — процент (0 при mute)."""
        self._volume_percent = max(0, min(200, int(percent)))
        self._update_mute_button()

    def set_muted(self, muted: bool) -> None:
        """Mute; сохранённая громкость не теряется — она нужна после размута."""
        self._muted = bool(muted)
        self._update_mute_button()

    def _update_mute_button(self) -> None:
        """Текст и подсказка mute-кнопки: 0 при mute, иначе процент громкости."""
        self.pipMuteButton.setText(
            "0" if self._muted else str(self._volume_percent)
        )
        self.pipMuteButton.setToolTip(
            tr("pip.unmute_tooltip")
            if self._muted
            else tr("pip.mute_tooltip")
        )


class PipOverlay(QObject):
    """Владеет двумя полосами PiP и передаёт им данные; окно только зовёт методы.

    Полосы создаются в конструкторе скрытыми и живут до конца окна. Сигналы
    кнопок пробрасываются наружу один в один, поэтому MainWindow подключает
    `pip_overlay.loopToggleRequested` и т.д. вместо доступа к кнопкам.
    """

    returnRequested = pyqtSignal()
    # клик по «Mini» верхней полосы: переход в Миниплеер (шаг 78)
    miniPlayerRequested = pyqtSignal()
    seekRequested = pyqtSignal(float)
    loopToggleRequested = pyqtSignal(bool)
    previousTrackRequested = pyqtSignal()
    nextTrackRequested = pyqtSignal()
    muteToggleRequested = pyqtSignal()

    def __init__(self, owner: QWidget | None = None) -> None:
        super().__init__(owner)
        self._top = PipTopBar(owner)
        self._bottom = PipBottomBar(owner)
        self._rect = QRect()
        self._top.returnRequested.connect(self.returnRequested.emit)
        self._top.miniPlayerRequested.connect(self.miniPlayerRequested.emit)
        self._bottom.seekRequested.connect(self.seekRequested.emit)
        self._bottom.loopToggleRequested.connect(self.loopToggleRequested.emit)
        self._bottom.previousTrackRequested.connect(
            self.previousTrackRequested.emit
        )
        self._bottom.nextTrackRequested.connect(self.nextTrackRequested.emit)
        self._bottom.muteToggleRequested.connect(self.muteToggleRequested.emit)

    @property
    def bars(self) -> tuple[QWidget, ...]:
        """Обе полосы — для регистрации колеса в PlaybackHotkeys."""
        return (self._top, self._bottom)

    @property
    def is_visible(self) -> bool:
        """Видны ли обе полосы (скрываются/показываются только вместе)."""
        return self._top.isVisible() and self._bottom.isVisible()

    # --- Геометрия ---

    def place(self, x: int, y: int, width: int, height: int) -> None:
        """Запоминает прямоугольник окна и ставит полосы внутрь него.

        Верхняя полоса — (x, y), нижняя — (x, y + height − 60); обе шириной
        width, вплотную к краям окна (шаг 80). Высоту верхней задаёт её
        содержимое, нижней — `PIP_BOTTOM_HEIGHT`.
        """
        self._rect = QRect(int(x), int(y), max(0, int(width)), max(0, int(height)))
        self._place_bars()

    def _place_bars(self) -> None:
        """Переставляет полосы по запомненному прямоугольнику (без показа).

        Никаких отступов от краёв: полосы стоят вплотную, ширину не урезаем.
        Внутренние поля полос (10 px) дают тот же отступ интерфейсу, а видео и
        фон идут до самого края окна.
        """
        if self._rect.isEmpty():
            return
        x = self._rect.x()
        y = self._rect.y()
        self._top.place(x, y, self._rect.width())
        self._bottom.place(
            x, y + self._rect.height() - PIP_BOTTOM_HEIGHT, self._rect.width()
        )

    def show_overlay(self) -> None:
        """Идемпотентно: переставить полосы, показать обе и поднять их."""
        self._place_bars()
        self._top.show()
        self._bottom.show()
        self._top.raise_()
        self._bottom.raise_()

    def hide_overlay(self) -> None:
        """Идемпотентно спрятать обе полосы."""
        self._top.hide()
        self._bottom.hide()

    # --- Данные ---

    def set_track_info(
        self, title: str, description: str, tags: list[TagRecord]
    ) -> None:
        """Инфо трека в верхней полосе; полоса могла изменить высоту — переставить."""
        self._top.set_track_info(title, description, tags)
        self._place_bars()

    def clear_track_info(self) -> None:
        """Скрыть название/описание/теги и переставить верхнюю полосу."""
        self._top.clear_info()
        self._place_bars()

    def set_queue_position(
        self, position: int | None, total: int, has_track: bool
    ) -> None:
        """Метка «x/y»: нет активного трека или пустой текст — метка скрыта."""
        text = format_queue_position(position, total) if has_track else ""
        self._top.set_queue_text(text)
        self._place_bars()

    def set_progress(self, fraction: float) -> None:
        """Заполнение прогресса PiP."""
        self._bottom.set_progress(fraction)

    def set_duration_ms(self, duration_ms: int) -> None:
        """Длительность в индикаторе времени PiP."""
        self._bottom.set_duration_ms(duration_ms)

    def set_position_ms(self, position_ms: int) -> None:
        """Позиция в индикаторе времени PiP."""
        self._bottom.set_position_ms(position_ms)

    def set_loop_enabled(self, enabled: bool) -> None:
        """Состояние кнопки «Цикл» в PiP."""
        self._bottom.set_loop_enabled(enabled)

    def set_volume(self, percent: int) -> None:
        """Громкость в PiP (число на mute-кнопке)."""
        self._bottom.set_volume(percent)

    def set_muted(self, muted: bool) -> None:
        """Mute в PiP."""
        self._bottom.set_muted(muted)
