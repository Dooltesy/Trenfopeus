"""Миниплеер (шаг 78): компактная полоса управления активным треком.

Область `MiniActiveTrackArea` — «глупый» GUI-модуль: он не знает ни `Library`, ни
`PlayerController`, ни `TrackRecord`. Наружу отдаёт только сигналы-намерения
(клик по кнопке), а данные получает сеттерами от `MainWindow`. Само окно миниплеера —
это ОБЫЧНОЕ главное окно: `MainWindow` прячет шапку и `NowPlayingArea`, показывает эту
область сверху и панель треков снизу и переводит окно в компактную геометрию (§5.99).

В отличие от PiP здесь НЕТ отдельных top-level полос: миниплеер — это обычные
оконные Qt-виджеты над панелью треков (видео-хост mpv в mini скрыт вместе с
`NowPlayingArea`), поэтому прозрачность и градиенты не нужны.
"""

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.localization import language_signals, tr
from app.now_playing import ProgressTrack, format_time_pair
from app.right_click_button import RightClickButton
from app.theme import DEFAULT_COLORS, current_color
from app.track_panel import TRACK_PANEL_MIN_WIDTH, format_queue_position

# --- Геометрия миниплеера ----------------------------------------------------
# 100 px — область активного трека; снизу к ней примыкает 10 px полоски панели
# треков (фон #trackPanel), за которую окно можно тянуть. Итого минимум 110 px.
MINI_AREA_HEIGHT = 100
MINI_BUTTON_SIZE = 30
# Зазор между соседними элементами внутри области — ровно 10 px. Layout'ы строк
# имеют spacing = 0, а зазоры ставятся явными addSpacing(MINI_GAP): иначе Qt
# добавил бы spacing с обеих сторон элемента, и расстояние стало бы 20 px.
MINI_GAP = 10
MINI_EDGE_MARGIN = 10
# Фиксированная ширина слота позиции в очереди («x/y») в верхнем ряду и ширина
# слота таймкода в нижнем ряду. 90 px хватает тексту «3/12» с запасом, 50 px —
# таймкоду «59:59/59:59» при 11 px (как #queuePositionLabel, шаг 80). Длинный
# таймкод (например, 1:02:33/1:02:33) может обрезаться справа — так решил
# пользователь, слот 50 px оставлен сознательно.
MINI_QUEUE_SLOT_WIDTH = 90
MINI_TIME_SLOT_WIDTH = 50
MINI_TOP_ROW_HEIGHT = 30
MINI_BOTTOM_ROW_HEIGHT = 30
# Полоса прогресса — той же высоты, что и в now playing/PiP.
MINI_PROGRESS_HEIGHT = ProgressTrack.TRACK_HEIGHT  # 10
# Минимальная ширина области = ширина панели треков (270): верхний ряд
# 10 + 90 + 10 + 4×30 + 3×10 + 10 = 270. Нижний ряд после удаления «Стоп»
# 10 + 50 (время) + 10 + 5×30 + 4×10 + 10 = 270 — тоже ровно. Позиция в очереди
# занимает 90 px в верхнем ряду, таймкод — 50 px в нижнем (шаг 79.1).
MINI_MIN_WIDTH = TRACK_PANEL_MIN_WIDTH
# 100 области + 10 полоски панели треков снизу.
MINI_MIN_HEIGHT = 110
MINI_GRAB_STRIP_HEIGHT = MINI_MIN_HEIGHT - MINI_AREA_HEIGHT  # 10
# Длительность подсветки цвета текста счётчика очереди в миниплеере (мс)
MINI_QUEUE_FLASH_MS = 1000


