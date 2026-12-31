"""Сборка и проверка архива самообновления из готовой папки dist/Trenfopeus.

Скрипт НЕ собирает exe (это делает PyInstaller по Trenfopeus.spec): он упаковывает
результат сборки в dist/Trenfopeus_update.zip, проверяет архив и пишет манифест
dist/Trenfopeus_update.json. Только stdlib — никаких Qt-импортов.

Запуск без аргументов (именно так его зовёт compile.bat):
    python build_release.py
Необязательные аргументы (для проверок):
    python build_release.py --app-dir ПАПКА --out АРХИВ

Коды возврата: 0 — успех; 2 — нет папки сборки; 3 — состав сборки неверен;
5 — архив не прошёл проверку.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

DIST_DIR_NAME = "dist"
APP_DIR_NAME = "Trenfopeus"
OUT_ZIP_NAME = "Trenfopeus_update.zip"
OUT_INFO_NAME = "Trenfopeus_update.json"
REQUIRED_FILES = ("Trenfopeus.exe", "libmpv-2.dll", "styles.qss", "LICENSE")
REQUIRED_DIRS = ("_internal",)
OPTIONAL_FILES = ("theme.json",)
OPTIONAL_DIRS = ("Themes", "Icons")
# Встроенные языковые файлы (шаг 86): обязательны в сборке, но папка Languages
# целиком НЕ копируется в архив — лишние/пользовательские файлы игнорируются
LANGUAGE_DIR_NAME = "Languages"
BUILTIN_LANGUAGE_FILES = ("english.txt", "russian.txt")
# Пользовательские данные и служебные файлы обновления: в архив они попадать не должны.
EXCLUDED_TOP_LEVEL = (
    "Tracks",
    "Orders",
    "Covers",
    "library.json",
    "tags.json",
    "settings.json",
    "update.log",
    "update_failed.txt",
    "_update",
    "update_apply.bat",
    OUT_ZIP_NAME,
    OUT_INFO_NAME,
)
EXCLUDED_TOP_LEVEL_FOLDED = frozenset(name.casefold() for name in EXCLUDED_TOP_LEVEL)
MIN_ZIP_BYTES = 1024 * 1024
VERSION_PATTERN = re.compile(r"APP_VERSION\s*:\s*str\s*=\s*[\"']([^\"']+)[\"']")

CHUNK_SIZE = 1024 * 1024


def project_root() -> Path:
    """Каталог, в котором лежит этот скрипт (корень проекта)."""
    return Path(__file__).resolve().parent


def read_app_version(root: Path) -> str:
    """Версия из app/version.py регуляркой, без импорта модуля (и без Qt)."""
    try:
        text = (root / "app" / "version.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    match = VERSION_PATTERN.search(text)
    return match.group(1).strip() if match is not None else ""


def _relative_name(path: Path, app_dir: Path) -> str:
    """Имя записи архива: путь относительно папки сборки с прямыми слешами."""
    return path.relative_to(app_dir).as_posix()


def collect_payload(app_dir: Path) -> tuple[list[Path], list[str]]:
    """Собирает файлы для архива и список проблем состава сборки.

    Обязательные файлы должны существовать и быть непустыми, обязательные папки —
    существовать и содержать хотя бы один файл. Необязательные элементы добавляются
    только если они есть и непусты; иначе печатается строка «пропущено».
    Встроенные языковые файлы (LANGUAGE_DIR_NAME/BUILTIN_LANGUAGE_FILES) обязательны
    и непусты, но попадают в архив только поимённо: прочие файлы в Languages/ в
    архив не входят и проблемой не считаются.
    Любое имя верхнего уровня из EXCLUDED_TOP_LEVEL — проблема.
    """
    files: list[Path] = []
    problems: list[str] = []

    for name in REQUIRED_FILES:
        path = app_dir / name
        if not path.is_file():
            problems.append(f"нет обязательного файла: {name}")
            continue
        try:
            size = path.stat().st_size
        except OSError as error:
            problems.append(f"не читается обязательный файл {name}: {error}")
            continue
        if size <= 0:
            problems.append(f"обязательный файл пуст: {name}")
            continue
        files.append(path)

    for name in REQUIRED_DIRS:
        path = app_dir / name
        if not path.is_dir():
            problems.append(f"нет обязательной папки: {name}")
            continue
        found = [entry for entry in path.rglob("*") if entry.is_file()]
        if not found:
            problems.append(f"обязательная папка пуста: {name}")
            continue
        files.extend(found)

    for name in OPTIONAL_FILES:
        path = app_dir / name
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            size = 0
        if size > 0:
            files.append(path)
        else:
            print(f"пропущено (нет или пусто): {name}")

    for name in OPTIONAL_DIRS:
        path = app_dir / name
        if not path.is_dir():
            print(f"пропущено (нет): {name}/")
            continue
        found = [entry for entry in path.rglob("*") if entry.is_file()]
        if not found:
            print(f"пропущено (пусто): {name}/")
            continue
        files.extend(found)

    # Встроенные языковые файлы (шаг 86): только поимённо english.txt/russian.txt;
    # остальные файлы app_dir/Languages игнорируются и в архив не попадают
    for name in BUILTIN_LANGUAGE_FILES:
        path = app_dir / LANGUAGE_DIR_NAME / name
        if not path.is_file():
            problems.append(f"нет встроенного языкового файла: {LANGUAGE_DIR_NAME}/{name}")
            continue
        try:
            size = path.stat().st_size
        except OSError as error:
            problems.append(
                f"не читается встроенный языковой файл {LANGUAGE_DIR_NAME}/{name}: {error}"
            )
            continue
        if size <= 0:
            problems.append(f"встроенный языковой файл пуст: {LANGUAGE_DIR_NAME}/{name}")
            continue
        files.append(path)

    # Запрет на пользовательские данные: и по фактическому содержимому папки, и по
    # собранному списку (второе — страховка от будущих правок обхода).
    try:
        top_level = list(app_dir.iterdir())
    except OSError as error:
        problems.append(f"не читается папка сборки: {error}")
        top_level = []
    for entry in top_level:
        if entry.name.casefold() in EXCLUDED_TOP_LEVEL_FOLDED:
            problems.append(f"в папке сборки пользовательские данные: {entry.name}")
    for path in files:
        top = path.relative_to(app_dir).parts[0]
        if top.casefold() in EXCLUDED_TOP_LEVEL_FOLDED:
            problems.append(f"в архив попадают пользовательские данные: {_relative_name(path, app_dir)}")

    # Стабильный порядок записей: одинаковый состав даёт одинаковый архив.
    unique: dict[str, Path] = {}
    for path in files:
        unique[_relative_name(path, app_dir)] = path
    ordered = [unique[name] for name in sorted(unique)]
    return ordered, problems


def zip_payload(files: list[Path], app_dir: Path, out_path: Path) -> None:
    """Пишет zip во временный <out>.tmp и атомарно заменяет им итоговый архив."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, _relative_name(path, app_dir))
        os.replace(tmp_path, out_path)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def verify_zip(zip_path: Path, app_dir: Path, files: list[Path]) -> list[str]:
    """Проверяет готовый архив; возвращает список проблем (пустой — всё хорошо)."""
    problems: list[str] = []
    if not zip_path.is_file():
        return [f"архив не создан: {zip_path}"]
    try:
        zip_size = zip_path.stat().st_size
    except OSError as error:
        return [f"не читается архив {zip_path}: {error}"]
    if zip_size < MIN_ZIP_BYTES:
        problems.append(
            f"архив слишком мал: {zip_size} байт (минимум {MIN_ZIP_BYTES} байт)"
        )

    expected = {_relative_name(path, app_dir): path.stat().st_size for path in files}
    try:
        with zipfile.ZipFile(zip_path) as archive:
            broken = archive.testzip()
            if broken is not None:
                problems.append(f"повреждённая запись архива: {broken}")
            entries = {
                info.filename: info for info in archive.infolist() if not info.is_dir()
            }
            for name, info in entries.items():
                if name.startswith(("/", "\\")) or "\\" in name:
                    problems.append(f"недопустимое имя записи: {name}")
                if ".." in PurePosixPath(name).parts:
                    problems.append(f"запись выходит за пределы папки: {name}")
            missing = sorted(set(expected) - set(entries))
            extra = sorted(set(entries) - set(expected))
            for name in missing:
                problems.append(f"в архиве нет файла: {name}")
            for name in extra:
                problems.append(f"в архиве лишняя запись: {name}")
            for name in REQUIRED_FILES:
                info = entries.get(name)
                if info is None:
                    continue  # уже отмечено как отсутствующий
                if info.file_size != expected.get(name, -1):
                    problems.append(
                        f"размер в архиве не совпал: {name} "
                        f"({info.file_size} вместо {expected.get(name, -1)})"
                    )
            internal_dir = app_dir / REQUIRED_DIRS[0]
            if internal_dir.is_dir():
                source_count = sum(1 for entry in internal_dir.rglob("*") if entry.is_file())
            else:
                source_count = 0
            archive_count = sum(
                1 for name in entries if name.startswith(REQUIRED_DIRS[0] + "/")
            )
            if archive_count != source_count:
                problems.append(
                    f"файлов {REQUIRED_DIRS[0]}/ в архиве {archive_count}, "
                    f"в сборке {source_count}"
                )
    except (zipfile.BadZipFile, OSError) as error:
        problems.append(f"архив не читается: {error}")
    return problems


