"""Превью кадра при наведении на дорожку прогресса: отдельный инстанс libmpv.

Основной плеер не получает ни одной команды: перематывать играющий трек под курсором
нельзя. Поэтому кадр добывает независимый «воркер» (vo=image, pause=yes, без звука):
менеджер ставит его на нужное время, а сам забирает появившийся кадр из выделенного
каталога в %TEMP% (`vo-image-outdir` + `vo-image-format=png`), после чего показывает
QPixmap поверх дорожки.

Импорт mpv — ТОЛЬКО внутри _ensure_worker: app/main_window.py импортирует
app.frame_preview ДО app.playback (по алфавиту), а bootstrap PATH/os.add_dll_directory
для libmpv-2.dll живёт именно в app.playback. Ленивый импорт гарантирует, что к
моменту создания воркера DLL уже найдена.

Каталог кадров: `%TEMP%/trenfopeus_preview_<pid>`. vo=image сам присваивает файлам имена
`%08d.png` (счётчик кадров), поэтому путь конкретного кадра заранее неизвестен —
менеджер опрашивает каталог и берёт самый свежий НОВЫЙ файл. CWD не используется
никогда, каталог чистится на каждый запрос, при смене трека, по простою и в shutdown.

Скорость: дебаунса нет — запрос уходит сразу, а лишние движения схлопываются одним
_inflight (в работе всегда последняя позиция курсора). Воркер прогревается заранее
при смене трека, а seek — ТОЧНЫЙ (absolute/exact): кадр соответствует позиции, а не
ключевому кадру; keyframes давал «области» с одним кадром на весь GOP.
"""

import logging
import os
import tempfile
import time
from collections import OrderedDict
from pathlib import Path

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QPixmap
from PyQt6.QtWidgets import QLabel, QWidget

log = logging.getLogger(__name__)

# --- Константы ---------------------------------------------------------------

# Размер попапа и кадра: 240×135 — 16:9, влезает над дорожкой и не закрывает список.
PREVIEW_WIDTH = 240
PREVIEW_HEIGHT = 135
# Низ попапа на 30 px выше курсора: кадр не перекрывает саму дорожку/подсказку времени.
PREVIEW_OFFSET_ABOVE_CURSOR = 30
# Минимальное расстояние до краёв рабочей области монитора при клампе.
PREVIEW_SCREEN_MARGIN = 10
# Период опроса появления файла кадра: воркер пишет PNG асинхронно. 5 мс + точный
# таймер — минимальная задержка между записью кадра и его показом.
PREVIEW_POLL_MS = 5
# Сколько ждём кадр, прежде чем запомнить позицию как «кадра нет».
PREVIEW_TIMEOUT_MS = 2000
# LRU готовых кадров и LRU позиций без кадра (не перезапрашивать одно и то же).
PREVIEW_CACHE_LIMIT = 64
PREVIEW_FAILED_LIMIT = 128
# Простой, после которого воркер гасится: второй инстанс mpv не должен жить вечно.
PREVIEW_WORKER_IDLE_MS = 60000
# Префикс ВЫДЕЛЕННОГО каталога кадров в %TEMP%: по нему менеджер чистит/удаляет
# только свои файлы и никогда не трогает CWD.
PREVIEW_FILE_PREFIX = "trenfopeus_preview_"
# Ресайз на стороне mpv: кадр сразу 240×135, Qt не масштабирует полноразмерный стоп-кадр.
PREVIEW_SCALE_FILTER = (
    f"scale=w={PREVIEW_WIDTH}:h={PREVIEW_HEIGHT}:force_original_aspect_ratio=decrease"
)
# Логи воркера — только ошибки: иначе stdout/stderr пухнет при каждом seek.
PREVIEW_LOG_LEVEL = "error"


