"""Паки иконок: скан папок Icons и поиск SVG с fallback на StandartIcons.

Без Qt и без localization: только стандартная библиотека и пути из app.paths.
Константы путей (ICONS_DIR/STANDART_ICONS_DIR) читаются в момент вызова.
"""

from pathlib import Path

from app.paths import ICONS_DIR, STANDART_ICONS_DIR

DEFAULT_ICON_PACK = "StandartIcons"
QUEUE_ICON_FILENAME = "queueIcon.svg"
ALL_TRACKS_ICON_FILENAME = "allTracksIcon.svg"


def normalize_icon_pack(value: object) -> str | None:
    """Имя пака: непустая str после strip() без «/», «\\», не «.»/«..»; иначе None."""
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if "/" in normalized or "\\" in normalized:
        return None
    if normalized in (".", ".."):
        return None
    return normalized


def available_icon_packs(icons_dir: Path | None = None) -> list[str]:
    """Имена непосредственных подпапок паков; отсутствие папки/OSError → [].

    Файлы и вложенные файлы игнорируются, имена возвращаются как есть,
    сортировка — по (name.casefold(), name). Исключения наружу не выходят.
    """
    base = icons_dir if icons_dir is not None else ICONS_DIR
    try:
        names: list[str] = []
        for entry in Path(base).iterdir():
            try:
                if entry.is_dir():
                    names.append(entry.name)
            except OSError:
                continue
        names.sort(key=lambda name: (name.casefold(), name))
        return names
    except OSError:
        return []


def icon_pack_directory(pack: object, icons_dir: Path | None = None) -> Path:
    """Папка пака: (icons_dir или ICONS_DIR) / нормализованное имя (или default)."""
    normalized = normalize_icon_pack(pack) or DEFAULT_ICON_PACK
    base = icons_dir if icons_dir is not None else ICONS_DIR
    return Path(base) / normalized


def resolve_icon_file(
    pack: object,
    filename: str,
    icons_dir: Path | None = None,
    fallback_dir: Path | None = None,
) -> Path:
    """SVG из пака; если файла там нет — путь в fallback-папке (StandartIcons)."""
    candidate = icon_pack_directory(pack, icons_dir) / filename
    if candidate.is_file():
        return candidate
    fallback = fallback_dir if fallback_dir is not None else STANDART_ICONS_DIR
    return Path(fallback) / filename
