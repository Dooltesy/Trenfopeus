"""Показ файла трека в Проводнике Windows и открытие служебных папок.

Модуль только stdlib: без PyQt, без `Library`, без UI. Контракт `reveal_file` и
`open_folder`: никогда не бросают исключение наружу, ничего не пишут на диск, UI не
показывают.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

EXPLORER_EXE = "explorer"
EXPLORER_SELECT_PREFIX = "/select,"


def reveal_file(path: str | Path) -> bool:
    """Открывает Проводник с выделенным файлом `path`; True — Проводник запущен.

    Файла нет — Explorer НЕ запускается (иначе открылась бы «чужая» папка), warning.
    Не Windows — тоже False: /select, есть только у Проводника Windows.
    Путь нормализуется и уходит ОТДЕЛЬНЫМ аргументом после префикса `/select,`:
    так пробелы, запятые и кириллица не разрывают командную строку — каждый
    аргумент передаётся через argv, а не склейкой строки. `shell=True` не
    используется, завершения процесса никто не ждёт и код возврата не проверяется:
    Explorer для /select, часто завершается с кодом 1, и это не ошибка.
    """
    try:
        target = Path(path)
        if not target.is_file():
            log.warning("Файл для показа в Проводнике не найден: %s", target)
            return False
        if sys.platform != "win32":
            log.warning(
                "Показ файла в Проводнике поддерживается только в Windows: %s", target
            )
            return False
        normalized = os.path.normpath(str(target))
        try:
            subprocess.Popen([EXPLORER_EXE, EXPLORER_SELECT_PREFIX, normalized])
        except OSError:
            log.warning("Не удалось запустить Проводник для %s", normalized)
            return False
        return True
    except Exception:
        # Контракт: наружу не летит ничего, даже неожиданная ошибка разбора пути
        log.warning("Не удалось показать файл в Проводнике: %s", path, exc_info=True)
        return False


def open_folder(path: str | Path) -> bool:
    """Открывает папку `path` в Проводнике Windows; True — Проводник запущен.

    Папки нет — Explorer НЕ запускается (папку модуль не создаёт: на диск он не пишет),
    только warning. Не Windows — тоже False. Путь нормализуется и уходит ОТДЕЛЬНЫМ
    аргументом (без `shell=True`): пробелы и кириллица не разрывают командную строку.
    Завершения процесса никто не ждёт и код возврата не проверяется.
    """
    try:
        target = Path(path)
        if not target.is_dir():
            log.warning("Папка для показа в Проводнике не найдена: %s", target)
            return False
        if sys.platform != "win32":
            log.warning(
                "Открытие папки в Проводнике поддерживается только в Windows: %s",
                target,
            )
            return False
        normalized = os.path.normpath(str(target))
        try:
            subprocess.Popen([EXPLORER_EXE, normalized])
        except OSError:
            log.warning("Не удалось запустить Проводник для папки %s", normalized)
            return False
        return True
    except Exception:
        # Контракт: наружу не летит ничего, даже неожиданная ошибка разбора пути
        log.warning("Не удалось открыть папку в Проводнике: %s", path, exc_info=True)
        return False
