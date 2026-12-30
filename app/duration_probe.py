"""Фоновое последовательное чтение длительности треков: без воспроизведения и без звука."""

import logging
import os

# QtMultimedia остался ТОЛЬКО для зонда длительности: явно фиксируем FFmpeg-бэкенд, чтобы
# выбор не зависел от машины. Переменная читается при загрузке плагина мультимедиа, поэтому
# выставляется до import PyQt6.QtMultimedia (в приложении этот модуль — первый потребитель).
os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtMultimedia import QMediaPlayer

from app.storage import Library

log = logging.getLogger(__name__)

PROBE_TIMEOUT_MS = 5000


class DurationProbe(QObject):
    """Зонд длительности: один QMediaPlayer БЕЗ QAudioOutput; play() не вызывается никогда.

    Запросы выполняются строго по одному: пока текущий файл не отдал длительность (или не
    упал по ошибке/таймауту), следующий не загружается. Это дешёвый способ заполнить
    duration_ms у всех треков библиотеки, не создавая аудио- и видео-выходов.
    """

    durationReady = pyqtSignal(str, int)  # track_id, duration_ms (> 0)

    def __init__(self, library: Library, parent=None) -> None:
        super().__init__(parent)
        self._library = library
        self._player = QMediaPlayer(self)   # ни QAudioOutput, ни videoOutput не подключаются
        self._queue: list[str] = []          # id, ждущие зондирования (FIFO)
        self._pending: set[str] = set()      # id в очереди (защита от дубликатов запросов)
        self._failed: set[str] = set()       # id, которые уже не удалось прочитать
        self._current_id: str | None = None  # id файла, который сейчас загружен в плеер
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(PROBE_TIMEOUT_MS)
        self._timeout.timeout.connect(self._on_timeout)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)
        self._player.errorOccurred.connect(self._on_error_occurred)

    # --- Публичное API ---

    def request(self, track_id: str) -> None:
        """Ставит трек в очередь зонда; уже текущий/запрошенный/сломанный/известный — игнор."""
        if track_id == self._current_id:
            return
        if track_id in self._pending or track_id in self._failed:
            return
        track = self._library.get(track_id)
        if track is None:
            return
        if track.duration_ms > 0:
            return
        self._queue.append(track_id)
        self._pending.add(track_id)
        self._start_next()

    # --- Внутренняя машина состояний ---

    def _start_next(self) -> None:
        """Загружает следующий файл, если сейчас ничего не читается."""
        if self._current_id is not None or not self._queue:
            return
        track_id = self._queue.pop(0)
        self._pending.discard(track_id)
        track = self._library.get(track_id)
        if track is None:
            self._failed.add(track_id)
            QTimer.singleShot(0, self._start_next)  # запись исчезла — просто идём дальше
            return
        path = self._library.absolute_path(track_id)
        if not path.is_file():
            self._failed.add(track_id)
            log.warning("Зонд длительности: файл не найден, трек пропущен: %s", track_id)
            QTimer.singleShot(0, self._start_next)
            return
        self._current_id = track_id
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._timeout.start()

    def _on_duration_changed(self, duration_ms: int) -> None:
        """Длительность пришла от текущего источника; сигналы старого источника игнорируются."""
        if self._current_id is None or duration_ms <= 0:
            return
        self._finish(duration_ms)

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        """LoadedMedia/BufferedMedia — метаданные готовы; InvalidMedia — файл не читается."""
        if self._current_id is None:
            return
        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            duration_ms = self._player.duration()
            self._finish(duration_ms if duration_ms > 0 else None)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._finish(None)

    def _on_error_occurred(self, error: QMediaPlayer.Error, message: str) -> None:
        """Ошибка декодера/файла: пишем warning и идём к следующему треку."""
        if self._current_id is None:
            return
        log.warning("Зонд длительности: ошибка %s (%s) для %s", error, message, self._current_id)
        self._finish(None)

    def _on_timeout(self) -> None:
        """Файл не ответил за PROBE_TIMEOUT_MS: считаем неудачей, чтобы не зациклиться."""
        if self._current_id is None:
            return
        log.warning("Зонд длительности: таймаут для %s", self._current_id)
        self._finish(None)

    def _finish(self, duration_ms: int | None) -> None:
        """Останавливает плеер и планирует следующий файл (без реентерабельности).

        КРИТИЧНО: источник НЕ очищается через setSource(QUrl()). В Qt 6.12 (FFmpeg 9.0.1)
        такой сброс источника роняет процесс с access violation (проверено: очистка в
        durationChanged/по таймеру — падение, а остановка без очистки — стабильна).
        Следующий файл загружается поверх предыдущего; от запоздавших сигналов старого
        источника защищает обнулённый _current_id и проверка статусов по текущему id.
        """
        self._timeout.stop()
        self._player.stop()
        track_id = self._current_id
        self._current_id = None            # СТРОГО до смены источника: запоздавшие сигналы игнорируются
        if track_id is not None:
            if duration_ms is not None and duration_ms > 0:
                self.durationReady.emit(track_id, duration_ms)
            else:
                self._failed.add(track_id)
        QTimer.singleShot(0, self._start_next)