class FramePreviewPopup(QWidget):
    """Окно-превью: только показ готового кадра и позиционирование.

    О времени, кэше и mpv не знает. Отдельное top-level-окно (ToolTip), не забирает
    активацию у главного окна и прозрачно для мыши — курсор остаётся «на дорожке».
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("framePreviewPopup")
        self.setWindowFlags(
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
        )
        # Не забирает активацию у главного окна и не перехватывает мышь у дорожки:
        # иначе hover-события ProgressTrack прервались бы на первом же кадре.
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # Подкласс QWidget: без атрибута QSS не красит фон (чёрный кадр-подложка).
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(PREVIEW_WIDTH, PREVIEW_HEIGHT)
        self._image = QLabel(self)
        self._image.setObjectName("framePreviewImage")
        self._image.setGeometry(0, 0, PREVIEW_WIDTH, PREVIEW_HEIGHT)
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.hide()

    def show_frame(self, pixmap: QPixmap, cursor_global: QPoint) -> None:
        """Показывает готовый кадр у курсора; пустой pixmap попап не показывает."""
        if pixmap.isNull():
            self.hide()
            return
        self._image.setPixmap(pixmap)
        self._place(cursor_global)
        if not self.isVisible():
            self.show()
        self.raise_()

    def move_to(self, cursor_global: QPoint) -> None:
        """Двигает видимый попап за курсором (кадр при этом не меняется)."""
        if not self.isVisible():
            return
        self._place(cursor_global)

    def _place(self, cursor_global: QPoint) -> None:
        """Единственная точка расчёта геометрии: центр по X, 30 px выше курсора."""
        screen = QGuiApplication.screenAt(cursor_global) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()  # рабочая область МОНИТОРА под курсором
        x = cursor_global.x() - PREVIEW_WIDTH // 2
        y = cursor_global.y() - PREVIEW_OFFSET_ABOVE_CURSOR - PREVIEW_HEIGHT
        lo_x = area.left() + PREVIEW_SCREEN_MARGIN
        hi_x = area.right() + 1 - PREVIEW_WIDTH - PREVIEW_SCREEN_MARGIN
        lo_y = area.top() + PREVIEW_SCREEN_MARGIN
        hi_y = area.bottom() + 1 - PREVIEW_HEIGHT - PREVIEW_SCREEN_MARGIN
        # Кламп с защитой от вырожденного монитора (hi < lo): max(lo, hi) не даёт
        # отрицательного диапазона, попап прижимается к левому/верхнему краю.
        x = min(max(x, lo_x), max(lo_x, hi_x))
        # HI_Y-кламп — только страховка: по ТЗ кадр всегда на 30 px выше курсора,
        # кламп срабатывает, лишь если места над курсором нет физически.
        y = min(max(y, lo_y), max(lo_y, hi_y))
        self.move(x, y)


class FramePreviewManager(QObject):
    """Кэш кадров + один ленивый воркер libmpv + попап; наружу сигналов не эмитит.

    Инварианты:
    - инстанс mpv строго один (_worker), создаётся лениво и только при _source_path;
    - одновременно в работе не больше одного запроса (_inflight), а _pending_key
      хранит последнюю позицию курсора — запросы не плодятся и не ждут дебаунс;
    - terminate() — единственный способ закрытия воркера;
    - кадры пишутся ТОЛЬКО в выделенный каталог _frames_dir в %TEMP% (vo=image +
      vo-image-outdir + vo-image-format=png), CWD не используется;
    - основной плеер не трогается вообще: здесь нет ни одного вызова PlayerController
      или основного mpv, поэтому играющий трек не перематывается.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._popup = FramePreviewPopup()
        self._source_path: str | None = None
        # Воркер кадров: mpv.MPV появляется только после ленивого import mpv.
        self._worker = None
        self._worker_failed = False
        # после shutdown() воркер/прогрев не пересоздаются (отложенный singleShot)
        self._shutting_down = False
        self._temp_dir = Path(tempfile.gettempdir())
        # Выделенный каталог кадров ЭТОГО процесса: vo=image пишет сюда %08d.png.
        # Отдельный каталог позволяет чистить только свои файлы и не писать в CWD.
        self._frames_dir = self._temp_dir / f"{PREVIEW_FILE_PREFIX}{os.getpid()}"
        self._inflight: tuple[str, int] | None = None
        # Путь конкретного кадра узнаётся опросом каталога (имя даёт сам mpv).
        self._inflight_output: Path | None = None
        self._inflight_started = 0.0
        # Снимок файлов до команды: старые (неудалённые) файлы не должны выдаваться
        # за кадр текущего запроса.
        self._inflight_baseline: set[tuple[str, int]] = set()
        self._last_size = -1
        self._pending_key: tuple[str, int] | None = None
        self._pending_position_ms: int | None = None
        self._wanted_key: tuple[str, int] | None = None
        self._last_cursor = QPoint()
        self._loaded_path: str | None = None
        self._cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._failed: OrderedDict[tuple[str, int], None] = OrderedDict()
        # warning о недоступном кадре — один раз на путь, а не на каждый ховер
        self._warned_paths: set[str] = set()

        self._poll_timer = QTimer(self)
        self._poll_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._poll_timer.setInterval(PREVIEW_POLL_MS)
        self._poll_timer.timeout.connect(self._on_poll)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(PREVIEW_WORKER_IDLE_MS)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

    # --- Публичное API ---

    def set_source(self, path: str | None) -> None:
        """Путь текущего трека; None/пустая строка — превью выключено (стоп/нет трека)."""
        path = path or None
        if path == self._source_path:
            return
        self.hide()  # сбрасываем всё визуальное и незавершённый запрос прошлого трека
        self._cache.clear()
        self._failed.clear()
        self._source_path = path
        self._loaded_path = None  # следующий запрос перезагрузит файл
        self._restart_idle()  # если воркер жив — он простоит ещё минуту
        if path is not None:
            # Прогрев воркера ЗАРАНЕЕ: первый ховер не должен ждать инициализацию
            # второго инстанса libmpv (она заметно дороже самого seek).
            QTimer.singleShot(0, self._prewarm_worker)

    def request(self, position_ms: int, cursor_global: QPoint) -> None:
        """Запрос кадра на hover-тик: кэш отдаёт мгновенно, промах — сразу в воркер.

        Дебаунса нет: превью должно появляться и обновляться, пока курсор ведут по
        дорожке. Лишние запросы не плодятся — одновременно работает только один
        (_inflight), а _pending_key хранит ПОСЛЕДНЮЮ позицию курсора. Ключ кэша —
        точная позиция, без дискретизации по секундам.
        """
        if self._source_path is None:
            self.hide()
            return
        position_ms = max(0, int(position_ms))
        # Ключ — ТОЧНАЯ позиция: никаких «секундных областей». Каждый пиксель
        # дорожки = своя позиция и свой кадр; кэш работает только для повторного
        # наведения на ту же точку.
        key = (self._source_path, position_ms)
        self._wanted_key = key
        self._last_cursor = cursor_global
        if key in self._cache:  # мгновенный повтор ховера: без mpv
            self._pending_key = None
            self._pending_position_ms = None
            self._popup.show_frame(self._cache[key], cursor_global)
            return
        if key in self._failed:  # здесь кадра нет — превью не показываем
            self._pending_key = None
            self._pending_position_ms = None
            # снимаем «хотелку»: готовый старый кадр не должен всплыть над failed-зоной
            self._wanted_key = None
            self._popup.hide()
            return
        if self._popup.isVisible():
            self._popup.move_to(cursor_global)  # кадр «доедет» позже
        self._pending_key = key
        self._pending_position_ms = position_ms
        # Сразу: если воркер занят, _pump вернётся, а _pending_key останется
        # последней позицией и стартует сразу после текущего кадра.
        self._pump()

    def hide(self) -> None:
        """Скрывает попап и снимает «хотелку» (курсор ушёл с дорожки).

        Текущий запрос НЕ обрываем: воркер всё равно допишет кадр, а его файл
        удалится штатно. Оборвать его на полпути нельзя — старый кадр мог бы
        появиться уже во время следующего запроса и быть принят за новый.
        """
        self._popup.hide()
        self._pending_key = None
        self._pending_position_ms = None
        self._wanted_key = None
        if self._inflight is None:
            # Файлы прошлого (завершённого) запроса больше не нужны.
            self._clear_outputs()

    def shutdown(self) -> None:
        """Идемпотентное завершение: гасит таймеры, воркер, каталог кадров."""
        self._shutting_down = True
        self.hide()
        self._idle_timer.stop()
        self._stop_worker()
        self._clear_outputs()
        self._remove_frames_dir()

    # --- Внутреннее: запрос и воркер ---

    def _pump(self) -> None:
        """Запускает последний запрос, если воркер свободен (дебаунса нет)."""
        if self._inflight is not None:
            return  # занято: дождёмся _finish/_fail
        if self._pending_key is None:
            return
        key = self._pending_key
        position_ms = self._pending_position_ms
        self._pending_key = None
        self._pending_position_ms = None
        path, position_in_key = key
        if position_ms is None:
            # Страховка: точная позиция всегда приходит из request().
            position_ms = position_in_key
        t = position_ms / 1000.0
        if not self._ensure_worker():
            return
        # Каталог очищается на КАЖДЫЙ запрос: файлы прошлых запросов не должны
        # попасть в текущий (CWD не используется вообще).
        self._clear_outputs()
        self._inflight_baseline = self._snapshot_outputs()
        self._inflight_output = None
        try:
            if self._loaded_path != path:
                # start при loadfile: нужная позиция сразу, без отдельного seek
                self._worker.loadfile(path, "replace", start=f"{t:.3f}")
                self._loaded_path = path
            else:
                # Файл уже в воркере: ТОЧНАЯ перемотка. keyframes давал один и тот же
                # кадр на весь GOP — визуально «области» на дорожке.
                self._worker.seek(t, "absolute", "exact")
        except Exception:
            self._mark_failed(key)
            return
        self._inflight = key
        self._inflight_started = time.monotonic()
        self._last_size = -1
        self._poll_timer.start()

    def _prewarm_worker(self) -> None:
        """Прогрев после смены трека: только инициализация воркера.

        Файл НЕ загружаем: seek, отправленный, пока loadfile ещё разбирает файл,
        может не дать кадра вовсе. Первый ховер сам сделает loadfile + start.
        """
        if self._shutting_down or self._source_path is None:
            return
        self._ensure_worker()

    def _ensure_worker(self) -> bool:
        """Лениво создаёт единственный воркер кадров; False — превью недоступно."""
        if self._shutting_down or self._worker_failed:
            return False
        if self._worker is not None:
            self._restart_idle()
            return True
        try:
            # Каталог кадров создаём ДО mpv: vo-image-outdir должен существовать,
            # чтобы image VO писал %08d.png именно сюда, а не в CWD.
            self._frames_dir.mkdir(parents=True, exist_ok=True)
            # ЛЕНИВЫЙ импорт, обязательно внутри метода: DLL ищется в app.playback,
            # который по алфавиту импортируется ПОСЛЕ этого модуля.
            import mpv

            self._worker = mpv.MPV(
                vo="image",  # программный VO, который пишет кадры в файл
                vo_image_outdir=str(self._frames_dir),  # куда писать кадры
                vo_image_format="png",  # имя файла получает расширение .png
                aid="no",  # звук не нужен
                pause=True,  # воркер всегда на паузе: он только отдаёт кадры
                keep_open=True,
                idle=True,
                config=False,
                terminal=False,
                osc=False,
                input_default_bindings=False,
                cursor_autohide=False,
                hwdec="no",  # софт-декод для кадра
                loglevel=PREVIEW_LOG_LEVEL,
                vf=PREVIEW_SCALE_FILTER,
                log_handler=self._on_worker_log,
            )
        except Exception as exc:
            self._worker = None
            self._worker_failed = True  # больше не пробуем: без DLL/ядра превью нет
            log.warning("Превью кадра недоступно: %s", exc)
            self._popup.hide()
            return False
        self._restart_idle()
        return True

    def _on_worker_log(self, level, prefix, text) -> None:
        """Лог воркера: вызывается из потока mpv, без Qt — не падаем никогда."""
        try:
            log.debug("[preview-mpv/%s] %s", prefix, text)
        except Exception:
            pass

    # --- Внутреннее: ожидание и приём кадра ---

    def _on_poll(self) -> None:
        """Опрос каталога: ждём появления нового кадра и стабилизации его размера."""
        if self._inflight is None:
            self._poll_timer.stop()
            return
        key = self._inflight
        out = self._find_output_file()
        if out is None:
            if self._timed_out():
                self._mark_failed(key)
            return
        if out != self._inflight_output:
            # Появился новый файл %08d.png: его размер ещё может меняться.
            self._inflight_output = out
            self._last_size = -1
        try:
            size = out.stat().st_size
        except OSError:
            return
        if size <= 0:
            if self._timed_out():
                self._mark_failed(key)
            return
        # Пробуем загрузить сразу, не дожидаясь второго тика: файл часто уже
        # дописан к первому опросу. Если PNG ещё не готов — ждём стабилизации.
        pixmap = QPixmap(str(out))
        if pixmap.isNull():
            if size != self._last_size:
                # Файл ещё пишется: размер изменился — ждём следующего тика.
                self._last_size = size
                return
            if self._timed_out():
                self._mark_failed(key)
            return
        self._poll_timer.stop()
        self._inflight = None
        # Кадр уже в памяти — весь каталог можно очищать.
        self._clear_outputs()
        self._remember(key, pixmap)  # в LRU-кэш
        # Пока превью «хотят» (курсор на дорожке), показываем КАЖДЫЙ готовый кадр,
        # даже если курсор уже уехал дальше: иначе при движении картинка «замерзала»
        # до остановки. Задержка кадра ограничена временем рендера (~30–40 мс).
        if self._wanted_key is not None:
            self._popup.show_frame(pixmap, self._last_cursor)
        self._pump()  # если есть отложенный запрос — запускаем

    def _timed_out(self) -> bool:
        """Прошло ли с начала запроса больше PREVIEW_TIMEOUT_MS."""
        return (time.monotonic() - self._inflight_started) * 1000.0 >= PREVIEW_TIMEOUT_MS

    def _mark_failed(self, key: tuple[str, int]) -> None:
        """Позиция без кадра: останавливает ожидание и запоминает провал в LRU."""
        self._poll_timer.stop()
        self._inflight = None
        self._inflight_output = None
        self._inflight_baseline = set()
        self._clear_outputs()
        self._failed[key] = None
        self._failed.move_to_end(key)
        while len(self._failed) > PREVIEW_FAILED_LIMIT:
            self._failed.popitem(last=False)
        # Провал на текущем таймкоде не должен оставлять на экране старый кадр.
        if key == self._wanted_key:
            self._popup.hide()
        path = key[0]
        if path not in self._warned_paths:
            self._warned_paths.add(path)
            log.warning("Превью кадра недоступно для %s", path)
        self._pump()

    def _remember(self, key: tuple[str, int], pixmap: QPixmap) -> None:
        """Кладёт кадр в LRU-кэш, вытесняя самый старый."""
        self._cache[key] = pixmap
        self._cache.move_to_end(key)
        while len(self._cache) > PREVIEW_CACHE_LIMIT:
            self._cache.popitem(last=False)

    # --- Внутреннее: файлы кадров в выделенном каталоге ---

    def _snapshot_outputs(self) -> set[tuple[str, int]]:
        """Снимок «имя + mtime_ns» файлов каталога до команды."""
        snapshot: set[tuple[str, int]] = set()
        try:
            paths = list(self._frames_dir.glob("*"))
        except OSError:
            return snapshot
        for path in paths:
            if not path.is_file():
                continue
            try:
                snapshot.add((path.name, path.stat().st_mtime_ns))
            except OSError:
                continue
        return snapshot

    def _find_output_file(self) -> Path | None:
        """Самый свежий НОВЫЙ файл кадра (%08d.png) в выделенном каталоге."""
        best: Path | None = None
        best_key: tuple[int, str] | None = None
        try:
            paths = list(self._frames_dir.glob("*.png"))
        except OSError:
            return None
        for path in paths:
            try:
                info = path.stat()
            except OSError:
                continue
            if not path.is_file() or info.st_size <= 0:
                continue
            # Файл, который не удалось удалить до команды, — не кадр этого запроса.
            if (path.name, info.st_mtime_ns) in self._inflight_baseline:
                continue
            candidate = (info.st_mtime_ns, path.name)
            if best_key is None or candidate > best_key:
                best_key = candidate
                best = path
        return best

    def _abandon_inflight(self) -> None:
        """Забывает текущий запрос, не удаляя файл (это сделает _clear_outputs)."""
        self._poll_timer.stop()
        self._inflight = None
        self._inflight_output = None
        self._inflight_baseline = set()

    def _clear_outputs(self) -> None:
        """Полностью очищает выделенный каталог кадров (CWD не используется)."""
        if not self._frames_dir.is_dir():
            return
        try:
            paths = list(self._frames_dir.iterdir())
        except OSError:
            return
        for path in paths:
            if not path.is_file():
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _remove_frames_dir(self) -> None:
        """Удаляет сам каталог кадров, если он уже пуст (best-effort)."""
        try:
            self._frames_dir.rmdir()
        except OSError:
            pass

    def _restart_idle(self) -> None:
        """Перезапускает таймер простоя: воркер живёт, пока кадры нужны."""
        self._idle_timer.start()

    def _on_idle_timeout(self) -> None:
        """Простой истёк: незавершённый запрос дожидаемся, иначе гасим воркер."""
        if self._inflight is not None:
            self._restart_idle()
            return
        self._stop_worker()

    def _stop_worker(self) -> None:
        """Закрывает воркер единственным способом — terminate() (как в плеере)."""
        self._poll_timer.stop()
        self._abandon_inflight()
        if self._worker is not None:
            try:
                self._worker.terminate()
            except Exception as exc:
                log.warning("Превью кадра: не удалось закрыть воркер: %s", exc)
            self._worker = None
        self._loaded_path = None
        self._clear_outputs()
        self._remove_frames_dir()
