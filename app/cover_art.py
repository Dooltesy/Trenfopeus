"""Обложки треков без Qt: поиск файла в Covers, чтение встроенной обложки
MP4-контейнера и превью Windows Shell.

Модуль намеренно не импортирует PyQt6/QtGui: здесь только stdlib + ctypes, поэтому
им можно пользоваться без QApplication и без GUI-потока. QImage/QPixmap и запись
нормализованного JPEG — в app/cover_loader.py.

Превью — производные файлы: в library.json / TrackRecord они не попадают.
"""

import ctypes
import hashlib
import json
import logging
import os
import struct
import sys
from datetime import datetime
from pathlib import Path

from app.paths import COVERS_DIR

log = logging.getLogger(__name__)

# Расширения, которые читаем из Covers, в порядке приоритета.
COVER_READ_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
COVER_WRITE_EXTENSION = ".jpg"
# Целевой размер сохраняемого превью (16:9, как блок обложки 112×63 в списке).
COVER_TARGET_SIZE = (256, 144)
COVER_JPEG_QUALITY = 88        # используется в cover_loader при сохранении
# Манифест АВТОМАТИЧЕСКИХ обложек (шаг 71): Covers/.auto_covers.json. По нему
# удаляется только то, что создала программа; ручная обложка не трогается никогда.
AUTO_COVERS_MANIFEST_NAME = ".auto_covers.json"
AUTO_COVERS_SCHEMA_VERSION = 1
# Лимит длины имени: длинные имена треков + путь не должны упираться в MAX_PATH.
COVER_STEM_MAX_LEN = 120
# Больше этого встроенную обложку не читаем (память и смысл превью).
EMBEDDED_COVER_MAX_BYTES = 8 * 1024 * 1024
# Контейнеры ISO BMFF, в которых обложка лежит в moov/udta/meta/ilst/covr.
MP4_CONTAINERS = frozenset({".mp4", ".m4v", ".mov", ".m4a"})
SHELL_THUMBNAIL_SIZE = 256
# SIIGBF_BIGGERSIZEOK | SIIGBF_THUMBNAILONLY. Второй флаг обязателен: без него
# оболочка вернёт иконку файла вместо превью, а иконку сохранять нельзя.
SHELL_FLAG_BIGGERSIZEOK = 0x1
SHELL_FLAG_THUMBNAILONLY = 0x8
# IShellItemImageFactory — через CLSIDFromString, структуру руками не собираем.
SHELL_IMAGE_FACTORY_IID = "{bcc18b79-ba16-442f-80c4-8a59c30c463b}"

# Первые байты изображения: JPEG, PNG, GIF, BMP. WEBP — отдельная проверка ниже
# (RIFF....WEBP), поэтому в кортеж входит только RIFF-префикс.
COVER_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM")

# Символы, запрещённые в именах файлов Windows (ASCII-набор; «⧸», «｜», «—» легальны).
_INVALID_STEM_CHARS = frozenset('<>:"/\\|?*')

# Приоритет расширений при совпадении stem (меньше — важнее).
_READ_EXTENSION_PRIORITY = {
    extension: index for index, extension in enumerate(COVER_READ_EXTENSIONS)
}

# Один warning на файл: битые обложки не должны заливать лог каждым тиком/пересборкой.
_WARNED_PATHS: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    """log.warning не чаще одного раза на key (путь/файл)."""
    if key in _WARNED_PATHS:
        return
    _WARNED_PATHS.add(key)
    log.warning(message)


def sanitize_cover_stem(stem: str) -> str:
    """Имя файла обложки по stem трека: без запрещённых символов и хвостовых « .».

    Запрещённые символы (< > : " / \\ | ? *) и любые с кодом < 32 заменяются на «_».
    Хвостовые точки/пробелы срезаются (NTFS). Пусто → "cover". Длинное имя обрезается
    до COVER_STEM_MAX_LEN. Если итог отличается от исходного stem (сработала замена,
    срез хвоста, усечение или пустая строка) — дописывается «_» + первые 8 hex
    sha1(исходный stem UTF-8): детерминированно и без коллизий после усечения.
    Регистр символов не меняется.
    """
    original = stem if isinstance(stem, str) else str(stem)
    cleaned = "".join(
        "_" if (ch in _INVALID_STEM_CHARS or ord(ch) < 32) else ch for ch in original
    )
    cleaned = cleaned.rstrip(" .")
    if not cleaned:
        cleaned = "cover"
    if len(cleaned) > COVER_STEM_MAX_LEN:
        cleaned = cleaned[:COVER_STEM_MAX_LEN]
    if cleaned != original:
        digest = hashlib.sha1(original.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned}_{digest}"
    return cleaned


