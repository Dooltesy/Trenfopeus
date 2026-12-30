"""Загрузчик превью обложек для списка треков (GUI-поток, без потоков).

Один тик QTimer — до COVER_LOAD_PER_TICK треков в пределах COVER_LOAD_BUDGET_MS:
файл в Covers → встроенная обложка MP4 → превью Windows Shell. Найденное
«не из папки» нормализуется в 256×144 JPEG q88 и атомарно пишется в
Covers/<stem>.jpg (существующие файлы никогда не перезаписываются).
Готовый QPixmap (масштаб и DPR уже применены) отдаётся сигналом coverReady(track_id).

Загрузчик НЕ хранит ссылки на TrackRowWidget/QListWidgetItem — только TrackRecord и id:
после populate() строки уничтожаются, и обращение к ним было бы крашем.
"""

import logging
import os
import time
from collections import OrderedDict
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap

from app.cover_art import (
    COVER_JPEG_QUALITY,
    COVER_TARGET_SIZE,
    cover_path_for_stem,
    cover_stem_keys,
    extract_shell_thumbnail,
    find_cover_file,
    read_embedded_cover,
    register_auto_cover,
    scan_covers_dir,
)
from app.storage import Library, TrackRecord

log = logging.getLogger(__name__)

COVER_LOAD_TICK_MS = 10        # период тика; 5–20 допустимо
COVER_LOAD_PER_TICK = 8        # сколько треков разрешать за тик (было 1)
COVER_LOAD_BUDGET_MS = 6       # бюджет работы за один тик, мс
COVER_CACHE_LIMIT = 512        # записей QPixmap/None в памяти (было 300: 286 треков не вытесняются)
COVER_SCAN_MIN_INTERVAL_MS = 2000  # не чаще одного скана Covers в 2 с


