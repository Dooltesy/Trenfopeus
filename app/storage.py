"""Постоянное JSON-хранилище библиотеки треков (library.json).

Только стандартная библиотека — модуль не зависит от GUI-фреймворка.
"""

import json
import logging
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path, PurePath

from app.paths import BASE_DIR, TRACKS_DIR

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
LIBRARY_FILE_NAME = "library.json"
DEFAULT_LIBRARY_PATH: Path = BASE_DIR / LIBRARY_FILE_NAME

SECTIONS = ("all", "archive")

# Имя вкладки Queue — НЕ секция записей в JSON: очередь хранится отдельным ключом "queue"
# как упорядоченный список id существующих треков, записей с section == "queue" не бывает
QUEUE_SECTION = "queue"

# Системный тег «без тегов»: НЕ хранится в track.tags, вычисляется на лету —
# трек «имеет NoTag» ⟺ section == "all" и пустой tags. Кастомные теги
# с таким именем запрещены (guard в TagsStore.add_tag / rename_tag).
NO_TAG_NAME = "No Tag"

_TRACK_FIELDS = ("id", "path", "section", "position", "tags")


class _CorruptedLibraryError(Exception):
    """Внутренняя ошибка: файл библиотеки повреждён."""


@dataclass
class TrackRecord:
    """Данные одного трека в библиотеке."""

    id: str
    path: str          # хранится в POSIX-виде, как в JSON
    section: str       # "all" | "archive"
    position: int
    tags: list[str]
    all_position: int | None = None  # позиция в "all" на момент отправки в Архив; валидно только пока section == "archive"
    tag_positions: dict[str, int] = field(default_factory=dict)  # ручные позиции внутри тегов; только у section == "all"
    no_tag_position: int | None = None  # ручная позиция в No Tag (отдельным полем); только у section == "all"
    duration_ms: int = 0             # кэш длительности в мс (0 — неизвестна); поле аддитивное, в _TRACK_FIELDS не входит
    title: str = ""                  # кастомное название; "" — название оригинального файла
    description: str = ""            # описание трека; "" — описания нет
    hidden: bool = False             # скрыт только в обычном All Tracks; в JSON необязательное поле
    new: bool = False                # новый для пользователя трек (обводка в списке); в JSON необязательное

    @property
    def display_title(self) -> str:
        """Название для отображения: кастомное, а при пустом — имя оригинального файла без расширения."""
        return self.title if self.title else PurePath(self.path).stem


def normalize_path(path: Path | str) -> str:
    """Каноничный вид пути для хранения: внутри BASE_DIR — относительный, иначе абсолютный; слеши всегда прямые."""
    resolved = Path(path).resolve()
    try:
        relative = resolved.relative_to(BASE_DIR)
    except ValueError:
        return resolved.as_posix()
    return relative.as_posix()


def _tracks_files_index() -> dict[str, list[Path]]:
    """Индекс файлов Tracks/: ключ — имя файла в casefold, значение — список путей.

    Обход рекурсивный (rglob), берутся только файлы; папки, нечитаемые и битые
    записи молча пропускаются. Папки нет / это не каталог / OSError при обходе —
    {} и один log.warning: исключение наружу не бросается.
    """
    try:
        if not TRACKS_DIR.is_dir():
            log.warning("Папка треков не найдена: %s", TRACKS_DIR)
            return {}
        index: dict[str, list[Path]] = {}
        for entry in TRACKS_DIR.rglob("*"):
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue  # битая запись — молча пропускаем
            index.setdefault(entry.name.casefold(), []).append(entry)
        return index
    except OSError:
        log.warning("Не удалось прочитать папку треков: %s", TRACKS_DIR, exc_info=True)
        return {}


def _pick_tracks_candidate(index: dict[str, list[Path]], file_name: str) -> Path | None:
    """Один файл из Tracks/ по имени: точное совпадение, иначе единственное без учёта регистра.

    Неоднозначность (несколько точных совпадений или несколько кандидатов без
    точного) — отказ с log.warning. «Первый попавшийся» не берётся никогда.
    """
    candidates = index.get(file_name.casefold())
    if not candidates:
        return None
    exact = [path for path in candidates if path.name == file_name]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        log.warning(
            "В Tracks/ несколько файлов с именем %s — путь не восстановлен", file_name
        )
        return None
    if len(candidates) == 1:
        return candidates[0]
    log.warning(
        "В Tracks/ несколько файлов с именем %s (без учёта регистра) — путь не восстановлен",
        file_name,
    )
    return None


def _clean_tags(tags: list[str] | None) -> list[str]:
    """Проверяет список тегов: только непустые строки, дубли отбрасываются (первое вхождение
    сохраняется). Системный тег No Tag вычисляемый и в track.tags не хранится — выкидывается."""
    if tags is None:
        return []
    if not isinstance(tags, list):
        raise ValueError(f"Список тегов должен быть list, получено {type(tags).__name__}")
    cleaned: list[str] = []
    for tag in tags:
        if not isinstance(tag, str) or not tag:
            raise ValueError(f"Некорректный тег: {tag!r}")
        if tag == NO_TAG_NAME:
            continue
        if tag not in cleaned:
            cleaned.append(tag)
    return cleaned