def cover_stem_keys(track_path: str, display_title: str) -> list[str]:
    """Кандидаты на чтение: [stem файла, display_title] без пустых и повторов.

    Каждый кандидат санитизируется; дубликаты сравниваются casefold (Windows), порядок
    сохраняется. display_title участвует только на ЧТЕНИЕ: переименование трека даёт
    шанс подхватить <title>.png, но запись всегда идёт по первому ключу (stem файла).
    """
    keys: list[str] = []
    seen: set[str] = set()
    for raw in (Path(track_path).stem, display_title or ""):
        if not raw:
            continue
        key = sanitize_cover_stem(raw)
        folded = key.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        keys.append(key)
    return keys


def cover_path_for_stem(stem: str) -> Path:
    """Путь к сохраняемому превью <stem>.jpg. Каталог здесь НЕ создаётся (его делает paths)."""
    return COVERS_DIR / f"{stem}{COVER_WRITE_EXTENSION}"


def scan_covers_dir() -> dict[str, str]:
    """Снимок Covers: {stem.casefold(): имя файла}.

    Только файлы с расширением из COVER_READ_EXTENSIONS. При двух файлах с одним stem
    побеждает расширение с большим приоритетом (порядок COVER_READ_EXTENSIONS), при
    равенстве — лексикографически меньшее имя. Каталога нет → {} (не создаём и не падаем).
    OSError → {} + warning.
    """
    snapshot: dict[str, str] = {}
    # (приоритет расширения, имя файла) — чтобы сравнивать кандидатов на один stem
    chosen: dict[str, tuple[int, str]] = {}
    try:
        with os.scandir(COVERS_DIR) as entries:
            for entry in entries:
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                name = entry.name
                extension = Path(name).suffix.lower()
                priority = _READ_EXTENSION_PRIORITY.get(extension)
                if priority is None:
                    continue
                key = Path(name).stem.casefold()
                current = chosen.get(key)
                if current is not None:
                    if (priority, name) >= current:
                        continue
                chosen[key] = (priority, name)
                snapshot[key] = name
    except OSError as error:
        _warn_once("scan", f"Не удалось прочитать {COVERS_DIR}: {error}")
        return {}
    return snapshot


def find_cover_file(stem_keys: list[str], snapshot: dict[str, str]) -> Path | None:
    """Первый существующий файл из Covers по кандидатам в их порядке.

    Ключи сравниваются casefold. Возвращённый путь проверяется на is_file(): снимок мог
    устареть (файл удалили/переименовали между populate и чтением).
    """
    for key in stem_keys:
        name = snapshot.get(key.casefold())
        if not name:
            continue
        candidate = COVERS_DIR / name
        if candidate.is_file():
            return candidate
    return None


# --- Манифест автоматических обложек (шаг 71) ---
#
# Схема Covers/.auto_covers.json:
#     {"version": 1, "files": {"<имя файла в Covers>": {"size": int, "sha256": "hex"}}}
# Ключ — имя файла относительно Covers (без подпапок); fingerprint — размер и
# sha256 содержимого. Манифест позволяет удалить обложку удалённого трека ТОЛЬКО если
# файл с тех пор не заменён пользователем, и не тронуть ручные обложки.


def auto_covers_manifest_path() -> Path:
    """Путь к манифесту автоматических обложек внутри Covers."""
    return COVERS_DIR / AUTO_COVERS_MANIFEST_NAME


def cover_file_fingerprint(path: Path) -> dict | None:
    """Отпечаток файла обложки {"size": int, "sha256": str} или None при ошибке чтения."""
    path = Path(path)
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return {"size": size, "sha256": digest.hexdigest()}
    except OSError as error:
        log.warning("Не удалось прочитать обложку %s: %s", path, error)
        return None