class MiniActiveTrackArea(QWidget):
    """Верхняя область миниплеера: позиция в очереди, таймкод, кнопки окна, транспорт, прогресс.

    Зоны перетаскивания окна — ЛКМ по пустым местам области, верхнему/нижнему
    рядам, меткам очереди и таймкода: они запускают системный move-loop
    (`startSystemMove`), как шапка. Кнопки и mute остаются интерактивными и
    событий перетаскивания не получают.

    Полоса прогресса — НЕ зона перетаскивания: она ВСЕГДА перематывает. Клик и
    ведение с зажатой ЛКМ обрабатывает сам `ProgressTrack` (`_dragging` →
    `set_fraction` + `seekRequested`), поэтому `_press_on_progress` (шаг 80)
    отдаёт такое нажатие `super()`, а не `startSystemMove`. Глобальная точка
    однозначна: при всплытии события из ребёнка координаты `event.position()`
    уже в другой системе, поэтому пересчёт идёт через `mapFromGlobal`.

    Верхний ряд: позиция в очереди (90 px) и Pin/Свернуть/PiP/Back. Нижний ряд:
    таймкод (50 px) и центрированные Loop/Prev/Play-Pause/Next/Mute; «Стоп» в
    миниплеере нет (шаг 79.1). Полоса прогресса занимает всю ширину области.

    Сеттеры (`set_position_ms`, `set_duration_ms`, `set_queue_position`,
    `set_progress`, `set_loop_enabled`, `set_loop_shuffle_enabled`, `set_volume`,
    `set_muted`, `set_pinned`, `set_track_available`, `set_playback_state`) только
    рисуют состояние и НИКОГДА не эмитят сигналы наружу.
    Сигналы-намерения (pinToggleRequested и т.д.) эмитятся исключительно кликами
    пользователя, поэтому программная синхронизация не может уйти обратно в окно.
    """

    # --- Сигналы-намерения: решение и мутации — в MainWindow ---
    pinToggleRequested = pyqtSignal(bool)
    minimizeRequested = pyqtSignal()
    pictureInPictureRequested = pyqtSignal()
    restoreRequested = pyqtSignal()
    loopToggleRequested = pyqtSignal(bool)
    loopShuffleToggleRequested = pyqtSignal(bool)
    previousTrackRequested = pyqtSignal()
    playbackToggleRequested = pyqtSignal()
    nextTrackRequested = pyqtSignal()
    muteToggleRequested = pyqtSignal()
    seekRequested = pyqtSignal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("miniActiveTrackArea")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(MINI_AREA_HEIGHT)
        self.setMinimumWidth(MINI_MIN_WIDTH)

        # --- Состояние для идемпотентных сеттеров ---
        self._position_ms = 0
        self._duration_ms = 0
        self._volume_percent = 100
        self._muted = False
        self._pinned = False
        self._loop_enabled = False
        self._loop_shuffle_enabled = False
        self._has_track = False
        self._playback_state = "stopped"

        # Корневой layout: боковых полей НЕТ — полоса прогресса тянется от левого
        # до правого края области. Верхнее поле 10 px и зазоры 10 px между строками:
        # 10 + 30 + 10 + 30 + 10 + 10 = 100 px.
        root = QVBoxLayout(self)
        root.setContentsMargins(0, MINI_EDGE_MARGIN, 0, 0)
        root.setSpacing(MINI_GAP)

        # --- Верхний ряд (шаг 79.1): [позиция в очереди][зазор][stretch][Pin][зазор][—]
        # [зазор][PiP][зазор][Back]. Поля 10 px по бокам дают кнопкам отступ от края.
        self._top_row = QWidget()
        self._top_row.setFixedHeight(MINI_TOP_ROW_HEIGHT)
        top_layout = QHBoxLayout(self._top_row)
        top_layout.setContentsMargins(
            MINI_EDGE_MARGIN, 0, MINI_EDGE_MARGIN, 0
        )
        top_layout.setSpacing(0)

        self.miniQueueLabel = QLabel("")
        self.miniQueueLabel.setObjectName("miniQueueLabel")
        self.miniQueueLabel.setFixedWidth(MINI_QUEUE_SLOT_WIDTH)
        self.miniQueueLabel.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        top_layout.addWidget(self.miniQueueLabel)
        # таймер подсветки цвета текста счётчика очереди (single-shot, дочерний)
        self._queue_flash_timer = QTimer(self)
        self._queue_flash_timer.setSingleShot(True)
        self._queue_flash_timer.timeout.connect(
            lambda: self.miniQueueLabel.setStyleSheet("")
        )
        top_layout.addSpacing(MINI_GAP)
        top_layout.addStretch(1)

        self.miniPinButton = QPushButton("Pin")
        self.miniPinButton.setObjectName("miniPinButton")
        self.miniPinButton.setToolTip(tr("mini_player.pin_tooltip"))
        self.miniPinButton.setCheckable(True)
        self.miniPinButton.setChecked(False)
        self._setup_button(self.miniPinButton)
        # clicked, а НЕ toggled: программный setChecked (set_pinned) не должен
        # выглядеть как действие пользователя
        self.miniPinButton.clicked.connect(self.pinToggleRequested.emit)
        top_layout.addWidget(self.miniPinButton)
        top_layout.addSpacing(MINI_GAP)

        self.miniMinimizeButton = QPushButton("—")
        self.miniMinimizeButton.setObjectName("miniMinimizeButton")
        self.miniMinimizeButton.setToolTip(tr("mini_player.minimize_tooltip"))
        self._setup_button(self.miniMinimizeButton)
        self.miniMinimizeButton.clicked.connect(
            lambda checked=False: self.minimizeRequested.emit()
        )
        top_layout.addWidget(self.miniMinimizeButton)
        top_layout.addSpacing(MINI_GAP)

        self.miniPipButton = QPushButton("PiP")
        self.miniPipButton.setObjectName("miniPipButton")
        self.miniPipButton.setToolTip(tr("mini_player.pip_tooltip"))
        self._setup_button(self.miniPipButton)
        self.miniPipButton.clicked.connect(
            lambda checked=False: self.pictureInPictureRequested.emit()
        )
        top_layout.addWidget(self.miniPipButton)
        top_layout.addSpacing(MINI_GAP)

        self.miniRestoreButton = QPushButton("Back")
        self.miniRestoreButton.setObjectName("miniRestoreButton")
        self.miniRestoreButton.setToolTip(tr("mini_player.restore_tooltip"))
        self._setup_button(self.miniRestoreButton)
        self.miniRestoreButton.clicked.connect(
            lambda checked=False: self.restoreRequested.emit()
        )
        top_layout.addWidget(self.miniRestoreButton)

        root.addWidget(self._top_row)

        # --- Нижний ряд (шаг 79.1): слева таймкод, транспорт и mute центрируются.
        # [time 50][10][stretch][Loop][10][Prev][10][Play/Pause][10][Next][10][Mute][stretch]
        self._bottom_row = QWidget()
        self._bottom_row.setFixedHeight(MINI_BOTTOM_ROW_HEIGHT)
        bottom_layout = QHBoxLayout(self._bottom_row)
        bottom_layout.setContentsMargins(
            MINI_EDGE_MARGIN, 0, MINI_EDGE_MARGIN, 0
        )
        bottom_layout.setSpacing(0)

        # Слева — таймкод (шаг 79.1: переехал из верхнего ряда на место бывшей
        # группы «Стоп»); транспорт и mute центрируются в остатке ряда.
        self.miniTimeLabel = QLabel(format_time_pair(0, 0))
        self.miniTimeLabel.setObjectName("miniTimeLabel")
        self.miniTimeLabel.setFixedWidth(MINI_TIME_SLOT_WIDTH)
        self.miniTimeLabel.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        bottom_layout.addWidget(self.miniTimeLabel)
        bottom_layout.addSpacing(MINI_GAP)
        bottom_layout.addStretch(1)

        self.miniLoopButton = RightClickButton("Loop")
        self.miniLoopButton.setObjectName("miniLoopButton")
        self.miniLoopButton.setToolTip(tr("mini_player.loop_tooltip"))
        self.miniLoopButton.setCheckable(True)
        self.miniLoopButton.setChecked(False)
        self._setup_button(self.miniLoopButton)
        # clicked(bool) checkable-кнопки передаёт новое checked-состояние;
        # ПКМ включает режим Loop+Shuffle (как ПКМ по Loop панели треков)
        self.miniLoopButton.clicked.connect(self._on_mini_loop_clicked)
        self.miniLoopButton.rightClicked.connect(self._on_mini_loop_right_clicked)
        bottom_layout.addWidget(self.miniLoopButton)
        bottom_layout.addSpacing(MINI_GAP)

        self.miniPrevButton = QPushButton("Prev")
        self.miniPrevButton.setObjectName("miniPrevButton")
        self.miniPrevButton.setToolTip(tr("mini_player.previous_track_tooltip"))
        self._setup_button(self.miniPrevButton)
        self.miniPrevButton.clicked.connect(
            lambda checked=False: self.previousTrackRequested.emit()
        )
        bottom_layout.addWidget(self.miniPrevButton)
        bottom_layout.addSpacing(MINI_GAP)

        self.miniPlayPauseButton = QPushButton("Play")
        self.miniPlayPauseButton.setObjectName("miniPlayPauseButton")
        self.miniPlayPauseButton.setToolTip(tr("mini_player.resume_tooltip"))
        self._setup_button(self.miniPlayPauseButton)
        self.miniPlayPauseButton.clicked.connect(
            lambda checked=False: self.playbackToggleRequested.emit()
        )
        bottom_layout.addWidget(self.miniPlayPauseButton)
        bottom_layout.addSpacing(MINI_GAP)

        self.miniNextButton = QPushButton("Next")
        self.miniNextButton.setObjectName("miniNextButton")
        self.miniNextButton.setToolTip(tr("mini_player.next_track_tooltip"))
        self._setup_button(self.miniNextButton)
        self.miniNextButton.clicked.connect(
            lambda checked=False: self.nextTrackRequested.emit()
        )
        bottom_layout.addWidget(self.miniNextButton)
        bottom_layout.addSpacing(MINI_GAP)

        # Mute — ОДНА кнопка 30×30, как в обычном плеере: внутри написана текущая
        # громкость (0 при mute), клик выключает/включает звук. Отдельной метки нет.
        self.miniMuteButton = QPushButton("100")
        self.miniMuteButton.setObjectName("miniMuteButton")
        self.miniMuteButton.setToolTip(tr("mini_player.mute_tooltip"))
        self._setup_button(self.miniMuteButton)
        self.miniMuteButton.clicked.connect(
            lambda checked=False: self.muteToggleRequested.emit()
        )
        bottom_layout.addWidget(self.miniMuteButton)
        # «Стоп» в миниплеере больше нет (шаг 79.1): после mute растяжка
        # центрирует группу транспорт+mute в остатке нижнего ряда.
        bottom_layout.addStretch(1)

        root.addWidget(self._bottom_row)

        # --- Прогресс: прижат к низу области (нижнее поле root = 0) ---
        self.progress = ProgressTrack()
        # Конструктор ProgressTrack выставляет minimumWidth = NOW_PLAYING_MIN_WIDTH
        # (520): без сброса в 0 область не сузилась бы до 270.
        self.progress.setMinimumWidth(0)
        self.progress.setFixedHeight(MINI_PROGRESS_HEIGHT)
        self.progress.seekRequested.connect(self.seekRequested.emit)
        # previewRequested/previewHidden НЕ подключаются: превью кадра в mini нет.
        root.addWidget(self.progress)

        # Стартовое состояние: трека нет — транспорт и PiP погашены, верхние
        # Pin/Свернуть/Back доступны всегда.
        self.set_track_available(False)
        self.set_playback_state("stopped")
        self._update_mute_button()

        # Живое переключение языка: подсказки обновляются из сохранённого
        # состояния без перезапуска и без смены checked/enabled/подписей.
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

        # Перетаскивание окна за область активного трека (шаг 78.1): пустые места
        # строк и метки двигают окно системным move-loop, как шапка. Кнопки и mute
        # события не отдают, а полоса прогресса — не зона перетаскивания: её ЛКМ
        # уходит в ProgressTrack (seek), см. _press_on_progress (шаг 80).
        for surface in (
            self._top_row,
            self._bottom_row,
            self.miniTimeLabel,
            self.miniQueueLabel,
        ):
            surface.installEventFilter(self)

    # --- Локализация: живое переключение языка ---

    def retranslate(self, *_args) -> None:
        """Обновляет все подсказки миниплеера по текущему языку и состоянию.

        Подписи кнопок 30×30, checked/enabled/видимость и данные трека не
        меняются, сигналы не эмитятся.
        """
        self.miniPinButton.setToolTip(
            tr("mini_player.unpin_tooltip")
            if self._pinned
            else tr("mini_player.pin_tooltip")
        )
        self.miniMinimizeButton.setToolTip(tr("mini_player.minimize_tooltip"))
        self.miniPipButton.setToolTip(
            tr("mini_player.pip_tooltip")
            if self._has_track
            else tr("mini_player.pip_unavailable_tooltip")
        )
        self.miniRestoreButton.setToolTip(tr("mini_player.restore_tooltip"))
        self.miniLoopButton.setToolTip(tr("mini_player.loop_tooltip"))
        self.miniPrevButton.setToolTip(tr("mini_player.previous_track_tooltip"))
        self.miniPlayPauseButton.setToolTip(
            tr("mini_player.pause_tooltip")
            if self._playback_state == "playing"
            else tr("mini_player.resume_tooltip")
        )
        self.miniNextButton.setToolTip(tr("mini_player.next_track_tooltip"))
        self.miniMuteButton.setToolTip(
            tr("mini_player.unmute_tooltip")
            if self._muted
            else tr("mini_player.mute_tooltip")
        )

    # --- Внутреннее ---

    @staticmethod
    def _setup_button(button: QPushButton) -> None:
        """Единый вид кнопок миниплеера: 30×30, плоская, без фокуса."""
        button.setFixedSize(MINI_BUTTON_SIZE, MINI_BUTTON_SIZE)
        button.setFlat(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _refresh_mini_loop_button(self) -> None:
        """checked кнопки Loop мини отражает ТОЛЬКО повтор трека (`_loop_enabled`).

        Активный Loop+Shuffle не зажигает кнопку Loop как повтор трека: режим
        виден по кнопкам Loop/Shuffle панели треков (шаг 133).
        """
        self.miniLoopButton.setChecked(self._loop_enabled)

    def _on_mini_loop_right_clicked(self) -> None:
        """ПКМ по Loop мини: запрос включения Loop+Shuffle; в активном режиме — no-op."""
        if self._loop_shuffle_enabled:
            return
        self.loopShuffleToggleRequested.emit(True)

    def _on_mini_loop_clicked(self, checked: bool) -> None:
        """ЛКМ по Loop мини: в режиме Loop+Shuffle выключает его; вне режима — повтор трека.

        В активном Loop+Shuffle кнопка unchecked, поэтому Qt перед clicked успевает
        временно поставить checked=True — итог не зависит от аргумента: всегда шлём
        loopShuffleToggleRequested(False) и возвращаем кнопку к состоянию track loop.
        """
        if self._loop_shuffle_enabled:
            self.loopShuffleToggleRequested.emit(False)
            self._refresh_mini_loop_button()
            return
        self.loopToggleRequested.emit(bool(checked))

    def _refresh_time_label(self) -> None:
        """Текст «прогресс/длительность» через общий format_time_pair."""
        self.miniTimeLabel.setText(
            format_time_pair(self._position_ms, self._duration_ms)
        )

    def set_queue_position(self, position: int | None, total: int) -> None:
        """Позиция играющей записи в очереди: «x/y», иначе только число треков.

        Текст строит общий `format_queue_position` — те же правила, что у метки
        панели/PiP: «x/y» при известной позиции, `str(total)` при неизвестной,
        пустая строка при пустой очереди. Сигналов не эмитит.
        """
        self.miniQueueLabel.setText(format_queue_position(position, total))

    def flash_queue_position(self, duration_ms: int = MINI_QUEUE_FLASH_MS) -> None:
        """Кратковременно окрашивает текст счётчика «x/y» в cS-activeButton.

        Меняется только color через inline stylesheet; повторный вызов заново
        ставит цвет и перезапускает таймер сброса.
        """
        color = current_color("cS-activeButton") or DEFAULT_COLORS.get(
            "cS-activeButton", "#E2E2B6"
        )
        self.miniQueueLabel.setStyleSheet(f"color: {color};")
        self._queue_flash_timer.start(duration_ms)

    def _update_mute_button(self) -> None:
        """Текст/подсказка mute-кнопки: 0 при mute, иначе текущая громкость.

        Внутри кнопки 30×30 отображается число 0..200 — ровно как в обычном
        плеере (`NowPlayingArea._update_mute_button`), отдельной метки нет.
        """
        self.miniMuteButton.setText(
            "0" if self._muted else str(self._volume_percent)
        )
        self.miniMuteButton.setToolTip(
            tr("mini_player.unmute_tooltip")
            if self._muted
            else tr("mini_player.mute_tooltip")
        )

    # --- Перетаскивание окна за область (шаг 78.1) ---

    def _press_on_progress(self, event: QMouseEvent) -> bool:
        """Нажатие пришлось на полосу прогресса? (шаг 80)

        Координаты — ТОЛЬКО через `mapFromGlobal`: при всплытии события из
        ребёнка в родителя `event.position()` может оказаться в другой системе
        координат, а глобальная точка однозначна. Полоса невидима — False: она
        не должна перехватывать нажатие, когда её нет на экране.
        """
        local = self.progress.mapFromGlobal(event.globalPosition().toPoint())
        return self.progress.isVisible() and self.progress.rect().contains(local)

    def _begin_window_move(self, event: QMouseEvent) -> bool:
        """Старт системного move-loop по нажатию ЛКМ; True — событие потреблено.

        Используется и собственным `mousePressEvent` (поля/зазоры области), и
        фильтром строк/таймкода. `startSystemMove` двигает окно только при
        реальном перемещении мыши, поэтому обычный клик по пустому месту ничего
        не сдвигает. Если оконной ручки ещё нет — событие не потребляем.
        """
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        handle = self.window().windowHandle()
        if handle is None:
            return False
        handle.startSystemMove()
        event.accept()
        return True

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """ЛКМ по свободному месту области — перетаскивание окна.

        Полоса прогресса — исключение: её нажатие НЕ начинает move-loop, а
        уходит в `super()`, чтобы `ProgressTrack` получил клик/ведение и
        перемотал трек (шаг 80).
        """
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._press_on_progress(event)
        ):
            super().mousePressEvent(event)
            return
        if self._begin_window_move(event):
            return
        super().mousePressEvent(event)

    def eventFilter(self, obj, event) -> bool:
        """ЛКМ по пустому месту строк или меткам — перетаскивание окна.

        `_press_on_progress` — защита на будущее: прогресс в список поверхностей
        фильтра НЕ добавлен (иначе фильтр перехватил бы нажатие раньше
        `ProgressTrack`), но если событие всё же всплывёт из него сюда, окно за
        прогресс не потащится (шаг 80).
        """
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and obj
            in (
                self._top_row,
                self._bottom_row,
                self.miniTimeLabel,
                self.miniQueueLabel,
            )
            and not self._press_on_progress(event)
            and self._begin_window_move(event)
        ):
            return True
        return super().eventFilter(obj, event)

    # --- Публичные сеттеры: только состояние, сигналов наружу нет ---

    def set_position_ms(self, position_ms: int) -> None:
        """Позиция трека для таймкода (кламп ≥ 0)."""
        self._position_ms = max(0, int(position_ms))
        self._refresh_time_label()

    def set_duration_ms(self, duration_ms: int) -> None:
        """Длительность для таймкода и дорожки прогресса (кламп ≥ 0)."""
        self._duration_ms = max(0, int(duration_ms))
        self.progress.set_duration_ms(self._duration_ms)
        self._refresh_time_label()

    def set_progress(self, fraction: float) -> None:
        """Заполнение дорожки прогресса (кламп внутри ProgressTrack)."""
        self.progress.set_fraction(fraction)

    def set_loop_enabled(self, enabled: bool) -> None:
        """Синхронизация checkable-кнопки «Loop» (setChecked НЕ эмитит clicked)."""
        self._loop_enabled = bool(enabled)
        self._refresh_mini_loop_button()

    def set_loop_shuffle_enabled(self, enabled: bool) -> None:
        """Синхронизация режима Loop+Shuffle в мини; сигналов наружу не эмитит."""
        self._loop_shuffle_enabled = bool(enabled)
        self._refresh_mini_loop_button()

    def set_volume(self, percent: int) -> None:
        """Громкость 0..200; на mute-кнопке — процент (0 при mute)."""
        self._volume_percent = max(0, min(200, int(percent)))
        self._update_mute_button()

    def set_muted(self, muted: bool) -> None:
        """Mute: подсказка и текст mute-кнопки (громкость не теряется)."""
        self._muted = bool(muted)
        self._update_mute_button()

    def set_pinned(self, pinned: bool) -> None:
        """Синхронизация кнопки «Pin» с фактическим закреплением окна."""
        self._pinned = bool(pinned)
        self.miniPinButton.setChecked(self._pinned)
        self.miniPinButton.setToolTip(
            tr("mini_player.unpin_tooltip")
            if self._pinned
            else tr("mini_player.pin_tooltip")
        )

    def set_track_available(self, has_track: bool) -> None:
        """Включает/выключает транспорт и PiP при наличии активного трека.

        Верхние Pin/Свернуть/Back остаются доступными ВСЕГДА: войти в миниплеер и
        выйти из него можно и без трека. При отсутствии трека PiP-кнопка получает
        подсказку «Нет активного трека».
        """
        self._has_track = bool(has_track)
        for button in (
            self.miniLoopButton,
            self.miniPrevButton,
            self.miniPlayPauseButton,
            self.miniNextButton,
            self.miniMuteButton,
        ):
            button.setEnabled(self._has_track)
        self.miniPipButton.setEnabled(self._has_track)
        self.miniPipButton.setToolTip(
            tr("mini_player.pip_tooltip")
            if self._has_track
            else tr("mini_player.pip_unavailable_tooltip")
        )

    def set_playback_state(self, state: str) -> None:
        """Текст/подсказка Play-Pause: playing → «Pause», иначе → «Play»."""
        if state not in ("playing", "paused", "stopped"):
            state = "stopped"
        self._playback_state = state
        if state == "playing":
            self.miniPlayPauseButton.setText("Pause")
            self.miniPlayPauseButton.setToolTip(tr("mini_player.pause_tooltip"))
        else:
            self.miniPlayPauseButton.setText("Play")
            self.miniPlayPauseButton.setToolTip(tr("mini_player.resume_tooltip"))
