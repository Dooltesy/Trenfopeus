"""Левая область окна: зона «играющий сейчас трек» (только верстка, без логики плеера)."""

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QMouseEvent, QResizeEvent
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.fullscreen_overlay import (
    CONTROLS_OVERLAY_OBJECT_NAME,
    INFO_OVERLAY_OBJECT_NAME,
    FullscreenOverlayBar,
)
from app.inline_edit import InlineEdit
from app.localization import language_signals, random_tip, tip_text, tr
from app.resize_edges import (
    cursor_for_edges,
    edges_for_window_position,
    start_system_resize_at,
)
from app.tags_storage import TagRecord
from app.theme import current_hover_color, current_pressed_color
from app.track_list import TAG_CHIP_SPACING, TAGS_LINE_HEIGHT
from app.tag_row import TagButton
from app.tooltips import InstantTooltipPopup, hide_instant_tooltips

NOW_PLAYING_MIN_WIDTH = 440

# Заглушка пустого описания (шаг 71, ключ now_playing.description_placeholder):
# двойной клик по заглушке открывает редактор с пустым текстом.
# Заглушка строки тегов (шаг 76, ключ now_playing.tags_placeholder): видна только
# у активного трека без тегов и только в оконном режиме — двойной клик по ней
# (как и по чипам) открывает редактор тегов.

# Ширина слота индикатора времени: 62 px хватает тексту «59:59/59:59» (59 px
# при 12 px Segoe UI), но не раздувает минимум панели управления.
TIME_LABEL_MIN_WIDTH = 62

# Шаг сетки панели управления. Зазоры ставятся явными addSpacing(CONTROLS_GAP),
# а spacing layout'а = 0: иначе Qt добавляет по spacing с КАЖДОЙ стороны даже
# сжатой в 0 полосы громкости, и минимум панели вырастает на лишние 10 px.
CONTROLS_GAP = 10

# Задержка одиночного клика по видео, мс. Задаётся напрямую — ставь сколько нужно.
# Важно: она должна быть больше системного интервала двойного клика (Windows: Панель
# управления → Мышь, обычно 500 мс), иначе на двойном клике пауза сработает раньше
# fullscreen. При 500 и меньше — двойной клик будет сначала ставить паузу.
VIDEO_CLICK_DELAY_MS = 250

def format_timecode(position_ms: int) -> str:
    """Таймкод подсказки: h:mm:ss при часе и более, иначе m:ss; отрицательное — 0."""
    total_seconds = max(0, int(position_ms)) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def format_time_pair(position_ms: int, duration_ms: int) -> str:
    """Индикатор времени «прогресс/длительность» (пример 0:34/1:30) на базе format_timecode.

    Позиция клампится в 0..duration_ms, когда длительность известна; форматирование
    не дублируется — оба числа проходят через format_timecode.
    """
    position_ms = max(0, int(position_ms))
    duration_ms = max(0, int(duration_ms))
    if duration_ms > 0:
        position_ms = min(position_ms, duration_ms)
    return f"{format_timecode(position_ms)}/{format_timecode(duration_ms)}"


