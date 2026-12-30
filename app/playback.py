"""Движок воспроизведения на libmpv (python-mpv): видео встраивается в нативный QWidget-хост.

Контроллер ничего не знает о вёрстке: GUI отдаёт ему виджет-хост при создании (по его HWND
mpv один раз встраивает своё окно), а состояние, прогресс и конец трека приходят сигналами.
Публичный контракт (методы, свойства, сигналы) сохранён с прежней версии движка на
QtMultimedia; добавлен только shutdown(), которым MainWindow завершает ядро при выходе.

Ввода (клики/Esc) здесь нет намеренно: при встраивании по wid mpv отключает своё дочернее
окно (EnableWindow(..., 0) в video/out/w32_common.c), поэтому физическую мышь получает
Qt-хост — обработка в NowPlayingArea. Полноэкранный режим переносит ТОТ ЖЕ хост в другое
окно (setParent сохраняет HWND), поэтому wid в рантайме не меняется и mpv не пересоздаёт VO.

libmpv-2.dll (x86_64) лежит рядом с программой — портативность. python-mpv ищет DLL через
ctypes.util.find_library, который на Windows читает PATH, поэтому BASE_DIR добавляется в PATH
ДО import mpv (абсолютным путём), а os.add_dll_directory держит хендл, чтобы находились
зависимые DLL из той же папки.
"""

import logging
import os

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from app.paths import BASE_DIR
from app.storage import Library, TrackRecord

log = logging.getLogger(__name__)

# --- Константы ---------------------------------------------------------------
POLL_INTERVAL_MS = 50            # период опроса свойств mpv
PATH_GATE_TIMEOUT_MS = 3000      # сколько ждём совпадения mpv.path, прежде чем снять проверку
PATH_GATE_MAX_MISSES = PATH_GATE_TIMEOUT_MS // POLL_INTERVAL_MS
MPV_HWDEC = "auto-safe"          # hw для H.264/HEVC, автоматический откат на софт для AV1
MPV_VOLUME_MAX = 200             # реальные 100–200% усиления (volume-max)

# --- Поиск libmpv-2.dll: BASE_DIR в PATH обязан попасть ДО import mpv ---------
# ctypes.util.find_library на Windows читает PATH и возвращает ПОЛНЫЙ путь, поэтому CDLL
# внутри python-mpv загрузит именно проектную копию DLL (портативность).
os.environ["PATH"] = str(BASE_DIR) + os.pathsep + os.environ.get("PATH", "")

# Хендл add_dll_directory обязан жить в модуле: если его закрыть, поиск зависимых DLL ломается
_DLL_DIRECTORY_HANDLE = None
if os.name == "nt":
    try:
        _DLL_DIRECTORY_HANDLE = os.add_dll_directory(str(BASE_DIR))
    except OSError as exc:
        log.warning(
            "Не удалось добавить папку проекта в поиск DLL (%s): %s", BASE_DIR, exc
        )

if not (BASE_DIR / "libmpv-2.dll").is_file():
    # Не падаем: вдруг найдётся системная копия. Инструкция — в сообщении ниже.
    log.warning(
        "Не найдена библиотека libmpv-2.dll в папке проекта: %s. "
        "Положите файл libmpv-2.dll (сборка x86_64) рядом с main.py.",
        BASE_DIR,
    )

try:
    import mpv
except (ImportError, OSError) as exc:
    raise RuntimeError(
        "Не найдена библиотека libmpv-2.dll (нужна сборка x86_64). "
        f"Положите файл libmpv-2.dll в папку проекта: {BASE_DIR}. "
        "Подробности — в логе выше."
    ) from exc