class CoverLoader(QObject):
    """Инкрементальная загрузка превью: begin_batch() ставит очередь, тик обрабатывает пачку.

    coverReady(track_id, QPixmap) — pixmap уже нужного размера и с devicePixelRatio;
    список сам решает, в какие строки его поставить (в Queue один id в нескольких строках).
    """

    coverReady = pyqtSignal(str, QPixmap)  # track_id, готовый pixmap

    def __init__(self, library: Library, parent=None) -> None:
        super().__init__(parent)
        self._library = library
        self._timer = QTimer(self)
        self._timer.setInterval(COVER_LOAD_TICK_MS)
        self._timer.timeout.connect(self._on_tick)
        self._pending: list[TrackRecord] = []
        # ключ кэша → QPixmap | None (None = «пробовали, превью нет»)
        self._pixmaps: OrderedDict[str, QPixmap | None] = OrderedDict()
        self._snapshot: dict[str, str] = {}
        self._last_scan_at: float = 0.0  # time.monotonic() последнего скана папки
        self._dpr: float = 1.0
        self._size: tuple[int, int] = (112, 63)  # реальные размеры приходят из track_list
        self._warned: set[str] = set()

    # --- Публичный API ---

    def begin_batch(
        self, tracks: list[TrackRecord], dpr: float, size: tuple[int, int]
    ) -> None:
        """Ставит новую партию: сбрасывает очередь и запускает тик, если есть что грузить.

        Снимок Covers переснимается не чаще COVER_SCAN_MIN_INTERVAL_MS; если он
        изменился, из кэша выбрасываются записи-«неудачи» (None) — положенная руками
        обложка подхватится без перезапуска. Известные «нет обложки» повторно не
        проверяются, пока снимок не изменился. Положительные записи кэша не трогаются:
        превью не мигают при смене темы/поиска.
        """
        self._timer.stop()
        self._pending.clear()
        self._size = (int(size[0]), int(size[1]))
        try:
            dpr_value = float(dpr)
        except (TypeError, ValueError):
            dpr_value = 1.0
        self._dpr = min(2.0, max(1.0, round(dpr_value, 2)))

        snapshot = None
        now = time.monotonic()
        if not self._snapshot or now - self._last_scan_at >= COVER_SCAN_MIN_INTERVAL_MS:
            self._last_scan_at = now
            snapshot = scan_covers_dir()
        if snapshot is not None and snapshot != self._snapshot:
            self._snapshot = snapshot
            # известные «обложки нет» больше не верны — выбрасываем ТОЛЬКО None-записи
            stale = [key for key, value in self._pixmaps.items() if value is None]
            for key in stale:
                self._pixmaps.pop(key, None)

        seen_ids: set[str] = set()
        for track in tracks:
            # в Queue один и тот же TrackRecord стоит несколько раз — грузим один раз
            if track.id in seen_ids:
                continue
            seen_ids.add(track.id)
            key = self._cache_key(track)
            if key in self._pixmaps:
                cached = self._pixmaps[key]
                self._pixmaps.move_to_end(key)
                if cached is not None:
                    self.coverReady.emit(track.id, cached)
                # None — уже пробовали, превью нет: повторно файл/Shell не читаем
                continue
            self._pending.append(track)
        if self._pending:
            self._timer.start()

    def cached_pixmap(self, track: TrackRecord) -> QPixmap | None:
        """Только чтение кэша: QPixmap, None (пробовали — превью нет) или промах.

        Ничего не ставит в очередь и не читает файлы. При попадании запись LRU
        поднимается в конец: живые строки не вытесняются прокруткой.
        """
        key = self._cache_key(track)
        if key not in self._pixmaps:
            return None
        self._pixmaps.move_to_end(key)
        return self._pixmaps[key]

    def prioritize(self, track: TrackRecord) -> None:
        """Поднимает уже стоящий в очереди трек в начало (промах кэша — no-op).

        В очередь НЕ добавляет: этим занимается begin_batch. При быстрой прокрутке
        видимая строка получает превью раньше остальных из этой же партии.
        """
        for index, pending in enumerate(self._pending):
            if pending.id == track.id:
                self._pending.insert(0, self._pending.pop(index))
                return

    def shutdown(self) -> None:
        """Идемпотентно останавливает загрузку. Кэш остаётся до смерти объекта."""
        self._timer.stop()
        self._pending.clear()

    # --- Внутреннее ---

    def _cache_key(self, track: TrackRecord) -> str:
        """Ключ кэша: stem + display_title + DPR.

        display_title обязателен: после переименования трека поиск в папке должен
        повториться (в папке мог появиться <title>.png).
        """
        keys = cover_stem_keys(track.path, track.display_title)
        stem = keys[0] if keys else ""
        return f"{stem}\x1f{track.display_title}\x1f{self._dpr:.2f}"

    def _on_tick(self) -> None:
        """Тик: до COVER_LOAD_PER_TICK треков, но не дольше COVER_LOAD_BUDGET_MS.

        Бюджет проверяется ПЕРЕД обработкой очередного трека: даже дорогой первый
        трек обрабатывается (иначе очередь встала бы навсегда). Исключения не
        выходят наружу и не теряют оставшуюся очередь.
        """
        started = time.perf_counter()
        processed = 0
        try:
            while (
                self._pending
                and processed < COVER_LOAD_PER_TICK
                and (time.perf_counter() - started) * 1000.0 < COVER_LOAD_BUDGET_MS
            ):
                track = self._pending.pop(0)
                pixmap = self._resolve(track)
                key = self._cache_key(track)
                self._pixmaps[key] = pixmap
                self._pixmaps.move_to_end(key)
                while len(self._pixmaps) > COVER_CACHE_LIMIT:
                    self._pixmaps.popitem(last=False)
                if pixmap is not None:
                    self.coverReady.emit(track.id, pixmap)
                processed += 1
        except Exception as error:  # noqa: BLE001 — превью не повод падать
            log.warning("Не удалось подготовить превью: %s", error)
        if not self._pending:
            self._timer.stop()

    def _warn_once(self, key: str, message: str) -> None:
        """log.warning не чаще одного раза на файл."""
        if key in self._warned:
            return
        self._warned.add(key)
        log.warning(message)

    def _resolve(self, track: TrackRecord) -> QPixmap | None:
        """Цепочка источников: папка → встроенная обложка MP4 → Windows Shell → None.

        Каждый шаг «не получилось» просто передаёт управление следующему. Изображение
        из папки отдаётся как есть; найденное в контейнере/Shell сначала нормализуется
        и сохраняется в Covers (никогда не перезаписывая существующий файл).
        """
        keys = cover_stem_keys(track.path, track.display_title)
        image: QImage | None = None
        from_folder = False

        # 1. Файл в Covers — самый приоритетный источник (ручная замена обложки)
        cover_path = find_cover_file(keys, self._snapshot)
        if cover_path is not None:
            candidate = QImage(str(cover_path))
            if candidate.isNull():
                self._warn_once(str(cover_path), f"Битый файл обложки: {cover_path}")
            else:
                image = candidate
                from_folder = True

        absolute_path: Path | None = None
        try:
            absolute_path = self._library.absolute_path(track.id)
        except (KeyError, ValueError):
            absolute_path = None

        # 2. Встроенная обложка MP4 (moov/udta/meta/ilst/covr)
        if image is None and absolute_path is not None:
            embedded = read_embedded_cover(absolute_path)
            if embedded is not None:
                candidate = QImage.fromData(embedded)
                if not candidate.isNull():
                    image = candidate

        # 3. Превью Windows Shell. payload держим локально до конца функции: QImage не
        # копирует память, а bytes живёт, пока на него есть ссылка (thumbnail).
        if image is None and absolute_path is not None:
            thumbnail = extract_shell_thumbnail(absolute_path)
            if thumbnail is not None:
                width, height, payload = thumbnail
                candidate = QImage(
                    payload,
                    width,
                    height,
                    width * 4,
                    # Format_RGB32, НЕ ARGB32: у DIB альфа обычно 0 → картинка была бы прозрачной
                    QImage.Format.Format_RGB32,
                )
                if not candidate.isNull():
                    image = candidate

        if image is None:
            return None
        if not from_folder and keys:
            self._persist_cover(image, keys)
        return self._make_pixmap(image)

    def _persist_cover(self, image: QImage, keys: list[str]) -> None:
        """Нормализует изображение в 256×144 JPEG q88 и атомарно кладёт <stem>.jpg.

        Существующий файл не перезаписывается НИКОГДА. Запись идёт через .tmp + os.replace.
        Любая ошибка — warning и показ превью продолжается (файл — украшение, не данные).
        """
        if not keys:
            return
        target = cover_path_for_stem(keys[0])
        tmp_path = target.with_name(target.name + ".tmp")
        try:
            if target.exists():
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            width, height = COVER_TARGET_SIZE
            scaled = image.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            crop_x = max(0, (scaled.width() - width) // 2)
            crop_y = max(0, (scaled.height() - height) // 2)
            cropped = scaled.copy(crop_x, crop_y, width, height)
            if not cropped.save(str(tmp_path), "JPG", COVER_JPEG_QUALITY):
                raise OSError("QImage.save вернул False")
            os.replace(tmp_path, target)
            self._snapshot[keys[0].casefold()] = target.name
            # Новая авто-обложка попадает в манифест: при удалении трека программа
            # сможет удалить именно СВОЙ файл, а ручную обложку не тронет. Провал
            # регистрации не мешает показу превью — только warning.
            if not register_auto_cover(target):
                self._warn_once(
                    str(target),
                    f"Не удалось зарегистрировать авто-обложку {target}",
                )
        except Exception as error:  # noqa: BLE001 — украшение не причина падения
            self._warn_once(str(target), f"Не удалось сохранить обложку {target}: {error}")
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _make_pixmap(self, image: QImage) -> QPixmap:
        """QPixmap под логический размер списка: масштаб с DPR, кроп по центру, DPR на pixmap."""
        target_width = max(1, round(self._size[0] * self._dpr))
        target_height = max(1, round(self._size[1] * self._dpr))
        scaled = image.scaled(
            target_width,
            target_height,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        crop_x = max(0, (scaled.width() - target_width) // 2)
        crop_y = max(0, (scaled.height() - target_height) // 2)
        cropped = scaled.copy(crop_x, crop_y, target_width, target_height)
        pixmap = QPixmap.fromImage(cropped)
        pixmap.setDevicePixelRatio(self._dpr)
        return pixmap
