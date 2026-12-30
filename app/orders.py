"""Шаблоны сортировки: слепок библиотеки и тегов, запись/чтение/применение JSON-файлов.

Только стандартная библиотека — модуль не зависит от GUI-фреймворка (как storage.py).
"""

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from app.paths import BASE_DIR
from app.storage import NO_TAG_NAME, SECTIONS, Library, TrackRecord
from app.tags_storage import TagRecord, TagsStore

log = logging.getLogger(__name__)

ORDER_SCHEMA_VERSION = 3
ORDERS_DIR: Path = BASE_DIR / "Orders"


class OrderFileError(Exception):
    """Файл шаблона не читается или не соответствует схеме."""


def snapshot_library(library: Library, tags_store: TagsStore) -> dict:
    """Слепок-КОПИЯ текущего состояния (library.json/tags.json не меняются):
    определения тегов tags() + имена секций с ручной сортировкой + все треки
    library.tracks() (уже all→archive, позиции 0..N-1).

    v3: корневой tag_manual_sort пишется ВСЕГДА (даже []), в запись трека попадают
    tag_positions (копия dict) и no_tag_position только если непусты/не None — компактность,
    отсутствие ключа означает «пусто». Порядок остальных полей прежний (v2).
    title/description/hidden — как в v2; new НЕ пишется (это UI-флаг «обводки нового»)."""
    return {
        "version": ORDER_SCHEMA_VERSION,
        "tags": [
            {"name": tag.name, "text_color": tag.text_color, "bg_color": tag.bg_color}
            for tag in tags_store.tags()
        ],
        "tag_manual_sort": library.manual_sort_keys(),
        "tracks": [
            {
                "path": track.path,
                "section": track.section,
                "position": track.position,
                "tags": list(track.tags),
                "title": track.title,
                "description": track.description,
                "hidden": track.hidden,
                **(
                    {"tag_positions": dict(track.tag_positions)}
                    if track.tag_positions
                    else {}
                ),
                **(
                    {"no_tag_position": track.no_tag_position}
                    if track.no_tag_position is not None
                    else {}
                ),
            }
            for track in library.tracks()
        ],
    }