class PlayerController(QObject):
    """Контроллер воспроизведения: один трек за раз, состояние и прогресс — сигналами.

    Обязан храниться атрибутом окна: mpv — не Qt-объект, но поток его событий и таймер
    опроса должны жить столько же, сколько окно. Без ссылки из Python сборщик мусора
    уберёт контроллер вместе с ядром libmpv прямо во время воспроизведения.
    """

    stateChanged = pyqtSignal(str)       # "playing" | "paused" | "stopped"
    trackChanged = pyqtSignal(object)    # TrackRecord | None — трек загружен в плеер
    progressChanged = pyqtSignal(float)  # 0.0..1.0
    positionChanged = pyqtSignal(int)    # текущая позиция трека, мс (0 у начала и без трека)
    durationChanged = pyqtSignal(int)    # длительность текущего трека, мс (0 — неизвестна)
    trackFinished = pyqtSignal()         # mpv дошёл до EOF (автопереход — в MainWindow)
    volumeChanged = pyqtSignal(int)      # установленная громкость, 0..200
    mutedChanged = pyqtSignal(bool)      # mute контроллера (источник истины — контроллер)

    def __init__(self, library: Library, video_output=None, parent=None) -> None:
        super().__init__(parent)
        self._library = library
        self._current: TrackRecord | None = None
        self._current_path_norm: str | None = None
        self._duration_ms: int = 0
        self._last_position_ms: int = 0
        self._volume_percent: int = 100
        self._muted: bool = False
        self._last_audible_volume: int = 100
        self._last_state: str = "stopped"
        self._eof_fired: bool = True
        self._path_gate_misses: int = 0
        self._gate_relaxed: bool = False
        self._shutdown_done: bool = False

        self._mpv = self._create_mpv(video_output)

        # Детерминированный старт: не читаем свойства ядра до готовности, а задаём свои
        self._mpv.volume = 100
        self._mpv.mute = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start()

    # --- Создание ядра mpv ---

    def _create_mpv(self, video_output):
        """Создаёт libmpv с портативными опциями и встраивает видео в video_output (wid).

        wid задаётся здесь ОДИН раз: дальше он не меняется — полноэкранный режим переносит
        сам хост-виджет в другое окно, сохраняя HWND.

        Ошибку создания не глотаем: битый/отсутствующий DLL должен падать сразу и с
        понятным сообщением, а не тихим отсутствием звука.
        """
        options: dict = {
            "vo": "gpu",                       # стабильный VO для встраивания по wid
            "hwdec": MPV_HWDEC,
            "keep_open": True,                 # файл не выгружается в конце: надёжный EOF + кадр
            "volume_max": MPV_VOLUME_MAX,      # реальные 100–200%
            "config": False,                   # портативность: не читать mpv.conf пользователя
            "idle": True,                      # ядро не завершается без файла
            "osc": False,                      # без OSD-контроллера mpv
            "terminal": False,                 # без спама в консоль VS Code
            "input_default_bindings": False,   # иначе q/space/f/ESC управляли бы mpv напрямую
            "cursor_autohide": False,          # курсор не исчезает над видео
            "log_handler": self._on_mpv_log,   # диагностика в logging проекта
            "loglevel": "warn",                # в лог только предупреждения/ошибки
        }
        if video_output is not None:
            # HWND передаём как есть: на 64-битной Windows int(winId()) уже корректен, а
            # обрезка старших битов ничего не даёт и может испортить хендл
            options["wid"] = int(video_output.winId())
        try:
            return mpv.MPV(**options)
        except Exception as exc:
            log.exception("Не удалось создать MPV (libmpv-2.dll)")
            raise RuntimeError(
                "Не удалось инициализировать libmpv. Проверьте, что libmpv-2.dll "
                f"(сборка x86_64) лежит в папке проекта: {BASE_DIR}"
            ) from exc

    def _on_mpv_log(self, level: str, prefix: str, text: str) -> None:
        """log_handler python-mpv (вызывается в потоке событий mpv — без Qt)."""
        text = (text or "").rstrip()
        if not text:
            return
        if level in ("fatal", "error"):
            log.warning("[mpv/%s] %s", prefix, text)
        else:
            log.debug("[mpv/%s] %s", prefix, text)

    # --- Опрос состояния (главный алгоритм) ---

    def _mpv_read(self, name: str, default=None):
        """Безопасное чтение свойства mpv: тик опроса не должен падать никогда."""
        try:
            return getattr(self._mpv, name)
        except Exception:
            log.debug("mpv: не удалось прочитать свойство %s", name, exc_info=True)
            return default

    @staticmethod
    def _norm_path(path) -> str:
        """Путь для сравнения: регистр + разделители.

        os.path.normpath дополнительно приводит прямые слеши к обратным: mpv может
        вернуть путь в другом формате, чем Path, и гейт не должен ложно срабатывать.
        """
        return os.path.normcase(os.path.normpath(str(path)))

    def _path_effective(self, path) -> bool:
        """True, если mpv уже играет именно загруженный нами файл.

        Защита от гонки loadfile: пока mpv отдаёт path предыдущего файла, его
        длительность/позицию принимать нельзя — иначе в library.json закэшируется
        чужая длительность (MainWindow._on_player_duration_changed пишет её в библиотеку).
        """
        if self._gate_relaxed:
            return True
        if not path or self._current_path_norm is None:
            return False
        return self._norm_path(path) == self._current_path_norm

    def _poll(self) -> None:
        """Тик 50 мс: состояние → длительность → позиция → конец трека (строго в этом порядке)."""
        if self._shutdown_done or self._current is None:
            return

        path = self._mpv_read("path")
        effective = self._path_effective(path)
        if effective:
            self._path_gate_misses = 0
        elif self._current_path_norm is not None:
            self._path_gate_misses += 1
            if not self._gate_relaxed and self._path_gate_misses >= PATH_GATE_MAX_MISSES:
                # самовосстановление: формат пути не совпал — не блокируем трек навсегда
                self._gate_relaxed = True
                log.warning(
                    "mpv.path не совпал с путём загруженного трека за %d мс "
                    "(%r против %r) — проверка пути отключена для текущего трека",
                    PATH_GATE_TIMEOUT_MS,
                    path,
                    self._current_path_norm,
                )

        idle = bool(self._mpv_read("idle_active", False))
        paused = bool(self._mpv_read("pause", False))
        eof = effective and bool(self._mpv_read("eof_reached", False))

        state = "stopped" if (idle or eof) else ("paused" if paused else "playing")
        if state != self._last_state:
            self._last_state = state
            self.stateChanged.emit(state)

        if effective:
            duration_s = self._mpv_read("duration", 0.0)
            if duration_s is not None and duration_s > 0:
                duration_ms = round(duration_s * 1000)
                if duration_ms != self._duration_ms:
                    self._duration_ms = duration_ms
                    self.durationChanged.emit(duration_ms)

            position_s = self._mpv_read("time_pos")
            if position_s is not None and position_s >= 0:
                position_ms = round(position_s * 1000)
                if self._duration_ms > 0:
                    position_ms = max(0, min(position_ms, self._duration_ms))
                if position_ms != self._last_position_ms:
                    self._last_position_ms = position_ms
                    self.positionChanged.emit(position_ms)
                    if self._duration_ms > 0:
                        self.progressChanged.emit(position_ms / self._duration_ms)

        # Конец трека — строго последним шагом тика: trackFinished принимает MainWindow,
        # синхронно переключает трек и переводит _eof_fired обратно в True (play_track)
        if effective:
            if eof and not self._eof_fired:
                self._eof_fired = True
                self.trackFinished.emit()
            elif not eof and self._eof_fired:
                self._eof_fired = False  # перевзвод на новом файле

    # --- Публичный API ---

    @property
    def duration_ms(self) -> int:
        """Текущая длительность трека в миллисекундах; 0 — неизвестна."""
        return self._duration_ms

    @property
    def position_ms(self) -> int:
        """Последняя известная позиция трека в миллисекундах; 0 — начало или нет трека."""
        return max(0, self._last_position_ms)

    @property
    def volume(self) -> int:
        """Установленная громкость в процентах (0..200)."""
        return self._volume_percent

    @property
    def has_current_track(self) -> bool:
        """True, если в плеере загружен трек; stop() сохраняет трек, reset() — нет."""
        return self._current is not None

    @property
    def is_muted(self) -> bool:
        """True, если контроллер считает звук выключенным (mute)."""
        return self._muted

    def play_track(self, track_id: str) -> bool:
        """Загружает трек заново и запускает; False — трека нет в библиотеке или файл пропал."""
        track = self._library.get(track_id)
        if track is None:
            log.warning("play_track: трек не найден в библиотеке: %s", track_id)
            return False
        path = self._library.resolve_track_file(track_id)  # ленивая починка пропавшего пути
        if path is None:
            log.error(
                "play_track: файл трека отсутствует: %s",
                self._library.absolute_path(track_id),
            )
            return False
        try:
            # Путь отдаём как есть: mpv сам разбирается с пробелами/кириллицей, QUrl не нужен
            self._mpv.loadfile(str(path), "replace")
        except Exception:
            log.exception("play_track: не удалось загрузить трек: %s", path)
            return False
        # атомарно для GUI-потока: опрос ещё не успеет увидеть новый файл
        self._current = track
        self._duration_ms = 0
        self._last_position_ms = 0
        self._current_path_norm = self._norm_path(path)
        self._path_gate_misses = 0
        self._gate_relaxed = False
        # нового EOF ещё не было: исключает каскадный пропуск очереди на EOF предыдущего файла
        self._eof_fired = True
        try:
            self._mpv.pause = False
        except Exception:
            log.warning("play_track: не удалось снять паузу", exc_info=True)
        self.trackChanged.emit(track)
        return True

    def toggle_play_pause(self) -> None:
        """Пауза/продолжение; после EOF — с начала, после stop() — перезапуск трека."""
        if self._current is None:
            return
        try:
            eof = bool(self._mpv.eof_reached)
            path = self._mpv.path
            if eof and path is not None:
                # keep_open оставил файл загруженным: достаточно перемотать и снять паузу
                self._mpv.seek(0, "absolute", "exact")
                self._mpv.pause = False
            elif path is None:
                # трек выгружен (после stop()): загружаем заново
                self.play_track(self._current.id)
            else:
                self._mpv.pause = not bool(self._mpv.pause)
        except Exception:
            log.warning("toggle_play_pause: ошибка mpv", exc_info=True)

    def seek_to(self, fraction: float) -> bool:
        """Перематывает текущий трек на долю fraction (0.0..1.0).

        False — трек не загружен или длительность неизвестна. Play/pause НЕ меняется:
        seek не запускает и не ставит на паузу. progressChanged эмитится сразу, чтобы
        заливка не ждала следующего тика опроса.
        """
        fraction = max(0.0, min(1.0, float(fraction)))
        if self._current is None:
            return False
        duration_ms = self._duration_ms
        if duration_ms <= 0:
            # страховка: длительность ещё не доехала опросом, но кэш библиотеки её знает
            duration_ms = int(self._current.duration_ms)
            if duration_ms > 0:
                self._duration_ms = duration_ms
                self.durationChanged.emit(duration_ms)
        if duration_ms <= 0:
            return False
        target_ms = round(fraction * duration_ms)
        try:
            self._mpv.seek(target_ms / 1000.0, reference="absolute", precision="exact")
        except Exception:
            log.warning("seek_to: ошибка перемотки", exc_info=True)
            return False
        self._last_position_ms = target_ms  # опрос не будет дублировать в том же тике
        self.progressChanged.emit(fraction)
        self.positionChanged.emit(target_ms)
        return True

    def seek_by_ms(self, delta_ms: int) -> bool:
        """Сдвигает позицию на delta_ms (может быть отрицательным).

        False — трек не загружен или mpv не принял seek. Play/pause НЕ меняется.
        Кламп «не уехать за границы» делает сам mpv (relative от 0 и от конца клампится
        им), поэтому свой кламп по длительности не нужен и duration_ms не запрашивается.
        _last_position_ms не обновляется и сигналы не эмитятся: позицию догонит
        существующий опрос (≤50 мс), иначе был бы рассинхрон с реальным time_pos.
        """
        if self._current is None:
            return False
        if int(delta_ms) == 0:
            return False
        try:
            self._mpv.seek(
                int(delta_ms) / 1000.0, reference="relative", precision="exact"
            )
        except Exception:
            log.warning("seek_by_ms: ошибка перемотки", exc_info=True)
            return False
        return True

    def seek_to_start(self) -> bool:
        """Перематывает текущий трек в самое начало. Длительность НЕ требуется.

        Play/pause не меняется. Позиция и прогресс эмитятся сразу, чтобы индикатор
        времени и заливка не ждали следующего тика опроса.
        """
        if self._current is None:
            return False
        try:
            self._mpv.seek(0.0, reference="absolute", precision="exact")
        except Exception:
            log.warning("seek_to_start: ошибка перемотки", exc_info=True)
            return False
        self._last_position_ms = 0
        self.progressChanged.emit(0.0)
        self.positionChanged.emit(0)
        return True

    def stop(self) -> None:
        """Останавливает воспроизведение; _current не теряется (кнопка Play перезапустит трек)."""
        try:
            self._mpv.stop()
        except Exception:
            log.warning("stop: ошибка mpv", exc_info=True)
        self._current_path_norm = None
        self._eof_fired = True
        self._gate_relaxed = False
        self._last_position_ms = 0
        self.positionChanged.emit(0)
        self.progressChanged.emit(0.0)
        self._last_state = "stopped"
        self.stateChanged.emit("stopped")

    def reset(self) -> None:
        """Стоп с ПОЛНОЙ потерей текущего трека (в отличие от stop(), который _current хранит).

        Чистит состояние контроллера и сообщает об этом сигналами: trackChanged(None),
        durationChanged(0), positionChanged(0), progressChanged(0.0), stateChanged("stopped").
        Идемпотентен: повторный вызов при _current is None не падает, а сигналы допустимы —
        UI уже в стартовом состоянии.
        """
        try:
            self._mpv.stop()
        except Exception:
            log.warning("reset: ошибка mpv", exc_info=True)
        self._current = None
        self._duration_ms = 0
        self._last_position_ms = 0
        self._current_path_norm = None
        self._eof_fired = True   # нового EOF ещё не было: каскадного перехода не будет
        self._gate_relaxed = False
        self.trackChanged.emit(None)
        self.durationChanged.emit(0)
        self.positionChanged.emit(0)
        self.progressChanged.emit(0.0)
        self._last_state = "stopped"
        self.stateChanged.emit("stopped")

    def set_volume(self, percent: int) -> None:
        """Ставит громкость 0..200. volume-max=200 даёт реальное усиление выше 100%.

        Совпадение значения не эмитит volumeChanged, но mpv синхронизируется. Громкость
        > 0 снимает mute — звук возвращается даже от клика на текущем проценте.
        """
        percent = max(0, min(MPV_VOLUME_MAX, int(percent)))
        changed = percent != self._volume_percent
        self._volume_percent = percent
        try:
            self._mpv.volume = percent
        except Exception:
            log.warning("set_volume: ошибка mpv", exc_info=True)
        if percent > 0:
            self._last_audible_volume = percent
            if self._muted:
                self._muted = False
                try:
                    self._mpv.mute = False
                except Exception:
                    log.warning("set_volume: не удалось снять mute", exc_info=True)
                self.mutedChanged.emit(False)
        if changed:
            self.volumeChanged.emit(percent)

    def toggle_mute(self) -> None:
        """Выключает/включает звук. При включении с громкости 0 возвращает последнюю
        слышимую громкость (или 100). Play/pause не меняется."""
        if self._muted:
            self._muted = False
            try:
                self._mpv.mute = False
            except Exception:
                log.warning("toggle_mute: не удалось снять mute", exc_info=True)
            if self._volume_percent == 0:
                self.set_volume(self._last_audible_volume or 100)
            self.mutedChanged.emit(False)
            return
        if self._volume_percent > 0:
            self._last_audible_volume = self._volume_percent
        self._muted = True
        try:
            self._mpv.mute = True
        except Exception:
            log.warning("toggle_mute: не удалось выставить mute", exc_info=True)
        self.mutedChanged.emit(True)

    def shutdown(self) -> None:
        """Останавливает таймер опроса и корректно завершает ядро mpv (из GUI-потока).

        Идемпотентно: флаг ставится первым, поэтому повторный вызов (или исключение в
        terminate) не приведёт к двойному завершению. Без terminate поток событий mpv
        может подвесить выход процесса.
        """
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._poll_timer.stop()
        try:
            self._mpv.terminate()
            log.info("Ядро mpv остановлено")
        except Exception:
            log.exception("shutdown: ошибка terminate()")
