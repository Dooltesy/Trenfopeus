"""Главное окно приложения."""

import logging
import random
import time
from pathlib import PurePath

from PyQt6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QCursor, QGuiApplication, QResizeEvent
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from app.area_flash import AREA_FLASH_DURATION_MS, AreaFlashOverlay
from app.content_splitter import ContentSplitter
from app.duration_probe import DurationProbe
from app.frame_preview import FramePreviewManager
from app.hotkeys import PlaybackHotkeys
from app.hotkeys_config import (
    CATEGORY_ACTIVE_TRACK,
    CATEGORY_CONTROLS,
    CATEGORY_TRACK_LIST,
)
from app.localization import tr
from app.mini_player import MINI_MIN_HEIGHT, MINI_MIN_WIDTH, MiniActiveTrackArea
from app.native_frame import (
    IS_WINDOWS,
    adjust_aspect_sizing,
    handle_native_message,
    install_native_frame,
    invalidate_and_redraw_window,
    is_screen_selection_overlay_active,
    set_window_always_on_top,
)
from app.now_playing import NOW_PLAYING_MIN_WIDTH, NowPlayingArea, format_timecode
from app.paths import BASE_DIR
from app.pip_overlay import (
    PIP_ASPECT_DEN,
    PIP_ASPECT_NUM,
    PIP_EXIT_FALLBACK_MS,
    PIP_MIN_HEIGHT,
    PIP_MIN_WIDTH,
    PIP_POLL_MS,
    PipOverlay,
)
from app.playback import PlayerController
from app.resize_edges import RESIZE_EDGE_THICKNESS, install_resize_edges
from app.settings import WindowState
from app.storage import NO_TAG_NAME, QUEUE_SECTION, Library, TrackRecord
from app.tags_storage import TagRecord, TagsStore
from app.title_bar import TitleBar
from app.tooltips import install_instant_tooltips
from app.track_panel import TRACK_PANEL_MIN_WIDTH, TrackPanel
from app.updater import UpdateManager
from app.version import APP_VERSION

log = logging.getLogger(__name__)

TRACK_PANEL_DEFAULT_WIDTH = 504
SPLITTER_HANDLE_WIDTH = 0

# Полноэкранные текстовые подсказки: размер шрифта (px), время показа (мс) и отступ от края.
# Меняя размер, помни: objectName подсказок — fullscreenVolumeLabel / fullscreenSeekLabel,
# поэтому размер можно переопределить и правилом QSS в styles.qss, не трогая код.
FULLSCREEN_OVERLAY_FONT_SIZE = 28
FULLSCREEN_OVERLAY_HIDE_MS = 1500
FULLSCREEN_OVERLAY_MARGIN = 24

# Пауза перед записью громкости в settings.json: файл не пишется на каждый пиксель
# перетаскивания дорожки/шаг колеса. Выход (closeEvent/aboutToQuit) делает flush сразу.
VOLUME_SAVE_DEBOUNCE_MS = 300

# Страховка выхода из fullscreen: если Qt так и не пришлёт ресайз с сохранённым
# размером, UI остался бы скрытым, а раскладка — замороженной.
FULLSCREEN_FINISH_FALLBACK_MS = 150

# Оверлей fullscreen (шаг 75): интерфейс now playing поверх видео показывается по
# движению курсора и скрывается через 3 с без движения (вместе с курсором). Позиция
# курсора опрашивается таймером: app-level фильтр не видит движения над HWND видео-хоста.
FULLSCREEN_UI_HIDE_MS = 3000
FULLSCREEN_UI_POLL_MS = 100

# Восстановление перерисовки после сворачивания (шаг 96): Qt/Win32 иногда
# оставляет старую картинку после возврата окна. Перерисовываем сразу (0 мс)
# и страхуемся одноразовым таймером чуть позже, когда окно уже разложено.
RESTORE_REPAINT_MS = 60

# Watchdog перерисовки (шаг 97): при воспроизведении в активном видимом окне
# прогресс-бар шлёт Paint ~20 Гц; если Paint не было дольше порога — принудительно
# перерисовываем. В простое/паузе/свёрнутом/неактивном окне не вмешиваемся.
PAINT_WATCHDOG_MS = 1000
PAINT_STALL_THRESHOLD_S = 2.5


def repaint_stall_should_recover(
    visible: bool,
    minimized: bool,
    active: bool,
    playback_state: str,
    elapsed_s: float,
    threshold_s: float = PAINT_STALL_THRESHOLD_S,
) -> bool:
    """Нужно ли принудительно восстановить перерисовку (чистое условие watchdog)."""
    return bool(
        visible
        and not minimized
        and active
        and playback_state == "playing"
        and elapsed_s > threshold_s
    )