def _sha256(path: Path) -> str:
    """sha256 готового файла архива (сверяется с размером ассета на GitHub)."""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _uncompressed_size(zip_path: Path) -> int:
    """Суммарный размер файлов после распаковки."""
    with zipfile.ZipFile(zip_path) as archive:
        return sum(info.file_size for info in archive.infolist() if not info.is_dir())


def _write_manifest(info_path: Path, manifest: dict) -> None:
    """Манифест пишется атомарно: <info>.tmp → os.replace."""
    tmp_path = info_path.with_name(info_path.name + ".tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp_path, info_path)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def _mib(size: int) -> str:
    """Размер в МиБ с одним знаком после запятой."""
    return f"{size / (1024 * 1024):.1f}"


def main(argv: list[str] | None = None) -> int:
    """Собрать архив, проверить его, записать манифест и напечатать сводку."""
    parser = argparse.ArgumentParser(
        description="Сборка и проверка архива обновления Trenfopeus."
    )
    parser.add_argument("--app-dir", default=None, help="папка готовой сборки")
    parser.add_argument("--out", default=None, help="путь итогового архива")
    args = parser.parse_args(argv)

    root = project_root()
    app_dir = Path(args.app_dir) if args.app_dir else root / DIST_DIR_NAME / APP_DIR_NAME
    out_zip = Path(args.out) if args.out else root / DIST_DIR_NAME / OUT_ZIP_NAME
    out_info = out_zip.with_name(OUT_INFO_NAME)

    if not app_dir.is_dir():
        print(f"[ОШИБКА] Папка сборки не найдена: {app_dir}")
        return 2

    try:
        files, problems = collect_payload(app_dir)
    except OSError as error:
        print(f"[ОШИБКА] Не удалось прочитать папку сборки: {error}")
        return 3
    if problems:
        for problem in problems:
            print(f"[ОШИБКА] {problem}")
        return 3
    if not files:
        print("[ОШИБКА] В папке сборки нет файлов для архива.")
        return 3
    # Старый манифест не должен пережить неудачную сборку: иначе он выглядит свежим.
    try:
        if out_info.exists():
            out_info.unlink()
    except OSError:
        pass

    try:
        zip_payload(files, app_dir, out_zip)
    except OSError as error:
        print(f"[ОШИБКА] Не удалось записать архив {out_zip}: {error}")
        return 5

    try:
        problems = verify_zip(out_zip, app_dir, files)
    except OSError as error:
        print(f"[ОШИБКА] Не удалось проверить архив: {error}")
        problems = [f"проверка архива прервана: {error}"]
    if problems:
        for problem in problems:
            print(f"[ОШИБКА] {problem}")
        try:
            out_zip.unlink()
        except OSError:
            pass
        return 5

    version = read_app_version(root)
    zip_size = out_zip.stat().st_size
    uncompressed = _uncompressed_size(out_zip)
    digest = _sha256(out_zip)
    manifest = {
        "version": version,
        "asset": out_zip.name,
        "size": zip_size,
        "sha256": digest,
        "files": len(files),
        "uncompressed": uncompressed,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    try:
        _write_manifest(out_info, manifest)
    except OSError as error:
        print(f"[ОШИБКА] Не удалось записать манифест {out_info}: {error}")
        return 5

    print(f"Версия сборки: {version or 'не найдена'}")
    print(f"Файлов в архиве: {len(files)}")
    print(f"Размер архива: {_mib(zip_size)} МиБ ({zip_size} байт)")
    print(f"Размер после распаковки: {_mib(uncompressed)} МиБ ({uncompressed} байт)")
    print(f"sha256: {digest}")
    print(f"Архив: {out_zip}")
    print(f"Манифест: {out_info}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