class TimecodePopup(InstantTooltipPopup):
    """Таймкод на дорожке прогресса (стиль `#nowPlayingTimecodePopup`)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("nowPlayingTimecodePopup")

    def show_timecode(self, text: str, cursor_global: QPoint) -> None:
        self.show_text(text, cursor_global)


class ProgressTrack(QWidget):
    """Дорожка прогресса: фон-дорожка + дочерняя заливка, ширина зависит от fraction.

    Наведение показывает таймкод позиции, клик ЛКМ — seek: заливка двигается сразу,
    а MainWindow перематывает плеер по сигналу seekRequested.
    """

    seekRequested = pyqtSignal(float)  # доля 0.0..1.0, куда перемотать
    # (позиция мс, глобальная точка курсора) — превью кадра; играющий трек не трогаем
    previewRequested = pyqtSignal(int, QPoint)
    # курсор ушёл с дорожки / началась перемотка — превью спрятать
    previewHidden = pyqtSignal()

    TRACK_HEIGHT = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("nowPlayingProgressBar")
        self.setFixedHeight(self.TRACK_HEIGHT)
        # Подкласс QWidget: без этого атрибута QSS не красит фон
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(NOW_PLAYING_MIN_WIDTH)
        self._fraction = 0.0
        self._duration_ms = 0  # длительность для подсказки; 0 — неизвестна
        self._dragging: bool = False
        self._hovered: bool = False
        self._pressed: bool = False
        # Своя подсказка времени вместо системного QToolTip (тот появляется с задержкой).
        self._timecode_popup = TimecodePopup(self)
        self._fill = QWidget(self)
        self._fill.setObjectName("nowPlayingProgressFill")
        self._fill.setFixedHeight(self.TRACK_HEIGHT)
        # клик по закрашенной части должен попадать в саму дорожку, а не в заливку
        self._fill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # Внутренняя нижняя обводка НЕзаполненной правой части (цвет @cS-background).
        # Отдельный 1px-виджет, а не border у дорожки: бордюр закрасил бы и левую часть.
        self._unfilled_line = QWidget(self)
        self._unfilled_line.setObjectName("nowPlayingProgressUnfilledLine")
        # Подкласс QWidget: без этого атрибута QSS не закрасит фон линии.
        self._unfilled_line.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, True
        )
        self._unfilled_line.setFixedHeight(1)
        self._unfilled_line.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_duration_ms(self, duration_ms: int) -> None:
        """Сохраняет длительность для подсказки (0 — подсказки нет)."""
        self._duration_ms = max(0, int(duration_ms))

    def set_fraction(self, fraction: float) -> None:
        """Клампит fraction в 0.0..1.0 и пересчитывает ширину заливки."""
        self._fraction = max(0.0, min(1.0, fraction))
        self._apply_fill_geometry()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_fill_geometry()

    def _apply_fill_geometry(self) -> None:
        fill_width = round(self.width() * self._fraction)
        self._fill.setGeometry(0, 0, fill_width, self.height())
        # Линия идёт ровно по НЕзаполненной части — от края заливки до правого края.
        self._unfilled_line.setGeometry(
            fill_width,
            max(0, self.height() - 1),
            max(0, self.width() - fill_width),
            1,
        )

    def _fraction_at(self, x: float) -> float:
        """Доля x по ширине дорожки, кламп 0.0..1.0."""
        if self.width() <= 0:
            return 0.0
        return max(0.0, min(1.0, x / self.width()))

    def _apply_fill_hover(self) -> None:
        """Цвет ТОЛЬКО дочерней заливки: pressed → hover → сброс к QSS."""
        if self._pressed:
            color = current_pressed_color("cS-buttons")
        elif self._hovered:
            color = current_hover_color("cS-buttons")
        else:
            self._fill.setStyleSheet("")
            return
        self._fill.setStyleSheet(f"background-color: {color};")

    def _reset_fill_hover(self) -> None:
        """Сброс hover/pressed: пустой inline stylesheet возвращает QSS-цвет."""
        self._hovered = False
        self._pressed = False
        self._fill.setStyleSheet("")

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._apply_fill_hover()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if not self._pressed:
            self._fill.setStyleSheet("")
        self._timecode_popup.hide_popup()
        self.previewHidden.emit()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        """Дорожка скрыта (fullscreen/сворачивание) — подсказка не должна висеть."""
        self._timecode_popup.hide_popup()
        self._reset_fill_hover()
        super().hideEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            fraction = self._fraction_at(event.position().x())
            self.set_fraction(fraction)
            self.seekRequested.emit(fraction)
            if self._duration_ms > 0:
                position_ms = int(fraction * self._duration_ms)
                self._timecode_popup.show_timecode(
                    format_timecode(position_ms), event.globalPosition().toPoint()
                )
            return
        if self._duration_ms > 0:
            fraction = self._fraction_at(event.position().x())
            position_ms = int(fraction * self._duration_ms)
            self._timecode_popup.show_timecode(
                format_timecode(position_ms), event.globalPosition().toPoint()
            )
            # Кламп duration-1: seek не должен уезжать ровно в EOF; на текст
            # подсказки времени это не влияет — он остаётся прежним.
            # Превью кадра работает и в fullscreen (шаг 75.1): дорожка живёт в полосе-
            # оверлее, а попап превью — отдельное top-level окно выше полос.
            self.previewRequested.emit(
                max(0, min(position_ms, self._duration_ms - 1)),
                event.globalPosition().toPoint(),
            )
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._apply_fill_hover()
        if event.button() == Qt.MouseButton.LeftButton and self._duration_ms > 0:
            self._dragging = True
            fraction = self._fraction_at(event.position().x())
            self.set_fraction(fraction)  # оптимистично: не ждём positionChanged
            self._timecode_popup.hide_popup()
            self.previewHidden.emit()
            self.seekRequested.emit(fraction)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._dragging = False
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self._hovered = self.rect().contains(event.position().toPoint())
            self._apply_fill_hover()
        self._timecode_popup.hide_popup()
        super().mouseReleaseEvent(event)



class VolumeTrack(QWidget):
    """Сжимаемая полоса громкости 0..200×10 с заливкой: наведение — процент, клик — громкость."""

    volumeChangeRequested = pyqtSignal(int)  # 0..200

    TRACK_WIDTH = 200
    TRACK_HEIGHT = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("volumeTrack")
        # Полоса сжимаема: 0..200 px по ширине, высота фиксирована. При сжатии
        # области до минимума ширина 0 — правый край вплотную к кнопке Fullscreen.
        self.setMinimumSize(0, self.TRACK_HEIGHT)
        self.setMaximumSize(self.TRACK_WIDTH, self.TRACK_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        # Подкласс QWidget: без этого атрибута QSS не красит фон
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._percent = 100
        self._dragging: bool = False
        self._hovered: bool = False
        self._pressed: bool = False
        self._fill = QWidget(self)
        self._fill.setObjectName("volumeTrackFill")
        self._fill.setFixedHeight(self.TRACK_HEIGHT)
        self._fill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # Своя мгновенная подсказка процента вместо системного QToolTip.
        self._percent_popup = InstantTooltipPopup(self)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_fill_geometry()

    def sizeHint(self) -> QSize:
        """Без layout у виджета невалидный hint, и контейнер схлопнул бы полосу в 0
        всегда; валидный hint (200×10) — это её «естественная» ширина."""
        return QSize(self.TRACK_WIDTH, self.TRACK_HEIGHT)

    def set_volume(self, percent: int) -> None:
        """Клампит процент в 0..200 и пересчитывает ширину заливки."""
        self._percent = max(0, min(200, int(percent)))
        self._apply_fill_geometry()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_fill_geometry()

    def _apply_fill_geometry(self) -> None:
        # 0% → 0px, 100% → половина ТЕКУЩЕЙ ширины, 200% → вся текущая ширина:
        # ширина полосы сжимаема (0..200), проценты считаются от неё.
        fill_width = round(self.width() * self._percent / 200)
        self._fill.setGeometry(0, 0, fill_width, self.height())

    def _percent_at(self, x: float) -> int:
        """Процент x по ширине полосы, кламп 0..200."""
        if self.width() <= 0:
            return 0
        return max(0, min(200, round(x / self.width() * 200)))

    def _apply_fill_hover(self) -> None:
        """Цвет ТОЛЬКО дочерней заливки: pressed → hover → сброс к QSS."""
        if self._pressed:
            color = current_pressed_color("cS-buttons")
        elif self._hovered:
            color = current_hover_color("cS-buttons")
        else:
            self._fill.setStyleSheet("")
            return
        self._fill.setStyleSheet(f"background-color: {color};")

    def _reset_fill_hover(self) -> None:
        """Сброс hover/pressed: пустой inline stylesheet возвращает QSS-цвет."""
        self._hovered = False
        self._pressed = False
        self._fill.setStyleSheet("")

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._apply_fill_hover()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if not self._pressed:
            self._fill.setStyleSheet("")
        self._percent_popup.hide_popup()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        """Полоса скрыта — inline-цвет снят (возвращаются QSS-цвета)."""
        self._reset_fill_hover()
        self._percent_popup.hide_popup()
        super().hideEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            percent = self._percent_at(event.position().x())
            self.set_volume(percent)
            self.volumeChangeRequested.emit(percent)
            self._percent_popup.show_text(f"{percent}%", QCursor.pos())
            return
        percent = self._percent_at(event.position().x())
        self._percent_popup.show_text(f"{percent}%", QCursor.pos())
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._apply_fill_hover()
            self._dragging = True
            percent = self._percent_at(event.position().x())
            self.set_volume(percent)  # оптимистично, до ответа контроллера
            self._percent_popup.hide_popup()
            self.volumeChangeRequested.emit(percent)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._dragging = False
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self._hovered = self.rect().contains(event.position().toPoint())
            self._apply_fill_hover()
        self._percent_popup.hide_popup()
        super().mouseReleaseEvent(event)


class NowPlayingArea(QWidget):
    """Зона «играющий сейчас трек»: инфо-блок, видео-блок, прогресс, панель управления.

    Панель кнопок: Archive/Hide, индикатор времени, Loop, Previous, Play/Pause, Next,
    mute, полоса громкости, Стоп, Fullscreen. Отдельной кнопки тегов нет: теги трека
    правятся двойным кликом по строке тегов, название/описание — inline-редактором.
    """

    playbackToggleRequested = pyqtSignal()
    seekRequested = pyqtSignal(float)          # проброс ProgressTrack.seekRequested
    # проброс ProgressTrack.previewRequested/previewHidden — превью кадра на дорожке
    previewRequested = pyqtSignal(int, QPoint)
    previewHidden = pyqtSignal()
    volumeChangeRequested = pyqtSignal(int)    # проброс VolumeTrack.volumeChangeRequested
    muteToggleRequested = pyqtSignal()         # клик mute-кнопки
    previousTrackRequested = pyqtSignal()      # клик кнопки «Предыдущий трек»
    nextTrackRequested = pyqtSignal()          # клик кнопки «Следующий трек»
    loopToggleRequested = pyqtSignal(bool)     # новое состояние кнопки «Цикл» (checked)
    archiveToggleRequested = pyqtSignal()          # клик «В Архив/Из Архива»
    hideToggleRequested = pyqtSignal()             # клик «Скрыть/Из Скрытых»
    # двойной клик по названию/описанию инфо-блока: "title"/"description" — начать
    # inline-правку (значения полей присылает окно: оно знает активный трек)
    trackFieldEditRequested = pyqtSignal(str)
    # inline-правка сохранена: поле ("title"/"description") + новый текст
    inlineEditCommitted = pyqtSignal(str, str)
    # двойной клик по строке тегов; аргумент — глобальная точка клика
    editTagsRequested = pyqtSignal(QPoint)
    fullscreenToggleRequested = pyqtSignal()       # клик кнопки Fullscreen / двойной клик по видео
    stopRequested = pyqtSignal()                   # клик кнопки «Стоп»: полный сброс текущего трека

    # Полоска-граница под настройкой звука: всегда 200×2, только обозначает полный диапазон
    VOLUME_LIMIT_WIDTH = 200
    VOLUME_LIMIT_HEIGHT = 2
    VOLUME_LIMIT_GAP = 2  # зазор между полосой громкости и полоской-границей

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("nowPlayingArea")
        # Подкласс QWidget: без этого атрибута QSS не красит фон
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # состояние заморозки раскладки на время fullscreen-перехода (см. freeze_layout)
        self._layout_frozen: bool = False

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        # Корневой layout (шаг 75): в fullscreen инфо-блок, прогресс и панель кнопок
        # ВРЕМЕННО вынимаются из него в top-level полосы-оверлеи и возвращаются обратно
        # в исходном порядке info → video → progress → controls.
        self._root_layout = root_layout
        self._fullscreen_mode: bool = False
        self._fs_info_bar: FullscreenOverlayBar | None = None
        self._fs_controls_bar: FullscreenOverlayBar | None = None
        self._fs_overlay_visible: bool = False
        # PiP-режим (шаг 77): инфо-блок, прогресс и панель кнопок СКРЫТЫ, видео
        # занимает всю область с отступом edge_inset, управление — в полосах
        # app/pip_overlay.py. Поля жеста: точка нажатия, началось ли перемещение
        # окна и нужно ли проигнорировать release после двойного клика.
        self._pip_mode: bool = False
        self._pip_press_global: QPoint | None = None
        self._pip_drag_started: bool = False
        self._pip_ignore_release: bool = False

        info_area = QWidget()
        info_area.setObjectName("nowPlayingInfoArea")
        info_area.setFixedHeight(100)
        # атрибут нужен fullscreen-режиму: там инфо-блок переносится в полосу-оверлей
        self._info_area = info_area
        info_layout = QVBoxLayout(info_area)
        info_layout.setContentsMargins(10, 8, 10, 8)
        info_layout.setSpacing(4)
        self._title_label = QLabel(tr("now_playing.empty_title"))
        self._title_label.setObjectName("nowPlayingTitleLabel")
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # QLabel без переноса сообщает текстовую ширину как minimumSizeHint, а названия
        # в библиотеке по 90–98 символов (≈630 px) диктовали бы минимум всей области.
        # Ignored: текст занимает всю ширину инфо-блока, при сжатии обрезается по краям.
        self._title_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._description_label = QLabel(tr("now_playing.empty_description"))
        self._description_label.setObjectName("nowPlayingDescriptionLabel")
        self._description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._description_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        # Inline-правка названия/описания (шаг 71): сами лейблы НЕ скрываются —
        # редактор рисуется поверх них с непрозрачным фоном. Фильтры лейблов ставятся
        # НИЖЕ, после создания self.video_area: setToolTip() шлёт QEvent.ToolTipChange
        # сразу, и eventFilter не должен обращаться к ещё не созданному атрибуту.
        self._title_label.setToolTip(tr("now_playing.title_tooltip"))
        self._description_label.setToolTip(tr("now_playing.description_tooltip"))
        self._inline_editor: InlineEdit | None = None
        self._inline_field: str | None = None
        self._tags_widget = QWidget()
        self._tags_widget.setObjectName("nowPlayingTagsArea")
        self._tags_widget.setFixedHeight(TAGS_LINE_HEIGHT)
        self._tags_widget.setMinimumSize(0, TAGS_LINE_HEIGHT)
        self._tags_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._tags_layout = QHBoxLayout(self._tags_widget)
        self._tags_layout.setContentsMargins(0, 0, 0, 0)
        self._tags_layout.setSpacing(TAG_CHIP_SPACING)
        # Подсказка строки тегов создаётся РОВНО ОДИН раз: скрытие/показ и вставку в
        # layout делает только _rebuild_tags (скрытый виджет места не занимает, поэтому
        # чипы остаются центрированными между растяжками). В конструкторе в layout НЕ
        # добавляется — его там ещё нет.
        self._tags_placeholder = QLabel(tr("now_playing.tags_placeholder"))
        self._tags_placeholder.setObjectName("nowPlayingTagsPlaceholder")
        self._tags_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tags_placeholder.setFixedHeight(TAGS_LINE_HEIGHT)
        # Preferred по горизонтали: с QSizePolicy.Ignored QLabel в QHBoxLayout с
        # растяжками получает нулевую ширину и текст не рисуется. Скрытый виджет
        # места не занимает независимо от политики, поэтому центрирование чипов
        # между растяжками не ломается.
        self._tags_placeholder.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self._tags_placeholder.hide()
        # Источники текстов инфо-блока: их меняет единый сеттер _set_info_texts,
        # отрисовку делает _apply_track_info (в fullscreen подсказок нет).
        self._info_title_text = tr("now_playing.empty_title")
        self._info_description_text = tr("now_playing.empty_description")
        self._info_tags: list[TagRecord] = []
        self._info_active = False  # на старте трека нет — подсказки тегов быть не должно
        # Ключ выбранного совета tip.* (показывается при отсутствии трека);
        # None — совет ещё не выбран или советов нет.
        self._tip_key: str | None = None
        info_layout.addStretch(1)
        info_layout.addWidget(self._title_label)
        info_layout.addWidget(self._description_label)
        info_layout.addWidget(self._tags_widget)
        info_layout.addStretch(1)
        root_layout.addWidget(info_area)

        # Публичный атрибут: нативный хост для libmpv (видео встраивается по его HWND).
        # Атрибуты ставятся ДО первого winId(): иначе Qt создаст нативный родитель-предок,
        # и mpv не сможет встроиться в этот хендл. Клики по видео приходят СЮДА, в Qt: при
        # встраивании по wid mpv отключает своё дочернее окно (EnableWindow(..., 0)), оно не
        # участвует в hit-testing, поэтому mpv-биндинги мыши не срабатывают — мышь
        # обрабатывает обычный eventFilter ниже.
        self.video_area = QWidget()
        self.video_area.setObjectName("nowPlayingVideoArea")
        self.video_area.setAttribute(
            Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True
        )
        self.video_area.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.video_area.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.video_area.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.video_area.setCursor(Qt.CursorShape.PointingHandCursor)
        self.video_area.installEventFilter(self)
        self._pending_video_click: bool = False
        # задержка одиночного клика — ровно VIDEO_CLICK_DELAY_MS (см. комментарий к константе)
        self._video_click_delay_ms: int = VIDEO_CLICK_DELAY_MS
        root_layout.addWidget(self.video_area, stretch=1)
        # Фильтры лейблов — ТОЛЬКО после создания self.video_area (см. комментарий
        # выше): eventFilter проверяет `obj is self.video_area`, и к моменту прихода
        # первых событий (ToolTipChange от setToolTip) атрибут уже должен существовать.
        self._title_label.installEventFilter(self)
        self._description_label.installEventFilter(self)
        # Фильтры строки тегов и её подсказки — тоже ПОСЛЕ создания self.video_area:
        # eventFilter проверяет `obj is self.video_area`, а setObjectName/setToolTip
        # могут прислать событие сразу.
        self._tags_widget.installEventFilter(self)
        self._tags_placeholder.installEventFilter(self)

        self._position_ms = 0
        self._duration_ms = 0
        self._volume_percent = 100
        self._muted = False
        self._loop_enabled = False
        self._in_archive = False
        self._hidden = False

        self._progress_track = ProgressTrack()
        self._progress_track.seekRequested.connect(self.seekRequested.emit)
        self._progress_track.previewRequested.connect(self.previewRequested.emit)
        self._progress_track.previewHidden.connect(self.previewHidden.emit)
        root_layout.addWidget(self._progress_track)

        controls_area = QWidget()
        controls_area.setObjectName("nowPlayingControlsArea")
        controls_area.setFixedHeight(68)
        # атрибут нужен fullscreen-режиму: панель переносится в полосу-оверлей
        self._controls_area = controls_area
        controls_layout = QHBoxLayout(controls_area)
        controls_layout.setContentsMargins(10, 0, 10, 0)
        # Зазоры — только явными addSpacing(CONTROLS_GAP), spacing layout'а = 0:
        # Qt добавляет spacing с обеих сторон ЛЮБОГО виджета, поэтому у сжатой в 0
        # полосы громкости он дал бы лишние 10 px минимума и 20 px между mute и Full.
        controls_layout.setSpacing(0)
        # левый блок кнопок: Archive / Hide (30×30) — правка названия и описания
        # переехала в inline-редактор (шаг 71), отдельной кнопки тегов больше нет
        self._archive_toggle_button = QPushButton("Arch")
        self._archive_toggle_button.setObjectName("archiveToggleButton")
        self._archive_toggle_button.setFixedSize(30, 30)
        self._archive_toggle_button.setToolTip(tr("now_playing.to_archive_tooltip"))
        self._archive_toggle_button.clicked.connect(
            lambda checked=False: self.archiveToggleRequested.emit()
        )

        self._hide_toggle_button = QPushButton("Hide")
        self._hide_toggle_button.setObjectName("hideToggleButton")
        self._hide_toggle_button.setFixedSize(30, 30)
        self._hide_toggle_button.setToolTip(tr("now_playing.hide_tooltip"))
        self._hide_toggle_button.clicked.connect(
            lambda checked=False: self.hideToggleRequested.emit()
        )

        left_container = QWidget()
        left_layout = QHBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 0, 0)
        # зазор между левыми кнопками = CONTROLS_GAP: контейнер 2×30 + 1×10 = 70 px;
        # отдельной кнопки тегов больше нет — теги правятся двойным кликом по строке
        # тегов, название/описание — inline-редактором
        left_layout.setSpacing(CONTROLS_GAP)
        left_layout.addWidget(self._archive_toggle_button)
        left_layout.addWidget(self._hide_toggle_button)
        controls_layout.addWidget(left_container, 0, Qt.AlignmentFlag.AlignCenter)
        # Зазор стоит ДО ведущего stretch и не ставится после него: иначе на минимуме
        # между Archive/Hide и меткой времени было бы 20 px (два зазора подряд).
        controls_layout.addSpacing(CONTROLS_GAP)

        # ведущая растяжка вместе с завершающей центрирует ВСЮ группу кнопок по горизонтали
        controls_layout.addStretch(1)

        # индикатор времени «прогресс/длительность»: обновляется только сигналами плеера
        self._time_label = QLabel("0:00/0:00")
        self._time_label.setObjectName("playbackTimeLabel")
        self._time_label.setMinimumWidth(TIME_LABEL_MIN_WIDTH)
        self._time_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        controls_layout.addWidget(self._time_label, 0, Qt.AlignmentFlag.AlignCenter)
        controls_layout.addSpacing(CONTROLS_GAP)

        self._loop_button = QPushButton("Loop")
        self._loop_button.setObjectName("loopButton")
        self._loop_button.setFixedSize(30, 30)
        self._loop_button.setCheckable(True)
        self._loop_button.setChecked(False)
        self._loop_button.setToolTip(tr("now_playing.loop_tooltip"))
        # clicked(bool) checkable-кнопки передаёт новое checked-состояние — это и есть
        # аргумент loopToggleRequested. setChecked(...) извне clicked НЕ эмитит.
        self._loop_button.clicked.connect(self.loopToggleRequested.emit)
        controls_layout.addWidget(self._loop_button, 0, Qt.AlignmentFlag.AlignCenter)
        controls_layout.addSpacing(CONTROLS_GAP)

        self._previous_track_button = QPushButton("Previous")
        self._previous_track_button.setObjectName("previousTrackButton")
        self._previous_track_button.setFixedSize(30, 30)
        self._previous_track_button.setToolTip(tr("now_playing.previous_track_tooltip"))
        self._previous_track_button.clicked.connect(self.previousTrackRequested.emit)
        controls_layout.addWidget(
            self._previous_track_button, 0, Qt.AlignmentFlag.AlignCenter
        )
        controls_layout.addSpacing(CONTROLS_GAP)

        self._play_pause_button = QPushButton("Play/Pause")
        self._play_pause_button.setObjectName("playPauseButton")
        self._play_pause_button.setFixedSize(30, 30)
        self._play_pause_button.clicked.connect(self.playbackToggleRequested.emit)
        controls_layout.addWidget(self._play_pause_button, 0, Qt.AlignmentFlag.AlignCenter)
        controls_layout.addSpacing(CONTROLS_GAP)

        self._next_track_button = QPushButton("Next")
        self._next_track_button.setObjectName("nextTrackButton")
        self._next_track_button.setFixedSize(30, 30)
        self._next_track_button.setToolTip(tr("now_playing.next_track_tooltip"))
        self._next_track_button.clicked.connect(self.nextTrackRequested.emit)
        controls_layout.addWidget(self._next_track_button, 0, Qt.AlignmentFlag.AlignCenter)
        controls_layout.addSpacing(CONTROLS_GAP)

        self._mute_button = QPushButton("")
        self._mute_button.setObjectName("muteButton")
        self._mute_button.setFixedSize(30, 30)
        self._mute_button.setToolTip(tr("now_playing.mute_tooltip"))
        self._mute_button.clicked.connect(self.muteToggleRequested.emit)
        controls_layout.addWidget(self._mute_button, 0, Qt.AlignmentFlag.AlignCenter)
        controls_layout.addSpacing(CONTROLS_GAP)

        self._volume_track = VolumeTrack()
        self._volume_track.volumeChangeRequested.connect(self.volumeChangeRequested.emit)

        # неинтерактивная полоска-граница 0..200×2: только обозначает полный диапазон
        # громкости и сжимается вместе с полосой (0 на минимуме, 200 на широком окне)
        self._volume_limit_track = QWidget()
        self._volume_limit_track.setObjectName("volumeTrackLimit")
        self._volume_limit_track.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._volume_limit_track.setFixedHeight(self.VOLUME_LIMIT_HEIGHT)
        self._volume_limit_track.setMinimumWidth(0)
        self._volume_limit_track.setMaximumWidth(self.VOLUME_LIMIT_WIDTH)
        self._volume_limit_track.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )

        # прозрачный контейнер (без objectName-стилей и WA_StyledBackground): сверху полоса
        # громкости, снизу полоска-граница
        volume_area = QWidget()
        volume_area.setObjectName("volumeArea")
        volume_layout = QVBoxLayout(volume_area)
        volume_layout.setContentsMargins(0, 0, 0, 0)
        volume_layout.setSpacing(self.VOLUME_LIMIT_GAP)
        volume_layout.addWidget(self._volume_track)
        volume_layout.addWidget(self._volume_limit_track)
        controls_layout.addWidget(volume_area, 0, Qt.AlignmentFlag.AlignCenter)

        # Между полосой и замыкающим stretch зазора НЕТ: при сжатии оба нулевые —
        # правый край полосы совпадает с левым краем кнопки «Стоп» (аналог прежнего
        # поведения с Full). Stretch остаётся в главном layout, иначе на широком окне
        # центральная группа уехала бы влево.
        controls_layout.addStretch(1)
        # «Стоп» — слева от Fullscreen: зазор между ними ровно CONTROLS_GAP (сетка 10)
        self._stop_button = QPushButton("Stop")
        self._stop_button.setObjectName("stopButton")
        self._stop_button.setFixedSize(30, 30)
        self._stop_button.setToolTip(tr("now_playing.stop_tooltip"))
        self._stop_button.clicked.connect(
            lambda checked=False: self.stopRequested.emit()
        )
        controls_layout.addWidget(self._stop_button, 0, Qt.AlignmentFlag.AlignCenter)
        controls_layout.addSpacing(CONTROLS_GAP)
        self._fullscreen_button = QPushButton("Full")
        self._fullscreen_button.setObjectName("fullscreenButton")
        self._fullscreen_button.setFixedSize(30, 30)
        self._fullscreen_button.setToolTip(tr("now_playing.fullscreen_tooltip"))
        self._fullscreen_button.clicked.connect(
            lambda checked=False: self.fullscreenToggleRequested.emit()
        )
        controls_layout.addWidget(self._fullscreen_button, 0, Qt.AlignmentFlag.AlignCenter)
        root_layout.addWidget(controls_area)

        # Живое переключение языка: перерисовка текстов/подсказок из сохранённого
        # состояния без перезапуска и без сброса прогресса/громкости/режимов.
        language_signals.languageChanged.connect(self._on_language_changed)
        self.retranslate()

    # --- Локализация: живое переключение языка ---

    def _on_language_changed(self, *_args) -> None:
        """Сигнал смены языка: перерисовка без перезапуска и без сброса состояния."""
        self.retranslate()

    def retranslate(self) -> None:
        """Обновляет все переводимые тексты зоны по текущему языку.

        Подписи временных кнопок 30×30 (Arch/Hide/Loop/Previous/Play/Pause/Next/
        Stop/Full, число громкости) и пользовательские данные не трогаются;
        состояние прогресса/громкости/mute/loop/fullscreen сохраняется. Без
        активного трека переводится тот же выбранный совет без нового выбора.
        """
        self._title_label.setToolTip(tr("now_playing.title_tooltip"))
        self._description_label.setToolTip(tr("now_playing.description_tooltip"))
        self._update_archive_tooltip()
        self._update_hide_tooltip()
        self._previous_track_button.setToolTip(tr("now_playing.previous_track_tooltip"))
        self._next_track_button.setToolTip(tr("now_playing.next_track_tooltip"))
        self._update_loop_tooltip()
        self._stop_button.setToolTip(tr("now_playing.stop_tooltip"))
        self._update_mute_tooltip()
        self._fullscreen_button.setToolTip(tr("now_playing.fullscreen_tooltip"))
        if not self._info_active:
            # Тот же выбранный совет переводится на новый язык (без нового броска);
            # если ключ пропал из файлов — _show_tip выберет новый или откатится
            # на пустые заглушки empty_title/empty_description.
            self._show_tip(reroll=False)
        else:
            self._apply_track_info()

    def _show_tip(self, reroll: bool) -> None:
        """Показывает совет tip.* в строке названия при отсутствии активного трека.

        reroll=True — новый равновероятный выбор (старт/сброс трека); при
        reroll=False переводится уже выбранный ключ через tip_text, а если его
        текст пропал (ключ удалён из файлов) — выбирается новый. Нет советов —
        откат на заглушки empty_title/empty_description, описание всегда пустое.
        """
        if not reroll and self._tip_key is not None:
            text = tip_text(self._tip_key)
            if text:
                self._set_info_texts(text, "", [], False)
                return
        tip = random_tip()
        if tip is None:
            self._tip_key = None
            self._set_info_texts(
                tr("now_playing.empty_title"),
                tr("now_playing.empty_description"),
                [],
                False,
            )
            return
        self._tip_key, text = tip
        self._set_info_texts(text, "", [], False)

    # --- Клик/двойной клик по видео и перенос хоста в fullscreen ---

    def eventFilter(self, obj, event) -> bool:
        """Двойной клик по названию/описанию — inline-правка; по строке тегов — редактор
        тегов; клики по видео — как раньше.

        Клики по видео: при wid-встраивании mpv отключает своё дочернее окно, поэтому
        мышь получает этот виджет. Одиночный клик откладывается на _video_click_delay_ms;
        если в это окно успел прийти двойной, одиночный отменяется (пауза перед fullscreen
        не срабатывает)."""
        if obj is self._title_label or obj is self._description_label:
            if (
                event.type() == QEvent.Type.MouseButtonDblClick
                and event.button() == Qt.MouseButton.LeftButton
            ):
                if self._fullscreen_mode:
                    # в fullscreen лейблы живут в полосе-оверлее: двойной клик там
                    # правку не открывает (событие потребляется, ничего не происходит)
                    return True
                field = "title" if obj is self._title_label else "description"
                self.trackFieldEditRequested.emit(field)
                return True
        if obj is self._tags_widget or obj is self._tags_placeholder:
            if (
                event.type() == QEvent.Type.MouseButtonDblClick
                and event.button() == Qt.MouseButton.LeftButton
            ):
                if self._fullscreen_mode:
                    # в fullscreen подсказок и правок нет: событие потребляется
                    return True
                self.editTagsRequested.emit(event.globalPosition().toPoint())
                return True
        if obj is self.video_area:
            if self._pip_mode:
                # PiP (шаг 77): клик — пауза, перетаскивание — системный move-loop,
                # двойной клик fullscreen НЕ включает. Таймера одиночного клика здесь
                # нет: пауза срабатывает сразу на release, а release после двойного
                # клика гасится флагом _pip_ignore_release (итог — один toggle).
                if (
                    event.type() == QEvent.Type.MouseButtonPress
                    and event.button() == Qt.MouseButton.LeftButton
                ):
                    # Край видео — ресайз окна (шаг 80): Qt-ручки в PiP скрыты и
                    # лежат под нативным видео, поэтому середину левого/правого
                    # края ловит именно видео. После startSystemResize release
                    # может прийти в видео, и существующая ветка release без
                    # drag/ignore трактовала бы его как клик и переключила паузу:
                    # _pip_ignore_release гасит такой release.
                    if start_system_resize_at(
                        self.window(), event.globalPosition().toPoint()
                    ):
                        self._reset_pip_gesture()
                        self._pip_ignore_release = True
                        return True
                    self._pip_press_global = event.globalPosition().toPoint()
                    self._pip_drag_started = False
                    self._pip_ignore_release = False
                    return True
                if (
                    event.type() == QEvent.Type.MouseMove
                    and event.buttons() == Qt.MouseButton.NoButton
                ):
                    # Без зажатой ЛКМ — только курсор края (шаг 80), событие НЕ
                    # потребляем: клик и drag обрабатываются ветками ниже.
                    edges = edges_for_window_position(
                        self.window(), event.globalPosition().toPoint()
                    )
                    self.video_area.setCursor(
                        cursor_for_edges(edges)
                        if edges
                        else Qt.CursorShape.SizeAllCursor
                    )
                    return super().eventFilter(obj, event)
                if (
                    event.type() == QEvent.Type.MouseMove
                    and self._pip_press_global is not None
                    and (event.buttons() & Qt.MouseButton.LeftButton)
                ):
                    offset = (
                        event.globalPosition().toPoint() - self._pip_press_global
                    )
                    if (
                        not self._pip_drag_started
                        and offset.manhattanLength()
                        >= QApplication.startDragDistance()
                    ):
                        self._pip_drag_started = True
                        handle = self.window().windowHandle()
                        if handle is not None:
                            handle.startSystemMove()
                        return True
                elif (
                    event.type() == QEvent.Type.MouseButtonRelease
                    and event.button() == Qt.MouseButton.LeftButton
                ):
                    if self._pip_drag_started or self._pip_ignore_release:
                        # окно тащили или это второй release двойного клика
                        self._reset_pip_gesture()
                        return True
                    self._reset_pip_gesture()
                    self.playbackToggleRequested.emit()
                    return True
                elif (
                    event.type() == QEvent.Type.MouseButtonDblClick
                    and event.button() == Qt.MouseButton.LeftButton
                ):
                    self._pip_ignore_release = True
                    return True
                return super().eventFilter(obj, event)
            if (
                event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._pending_video_click = True
                QTimer.singleShot(
                    self._video_click_delay_ms, self._maybe_toggle_playback
                )
                return True
            if event.type() == QEvent.Type.MouseButtonDblClick:
                self._pending_video_click = False
                # fullscreen переносит этот же виджет в другое окно → делаем это ПОСЛЕ того,
                # как Qt закончит обработку мышиного события (реparent внутри eventFilter —
                # риск, окно-получатель уже другое)
                QTimer.singleShot(0, self.fullscreenToggleRequested.emit)
                return True
        return super().eventFilter(obj, event)

    def _maybe_toggle_playback(self) -> None:
        """Срабатывает по таймеру после press: если двойной клик не пришёл (это был
        одиночный) — переключаем play/pause."""
        if self._pending_video_click:
            self._pending_video_click = False
            self.playbackToggleRequested.emit()

    # --- Inline-правка названия/описания (шаг 71) ---

    def begin_inline_edit(self, field: str, text: str, placeholder: str) -> bool:
        """Показывает inline-редактор поверх лейбла поля field (title/description).

        Лейбл НЕ скрывается: редактор с непрозрачным фоном рисуется поверх него.
        Шрифт и выравнивание копируются у лейбла. False — неизвестное поле.
        Любой клик мышью вне поля сохраняет значение: клик по video_area, по лейблам
        информационного блока и по пустому месту фокус не забирает (обычные QWidget с
        NoFocus), поэтому FocusOut не приходит. Сам клик при этом выполняется как обычно
        (play/pause по видео, полоса прогресса и т.д.) — событие не потребляется.
        В fullscreen правка недоступна (лейблы живут в полосе-оверлее, §5.96) — False.
        """
        if self._fullscreen_mode:
            return False
        if field not in ("title", "description"):
            return False
        if self._inline_editor is not None:
            self.cancel_inline_edit()
        label = self._title_label if field == "title" else self._description_label
        editor = InlineEdit(label.parentWidget())
        editor.start(label.geometry(), text, placeholder, commit_on_outside_press=True)
        editor.setFont(label.font())
        editor.setAlignment(label.alignment())
        editor.committed.connect(self._on_inline_committed)
        editor.cancelled.connect(self._on_inline_cancelled)
        self._inline_editor = editor
        self._inline_field = field
        return True

    def edit_tags_anchor_global(self) -> QPoint:
        """Глобальная точка привязки попапа тегов для горячей клавиши J.

        Верхняя граница строки тегов по центру: существующий открыватель попапа
        сам смещает окно ниже точки. В fullscreen/PiP строки тегов на экране нет —
        метод лишь возвращает координаты, запрет открытия остаётся за гардами окна.
        """
        widget = self._tags_widget
        return widget.mapToGlobal(QPoint(widget.width() // 2, 0))

    def cancel_inline_edit(self) -> None:
        """Отменяет текущую inline-правку (без сохранения) и снимает ссылки."""
        editor = self._inline_editor
        if editor is None:
            return
        self._inline_editor = None
        self._inline_field = None
        editor.cancel()

    def _on_inline_committed(self, value: str) -> None:
        """Редактор сохранён: ссылки снимаются, текст уходит в inlineEditCommitted."""
        field = self._inline_field
        self._inline_editor = None
        self._inline_field = None
        if field is None:
            return
        self.inlineEditCommitted.emit(field, value)

    def _on_inline_cancelled(self) -> None:
        """Редактор отменён: ссылки снимаются, наружу ничего не эмитится."""
        self._inline_editor = None
        self._inline_field = None

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Незавершённый inline-редактор следует за своим лейблом при ресайзе.

        В fullscreen полосы-оверлеи каждый раз прижимаются к краям окна (§5.96).
        """
        editor = self._inline_editor
        if editor is not None and self._inline_field is not None:
            label = (
                self._title_label
                if self._inline_field == "title"
                else self._description_label
            )
            editor.setGeometry(label.geometry())
        super().resizeEvent(event)
        if self._fs_info_bar is not None:
            self.place_fullscreen_overlay()

    # --- Fullscreen: перенос UI в прозрачные top-level полосы (шаг 75) ---

    def set_fullscreen_mode(self, enabled: bool) -> None:
        """Fullscreen внутри главного окна: UI переезжает в полосы-оверлеи.

        Хост mpv (wid задаётся один раз) НЕ переносится в другое окно и НЕ скрывается
        ни на кадр: инфо-блок, прогресс и панель кнопок ПЕРЕНОСЯТСЯ в две прозрачные
        top-level полосы (§5.96), layout отдаёт хосту всю площадь, а mpv сам
        перерисовывает кадр под новый размер HWND. Именно отсутствие hide/reparent у
        ХОСТА убирает кадр с растянутым последним кадром. Идемпотентно.

        Полосы НЕ скрывают сами виджеты: они видимы всегда, что позволяет MainWindow
        гасить и показывать оверлей целиком (и скрывать курсор) по движению мыши.
        """
        enabled = bool(enabled)
        if enabled == self._fullscreen_mode:
            return
        if enabled:
            self._fullscreen_mode = True
            # незавершённая inline-правка не должна уехать в полосу-оверлей: там она
            # висит поверх видео и теряет фокус уже в другом окне
            self.cancel_inline_edit()
            # в fullscreen подсказок нет: описание показывается как есть (пустая строка),
            # строка тегов — без подсказки; _rebuild_tags — единая точка их видимости
            self._apply_track_info()
            self._ensure_fullscreen_overlay_bars()
            self._move_controls_to_overlay()
            self._repolish_fullscreen_widgets()
            return
        self._fullscreen_mode = False
        # возвращаем подсказки по актуальным данным (описание/теги текущего трека)
        self._apply_track_info()
        self._hide_fullscreen_overlay_bars()
        self._restore_controls_from_overlay()
        self._repolish_fullscreen_widgets()

    def _ensure_fullscreen_overlay_bars(self) -> None:
        """Создаёт обе полосы (owner — окно плеера) и задаёт их высоты.

        Высоты фиксированы по фактическим высотам виджетов: верхняя — ровно инфо-блок,
        нижняя — прогресс + панель кнопок. Полосы создаются скрытыми.
        """
        if self._fs_info_bar is not None:
            return
        owner = self.window()
        top = FullscreenOverlayBar(owner)
        top.setObjectName(INFO_OVERLAY_OBJECT_NAME)
        top.setFixedHeight(self._info_area.height())
        # нижняя полоса: край экрана — её низ, поэтому подложка-градиент строится снизу
        bottom = FullscreenOverlayBar(owner, edge_at_bottom=True)
        bottom.setObjectName(CONTROLS_OVERLAY_OBJECT_NAME)
        bottom.setFixedHeight(
            self._progress_track.height() + self._controls_area.height()
        )
        self._fs_info_bar = top
        self._fs_controls_bar = bottom

    def _move_controls_to_overlay(self) -> None:
        """Переносит инфо-блок, прогресс и панель кнопок из корневого layout в полосы."""
        top = self._fs_info_bar
        bottom = self._fs_controls_bar
        if top is None or bottom is None:
            return
        for bar, widget in (
            (top, self._info_area),
            (bottom, self._progress_track),
            (bottom, self._controls_area),
        ):
            self._root_layout.removeWidget(widget)
            widget.setParent(bar)
            bar.add_content(widget)
            widget.show()

    def _restore_controls_from_overlay(self) -> None:
        """Возвращает виджеты из полос в корневой layout в исходном порядке.

        Порядок детей корневого layout после возврата ровно прежний:
        `info(0) → video(1) → progress(2) → controls(3)`. Видео-хост родителя не меняет.
        """
        top = self._fs_info_bar
        bottom = self._fs_controls_bar
        if top is None or bottom is None:
            return
        for bar, widget in (
            (top, self._info_area),
            (bottom, self._progress_track),
            (bottom, self._controls_area),
        ):
            bar.remove_content(widget)
            widget.setParent(self)
        self._root_layout.insertWidget(0, self._info_area)
        self._root_layout.insertWidget(2, self._progress_track)
        self._root_layout.insertWidget(3, self._controls_area)
        for widget in (self._info_area, self._progress_track, self._controls_area):
            widget.show()

    def _hide_fullscreen_overlay_bars(self) -> None:
        """Прячет обе полосы (в оконном режиме их окон быть не должно)."""
        self._fs_overlay_visible = False
        for bar in (self._fs_info_bar, self._fs_controls_bar):
            if bar is not None:
                bar.hide()

    def _repolish_fullscreen_widgets(self) -> None:
        """Переполировка инфо-блока и панели кнопок: прозрачность зависит от предка.

        QSS-правила `#fullscreenInfoOverlay #nowPlayingInfoArea` и
        `#fullscreenControlsOverlay #nowPlayingControlsArea` применяются только после
        новой полировки при уже сменённом родителе (§5.96).
        """
        for widget in (self._info_area, self._controls_area):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
            widget.update()

    def place_fullscreen_overlay(self) -> None:
        """Ставит полосы по краям области: верхняя — к верху, нижняя — к низу."""
        top = self._fs_info_bar
        bottom = self._fs_controls_bar
        if top is None or bottom is None or not self._fullscreen_mode:
            return
        origin = self.mapToGlobal(QPoint(0, 0))
        top.place(origin.x(), origin.y(), self.width())
        bottom.place(
            origin.x(), origin.y() + self.height() - bottom.height(), self.width()
        )

    def set_fullscreen_overlay_visible(self, visible: bool) -> None:
        """Показывает/прячет обе полосы оверлея; при показе они поднимаются."""
        top = self._fs_info_bar
        bottom = self._fs_controls_bar
        if top is None or bottom is None:
            return
        visible = bool(visible)
        top.setVisible(visible)
        bottom.setVisible(visible)
        if visible:
            top.raise_()
            bottom.raise_()
        else:
            hide_instant_tooltips()
        self._fs_overlay_visible = visible

    def set_fullscreen_cursor_hidden(self, hidden: bool) -> None:
        """Пустой курсор над видео в fullscreen; в оконном режиме — обратно «рука»."""
        if hidden:
            if not self._fullscreen_mode:
                return
            self.setCursor(Qt.CursorShape.BlankCursor)
            self.video_area.setCursor(Qt.CursorShape.BlankCursor)
            return
        self.unsetCursor()
        self.video_area.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def fullscreen_overlay_bars(self) -> tuple[QWidget, ...]:
        """Полосы-оверлеи (0 или 2) — для регистрации колеса в PlaybackHotkeys."""
        return tuple(
            bar
            for bar in (self._fs_info_bar, self._fs_controls_bar)
            if bar is not None
        )

    # --- PiP-режим (шаг 77) ---

    def set_pip_mode(self, enabled: bool, edge_inset: int) -> None:
        """Режим «картинка в картинке»: видео на всю область, UI — в полосах.

        Идемпотентно. В PiP оконные инфо-блок, прогресс и панель кнопок СКРЫТЫ (не
        переносятся: управление рисуют отдельные top-level полосы app/pip_overlay.py).
        В PiP видео занимает ВСЮ площадь, поэтому MainWindow передаёт edge_inset = 0;
        параметр оставлен для совместимости (логика setContentsMargins не менялась).
        В fullscreen режим не включается (полосы fullscreen и PiP одновременно не
        живут). Курсор в PiP — SizeAllCursor (видео можно тащить, окно двигается
        системным move-loop), а у края — курсор ресайза (шаг 80): край ловят
        события самого видео, Qt-ручки в PiP скрыты.
        """
        enabled = bool(enabled)
        if enabled == self._pip_mode:
            return
        if enabled and self._fullscreen_mode:
            return
        self._pip_mode = enabled
        self._reset_pip_gesture()
        # ожидающий одиночный клик по видео (таймер 250 мс) не должен выстрелить
        # уже в PiP, где клик обрабатывается сразу на release
        self._pending_video_click = False
        if enabled:
            self.cancel_inline_edit()
            self._info_area.hide()
            self._progress_track.hide()
            self._controls_area.hide()
            inset = max(0, int(edge_inset))
            self._root_layout.setContentsMargins(inset, inset, inset, inset)
            self._apply_pip_property(True)
            # mouse tracking: курсор края меняется БЕЗ зажатой кнопки (шаг 80)
            self.video_area.setMouseTracking(True)
            self.video_area.setCursor(Qt.CursorShape.SizeAllCursor)
            return
        self._info_area.show()
        self._progress_track.show()
        self._controls_area.show()
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._apply_pip_property(False)
        self.video_area.setMouseTracking(False)
        self.video_area.setCursor(Qt.CursorShape.PointingHandCursor)

    def _apply_pip_property(self, enabled: bool) -> None:
        """Ставит dynamic property pipMode и переполировывает фон (#nowPlayingArea)."""
        self.setProperty("pipMode", enabled)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def _reset_pip_gesture(self) -> None:
        """Сбрасывает состояние клика/перетаскивания по видео в PiP."""
        self._pip_press_global = None
        self._pip_drag_started = False
        self._pip_ignore_release = False

    def freeze_layout(self) -> None:
        """Замораживает раскладку: дети (в первую очередь видео-хост mpv) не меняют
        геометрию, пока окно проходит промежуточные размеры при входе/выходе из
        fullscreen. Идемпотентно. Разморозка — только thaw_layout()."""
        layout = self.layout()
        if layout is None or self._layout_frozen:
            return
        self._layout_frozen = True
        layout.setEnabled(False)

    def thaw_layout(self) -> None:
        """Размораживает раскладку и применяет её ОДНИМ проходом: видео-хост
        получает ровно один ресайз под уже конечный размер окна. Идемпотентно."""
        if not self._layout_frozen:
            return
        self._layout_frozen = False
        layout = self.layout()
        if layout is None:
            return
        layout.setEnabled(True)
        layout.activate()

    # --- Синхронизация кнопок Archive/Hide с состоянием активного трека ---

    def set_track_actions_state(self, in_archive: bool, hidden: bool) -> None:
        """Переустанавливает подписи/tooltips кнопок Archive/Hide. Сигналов не эмитит."""
        self._in_archive = bool(in_archive)
        self._hidden = bool(hidden)
        self._archive_toggle_button.setText("Unarch" if self._in_archive else "Arch")
        self._hide_toggle_button.setText("Show" if self._hidden else "Hide")
        self._update_archive_tooltip()
        self._update_hide_tooltip()

    def _update_archive_tooltip(self) -> None:
        """Тултип Archive по сохранённому состоянию _in_archive."""
        self._archive_toggle_button.setToolTip(
            tr("now_playing.from_archive_tooltip")
            if self._in_archive
            else tr("now_playing.to_archive_tooltip")
        )

    def _update_hide_tooltip(self) -> None:
        """Тултип Hide по сохранённому состоянию _hidden."""
        self._hide_toggle_button.setToolTip(
            tr("now_playing.show_from_hidden_tooltip")
            if self._hidden
            else tr("now_playing.hide_tooltip")
        )

    def _set_info_texts(
        self,
        title: str,
        description: str,
        tags: list[TagRecord] | None,
        active: bool,
    ) -> None:
        """Единый сеттер текстов инфо-блока: сохраняет источники и перерисовывает.

        Все входы (set_track_info, clear_track, вход/выход fullscreen) идут через него,
        поэтому подсказки описания/тегов всегда считаются по одним и тем же полям.
        """
        self.cancel_inline_edit()
        self._info_title_text = title or ""
        self._info_description_text = description or ""
        self._info_tags = list(tags or [])
        self._info_active = bool(active)
        self._apply_track_info()

    def _apply_track_info(self) -> None:
        """Отрисовывает тексты/теги из полей-источников.

        В fullscreen подсказок нет: пустое описание — пустая строка (а не заглушка
        now_playing.description_placeholder), строка тегов — без подсказки
        now_playing.tags_placeholder. В оконном режиме у активного трека пустое
        описание показывает заглушку, а без активного трека (совет в title или
        откат на empty_title) описание всегда пустое. Подсказку тегов показывает
        только _rebuild_tags (и только у активного трека без тегов).
        """
        self._title_label.setText(self._info_title_text)
        if self._fullscreen_mode:
            self._description_label.setText(self._info_description_text)
        elif self._info_active:
            self._description_label.setText(
                self._info_description_text or tr("now_playing.description_placeholder")
            )
        else:
            self._description_label.setText("")
        self._rebuild_tags()

    def set_track_info(self, title: str, description: str, tags: list[TagRecord]) -> None:
        """Задаёт тексты инфо-блока: title, description и структурированный список тегов.

        Незавершённая inline-правка сначала отменяется: инфо-блок перезаписывается под
        другой трек (или под обновлённые метаданные), набирать текст поверх нельзя.
        Пустое описание показывается заглушкой now_playing.description_placeholder —
        двойной клик по ней открывает редактор с пустым текстом. Пустой список тегов
        показывает подсказку now_playing.tags_placeholder (двойной клик — редактор
        тегов). Теги — TagRecord с полями name/text_color/bg_color в порядке track.tags.
        В fullscreen подсказок нет (см. _apply_track_info).
        """
        self._set_info_texts(title, description, tags, True)

    def _rebuild_tags(self) -> None:
        """Пересобирает ряд теговых чипов; каждый чип — TagButton (единый визуал тега).

        Подсказка _tags_placeholder создана один раз и НЕ удаляется: она всегда стоит
        в layout между растяжками и лишь скрывается/показывается. Скрытый виджет места
        не занимает, поэтому чипы остаются центрированными. Единая точка видимости:
        подсказка видна только у активного трека без тегов и только не в fullscreen.
        """
        while self._tags_layout.count() > 0:
            item = self._tags_layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not self._tags_placeholder:
                widget.deleteLater()
        self._tags_placeholder.setText(tr("now_playing.tags_placeholder"))
        # растяжки с обеих сторон центрируют группу чипов по горизонтали
        self._tags_layout.addStretch(1)
        self._tags_layout.addWidget(self._tags_placeholder)
        for tag in self._info_tags:
            chip = TagButton(tag, draggable=False)
            self._tags_layout.addWidget(chip)
        self._tags_layout.addStretch(1)
        self._tags_placeholder.setVisible(
            self._info_active and not self._info_tags and not self._fullscreen_mode
        )

    def clear_track(self) -> None:
        """Сбрасывает активный трек: новый случайный совет и стартовое состояние.

        В строке названия — новый равновероятный совет tip.* (или заглушки
        «Название трека»/«Описание трека», если советов нет), описание пустое, без
        чипов тегов и БЕЗ подсказки тегов (правка невозможна), «Arch»/«Hide»,
        прогресс 0.0, длительность и позиция 0. Сигналов НЕ эмитит; громкость,
        mute, «Цикл» и fullscreen не трогаются.
        """
        self._show_tip(reroll=True)
        self.set_track_actions_state(False, False)
        self.set_progress(0.0)
        self.set_duration_ms(0)
        self.set_position_ms(0)

    def set_progress(self, fraction: float) -> None:
        """Задает заполнение дорожки прогресса (делегирует в ProgressTrack)."""
        self._progress_track.set_fraction(fraction)

    def set_duration_ms(self, duration_ms: int) -> None:
        """Длительность текущего трека (для таймкода при наведении на дорожку)."""
        self._duration_ms = max(0, int(duration_ms))
        self._progress_track.set_duration_ms(self._duration_ms)
        self._refresh_time_label()

    def set_position_ms(self, position_ms: int) -> None:
        """Позиция воспроизведения в мс: обновляет индикатор времени, сигналов не эмитит."""
        self._position_ms = max(0, int(position_ms))
        self._refresh_time_label()

    def _refresh_time_label(self) -> None:
        """Пересобирает текст индикатора «прогресс/длительность» из текущих полей."""
        position_ms = max(0, int(self._position_ms))
        duration_ms = max(0, int(self._duration_ms))
        if duration_ms > 0:
            position_ms = min(position_ms, duration_ms)
        self._time_label.setText(format_time_pair(position_ms, duration_ms))

    def set_loop_enabled(self, enabled: bool) -> None:
        """Внешняя синхронизация кнопки «Цикл»; наружу сигналов не эмитит
        (setChecked из кода не порождает clicked — зацикливания нет)."""
        self._loop_enabled = bool(enabled)
        self._loop_button.setChecked(self._loop_enabled)
        self._update_loop_tooltip()

    def _update_loop_tooltip(self) -> None:
        self._loop_button.setToolTip(
            tr("now_playing.loop_enabled_tooltip")
            if self._loop_enabled
            else tr("now_playing.loop_tooltip")
        )

    def set_volume(self, percent: int) -> None:
        """Громкость 0..200: заливка полосы и число на mute-кнопке."""
        self._volume_percent = max(0, min(200, int(percent)))
        self._sync_volume_track()
        self._update_mute_button()

    def set_muted(self, muted: bool) -> None:
        """Mute: полоса обнуляется, число на кнопке 0, tooltip «Включить звук».
        Сохранённая громкость не теряется: при размуте полоса восстанавливается."""
        self._muted = bool(muted)
        self._sync_volume_track()
        self._update_mute_button()

    def _sync_volume_track(self) -> None:
        """При mute полоса показывает 0, иначе — сохранённую громкость."""
        self._volume_track.set_volume(0 if self._muted else self._volume_percent)

    def _update_mute_button(self) -> None:
        self._mute_button.setText("0" if self._muted else str(self._volume_percent))
        self._update_mute_tooltip()

    def _update_mute_tooltip(self) -> None:
        """Тултип mute-кнопки по _muted; число на кнопке не трогает."""
        self._mute_button.setToolTip(
            tr("now_playing.unmute_tooltip")
            if self._muted
            else tr("now_playing.mute_tooltip")
        )