class MainWindow(QMainWindow):
    """Главное окно: свой тайтл-бар сверху, ниже — зона играющего трека слева и панель списка треков справа."""

    def __init__(self, library: Library, tags_store: TagsStore) -> None:
        super().__init__()
        # Страховка для тестов/прямого создания окна: менеджер подсказок идемпотентен.
        install_instant_tooltips(QApplication.instance())
        self._edge_widgets: list = []
        self.library = library
        self.tags_store = tags_store  #  Сохраняет переданное хранилище
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("Trenfopeus")
        self.resize(1920, 1040)
        self.setMinimumSize(
            NOW_PLAYING_MIN_WIDTH + TRACK_PANEL_MIN_WIDTH + SPLITTER_HANDLE_WIDTH,
            500,
        )
        # Шапка выросла с 24 до 30 px (+6), но общая высота окна та же: эти 6 px
        # забирает у себя контентная часть. Список треков и зона играющего трека
        # обе растягиваемые и сжимаются сами, поэтому фиксированные высоты внутри
        # NowPlayingArea (100/68) и TrackPanel (CONTROLS_AREA_HEIGHT=90) не трогаются.

        self.title_bar = TitleBar("Trenfopeus", APP_VERSION)
        self.title_bar.minimizeRequested.connect(self.showMinimized)
        self.title_bar.maximizeToggleRequested.connect(self._toggle_maximize)
        self.title_bar.closeRequested.connect(self.close)
        # «Настройки» в шапке: окно настроек живёт в панели треков (у неё store,
        # библиотека и теги), поэтому окно только передаёт запрос дальше
        self.title_bar.settingsRequested.connect(self._on_settings_requested)
        # «Pin»: фактическое состояние окна живёт здесь, кнопка только сообщает клик
        self.title_bar.pinToggled.connect(self._on_pin_toggled)
        # «PiP»: вход в компактный режим (шаг 77); кнопка доступна только с треком
        self.title_bar.pictureInPictureRequested.connect(self._enter_pip)
        # «Mini» (шаг 78): вход в Миниплеер; доступна всегда, даже без трека
        self.title_bar.miniPlayerRequested.connect(self._enter_mini)

        # Самообновление: проверка версии и сеть — в app/updater.py, UI — здесь.
        # Атрибут окна — защита от GC, как у плеера.
        self._updater = UpdateManager(BASE_DIR, APP_VERSION, parent=self)
        self.title_bar.updateRequested.connect(self._on_update_requested)
        self._updater.updateAvailabilityChanged.connect(self._on_update_availability_changed)
        self._updater.downloadProgress.connect(self._on_update_progress)
        self._updater.updateFailed.connect(self._on_update_failed)
        self._updater.restartRequested.connect(self._on_update_ready)

        self.now_playing = NowPlayingArea()
        # Миниплеер (шаг 78): область активного трека в верхней части окна. Создаётся
        # сразу после now playing, ДО сплиттера, и на старте скрыта; данные/сигналы —
        # ниже, после плеера. Атрибут окна — защита от GC, как у остальных виджетов.
        self.mini_area = MiniActiveTrackArea()
        self.mini_area.hide()
        self.track_panel = TrackPanel(library, tags_store)
        # PiP (шаг 77): полосы поверх видео создаются сразу и скрытыми; атрибут окна —
        # защита от GC. Данные и сигналы подключаются ниже, после плеера и хоткеев.
        self.pip_overlay = PipOverlay(self)
        # Название плеера (шаг 73): единственный источник — settings панели треков.
        # Подключаемся до первого показа, сразу применяем: шапка и заголовок окна
        # показывают кастомное название или абсолютный путь BASE_DIR.
        self.title_bar.playerNameEdited.connect(self._on_player_name_edited)
        self._apply_player_name()
        self.content_splitter = ContentSplitter(
            NOW_PLAYING_MIN_WIDTH, TRACK_PANEL_MIN_WIDTH
        )
        self.content_splitter.setObjectName("contentSplitter")
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.setHandleWidth(SPLITTER_HANDLE_WIDTH)
        self.content_splitter.addWidget(self.now_playing)
        self.content_splitter.addWidget(self.track_panel)
        self.content_splitter.setStretchFactor(0, 1)
        self.content_splitter.setStretchFactor(1, 1)
        self.content_splitter.splitterMoved.connect(
            self._on_area_flash_splitter_moved
        )
        self._initial_splitter_sizes_applied: bool = False

        # Плеер обязан жить атрибутом окна: иначе Python-GC соберёт контроллер
        # вместе с ядром mpv прямо во время воспроизведения
        self._active_track_id: str | None = None
        self._queue_index: int | None = None  # индекс играющей записи в library.queue()
        self._loop_enabled: bool = False       # «Цикл»: только в памяти процесса, в JSON не пишется
        # Цикл Плейлиста: только в памяти, всегда про Queue, в JSON не пишется
        self._playlist_loop_enabled: bool = False
        # Режим Loop+Shuffle: только в памяти процесса, в JSON не пишется
        self._loop_shuffle_enabled: bool = False
        # «Закреплено поверх остальных»: Pin ОБЫЧНОГО окна (нативный topmost,
        # источник settings.json и кнопки шапки). Восстанавливается из settings.json
        # один раз в showEvent (флаг ниже). `_mini_pinned` (шаг 85) — Pin Миниплеера:
        # только в памяти, в settings.json не пишется; при включённой настройке
        # keep_pin_between_modes держится равным `_pinned`, при выключенной живёт сам.
        self._pinned: bool = False
        self._mini_pinned: bool = False
        self._pin_state_restored: bool = False
        # Fullscreen — режим ЭТОГО окна, отдельного окна нет: видео-хост mpv остаётся
        # на месте (никакого reparent/hide). _fs_was_maximized/_fs_splitter_sizes —
        # состояние, которое надо вернуть при выходе.
        self._fullscreen_active: bool = False
        self._fs_was_maximized: bool = False
        self._fs_splitter_sizes: list[int] = []
        self._fs_restore_geometry: QRect = QRect()   # геометрия окна до входа
        self._fs_restore_pending: bool = False       # выход ещё не завершён
        self._fs_finish_fallback_timer = QTimer(self)
        self._fs_finish_fallback_timer.setSingleShot(True)
        self._fs_finish_fallback_timer.setInterval(FULLSCREEN_FINISH_FALLBACK_MS)
        self._fs_finish_fallback_timer.timeout.connect(self._on_fs_finish_fallback)
        # Подсказки fullscreen: создаются лениво при первом входе, живут до конца окна.
        # Атрибуты окна — защита от GC, как у плеера.
        self._fs_volume_label: QLabel | None = None
        self._fs_seek_label: QLabel | None = None
        self._fs_volume_hide_timer = QTimer(self)
        self._fs_volume_hide_timer.setSingleShot(True)
        self._fs_volume_hide_timer.setInterval(FULLSCREEN_OVERLAY_HIDE_MS)
        self._fs_volume_hide_timer.timeout.connect(self._hide_fs_volume_label)
        self._fs_seek_hide_timer = QTimer(self)
        self._fs_seek_hide_timer.setSingleShot(True)
        self._fs_seek_hide_timer.setInterval(FULLSCREEN_OVERLAY_HIDE_MS)
        self._fs_seek_hide_timer.timeout.connect(self._hide_fs_seek_label)
        # UI-оверлей fullscreen (шаг 75): показ по движению курсора, автоскрытие 3 с.
        # Оба таймера создаются заранее и живут до конца окна: их трогают переходы
        # fullscreen, closeEvent и опрос курсора.
        self._fs_ui_visible: bool = False
        self._fs_last_cursor_pos: QPoint | None = None
        self._fs_ui_hide_timer = QTimer(self)
        self._fs_ui_hide_timer.setSingleShot(True)
        self._fs_ui_hide_timer.setInterval(FULLSCREEN_UI_HIDE_MS)
        self._fs_ui_hide_timer.timeout.connect(self._on_fs_ui_hide_timeout)
        self._fs_ui_poll_timer = QTimer(self)
        self._fs_ui_poll_timer.setInterval(FULLSCREEN_UI_POLL_MS)
        self._fs_ui_poll_timer.timeout.connect(self._poll_fs_cursor)
        # PiP (шаг 77) и Миниплеер (шаг 78): оба режима — ЭТО ЖЕ окно, поэтому перед
        # входом в ЛЮБОЙ компактный режим сохраняется ОДНО базовое состояние обычного
        # окна (_compact_*), а возврат из режима восстанавливает его. Переходы
        # PiP ↔ Mini базовое состояние НЕ перезаписывают.
        self._pip_active: bool = False
        self._compact_restore_geometry: QRect = QRect()
        self._compact_restore_maximized: bool = False
        self._compact_splitter_sizes: list[int] = []
        # цель ширины панели треков на момент входа в mini (в mini она снимается,
        # чтобы ContentSplitter не мешал панели занять всю ширину окна)
        self._compact_splitter_target: int | None = None
        self._pip_restore_pending: bool = False
        # Миниплеер (шаг 78): флаг режима. Собственные размеры компактных режимов
        # живут только в памяти сессии: запоминаются при выходе/переходе и не пишутся
        # в settings.json; при первом входе размеры заимствуются один раз.
        self._mini_active: bool = False
        self._mini_own_size: QSize | None = None
        self._pip_own_size: QSize | None = None
        # Последнее состояние воспроизведения ("playing"/"paused"/"stopped") для
        # mini_area.set_playback_state: signal stateChanged подключён ниже.
        self._last_playback_state: str = "stopped"
        self._pip_last_size: QSize = QSize()
        self._pip_resize_guard: bool = False
        # PiP уступил topmost оверлею «Ножниц» (шаг 80): полосы спрятаны, topmost
        # снят; флаг не даёт дёргать SetWindowPos каждые 100 мс опроса.
        self._pip_topmost_suspended: bool = False
        self._pip_max_size: QSize = QSize()
        self._pip_poll_timer = QTimer(self)
        self._pip_poll_timer.setInterval(PIP_POLL_MS)
        self._pip_poll_timer.timeout.connect(self._poll_pip_cursor)
        self._pip_exit_fallback_timer = QTimer(self)
        self._pip_exit_fallback_timer.setSingleShot(True)
        self._pip_exit_fallback_timer.setInterval(PIP_EXIT_FALLBACK_MS)
        self._pip_exit_fallback_timer.timeout.connect(self._on_pip_exit_fallback)
        # Сохранение громкости: таймер создан ДО плеера — коннекты увидят его готовым
        self._volume_save_timer = QTimer(self)
        self._volume_save_timer.setSingleShot(True)
        self._volume_save_timer.setInterval(VOLUME_SAVE_DEBOUNCE_MS)
        self._volume_save_timer.timeout.connect(self._flush_volume_setting)
        # Восстановление перерисовки после сворачивания (шаг 96): прошлое состояние
        # свёрнутости, флаг уже запланированного recovery и одноразовый таймер.
        self._was_minimized: bool = False
        self._restore_repaint_pending: bool = False
        self._restore_repaint_timer = QTimer(self)
        self._restore_repaint_timer.setSingleShot(True)
        self._restore_repaint_timer.setInterval(RESTORE_REPAINT_MS)
        self._restore_repaint_timer.timeout.connect(self._recover_window_paint)
        # Watchdog перерисовки (шаг 97): время последнего Paint окна/его детей,
        # флаг установленного app-level фильтра и периодический таймер проверки.
        self._last_ui_paint_monotonic: float = 0.0
        self._paint_watchdog_filter_installed: bool = False
        self._paint_watchdog_timer = QTimer(self)
        self._paint_watchdog_timer.setInterval(PAINT_WATCHDOG_MS)
        self._paint_watchdog_timer.timeout.connect(self._on_repaint_watchdog)
        self.player = PlayerController(library, video_output=self.now_playing.video_area, parent=self)
        # Сохранённая громкость применяется сразу после конструктора плеера и ДО коннектов
        # player.volumeChanged: иначе старт показал бы fullscreen-подсказку и запустил
        # debounce записи. Дорожку и лейбл ниже отрисует now_playing.set_volume(player.volume).
        self.player.set_volume(self.track_panel.settings.volume)
        # Превью кадра на дорожке прогресса: свой воркер mpv, играющий трек не трогается.
        # Атрибут окна — защита от GC, как у плеера.
        self.frame_preview = FramePreviewManager(parent=self)
        # Горячие клавиши — атрибут окна (защита от GC) и ДО коннектов: _on_player_track_changed
        # может обратиться к _hotkeys уже на первом trackChanged.
        self._hotkeys = PlaybackHotkeys(parent=self)
        self._hotkeys.set_tag_switch_interval(
            self.track_panel.settings.tag_key_switch_interval
        )
        self._hotkeys.set_track_switch_interval(
            self.track_panel.settings.track_key_switch_interval
        )
        # скорости переключения тегов/треков по клавише из настроек — на лету
        self.track_panel.tagKeySwitchIntervalApplied.connect(
            self._hotkeys.set_tag_switch_interval
        )
        self.track_panel.trackKeySwitchIntervalApplied.connect(
            self._hotkeys.set_track_switch_interval
        )
        # Рамка раздела по F1/F2/F3 (шаг 129): отдельный top-level оверлей над
        # нативным видео, появляется ТОЛЬКО по areaSwitchRequested.
        self._area_flash = AreaFlashOverlay(self)
        self._area_flash_targets: list[QWidget] = []
        self._hotkeys.areaSwitchRequested.connect(
            self._on_hotkey_area_switch_requested
        )
        self._hotkeys.add_wheel_surface(self.now_playing)
        # Миниплеер (шаг 78.2): колесо над областью активного трека и её детьми
        # меняет громкость так же, как в обычном окне (метод идемпотентен).
        self._hotkeys.add_wheel_surface(self.mini_area)
        # PiP-полосы — отдельные top-level поверхности: колесо над ними тоже меняет
        # громкость (метод идемпотентен, повторная регистрация безопасна)
        for surface in self.pip_overlay.bars:
            self._hotkeys.add_wheel_surface(surface)
        self._hotkeys.playbackToggleRequested.connect(self.player.toggle_play_pause)
        self._hotkeys.fullscreenToggleRequested.connect(
            self._on_fullscreen_toggle_requested
        )
        self._hotkeys.volumeStepRequested.connect(self._on_hotkey_volume_step)
        self._hotkeys.seekStepRequested.connect(self._on_hotkey_seek_step)
        self._hotkeys.seekStartRequested.connect(self._on_hotkey_seek_start)
        self._hotkeys.seekFractionRequested.connect(self._on_seek_requested)
        # Q/A: переключение раздела списка треков (шаг 119)
        self._hotkeys.sectionSwitchRequested.connect(
            self._on_hotkey_section_switch_requested
        )
        self._hotkeys.actionTriggered.connect(self._on_hotkey_action)
        # приоритет футера при непустом выделении в списке треков (шаг 127)
        self.track_panel.track_list.selectionChanged.connect(
            self._on_track_list_selection_changed
        )
        self.track_panel.trackPlayRequested.connect(self._on_track_play_requested)
        self.track_panel.trackPlaylistRequested.connect(self._on_playlist_requested)
        self.track_panel.queueRemoveRequested.connect(self._on_queue_remove_requested)
        self.track_panel.queueRemoveManyRequested.connect(self._on_queue_remove_many_requested)
        # ПКМ по кнопкам очереди: вставка/перенос сразу после активной записи. Плеер,
        # _active_track_id и now playing не трогаются — меняется только порядок _queue
        self.track_panel.queueNextRequested.connect(self._on_queue_next_requested)
        self.track_panel.queueMoveNextRequested.connect(self._on_queue_move_next_requested)
        self.track_panel.queueAddNextManyRequested.connect(
            self._on_queue_add_next_many_requested
        )
        self.track_panel.queueMoveNextManyRequested.connect(
            self._on_queue_move_next_many_requested
        )
        self.track_panel.queueReordered.connect(self._on_queue_reordered)
        self.track_panel.queueMultiReordered.connect(self._on_queue_multi_reordered)
        self.track_panel.queueHideRequested.connect(self._on_queue_hide_requested)
        self.track_panel.queueArchiveRequested.connect(self._on_queue_archive_requested)
        self.track_panel.trackMetaChanged.connect(self._on_track_meta_changed)
        self.track_panel.tagsStoreChanged.connect(self._refresh_now_playing)
        # горячие клавиши изменены в настройках (шаг 119): перечитать привязки движка
        self.track_panel.hotkeysChanged.connect(self._on_hotkeys_changed)
        # состав очереди изменился внутри списка/панели (добавили в очередь, удалили трек):
        # метка «x/y» второго ряда пересчитывается сразу, без ожидания смены трека
        self.track_panel.queueCompositionChanged.connect(
            self._on_queue_composition_changed
        )
        # трек добавлен в очередь — кратковременно подсветить счётчик «x/y»
        self.track_panel.queueTrackAdded.connect(self._on_queue_track_added)
        self.now_playing.playbackToggleRequested.connect(self.player.toggle_play_pause)
        self.now_playing.seekRequested.connect(self._on_seek_requested)
        self.now_playing.previewRequested.connect(self.frame_preview.request)
        self.now_playing.previewHidden.connect(self.frame_preview.hide)
        self.now_playing.volumeChangeRequested.connect(self.player.set_volume)
        self.now_playing.muteToggleRequested.connect(self.player.toggle_mute)
        self.now_playing.nextTrackRequested.connect(self._on_next_track_requested)
        self.now_playing.previousTrackRequested.connect(self._on_previous_track_requested)
        self.now_playing.loopToggleRequested.connect(self._on_loop_toggle_requested)
        self.track_panel.playlistLoopToggled.connect(self._on_playlist_loop_toggle_requested)
        self.track_panel.loopShuffleToggled.connect(self._on_loop_shuffle_toggled)
        self.track_panel.loopShuffleToggled.connect(self.mini_area.set_loop_shuffle_enabled)
        self.track_panel.shuffleRequested.connect(self._on_shuffle_requested)
        self.player.progressChanged.connect(self.now_playing.set_progress)
        self.player.positionChanged.connect(self.now_playing.set_position_ms)
        self.player.trackChanged.connect(self._on_player_track_changed)
        self.player.durationChanged.connect(self._on_player_duration_changed)
        self.player.trackFinished.connect(self._on_track_finished)
        self.player.volumeChanged.connect(self.now_playing.set_volume)
        self.player.volumeChanged.connect(self._on_player_volume_changed)
        self.player.mutedChanged.connect(self.now_playing.set_muted)
        # PiP (шаг 77): данные плеера идут в полосы напрямую; сигналы кнопок полос
        # пробрасываются в те же обработчики, что и у оконного интерфейса.
        self.player.progressChanged.connect(self.pip_overlay.set_progress)
        self.player.positionChanged.connect(self.pip_overlay.set_position_ms)
        self.player.durationChanged.connect(self.pip_overlay.set_duration_ms)
        self.player.volumeChanged.connect(self.pip_overlay.set_volume)
        self.player.mutedChanged.connect(self.pip_overlay.set_muted)
        self.pip_overlay.returnRequested.connect(self._exit_pip)
        self.pip_overlay.seekRequested.connect(self._on_seek_requested)
        self.pip_overlay.loopToggleRequested.connect(self._on_loop_toggle_requested)
        self.pip_overlay.previousTrackRequested.connect(
            self._on_previous_track_requested
        )
        self.pip_overlay.nextTrackRequested.connect(self._on_next_track_requested)
        self.pip_overlay.muteToggleRequested.connect(self.player.toggle_mute)
        # --- Миниплеер (шаг 78) ---
        # Кнопки mini — те же обработчики, что у оконного интерфейса и PiP;
        # никаких мутаций библиотеки/плеера в самом модуле mini нет.
        self.mini_area.pinToggleRequested.connect(self._on_pin_toggled)
        self.mini_area.minimizeRequested.connect(self.showMinimized)
        self.mini_area.pictureInPictureRequested.connect(self._enter_pip_from_mini)
        self.mini_area.restoreRequested.connect(self._exit_mini)
        self.mini_area.loopToggleRequested.connect(self._on_loop_toggle_requested)
        self.mini_area.loopShuffleToggleRequested.connect(
            self._on_mini_loop_shuffle_toggle_requested
        )
        self.mini_area.previousTrackRequested.connect(
            self._on_previous_track_requested
        )
        self.mini_area.playbackToggleRequested.connect(self.player.toggle_play_pause)
        self.mini_area.nextTrackRequested.connect(self._on_next_track_requested)
        self.mini_area.muteToggleRequested.connect(self.player.toggle_mute)
        self.mini_area.seekRequested.connect(self._on_seek_requested)
        # «Mini» в верхней полосе PiP: PiP → Mini (обычное окно не мелькает)
        self.pip_overlay.miniPlayerRequested.connect(self._enter_mini_from_pip)
        # Данные плеера: mini получает те же сигналы, что now playing и полосы PiP
        self.player.progressChanged.connect(self.mini_area.set_progress)
        self.player.positionChanged.connect(self.mini_area.set_position_ms)
        self.player.durationChanged.connect(self.mini_area.set_duration_ms)
        self.player.volumeChanged.connect(self.mini_area.set_volume)
        self.player.mutedChanged.connect(self.mini_area.set_muted)
        self.player.stateChanged.connect(self._on_player_state_changed)
        # стартовое состояние громкости: контроллер — источник истины
        self.now_playing.set_volume(self.player.volume)
        self.now_playing.set_muted(self.player.is_muted)
        self.pip_overlay.set_volume(self.player.volume)
        self.pip_overlay.set_muted(self.player.is_muted)
        self.pip_overlay.set_loop_enabled(self._loop_enabled)
        # стартовое состояние mini: данные плеера и «трека нет» (кнопки погашены)
        self.mini_area.set_volume(self.player.volume)
        self.mini_area.set_muted(self.player.is_muted)
        self.mini_area.set_loop_enabled(self._loop_enabled)
        self.mini_area.set_loop_shuffle_enabled(self._loop_shuffle_enabled)
        self.mini_area.set_pinned(self._mini_pinned)
        self.mini_area.set_playback_state(self._last_playback_state)
        self.mini_area.set_track_available(False)
        # PiP-кнопка в шапке: без активного трека режим не включается
        self.title_bar.set_pip_available(False)
        self.now_playing.archiveToggleRequested.connect(self._on_np_archive_requested)
        self.now_playing.hideToggleRequested.connect(self._on_np_hide_requested)
        # Inline-правка названия/описания в инфо-блоке (шаг 71): двойной клик по лейблу
        # только просит начать правку, сохранение приходит отдельным сигналом с текстом
        self.now_playing.trackFieldEditRequested.connect(self._on_np_field_edit_requested)
        self.now_playing.inlineEditCommitted.connect(self._on_np_inline_edit_committed)
        self.now_playing.editTagsRequested.connect(self._on_np_edit_tags_requested)
        self.now_playing.fullscreenToggleRequested.connect(self._on_fullscreen_toggle_requested)
        # «Стоп»: не stop() плеера, а сброс текущего трека — очистку UI делает
        # обработчик trackChanged(None), второго пути очистки нет
        self.now_playing.stopRequested.connect(self._on_stop_requested)
        # Без terminate() поток событий mpv может подвесить выход процесса
        app = QApplication.instance()
        if app is not None:
            # flush громкости, состояния окна и ширины панели первыми: покрывают выход
            # через обновление (app.quit()), когда closeEvent может не сработать
            app.aboutToQuit.connect(self._flush_volume_setting)
            app.aboutToQuit.connect(self._flush_window_state)
            app.aboutToQuit.connect(self._flush_track_list_width)
            app.aboutToQuit.connect(self.player.shutdown)
            app.aboutToQuit.connect(self.frame_preview.shutdown)
            app.aboutToQuit.connect(self._hotkeys.shutdown)
            app.aboutToQuit.connect(self._updater.shutdown)
            app.aboutToQuit.connect(self._shutdown_paint_watchdog)

        # Фоновый зонд длительности: атрибут окна — защита от GC. Сигналы пустых строк
        # populate() и стартовые запросы сходятся в один request (дубликаты отсекаются).
        self.duration_probe = DurationProbe(self.library, parent=self)
        self.duration_probe.durationReady.connect(self._on_duration_ready)
        self.track_panel.track_list.durationProbeRequested.connect(self.duration_probe.request)
        QTimer.singleShot(0, self._request_missing_durations)

        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.title_bar)
        central_layout.addWidget(self.mini_area)
        central_layout.addWidget(self.content_splitter)
        self.setCentralWidget(central)

        self._edge_widgets = install_resize_edges(self)
        self._update_edge_geometries()

        # Стартовая проверка обновлений — с задержкой, показ окна не блокируется
        self._updater.start()
        # Причину сбоя прошлого обновления показываем уже после показа окна
        QTimer.singleShot(0, self._show_update_failure_marker)

        # Стартовая метка второго ряда: пока ничего не играет, позиции нет — метка
        # показывает только число треков из library.queue(). Все остальные точки
        # (стоп, смена трека, изменение состава очереди) зовут этот метод сами.
        self._refresh_queue_position()
        # Watchdog перерисовки (шаг 97): ставим app-level фильтр ПОСЛЕ создания UI
        # (не заменяя фильтры hotkeys/tooltips) и запускаем периодическую проверку.
        app = QApplication.instance()
        if app is not None and not self._paint_watchdog_filter_installed:
            app.installEventFilter(self)
            self._paint_watchdog_filter_installed = True
        self._paint_watchdog_timer.start()

    # --- Обновление ---

    def _on_update_requested(self) -> None:
        """Клик по «Обновить»: скачивание и установка без подтверждающих диалогов."""
        self._updater.request_update()

    def _on_update_availability_changed(self, available: bool, remote_version: str) -> None:
        """Результат проверки версии: кнопка в тайтл-баре появляется/прячется."""
        self.title_bar.set_update_available(available, remote_version)

    def _on_update_progress(self, percent: int) -> None:
        """Прогресс скачивания: текст кнопки в тайтл-баре."""
        self.title_bar.set_update_progress(percent)

    def _on_update_failed(self, message: str) -> None:
        """Ошибка скачивания/установки: кнопка возвращается в исходное состояние."""
        self.title_bar.reset_update_button()
        QMessageBox.warning(self, tr("main_window.update_warning_title"), message)

    def _on_update_ready(self) -> None:
        """Помощник запущен и ждёт PID плеера — выходим, файлы заменит он."""
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _show_update_failure_marker(self) -> None:
        """Маркер прошлой неудачной установки: предупреждение после показа окна."""
        message = self._updater.consume_failed_marker()
        if message:
            QMessageBox.warning(self, tr("main_window.update_warning_title"), message)

    def _on_settings_requested(self) -> None:
        """Клик по «Настройки» в шапке: открывает окно настроек панели треков.

        Единственное действие: окно, его единственный экземпляр и все его данные
        (Settings, Library, TagsStore) принадлежат TrackPanel — второй экземпляр
        окна и второй store не создаются.
        """
        self.track_panel.open_settings_window()

    # --- Название плеера в шапке и заголовке окна (шаг 73) ---

    def _display_player_name(self) -> str:
        """Текст названия для шапки и заголовка: кастомное название или путь.

        Кастомного названия нет (ключ player_name отсутствует/пуст) — показывается
        АБСОЛЮТНЫЙ путь BASE_DIR: так две копии портативного плеера в разных папках
        различимы в панели задач. Источник значения — единственный Settings панели.
        """
        name = self.track_panel.settings.player_name
        return name if name is not None else str(BASE_DIR)

    def _apply_player_name(self) -> None:
        """Применяет название к шапке и к заголовку окна ОДНОЙ точкой.

        setWindowTitle вызывается только здесь: литерал «Trenfopeus» из начала
        __init__ перезаписывается сразу при старте. Заголовок окна совпадает с
        текстом в шапке — это подсказка панели задач, а не имя образа процесса
        в диспетчере задач (имя exe от названия не зависит).
        """
        display = self._display_player_name()
        self.title_bar.set_player_name(display)
        self.setWindowTitle(display)

    def _on_player_name_edited(self, text: str) -> None:
        """Сохранённый в шапке текст: пишем в settings.json и применяем всегда.

        Пустая строка/одни пробелы → Settings.set_player_name сбрасывает название
        (ключ player_name удаляется из файла), и шапка снова показывает путь.
        Ошибка записи (OSError и любая другая) не должна ломать UI: значение в памяти
        Settings уже применено, поэтому _apply_player_name вызывается ВСЕГДА, даже
        если файл записать не удалось.
        """
        try:
            self.track_panel.settings.set_player_name(text)
        except Exception:  # noqa: BLE001 — правка названия не должна ронять окно
            log.warning("Не удалось сохранить название плеера", exc_info=True)
        self._apply_player_name()

    # --- Закрепление окна поверх остальных ---

    def _pin_kept_between_modes(self) -> bool:
        """Шаг 85: общий ли Pin у обычного окна и Миниплеера (ключ default True).

        Читается из store в момент перехода/клика: настройка могла измениться в окне
        настроек в любой момент, кэшировать её здесь нельзя.
        """
        return bool(self.track_panel.settings.keep_pin_between_modes)

    def _restore_pin_state(self) -> None:
        """Применяет сохранённое закрепление окна один раз, после создания HWND.

        Источник — settings.json (панель уже загрузила его). Нативная функция вернула
        False (не Windows/нет HWND) — фактическое состояние False, кнопка снята, а
        settings.json НЕ перезаписывается: сохранённая настройка не теряется.
        При включённой настройке keep_pin_between_modes (default True) кнопка Pin
        миниплеера синхронизируется с тем же значением; при выключенной — стартует
        незакреплённой (`_mini_pinned = False`).
        """
        wanted = bool(self.track_panel.settings.pinned)
        if wanted and set_window_always_on_top(self, True):
            self._pinned = True
        else:
            self._pinned = False
        self.title_bar.set_pinned(self._pinned)
        # та же кнопка «Pin» есть в миниплеере: общий Pin или свой у mini (шаг 85)
        self._mini_pinned = (
            self._pinned if self._pin_kept_between_modes() else False
        )
        self.mini_area.set_pinned(self._mini_pinned)

    def _on_pin_toggled(self, checked: bool) -> None:
        """Клик по «Pin»: нативно закрепить/открепить окно и запомнить состояние.

        checked == текущему Pin — кнопку просто синхронизируем с фактическим
        состоянием. Нативная операция не удалась (не Windows/нет HWND) — кнопка
        возвращается в прежнее состояние, настройка не меняется. Успех — состояние в
        памяти, в settings.json (только Pin обычного окна) и на кнопке; окно не
        пересоздаётся (никакого setWindowFlag).

        Один и тот же слот обслуживает кнопки «Pin» в шапке и в миниплеере.
        При включённой keep_pin_between_modes это один общий Pin: обе кнопки всегда
        синхронизируются вместе (откат — тоже обе), переключение в mini меняет
        `_pinned` и пишется в settings.json. При выключенной настройке в активном
        Миниплеере клик меняет ТОЛЬКО `_mini_pinned` (topmost и кнопку mini), не
        трогая `_pinned`, шапку и settings.json; в обычном окне — как обычно меняет
        `_pinned`/settings.json/шапку, не влияя на Pin mini.
        """
        checked = bool(checked)
        keep_between_modes = self._pin_kept_between_modes()
        if self._mini_active and not keep_between_modes:
            # Свой Pin Миниплеера: settings.json и Pin обычного окна не трогаются
            if checked == self._mini_pinned:
                self.mini_area.set_pinned(self._mini_pinned)
                return
            if not set_window_always_on_top(self, checked):
                self.mini_area.set_pinned(self._mini_pinned)
                return
            self._mini_pinned = checked
            self.mini_area.set_pinned(checked)
            return
        if checked == self._pinned:
            self.title_bar.set_pinned(self._pinned)
            self.mini_area.set_pinned(
                self._mini_pinned if not keep_between_modes else self._pinned
            )
            return
        if not set_window_always_on_top(self, checked):
            self.title_bar.set_pinned(self._pinned)
            self.mini_area.set_pinned(
                self._mini_pinned if not keep_between_modes else self._pinned
            )
            return
        self._pinned = checked
        self.track_panel.settings.set_pinned(checked)
        self.title_bar.set_pinned(checked)
        if keep_between_modes:
            self._mini_pinned = checked
            self.mini_area.set_pinned(checked)
        # при выключенной настройке Pin mini не меняется: он и так сброшен входом

    def _update_pin_visibility(self) -> None:
        """«Pin» видна только в оконном режиме: ни fullscreen, ни maximized.

        Fullscreen скрывает весь title_bar, но кнопку гасим явно; в развёрнутом окне
        закрепление поверх остальных по требованию недоступно. Состояние закрепления
        (`_pinned`, settings.json) при этом не меняется — кнопка просто скрыта, а после
        возврата в оконный режим снова показывает актуальный checked.
        В миниплеере (шаг 78) собственная кнопка «Pin» всегда видна: её видимостью
        никто не управляет, а checked синхронизирует set_pinned (`_mini_pinned`).
        """
        self.title_bar.set_pin_visible(
            not self._fullscreen_active and not self.isMaximized()
        )

    def _update_edge_geometries(self) -> None:
        t = RESIZE_EDGE_THICKNESS
        for edge in self._edge_widgets:
            if edge.border == Qt.Edge.LeftEdge:
                edge.setGeometry(0, 0, t, self.height())
            elif edge.border == Qt.Edge.RightEdge:
                edge.setGeometry(self.width() - t, 0, t, self.height())
            elif edge.border == Qt.Edge.TopEdge:
                edge.setGeometry(0, 0, self.width(), t)
            else:  # BottomEdge
                edge.setGeometry(0, self.height() - t, self.width(), t)

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._update_edge_geometries()
        if self._fullscreen_active:
            # подсказки — нативные дети ЭТОГО окна: держим их у краёв на каждом resize
            self._place_fs_overlays()
        super().resizeEvent(event)
        if self._fs_restore_pending:
            # настоящий maximized-размер приходит именно сюда; ресайз на промежуточный
            # размер отсекается сравнением размеров в _finish_exit_fullscreen
            self._finish_exit_fullscreen()
        if self._pip_active and not self._pip_restore_pending:
            # На Windows пропорцию держит WM_SIZING (adjust_aspect_sizing): окно
            # получает готовый 16:9 за один шаг и не мигает. Программный resize в
            # resizeEvent здесь не нужен и только конфликтовал бы с системным
            # resize-loop. На других ОС остаётся прежняя коррекция-фолбэк.
            if not IS_WINDOWS:
                self._adjust_pip_aspect()
            self._place_pip_overlay()
        self._refresh_area_flash()

    def moveEvent(self, event) -> None:
        """Окно PiP переехало — полосы обязаны ехать вместе с ним."""
        super().moveEvent(event)
        if self._pip_active:
            self._place_pip_overlay()
        self._refresh_area_flash()

    def _schedule_restore_repaint(self) -> None:
        """Однократно планирует перерисовку после восстановления окна."""
        timer = getattr(self, "_restore_repaint_timer", None)
        if timer is None or getattr(self, "_restore_repaint_pending", False):
            return
        self._restore_repaint_pending = True
        # планируемое восстановление само перерисует окно: не даём watchdog
        # сработать раньше времени из-за старой отметки Paint
        if hasattr(self, "_last_ui_paint_monotonic"):
            self._last_ui_paint_monotonic = time.monotonic()
        QTimer.singleShot(0, self._recover_window_paint)
        timer.start()

    def eventFilter(self, watched, event) -> bool:
        """App-level фильтр (шаг 97): отслеживает Paint окна и его детей.

        Не перехватывает события (всегда False/делегирует super), поэтому не
        мешает существующим фильтрам hotkeys/tooltips и обычной обработке.
        """
        event_type = event.type()
        if event_type in (
            QEvent.Type.Resize,
            QEvent.Type.Move,
            QEvent.Type.Show,
            QEvent.Type.Hide,
            QEvent.Type.LayoutRequest,
            QEvent.Type.ParentChange,
        ):
            targets = getattr(self, "_area_flash_targets", None)
            if targets and any(watched is target for target in targets):
                # геометрия/видимость цели изменилась — рамка следует за ней
                self._refresh_area_flash()
                return False
        if event_type == QEvent.Type.Paint:
            if isinstance(watched, QWidget) and (
                watched is self or self.isAncestorOf(watched)
            ):
                self._last_ui_paint_monotonic = time.monotonic()
            return False
        if event_type in (QEvent.Type.WindowActivate, QEvent.Type.Show):
            if watched is self and self.isVisible() and not self.isMinimized():
                self._schedule_restore_repaint()
            return False
        return super().eventFilter(watched, event)

    def _on_repaint_watchdog(self) -> None:
        """Проверка зависания перерисовки при воспроизведении (шаг 97)."""
        now = time.monotonic()
        last = self._last_ui_paint_monotonic
        if last <= 0.0:
            self._last_ui_paint_monotonic = now
            return
        elapsed = now - last
        if not repaint_stall_should_recover(
            self.isVisible(),
            self.isMinimized(),
            self.isActiveWindow(),
            self._last_playback_state,
            elapsed,
            PAINT_STALL_THRESHOLD_S,
        ):
            return
        log.warning(
            "Перерисовка не обновлялась %.2f с при воспроизведении — "
            "принудительное восстановление",
            elapsed,
        )
        self._recover_window_paint()
        self._last_ui_paint_monotonic = time.monotonic()

    def _shutdown_paint_watchdog(self) -> None:
        """Останавливает watchdog и снимает его app-level фильтр (идемпотентно)."""
        timer = getattr(self, "_paint_watchdog_timer", None)
        if timer is not None:
            timer.stop()
        if getattr(self, "_paint_watchdog_filter_installed", False):
            self._paint_watchdog_filter_installed = False
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)

    def _recover_window_paint(self) -> None:
        """Перерисовать окно и видимых детей после восстановления из свёрнутого.

        Ничего не меняет (checked/enabled/видимость/геометрия/режимы), сигналы не
        эмитит; в свёрнутом или скрытом состоянии — no-op.
        """
        self._restore_repaint_pending = False
        if self.isMinimized() or not self.isVisible():
            return
        self.update()
        for widget in self.findChildren(QWidget):
            if widget.isVisible():
                widget.update()
        invalidate_and_redraw_window(self)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            is_minimized = self.isMinimized()
            was_minimized = getattr(self, "_was_minimized", False)
            if is_minimized and not was_minimized:
                # transient-попап превью не должен оставаться на экране в свёрнутом окне
                frame_preview = getattr(self, "frame_preview", None)
                if frame_preview is not None:
                    frame_preview.hide()
                self._hide_area_flash()
            elif was_minimized and not is_minimized:
                self._schedule_restore_repaint()
            self._was_minimized = is_minimized
            self.title_bar.set_maximized_state(self.isMaximized())
            self._update_edge_visibility()
            self._update_pin_visibility()
        super().changeEvent(event)

    def nativeEvent(self, eventType, message):
        """Win32-сообщения окна: Snap-eligibility и 16:9 при ресайзе PiP.

        Пока активен PiP, WM_SIZING правится ДО применения размера: Windows
        получает уже 16:9, поэтому окно не «прыгает» и не мигает. Остальные
        сообщения (WM_NCCALCSIZE/WM_NCHITTEST) — в app/native_frame.py.
        Никаких полей окна не читает без getattr: сообщение может прийти на самых
        ранних этапах создания. super().nativeEvent(...) в PyQt6 6.12 аварийно
        завершает процесс, поэтому «не обработано» — это (False, 0).
        """
        if getattr(self, "_pip_active", False):
            max_size = getattr(self, "_pip_max_size", QSize())
            handled, result = adjust_aspect_sizing(
                eventType,
                message,
                numerator=PIP_ASPECT_NUM,
                denominator=PIP_ASPECT_DEN,
                min_width=PIP_MIN_WIDTH,
                min_height=PIP_MIN_HEIGHT,
                max_width=max_size.width(),
                max_height=max_size.height(),
                current_width=self.width(),
                current_height=self.height(),
            )
            if handled:
                return (True, result)
        return handle_native_message(eventType, message)

    def _update_edge_visibility(self) -> None:
        """Ручки ресайза не нужны в fullscreen, в развёрнутом окне и в PiP.

        В PiP Qt-ручки бесполезны: видео занимает всю площадь и лежит над ними
        (нативный хост), а край ловят события самого видео и полос `PipBar`
        через `start_system_resize_at` (шаг 80). Геометрию ручек и их установку
        это не отменяет: в обычном/мини-окне они работают как раньше.
        """
        visible = (
            not self._fullscreen_active
            and not self.isMaximized()
            and not self._pip_active
        )
        for edge in self._edge_widgets:
            edge.setVisible(visible)

    def keyPressEvent(self, event) -> None:
        """Esc в fullscreen/PiP выходит из режима, в mini — возвращает обычное окно."""
        if self._mini_active and event.key() == Qt.Key.Key_Escape:
            self._exit_mini()
            return
        if self._pip_active and event.key() == Qt.Key.Key_Escape:
            self._exit_pip()
            return
        if self._fullscreen_active and event.key() == Qt.Key.Key_Escape:
            self._exit_fullscreen()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        """Закрытие окна (крестик/Alt+F4) сохраняет состояние ОКНА, громкость и ширину панели.

        Из видео-fullscreen закрытие больше не игнорируется: одно нажатие завершает
        программу. В settings.json пишется оконное состояние ДО входа в видео-режим
        (normal/maximized + геометрия из _fs_restore_geometry), а сам видео-fullscreen
        не сохраняется — Esc по-прежнему просто выходит из режима. Ширина панели
        треков (_flush_track_list_width) пишется всегда — независимо от настройки
        сброса, чтобы последнее значение не терялось при её переключении.
        """
        # watchdog перерисовки и его app-level фильтр не должны пережить окно
        self._shutdown_paint_watchdog()
        # первый шаг: спрятать оверлей/вернуть курсор, чтобы пустой курсор не пережил
        # закрытие окна, а полосы не остались висеть в оконном (или уже мёртвом) окне
        self._stop_fs_ui_tracking()
        # PiP: таймер опроса и полосы не должны пережить закрытие окна; состояние
        # ДО PiP запишет _flush_window_state ниже (_pip_active до него не сбрасываем)
        self._pip_poll_timer.stop()
        self._pip_exit_fallback_timer.stop()
        self.pip_overlay.hide_overlay()
        self.frame_preview.hide()
        self._hide_area_flash()
        # активная правка названия в шапке не должна пережить закрытие окна
        self.title_bar.cancel_player_name_edit()
        # то же для inline-правок инфо-блока и строк списка/открытых поп-апов тегов
        self.now_playing.cancel_inline_edit()
        self.track_panel.close_transient_ui()
        self._flush_window_state()
        self._flush_volume_setting()
        self._flush_track_list_width()
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        # Snap-eligibility: Win32 требует WS_THICKFRAME, а Qt снимает его у
        # FramelessWindowHint. Ставим стиль до первого показа, чтобы окно не
        # мигнуло системной рамкой от WM_NCCALCSIZE уже после появления кадра.
        install_native_frame(self)
        if not self._pin_state_restored:
            # Ровно один раз: HWND уже создан, settings.json загружен панелью
            self._pin_state_restored = True
            self._restore_pin_state()
        self._update_pin_visibility()
        super().showEvent(event)
        if self._pip_active:
            # окно вернулось из свёрнутого/скрытого — полосы снова у краёв видео
            self._place_pip_overlay()
        if not self._initial_splitter_sizes_applied:
            QTimer.singleShot(0, self._apply_initial_splitter_sizes)
        if not self.isMinimized() and self.isVisible():
            # показ/восстановление из свёрнутого: перерисовываем без смены режимов
            self._schedule_restore_repaint()

    def hideEvent(self, event) -> None:
        """Окно скрыто/свёрнуто: PiP-полосы не должны висеть над другими окнами."""
        if self._pip_active:
            self.pip_overlay.hide_overlay()
        self._hide_area_flash()
        super().hideEvent(event)

    # --- Состояние окна между сессиями (шаг 71) ---

    def show_initial(self) -> None:
        """Первый показ окна по сохранённому состоянию из settings.json.

        Вызывается из main.py ВМЕСТО show(). Экран выбирается по сохранённой точке
        x/y (screenAt), иначе primaryScreen(); размер и позиция клампятся в рабочую
        область. Если позиции нет (первый запуск/файл без ключа) или сохранённая точка
        вне всех экранов — окно центрируется. Затем окно показывается maximized или
        обычным (show()). Видео-fullscreen (режим _enter_fullscreen) здесь НЕ входит
        и не восстанавливается: в settings.json хранится только состояние окна.
        Ширины сплиттера считаются от целевой ширины — экранной при maximized,
        иначе от клампнутой ширины окна. show() повторно не вызывается.
        """
        state = self.track_panel.settings.window_state
        primary = QGuiApplication.primaryScreen()
        screen = None
        off_screen = False
        if state.x is not None and state.y is not None:
            screen = QGuiApplication.screenAt(QPoint(state.x, state.y))
            if screen is None:
                off_screen = True
        if screen is None:
            screen = primary
        if screen is not None:
            available = screen.availableGeometry()
        else:
            # Экран не определился вовсе — стартовый размер без клампа
            available = QRect(0, 0, state.width, state.height)
        width = max(self.minimumWidth(), min(state.width, available.width()))
        height = max(self.minimumHeight(), min(state.height, available.height()))
        if state.x is None or state.y is None or off_screen:
            x = available.left() + max(0, (available.width() - width) // 2)
            y = available.top() + max(0, (available.height() - height) // 2)
        else:
            x = max(available.left(), min(state.x, available.right() + 1 - width))
            y = max(available.top(), min(state.y, available.bottom() + 1 - height))
        self.setGeometry(x, y, width, height)
        # ширины сплиттера — от целевой ширины: при maximized окно займёт рабочую область
        self._apply_initial_splitter_sizes(
            available.width() if state.maximized else width
        )
        if state.maximized:
            self.showMaximized()
        else:
            self.show()

    def _current_window_state(self) -> WindowState:
        """Снимок состояния ОКНА плеера для settings.json (видео-fullscreen не входит).

        Если активно видео-fullscreen (_fullscreen_active): берётся окно ДО входа —
        `_fs_restore_geometry` и `_fs_was_maximized` (при maximized — normalGeometry).
        В Миниплеере/PiP (_mini_active/_pip_active/_pip_restore_pending) — ЕДИНОЕ
        базовое состояние обычного окна `_compact_restore_geometry`/`_compact_restore_maximized`,
        поэтому компактная геометрия в settings.json не попадает.
        Свёрнутое/развёрнутое окно отдают normalGeometry(), обычное — текущую геометрию.
        Пустой прямоугольник заменяется текущей геометрией, затем разумным дефолтом.
        """
        if self._mini_active or self._pip_active or self._pip_restore_pending:
            # Миниплеер/PiP: сохраняется оконное состояние ДО входа в первый
            # компактный режим (пустой прямоугольник заменится текущей геометрией
            # ниже — прежний fallback). Мини-геометрия в settings.json не попадает.
            rect = self._compact_restore_geometry
            maximized = self._compact_restore_maximized
        elif self._fullscreen_active:
            rect = self._fs_restore_geometry
            maximized = self._fs_was_maximized
            if maximized:
                normal = self.normalGeometry()
                if not normal.isEmpty():
                    rect = normal
        elif self.isMinimized():
            rect = self.normalGeometry()
            maximized = False
        elif self.isMaximized():
            rect = self.normalGeometry()
            maximized = True
        else:
            rect = self.geometry()
            maximized = False
        if rect.isEmpty():
            rect = self.geometry()
        if rect.isEmpty():
            rect = QRect(0, 0, 1920, 1040)
        return WindowState(
            maximized=maximized,
            x=rect.x(),
            y=rect.y(),
            width=rect.width(),
            height=rect.height(),
        )

    def _flush_window_state(self) -> None:
        """Сбрасывает состояние окна в settings.json; наружу ничего не бросает."""
        try:
            self.track_panel.settings.set_window_state(self._current_window_state())
        except Exception:  # noqa: BLE001 — выход не должен падать из-за настройки
            log.warning("Не удалось сохранить состояние окна", exc_info=True)

    def _apply_initial_splitter_sizes(self, width: int | None = None) -> None:
        """Один раз задаёт стартовую ширину панели треков.

        При включённой настройке «Сбрасывать ширину списка треков» — дефолт
        TRACK_PANEL_DEFAULT_WIDTH (504, как до шага 72). При выключенной — сохранённая
        в settings.json ширина (settings.track_list_width). Цель запоминается без
        клампа, фактическая ширина на старте клампится под окно; при расширении
        панель дорастёт до цели.
        width — ширина окна, если она уже известна (show_initial): иначе берётся
        текущая ширина сплиттера. Окно уже минимумов — цель запомнена, раскладку
        сделает resizeEvent.
        """
        if self._initial_splitter_sizes_applied:
            return
        self._initial_splitter_sizes_applied = True
        total = (width if width is not None else self.content_splitter.width())
        total -= SPLITTER_HANDLE_WIDTH
        desired = TRACK_PANEL_DEFAULT_WIDTH
        settings = self.track_panel.settings
        if not settings.reset_track_list_width:
            saved = settings.track_list_width
            if isinstance(saved, int) and not isinstance(saved, bool) and saved > 0:
                desired = saved
        desired = max(TRACK_PANEL_MIN_WIDTH, desired)
        self.content_splitter.set_target_width(desired)
        if total < NOW_PLAYING_MIN_WIDTH + TRACK_PANEL_MIN_WIDTH:
            return  # цель уже запомнена, раскладку сделает resizeEvent
        max_right = total - NOW_PLAYING_MIN_WIDTH
        applied_right = max(TRACK_PANEL_MIN_WIDTH, min(desired, max_right))
        self.content_splitter.setSizes([total - applied_right, applied_right])

    def _flush_track_list_width(self) -> None:
        """Сохраняет целевую ширину панели треков в settings.json (шаг 72).

        Пишется ЦЕЛЬ пользователя (content_splitter.target_width), а не фактическая
        ширина сжатого окна: при расширении панель вернётся к ней. Ширина пишется
        ВСЕГДА, даже при включённой настройке сброса: иначе последнее значение
        терялось бы при переключении настройки, и следующий запуск с выключенным
        сбросом взял бы устаревшее число.
        Цели нет — fallback по фактическим размерам: сплиттер; в видео-fullscreen —
        сохранённые до входа размеры (_fs_splitter_sizes), в mini/PiP — базовые
        размеры обычного окна (_compact_splitter_sizes), потому что сам сплиттер в
        этих режимах разложен под скрытую панель/окно mini. Панель скрыта/не
        разложена (меньше двух размеров, нулевая сумма или нулевая ширина панели) —
        сохранённое значение не портим. Наружу ничего не бросает: выход не должен
        падать из-за настройки.
        """
        target = self.content_splitter.target_width
        if not (
            isinstance(target, int)
            and not isinstance(target, bool)
            and target > 0
        ):
            if self._mini_active:
                # mini: цель снята (set_target_width(None)), а фактическая ширина
                # сплиттера — это окно mini целиком; ширину окна mini как ширину
                # панели НЕ пишем. Размеров «до входа» нет — значение не портим.
                if len(self._compact_splitter_sizes) != 2:
                    return
                sizes = self._compact_splitter_sizes
            elif (
                self._pip_active or self._pip_restore_pending
            ) and len(self._compact_splitter_sizes) == 2:
                sizes = self._compact_splitter_sizes
            elif self._fullscreen_active and len(self._fs_splitter_sizes) == 2:
                sizes = self._fs_splitter_sizes
            else:
                sizes = self.content_splitter.sizes()
            if len(sizes) < 2 or sum(sizes) <= 0 or sizes[1] <= 0:
                return
            target = sizes[1]
        try:
            self.track_panel.settings.set_track_list_width(target)
        except Exception:  # noqa: BLE001 — выход не должен падать из-за настройки
            log.warning("Не удалось сохранить ширину списка треков", exc_info=True)

    def _on_track_play_requested(self, track_id: str, number: int) -> None:
        """Клик «Включить трек» на обложке строки. В открытом Queue играет ИМЕННО эта позиция
        (id может дублироваться, поэтому номер строки важнее id), очередь сохраняется.
        В остальных вкладках — как раньше: очередь ПЕРЕЗАПИСЫВАЕТСЯ этим одним треком."""
        if self.library.get(track_id) is None:
            return
        if self.track_panel.track_list.shows_queue():
            index = number - 1
            queue = self.library.queue()
            if 0 <= index < len(queue) and queue[index] == track_id:
                self._play_queue_index(index)  # очередь не перезаписываем
                return
            # номер строки устарел: ищем трек в очереди по id, но очередь одним треком
            # НЕ сбрасываем — клик внутри Queue не имеет права менять её состав
            try:
                fallback = queue.index(track_id)
            except ValueError:
                return
            self._play_queue_index(fallback)
            return
        self.library.set_queue([track_id])
        self._queue_index = 0
        started = self.player.play_track(track_id)
        if not started:
            # файл не найден/не загрузился — обводка потерянного трека появляется сразу
            self.track_panel.track_list.update_missing(track_id)
        # очередь перезаписана одним треком (и при неудачном запуске) — метка «x/y» устарела
        self._refresh_queue_position()
        if self.track_panel.track_list.shows_queue():
            self.track_panel.track_list.populate()

    def _on_playlist_requested(self, track_id: str, number: int) -> None:
        """«Плейлист отсюда»: очередь ПЕРЕЗАПИСЫВАЕТСЯ составом открытой вкладки в его порядке
        (в обычном All Tracks — без скрытых), запускается выбранная строка. Порядок
        All/Archive/тегов не меняется: в очередь уходят только ссылки."""
        if self.library.get(track_id) is None:
            return
        selection = self.track_panel.track_list.playlist_selection(track_id, number)
        if selection is None:
            return  # запускать нечего: состав пуст или строка не найдена
        ids, start_index = selection
        try:
            self.library.set_queue(ids)   # состав уже без скрытых (в обычном All Tracks)
        except KeyError:
            return  # гонка: трек удалён между снимком и записью — очередь не тронута
        self._play_queue_index(start_index)     # выбранная строка (для скрытой — первый нескрытый ниже)
        # очередь заменена составом вкладки — метка «x/y» пересчитывается сразу
        self._refresh_queue_position()
        if self.track_panel.track_list.shows_queue():
            self.track_panel.track_list.populate()

    def _play_queue_index(self, index: int) -> bool:
        """Запускает запись очереди по индексу. Состав очереди не меняется, поэтому populate
        здесь не нужен. False — индекса нет, трек не найден или файл пропал."""
        queue = self.library.queue()
        if not 0 <= index < len(queue):
            return False
        track_id = queue[index]
        if self.library.get(track_id) is None:
            return False
        if not self.player.play_track(track_id):
            # запуск не удался: путь не починился или файла нет — показать обводку
            self.track_panel.track_list.update_missing(track_id)
            return False
        self._queue_index = index
        # вторая синхронизация метки «x/y»: при дубликатах id _resolve_queue_index мог
        # вернуть первое вхождение — индекс только что запущенной записи авторитетнее
        self._refresh_queue_position()
        return True

    def _resolve_queue_index(self) -> int | None:
        """Индекс играющей записи в очереди. Защита от «Добавить в Очередь» во время
        воспроизведения: сохранённый индекс валиден только пока указывает на активный трек,
        иначе берём первое вхождение активного id в очереди."""
        queue = self.library.queue()
        if self._queue_index is not None and 0 <= self._queue_index < len(queue):
            if queue[self._queue_index] == self._active_track_id:
                return self._queue_index
        if self._active_track_id is not None and self._active_track_id in queue:
            return queue.index(self._active_track_id)
        return None

    def _refresh_queue_position(self) -> None:
        """Пересчитывает метку второго ряда панели: позиция играющей записи в очереди.

        Источник — `library.queue()` и `_active_track_id`, позиция — `_resolve_queue_index()`.
        Валидацию и текст делает панель (`TrackPanel.set_queue_position`): при
        отсутствии позиции (нет активного трека или его нет в очереди) метка показывает
        только число треков («12»), при известной позиции — «x/y», при пустой
        очереди — пустой текст и скрытая метка. Ни JSON, ни воспроизведение, ни
        список не трогаются.
        """
        total = len(self.library.queue())
        position = self._resolve_queue_index()
        self.track_panel.set_queue_position(position, total)
        # та же метка в PiP-полосе: без активного трека она скрыта, пустой текст
        # (пустая очередь) — тоже; текст строит общий format_queue_position
        self.pip_overlay.set_queue_position(
            position, total, self._active_track_id is not None
        )
        # та же метка в верхнем ряду миниплеера: «x/y» без активного трека — число
        # треков, пустая очередь — пустая строка (шаг 79.1)
        self.mini_area.set_queue_position(position, total)

    def _on_queue_composition_changed(self) -> None:
        """Состав очереди изменился внутри панели/списка.

        Сначала полный сброс активного трека, если Очередь стала пустой (удаление
        треков из библиотеки), затем обновление метки «x/y».
        """
        self._reset_active_if_queue_empty()
        self._refresh_queue_position()

    def _on_queue_track_added(self) -> None:
        """Трек добавлен в очередь: подсветить счётчик «x/y» в плеере и миниплеере."""
        self.track_panel.flash_queue_position()
        self.mini_area.flash_queue_position()

    def _reset_active_if_queue_empty(self) -> None:
        """Полный сброс активного трека, если Очередь пуста (шаг 74).

        Инвариант: активный/загруженный трек не существует вне непустой Очереди.
        При пустой Очереди это полный сброс, как кнопка «Стоп» (player.reset()), а
        не stop(): stop() сохраняет _current, и Play перезапустил бы «висящий» трек.
        UI очищается только через существующий обработчик trackChanged(None).
        Метод идемпотентен, очередь не мутирует, save() не вызывает.
        """
        if self.library.queue():
            return
        if not self.player.has_current_track:
            return
        self.player.reset()

    def _on_next_track_requested(self) -> None:
        """Кнопка «Следующий трек»: переход на следующую запись очереди. На последней
        записи при включённом «Цикле Плейлиста» трек промотывается до конца, а заворот
        (или перемешивание) выполняет автозавершение _on_track_finished."""
        index = self._resolve_queue_index()
        if index is None:
            return
        queue = self.library.queue()
        if index == len(queue) - 1 and self._playlist_loop_enabled:
            self.player.seek_to(1.0)
            return
        self._play_relative(1)

    def _on_previous_track_requested(self) -> None:
        """Кнопка «Предыдущий трек»: переход на предыдущую запись очереди."""
        self._play_relative(-1)

    def _play_relative(self, step: int) -> None:
        """Переход по очереди на step записей от играющей. Без заворачивания: на краю
        ничего не происходит. Состав Queue не меняется — set_queue/populate не вызываются,
        _active_track_id обновляет play_track → trackChanged через _play_queue_index."""
        index = self._resolve_queue_index()
        if index is None:
            return
        target = index + step
        queue = self.library.queue()
        if not 0 <= target < len(queue):
            return
        self._play_queue_index(target)

    def _on_loop_toggle_requested(self, enabled: bool) -> None:
        """Кнопка «Цикл»: состояние живёт в MainWindow и влияет только на автозавершение."""
        self._loop_enabled = bool(enabled)
        self.now_playing.set_loop_enabled(self._loop_enabled)
        self.pip_overlay.set_loop_enabled(self._loop_enabled)
        self.mini_area.set_loop_enabled(self._loop_enabled)

    def _on_playlist_loop_toggle_requested(self, enabled: bool) -> None:
        """Кнопка «Цикл Плейлиста»: состояние живёт в MainWindow и влияет только на
        автозавершение очереди (последняя запись заворачивается на первую). Кнопку из кода
        не трогаем: checked-состояние — источник клика, как у «Повтора трека»."""
        self._playlist_loop_enabled = bool(enabled)
        if not enabled:
            self._loop_shuffle_enabled = False

    def _on_loop_shuffle_toggled(self, enabled: bool) -> None:
        """Режим Loop+Shuffle: при включении гарантирует цикл плейлиста; выключение
        Shuffle оставляет цикл плейлиста как есть."""
        self._loop_shuffle_enabled = bool(enabled)
        if self._loop_shuffle_enabled:
            self._playlist_loop_enabled = True

    def _on_mini_loop_shuffle_toggle_requested(self, enabled: bool) -> None:
        """Кнопка Loop мини: включить/выключить Loop+Shuffle с синхронизацией TrackPanel."""
        if enabled:
            if self._loop_enabled:
                self._on_loop_toggle_requested(False)
            self._on_playlist_loop_toggle_requested(True)
            self._on_loop_shuffle_toggled(True)
            self.track_panel.set_loop_shuffle_enabled(True)
            self.mini_area.set_loop_shuffle_enabled(True)
        else:
            if self._loop_enabled:
                self._on_loop_toggle_requested(False)
            self._on_playlist_loop_toggle_requested(False)
            self._on_loop_shuffle_toggled(False)
            self.track_panel.set_loop_shuffle_enabled(False)
            self.mini_area.set_loop_shuffle_enabled(False)

    def _on_shuffle_requested(self) -> None:
        """«Перемешать»: очередь ЗАМЕНЯЕТСЯ составом открытой вкладки в случайном порядке
        (в обычном All Tracks — без скрытых). Если активный трек входит в состав, он
        становится ПЕРВОЙ записью, остальные перемешиваются, а воспроизведение не
        трогается вообще: следующий/предыдущий, автопереход и удаление активной строки
        считают играющую запись нулевой (_queue_index = 0). Иначе — прежнее поведение:
        сразу играет первая запись перемешанной очереди. Сортировка секций и файлы
        на диске не трогаются."""
        ids = self.track_panel.track_list.queue_composition_ids()
        # защита от гонки: ссылки на уже удалённые треки в новую очередь не попадут
        ids = [track_id for track_id in ids if self.library.get(track_id) is not None]
        if not ids:
            return  # пустой список: очередь, воспроизведение и now playing остаются как были
        active = self._active_track_id
        if active is not None and active in ids:
            # Состав совпал с полной очередью → переносим ИМЕННО играющее вхождение
            # (при дубликатах id _resolve_queue_index знает, какая позиция играет).
            queue_before = self.library.queue()
            resolved = self._resolve_queue_index()
            hoist = ids.index(active)
            if ids == queue_before and resolved is not None and ids[resolved] == active:
                hoist = resolved
            active_id = ids.pop(hoist)
            random.shuffle(ids)  # перемешивается только остаток
            ids.insert(0, active_id)
            try:
                self.library.set_queue(ids)
            except KeyError:
                return  # set_queue валидирует до присвоения: очередь и файл не изменены
            # играющая запись теперь первая; плеер, now playing, пауза и позиция не трогаются
            self._queue_index = 0
            self._refresh_queue_position()
            if self.track_panel.track_list.shows_queue():
                self.track_panel.track_list.populate()
            return
        random.shuffle(ids)  # in-place: длина и мультимножество id сохраняются
        try:
            self.library.set_queue(ids)
        except KeyError:
            return  # set_queue валидирует до присвоения: очередь и файл не изменены
        self._play_queue_index(0)  # автоматический старт первой записи перемешанной очереди
        self._refresh_queue_position()
        if self.track_panel.track_list.shows_queue():
            self.track_panel.track_list.populate()  # перерисовать открытую вкладку Queue

    def _restart_shuffled_queue(self) -> None:
        """Конец очереди в режиме Loop+Shuffle: перемешать все id Queue (с дубликатами,
        без подъёма активного трека), сохранить и запустить индекс 0."""
        ids = [track_id for track_id in self.library.queue() if self.library.get(track_id) is not None]
        if not ids:
            return
        random.shuffle(ids)
        try:
            self.library.set_queue(ids)
        except KeyError:
            return
        self._play_queue_index(0)
        self._refresh_queue_position()
        if self.track_panel.track_list.shows_queue():
            self.track_panel.track_list.populate()

    def _on_track_finished(self) -> None:
        """Трек закончился (EndOfMedia): при «Повторе трека» — тот же трек заново, иначе
        автопереход к следующей записи очереди; при включённом «Цикле Плейлиста» последняя
        запись очереди заворачивается на первую (в режиме Loop+Shuffle — с перемешкой всей
        очереди). Без циклов последний трек останавливается."""
        if self.track_panel.track_list.is_drag_active():
            # QDrag.exec() крутит вложенный цикл событий: в этот момент очередь ещё старая,
            # и переход запустил бы не тот трек до drop. После drop автопереход не догоняем.
            return
        index = self._resolve_queue_index()
        if self._loop_enabled:
            if index is not None:
                self._play_queue_index(index)  # тот же индекс = тот же трек заново
                return
            if self._active_track_id is not None:
                if not self.player.play_track(self._active_track_id):
                    # повтор не удался (файл исчез/не загрузился) — показать обводку
                    self.track_panel.track_list.update_missing(self._active_track_id)
            return
        if index is None:
            return
        queue = self.library.queue()
        if index + 1 < len(queue):
            self._play_queue_index(index + 1)
        elif self._playlist_loop_enabled and queue:
            # «Цикл Плейлиста»: последняя запись заворачивается на первую запись Queue
            if self._loop_shuffle_enabled:
                self._restart_shuffled_queue()
            else:
                self._play_queue_index(0)

    def _on_queue_reordered(self, source: int, new_index: int) -> None:
        """Строка Queue переставлена (move_in_queue). Пересчитываем _queue_index тем же
        преобразованием: без этого «Убрать из Очереди» и автопереход смотрят на старую
        позицию, а при дубликатах id путают одинаковые вхождения.

        Метка «x/y» пересчитывается на КАЖДОМ выходе: при перестановке меняется номер
        играющего вхождения, даже если _queue_index ещё не знает позицию.
        """
        if self._queue_index is None:
            self._refresh_queue_position()
            return
        index = self._queue_index
        if index == source:
            self._queue_index = new_index
        else:
            if source < index:
                index -= 1  # изъятие строки выше сдвинуло играющую запись на 1 вверх
            if new_index <= index:
                index += 1  # вставка на позицию не ниже играющей сдвинула её на 1 вниз
            self._queue_index = index
        self._refresh_queue_position()

    def _on_queue_multi_reordered(self, moved_indices: list[int], target_index: int) -> None:
        """Групповой перенос блока строк Queue: пересчитываем _queue_index тем же
        преобразованием, чтобы «Убрать из Очереди», автопереход и next/prev продолжали
        указывать на ту же логическую запись. Сигнал приходит ПОСЛЕ изменения очереди,
        поэтому ориентир — старое значение self._queue_index, а НЕ _resolve_queue_index():
        при дубликатах id тот мог бы вернуть первое вхождение и потерять играющую запись.
        """
        active = self._queue_index
        if active is None:
            self._refresh_queue_position()
            return
        moved = list(moved_indices)  # старые индексы выделенных строк, возрастание
        count = len(moved)
        if active in moved:
            # записи блока встали подряд с target_index, относительный порядок сохранён
            self._queue_index = target_index + moved.index(active)
            self._refresh_queue_position()
            return
        # позиция активной записи в списке, из которого блок уже изъят
        remaining_index = active - sum(1 for index in moved if index < active)
        # блок вставлен не выше активной записи → она сдвинулась вниз на count
        if remaining_index < target_index:
            self._queue_index = remaining_index
        else:
            self._queue_index = remaining_index + count
        self._refresh_queue_position()

    def _on_track_meta_changed(self, track_id: str) -> None:
        """Название/описание/теги трека изменены. Строки списка панель уже обновила;
        здесь обновляем now playing, если изменённый трек сейчас играет."""
        if track_id != self._active_track_id:
            return
        self._refresh_now_playing()

    # --- Кнопки now playing: Archive/Hide/Edit/Fullscreen ---

    def _on_np_archive_requested(self) -> None:
        """Кнопка «В Архив/Из Архива» в now playing: повторяет поведение контекстного меню
        строк — архивирует/возвращает активный трек и пересобирает открытую вкладку."""
        if self._active_track_id is None:
            return
        track = self.library.get(self._active_track_id)
        if track is None:
            return
        try:
            if track.section == "archive":
                self.library.restore_track(self._active_track_id)
            else:
                self.library.archive_track(self._active_track_id)
        except (KeyError, ValueError):
            return
        self.track_panel.track_list.populate(preserve_scroll=True)
        self._refresh_now_playing()

    def _on_np_hide_requested(self) -> None:
        """Кнопка «Скрыть/Из Скрытых» в now playing: точечно переключает флаг hidden и
        обновляет затемнение строки без пересборки списка."""
        if self._active_track_id is None:
            return
        track = self.library.get(self._active_track_id)
        if track is None:
            return
        new_hidden = not track.hidden
        try:
            self.library.set_hidden(self._active_track_id, new_hidden)
        except (KeyError, ValueError):
            return
        self.track_panel.track_list.update_hidden(self._active_track_id, new_hidden)
        self._refresh_now_playing()

    def _on_np_field_edit_requested(self, field: str) -> None:
        """Двойной клик по названию/описанию в now playing: начать inline-правку.

        Исходный текст — кастомное название (может быть "") или описание; пустое
        название показывает placeholder с настоящим именем файла.
        """
        if self._pip_active:
            return
        if self._active_track_id is None:
            return
        track = self.library.get(self._active_track_id)
        if track is None:
            return
        if field == "title":
            text = track.title
            placeholder = PurePath(track.path).stem
        else:
            text = track.description
            placeholder = tr("main_window.description_placeholder")
        self.now_playing.begin_inline_edit(field, text, placeholder)

    def _on_np_inline_edit_committed(self, field: str, value: str) -> None:
        """Inline-правка в now playing сохранена: пишем в библиотеку и обновляем список.

        refresh_track_meta обновляет живые строки и эмитит trackMetaChanged —
        существующий _on_track_meta_changed обновит now playing.
        """
        if self._active_track_id is None:
            return
        try:
            if field == "title":
                self.library.set_title(self._active_track_id, value)
            else:
                self.library.set_description(self._active_track_id, value)
        except (KeyError, ValueError):
            return
        self.track_panel.refresh_track_meta(self._active_track_id)

    def _on_np_edit_tags_requested(self, anchor_global: QPoint) -> None:
        """Двойной клик по строке тегов в области активного трека: открывает существующий
        (единственный) экземпляр TrackTagsPopup в глобальной точке клика."""
        # страховка: в fullscreen и PiP правки/попапы не открываются
        if self._fullscreen_active or self._pip_active:
            return
        if self._active_track_id is None:
            return
        self.track_panel.open_track_tags_at(self._active_track_id, anchor_global)

    def _on_fullscreen_toggle_requested(self) -> None:
        """Кнопка «На весь экран» / двойной клик по видео: вход/выход из fullscreen-режима."""
        # в mini F игнорируется: миниплеер не уходит в fullscreen (шаг 78)
        if self._mini_active:
            return
        # в PiP (и пока PiP-выход не завершён) fullscreen не включается: F игнорируется
        if self._pip_active or self._pip_restore_pending:
            return
        if self._fullscreen_active:
            self._exit_fullscreen()
        else:
            self._enter_fullscreen()

    # --- Горячие клавиши: намерения из PlaybackHotkeys ---

    def _on_hotkey_area_switch_requested(self, category: str) -> None:
        """F1/F2/F3: показать рамку раздела на 1000 мс (шаг 129).

        Вызывается ТОЛЬКО сигналом `PlaybackHotkeys.areaSwitchRequested` (нажатие
        переключателя области, включая повторное нажатие уже активной). Смена
        активной области программно/кликами/Q/A/старт окна рамку не показывают.
        В PiP рамки нет; в Mini `active_track` (F1) запрещён движком и здесь
        дополнительно игнорируется. Скрытая/нулевая цель — рамка не показывается.
        """
        if getattr(self, "_pip_active", False):
            self._hide_area_flash()
            return
        if (
            getattr(self, "_mini_active", False)
            and category == CATEGORY_ACTIVE_TRACK
        ):
            self._hide_area_flash()
            return
        if category not in (
            CATEGORY_ACTIVE_TRACK,
            CATEGORY_CONTROLS,
            CATEGORY_TRACK_LIST,
        ):
            self._hide_area_flash()
            return
        widgets = self._area_flash_widgets(category)
        self._area_flash_targets = list(widgets)
        rect = self._area_flash_union_rect(widgets)
        if rect.isNull() or rect.isEmpty():
            self._area_flash.hide()
            return
        self._area_flash.show_around(rect, AREA_FLASH_DURATION_MS)

    def _area_flash_widgets(self, category: str) -> tuple[QWidget, ...]:
        """Целевые виджеты рамки для категории активной области."""
        if category == CATEGORY_ACTIVE_TRACK:
            return (self.now_playing,)
        if category == CATEGORY_CONTROLS:
            return (self.track_panel.controls_area,)
        if category == CATEGORY_TRACK_LIST:
            # нижняя часть правой панели целиком: список + футер (union)
            return (self.track_panel.track_list, self.track_panel.footer)
        return ()

    @staticmethod
    def _area_flash_union_rect(widgets) -> QRect:
        """Union видимых ненулевых виджетов в глобальных координатах."""
        union = QRect()
        for widget in widgets or ():
            if widget is None or not widget.isVisible():
                continue
            if widget.width() <= 0 or widget.height() <= 0:
                continue
            rect = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
            if rect.width() <= 0 or rect.height() <= 0:
                continue
            union = rect if union.isNull() else union.united(rect)
        return union

    def _refresh_area_flash(self) -> None:
        """Синхронизировать видимую рамку с текущей геометрией её целей."""
        overlay = getattr(self, "_area_flash", None)
        if overlay is None or not overlay.isVisible():
            return
        targets = getattr(self, "_area_flash_targets", ())
        rect = self._area_flash_union_rect(targets)
        if rect.isNull() or rect.isEmpty():
            overlay.hide()
            return
        overlay.update_around(rect)

    def _hide_area_flash(self) -> None:
        """Скрыть рамку раздела и забыть её цели (безопасно в любой момент)."""
        overlay = getattr(self, "_area_flash", None)
        if overlay is not None:
            overlay.hide()
        self._area_flash_targets = []

    def _on_area_flash_splitter_moved(self, *_args) -> None:
        """Сплиттер переехал: скорректировать рамку, если она видима."""
        self._refresh_area_flash()

    def _on_hotkey_section_switch_requested(self, section: str) -> None:
        """Q/A (switch_queue/switch_all_tracks): переключить раздел списка треков.

        Использует тот же путь, что и кнопки разделов (TrackListWidget.set_section):
        список сам эмитит viewModeChanged, обновляя иконки/кнопки/футер/теги.
        Плеер, очередь и активный трек не трогаются; неизвестное значение игнорируется.
        """
        if section == QUEUE_SECTION:
            self.track_panel.track_list.set_section(QUEUE_SECTION)
        elif section == "all":
            self.track_panel.track_list.set_section("all")

    def _on_hotkey_action(self, action_id: str) -> None:
        """Диспетчер действий активной области и панели управления (шаг 125).

        Вызываются только существующие обработчики/публичные методы виджетов;
        действия списка/футера и переключение тегов (шаги 127/128), как и
        неизвестные id, здесь — no-op. Допуск по режиму/области/конфликту уже
        выполнил PlaybackHotkeys до эмита actionTriggered.
        """
        if action_id == "active_loop_track":
            self._on_loop_toggle_requested(not self._loop_enabled)
        elif action_id == "active_mute_toggle":
            self.player.toggle_mute()
        elif action_id == "active_previous_track":
            self._on_previous_track_requested()
        elif action_id == "active_next_track":
            self._on_next_track_requested()
        elif action_id == "active_stop_track":
            self._on_stop_requested()
        elif action_id == "active_archive_track":
            self._on_np_archive_requested()
        elif action_id == "active_hide_track":
            self._on_np_hide_requested()
        elif action_id == "active_edit_title":
            self._on_np_field_edit_requested("title")
        elif action_id == "active_edit_description":
            self._on_np_field_edit_requested("description")
        elif action_id == "active_edit_tags":
            self._on_np_edit_tags_requested(
                self.now_playing.edit_tags_anchor_global()
            )
        elif action_id == "edit_player_name":
            if self._fullscreen_active or self._mini_active or self._pip_active:
                return
            self.title_bar.begin_player_name_edit()
        elif action_id == "pin_toggle":
            if self._mini_active and not self._pin_kept_between_modes():
                current = self._mini_pinned
            else:
                current = self._pinned
            self._on_pin_toggled(not current)
        elif action_id == "open_settings":
            self._on_settings_requested()
        elif action_id == "toggle_mini":
            if self._pip_active:
                self._enter_mini_from_pip()
            elif self._mini_active:
                self._exit_mini()
            else:
                self._enter_mini()
        elif action_id == "toggle_pip":
            if self._pip_active:
                self._exit_pip()
            elif self._mini_active:
                self._enter_pip_from_mini()
            else:
                self._enter_pip()
        elif action_id == "open_no_tag":
            self.track_panel.track_list.set_tag_filter(NO_TAG_NAME)
        elif action_id == "open_archive":
            self.track_panel.track_list.set_section("archive")
        elif action_id == "focus_search":
            if self._fullscreen_active:
                return
            self.track_panel.focus_search()
        elif action_id == "toggle_manual_sort":
            self.track_panel.toggle_manual_sort()
        elif action_id == "shuffle_playlist":
            self.track_panel.shuffle_playlist()
        elif action_id == "playlist_loop_toggle":
            self.track_panel.toggle_playlist_loop()
        elif action_id == "loop_shuffle_toggle":
            self._on_mini_loop_shuffle_toggle_requested(not self._loop_shuffle_enabled)
        elif action_id == "open_tags_popup":
            if self._fullscreen_active or self._pip_active:
                return
            self.track_panel.open_tags_popup()
        elif action_id == "previous_tag":
            self.track_panel.select_previous_tag()
        elif action_id == "next_tag":
            self.track_panel.select_next_tag()
        elif action_id == "select_prev_track":
            self.track_panel.track_list.select_prev_track()
        elif action_id == "select_next_track":
            self.track_panel.track_list.select_next_track()
        elif action_id.startswith("list_"):
            self.track_panel.run_list_action(action_id)
        elif action_id.startswith("footer_"):
            self.track_panel.run_footer_action(action_id)

    def _on_track_list_selection_changed(self, selected: int, total: int) -> None:
        """Синхронизация флага приоритета футера с выделением списка треков."""
        self._hotkeys.set_selection_active(selected > 0)

    def _on_hotkeys_changed(self) -> None:
        """Настройки горячих клавиш сохранены/сброшены: перечитать привязки движка.

        PlaybackHotkeys не пересоздаётся и app-фильтр не переустанавливается:
        reload_hotkeys сам останавливает автоповтор и сохраняет активную область.
        """
        self._hotkeys.reload_hotkeys()

    def _on_hotkey_volume_step(self, delta: int) -> None:
        """Стрелки/колесо: дельта в процентах; 0..200 клампит контроллер."""
        self.player.set_volume(self.player.volume + int(delta))

    def _on_hotkey_seek_step(self, delta_ms: int) -> None:
        """Стрелки: относительная перемотка, кламп — внутри mpv; текст — в fullscreen."""
        if not self.player.seek_by_ms(int(delta_ms)):
            return
        self._show_fs_seek_overlay(self.player.position_ms + int(delta_ms))

    def _on_hotkey_seek_start(self) -> None:
        """Insert (Num_0 без NumLock): в начало трека."""
        if self.player.seek_to_start():
            self._show_fs_seek_overlay(0)

    def _on_seek_requested(self, fraction: float) -> None:
        """Дорожка прогресса (клик/драг) и цифры 0–9: перемотка + подсказка в fullscreen."""
        fraction = max(0.0, min(1.0, float(fraction)))
        if not self.player.seek_to(fraction):
            return
        self._show_fs_seek_overlay(round(fraction * self.player.duration_ms))

    def _on_player_volume_changed(self, percent: int) -> None:
        """Громкость изменилась любым путём (стрелки/колесо/дорожка/fullscreen)."""
        self._show_fs_volume_overlay(percent)
        # перезапуск debounce на каждое изменение: запись — после паузы 300 мс
        self._volume_save_timer.start()

    def _flush_volume_setting(self) -> None:
        """Сбрасывает громкость плеера в settings.json (источник истины — PlayerController).

        Повторный вызов безопасен: при совпадении Settings.set_volume вернёт False
        без записи файла.
        """
        self._volume_save_timer.stop()
        self.track_panel.settings.set_volume(self.player.volume)

    # --- Полноэкранные подсказки громкости и перемотки ---

    def _ensure_fs_overlays(self) -> None:
        """Лениво создаёт два QLabel-подсказки нативными детьми ГЛАВНОГО окна.

        objectName заданы, чтобы размер можно было менять и правилом QSS
        (#fullscreenVolumeLabel / #fullscreenSeekLabel), не трогая styles.qss сейчас.
        """
        if self._fs_volume_label is not None:
            return
        self._fs_volume_label = self._create_fs_overlay_label("fullscreenVolumeLabel")
        self._fs_seek_label = self._create_fs_overlay_label("fullscreenSeekLabel")

    def _create_fs_overlay_label(self, object_name: str) -> QLabel:
        """Создаёт нативную подсказку поверх видео: иначе её закроет HWND видео-хоста.

        Хост mpv остаётся в этом же окне, поэтому подсказка-сосед создаётся с parent=self:
        затем raise_() поднимает её над нативным хостом, как раньше в отдельном окне.
        """
        label = QLabel(self)
        label.setObjectName(object_name)
        label.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet(
            "color: #FFFFFF; background-color: #141414; border-radius: 8px;"
            " padding: 6px 14px;"
        )
        font = label.font()
        font.setPixelSize(FULLSCREEN_OVERLAY_FONT_SIZE)
        font.setBold(True)
        label.setFont(font)
        label.hide()
        return label

    def _place_fs_overlays(self) -> None:
        """Ставит подсказки по краям окна: громкость — сверху справа, перемотка — снизу справа."""
        if self._fs_volume_label is None:
            return
        self._fs_volume_label.adjustSize()
        self._fs_seek_label.adjustSize()
        margin = FULLSCREEN_OVERLAY_MARGIN
        self._fs_volume_label.move(
            max(0, self.width() - self._fs_volume_label.width() - margin), margin
        )
        self._fs_seek_label.move(
            max(0, self.width() - self._fs_seek_label.width() - margin),
            max(0, self.height() - self._fs_seek_label.height() - margin),
        )
        # оба лейбла — нативные соседи видео-хоста: поднимаем после каждой перестановки
        self._fs_volume_label.raise_()
        self._fs_seek_label.raise_()

    def _show_fs_volume_overlay(self, percent: int) -> None:
        """Показывает текущее значение громкости в fullscreen и запускает автоскрытие."""
        if not self._fullscreen_active:
            return
        self._ensure_fs_overlays()
        if self._fs_volume_label is None:
            return
        self._fs_volume_label.setText(
            tr("main_window.fs_volume", percent=int(percent))
        )
        self._place_fs_overlays()
        self._fs_volume_label.show()
        self._fs_volume_label.raise_()
        self._fs_volume_hide_timer.start()

    def _show_fs_seek_overlay(self, position_ms: int) -> None:
        """Показывает таймкод, на который перемотали трек (только в fullscreen)."""
        if not self._fullscreen_active:
            return
        self._ensure_fs_overlays()
        if self._fs_seek_label is None:
            return
        position_ms = max(0, int(position_ms))
        duration_ms = self.player.duration_ms
        if duration_ms > 0:
            position_ms = min(position_ms, duration_ms)
        self._fs_seek_label.setText(
            tr("main_window.fs_seek", timecode=format_timecode(position_ms))
        )
        self._place_fs_overlays()
        self._fs_seek_label.show()
        self._fs_seek_label.raise_()
        self._fs_seek_hide_timer.start()

    def _hide_fs_volume_label(self) -> None:
        if self._fs_volume_label is not None:
            self._fs_volume_label.hide()

    def _hide_fs_seek_label(self) -> None:
        if self._fs_seek_label is not None:
            self._fs_seek_label.hide()

    def _hide_fs_overlays(self) -> None:
        """Сбрасывает подсказки при входе/выходе: старый текст не должен висеть."""
        self._fs_volume_hide_timer.stop()
        self._fs_seek_hide_timer.stop()
        self._hide_fs_volume_label()
        self._hide_fs_seek_label()

    # --- Оверлей fullscreen: показ по движению курсора (шаг 75) ---

    def _show_fs_ui(self) -> None:
        """Показывает оверлей now playing поверх видео и запускает автоскрытие.

        Позиционирование — из NowPlayingArea (полосы прижимаются к краям области),
        курсор возвращается из пустого состояния: движение мыши возвращает оба.
        """
        if not self._fullscreen_active or self.isMinimized():
            return
        self.now_playing.place_fullscreen_overlay()
        self.now_playing.set_fullscreen_overlay_visible(True)
        self.now_playing.set_fullscreen_cursor_hidden(False)
        self._fs_ui_visible = True
        self._fs_ui_hide_timer.start()

    def _hide_fs_ui(self) -> None:
        """Прячет оверлей и курсор (3 с без движения мыши)."""
        if not self._fullscreen_active:
            return
        self._fs_ui_hide_timer.stop()
        self.now_playing.set_fullscreen_overlay_visible(False)
        self.now_playing.set_fullscreen_cursor_hidden(True)
        # полоса-оверлей исчезла вместе с дорожкой прогресса — превью кадра не должно
        # остаться висеть над видео (шаг 75.1)
        self.frame_preview.hide()
        self._fs_ui_visible = False

    def _on_fs_ui_hide_timeout(self) -> None:
        """Таймер автоскрытия: открытый попап, модальное окно или drag его откладывают."""
        if not self._fullscreen_active:
            return
        app = QApplication.instance()
        if app is not None and (
            app.activePopupWidget() is not None
            or app.activeModalWidget() is not None
        ):
            # попап закрывается сам — оверлей под ним не должен исчезнуть раньше
            self._fs_ui_hide_timer.start()
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            # идёт перетаскивание (дорожка/громкость/ручка) — ждём отпускания
            self._fs_ui_hide_timer.start()
            return
        self._hide_fs_ui()

    def _poll_fs_cursor(self) -> None:
        """Опрос позиции курсора: любое её изменение внутри окна возвращает оверлей."""
        if not self._fullscreen_active:
            return
        pos = QCursor.pos()
        if pos == self._fs_last_cursor_pos:
            # курсор не двигался: таймер автоскрытия продолжает свой отсчёт
            return
        self._fs_last_cursor_pos = pos
        if not self.frameGeometry().contains(pos):
            return
        self._show_fs_ui()

    def _start_fs_ui_tracking(self) -> None:
        """Запускает показ/автоскрытие оверлея (в конце входа в fullscreen)."""
        self._fs_last_cursor_pos = QCursor.pos()
        self._fs_ui_poll_timer.start()
        self._show_fs_ui()

    def _stop_fs_ui_tracking(self) -> None:
        """Останавливает опрос, прячет оверлей и возвращает курсор.

        Вызывается в выходе из fullscreen ДО showNormal/showMaximized и первой строкой
        closeEvent: пустой курсор не должен пережить режим/закрытие, а полосы не
        должны остаться висеть в оконном режиме.
        """
        self._fs_ui_hide_timer.stop()
        self._fs_ui_poll_timer.stop()
        self._fs_last_cursor_pos = None
        self.now_playing.set_fullscreen_overlay_visible(False)
        self.now_playing.set_fullscreen_cursor_hidden(False)
        # при выходе из fullscreen/закрытии окна превью кадра не должно остаться
        # висеть над уже оконным интерфейсом (шаг 75.1)
        self.frame_preview.hide()
        self._fs_ui_visible = False

    def _settle_layouts(self) -> None:
        """Синхронно дожимает отложенные перестройки раскладок (центральный layout,
        QSplitter). Без этого activate() разморозки посчитал бы раскладку по СТАРЫМ
        размерам сплиттера и хост получил бы второй ресайз следующим тиком."""
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)

    def _enter_fullscreen(self) -> None:
        """Fullscreen — режим ГЛАВНОГО окна: видео-хост mpv остаётся на месте.

        Хост (wid задаётся один раз в playback.py) НЕ меняет родителя и НЕ скрывается ни
        на кадр: скрываются тайтл-бар и панель треков, а инфо-блок, прогресс и панель
        кнопок ПЕРЕНОСЯТСЯ в две прозрачные top-level полосы-оверлеи (§5.96), поэтому
        layout отдаёт хосту всю площадь окна, а mpv перерисовывает кадр под новый размер
        HWND. Отдельного top-level окна и переноса хоста нет (см. §5.25): любая
        перестановка hide/reparent ХОСТА заставляла mpv отдавать последний кадр,
        растянутый под новый размер, до перестройки VO из-за смены wid.

        Состояние видео-режима в settings.json НЕ сохраняется: в _fs_was_maximized
        запоминается, было ли ОКНО развёрнуто до входа, — туда окно и вернётся при выходе,
        а _current_window_state в fullscreen отдаёт именно это оконное состояние.

        Порядок важен: UI скрывается ДО смены режима окна при старом размере, а раскладка
        NowPlayingArea размораживается ПОСЛЕ showFullScreen и _settle_layouts — тогда
        видео-хост получает ровно один Resize под уже конечный размер экрана.
        """
        if self._fullscreen_active:
            return
        if self._mini_active:
            # миниплеер не переходит в fullscreen (шаг 78): сначала «Back»
            return
        if self._pip_active or self._pip_restore_pending:
            # PiP и fullscreen взаимоисключающие: пока PiP-выход не завершён — ждём
            return
        if self._fs_restore_pending:
            # предыдущий выход ещё не завершён — дожать, иначе сохранённая геометрия неверна
            self._finish_exit_fullscreen(force=True)
        self._fs_was_maximized = self.isMaximized()
        self._fs_restore_geometry = self.geometry()
        sizes = self.content_splitter.sizes()
        # [0, 0] — сплиттер ещё не разложен: нечего восстанавливать, иначе схлопнем панель
        self._fs_splitter_sizes = sizes if sum(sizes) > 0 else []
        self._fs_restore_pending = False
        # заморозка ДО любых изменений окна/видимости: хост не должен ресайзиться
        # на промежуточных размерах
        self.now_playing.freeze_layout()
        # флаг ставится ДО showFullScreen: changeEvent уже должен знать про режим
        self._fullscreen_active = True
        self._update_pin_visibility()  # «Pin» в fullscreen не показывается
        self._hide_fs_overlays()
        # превью кадра в fullscreen работает (шаг 75.1): дорожка прогресса переезжает в
        # полосу-оверлей, поэтому скрывать попап на входе не нужно — он привязан к
        # курсору и гаснет сам по previewHidden/неактивности (_hide_fs_ui)
        # активный inline-редактор инфо-блока прячем ДО переноса инфо-блока в оверлей:
        # иначе поле осталось бы висеть поверх видео/потеряло фокус уже в другом окне
        self.now_playing.cancel_inline_edit()
        # то же для правки названия в шапке: шапка сейчас скроется целиком
        self.title_bar.cancel_player_name_edit()
        self.title_bar.hide()
        self.track_panel.hide()
        self.now_playing.set_fullscreen_mode(True)
        # полосы-оверлеи — отдельные top-level поверхности: колесо над ними тоже
        # должно менять громкость (метод идемпотентен, повторный вход безопасен)
        for surface in self.now_playing.fullscreen_overlay_bars:
            self._hotkeys.add_wheel_surface(surface)
        self._update_edge_visibility()
        self.showFullScreen()
        self._settle_layouts()
        # единственный ресайз видео-хоста: раскладка уже посчитана под размер экрана
        self.now_playing.thaw_layout()
        # подсказки создаются после входа: их родитель — это же окно
        self._ensure_fs_overlays()
        self._place_fs_overlays()
        # оверлей now playing показывается сразу и гаснет через 3 с без движения мыши
        self._start_fs_ui_tracking()
        self.activateWindow()

    def _exit_fullscreen(self) -> None:
        """Выходит из fullscreen: снимает оверлей и возвращает UI в оконный режим.

        Оверлей now playing и курсор снимаются ЗДЕСЬ (`_stop_fs_ui_tracking`) до
        showNormal/showMaximized: полосы не должны провисеть в оконном режиме ни кадра.
        Виджеты из полос возвращаются в layout, а тайтл-бар и панель треков —
        показываются уже в _finish_exit_fullscreen, когда окно приняло сохранённый
        размер. Видео-хост всё это время остаётся в layout и не ресайзится (раскладка
        заморожена): showMaximized() из fullscreen отдаёт виджетную геометрию только
        следующим тиком, и показ интерфейса на промежуточном размере давал каскад
        ресайзов хоста.
        """
        if not self._fullscreen_active:
            return
        self.now_playing.freeze_layout()
        self._fullscreen_active = False
        self._hide_fs_overlays()
        # спрятать оверлей и вернуть курсор ДО showNormal/showMaximized
        self._stop_fs_ui_tracking()
        self._fs_restore_pending = True
        # НЕ setGeometry(saved): он перезаписывает normalGeometry(), и кнопка
        # «восстановить» в тайтл-баре перестаёт возвращать обычный размер окна.
        if self._fs_was_maximized:
            self.showMaximized()
        else:
            self.showNormal()
        # для showNormal() размер приходит синхронно и выход завершится сразу;
        # для showMaximized() настоящий размер — следующим тиком (resizeEvent)
        self._finish_exit_fullscreen()
        if self._fs_restore_pending:
            self._fs_finish_fallback_timer.start()

    def _finish_exit_fullscreen(self, force: bool = False) -> None:
        """Завершает выход из fullscreen, когда окно уже имеет сохранённый размер:
        возвращает UI, ширины сплиттера и размораживает раскладку одним проходом.
        `set_fullscreen_mode(False)` здесь возвращает инфо-блок, прогресс и панель
        кнопок из полос-оверлеев в корневой layout в исходном порядке (§5.96).
        force=True — страховка по таймеру, если ресайз не пришёл."""
        if not self._fs_restore_pending:
            return
        if not force and self.size() != self._fs_restore_geometry.size():
            # это промежуточный размер — ждём настоящий
            return
        # ДО работы: защита от реэнтранси (show()/setSizes() могут дёрнуть resizeEvent)
        self._fs_restore_pending = False
        self._fs_finish_fallback_timer.stop()
        self.title_bar.show()
        self._update_pin_visibility()  # оконный режим — «Pin» снова доступна
        self.track_panel.show()
        self.now_playing.set_fullscreen_mode(False)
        self._settle_layouts()
        if self._fs_splitter_sizes:
            self.content_splitter.setSizes(self._fs_splitter_sizes)
            self._settle_layouts()
        # единственный ресайз видео-хоста: окно уже конечного размера
        self.now_playing.thaw_layout()
        self._update_edge_visibility()
        # Страховка: Qt сам снимает WS_THICKFRAME в showFullScreen() и возвращает
        # при выходе. Если когда-нибудь не вернёт — Snap снова заработает здесь.
        # При уже стоящем бите это no-op без SetWindowPos (инвариант §5.25).
        install_native_frame(self)
        # Закрепление поверх остальных — тоже страховка: смена fullscreen-режима
        # может сбросить Z-порядок окна. Окно не пересоздаётся, геометрия не тронется.
        if self._pinned:
            set_window_always_on_top(self, True)

    def _on_fs_finish_fallback(self) -> None:
        """Таймер-страховка: дожать выход, даже если размер так и не совпал."""
        self._finish_exit_fullscreen(force=True)

    # --- Компактные режимы: общее базовое состояние и Миниплеер (шаг 78) ---

    def _save_compact_restore_state(self) -> None:
        """Запоминает состояние ОБЫЧНОГО окна перед входом в компактный режим.

        Вызывается ТОЛЬКО при входе в PiP или mini из обычного окна: переходы
        PiP ↔ Mini базовое состояние не перезаписывают, поэтому возврат в обычное
        окно всегда идёт туда, откуда пользователь ушёл в первый компактный режим.
        При maximized берётся normalGeometry() — именно её вернёт кнопка
        «восстановить»; пустой прямоугольник заменяется текущей геометрией.
        Размеры сплиттера сохраняются только если он реально разложен (сумма > 0).
        """
        self._compact_restore_maximized = self.isMaximized()
        geometry = (
            self.normalGeometry()
            if self._compact_restore_maximized
            else self.geometry()
        )
        if geometry.isEmpty():
            geometry = self.geometry()
        self._compact_restore_geometry = QRect(geometry)
        sizes = self.content_splitter.sizes()
        self._compact_splitter_sizes = list(sizes) if sum(sizes) > 0 else []

    def _available_geometry_for(self, x: int, y: int) -> QRect:
        """Рабочая область экрана точки (x, y); fallback — primaryScreen/1920×1040."""
        screen = QGuiApplication.screenAt(QPoint(int(x), int(y)))
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is not None:
            return screen.availableGeometry()
        return QRect(0, 0, 1920, 1040)

    @staticmethod
    def _valid_mode_size(size: QSize | None) -> bool:
        """Собственный размер компактного режима: не None, ширина и высота > 0."""
        return (
            isinstance(size, QSize)
            and size.width() > 0
            and size.height() > 0
        )

    def _pip_entry_geometry(
        self,
        x: int,
        y: int,
        preferred_width: int,
        keep_preferred_width: bool = False,
    ) -> tuple[QRect, QSize]:
        """16:9-прямоугольник PiP от точки/ширины + максимальный размер 16:9.

        Ширина не меньше PIP_MIN_WIDTH и не больше 16:9-окна, физически влезающего
        в экран; x/y берутся как есть, без клампа в рабочую область одного
        монитора (окно может пересекать мониторы или выходить за экран). При
        keep_preferred_width (собственный размер PiP) ширина не поджимается
        экранным лимитом, а максимум не меньше её. Максимум всегда не меньше
        фактического размера прямоугольника.
        Возвращает прямоугольник и `_pip_max_size`.
        """
        available = self._available_geometry_for(x, y)
        max_width = min(
            available.width(),
            round(available.height() * PIP_ASPECT_NUM / PIP_ASPECT_DEN),
        )
        max_width = max(PIP_MIN_WIDTH, max_width)
        width = max(PIP_MIN_WIDTH, int(preferred_width))
        if keep_preferred_width:
            max_width = max(max_width, width)
        else:
            width = min(width, max_width)
        height = max(
            PIP_MIN_HEIGHT, round(width * PIP_ASPECT_DEN / PIP_ASPECT_NUM)
        )
        left = int(x)
        top = int(y)
        max_height = max(
            round(max_width * PIP_ASPECT_DEN / PIP_ASPECT_NUM), height
        )
        max_size = QSize(max_width, max_height)
        return QRect(left, top, width, height), max_size

    def _enter_mini(self) -> None:
        """Вход в Миниплеер из обычного окна.

        Сохраняет базовое состояние окна, прячет шапку и NowPlayingArea, показывает
        область mini сверху и панель треков снизу и ставит компактную геометрию:
        правый край mini совпадает с правым краем текущего видимого окна (в
        maximized — с правым краем рабочей области экрана), y и высоту берём из
        normalGeometry()/restore, ширину — по ширине панели треков, не меньше
        MINI_MIN_WIDTH. Позиция и размер не клампятся к одному монитору (шаг 150).
        Окно НЕ становится maximized.
        Pin (шаг 85): при включённой keep_pin_between_modes миниплеер наследует Pin
        обычного окна (`_mini_pinned = _pinned`); при выключенной — всегда стартует
        НЕзакреплённым (`_mini_pinned = False`, topmost снят, кнопка мини снята), не
        меняя `_pinned`, settings.json и кнопку шапки.
        """
        if self._mini_active or self._fullscreen_active or self._pip_active:
            return
        self._hide_area_flash()
        if self._fs_restore_pending:
            # предыдущий выход из fullscreen ещё не завершён — дожать, иначе
            # сохранённая оконная геометрия будет неверна
            self._finish_exit_fullscreen(force=True)
        self._save_compact_restore_state()
        self._hotkeys.stop_repeat()
        self.frame_preview.hide()
        self.title_bar.cancel_player_name_edit()
        self.now_playing.cancel_inline_edit()
        # поп-апы тегов и незавершённые inline-правки строк не должны пережить
        # исчезновение панели/строк
        self.track_panel.close_transient_ui()

        restore = self._compact_restore_geometry
        available = self._available_geometry_for(restore.x(), restore.y())
        if self._valid_mode_size(self._mini_own_size):
            width = max(MINI_MIN_WIDTH, self._mini_own_size.width())
            height = max(MINI_MIN_HEIGHT, self._mini_own_size.height())
        else:
            width = max(
                MINI_MIN_WIDTH, self.track_panel.width() or TRACK_PANEL_DEFAULT_WIDTH
            )
            height = max(MINI_MIN_HEIGHT, restore.height())
        # правый край — эксклюзивный (x + width); выравнивание мини по правому
        # краю текущего видимого окна (в maximized — по правому краю рабочей области)
        if self._compact_restore_maximized:
            right_edge = available.x() + available.width()
        else:
            right_edge = self.x() + self.width()
        x = right_edge - width
        y = restore.y()

        # флаг ДО смены геометрии: resizeEvent панели уже должен знать про mini
        self._mini_active = True
        self._hotkeys.set_mode("mini")
        # цель ширины панели снимается, чтобы ContentSplitter не мешал панели
        # занять всю ширину окна mini; вернётся при выходе в обычное окно
        self._compact_splitter_target = self.content_splitter.target_width
        self.content_splitter.set_target_width(None)
        self.setMinimumSize(MINI_MIN_WIDTH, MINI_MIN_HEIGHT)
        self.setMaximumSize(16777215, 16777215)
        if self._compact_restore_maximized:
            self.showNormal()  # компактное окно не может быть maximized
        self.title_bar.hide()
        self.now_playing.hide()
        self.mini_area.show()
        self.track_panel.show()
        self.track_panel.set_mini_mode(True)
        self.setGeometry(QRect(x, y, width, height))
        self.content_splitter.setSizes([0, width])
        self._fill_mini_area()
        self._update_edge_visibility()
        for edge in self._edge_widgets:
            edge.raise_()
        if self._pin_kept_between_modes():
            self._mini_pinned = self._pinned
        else:
            self._mini_pinned = False
        set_window_always_on_top(self, self._mini_pinned)
        self.mini_area.set_pinned(self._mini_pinned)
        self.activateWindow()

    def _enter_mini_from_pip(self) -> None:
        """Переход PiP → Миниплеер: обычное окно НЕ должно мелькнуть ни на кадр.

        PiP-полосы гасятся, `NowPlayingArea` снимает PiP-режим и скрывается вместе
        с шапкой; `_exit_pip`/`_finish_exit_pip` НЕ вызываются — иначе окно сначала
        вернулось бы в обычную геометрию. Собственный размер PiP запоминается
        (`_pip_own_size`); mini получает `_mini_own_size`, если он есть, иначе
        ширина/y берутся у окна PiP (правый край mini совпадает с правым краем PiP),
        а высота — из базового обычного окна. Позиция и размер не клампятся к
        одному монитору (шаг 150).
        Pin (шаг 85): как и _enter_mini — при включённой настройке mini берёт
        `_pinned`, при выключенной стартует незакреплённым, не меняя Pin обычного
        окна (который PiP не редактирует).
        """
        if not self._pip_active:
            return
        self._hide_area_flash()
        # геометрия PiP снимается ДО любых изменений окна
        pip_x = self.x()
        pip_y = self.y()
        pip_width = self.width()
        self._pip_own_size = QSize(self.width(), self.height())
        if self._valid_mode_size(self._mini_own_size):
            width = max(MINI_MIN_WIDTH, self._mini_own_size.width())
            height = max(MINI_MIN_HEIGHT, self._mini_own_size.height())
        else:
            height = self._compact_restore_geometry.height()
            width = max(MINI_MIN_WIDTH, pip_width)
            height = max(MINI_MIN_HEIGHT, int(height or MINI_MIN_HEIGHT))
        # правый край mini = правый край текущего окна PiP (эксклюзивные координаты)
        x = (pip_x + pip_width) - width
        y = pip_y

        self._pip_poll_timer.stop()
        self._pip_exit_fallback_timer.stop()
        self.pip_overlay.hide_overlay()
        self.frame_preview.hide()
        self._hotkeys.stop_repeat()
        # снять PiP-режим с now playing ДО его скрытия: на выходе из PiP обратно
        # окно интерфейс должен быть в обычном состоянии
        self.now_playing.set_pip_mode(False, 0)
        self.now_playing.hide()
        self._pip_active = False
        # PiP больше нет: если topmost был снят ради оверлея «Ножниц», флаг не
        # должен пережить выход (сам topmost восстановит _finish_exit_pip/_pinned)
        self._pip_topmost_suspended = False
        self._pip_restore_pending = False
        self._pip_resize_guard = False
        self._pip_last_size = QSize()
        self._mini_active = True
        self._hotkeys.set_mode("mini")
        self._compact_splitter_target = self.content_splitter.target_width
        self.content_splitter.set_target_width(None)
        self.setMinimumSize(MINI_MIN_WIDTH, MINI_MIN_HEIGHT)
        self.setMaximumSize(16777215, 16777215)
        self.title_bar.hide()  # в PiP уже скрыта — фиксируем явно
        self.track_panel.show()
        self.track_panel.set_mini_mode(True)
        self.mini_area.show()
        self.setGeometry(QRect(x, y, width, height))
        self.content_splitter.setSizes([0, width])
        self._settle_layouts()
        self.now_playing.thaw_layout()
        self._fill_mini_area()
        self._update_edge_visibility()
        for edge in self._edge_widgets:
            edge.raise_()
        if self._pin_kept_between_modes():
            self._mini_pinned = self._pinned
        else:
            self._mini_pinned = False
        set_window_always_on_top(self, self._mini_pinned)
        self.mini_area.set_pinned(self._mini_pinned)
        self.activateWindow()

    def _exit_mini(self) -> None:
        """Выход из Миниплеера в обычное окно.

        Собственный размер mini запоминается (`_mini_own_size`) до смены геометрии.
        Обычное окно ставится так, чтобы его правый
        край совпадал с правым краем текущего окна mini (y/ширина/высота — из
        restore; x не клампится в один монитор — окно может пересекать границу
        мониторов, шаг 150). Восстанавливаются
        минимальный/максимальный размер, геометрия и maximized базового окна,
        цель и размеры сплиттера.
        Pin (шаг 85): фактический topmost и кнопка шапки восстанавливаются по Pin
        обычного окна (`_pinned`); Pin Миниплеера НЕ переносится (при выключенной
        настройке `_pinned`/settings.json не менялись). Кнопка mini (скрыта) остаётся
        отражать `_mini_pinned`.
        """
        if not self._mini_active:
            return
        self._hide_area_flash()
        self._mini_own_size = QSize(self.width(), self.height())
        # правый край текущего окна mini снимается ДО скрытия/смены геометрии
        mini_right_excl = self.x() + self.width()
        self._mini_active = False
        self._hotkeys.set_mode("normal")
        self.mini_area.hide()
        self.track_panel.set_mini_mode(False)
        self.now_playing.show()
        self.title_bar.show()
        self.setMinimumSize(
            NOW_PLAYING_MIN_WIDTH + TRACK_PANEL_MIN_WIDTH + SPLITTER_HANDLE_WIDTH,
            500,
        )
        self.setMaximumSize(16777215, 16777215)
        restore = QRect(self._compact_restore_geometry)
        if restore.isEmpty():
            restore = QRect(self.geometry())
        x = mini_right_excl - restore.width()
        adjusted_restore = QRect(x, restore.y(), restore.width(), restore.height())
        if self._compact_restore_maximized:
            # normal-геометрия ДО showMaximized: иначе кнопка «восстановить»
            # вернула бы размер окна mini
            self.setGeometry(adjusted_restore)
            self.showMaximized()
        else:
            self.setGeometry(adjusted_restore)
        self.content_splitter.set_target_width(self._compact_splitter_target)
        self._compact_splitter_target = None
        if self._compact_splitter_sizes:
            self.content_splitter.setSizes(self._compact_splitter_sizes)
        self._settle_layouts()
        self.now_playing.thaw_layout()
        self._update_edge_visibility()
        self._update_edge_geometries()
        install_native_frame(self)
        set_window_always_on_top(self, self._pinned)
        self.title_bar.set_pinned(self._pinned)
        self.mini_area.set_pinned(self._mini_pinned)
        self.activateWindow()

    def _enter_pip_from_mini(self) -> None:
        """Переход Mini → PiP: ширина/позиция от окна mini, высота — 16:9.

        Базовое состояние обычного окна НЕ перезаписывается: оно уже сохранено при
        входе в первый компактный режим. Собственный размер mini запоминается
        (`_mini_own_size`) перед сменой режима. При наличии `_pip_own_size` PiP
        получает его ширину (16:9); иначе ширина заимствуется у mini.
        """
        if not self._mini_active:
            return
        if self._active_track_id is None:
            return
        self._hide_area_flash()
        self._mini_own_size = QSize(self.width(), self.height())
        mini_x = self.x()
        mini_y = self.y()
        mini_width = self.width()
        self._mini_active = False
        self.mini_area.hide()
        # цель ширины панели, снятая при входе в mini, возвращается: PiP её не
        # трогает, и после «Back» из PiP сплиттер снова держит ширину пользователя
        self.content_splitter.set_target_width(self._compact_splitter_target)
        self._compact_splitter_target = None
        # Панель обязана выйти из mini-раскладки ДО скрытия: иначе на выходе из PiP
        # она останется с скрытыми controls/footer/list.
        self.track_panel.set_mini_mode(False)
        self.track_panel.hide()
        self.now_playing.show()
        self.now_playing.set_pip_mode(True, 0)
        self._pip_active = True
        self._hotkeys.set_mode("pip")
        self._pip_resize_guard = True
        if self._valid_mode_size(self._pip_own_size):
            rect, max_size = self._pip_entry_geometry(
                mini_x, mini_y, self._pip_own_size.width(), True
            )
        else:
            rect, max_size = self._pip_entry_geometry(mini_x, mini_y, mini_width)
        self._pip_max_size = max_size
        self.setMinimumSize(PIP_MIN_WIDTH, PIP_MIN_HEIGHT)
        self.setMaximumSize(self._pip_max_size)
        self.setGeometry(rect)
        self._settle_layouts()
        self.now_playing.thaw_layout()
        self._pip_resize_guard = False
        self._pip_last_size = self.size()
        self._pip_restore_pending = False
        self._update_edge_visibility()
        for edge in self._edge_widgets:
            edge.raise_()
        self._fill_pip_overlay()
        self._place_pip_overlay()
        self.pip_overlay.show_overlay()
        self._pip_topmost_suspended = False
        set_window_always_on_top(self, True)
        self._pip_poll_timer.start()
        self._update_pin_visibility()
        self.activateWindow()

    def _fill_mini_area(self) -> None:
        """Заполняет mini текущими данными плеера и активного трека.

        Длительность — из плеера, а до первого durationChanged — из кэша
        `TrackRecord.duration_ms`; позиция клампится в 0..duration. Громкость/mute/
        loop/pin и доступность транспорта берутся из единственных источников
        состояния (PlayerController, `_loop_enabled`, `_mini_pinned` — Pin именно
        Миниплеера, шаг 85, `_active_track_id`).
        """
        track = (
            self.library.get(self._active_track_id)
            if self._active_track_id is not None
            else None
        )
        if track is None:
            duration_ms = 0
        else:
            duration_ms = self.player.duration_ms or track.duration_ms
        position_ms = max(0, self.player.position_ms)
        if duration_ms > 0:
            position_ms = min(position_ms, duration_ms)
        fraction = position_ms / duration_ms if duration_ms > 0 else 0.0
        self.mini_area.set_duration_ms(duration_ms)
        self.mini_area.set_position_ms(position_ms)
        self.mini_area.set_progress(fraction)
        self.mini_area.set_volume(self.player.volume)
        self.mini_area.set_muted(self.player.is_muted)
        self.mini_area.set_loop_enabled(self._loop_enabled)
        self.mini_area.set_loop_shuffle_enabled(self._loop_shuffle_enabled)
        self.mini_area.set_pinned(self._mini_pinned)
        self.mini_area.set_track_available(self._active_track_id is not None)
        self.mini_area.set_queue_position(
            self._resolve_queue_index(), len(self.library.queue())
        )
        self.mini_area.set_playback_state(self._last_playback_state)

    def _on_player_state_changed(self, state: str) -> None:
        """Состояние плеера изменилось: запомнить и обновить текст Play/Pause в mini."""
        if state not in ("playing", "paused", "stopped"):
            state = "stopped"
        if state == "playing" and self._last_playback_state != "playing":
            # старт/возобновление воспроизведения: отсчёт порога watchdog с нуля,
            # чтобы не было мгновенного ложного срабатывания после паузы/простоя
            self._last_ui_paint_monotonic = time.monotonic()
        self._last_playback_state = state
        self.mini_area.set_playback_state(state)

    # --- PiP: компактное окно 16:9 поверх остальных (шаг 77) ---

    def _enter_pip(self) -> None:
        """Вход в PiP: оконная геометрия запоминается, UI уезжает в полосы.

        Условия — не fullscreen, не PiP, не mini и есть активный трек. Окно становится
        16:9 (от 270×152), поверх остальных, шапка/панель треков скрываются, а
        инфо/прогресс/кнопки рисуют две top-level полосы `PipOverlay`. Видео-хост
        НЕ переносится и не скрывается (wid один раз), поэтому кадр не мигает.
        Позиция входа — restore.x/y без клампа к одному монитору (шаг 150).
        """
        if self._pip_active or self._fullscreen_active or self._mini_active:
            return
        if self._active_track_id is None:
            return
        self._hide_area_flash()
        if self._fs_restore_pending:
            # предыдущий выход из fullscreen ещё не завершён — дожать, иначе
            # сохранённая оконная геометрия и размеры сплиттера будут неверны
            self._finish_exit_fullscreen(force=True)
        # --- запомнить состояние ОКНА до PiP (единое базовое состояние) ---
        self._save_compact_restore_state()
        # --- заморозка раскладки: видео-хост получит ровно один ресайз ---
        self.now_playing.freeze_layout()
        self._pip_active = True
        self._hotkeys.set_mode("pip")
        self._pip_resize_guard = True
        self._hotkeys.stop_repeat()
        # попап превью кадра не должен остаться висеть над PiP-видео: дорожка,
        # которая его вызывает, в PiP скрыта
        self.frame_preview.hide()
        self.title_bar.cancel_player_name_edit()
        self.now_playing.cancel_inline_edit()
        self.title_bar.hide()
        self.mini_area.hide()
        self.track_panel.hide()
        self.now_playing.set_pip_mode(True, 0)
        if self._compact_restore_maximized:
            self.showNormal()
        # --- прямоугольник входа: 16:9; свой размер PiP или от ширины панели треков ---
        restore = self._compact_restore_geometry
        screen = QGuiApplication.screenAt(restore.topLeft())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
        elif not restore.isEmpty():
            available = restore
        else:
            available = QRect(0, 0, 1920, 1040)
        max_width = min(
            available.width(),
            round(available.height() * PIP_ASPECT_NUM / PIP_ASPECT_DEN),
        )
        max_width = max(PIP_MIN_WIDTH, max_width)
        if self._valid_mode_size(self._pip_own_size):
            width = max(PIP_MIN_WIDTH, self._pip_own_size.width())
            height = max(
                PIP_MIN_HEIGHT, round(width * PIP_ASPECT_DEN / PIP_ASPECT_NUM)
            )
            # собственный размер PiP не поджимается меньшим экранным лимитом
            max_width = max(max_width, width)
        else:
            width = max(
                PIP_MIN_WIDTH,
                self.track_panel.width() or TRACK_PANEL_DEFAULT_WIDTH,
            )
            width = min(width, max_width)
            height = max(
                PIP_MIN_HEIGHT, round(width * PIP_ASPECT_DEN / PIP_ASPECT_NUM)
            )
        x = restore.x()
        y = restore.y()
        max_width = max(max_width, width)
        max_height = max(
            round(max_width * PIP_ASPECT_DEN / PIP_ASPECT_NUM), height
        )
        self._pip_max_size = QSize(max_width, max_height)
        self.setMinimumSize(PIP_MIN_WIDTH, PIP_MIN_HEIGHT)
        self.setMaximumSize(self._pip_max_size)
        self.setGeometry(QRect(x, y, width, height))
        self._settle_layouts()
        self.now_playing.thaw_layout()
        self._pip_resize_guard = False
        self._pip_last_size = self.size()
        self._pip_restore_pending = False
        self._update_edge_visibility()
        for edge in self._edge_widgets:
            edge.raise_()
        # --- данные и показ полос ---
        self._fill_pip_overlay()
        self._place_pip_overlay()
        self.pip_overlay.show_overlay()
        self._pip_topmost_suspended = False
        set_window_always_on_top(self, True)
        self._pip_poll_timer.start()
        self._update_pin_visibility()
        self.activateWindow()

    def _fill_pip_overlay(self) -> None:
        """Заполняет полосы данными активного трека и текущим состоянием плеера."""
        track = (
            self.library.get(self._active_track_id)
            if self._active_track_id is not None
            else None
        )
        if track is None:
            self.pip_overlay.clear_track_info()
            duration_ms = 0
        else:
            self.pip_overlay.set_track_info(
                track.display_title,
                track.description,
                self._tags_for_track(track),
            )
            duration_ms = self.player.duration_ms or track.duration_ms
        position_ms = max(0, self.player.position_ms)
        if duration_ms > 0:
            position_ms = min(position_ms, duration_ms)
        fraction = position_ms / duration_ms if duration_ms > 0 else 0.0
        self.pip_overlay.set_duration_ms(duration_ms)
        self.pip_overlay.set_position_ms(position_ms)
        self.pip_overlay.set_progress(fraction)
        self.pip_overlay.set_queue_position(
            self._resolve_queue_index(),
            len(self.library.queue()),
            self._active_track_id is not None,
        )
        self.pip_overlay.set_volume(self.player.volume)
        self.pip_overlay.set_muted(self.player.is_muted)
        self.pip_overlay.set_loop_enabled(self._loop_enabled)

    def _exit_pip(self) -> None:
        """Выход из PiP: вернуть минимальный/максимальный размер и оконную геометрию.

        Для normal-окна выход завершается сразу; для maximized — ждём настоящий
        maximized-размер (resizeEvent → `_finish_exit_pip`) и страхуемся таймером.
        normal-геометрия восстанавливается без клампа позиции (может пересекать
        несколько мониторов, шаг 150).
        `_pip_active` снимается ДО восстановления: иначе resizeEvent снова включил
        бы 16:9-коррекцию.
        """
        if not self._pip_active:
            return
        self._hide_area_flash()
        self._pip_own_size = QSize(self.width(), self.height())
        self._pip_poll_timer.stop()
        self.pip_overlay.hide_overlay()
        self.frame_preview.hide()
        self.now_playing.freeze_layout()
        self._pip_active = False
        self._hotkeys.set_mode("normal")
        # topmost мог быть снят на время оверлея «Ножниц»: флаг снимаем, а сам
        # topmost восстанавливает _finish_exit_pip по _pinned (шаг 80)
        self._pip_topmost_suspended = False
        self._pip_resize_guard = True
        self.setMinimumSize(
            NOW_PLAYING_MIN_WIDTH + TRACK_PANEL_MIN_WIDTH + SPLITTER_HANDLE_WIDTH,
            500,
        )
        self.setMaximumSize(16777215, 16777215)
        if self._compact_restore_maximized:
            # normal-геометрия выставляется ДО showMaximized: иначе кнопка
            # «восстановить» вернула бы размер PiP-окна
            self.setGeometry(self._compact_restore_geometry)
            self.showMaximized()
        else:
            self.setGeometry(self._compact_restore_geometry)
        self._pip_restore_pending = True
        self._finish_exit_pip()
        if self._pip_restore_pending:
            self._pip_exit_fallback_timer.start()

    def _finish_exit_pip(self, force: bool = False) -> None:
        """Завершает выход из PiP, когда окно уже имеет сохранённый размер.

        Возвращает шапку/панель треков, снимает PiP-режим с `NowPlayingArea`,
        восстанавливает ширины сплиттера и размораживает раскладку одним проходом.
        force=True — страховка по таймеру, если нужный размер так и не пришёл.
        """
        if not self._pip_restore_pending:
            return
        self._hide_area_flash()
        if not force:
            if self._compact_restore_maximized:
                if not self.isMaximized():
                    return
            elif self.size() != self._compact_restore_geometry.size():
                return
        # ДО работы: защита от реэнтранси (show()/setSizes() дёргают resizeEvent)
        self._pip_restore_pending = False
        self._hotkeys.set_mode("normal")
        self._pip_exit_fallback_timer.stop()
        self._pip_resize_guard = False
        self._pip_last_size = QSize()
        self.title_bar.show()
        self.track_panel.show()
        self._update_pin_visibility()
        self.now_playing.set_pip_mode(False, 0)
        self._settle_layouts()
        if self._compact_splitter_sizes:
            self.content_splitter.setSizes(self._compact_splitter_sizes)
            self._settle_layouts()
        # единственный ресайз видео-хоста: окно уже конечного размера
        self.now_playing.thaw_layout()
        self._update_edge_visibility()
        self._update_edge_geometries()
        # страховка после смены режима окна (как в _finish_exit_fullscreen)
        install_native_frame(self)
        # прежний Pin восстанавливается, сам _pinned не меняется
        set_window_always_on_top(self, self._pinned)
        # кнопка «Pin» миниплеера отражает Pin mini (при включённой настройке он
        # совпадает с _pinned, при выключенной — нет, шаг 85)
        self.mini_area.set_pinned(self._mini_pinned)

    def _on_pip_exit_fallback(self) -> None:
        """Таймер-страховка: дожать выход, даже если размер так и не совпал."""
        self._finish_exit_pip(force=True)

    def _adjust_pip_aspect(self) -> None:
        """Держит 16:9 при ручном ресайзе PiP-окна.

        Направление — по большему смещению: тянем за бок — правим высоту, тянем за
        верх/низ — правим ширину. Программный resize идёт под `_pip_resize_guard`,
        иначе коррекция вызвала бы себя заново и окно «дрожало» бы.
        """
        if not self._pip_active or self._pip_restore_pending:
            return
        if self._pip_resize_guard:
            return
        if self._pip_last_size.isEmpty():
            self._pip_last_size = self.size()
            return
        delta_w = self.width() - self._pip_last_size.width()
        delta_h = self.height() - self._pip_last_size.height()
        if abs(delta_w) >= abs(delta_h):
            target_h = max(
                PIP_MIN_HEIGHT,
                round(self.width() * PIP_ASPECT_DEN / PIP_ASPECT_NUM),
            )
            if target_h != self.height():
                self._pip_resize_guard = True
                try:
                    self.resize(self.width(), target_h)
                finally:
                    self._pip_resize_guard = False
        else:
            target_w = max(
                PIP_MIN_WIDTH,
                round(self.height() * PIP_ASPECT_NUM / PIP_ASPECT_DEN),
            )
            if target_w != self.width():
                self._pip_resize_guard = True
                try:
                    self.resize(target_w, self.height())
                finally:
                    self._pip_resize_guard = False
        self._pip_last_size = self.size()

    def _place_pip_overlay(self) -> None:
        """Отдаёт PiP-полосам прямоугольник окна в глобальных координатах."""
        if not self._pip_active:
            return
        origin = self.mapToGlobal(QPoint(0, 0))
        self.pip_overlay.place(origin.x(), origin.y(), self.width(), self.height())

    def _poll_pip_cursor(self) -> None:
        """100 мс: полосы видны, пока курсор внутри окна, иначе скрыты.

        Автоскрытия по бездействию НЕТ: пока курсор в окне, интерфейс видим. Скрытое
        или свёрнутое окно полос не показывает (они top-level и иначе висели бы над
        чужими окнами).

        Оверлей скриншота Windows (шаг 80). Полосы поднимаются на каждом place()
        (`FullscreenOverlayBar.place` → `raise_()`), они top-level и принадлежат
        topmost-окну, поэтому при оверлее скриншота (Win+Shift+S или Lightshot по
        PrtSc) лезли выше него. Пока оверлей активен — уступаем: один раз прячем
        полосы и снимаем topmost (`SetWindowPos` только на СМЕНЕ состояния, не
        каждые 100 мс). Как только оверлей исчез — возвращаем topmost один раз и
        работаем как обычно. `_pinned` при этом не трогаем: воспроизведение не
        прерывается.
        """
        if not self._pip_active:
            return
        if self.isMinimized() or not self.isVisible():
            self.pip_overlay.hide_overlay()
            return
        if is_screen_selection_overlay_active():
            if not self._pip_topmost_suspended:
                self._pip_topmost_suspended = True
                self.pip_overlay.hide_overlay()
                set_window_always_on_top(self, False)
            return  # пока оверлей на экране, полосы не показываем и не поднимаем
        if self._pip_topmost_suspended:
            self._pip_topmost_suspended = False
            set_window_always_on_top(self, True)
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            # Идёт перетаскивание окна/ресайз (или нажата кнопка): не дёргаем
            # видимость полос посреди жеста — иначе интерфейс мигает.
            return
        if self.frameGeometry().contains(QCursor.pos()):
            self._place_pip_overlay()
            # Полосы уже видны — не дёргаем show()/raise_() каждые 100 мс: это
            # лишние перерисовки top-level окон и лишнее мерцание при ресайзе.
            if not self.pip_overlay.is_visible:
                self.pip_overlay.show_overlay()
        else:
            self.pip_overlay.hide_overlay()

    def _refresh_now_playing(self) -> None:
        """Перечитывает метаданные активного трека в инфо-блок now playing."""
        if self._active_track_id is None:
            return
        track = self.library.get(self._active_track_id)
        if track is None:
            return
        tags = self._tags_for_track(track)
        self.now_playing.set_track_info(track.display_title, track.description, tags)
        # PiP-полоса показывает те же данные; set_track_info сам переставит её,
        # если из-за описания/тегов изменилась высота
        self.pip_overlay.set_track_info(track.display_title, track.description, tags)
        self.now_playing.set_track_actions_state(
            track.section == "archive", track.hidden
        )

    def _remove_queue_indices_and_advance(self, indices: list[int]) -> None:
        """Удаляет строки Queue с индексами indices одним save() и ведёт воспроизведение.

        Семантика одиночного «Убрать из Очереди», расширенная на набор: если играющая запись
        попала в набор — включается первая выжившая ПОСЛЕ неё (её новый индекс = старый минус
        число удалённых выше), если такой нет — стоп и прогресс 0:00; если при этом Очередь
        стала пустой — полный сброс трека, как кнопка «Стоп» (`player.reset()`). Если играющая
        не удалена, воспроизведение не прерывается, а _queue_index сдвигается на число
        удалённых выше.
        Индексы вне 0..len(queue)-1 отбрасываются; пустой набор — return. Общий helper для
        одиночного «Убрать из Очереди», футера Queue и Queue-контекста (hide/archive активной).
        """
        if not isinstance(indices, list) or not indices:
            return
        queue_before = self.library.queue()
        if not queue_before:
            return
        valid = sorted({
            index for index in indices
            if isinstance(index, int) and not isinstance(index, bool)
            and 0 <= index < len(queue_before)
        })
        if not valid:
            return
        active = self._resolve_queue_index()  # до удаления
        removed = set(valid)
        try:
            self.library.remove_queue_indices(valid)  # один save
        except ValueError:
            return  # очередь/индексы не изменились: файл не тронут
        if active is not None and active in removed:
            next_old = next(
                (
                    index for index in range(active + 1, len(queue_before))
                    if index not in removed
                ),
                None,
            )
            if next_old is None:
                if not self.library.queue():
                    # Очередь пуста — полный сброс, как кнопка «Стоп»: stop()
                    # сохранил бы _current, и Play перезапустил бы трек.
                    # Всю очистку UI сделает trackChanged(None).
                    self.player.reset()
                else:
                    self.player.stop()
                    self._queue_index = None
                    self._active_track_id = None
                    self.track_panel.track_list.set_active_track(None)
                    self.now_playing.set_progress(0.0)  # инфо now playing не очищаем
            else:
                new_index = next_old - sum(1 for index in removed if index < next_old)
                self._play_queue_index(new_index)  # сам выставит _queue_index
        elif active is not None:
            self._queue_index = active - sum(1 for index in removed if index < active)
        # active is None → _queue_index не трогаем (паритет с одиночным helper'ом)
        # Второй сценарий: играющую запись убрали раньше (stop() сохранил _current),
        # теперь очередь опустела — полный сброс «висящего» трека.
        self._reset_active_if_queue_empty()
        if self.track_panel.track_list.shows_queue():
            self.track_panel.track_list.populate(preserve_scroll=True)
        # очередь стала короче (в т.ч. после stop() с _active_track_id = None) — метка «x/y»
        self._refresh_queue_position()

    def _remove_queue_index_and_advance(self, index: int) -> None:
        """Удаляет очередь[index]; если это играющая запись — играет следующая
        (сдвинулась на позицию index), иначе стоп. Перерисовывает Queue, если открыта.
        Общий helper для «Убрать из Очереди» и Queue-контекста (hide/archive активной);
        одиночное удаление — тот же batch-helper с одним индексом."""
        self._remove_queue_indices_and_advance([index])

    def _on_queue_remove_requested(self, index: int) -> None:
        """«Убрать из Очереди»: тонкая обёртка над helper'ом (поведение не меняется)."""
        self._remove_queue_index_and_advance(index)

    def _on_queue_remove_many_requested(self, indices: list) -> None:
        """Пакетное «Убрать из Очереди» из футера: тонкая обёртка над batch-helper'ом."""
        self._remove_queue_indices_and_advance(indices)

    # --- ПКМ-действия очереди: вставка/перенос сразу после активной записи ---

    def _after_queue_anchor_operation(
        self, changed: bool, new_anchor_index: int | None
    ) -> None:
        """Общий хвост ПКМ-операций очереди: _queue_index, перерисовка Queue, метка «x/y».

        Воспроизведение НЕ прерывается: player, _active_track_id и now playing не
        трогаются — меняется только порядок ссылок, а _queue_index переносится на ту же
        играющую запись (её новую позицию вернул Library). changed=False — очередь не
        менялась (save() не было), перерисовки и пересчёта метки нет.
        """
        if not changed:
            return
        if new_anchor_index is not None:
            self._queue_index = new_anchor_index
        if self.track_panel.track_list.shows_queue():
            self.track_panel.track_list.populate(preserve_scroll=True)
        self._refresh_queue_position()

    def _on_queue_next_requested(self, track_id: str) -> None:
        """ПКМ по «Добавить в Очередь»: трек встаёт сразу после активной записи.

        Клик по уже активному треку — no-op (он и так на месте). Якорь —
        _resolve_queue_index(): именно играющее вхождение, а не первое по id. Нет
        активной записи — вставка в начало (позиция 0). Все вхождения id убираются,
        id встаёт один раз.
        """
        if not isinstance(track_id, str) or self.library.get(track_id) is None:
            return
        if self._active_track_id is not None and track_id == self._active_track_id:
            return
        anchor = self._resolve_queue_index()
        try:
            changed, new_anchor = self.library.insert_after_queue_index([track_id], anchor)
        except (KeyError, ValueError):
            return
        self._after_queue_anchor_operation(changed, new_anchor)
        if changed:
            self._on_queue_track_added()

    def _on_queue_add_next_many_requested(self, ids: list) -> None:
        """ПКМ по «В Очередь» из футера: выбранные треки — сразу после активного.

        Не-строки и несуществующие id отбрасываются, дубликаты схлопываются с
        сохранением порядка; активный трек исключается из блока (он и есть якорь).
        После исключения блок пуст — ничего не делаем. Один save() на изменение.
        """
        if not isinstance(ids, list):
            return
        filtered: list[str] = []
        for track_id in ids:
            if not isinstance(track_id, str) or self.library.get(track_id) is None:
                continue
            if self._active_track_id is not None and track_id == self._active_track_id:
                continue  # активная запись остаётся на месте
            if track_id not in filtered:
                filtered.append(track_id)
        if not filtered:
            return
        anchor = self._resolve_queue_index()
        try:
            changed, new_anchor = self.library.insert_after_queue_index(filtered, anchor)
        except (KeyError, ValueError):
            return
        self._after_queue_anchor_operation(changed, new_anchor)
        if changed:
            self._on_queue_track_added()

    def _on_queue_move_next_requested(self, index: int) -> None:
        """ПКМ по «Убрать из Очереди»: эта строка Queue встаёт сразу после активной.

        В Queue один id может стоять в нескольких строках, поэтому работаем индексом
        строки. Индекс активной записи — no-op (она уже на месте); индекс вне
        диапазона отбрасывается.
        """
        if isinstance(index, bool) or not isinstance(index, int):
            return
        if not 0 <= index < len(self.library.queue()):
            return
        anchor = self._resolve_queue_index()
        if anchor is not None and index == anchor:
            return
        try:
            changed, new_anchor = self.library.move_queue_indices_after([index], anchor)
        except ValueError:
            return
        self._after_queue_anchor_operation(changed, new_anchor)

    def _on_queue_move_next_many_requested(self, indices: list) -> None:
        """ПКМ по первой batch-кнопке в Queue: выделенные строки — после активной.

        Корректные целые индексы в диапазоне, без дублей; индекс активной строки
        исключается (она остаётся на месте), после исключения список пуст — выходим.
        Относительный порядок перемещаемых строк сохраняется, число вхождений id не
        меняется: двигаются позиции, а не id.
        """
        if not isinstance(indices, list):
            return
        count = len(self.library.queue())
        valid: set[int] = set()
        for index in indices:
            if isinstance(index, bool) or not isinstance(index, int):
                continue
            if 0 <= index < count:
                valid.add(index)
        anchor = self._resolve_queue_index()
        if anchor is not None and anchor in valid:
            valid.discard(anchor)  # активная строка остаётся на месте
        if not valid:
            return
        try:
            changed, new_anchor = self.library.move_queue_indices_after(
                sorted(valid), anchor
            )
        except ValueError:
            return
        self._after_queue_anchor_operation(changed, new_anchor)

    def _on_queue_hide_requested(self, track_id: str, index: int) -> None:
        """«Скрыть»/«Из Скрытых» из контекстного меню Queue.

        «Скрыть» (track.hidden == False): выставляем hidden=True и УБИРАЕМ эту запись
        из очереди — трек уходит из Queue, как и из видимого состава других вкладок.
        Если запись играет — включается следующая (helper).
        «Из Скрытых» (track.hidden == True): снимаем флаг, очередь НЕ трогаем —
        это обратное действие, формулировка ТЗ про «убирать из Queue» к нему не относится.
        """
        track = self.library.get(track_id)
        if track is None:
            return
        if track.hidden:
            # «Из Скрытых»: только снимаем флаг
            try:
                self.library.set_hidden(track_id, False)
            except (KeyError, ValueError):
                return
            if self.track_panel.track_list.shows_queue():
                self.track_panel.track_list.populate(preserve_scroll=True)
            if track_id == self._active_track_id:
                self._refresh_now_playing()
            return
        # «Скрыть»: флаг + удаление ЭТОЙ записи из очереди (не только активной)
        try:
            self.library.set_hidden(track_id, True)
        except (KeyError, ValueError):
            return
        self._remove_queue_index_and_advance(index)
        if track_id == self._active_track_id:
            # дубликат id: могли удалить не играющую запись, а флаг у играющего тот же
            self._refresh_now_playing()

    def _on_queue_archive_requested(self, track_id: str, index: int) -> None:
        """«В Архив» из контекстного меню Queue: архивирует трек (если он ещё в 'all')
        и УБИРАЕТ эту запись из очереди. Если запись играет — включается следующая (helper).
        Трек уже в Архиве — archive_track бросает ValueError, но запись всё равно
        убираем из очереди: пользователь нажал «В Архив» — трек не должен там оставаться.
        """
        track = self.library.get(track_id)
        if track is None:
            return
        if track.section == "all":
            try:
                self.library.archive_track(track_id)
            except (KeyError, ValueError):
                return
        self._remove_queue_index_and_advance(index)
        if track_id == self._active_track_id:
            self._refresh_now_playing()


    def _on_stop_requested(self) -> None:
        """Кнопка «Стоп»: полная потеря текущего трека (`PlayerController.reset`).

        Всю очистку UI (инфо-блок, активная строка, метка «x/y») выполняет обработчик
        `trackChanged(None)` — второй путь очистки не создаётся. Очередь, выделение
        и прокрутка списка не трогаются.
        """
        self.player.reset()

    def _sync_preview_source(self, track: TrackRecord | None) -> None:
        """Путь текущего трека для превью кадра; None — превью выключено (стоп/нет трека)."""
        if track is None:
            self.frame_preview.set_source(None)
            return
        try:
            path = str(self.library.absolute_path(track.id))
        except (KeyError, OSError):
            path = None
        self.frame_preview.set_source(path)

    def _on_player_track_changed(self, track: TrackRecord | None) -> None:
        """Плеер загрузил трек: инфо-блок now playing + строка текущего трека в списке."""
        # Смена трека обрывает inline-правку: сохранять текст, набранный для предыдущего
        # трека, в новый трек нельзя (инфо-блок сейчас перезапишется)
        self.now_playing.cancel_inline_edit()
        # Автопереход мог случиться с зажатой стрелкой: повтор не должен мотать уже
        # следующий трек.
        self._hotkeys.stop_repeat()
        # источник превью меняется на КАЖДЫЙ trackChanged, включая ветку None
        self._sync_preview_source(track)
        # PiP-кнопка доступна ровно при активном треке (шаг 77)
        self.title_bar.set_pip_available(track is not None)
        # миниплеер: без трека транспорт и PiP-кнопка погашены (вход/выход — всегда)
        self.mini_area.set_track_available(track is not None)
        if track is None:
            # «Стоп» с полной потерей трека: очередь НЕ очищается, populate/выделение/
            # прокрутка не трогаются — гасим только активную строку и now playing
            self._active_track_id = None
            self._queue_index = None
            self.track_panel.track_list.set_active_track(None)
            self.now_playing.clear_track()
            self.pip_overlay.clear_track_info()
            self._refresh_queue_position()
            return
        self._active_track_id = track.id
        self.track_panel.track_list.set_active_track(track.id)
        # активный трек сменился (в т.ч. автопереходом) — метка «x/y» считается здесь,
        # ДО раннего выхода по row_index: трек может быть вне окна материализации
        self._refresh_queue_position()
        # Успешный запуск: play_track уже сходил в resolve_track_file, поэтому обводка
        # «потерянного» снимается/ставится по фактическому пути. ВАЖНО: до раннего
        # выхода по row_index — иначе трек вне окна материализации не обновился бы.
        self.track_panel.track_list.update_missing(track.id)
        title = track.display_title
        description = track.description
        self.now_playing.set_track_info(title, description, self._tags_for_track(track))
        self.pip_overlay.set_track_info(
            title, description, self._tags_for_track(track)
        )
        self.pip_overlay.set_duration_ms(track.duration_ms)
        self.pip_overlay.set_progress(0.0)
        self.pip_overlay.set_position_ms(0)
        self.now_playing.set_track_actions_state(
            track.section == "archive", track.hidden
        )
        # длительность из кэша — подсказка на дорожке работает сразу, до прихода
        # длительности от mpv; прогресс нового трека стартует с нуля
        self.now_playing.set_duration_ms(track.duration_ms)
        self.now_playing.set_progress(0.0)
        self.now_playing.set_position_ms(0)  # индикатор времени нового трека — с 0:00
        row_index = self.track_panel.track_list.row_for_track(track.id)
        if row_index is None:
            return
        row = self.track_panel.track_list.itemWidget(self.track_panel.track_list.item(row_index))
        if row is not None:
            # только описание: известная длительность (из кэша/зонда) не затирается нулём
            # из player.duration_ms в момент загрузки источника
            row.set_description(description)

    def _on_player_duration_changed(self, duration_ms: int) -> None:
        """Длительность текущего трека стала известна: кэшируем её, обновляем строки списка
        и подсказку на дорожке прогресса."""
        if duration_ms > 0:
            self.now_playing.set_duration_ms(duration_ms)
        if self._active_track_id is not None and duration_ms > 0:
            self._on_duration_ready(self._active_track_id, duration_ms)

    def _request_missing_durations(self) -> None:
        """Ставит в фоновый зонд все треки библиотеки (все секции, включая Архив),
        у которых длительность ещё неизвестна."""
        for track in self.library.tracks():
            if track.duration_ms <= 0:
                self.duration_probe.request(track.id)

    def _on_duration_ready(self, track_id: str, duration_ms: int) -> None:
        """Длительность трека получена (зонд или воспроизведение): пишем в кэш и в строки."""
        if duration_ms <= 0 or self.library.get(track_id) is None:
            return
        self.library.set_duration(track_id, duration_ms)
        self.track_panel.track_list.update_duration(track_id, duration_ms)

    def _tags_for_track(self, track: TrackRecord) -> list[TagRecord]:
        """Теги трека в порядке track.tags как структурированные TagRecord (для чипов now playing)."""
        records = {tag.name: tag for tag in self.tags_store.tags()}
        return [records[name] for name in track.tags if name in records]