class Library:
    """Библиотека треков с автосохранением в JSON-файл."""

    def __init__(
        self,
        tracks: list[TrackRecord],
        file_path: Path,
        queue: list[str] | None = None,
        manual_sort: list[str] | None = None,
    ) -> None:
        self.file_path = Path(file_path)
        self._tracks: list[TrackRecord] = list(tracks)
        # Очередь воспроизведения — упорядоченный список id СУЩЕСТВУЮЩИХ треков (порядок =
        # порядок воспроизведения, дубликаты разрешены); треки остаются в своих секциях,
        # поэтому _normalize_order очередь не трогает
        self._queue: list[str] = list(queue) if queue is not None else []
        # Включённые секции ручной сортировки — имена тегов + NO_TAG_NAME (НЕ порядок треков).
        # Копия, дубли схлопнуты, порядок сохранён; ручные позиции полей чистятся ниже.
        deduped: list[str] = []
        for name in manual_sort or ():
            if isinstance(name, str) and name and name not in deduped:
                deduped.append(name)
        self._manual_sort: list[str] = deduped
        self._normalize_order()
        self._strip_archive_tags()
        self._strip_orphan_manual_positions()

    # --- Служебные методы ---

    def _normalize_order(self) -> None:
        """Сортирует треки по (секция, position) и перенумеровывает позиции 0..N-1 в каждой секции."""
        ordered: list[TrackRecord] = []
        for section in SECTIONS:
            in_section = sorted(
                (track for track in self._tracks if track.section == section),
                key=lambda track: track.position,
            )
            for index, track in enumerate(in_section):
                track.position = index
            ordered.extend(in_section)
        self._tracks = ordered

    def _strip_archive_tags(self) -> None:
        """Инвариант шага 14: у трека в Архиве не бывает тегов.
        Одноразовая зачистка данных, оставшихся до шага 14. Без save() —
        запишет ближайшая мутация (как и load() в счастливом пути)."""
        for track in self._tracks:
            if track.section == "archive":
                track.tags = []

    def _strip_orphan_manual_positions(self) -> None:
        """Гигиена ручных позиций БЕЗ save() (как и _strip_archive_tags): запишет ближайшая
        мутация. У Архива позиций не бывает; у трека секции all остаются только включённые
        ключи, реально присутствующие в его tags; no_tag_position — только для No Tag
        (all + пустые tags) при включённом NO_TAG_NAME."""
        for track in self._tracks:
            if track.section != "all":
                track.tag_positions = {}
                track.no_tag_position = None
                continue
            track.tag_positions = {
                key: value
                for key, value in track.tag_positions.items()
                if key in self._manual_sort and key in track.tags
            }
            if not (NO_TAG_NAME in self._manual_sort and not track.tags):
                track.no_tag_position = None

    # --- Ручная сортировка внутри тега/No Tag: служебные помощники ---

    def _is_tag_member(self, track: TrackRecord, key: str) -> bool:
        """Участник ручной секции key: No Tag — трек 'all' без тегов, тег — 'all' с этим тегом."""
        if track.section != "all":
            return False
        if key == NO_TAG_NAME:
            return not track.tags
        return key in track.tags

    def _manual_position(self, track: TrackRecord, key: str) -> int | None:
        """Ручная позиция трека в секции key; None — позиции нет (участник пойдёт в конец)."""
        if key == NO_TAG_NAME:
            return track.no_tag_position
        return track.tag_positions.get(key)

    def _set_manual_position(self, track: TrackRecord, key: str, value: int | None) -> bool:
        """Ставит (int) или удаляет (None) ручную позицию key. True — значение реально изменилось."""
        if key == NO_TAG_NAME:
            if track.no_tag_position == value:
                return False
            track.no_tag_position = value
            return True
        current = track.tag_positions.get(key)
        if value is None:
            if current is None:
                return False
            del track.tag_positions[key]
            return True
        if current == value:
            return False
        track.tag_positions[key] = value
        return True

    def _manual_members(self, key: str) -> list[TrackRecord]:
        """Участники ручной секции key в порядке _tracks (он же глобальный порядок)."""
        return [track for track in self._tracks if self._is_tag_member(track, key)]

    def _renumber_manual(self, key: str, ordered: list[TrackRecord]) -> None:
        """Канонизация: у ВСЕХ треков снять позицию key, затем ordered получают 0..N-1."""
        for track in self._tracks:
            self._set_manual_position(track, key, None)
        for index, track in enumerate(ordered):
            self._set_manual_position(track, key, index)

    def _clear_manual_positions(self, key: str) -> None:
        """Убирает позицию key у всех треков (выключение режима)."""
        for track in self._tracks:
            self._set_manual_position(track, key, None)

    def _section_tracks(self, section: str) -> list[TrackRecord]:
        """Треки секции в порядке позиций (внутренний список всегда отсортирован)."""
        return [track for track in self._tracks if track.section == section]

    def _get_or_raise(self, track_id: str) -> TrackRecord:
        track = self.get(track_id)
        if track is None:
            raise KeyError(track_id)
        return track

    def _absolute_for(self, track: TrackRecord) -> Path:
        """Абсолютный путь по сохранённому track.path: абсолютный — как есть, иначе BASE_DIR / path."""
        path = Path(track.path)
        if path.is_absolute():
            return path
        return BASE_DIR / path

    def _repair_one(
        self,
        track: TrackRecord,
        index: dict[str, list[Path]],
        claimed: set[str],
    ) -> Path | None:
        """Пробует переписать track.path на найденный в Tracks/ файл; файл библиотеки НЕ пишет.

        Предусловие: файла по _absolute_for(track) нет. Возвращает абсолютный путь
        найденного файла либо None (не найден / неоднозначно / путь уже занят другим
        треком). Меняется только track.path, и только через normalize_path.
        """
        candidate = _pick_tracks_candidate(index, self._absolute_for(track).name)
        if candidate is None:
            return None
        new_path = normalize_path(candidate)
        if new_path in claimed:
            log.warning(
                "Путь %s уже занят другим треком — трек %s оставлен с прежним путём",
                new_path,
                track.id,
            )
            return None
        claimed.discard(track.path)
        track.path = new_path
        claimed.add(new_path)
        return candidate

    # --- Загрузка и сохранение ---

    @classmethod
    def load(cls, file_path: Path | None = None) -> "Library":
        """Загружает библиотеку. Файла нет — создаёт пустой; повреждён — переименовывает и начинает с пустой."""
        path = Path(file_path) if file_path is not None else DEFAULT_LIBRARY_PATH
        if not path.exists():
            library = cls(tracks=[], file_path=path)
            library.save()
            return library
        try:
            tracks, queue, manual_sort = cls._read_tracks(path)
        except (_CorruptedLibraryError, ValueError):
            # ValueError покрывает json.JSONDecodeError и UnicodeDecodeError
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}")
            os.replace(path, backup_path)
            log.warning(
                "Файл библиотеки повреждён, переименован в %s, создана пустая библиотека",
                backup_path.name,
            )
            library = cls(tracks=[], file_path=path)
            library.save()
            return library
        return cls(tracks=tracks, file_path=path, queue=queue, manual_sort=manual_sort)

    @classmethod
    def _read_tracks(cls, path: Path) -> tuple[list[TrackRecord], list[str], list[str]]:
        """Читает и валидирует JSON; возвращает (tracks, queue, manual_sort); любое
        несоответствие схеме — _CorruptedLibraryError. Версия 1 — валидный старый файл
        с пустой очередью (миграция v1 → v2 происходит при первом save()), а не повреждение."""
        # utf-8-sig терпит BOM после правки файла блокнотом
        with open(path, encoding="utf-8-sig") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            raise _CorruptedLibraryError("корень файла не объект")
        if "version" not in data or "tracks" not in data:
            raise _CorruptedLibraryError("отсутствуют version или tracks")
        version = data["version"]
        if not isinstance(version, int) or isinstance(version, bool) or version not in (1, 2):
            raise _CorruptedLibraryError(f"версия схемы не поддерживается: {version!r}")
        raw_tracks = data["tracks"]
        if not isinstance(raw_tracks, list):
            raise _CorruptedLibraryError("tracks не список")
        tracks: list[TrackRecord] = []
        seen_ids: set[str] = set()
        for item in raw_tracks:
            record = cls._parse_track(item)
            if record.id in seen_ids:
                raise _CorruptedLibraryError(f"дубликат id: {record.id}")
            seen_ids.add(record.id)
            tracks.append(record)
        if version == 1:
            return tracks, [], []
        if "queue" not in data:
            queue: list[str] = []
        else:
            raw_queue = data["queue"]
            if not isinstance(raw_queue, list) or any(not isinstance(t, str) for t in raw_queue):
                raise _CorruptedLibraryError("queue не список строк")
            queue = []
            for track_id in raw_queue:
                if track_id not in seen_ids:
                    # висячая ссылка — НЕ повреждение файла: тихо выбрасываем
                    log.warning("В очереди ссылка на несуществующий трек, отброшена: %s", track_id)
                    continue
                queue.append(track_id)
        # tag_manual_sort — необязательный корневой ключ v2: старого файла это не касается
        manual_sort: list[str] = []
        if "tag_manual_sort" in data:
            raw_manual_sort = data["tag_manual_sort"]
            if not isinstance(raw_manual_sort, list):
                raise _CorruptedLibraryError("tag_manual_sort не список")
            for name in raw_manual_sort:
                if not isinstance(name, str) or not name:
                    raise _CorruptedLibraryError("tag_manual_sort: элемент не непустая строка")
                if name not in manual_sort:
                    manual_sort.append(name)  # дубли схлопываем, порядок сохраняем
        return tracks, queue, manual_sort

    @staticmethod
    def _parse_track(item: object) -> TrackRecord:
        """Валидирует один элемент tracks и строит TrackRecord."""
        if not isinstance(item, dict):
            raise _CorruptedLibraryError("элемент tracks не объект")
        for field in _TRACK_FIELDS:
            if field not in item:
                raise _CorruptedLibraryError(f"у трека нет поля {field}")
        track_id = item["id"]
        track_path = item["path"]
        section = item["section"]
        position = item["position"]
        tags = item["tags"]
        if not isinstance(track_id, str) or not isinstance(track_path, str) or not isinstance(section, str):
            raise _CorruptedLibraryError("неверный тип поля id/path/section")
        if not isinstance(position, int) or isinstance(position, bool):
            raise _CorruptedLibraryError("position не целое число")
        if section not in SECTIONS:
            raise _CorruptedLibraryError(f"неизвестная секция: {section!r}")
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise _CorruptedLibraryError("tags не список строк")
        all_position = item.get("all_position")
        if all_position is not None and (not isinstance(all_position, int) or isinstance(all_position, bool)):
            raise _CorruptedLibraryError("all_position не целое число и не null")
        if "tag_positions" not in item:
            tag_positions: dict[str, int] = {}  # поле необязательное: старый файл → {}
        else:
            raw_positions = item["tag_positions"]
            if not isinstance(raw_positions, dict):
                raise _CorruptedLibraryError("tag_positions не объект")
            tag_positions = {}
            for key, value in raw_positions.items():
                if not isinstance(key, str) or not key:
                    raise _CorruptedLibraryError("tag_positions: ключ не непустая строка")
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise _CorruptedLibraryError(
                        "tag_positions: значение не целое неотрицательное число"
                    )
                if key == NO_TAG_NAME:
                    continue  # системный ключ живёт отдельным полем no_tag_position
                tag_positions[key] = value
        no_tag_position = item.get("no_tag_position")  # поле необязательное: старый файл → None
        if no_tag_position is not None and (
            not isinstance(no_tag_position, int)
            or isinstance(no_tag_position, bool)
            or no_tag_position < 0
        ):
            raise _CorruptedLibraryError("no_tag_position не целое неотрицательное число и не null")
        duration_ms = item.get("duration_ms", 0)  # поле необязательное: старый файл → 0
        if not isinstance(duration_ms, int) or isinstance(duration_ms, bool) or duration_ms < 0:
            raise _CorruptedLibraryError("duration_ms не целое неотрицательное число")
        title = item.get("title", "")  # поле необязательное: старый файл → ""
        if not isinstance(title, str):
            raise _CorruptedLibraryError("title не строка")
        description = item.get("description", "")  # поле необязательное: старый файл → ""
        if not isinstance(description, str):
            raise _CorruptedLibraryError("description не строка")
        hidden = item.get("hidden", False)  # поле необязательное: старый файл → False
        if not isinstance(hidden, bool):
            raise _CorruptedLibraryError("hidden не булево значение")
        new = item.get("new", False)  # поле необязательное: старый файл → False
        if not isinstance(new, bool):
            raise _CorruptedLibraryError("new не булево значение")
        return TrackRecord(
            id=track_id,
            path=track_path,
            section=section,
            position=position,
            tags=list(tags),
            all_position=all_position,
            tag_positions=tag_positions,
            no_tag_position=no_tag_position,
            duration_ms=duration_ms,
            title=title,
            description=description,
            hidden=hidden,
            new=new,
        )

    def save(self) -> None:
        """Атомарная запись: сначала library.json.tmp, затем os.replace поверх старого."""
        payload = {
            "version": SCHEMA_VERSION,
            "tag_manual_sort": list(self._manual_sort),
            "tracks": [asdict(track) for track in self._tracks],
            "queue": list(self._queue),
        }
        tmp_path = self.file_path.with_name(self.file_path.name + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.file_path)

    # --- Запросы (файл не меняют) ---

    def tracks(self, section: str | None = None) -> list[TrackRecord]:
        """Все треки либо треки одной секции, отсортированные по position."""
        if section is None:
            return list(self._tracks)
        if section not in SECTIONS:
            raise ValueError(f"Неизвестная секция: {section!r}")
        return self._section_tracks(section)

    def get(self, track_id: str) -> TrackRecord | None:
        """Трек по id или None."""
        for track in self._tracks:
            if track.id == track_id:
                return track
        return None

    def find_by_path(self, path: Path) -> TrackRecord | None:
        """Поиск по нормализованному пути."""
        normalized = normalize_path(Path(path))
        for track in self._tracks:
            if track.path == normalized:
                return track
        return None

    def absolute_path(self, track_id: str) -> Path:
        """Абсолютный путь к файлу трека в терминах ОС (для воспроизведения).
        Чистый запрос: файл не пишет и Tracks/ не сканирует."""
        return self._absolute_for(self._get_or_raise(track_id))

    def is_track_missing(self, track_id: str) -> bool:
        """True, если файла трека по СОХРАНЁННОМУ пути нет (обычного файла не существует).

        Чистый запрос: Tracks/ не сканирует, resolve_track_file/repair_missing_paths
        не вызывает, track.path не меняет и library.json не пишет. Неизвестный id —
        KeyError, как у absolute_path. OSError/недоступность пути — «файла нет».
        """
        track = self._get_or_raise(track_id)
        path = self._absolute_for(track)
        try:
            return not path.is_file()
        except OSError:
            return True

    def repair_missing_paths(self) -> int:
        """Пакетная проверка при старте: восстанавливает пути треков, чьих файлов нет.

        Индекс Tracks/ строится ОДИН раз, обход детерминирован (self._tracks:
        all по позициям, затем archive). Файл библиотеки пишется не более одного
        раза и только если хоть один путь реально изменился. Возвращает число
        восстановленных путей. OSError от save() не глотает — вызывающий оборачивает.
        """
        index = _tracks_files_index()
        claimed = {track.path for track in self._tracks}
        repaired = 0
        missing = 0
        for track in self._tracks:
            if self._absolute_for(track).is_file():
                continue
            if self._repair_one(track, index, claimed) is not None:
                repaired += 1
            else:
                missing += 1
        if repaired:
            self.save()
        log.info(
            "Проверка путей треков: проверено %d, восстановлено %d, без файла %d",
            len(self._tracks),
            repaired,
            missing,
        )
        return repaired

    def resolve_track_file(self, track_id: str) -> Path | None:
        """Файл трека для воспроизведения; пропавший путь чинится поиском в Tracks/.

        Ленивая точка (перед запуском трека). KeyError на неизвестный id — как у
        absolute_path. Файл на месте — путь возвращается без сканирования Tracks/
        и без save(). Путь восстановить не удалось — None: ничего не сохранено,
        track.path остался прежним.
        """
        track = self._get_or_raise(track_id)
        path = self._absolute_for(track)
        if path.is_file():
            return path
        old_path = track.path
        index = _tracks_files_index()
        claimed = {item.path for item in self._tracks}
        found = self._repair_one(track, index, claimed)
        if found is None:
            return None
        self.save()
        log.info("Путь трека восстановлен: %s -> %s", old_path, track.path)
        return found

    # --- Очередь воспроизведения ---

    def queue(self) -> list[str]:
        """Копия списка id очереди в порядке воспроизведения (дубликаты допустимы)."""
        return list(self._queue)

    def set_queue(self, track_ids: list[str]) -> None:
        """Полностью заменяет очередь. Каждый элемент обязан быть str-id существующего трека,
        иначе KeyError(track_id) — и файл НЕ сохраняется (валидация до присвоения). Сами треки
        и их сортировка не затрагиваются: очередь — только ссылки на id."""
        if not isinstance(track_ids, list):
            raise ValueError(f"Очередь должна быть list, получено {type(track_ids).__name__}")
        for track_id in track_ids:
            if not isinstance(track_id, str) or self.get(track_id) is None:
                raise KeyError(track_id)
        self._queue = list(track_ids)
        self.save()

    def move_in_queue(self, old_index: int, new_index: int) -> None:
        """Переставляет ссылку в очереди по индексам. Дубликаты id допустимы, поэтому работаем
        позициями, а не id. new_index — итоговая позиция ПОСЛЕ изъятия элемента (0..N-1).
        Валидация идёт до изменения _queue: при ошибке ни память, ни файл не тронуты."""
        if (not isinstance(old_index, int) or isinstance(old_index, bool)
                or not isinstance(new_index, int) or isinstance(new_index, bool)):
            raise ValueError(
                f"Индексы очереди должны быть целыми числами: old={old_index!r}, new={new_index!r}"
            )
        count = len(self._queue)
        if count == 0:
            raise ValueError("Очередь пуста — переставлять нечего")
        for index in (old_index, new_index):
            if not 0 <= index < count:
                raise ValueError(
                    f"Индекс {index} вне диапазона 0..{count - 1}: "
                    f"old={old_index}, new={new_index}"
                )
        if old_index == new_index:
            return  # перестановка в себя — save не нужен
        before = list(self._queue)
        item = self._queue.pop(old_index)
        self._queue.insert(new_index, item)
        if self._queue == before:
            return  # на разных позициях одинаковые id — видимого изменения нет, файл не трогаем
        self.save()

    def move_to_queue_end(self, track_id: str) -> None:
        """«Добавить в Очередь»: убирает ВСЕ вхождения id и добавляет id ровно один раз в конец.
        Воспроизведение не запускает и о нём не знает: очередь — только порядок ссылок."""
        if not isinstance(track_id, str) or self.get(track_id) is None:
            raise KeyError(track_id)
        new_queue = [queued_id for queued_id in self._queue if queued_id != track_id]
        new_queue.append(track_id)
        if new_queue == self._queue:
            return  # трек уже единственным вхождением в конце — содержимое не изменилось
        self._queue = new_queue
        self.save()

    def remove_from_queue(self, index: int) -> str:
        """Удаляет ОДНО вхождение очереди по индексу (дубликаты id допустимы) и сохраняет файл.
        Возвращает id удалённой записи. Неверный индекс или пустая очередь — ValueError,
        файл в этом случае не трогается."""
        if not isinstance(index, int) or isinstance(index, bool):
            raise ValueError(f"Индекс очереди должен быть целым числом: {index!r}")
        if not self._queue:
            raise ValueError("Очередь пуста — удалять нечего")
        if not 0 <= index < len(self._queue):
            raise ValueError(f"Индекс {index} вне диапазона 0..{len(self._queue) - 1}")
        removed_id = self._queue.pop(index)
        self.save()
        return removed_id

    def remove_queue_indices(self, indices: list[int]) -> list[str]:
        """Пакетно удаляет НЕСКОЛЬКО строк очереди по индексам и сохраняет файл ОДИН раз.

        Дубликаты id в очереди допустимы: работаем позициями, а не id, поэтому одинаковые
        id в разных строках удаляются независимо. Возвращает id удалённых записей в порядке
        возрастания СТАРЫХ индексов. Пустой список, не-int/bool, дубликат индекса или выход
        за диапазон 0..len(queue)-1 — ValueError до любой мутации (файл не трогается).
        """
        if not isinstance(indices, list) or not indices:
            raise ValueError(f"Индексы очереди должны быть непустым list: {indices!r}")
        count = len(self._queue)
        if count == 0:
            raise ValueError("Очередь пуста — удалять нечего")
        selected: set[int] = set()
        for index in indices:
            if not isinstance(index, int) or isinstance(index, bool):
                raise ValueError(f"Индекс очереди должен быть целым числом: {index!r}")
            if index in selected:
                raise ValueError(f"Дубликат индекса очереди: {index}")
            if not 0 <= index < count:
                raise ValueError(f"Индекс {index} вне диапазона 0..{count - 1}")
            selected.add(index)
        removed = sorted(selected)
        removed_ids = [self._queue[index] for index in removed]
        self._queue = [
            track_id for index, track_id in enumerate(self._queue) if index not in selected
        ]
        self.save()
        return removed_ids

    def move_queue_indices(self, indices: list[int], target_index: int) -> bool:
        """Переносит несколько строк очереди одним непрерывным блоком.

        Дубликаты id в очереди допустимы, поэтому работаем ИНДЕКСАМИ, а не id: порядок
        внутри блока — возрастание старых индексов, относительный порядок записей
        сохраняется. target_index — позиция вставки в списке, из которого блок уже изъят
        (0..N-len(indices)). True — очередь реально изменилась и файл сохранён ОДИН раз;
        False — итоговый список совпал с текущим, save() не вызывался. Треки, секции,
        позиции и теги не затрагиваются; валидация идёт до изменения _queue.
        """
        if not isinstance(indices, list) or not indices:
            raise ValueError(f"Индексы очереди должны быть непустым list: {indices!r}")
        count = len(self._queue)
        if count == 0:
            raise ValueError("Очередь пуста — переставлять нечего")
        selected: set[int] = set()
        for index in indices:
            if not isinstance(index, int) or isinstance(index, bool):
                raise ValueError(f"Индекс очереди должен быть целым числом: {index!r}")
            if index in selected:
                raise ValueError(f"Дубликат индекса очереди: {index}")
            if not 0 <= index < count:
                raise ValueError(f"Индекс {index} вне диапазона 0..{count - 1}")
            selected.add(index)
        if not isinstance(target_index, int) or isinstance(target_index, bool):
            raise ValueError(f"Целевая позиция должна быть целым числом: {target_index!r}")
        if not 0 <= target_index <= count - len(selected):
            raise ValueError(
                f"Целевая позиция {target_index} вне диапазона 0..{count - len(selected)}"
            )
        current = list(self._queue)
        moving = [current[index] for index in sorted(selected)]
        remaining = [track_id for index, track_id in enumerate(current) if index not in selected]
        candidate = remaining[:target_index] + moving + remaining[target_index:]
        if candidate == current:
            return False  # состав и порядок не изменились — файл не трогаем
        self._queue = candidate
        self.save()
        return True

    def _validate_queue_anchor(self, anchor_index: int | None) -> int | None:
        """Проверяет якорь вставки/перемещения: None либо int (не bool) в 0..len-1.

        Общая проверка для insert_after_queue_index/move_queue_indices_after: пустая
        очередь не допускает никакого якоря (диапазон 0..-1 пуст), None при пустой
        очереди — законный «в начало». ValueError — до любой мутации.
        """
        if anchor_index is None:
            return None
        if not isinstance(anchor_index, int) or isinstance(anchor_index, bool):
            raise ValueError(f"Якорь очереди должен быть целым числом: {anchor_index!r}")
        if not 0 <= anchor_index < len(self._queue):
            raise ValueError(
                f"Якорь {anchor_index} вне диапазона 0..{len(self._queue) - 1}"
            )
        return anchor_index

    def insert_after_queue_index(
        self, track_ids: list[str], anchor_index: int | None
    ) -> tuple[bool, int | None]:
        """Вставляет блок id сразу ПОСЛЕ позиции anchor_index (None — в начало очереди).

        Добавление по id: КАЖДЫЙ id блока сначала убирается из очереди целиком (все
        вхождения), затем блок вставляется ровно один раз — состав вхождений
        однозначен. Воспроизведение не трогается: меняются только ссылки _queue.

        Возвращает (изменилось, новый_индекс_якоря). новый_индекс_якоря — позиция
        ТОГО ЖЕ вхождения-якоря после операции (позиция в списке, из которого блок уже
        изъят; вставка идёт сразу за ним, поэтому его индекс не сдвигается); None —
        якоря не было. При изменилось=False второй элемент равен входному anchor_index
        (в т.ч. None), save() не вызывался.

        Валидация до мутации: track_ids — непустой list непустых str без дубликатов,
        каждый id существует в библиотеке (ValueError/KeyError); anchor_index — None
        либо int (не bool) в 0..len(queue)-1; якорь не может входить в track_ids
        (его удаление сдвинуло бы точку вставки) — ValueError. Один save() на реальное
        изменение.
        """
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        selected: set[str] = set()
        for track_id in track_ids:
            if not isinstance(track_id, str) or not track_id:
                raise ValueError(
                    f"Идентификатор трека должен быть непустой строкой: {track_id!r}"
                )
            if track_id in selected:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            selected.add(track_id)
            self._get_or_raise(track_id)  # KeyError на отсутствующий
        anchor = self._validate_queue_anchor(anchor_index)
        if anchor is not None and self._queue[anchor] in selected:
            raise ValueError("Активная (якорная) запись не может входить в блок")
        before = list(self._queue)
        # пары «старый индекс, id» для всех записей, которые остаются после изъятия
        entries = [
            (index, queued_id)
            for index, queued_id in enumerate(before)
            if queued_id not in selected
        ]
        if anchor is None:
            insert_at = 0
            new_anchor: int | None = None
        else:
            anchor_pos = next(
                position
                for position, (old_index, _queued_id) in enumerate(entries)
                if old_index == anchor
            )
            insert_at = anchor_pos + 1
            new_anchor = anchor_pos
        candidate = (
            [queued_id for _index, queued_id in entries[:insert_at]]
            + list(track_ids)
            + [queued_id for _index, queued_id in entries[insert_at:]]
        )
        if candidate == before:
            return (False, anchor)
        self._queue = candidate
        self.save()
        return (True, new_anchor)

    def move_queue_indices_after(
        self, indices: list[int], anchor_index: int | None
    ) -> tuple[bool, int | None]:
        """Переносит строки очереди на позиции indices сразу ПОСЛЕ anchor_index.

        Дубликаты id в очереди допустимы, поэтому работаем ИНДЕКСАМИ (позициями), а
        не id: число вхождений каждого id не меняется. Относительный порядок
        перемещаемых строк сохраняется (возрастание старых индексов), блок встаёт
        сразу за якорем. None — вставка в начало очереди.

        Возвращает (изменилось, новый_индекс_якоря): позиция того же вхождения-якоря
        после операции (вставка идёт сразу за ним, индекс не сдвигается); None — якоря
        не было. При изменилось=False второй элемент равен входному anchor_index,
        save() не вызывался. Воспроизведение не трогается.

        Валидация до мутации: indices — непустой list целых (не bool) без дубликатов,
        каждый в 0..len(queue)-1; anchor_index — None либо int (не bool) в диапазоне;
        якорь не может входить в indices — ValueError. Один save() на изменение.
        """
        if not isinstance(indices, list) or not indices:
            raise ValueError(f"Индексы очереди должны быть непустым list: {indices!r}")
        count = len(self._queue)
        selected: set[int] = set()
        for index in indices:
            if not isinstance(index, int) or isinstance(index, bool):
                raise ValueError(f"Индекс очереди должен быть целым числом: {index!r}")
            if index in selected:
                raise ValueError(f"Дубликат индекса очереди: {index}")
            if not 0 <= index < count:
                raise ValueError(f"Индекс {index} вне диапазона 0..{count - 1}")
            selected.add(index)
        anchor = self._validate_queue_anchor(anchor_index)
        if anchor is not None and anchor in selected:
            raise ValueError("Активная (якорная) запись не может перемещаться")
        before = list(self._queue)
        # остающиеся записи — пары «старый индекс, id»; перемещаемые — по возрастанию
        entries = [
            (index, queued_id)
            for index, queued_id in enumerate(before)
            if index not in selected
        ]
        moved = [before[index] for index in sorted(selected)]
        if anchor is None:
            insert_at = 0
            new_anchor: int | None = None
        else:
            # позиция якоря в списке, из которого блок уже изъят
            anchor_pos = sum(
                1 for old_index, _queued_id in entries if old_index < anchor
            )
            insert_at = anchor_pos + 1
            new_anchor = anchor_pos
        candidate = (
            [queued_id for _index, queued_id in entries[:insert_at]]
            + moved
            + [queued_id for _index, queued_id in entries[insert_at:]]
        )
        if candidate == before:
            return (False, anchor)
        self._queue = candidate
        self.save()
        return (True, new_anchor)

    # --- Ручная сортировка внутри тега/No Tag (публичный API) ---

    def is_manual_sort(self, key: str) -> bool:
        """Включена ли ручная сортировка секции key. Не бросает: не-str/пустая → False."""
        return isinstance(key, str) and bool(key) and key in self._manual_sort

    def manual_sort_keys(self) -> list[str]:
        """Копия списка включённых ручных секций (для экспорта Orders v3)."""
        return list(self._manual_sort)

    def set_manual_sort(self, key: str, enabled: bool) -> bool:
        """Включает/выключает ручную сортировку внутри тега/No Tag.

        Включение канонизирует позиции участников 0..N-1 в их текущем порядке, выключение
        стирает позиции ключа. True — состояние изменилось и файл сохранён ОДИН раз; False —
        состояние то же, save() не вызывался. position/all_position/секции/теги/очередь
        не меняются никогда. Непустая str + bool, иначе ValueError.
        """
        if not isinstance(key, str) or not key:
            raise ValueError(f"Имя секции должно быть непустой строкой: {key!r}")
        if not isinstance(enabled, bool):
            raise ValueError(f"Флаг ручной сортировки должен быть bool: {enabled!r}")
        if self.is_manual_sort(key) == enabled:
            return False  # состояние не меняется — файл не трогаем
        if enabled:
            self._renumber_manual(key, self._manual_members(key))
            self._manual_sort.append(key)
        else:
            self._manual_sort.remove(key)
            self._clear_manual_positions(key)
        self.save()
        return True

    def tracks_for_tag(self, key: str) -> list[TrackRecord]:
        """Треки вкладки тега/No Tag: участники СТРОГО секции 'all'.

        Режим выключен — глобальный порядок _tracks (прежнее поведение вкладки).
        Включён — стабильная сортировка по (0, position, глобальный индекс); участники без
        позиции уходят в конец: (1, 0, глобальный индекс). Позиции не мутируются.
        """
        if not isinstance(key, str) or not key:
            raise ValueError(f"Имя секции должно быть непустой строкой: {key!r}")
        members = self._manual_members(key)
        if not self.is_manual_sort(key):
            return members
        ordered: list[tuple[tuple[int, int, int], TrackRecord]] = []
        for index, track in enumerate(members):
            position = self._manual_position(track, key)
            sort_key = (1, 0, index) if position is None else (0, position, index)
            ordered.append((sort_key, track))
        ordered.sort(key=lambda pair: pair[0])
        return [track for _sort_key, track in ordered]

    def move_manual_tracks(self, key: str, track_ids: list[str], target_index: int) -> bool:
        """Переносит блок участников внутри ручного порядка секции key.

        Порядок внутри блока — текущий порядок tracks_for_tag (не порядок track_ids).
        target_index — позиция вставки в списке ПОСЛЕ изъятия блока
        (0..len(remaining)). True — порядок изменился и файл сохранён ОДИН раз;
        False — итоговый порядок совпал, save() не вызывался. Все ошибки (не включён,
        не участник, дубликат, выход за диапазон) — ValueError ДО любой мутации.
        position/all_position/секции/теги/очередь не меняются: порядок живёт только
        в tag_positions/no_tag_position.
        """
        if not self.is_manual_sort(key):
            raise ValueError(f"Ручная сортировка не включена: {key!r}")
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        moving_ids: set[str] = set()
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in moving_ids:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            moving_ids.add(track_id)
        current = self.tracks_for_tag(key)
        moving = [track for track in current if track.id in moving_ids]
        if len(moving) != len(moving_ids):
            raise ValueError("Не все треки блока являются участниками ручной секции")
        remaining = [track for track in current if track.id not in moving_ids]
        if not isinstance(target_index, int) or isinstance(target_index, bool):
            raise ValueError(f"Целевая позиция должна быть целым числом: {target_index!r}")
        if not 0 <= target_index <= len(remaining):
            raise ValueError(
                f"Целевая позиция {target_index} вне диапазона 0..{len(remaining)}"
            )
        candidate = remaining[:target_index] + moving + remaining[target_index:]
        if [track.id for track in candidate] == [track.id for track in current]:
            return False  # порядок не изменился — файл не трогаем
        self._renumber_manual(key, candidate)
        self.save()
        return True

    # --- Изменения (каждый метод сам сохраняет файл) ---

    def add_track(self, path: Path, tags: list[str] | None = None, position: int | None = None) -> TrackRecord:
        """Добавляет файл трека в секцию 'all'; position=None — в конец, иначе вставка на позицию (кламп 0..N)."""
        source = Path(path)
        if not source.is_file():
            raise FileNotFoundError(f"Файл трека не найден: {source}")
        if self.find_by_path(source) is not None:
            raise ValueError(f"Трек уже добавлен: {source}")
        all_tracks = self._section_tracks("all")
        if position is None:
            insert_at = len(all_tracks)
        else:
            if not isinstance(position, int) or isinstance(position, bool):
                raise ValueError(f"Позиция должна быть целым числом или None: {position!r}")
            insert_at = max(0, min(position, len(all_tracks)))
        record = TrackRecord(
            id=uuid.uuid4().hex,
            path=normalize_path(source),
            section="all",
            position=insert_at,
            tags=_clean_tags(tags),
            new=True,   # только что добавленный с компьютера трек — новый для пользователя
        )
        for track in all_tracks[insert_at:]:
            track.position += 1  # освобождаем слот; финальную перенумерацию сделает _normalize_order
        self._tracks.append(record)
        self._normalize_order()
        self.save()
        return record

    def add_tracks(self, paths: list[Path]) -> list[TrackRecord]:
        """Пакетно добавляет записи в секцию 'all' по путям: один save() на всю пачку.

        Существование файла НЕ проверяется: путь из шаблона сортировки может указывать на
        отсутствующий файл — запись всё равно создаётся, а состояние «потерян» UI считает
        производным (`is_track_missing`), в JSON оно не пишется. Путь, уже найденный
        `find_by_path`, — пропуск, дубликат не создаётся. Каждая новая запись — `new=True`
        (как у `add_track`); импорт шаблона снимет флаг сам через `reorder(new_ids=...)`.
        `Tracks/` НЕ сканируется, `repair_missing_paths` не вызывается, очередь и
        `tags.json` не трогаются. Возвращает добавленные записи в порядке `paths`
        (пустой список — save() не было).
        """
        if not paths:
            return []
        added: list[TrackRecord] = []
        for source in paths:
            candidate = Path(source)
            if self.find_by_path(candidate) is not None:
                continue  # дубликат: такой путь уже есть в библиотеке
            record = TrackRecord(
                id=uuid.uuid4().hex,
                path=normalize_path(candidate),
                section="all",
                position=len(self._section_tracks("all")),  # временная, финал даст _normalize_order
                tags=[],
                title="",
                description="",
                hidden=False,
                new=True,
            )
            self._tracks.append(record)
            added.append(record)
        if not added:
            return added  # менять нечего — файл не трогаем
        self._normalize_order()
        self.save()
        return added

    def remove_track(self, track_id: str) -> None:
        """Удаляет трек, позиции в его секции перенумеровываются без дыр.
        Ссылки на удалённый id вычищаются из очереди (защита от висячей ссылки)."""
        self._get_or_raise(track_id)
        self._tracks = [track for track in self._tracks if track.id != track_id]
        self._queue = [queued_id for queued_id in self._queue if queued_id != track_id]
        self._normalize_order()
        self.save()

    def remove_tracks(self, track_ids: list[str]) -> int:
        """Пакетно удаляет треки из библиотеки одним save() (файлы на диске НЕ трогаются).

        Валидация до мутации: непустой list без дубликатов, каждый элемент — str, все id
        существуют (KeyError). Удалённые id вычищаются из очереди (как в remove_track),
        позиции секций перенумеровываются без дыр. Возвращает число удалённых треков.
        """
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        seen: set[str] = set()
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in seen:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            seen.add(track_id)
            self._get_or_raise(track_id)  # KeyError на отсутствующий
        self._tracks = [track for track in self._tracks if track.id not in seen]
        self._queue = [queued_id for queued_id in self._queue if queued_id not in seen]
        self._normalize_order()
        self.save()
        return len(track_ids)

    def move_to_section(self, track_id: str, section: str) -> None:
        """Переводит трек All ↔ Archive: в конец новой секции, старая перенумеровывается.
        Переход в Архив сбрасывает теги (инвариант шага 14: в Архиве трек без тегов)."""
        if section not in SECTIONS:
            raise ValueError(f"Неизвестная секция: {section!r}")
        track = self._get_or_raise(track_id)
        if track.section == section:
            return
        track.position = len(self._section_tracks(section))
        track.section = section
        if section == "archive":
            track.tags = []  # любой переход в Архив чистит теги (консистентность публичного API)
        track.tag_positions = {}      # при любом переходе ручные позиции не переносятся
        track.no_tag_position = None
        self._normalize_order()
        self.save()

    def archive_track(self, track_id: str) -> None:
        """Отправляет трек из All Tracks в конец Архива, запоминая его позицию в All Tracks.
        Теги сбрасываются: в Архиве трек без тегов (инвариант шага 14)."""
        track = self._get_or_raise(track_id)
        if track.section != "all":
            raise ValueError("В Архив можно отправить только трек из секции 'all'")
        archive_end = len(self._section_tracks("archive"))
        track.all_position = track.position   # место в All Tracks для будущего возврата
        track.section = "archive"
        track.tags = []                       # в Архиве трек без тегов
        track.position = archive_end          # в конец Архива
        track.new = False                     # архивация — осознанное действие, снимает «новизну»
        track.tag_positions = {}              # в Архиве ручных позиций быть не может
        track.no_tag_position = None
        self._normalize_order()               # закроет дыру в "all"
        self.save()

    def restore_track(self, track_id: str) -> None:
        """Возвращает трек из Архива в All Tracks на прежнее место (или в конец списка).
        Теги сбрасываются (защита от ручных правок JSON): трек возвращается только
        с вычисляемым NoTag."""
        track = self._get_or_raise(track_id)
        if track.section != "archive":
            raise ValueError("Вернуть в All Tracks можно только трек из секции 'archive'")
        all_count = len(self._section_tracks("all"))
        target = track.all_position if isinstance(track.all_position, int) else all_count
        index = min(target, all_count)
        others = self._section_tracks("all")  # новый список, восстанавливаемого трека там нет
        track.section = "all"
        track.all_position = None
        track.tags = []  # после возврата трек в "all" с пустыми tags — имеет только вычисляемый NoTag
        track.tag_positions = {}   # защита от ручных правок: возврат — в конец No Tag
        track.no_tag_position = None
        others.insert(index, track)
        for i, t in enumerate(others):
            t.position = i
        self._normalize_order()               # перенумерует Архив без трека
        self.save()

    def restore_tracks(self, track_ids: list[str]) -> bool:
        """Возвращает из Архива набор треков в All Tracks.

        Восстанавливаемые встают на свои прежние места (all_position, по возрастанию);
        без all_position — в конец All Tracks. Треки уже не в 'archive' пропускаются.
        tags=[] (инвариант 14). Один _normalize_order + один save().
        False — ни один трек не перемещён (все уже в 'all' / пустой список после фильтра).
        KeyError на отсутствующий id, ValueError на дубликат/не list.
        """
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        seen: set[str] = set()
        moving: list[TrackRecord] = []
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in seen:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            seen.add(track_id)
            track = self._get_or_raise(track_id)  # KeyError на отсутствующий
            if track.section == "archive":
                moving.append(track)
        if not moving:
            return False
        # Порядок восстановления: сначала по all_position (int), затем без него (в конец)
        ordered = sorted(
            moving,
            key=lambda t: (0, t.all_position) if isinstance(t.all_position, int) else (1, 0),
        )
        current_all = self._section_tracks("all")
        for track in ordered:
            target = track.all_position if isinstance(track.all_position, int) else len(current_all)
            index = min(max(0, target), len(current_all))
            track.section = "all"
            track.all_position = None
            track.tags = []
            track.tag_positions = {}   # защита от ручных правок: возврат — в конец No Tag
            track.no_tag_position = None
            current_all.insert(index, track)
        for index, track in enumerate(current_all):
            track.position = index
        self._normalize_order()
        self.save()
        return True


    def set_position(self, track_id: str, new_position: int) -> None:
        """Перемещает трек внутри его секции на позицию new_position (0..N-1)."""
        track = self._get_or_raise(track_id)
        section_tracks = self._section_tracks(track.section)
        if not isinstance(new_position, int) or isinstance(new_position, bool):
            raise ValueError(f"Позиция должна быть целым числом: {new_position!r}")
        if not 0 <= new_position < len(section_tracks):
            raise ValueError(
                f"Позиция {new_position} вне диапазона 0..{len(section_tracks) - 1}"
            )
        ordered = [item for item in section_tracks if item is not track]
        ordered.insert(new_position, track)
        for index, item in enumerate(ordered):
            item.position = index
        self._normalize_order()
        self.save()

    def move_tracks(self, track_ids: list[str], target_position: int) -> bool:
        """Переносит несколько треков одной секции одним непрерывным блоком.

        Порядок внутри блока — текущий порядок секции, независимо от порядка track_ids.
        target_position — позиция вставки в списке, из которого блок уже изъят
        (0..len(section_tracks) - len(track_ids)). True — порядок реально изменился и файл
        сохранён ОДИН раз; False — итоговый порядок совпал с текущим, save() не вызывался.
        Теги, секции, all_position и очередь не меняются.
        """
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        moving_ids: set[str] = set()
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in moving_ids:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            moving_ids.add(track_id)
        section = self._get_or_raise(track_ids[0]).section  # KeyError на отсутствующий трек
        for track_id in track_ids[1:]:
            if self._get_or_raise(track_id).section != section:
                raise ValueError("Все треки блока обязаны быть в одной секции")
        current = self._section_tracks(section)
        moving = [track for track in current if track.id in moving_ids]
        remaining = [track for track in current if track.id not in moving_ids]
        if len(moving) != len(track_ids):
            raise ValueError("Не все треки блока найдены в их секции")
        if not isinstance(target_position, int) or isinstance(target_position, bool):
            raise ValueError(f"Целевая позиция должна быть целым числом: {target_position!r}")
        if not 0 <= target_position <= len(remaining):
            raise ValueError(
                f"Целевая позиция {target_position} вне диапазона 0..{len(remaining)}"
            )
        candidate = remaining[:target_position] + moving + remaining[target_position:]
        if [track.id for track in candidate] == [track.id for track in current]:
            return False  # порядок не изменился — файл не трогаем
        for index, track in enumerate(candidate):
            track.position = index
        self._normalize_order()
        self.save()
        return True

    def set_tags(self, track_id: str, tags: list[str]) -> None:
        """Полностью заменяет список тегов трека.

        Ручные позиции снятых тегов удаляются; у трека с непустыми итоговыми tags обнуляется
        no_tag_position (в No Tag он больше не участник). Один save как раньше.
        """
        track = self._get_or_raise(track_id)
        track.tags = _clean_tags(tags)
        track.tag_positions = {
            key: value for key, value in track.tag_positions.items() if key in track.tags
        }
        if track.tags:
            track.no_tag_position = None
        self.save()

    def set_duration(self, track_id: str, duration_ms: int) -> None:
        """Кэширует длительность трека в мс (0 — неизвестна). Совпадение значения не пишет файл."""
        if not isinstance(duration_ms, int) or isinstance(duration_ms, bool) or duration_ms < 0:
            raise ValueError(f"Длительность должна быть целым неотрицательным числом: {duration_ms!r}")
        track = self._get_or_raise(track_id)
        if track.duration_ms == duration_ms:
            return
        track.duration_ms = duration_ms
        self.save()

    def set_title(self, track_id: str, title: str) -> None:
        """Задаёт кастомное название трека ("" — показывать имя файла). Совпадение не пишет файл."""
        if not isinstance(title, str):
            raise ValueError(f"Название должно быть строкой: {title!r}")
        track = self._get_or_raise(track_id)
        normalized = title.strip()
        if normalized == track.title:
            return
        track.title = normalized
        self.save()

    def set_description(self, track_id: str, description: str) -> None:
        """Задаёт описание трека. Совпадение значения не пишет файл."""
        if not isinstance(description, str):
            raise ValueError(f"Описание должно быть строкой: {description!r}")
        track = self._get_or_raise(track_id)
        normalized = description.strip()
        if normalized == track.description:
            return
        track.description = normalized
        self.save()

    def set_hidden(self, track_id: str, hidden: bool) -> None:
        """Скрывает/показывает трек в обычном All Tracks (флаг только в library.json).

        Секцию, позицию, теги, очередь и воспроизведение не трогает: скрытый трек
        остаётся в списке All Tracks и учитывается в футере. Совпадение значения
        не пишет файл, отсутствующий трек — KeyError до любой мутации.
        Скрытие всегда снимает флаг new («новизна» пропадает по осознанному действию);
        «Из Скрытых» (hidden=False) флаг new обратно НЕ ставит.
        """
        if not isinstance(hidden, bool):
            raise ValueError(f"Флаг скрытия должен быть bool: {hidden!r}")
        track = self._get_or_raise(track_id)
        clear_new = hidden and track.new   # скрытие всегда снимает «новизну»
        if track.hidden == hidden and not clear_new:
            return
        track.hidden = hidden
        if clear_new:
            track.new = False
        self.save()

    def set_hidden_many(self, track_ids: list[str], hidden: bool) -> bool:
        """hidden для набора треков. bool-валидация, KeyError на отсутствующий id.
        True — хоть один флаг реально изменился и файл сохранён ОДИН раз; False — без save().
        Дубликаты id в списке дедуплицируются. Скрытие (hidden=True) снимает флаг new;
        «Из Скрытых» (hidden=False) флаг new обратно НЕ ставит."""
        if not isinstance(hidden, bool):
            raise ValueError(f"Флаг скрытия должен быть bool: {hidden!r}")
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        seen: set[str] = set()
        hidden_to_change: list[TrackRecord] = []
        new_to_clear: list[TrackRecord] = []
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in seen:
                continue
            seen.add(track_id)
            track = self._get_or_raise(track_id)  # KeyError на отсутствующий
            if track.hidden != hidden:
                hidden_to_change.append(track)
            if hidden and track.new:
                new_to_clear.append(track)
        if not hidden_to_change and not new_to_clear:
            return False
        for track in hidden_to_change:
            track.hidden = hidden
        for track in new_to_clear:
            track.new = False
        self.save()
        return True

    def set_new_many(self, track_ids: list[str], new: bool) -> bool:
        """Ставит флаг new для набора треков. bool-валидация, KeyError на отсутствующий id.
        True — хоть один флаг реально изменился и файл сохранён ОДИН раз; False — без save().
        Дубликаты id в списке дедуплицируются."""
        if not isinstance(new, bool):
            raise ValueError(f"Флаг new должен быть bool: {new!r}")
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        seen: set[str] = set()
        to_change: list[TrackRecord] = []
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in seen:
                continue
            seen.add(track_id)
            track = self._get_or_raise(track_id)
            if track.new != new:
                to_change.append(track)
        if not to_change:
            return False
        for track in to_change:
            track.new = new
        self.save()
        return True

    def archive_tracks(self, track_ids: list[str]) -> bool:
        """Архивирует набор треков из 'all' в конец Архива в порядке track_ids
        (визуальный порядок выделения). all_position = позиция на момент старта батча
        (снимок до _normalize_order), tags=[]. Треки уже из 'archive' пропускаются.
        Один _normalize_order + один save(). False — ни один трек не перемещён."""
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        seen: set[str] = set()
        moving: list[TrackRecord] = []
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in seen:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            seen.add(track_id)
            track = self._get_or_raise(track_id)  # KeyError на отсутствующий
            if track.section == "all":
                moving.append(track)
        if not moving:
            return False
        archive_count = len(self._section_tracks("archive"))
        for offset, track in enumerate(moving):
            track.all_position = track.position  # snapshot до _normalize_order
            track.section = "archive"
            track.tags = []
            track.position = archive_count + offset
            track.new = False                     # архивация снимает «новизну»
            track.tag_positions = {}              # в Архиве ручных позиций быть не может
            track.no_tag_position = None
        self._normalize_order()
        self.save()
        return True

    def move_to_queue_end_many(self, track_ids: list[str]) -> bool:
        """Убирает ВСЕ вхождения каждого id из очереди и дописывает id по одному разу
        в конец в порядке track_ids. Один save(). False — очередь не изменилась.
        KeyError на отсутствующий id, ValueError на дубликат в track_ids/не list."""
        if not isinstance(track_ids, list) or not track_ids:
            raise ValueError(f"Список треков должен быть непустым list: {track_ids!r}")
        seen: set[str] = set()
        for track_id in track_ids:
            if not isinstance(track_id, str):
                raise ValueError(f"Идентификатор трека должен быть строкой: {track_id!r}")
            if track_id in seen:
                raise ValueError(f"Дубликат трека в блоке: {track_id}")
            seen.add(track_id)
            self._get_or_raise(track_id)  # KeyError на отсутствующий
        removing = set(track_ids)
        new_queue = [qid for qid in self._queue if qid not in removing]
        new_queue.extend(track_ids)
        if new_queue == self._queue:
            return False
        self._queue = new_queue
        self.save()
        return True


    def remove_tag_from_all(self, tag_name: str) -> list[str]:
        """Каскад удаления тега: убирает ссылку из tags ВСЕХ треков (включая Архив).

        Ручное состояние тоже чистится: ключ уходит из tag_positions всех треков и из
        _manual_sort; у треков, ставших без тегов, обнуляется no_tag_position. Возвращает id
        треков, у которых изменились tags (прежний контракт); пустой список при неизменном
        tags. Файл пишется ОДИН раз и только если изменились tags, флаги или позиции.
        """
        if not isinstance(tag_name, str) or not tag_name:
            raise ValueError(f"Имя тега должно быть непустой строкой: {tag_name!r}")
        changed_ids: list[str] = []
        manual_changed = False
        if tag_name in self._manual_sort:
            self._manual_sort.remove(tag_name)
            manual_changed = True
        for track in self._tracks:
            if tag_name in track.tag_positions:
                del track.tag_positions[tag_name]
                manual_changed = True
            if tag_name in track.tags:
                track.tags = [tag for tag in track.tags if tag != tag_name]
                changed_ids.append(track.id)
                if not track.tags and track.no_tag_position is not None:
                    track.no_tag_position = None
                    manual_changed = True
        if changed_ids or manual_changed:
            self.save()
        return changed_ids


    def rename_tag_in_all(self, old_name: str, new_name: str) -> list[str]:
        """Каскад переименования тега: ссылки у треков и ручное состояние — на новое имя.

        TagsStore по-прежнему отвечает только за tags.json; здесь обновляется library.json:
        у треков old_name в tags заменяется на new_name (дубликаты схлопываются с
        сохранением первого вхождения), ключ old_name в tag_positions переносится на
        new_name (приоритет — у значения переименовываемого тега, старый ключ удаляется),
        в _manual_sort old_name заменяется на new_name с сохранением позиции (если new_name
        там уже был — остаётся его первое вхождение). Архив специально не трогается: у
        архивных треков тегов нет по инварианту. Очередь не трогается: она хранит id,
        а не имена тегов.

        Возвращает id треков, у которых РЕАЛЬНО изменился track.tags (прежний контракт
        remove_tag_from_all). Менялись только позиции/_manual_sort — результат [], но файл
        всё равно сохраняется. old_name == new_name — [] без save(). Непустые str
        обязательны, new_name == NO_TAG_NAME запрещён (ValueError) — валидация до мутации.
        Файл пишется ОДИН раз и только при реальном изменении.
        """
        if not isinstance(old_name, str) or not old_name:
            raise ValueError(f"Имя тега должно быть непустой строкой: {old_name!r}")
        if not isinstance(new_name, str) or not new_name:
            raise ValueError(f"Новое имя тега должно быть непустой строкой: {new_name!r}")
        if new_name == NO_TAG_NAME:
            raise ValueError(f"Имя {NO_TAG_NAME!r} занято системным тегом")
        if old_name == new_name:
            return []
        changed_ids: list[str] = []
        manual_changed = False
        if old_name in self._manual_sort:
            if new_name in self._manual_sort:
                self._manual_sort.remove(old_name)  # первое вхождение new_name авторитетно
            else:
                self._manual_sort[self._manual_sort.index(old_name)] = new_name
            manual_changed = True
        for track in self._tracks:
            if old_name in track.tags:
                renamed: list[str] = []
                for tag in track.tags:
                    replacement = new_name if tag == old_name else tag
                    if replacement not in renamed:  # дубликаты схлопываются, первый побеждает
                        renamed.append(replacement)
                if renamed != track.tags:
                    track.tags = renamed
                    changed_ids.append(track.id)
            if old_name in track.tag_positions:
                value = track.tag_positions.pop(old_name)
                # new_name мог быть в позициях аномально — значение переименовываемого важнее
                track.tag_positions[new_name] = value
                manual_changed = True
        if changed_ids or manual_changed:
            self.save()
        return changed_ids

    def reorder(
        self,
        assignments: list[tuple[str, str, int, list[str]]],
        *,
        new_ids: set[str] | None = None,
        metadata: dict[str, dict] | None = None,
        manual_state: dict | None = None,
    ) -> None:
        """Полная перестановка библиотеки одним сохранением (ядро импорта шаблонов сортировки).

        assignments — план для ВСЕХ треков: (track_id, section, position, tags). Покрытие строгое:
        каждый трек библиотеки ровно один раз, иначе ValueError. Позиции могут быть с дырами —
        финальную перенумеровку 0..N-1 делает _normalize_order. Трекам "archive" tags
        обнуляются (инвариант шага 14), all_position сбрасывается в None у всех.
        new_ids — необязательный набор id: этим трекам ставится new=True, всем остальным new=False.
        None (по умолчанию) — поле new не трогается (обратная совместимость).
        metadata — необязательный {track_id: fields}; fields — подмножество
        {"title": str, "description": str, "hidden": bool}. Отсутствующий в fields ключ = поле
        трека НЕ трогается (нужно для v1-файлов сортировки). Применяется ПОСЛЕ assignments и ДО
        new_ids: hidden меняется без побочных эффектов на new (в отличие от set_hidden);
        «новизной» управляет только new_ids. None (по умолчанию) — метаданные не трогаются.
        manual_state — None (путь v1/v2: ручное состояние НЕ трогается, работает прежняя
        гигиена) либо {"keys": [...], "positions": {track_id: {"tag_positions": {...},
        "no_tag_position": ...}}}: ПОЛНАЯ замена _manual_sort и ручных позиций (replace-
        семантика), затем канонизация 0..N-1 по каждому ключу. Валидация manual_state — ДО
        любой мутации: несуществующий track_id — KeyError, остальное — ValueError.
        Опечатка в имени поля/неверный тип — ValueError ДО любой мутации.
        """
        # 1) валидация всего плана ДО применения: сбой не должен оставлять полупереставленную
        #    библиотеку в памяти (save здесь ещё не вызывался, но объект-то общий)
        if len(assignments) != len(self._tracks):
            raise ValueError(
                f"План должен покрывать все треки библиотеки: "
                f"{len(assignments)} из {len(self._tracks)}"
            )
        seen_ids: set[str] = set()
        for track_id, section, position, _tags in assignments:
            self._get_or_raise(track_id)
            if track_id in seen_ids:
                raise ValueError(f"Дубликат трека в плане: {track_id}")
            seen_ids.add(track_id)
            if section not in SECTIONS:
                raise ValueError(f"Неизвестная секция: {section!r}")
            if not isinstance(position, int) or isinstance(position, bool):
                raise ValueError(f"Позиция должна быть целым числом: {position!r}")
        # 1b) валидация metadata ДО любой мутации: ключи — существующие id, значения — dict
        #     с подмножеством {title/description/hidden} и правильными типами
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise ValueError(
                    f"metadata должен быть dict, получено {type(metadata).__name__}"
                )
            allowed_fields = {"title", "description", "hidden"}
            for track_id, fields in metadata.items():
                if not isinstance(track_id, str):
                    raise ValueError(
                        f"Ключ metadata должен быть str-id: {track_id!r}"
                    )
                self._get_or_raise(track_id)  # KeyError на отсутствующий
                if not isinstance(fields, dict):
                    raise ValueError(
                        f"metadata[{track_id!r}] должен быть dict, "
                        f"получено {type(fields).__name__}"
                    )
                extra = set(fields) - allowed_fields
                if extra:
                    raise ValueError(
                        f"metadata[{track_id!r}]: неизвестные поля {sorted(extra)!r}"
                    )
                if "title" in fields and not isinstance(fields["title"], str):
                    raise ValueError(f"metadata[{track_id!r}]['title'] должен быть str")
                if "description" in fields and not isinstance(fields["description"], str):
                    raise ValueError(
                        f"metadata[{track_id!r}]['description'] должен быть str"
                    )
                if "hidden" in fields and not isinstance(fields["hidden"], bool):
                    raise ValueError(f"metadata[{track_id!r}]['hidden'] должен быть bool")
        # 1c) валидация manual_state ДО любой мутации (v3-импорт). keys — полная замена
        #     _manual_sort; positions — ручные позиции по id треков плана (только секции all)
        manual_keys: list[str] = []
        manual_positions: dict[str, dict] = {}
        if manual_state is not None:
            if not isinstance(manual_state, dict):
                raise ValueError(
                    f"manual_state должен быть dict, получено {type(manual_state).__name__}"
                )
            raw_keys = manual_state.get("keys")
            if not isinstance(raw_keys, list):
                raise ValueError("manual_state['keys'] должен быть list")
            for key in raw_keys:
                if not isinstance(key, str) or not key:
                    raise ValueError(
                        f"manual_state['keys']: непустая строка ожидается, получено {key!r}"
                    )
                if key in manual_keys:
                    raise ValueError(f"manual_state['keys']: дубликат {key!r}")
                manual_keys.append(key)
            raw_positions = manual_state.get("positions", {})
            if not isinstance(raw_positions, dict):
                raise ValueError("manual_state['positions'] должен быть dict")
            manual_positions = raw_positions
            planned: dict[str, tuple[str, list[str]]] = {
                track_id: (section, _clean_tags(tags) if section == "all" else [])
                for track_id, section, _position, tags in assignments
            }
            for track_id, entry in manual_positions.items():
                if not isinstance(track_id, str):
                    raise ValueError(
                        f"manual_state['positions']: ключ должен быть str-id: {track_id!r}"
                    )
                self._get_or_raise(track_id)  # KeyError на отсутствующий
                planned_section, planned_tags = planned[track_id]
                if planned_section != "all":
                    raise ValueError(
                        f"manual_state['positions'][{track_id!r}]: трек не в секции 'all'"
                    )
                if not isinstance(entry, dict):
                    raise ValueError(
                        f"manual_state['positions'][{track_id!r}] должен быть dict, "
                        f"получено {type(entry).__name__}"
                    )
                raw_tag_positions = entry.get("tag_positions", {})
                if not isinstance(raw_tag_positions, dict):
                    raise ValueError(
                        f"manual_state['positions'][{track_id!r}]['tag_positions'] "
                        "должен быть dict"
                    )
                for key, value in raw_tag_positions.items():
                    if not isinstance(key, str) or not key:
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}]: "
                            "ключ позиции не непустая строка"
                        )
                    if key not in manual_keys:
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}]: "
                            f"ключ {key!r} не входит в keys"
                        )
                    if key == NO_TAG_NAME:
                        if planned_tags:
                            raise ValueError(
                                f"manual_state['positions'][{track_id!r}]: "
                                "No Tag при непустых tags"
                            )
                    elif key not in planned_tags:
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}]: "
                            f"тег {key!r} не назначен треку"
                        )
                    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}][{key!r}]: "
                            "позиция должна быть целым неотрицательным числом"
                        )
                no_tag_position = entry.get("no_tag_position")
                if no_tag_position is not None:
                    if (
                        not isinstance(no_tag_position, int)
                        or isinstance(no_tag_position, bool)
                        or no_tag_position < 0
                    ):
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}]['no_tag_position']: "
                            "позиция должна быть целым неотрицательным числом или null"
                        )
                    if NO_TAG_NAME not in manual_keys:
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}]: "
                            "no_tag_position без No Tag в keys"
                        )
                    if planned_tags:
                        raise ValueError(
                            f"manual_state['positions'][{track_id!r}]: "
                            "no_tag_position при непустых tags"
                        )
        # 2) применение assignments
        for track_id, section, position, tags in assignments:
            track = self._get_or_raise(track_id)
            track.section = section
            track.position = position
            track.tags = _clean_tags(tags) if section == "all" else []
            track.all_position = None
        # 2a) применение metadata: title/description со strip() (как set_*), hidden — напрямую,
        #     БЕЗ побочных эффектов на new (управляется только new_ids)
        if metadata is not None:
            for track_id, fields in metadata.items():
                track = self._get_or_raise(track_id)
                if "title" in fields:
                    track.title = fields["title"].strip()
                if "description" in fields:
                    track.description = fields["description"].strip()
                if "hidden" in fields:
                    track.hidden = fields["hidden"]
        # 2b) флаг new: перечисленные — новые для пользователя, остальные — нет
        if new_ids is not None:
            for track in self._tracks:
                track.new = track.id in new_ids
        # 2c) ручное состояние: v3 — ПОЛНАЯ замена (replace), v1/v2 — прежняя гигиена
        if manual_state is not None:
            self._manual_sort = list(manual_keys)
            for track in self._tracks:
                track.tag_positions = {}
                track.no_tag_position = None
            for track_id, entry in manual_positions.items():
                track = self._get_or_raise(track_id)
                for key, value in entry.get("tag_positions", {}).items():
                    self._set_manual_position(track, key, value)
                no_tag_position = entry.get("no_tag_position")
                if no_tag_position is not None:
                    self._set_manual_position(track, NO_TAG_NAME, no_tag_position)
        else:
            # прежняя гигиена: у Архива позиций нет, у all — только теги из итоговых tags
            for track in self._tracks:
                if track.section != "all":
                    track.tag_positions = {}
                    track.no_tag_position = None
                    continue
                track.tag_positions = {
                    key: value
                    for key, value in track.tag_positions.items()
                    if key in track.tags
                }
                if track.tags:
                    track.no_tag_position = None
        # 3) перенумеровка позиций 0..N-1 в секциях. Она идёт ДО канонизации ручных позиций:
        #    при равных ручных позициях порядок задаёт (position, глобальный индекс) уже
        #    итоговой библиотеки, а не прежний порядок _tracks
        self._normalize_order()
        # 3a) канонические 0..N-1 внутри каждой включённой ручной секции v3-импорта
        if manual_state is not None:
            for key in self._manual_sort:
                self._renumber_manual(key, self.tracks_for_tag(key))
        # 4) одно сохранение на всю операцию
        self.save()