def write_order_file(template: dict, folder: Path) -> Path:
    """Пишет <folder>/order-ГГГГММДД-ЧЧММСС.json атомарно (tmp + os.replace, utf-8,
    ensure_ascii=False, indent=2 — как Library.save). folder.mkdir(exist_ok=True)
    подстраховкой. OSError уходит наружу. Возвращает путь созданного файла."""
    folder.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"order-{stamp}.json"
    tmp_path = path.with_name(path.name + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as file:
        json.dump(template, file, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)
    return path


def read_order_file(path: Path) -> dict:
    """Читает utf-8-sig и валидирует; любая проблема — OrderFileError с понятным текстом.
    Поддерживаются схемы v1, v2 и v3. В v2 у треков могут быть необязательные
    title/description/hidden; в v3 дополнительно корневой tag_manual_sort и у трека
    необязательные tag_positions/no_tag_position. Отсутствие поля — норма и для v1, и для v2,
    и для v3 (устойчивость к ручной правке); если поле присутствует — тип проверяется
    (str/str/bool; для v3: list непустых str, dict непустых str → int ≥ 0, int ≥ 0 | null),
    None трактуется как «поля нет». В v1/v2 новые поля НЕ читаются и НЕ валидируются.
    «No Tag» в определениях/тегах треков — НЕ ошибка: молча отбрасывается при apply.
    Дубль имени тега — не ошибка (первое вхождение, как TagsStore.load)."""
    try:
        with open(path, encoding="utf-8-sig") as file:
            data = json.load(file)
    except OSError as exc:
        raise OrderFileError(f"файл не читается: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise OrderFileError(f"файл не является корректным JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise OrderFileError("корень файла не объект")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version not in (1, 2, 3):
        raise OrderFileError(f"версия схемы не поддерживается: {version!r}")
    tags = data.get("tags")
    if not isinstance(tags, list):
        raise OrderFileError("tags не список")
    tracks = data.get("tracks")
    if not isinstance(tracks, list):
        raise OrderFileError("tracks не список")
    for item in tags:
        if not isinstance(item, dict):
            raise OrderFileError("элемент tags не объект")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise OrderFileError(f"у тега нет непустого имени: {item!r}")
        for color_key in ("text_color", "bg_color"):
            color = item.get(color_key)
            if color is not None and not isinstance(color, str):
                raise OrderFileError(f"тег {name!r}: {color_key} не строка")
    if version == 3 and "tag_manual_sort" in data:
        raw_manual_sort = data["tag_manual_sort"]
        if not isinstance(raw_manual_sort, list):
            raise OrderFileError("tag_manual_sort не список")
        for name in raw_manual_sort:
            if not isinstance(name, str) or not name:
                raise OrderFileError(
                    f"tag_manual_sort: непустая строка ожидается, получено {name!r}"
                )
    seen_paths: set[str] = set()
    for item in tracks:
        if not isinstance(item, dict):
            raise OrderFileError("элемент tracks не объект")
        track_path = item.get("path")
        if not isinstance(track_path, str) or not track_path:
            raise OrderFileError(f"у трека нет непустого path: {item!r}")
        if track_path in seen_paths:
            raise OrderFileError(f"дубликат пути трека — порядок неоднозначен: {track_path}")
        seen_paths.add(track_path)
        section = item.get("section")
        if section not in SECTIONS:
            raise OrderFileError(f"трек {track_path!r}: неизвестная секция {section!r}")
        position = item.get("position")
        if not isinstance(position, int) or isinstance(position, bool):
            raise OrderFileError(f"трек {track_path!r}: position не целое число")
        entry_tags = item.get("tags")
        if not isinstance(entry_tags, list) or any(
            not isinstance(tag, str) or not tag for tag in entry_tags
        ):
            raise OrderFileError(f"трек {track_path!r}: tags не список непустых строк")
        # v2: необязательные метаданные. None = поля нет; иначе строгая проверка типа.
        title = item.get("title")
        if title is not None and not isinstance(title, str):
            raise OrderFileError(f"трек {track_path!r}: title не строка")
        description = item.get("description")
        if description is not None and not isinstance(description, str):
            raise OrderFileError(f"трек {track_path!r}: description не строка")
        hidden = item.get("hidden")
        if hidden is not None and not isinstance(hidden, bool):
            raise OrderFileError(f"трек {track_path!r}: hidden не булево значение")
        if version == 3:
            tag_positions = item.get("tag_positions")  # None = поля нет
            if tag_positions is not None:
                if not isinstance(tag_positions, dict):
                    raise OrderFileError(f"трек {track_path!r}: tag_positions не объект")
                for key, value in tag_positions.items():
                    if not isinstance(key, str) or not key:
                        raise OrderFileError(
                            f"трек {track_path!r}: tag_positions — ключ не непустая строка"
                        )
                    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                        raise OrderFileError(
                            f"трек {track_path!r}: tag_positions[{key!r}] "
                            "не целое неотрицательное число"
                        )
            no_tag_position = item.get("no_tag_position")  # None = поля нет
            if no_tag_position is not None and (
                not isinstance(no_tag_position, int)
                or isinstance(no_tag_position, bool)
                or no_tag_position < 0
            ):
                raise OrderFileError(
                    f"трек {track_path!r}: no_tag_position "
                    "не целое неотрицательное число и не null"
                )
    return data


def _entry_absolute_path(entry: dict) -> Path:
    """Абсолютный путь записи шаблона: путь трактуется РОВНО так, как записан в файле —
    абсолютный как есть, относительный от BASE_DIR (`BASE_DIR / entry["path"]`)."""
    stored = Path(entry["path"])
    return stored if stored.is_absolute() else BASE_DIR / stored


def apply_order(template: dict, library: Library, tags_store: TagsStore) -> None:
    """Применяет шаблон к библиотеке и хранилищу тегов.

    Сначала досоздаются отсутствующие теги и применяются цвета шаблона к СУЩЕСТВУЮЩИМ
    тегам (если в определении заданы оба цвета — text_color и bg_color — и оба являются
    непустыми строками; частичные цвета не применяются, новые теги без полной пары
    получают дефолтные), затем досоздаются отсутствующие ТРЕКИ (каждая запись шаблона, для
    пути которой в библиотеке нет трека, попадает в `Library.add_tracks` — один save).
    Существование файла при этом НЕ проверяется: отсутствующий по указанному пути трек всё
    равно появляется в списке и помечается потерянным (состояние производное, в JSON не
    пишется). После этого через Library.reorder одним сохранением
    расставляются секции/позиции/теги всех треков. Треки программы без упоминания — «новые»
    для пользователя: встают в НАЧАЛО своей секции в текущем порядке и получают new=True.
    Упомянутые встают ниже в порядке position из файла, досозданные приходят с new=True и
    здесь же его теряют (они упомянуты, значит `new_ids` их не содержит). Для v2-шаблонов
    из файла восстанавливаются title/description/hidden; отсутствие поля = не трогать
    текущее значение.
    Для v1 — эти поля не трогаются. Для v3 дополнительно применяется ручное состояние:
    tag_manual_sort заменяет список включённых секций ПОЛНОСТЬЮ, позиции берутся из файла
    и санитизируются (только включённые ключи, только назначенные треку теги, No Tag — при
    пустых tags, Архив — без позиций), треки без упоминания в файле получают пустые позиции
    (replace-семантика). Один reorder — один save() library.json. Для v1/v2 ручное состояние
    не трогается. Шаблон авторитетен: трек может переехать между
    all и archive. Ошибки чтения/применения (OSError, OrderFileError) обрабатываются
    в settings_window.py."""
    # 1) определения тегов шаблона (первое вхождение побеждает), без системного No Tag
    tag_defs: dict[str, dict] = {}
    for item in template["tags"]:
        name = item["name"]
        if name != NO_TAG_NAME and name not in tag_defs:
            tag_defs[name] = item
    # 2) имена тегов, на которые ссылаются треки шаблона, без системного No Tag
    referenced = [
        tag
        for entry in template["tracks"]
        for tag in entry["tags"]
        if tag != NO_TAG_NAME
    ]
    # 3) досоздаём отсутствующие теги и применяем цвета шаблона к УЖЕ СУЩЕСТВУЮЩИМ:
    #    порядок — первые вхождения tag_defs, затем referenced. Цвета авторитетны только
    #    если в определении заданы ОБА и оба — непустые строки: частичные/отсутствующие
    #    цвета существующий тег не трогают, а новый получает дефолтные.
    existing: dict[str, TagRecord] = {
        record.name: record for record in tags_store.tags()
    }
    for name in dict.fromkeys(list(tag_defs) + referenced):
        definition = tag_defs.get(name)
        record = existing.get(name)
        if record is None:
            tags_store.add_tag(name)  # дефолтные цвета
            record = next((tag for tag in tags_store.tags() if tag.name == name), None)
            if record is not None:
                existing[name] = record
        if record is None or definition is None:
            continue
        text_color = definition.get("text_color")
        bg_color = definition.get("bg_color")
        if not (
            isinstance(text_color, str) and text_color
            and isinstance(bg_color, str) and bg_color
        ):
            continue  # нет обоих цветов (или они пустые/None) — тег не трогаем
        if record.text_color != text_color or record.bg_color != bg_color:
            tags_store.set_tag_colors(name, text_color, bg_color)  # сохраняет файл сам
    # 4) досоздание отсутствующих треков: путь трактуется ровно так, как записан в шаблоне
    #    (абсолютный — как есть, относительный — от BASE_DIR), поиска по имени внутри Tracks/
    #    НЕТ — это не repair_missing_paths. Файл может отсутствовать: запись ВСЁ РАВНО
    #    создаётся и показывается в списке как «потерянная» (обводка — §5.66); в JSON это
    #    состояние не пишется. Дубликат (трек уже в библиотеке, в т.ч. записанный другим
    #    видом пути) не добавляется; Library.add_tracks делает один save() на пачку.
    candidates: list[Path] = []
    for entry in template["tracks"]:
        absolute_path = _entry_absolute_path(entry)
        if library.find_by_path(absolute_path) is not None:
            continue  # трек уже есть в программе
        candidates.append(absolute_path)
    if candidates:
        library.add_tracks(candidates)
    # 5) записи шаблона по секциям, stable-сортировка по position
    entries_all = sorted(
        (entry for entry in template["tracks"] if entry["section"] == "all"),
        key=lambda entry: entry["position"],
    )
    entries_archive = sorted(
        (entry for entry in template["tracks"] if entry["section"] == "archive"),
        key=lambda entry: entry["position"],
    )
    # 6) последовательности — по парам «запись шаблона + найденный TrackRecord»: запись без
    #    трека пропускается, повтор одного id отбрасывается с warning (первое вхождение
    #    авторитетно, иначе reorder получил бы дубликат id)
    seen_ids: set[str] = set()

    def _resolve(entries: list[dict]) -> list[tuple[dict, TrackRecord]]:
        pairs: list[tuple[dict, TrackRecord]] = []
        for entry in entries:
            track = library.find_by_path(_entry_absolute_path(entry))
            if track is None:
                continue  # записи нечего применять: ни файла, ни трека
            if track.id in seen_ids:
                log.warning(
                    "Трек %s упомянут в шаблоне несколько раз — повтор пропущен",
                    track.path,
                )
                continue
            seen_ids.add(track.id)
            pairs.append((entry, track))
        return pairs

    seq_all = _resolve(entries_all)
    seq_archive = _resolve(entries_archive)
    mentioned = {track.id for _, track in seq_all} | {track.id for _, track in seq_archive}
    tail_all = [track for track in library.tracks("all") if track.id not in mentioned]
    tail_archive = [track for track in library.tracks("archive") if track.id not in mentioned]
    # 7) план перестановки: «новые» (не упомянутые) — в НАЧАЛО своей секции в текущем порядке
    #    библиотеки; упомянутые — ниже в порядке position из файла. Позиции без дыр и дублей;
    #    системный No Tag в tags не хранится; архивным теги можно передавать как есть — reorder
    #    их обнулит
    assignments: list[tuple[str, str, int, list[str]]] = []
    for index, track in enumerate(tail_all):
        assignments.append((track.id, "all", index, track.tags))
    all_offset = len(tail_all)
    for index, (entry, track) in enumerate(seq_all):
        tags = [tag for tag in entry["tags"] if tag != NO_TAG_NAME]
        assignments.append((track.id, "all", all_offset + index, tags))
    for index, track in enumerate(tail_archive):
        assignments.append((track.id, "archive", index, track.tags))
    archive_offset = len(tail_archive)
    for index, (entry, track) in enumerate(seq_archive):
        assignments.append((track.id, "archive", archive_offset + index, entry["tags"]))
    # 7b) метаданные — только для упомянутых в файле; отсутствие (или None) поля = не трогать
    metadata: dict[str, dict] = {}
    for entry, track in seq_all + seq_archive:
        fields: dict = {}
        if entry.get("title") is not None:
            fields["title"] = entry["title"]
        if entry.get("description") is not None:
            fields["description"] = entry["description"]
        if entry.get("hidden") is not None:
            fields["hidden"] = entry["hidden"]
        if fields:
            metadata[track.id] = fields
    # 7c) ручное состояние — ТОЛЬКО для v3 (v1/v2 его не трогают вообще)
    manual_state: dict | None = None
    if template.get("version") == 3:
        known: set[str] = {NO_TAG_NAME}
        known.update(tag_defs)    # имена из template["tags"] (без системного No Tag)
        known.update(referenced)  # имена, на которые ссылаются треки шаблона
        keys: list[str] = []
        for name in template.get("tag_manual_sort") or []:
            if isinstance(name, str) and name and name in known and name not in keys:
                keys.append(name)  # дубли и неизвестные имена молча отброшены
        positions: dict[str, dict] = {}
        for entry, track in seq_all:  # только найденные в библиотеке записи секции all
            if entry["section"] != "all":
                continue  # из Архива позиции не переносим
            entry_tags = [tag for tag in entry["tags"] if tag != NO_TAG_NAME]
            tag_positions: dict[str, int] = {}
            for key, value in (entry.get("tag_positions") or {}).items():
                if key in keys and key in entry_tags:
                    tag_positions[key] = value
            no_tag_position = entry.get("no_tag_position")
            if not (no_tag_position is not None and NO_TAG_NAME in keys and not entry_tags):
                no_tag_position = None
            if tag_positions or no_tag_position is not None:
                positions[track.id] = {
                    "tag_positions": tag_positions,
                    "no_tag_position": no_tag_position,
                }
        manual_state = {"keys": keys, "positions": positions}
    # 8) применение: треки, оставшиеся в хвосте (не упомянуты шаблоном), — новые для пользователя
    new_ids = {track.id for track in tail_all} | {track.id for track in tail_archive}
    library.reorder(
        assignments,
        new_ids=new_ids,
        metadata=metadata or None,
        manual_state=manual_state,
    )