def _manifest_files_from(data) -> dict[str, dict] | None:
    """Валидирует корень манифеста и отдаёт files; None — схема неверна."""
    if not isinstance(data, dict):
        return None
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    if version != AUTO_COVERS_SCHEMA_VERSION:
        return None
    raw_files = data.get("files")
    if not isinstance(raw_files, dict):
        return None
    files: dict[str, dict] = {}
    for name, entry in raw_files.items():
        # Ключ — только имя файла относительно Covers (без подпапок и пустых имён)
        if not isinstance(name, str) or not name:
            continue
        if Path(name).name != name or "/" in name or "\\" in name:
            continue
        if not isinstance(entry, dict):
            continue
        size = entry.get("size")
        sha256 = entry.get("sha256")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            continue
        if not isinstance(sha256, str):
            continue
        sha256 = sha256.strip().lower()
        if len(sha256) != 64 or any(ch not in "0123456789abcdef" for ch in sha256):
            continue
        files[name] = {"size": size, "sha256": sha256}
    return files


def read_auto_covers_manifest() -> dict[str, dict]:
    """Читает манифест: имя файла → fingerprint. Ошибка/битая схема → {} (не бросает)."""
    path = auto_covers_manifest_path()
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8-sig") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as error:
        # ValueError покрывает json.JSONDecodeError и UnicodeDecodeError
        log.warning("Не удалось прочитать манифест авто-обложек %s: %s", path, error)
        return {}
    files = _manifest_files_from(data)
    if files is None:
        log.warning("Манифест авто-обложек %s имеет неверную схему", path.name)
        return {}
    return files


def write_auto_covers_manifest(files: dict[str, dict]) -> bool:
    """Атомарно пишет манифест (tmp + os.replace); False при ошибке, не бросает.

    Невалидные записи (не fingerprint) отбрасываются: в файл попадает только схема.
    """
    normalized: dict[str, dict] = {}
    for name, entry in (files or {}).items():
        if not isinstance(name, str) or not name or not isinstance(entry, dict):
            continue
        size = entry.get("size")
        sha256 = entry.get("sha256")
        if isinstance(size, bool) or not isinstance(size, int):
            continue
        if not isinstance(sha256, str):
            continue
        normalized[name] = {"size": size, "sha256": sha256.lower()}
    payload = {"version": AUTO_COVERS_SCHEMA_VERSION, "files": normalized}
    path = auto_covers_manifest_path()
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except OSError as error:
        log.warning("Не удалось записать манифест авто-обложек %s: %s", path, error)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    return True


def ensure_auto_covers_manifest() -> None:
    """Первичная миграция манифеста при старте (до создания окна).

    Манифест есть и валиден — выход. Повреждён — переименовывается в
    .auto_covers.corrupt-<YYYYMMDD-HHMMSS>.json и пишется ПУСТОЙ манифест (существующие
    файлы автоматическими НЕ помечаются). Манифеста нет — все текущие файлы Covers с
    расширениями COVER_READ_EXTENSIONS помечаются автоматическими (владелец подтвердил,
    что текущая папка целиком собрана программой); пишется даже пустой files.
    """
    path = auto_covers_manifest_path()
    if path.exists():
        valid = False
        try:
            with open(path, encoding="utf-8-sig") as stream:
                data = json.load(stream)
            valid = _manifest_files_from(data) is not None
        except (OSError, ValueError) as error:
            log.warning("Не удалось прочитать манифест авто-обложек %s: %s", path, error)
        if valid:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = COVERS_DIR / f".auto_covers.corrupt-{stamp}.json"
        try:
            os.replace(path, backup_path)
        except OSError as error:
            log.warning(
                "Не удалось переименовать повреждённый манифест авто-обложек %s: %s",
                path.name,
                error,
            )
        write_auto_covers_manifest({})
        return
    files: dict[str, dict] = {}
    try:
        with os.scandir(COVERS_DIR) as entries:
            for entry in entries:
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                name = entry.name
                if Path(name).suffix.lower() not in COVER_READ_EXTENSIONS:
                    continue
                fingerprint = cover_file_fingerprint(Path(entry.path))
                if fingerprint is None:
                    continue
                files[name] = fingerprint
    except OSError as error:
        log.warning("Не удалось перечислить %s для манифеста: %s", COVERS_DIR, error)
    write_auto_covers_manifest(files)


def register_auto_cover(path: Path) -> bool:
    """Регистрирует только что созданную автоматическую обложку в манифесте."""
    path = Path(path)
    manifest = read_auto_covers_manifest()
    fingerprint = cover_file_fingerprint(path)
    if fingerprint is None:
        log.warning("Не удалось вычислить отпечаток авто-обложки %s", path)
        return False
    manifest[path.name] = fingerprint
    return write_auto_covers_manifest(manifest)


