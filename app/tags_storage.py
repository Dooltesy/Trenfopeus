"""Постоянное JSON-хранилище глобальных тегов (tags.json).

Только стандартная библиотека — модуль не зависит от GUI-фреймворка.
"""

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.storage import NO_TAG_NAME

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
DEFAULT_TAG_TEXT_COLOR = "#000000"   # чёрный текст
DEFAULT_TAG_BG_COLOR = "#ffffff"     # белый фон


@dataclass
class TagRecord:
    """Один тег: имя плюс цвета текста и фона (формат "#RRGGBB")."""

    name: str
    text_color: str   # "#RRGGBB", сейчас всегда дефолт
    bg_color: str     # "#RRGGBB", сейчас всегда дефолт


class TagsStore:
    """Список глобальных тегов с автосохранением в JSON-файл."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._tags: list[TagRecord] = []

    # --- Загрузка и сохранение ---

    def load(self) -> None:
        """Загружает теги и никогда не бросает исключений.

        Файла нет — пустой список без создания файла; схема v1 (массив строк)
        мигрирует в v2 с дефолтными цветами и файл сразу перезаписывается;
        повреждён — переименовывается в tags.corrupt-<штамп>.json,
        начинается пустой список.
        """
        if not self.path.exists():
            return
        try:
            # utf-8-sig терпит BOM после правки файла блокнотом
            with open(self.path, encoding="utf-8-sig") as file:
                data = json.load(file)
            if not isinstance(data, dict):
                raise ValueError("корень файла не объект")
            version = data.get("version")
            if isinstance(version, bool) or not isinstance(version, int) or version not in (1, 2):
                raise ValueError("неизвестная версия схемы")
            raw_tags = data.get("tags")
            if not isinstance(raw_tags, list):
                raise ValueError("tags не список")
            records: list[TagRecord] = []
            if version == 1:
                if any(not isinstance(tag, str) for tag in raw_tags):
                    raise ValueError("элемент tags не строка")
                for name in raw_tags:
                    records.append(
                        TagRecord(
                            name=name,
                            text_color=DEFAULT_TAG_TEXT_COLOR,
                            bg_color=DEFAULT_TAG_BG_COLOR,
                        )
                    )
            else:
                for tag in raw_tags:
                    if not isinstance(tag, dict):
                        raise ValueError("элемент tags не объект")
                    name = tag.get("name")
                    text_color = tag.get("text_color")
                    bg_color = tag.get("bg_color")
                    if not (
                        isinstance(name, str) and name
                        and isinstance(text_color, str) and text_color
                        and isinstance(bg_color, str) and bg_color
                    ):
                        raise ValueError("запись тега неполна")
                    records.append(TagRecord(name=name, text_color=text_color, bg_color=bg_color))
        except (OSError, ValueError):
            # ValueError покрывает json.JSONDecodeError и UnicodeDecodeError
            self._tags = []
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = self.path.with_name(f"{self.path.stem}.corrupt-{stamp}{self.path.suffix}")
            try:
                os.replace(self.path, backup_path)
            except OSError:
                log.warning(
                    "Не удалось переименовать повреждённый файл тегов %s, начат пустой список",
                    self.path.name,
                )
                return
            log.warning(
                "Файл тегов повреждён, переименован в %s, начат пустой список",
                backup_path.name,
            )
            return
        # дубликаты имён схлопываются, порядок первых вхождений сохраняется
        seen: set[str] = set()
        self._tags = []
        for record in records:
            if record.name in seen:
                continue
            seen.add(record.name)
            self._tags.append(record)
        if version == 1:
            # миграция: файл сразу перезаписывается в v2; load не имеет права бросать
            try:
                self.save()
            except OSError:
                log.warning("Не удалось перезаписать tags.json в схему v2 после миграции")

    def save(self) -> None:
        """Атомарная запись: сначала tags.json.tmp, затем os.replace поверх старого."""
        payload = {
            "version": SCHEMA_VERSION,
            "tags": [
                {
                    "name": record.name,
                    "text_color": record.text_color,
                    "bg_color": record.bg_color,
                }
                for record in self._tags
            ],
        }
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)

    # --- Запросы (файл не меняют) ---

    def tags(self) -> list[TagRecord]:
        """Копия списка записей тегов."""
        return list(self._tags)

    # --- Изменения (каждый метод сам сохраняет файл) ---

    def add_tag(self, name: str, text_color: str | None = None, bg_color: str | None = None) -> bool:
        """Добавляет тег; пустое имя, точный дубликат или системное имя "No Tag" — False без записи.
        Цвета text_color/bg_color опциональны: None → DEFAULT_TAG_TEXT_COLOR/DEFAULT_TAG_BG_COLOR."""
        name = name.strip()
        if not name or any(record.name == name for record in self._tags):
            return False
        if name == NO_TAG_NAME:
            return False  # имя занято системным тегом «без тегов»
        self._tags.append(
            TagRecord(
                name=name,
                text_color=text_color if text_color is not None else DEFAULT_TAG_TEXT_COLOR,
                bg_color=bg_color if bg_color is not None else DEFAULT_TAG_BG_COLOR,
            )
        )
        self.save()
        return True


    def remove_tag(self, name: str) -> bool:
        """Удаляет тег по точному имени записи; нет такого — False."""
        for index, record in enumerate(self._tags):
            if record.name == name:
                del self._tags[index]
                self.save()
                return True
        return False

    def rename_tag(self, old_name: str, new_name: str) -> bool:
        """Переименовывает тег с сохранением позиции; пустое имя, нет тега, конфликт
        или системное имя "No Tag" — False.

        TagsStore отвечает только за tags.json: ссылки на теги у треков здесь НЕ
        обновляются. Каскад по библиотеке (имена в tags, ручные позиции tag_positions
        и _manual_sort) выполняет TagsPopup._on_tag_renamed через
        Library.rename_tag_in_all — только после успешного переименования в хранилище.
        """
        new_name = new_name.strip()
        if not new_name:
            return False
        if new_name == NO_TAG_NAME:
            return False  # имя занято системным тегом «без тегов»
        target = None
        for record in self._tags:
            if record.name == old_name:
                target = record
                break
        if target is None:
            return False
        if new_name == old_name:
            # успех-пустышка: окно можно закрыть, файл не трогаем
            return True
        if any(record.name == new_name for record in self._tags):
            return False
        target.name = new_name
        self.save()
        return True

    def move_tag(self, name: str, target_index: int) -> bool:
        """Перемещает тег name на позицию target_index (индекс после изъятия).

        target_index клампится в [0, len(_tags)-1]. Нет тега, либо позиция
        не изменилась — False без save(). Успешный перенос — ровно один save().
        Дубликатов не появляется: _tags хранит уникальные имена (схлопываются
        в load()), системный "No Tag" в _tags отсутствует по определению.
        """
        old_index: int | None = None
        for index, record in enumerate(self._tags):
            if record.name == name:
                old_index = index
                break
        if old_index is None:
            return False
        remaining = len(self._tags) - 1
        target_index = max(0, min(target_index, remaining))
        if target_index == old_index:
            return False
        record = self._tags.pop(old_index)
        self._tags.insert(target_index, record)
        self.save()
        return True


    def set_tag_colors(self, name: str, text_color: str, bg_color: str) -> bool:
        """Задаёт цвета тега; основа под будущую кастомизацию, из GUI сейчас не вызывается."""
        if not (isinstance(name, str) and isinstance(text_color, str) and isinstance(bg_color, str)):
            return False
        for record in self._tags:
            if record.name == name:
                record.text_color = text_color
                record.bg_color = bg_color
                self.save()
                return True
        return False