def delete_auto_cover_for_track(
    track_path: str,
    display_title: str,
    protected_stems: set[str] | None = None,
) -> list[str]:
    """Удаляет ТОЛЬКО автоматическую обложку удалённого трека (по манифесту).

    Кандидаты — имена cover_path_for_stem(key).name по ключам cover_stem_keys. Файл
    удаляется, только если он есть в манифесте и его текущий fingerprint совпадает с
    записанным: заменённую пользователем обложку не трогаем, а запись о ней убираем
    (иначе манифест навсегда считал бы чужой файл своим). protected_stems — casefold-stem
    обложек, которые ещё использует другой трек: такие кандидаты пропускаются.
    Возвращает имена реально удалённых файлов; наружу не бросает.
    """
    keys = cover_stem_keys(track_path, display_title)
    candidates: list[str] = []
    seen: set[str] = set()
    for key in keys:
        name = cover_path_for_stem(key).name
        if name in seen:
            continue
        seen.add(name)
        candidates.append(name)
    manifest = read_auto_covers_manifest()
    changed = False
    removed: list[str] = []
    for candidate in candidates:
        stem_key = Path(candidate).stem.casefold()
        if protected_stems and stem_key in protected_stems:
            continue  # обложку использует другой трек
        entry = manifest.get(candidate)
        if entry is None:
            continue
        path = COVERS_DIR / candidate
        if not path.is_file():
            del manifest[candidate]
            changed = True
            continue
        fingerprint = cover_file_fingerprint(path)
        if fingerprint is None:
            log.warning("Не удалось прочитать авто-обложку %s, запись оставлена", path)
            continue
        if (
            fingerprint["size"] != entry["size"]
            or fingerprint["sha256"] != entry["sha256"]
        ):
            # Файл заменён пользователем: автоматической обложки здесь больше нет
            del manifest[candidate]
            changed = True
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            del manifest[candidate]
            changed = True
        except OSError as error:
            log.warning("Не удалось удалить авто-обложку %s: %s", path, error)
            continue
        else:
            del manifest[candidate]
            changed = True
            removed.append(candidate)
    if changed:
        write_auto_covers_manifest(manifest)
    return removed



# --- Встроенная обложка MP4 (ISO BMFF) ---


def _is_cover_image(data: bytes) -> bool:
    """True, если payload начинается с сигнатуры известного изображения."""
    if data.startswith(COVER_IMAGE_MAGIC[0]):
        return True
    if data.startswith(COVER_IMAGE_MAGIC[1]):
        return True
    if data.startswith(COVER_IMAGE_MAGIC[2]):
        return True
    if data.startswith(COVER_IMAGE_MAGIC[3]):
        return True
    # WEBP: RIFF <размер:4> WEBP
    return data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP"


def _read_box_header(file_obj, offset: int, limit: int) -> tuple[bytes, int, int] | None:
    """Заголовок бокса: (тип, начало payload, конец бокса) или None (битый/короткий).

    size == 1 → 64-битный размер в следующих 8 байтах (заголовок 16);
    size == 0 → бокс до конца файла; size < заголовка → None (битый файл).
    """
    file_obj.seek(offset)
    header = file_obj.read(8)
    if len(header) < 8:
        return None
    size, box_type = struct.unpack(">I4s", header)
    header_size = 8
    if size == 1:
        large = file_obj.read(8)
        if len(large) < 8:
            return None
        size = struct.unpack(">Q", large)[0]
        header_size = 16
    elif size == 0:
        size = limit - offset
    if size < header_size:
        return None
    box_end = offset + size
    if box_end > limit:  # обрезанный последний бокс — не выходим за файл
        box_end = limit
    return box_type, offset + header_size, box_end


def _iter_boxes(file_obj, start: int, end: int):
    """Итерирует боксы в диапазоне [start, end): (тип, начало payload, конец бокса)."""
    offset = start
    while offset + 8 <= end:
        parsed = _read_box_header(file_obj, offset, end)
        if parsed is None:
            return
        box_type, payload_start, box_end = parsed
        yield box_type, payload_start, box_end
        if box_end <= offset:  # защита от зацикливания на битом size
            return
        offset = box_end


def _find_child_box(file_obj, start: int, end: int, wanted: bytes) -> tuple[int, int] | None:
    """Первый прямой потомок wanted в диапазоне: (начало payload, конец бокса)."""
    for box_type, payload_start, box_end in _iter_boxes(file_obj, start, end):
        if box_type == wanted:
            return payload_start, box_end
    return None


def read_embedded_cover(file_path: Path) -> bytes | None:
    """Встроенная обложка MP4-контейнера (moov/udta/meta/ilst/covr/data) или None.

    Читаются только заголовки боксов и payload covr — файл в память не загружается.
    meta — full box: после заголовка пропускаются 4 байта version/flags, иначе ilst
    не найдётся. В data пропускаются 8 байт (type/flags + locale); если сигнатуры
    изображения там нет — пробуется смещение 4 (мюксеры без locale). Любые
    OSError/struct.error/IndexError → None, исключения наружу не выходят.
    Находится первый covr и обход прекращается.
    """
    try:
        path = Path(file_path)
        if not path.is_file():
            return None
        if path.suffix.lower() not in MP4_CONTAINERS:
            return None
        file_size = path.stat().st_size
        if file_size <= 0:
            return None
        with open(path, "rb") as file_obj:
            moov = _find_child_box(file_obj, 0, file_size, b"moov")
            if moov is None:
                return None
            udta = _find_child_box(file_obj, moov[0], moov[1], b"udta")
            if udta is None:
                return None
            meta = _find_child_box(file_obj, udta[0], udta[1], b"meta")
            if meta is None:
                return None
            # meta — full box (4 байта version/flags до первого дочернего бокса)
            meta_payload = meta[0] + 4
            if meta_payload > meta[1]:
                return None
            ilst = _find_child_box(file_obj, meta_payload, meta[1], b"ilst")
            if ilst is None:
                return None
            covr = _find_child_box(file_obj, ilst[0], ilst[1], b"covr")
            if covr is None:
                return None
            data_box = _find_child_box(file_obj, covr[0], covr[1], b"data")
            if data_box is None:
                return None
            payload_start, payload_end = data_box
            # 8 байт: type/flags (4) + locale (4); вариант без locale — смещение 4
            for skip in (8, 4):
                start = payload_start + skip
                length = payload_end - start
                if length <= 0 or length > EMBEDDED_COVER_MAX_BYTES:
                    continue
                file_obj.seek(start)
                payload = file_obj.read(length)
                if len(payload) < 12:
                    continue  # короче любой сигнатуры (+WEBP-проверка)
                if _is_cover_image(payload):
                    return payload
    except (OSError, struct.error, IndexError):
        return None
    return None


# --- Превью Windows Shell ---


def shell_thumbnail_available() -> bool:
    """True только на Windows: на других ОС функции Shell безопасны и ничего не делают."""
    return sys.platform == "win32"


def extract_shell_thumbnail(
    file_path: Path, size_px: int = SHELL_THUMBNAIL_SIZE
) -> tuple[int, int, bytes] | None:
    """Превью Windows Shell через ctypes: (ширина, высота, BGRA top-down) или None.

    Только win32. Путь — абсолютный. Получение — IShellItemImageFactory
    (CLSIDFromString по SHELL_IMAGE_FACTORY_IID, SHCreateItemFromParsingName, слот 3
    vtable = GetImage) с флагами BIGGERSIZEOK | THUMBNAILONLY: без THUMBNAILONLY
    Windows вернёт иконку файла, а её сохранять нельзя. DIB читается через GetDIBits
    с отрицательной высотой (top-down, без ручного переворота), Format_RGB32 задаёт
    вызывающий. Возвращается КОПИЯ буфера (bytes): память ctypes умрёт при выходе из
    функции, а QImage потом читает её адрес. HBITMAP/HDC освобождаются в finally —
    иначе утечка GDI за сессию. Исключения → None + warning не чаще раза на файл.

    CoInitializeEx/CoUninitialize в GUI-потоке НЕ вызываются: Qt уже инициализировал
    COM как STA. При переносе в рабочий поток обязателен
    CoInitializeEx(None, COINIT_APARTMENTTHREADED) в ЭТОМ потоке.
    """
    if not shell_thumbnail_available():
        return None
    path = Path(file_path)
    try:
        if not path.is_file():
            return None
        path_str = str(path.resolve())

        from ctypes import wintypes

        class _SIZE(ctypes.Structure):
            _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

        class _BITMAP(ctypes.Structure):
            _fields_ = [
                ("bmType", ctypes.c_long),
                ("bmWidth", ctypes.c_long),
                ("bmHeight", ctypes.c_long),
                ("bmWidthBytes", ctypes.c_long),
                ("bmPlanes", ctypes.c_ushort),
                ("bmBitsPixel", ctypes.c_ushort),
                ("bmBits", ctypes.c_void_p),
            ]

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long),
                ("biPlanes", ctypes.c_ushort),
                ("biBitCount", ctypes.c_ushort),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        class _BITMAPINFO(ctypes.Structure):
            _fields_ = [
                ("bmiHeader", _BITMAPINFOHEADER),
                ("bmiColors", ctypes.c_uint32 * 3),
            ]

        ole32 = ctypes.WinDLL("ole32")
        shell32 = ctypes.WinDLL("shell32")
        gdi32 = ctypes.WinDLL("gdi32")
        user32 = ctypes.WinDLL("user32")

        # IID из строки — структуру GUID руками не собираем
        ole32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
        ole32.CLSIDFromString.restype = ctypes.c_long
        iid_buffer = ctypes.create_string_buffer(16)
        if ole32.CLSIDFromString(SHELL_IMAGE_FACTORY_IID, iid_buffer) != 0:
            return None

        shell32.SHCreateItemFromParsingName.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
        item = ctypes.c_void_p()
        hresult = shell32.SHCreateItemFromParsingName(
            path_str, None, ctypes.cast(iid_buffer, ctypes.c_void_p), ctypes.byref(item)
        )
        if hresult != 0 or not item.value:
            return None

        try:
            # vtable: 0 QueryInterface, 1 AddRef, 2 Release, 3 GetImage
            vtable = ctypes.cast(item, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_image_type = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, _SIZE, ctypes.c_int,
                ctypes.POINTER(wintypes.HBITMAP),
            )
            get_image = get_image_type(vtable[3])
            hbitmap = wintypes.HBITMAP()
            get_image_result = get_image(
                item,
                _SIZE(size_px, size_px),
                SHELL_FLAG_BIGGERSIZEOK | SHELL_FLAG_THUMBNAILONLY,
                ctypes.byref(hbitmap),
            )
            if get_image_result != 0 or not hbitmap.value:
                return None
            try:
                gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, ctypes.c_void_p]
                gdi32.GetObjectW.restype = ctypes.c_int
                bitmap = _BITMAP()
                if gdi32.GetObjectW(hbitmap, ctypes.sizeof(_BITMAP), ctypes.byref(bitmap)) == 0:
                    return None
                width = int(bitmap.bmWidth)
                height = int(bitmap.bmHeight)
                if width <= 0 or height <= 0:
                    return None

                bmi = _BITMAPINFO()
                bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.bmiHeader.biWidth = width
                bmi.bmiHeader.biHeight = -height  # top-down: без ручного переворота
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                bmi.bmiHeader.biCompression = 0  # BI_RGB
                row_bytes = width * 4
                buffer = ctypes.create_string_buffer(row_bytes * height)
                gdi32.GetDIBits.argtypes = [
                    wintypes.HDC,
                    wintypes.HBITMAP,
                    wintypes.UINT,
                    wintypes.UINT,
                    ctypes.c_void_p,
                    ctypes.POINTER(_BITMAPINFO),
                    wintypes.UINT,
                ]
                gdi32.GetDIBits.restype = ctypes.c_int
                user32.GetDC.argtypes = [wintypes.HWND]
                user32.GetDC.restype = wintypes.HDC
                user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
                user32.ReleaseDC.restype = ctypes.c_int

                hdc = user32.GetDC(None)
                if not hdc:
                    return None
                try:
                    rows = gdi32.GetDIBits(
                        hdc, hbitmap, 0, height, buffer, ctypes.byref(bmi), 0
                    )
                finally:
                    user32.ReleaseDC(None, hdc)
                if rows != height:
                    return None
                return (width, height, bytes(buffer))
            finally:
                gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
                gdi32.DeleteObject.restype = ctypes.c_int
                gdi32.DeleteObject(hbitmap)
        finally:
            # Release — всегда: окно Shell-объекта живёт до последнего AddRef
            release_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
            release_type(vtable[2])(item)
    except Exception as error:  # noqa: BLE001 — превью не должно ронять список
        _warn_once(str(file_path), f"Windows Shell не отдал превью для {file_path}: {error}")
        return None
