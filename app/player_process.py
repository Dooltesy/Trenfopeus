"""Точечная остановка плеера этой папки перед сборкой (только Windows).

Зачем модуль существует. Играющий плеер держит свои файлы открытыми, поэтому
`compile.bat` обязан снять его ПЕРЕД удалением `dist\\Trenfopeus` и сборкой. Старый
подход «убить все процессы с именем образа» (`kill /F /IM Trenfopeus.exe`) бил по
всем копиям сразу: у портативного плеера легко открыт второй экземпляр из другой
папки, и он гас бы вместе с целевым. Здесь завершаются ТОЛЬКО процессы, у которых
ПОЛНЫЙ путь образа совпадает с заданным путём exe (`same_exe_pids`), а имя файла
(`PLAYER_EXE_NAME`) и вовсе не участвует в сравнении.

Модуль намеренно изолирован: только стандартная библиотека (`ctypes`, `os`, `sys`,
`time`, `logging`, `pathlib`, `argparse`), ни Qt, ни `app.*`. Поэтому его можно
запускать как `python -m app.player_process` из bat-файла, не поднимая GUI
приложения. Windows-специфика — win32 через ctypes с ЛЕНИВОЙ загрузкой kernel32
(тот же приём, что `_get_user32()` в `app/native_frame.py`): на других ОС импорт
модуля безопасен, а все функции возвращают пустые списки / `main` → 0.
"""

import argparse
import ctypes
import logging
import os
import sys
import time
from collections.abc import Iterable
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger(__name__)

# Имя exe в папке сборки (используется только для построения пути, не для сравнения
# процессов: сравнение всегда по полному пути образа).
PLAYER_EXE_NAME = "Trenfopeus.exe"
IS_WINDOWS: bool = sys.platform == "win32"
# Сколько ждать фактического исчезновения завершённых процессов и как часто опрашивать
TERMINATE_TIMEOUT_S = 10.0
POLL_INTERVAL_S = 0.1
# Флаги Win32 (значения из winnt.h; константами, чтобы модуль не тянул wintypes-константы)
TH32CS_SNAPPROCESS = 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x1
# Буфер под ПОЛНЫЙ путь образа процесса (QueryFullProcessImageNameW), в символах
PATH_BUFFER_CHARS = 32768
# CreateToolhelp32Snapshot при ошибке отдаёт INVALID_HANDLE_VALUE: на 64-битной Windows
# это -1, приведённый к указателю (0xFFFFFFFFFFFFFFFF), поэтому сравниваем с .value
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    """PROCESSENTRY32W: поля строго в порядке Win32 (иначе PID и путь «съедут»).

    th32DefaultHeapID — ULONG_PTR, то есть машинное слово: c_size_t, а НЕ c_ulong
    (на 64-битной Windows c_ulong = 4 байта, и все следующие поля сместились бы).
    """

    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


# kernel32 поднимается лениво и только на Windows: на других ОС import не падает.
_kernel32 = None


def _get_kernel32():
    """Возвращает настроенный kernel32 (один раз на процесс, все сигнатуры заданы).

    argtypes/restype задаются РОВНО ОДИН РАЗ: 64-битные HANDLE нельзя оставлять
    int-ами по умолчанию — ctypes обрезал бы указатель до 32 бит.
    """
    global _kernel32
    if _kernel32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESSENTRY32W),
        ]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESSENTRY32W),
        ]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateProcess.restype = wintypes.BOOL
        _kernel32 = kernel32
    return _kernel32


def player_exe_path(base_dir: str | os.PathLike) -> Path:
    """Путь к exe плеера внутри папки сборки; существование НЕ проверяется.

    Нужен вызывающей стороне (compile.bat передаёт путь строкой), а не сверке
    процессов: сверка всегда идёт по полному нормализованному пути.
    """
    return Path(base_dir) / PLAYER_EXE_NAME


def same_exe_pids(
    exe_path: str | os.PathLike,
    exclude_pids: Iterable[int] = (),
) -> list[int]:
    """PID процессов, чей ПОЛНЫЙ путь образа равен exe_path (нормализованно).

    Сравнение — `normcase(abspath(путь))`: регистр и относительные сегменты пути не
    важны, а имя файла само по себе НЕ сравнивается никогда (иначе погасили бы копию
    из другой папки). Не Windows, снимок процессов не открылся или любое исключение
    → пустой список + запись в лог: наружу исключения не выходят, вызывающая сторона
    (compile.bat) получает «нечего закрывать» и продолжает сборку.
    """
    if not IS_WINDOWS:
        return []
    try:
        target = _normalized_exe(exe_path)
        excluded = {int(pid) for pid in exclude_pids}
        matches: list[int] = []
        for pid, image_path in _iter_process_paths():
            if pid in excluded:
                continue
            if _normalized_exe(image_path) == target:
                matches.append(pid)
        return matches
    except Exception:  # noqa: BLE001 — перечисление процессов не должно ронять сборку
        log.warning("Не удалось найти процессы по пути %s", exe_path, exc_info=True)
        return []


def stop_exe_players(
    exe_path: str | os.PathLike,
    timeout_s: float = TERMINATE_TIMEOUT_S,
) -> tuple[list[int], list[int]]:
    """Завершает процессы ТОЛЬКО с этим путём образа и ждёт их исчезновения.

    Шаги: (1) найти PID по полному пути образа, свой PID исключён; (2) каждому —
    TerminateProcess (неудача доступа → `log.warning`, PID не попадает в список
    завершённых); (3) подождать фактического исчезновения, опрашивая снимок процессов
    раз в POLL_INTERVAL_S, но не дольше timeout_s; (4) вернуть пару
    (завершённые, всё ещё живые).

    Ждём ВСЕ найденные PID, а не только успешно завершённые: процесс, к которому нет
    доступа, всё равно жив, и «всё ещё живые» обязан его показать — иначе compile.bat
    решил бы, что папка свободна, и упал бы на удалении `dist\\Trenfopeus`.
    """
    if not IS_WINDOWS:
        return ([], [])
    own_pid = os.getpid()
    pids = same_exe_pids(exe_path, exclude_pids=[own_pid])
    if not pids:
        return ([], [])
    terminated: list[int] = []
    for pid in pids:
        if _terminate(pid):
            terminated.append(pid)
    # сразу после TerminateProcess часть процессов уже мертва — не ждём зря тик
    remaining = _still_alive(exe_path, pids)
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while remaining and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_S)
        remaining = _still_alive(exe_path, remaining)
    return (terminated, remaining)


def main(argv: list[str] | None = None) -> int:
    """CLI для compile.bat: `python -m app.player_process --stop <путь к exe>`.

    Коды выхода: 0 — живых целевых процессов не осталось (в том числе «нечего
    закрывать») и любой вызов на не-Windows; 1 — после таймаута кто-то из целевых
    процессов ещё жив; 2 — ошибка аргументов (штатный argparse).
    """
    parser = argparse.ArgumentParser(
        prog="python -m app.player_process",
        description=(
            "Останавливает процессы плеера ТОЛЬКО из указанной папки: сверяется "
            "полный путь образа, а не имя exe."
        ),
    )
    parser.add_argument(
        "--stop",
        required=True,
        metavar="EXE",
        help="полный путь к Trenfopeus.exe этой папки",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=TERMINATE_TIMEOUT_S,
        metavar="SECONDS",
        help=f"сколько секунд ждать завершения (по умолчанию {TERMINATE_TIMEOUT_S})",
    )
    args = parser.parse_args(argv)
    # CWD — корень репозитория (compile.bat делает cd /d %~dp0): путь резолвится от него
    exe_path = Path(args.stop).resolve()
    if not IS_WINDOWS:
        print("Остановлено процессов: 0")
        return 0
    terminated, alive = stop_exe_players(exe_path, timeout_s=args.timeout)
    print(f"Остановлено процессов: {len(terminated)}")
    if alive:
        print("Не удалось остановить PID: " + ", ".join(str(pid) for pid in sorted(alive)))
        return 1
    return 0


# --- Внутреннее ---


def _normalized_exe(path: str | os.PathLike) -> str:
    """Полный нормализованный путь для сравнения: normcase(abspath(path))."""
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _still_alive(exe_path: str | os.PathLike, pids: list[int]) -> list[int]:
    """Из pids оставляет те, что всё ещё живы (по свежему снимку процессов)."""
    if not pids:
        return []
    alive = set(same_exe_pids(exe_path, exclude_pids=[os.getpid()]))
    return [pid for pid in pids if pid in alive]


def _iter_process_paths() -> list[tuple[int, str]]:
    """Снимок процессов Windows: список пар (PID, полный путь образа).

    Перечисление через `CreateToolhelp32Snapshot` + `Process32FirstW`/`Process32NextW`;
    путь берётся `QueryFullProcessImageNameW` (доступ PROCESS_QUERY_LIMITED_INFORMATION —
    его хватает и для процессов с повышенными правами). PID 0 (Idle) и 4 (System)
    пропускаются сразу: пути у них нет, а OpenProcess всё равно откажет.
    Любая ошибка → пустой список + `log.warning`, наружу ничего не бросается.
    """
    if not IS_WINDOWS:
        return []
    try:
        kernel32 = _get_kernel32()
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == INVALID_HANDLE_VALUE:
            log.warning("Не удалось открыть снимок процессов Windows")
            return []
        found: list[tuple[int, str]] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            has_entry = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while has_entry:
                pid = int(entry.th32ProcessID)
                if pid not in (0, 4):
                    image_path = _process_image_path(kernel32, pid)
                    if image_path:
                        found.append((pid, image_path))
                has_entry = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            # снимок — настоящий handle: без CloseHandle утекал бы на каждый вызов
            kernel32.CloseHandle(snapshot)
        return found
    except Exception:  # noqa: BLE001 — перечисление процессов не должно ронять сборку
        log.warning("Не удалось перечислить процессы Windows", exc_info=True)
        return []


def _process_image_path(kernel32, pid: int) -> str | None:
    """Полный путь образа процесса по PID; None — нет доступа/путь не прочитался."""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None  # системный/защищённый процесс: это нормально, молча пропускаем
    try:
        buffer = ctypes.create_unicode_buffer(PATH_BUFFER_CHARS)
        size = wintypes.DWORD(PATH_BUFFER_CHARS)
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return None
        return buffer.value[: size.value]
    finally:
        kernel32.CloseHandle(handle)


def _terminate(pid: int) -> bool:
    """TerminateProcess по PID: True — вызов принят; False — доступ/ошибка (в лог)."""
    if not IS_WINDOWS:
        return False
    try:
        kernel32 = _get_kernel32()
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not handle:
            log.warning("Нет доступа к процессу PID %s для завершения", pid)
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 — неудача одного PID не должна ломать остановку
        log.warning("Не удалось завершить процесс PID %s", pid, exc_info=True)
        return False


if __name__ == "__main__":
    raise SystemExit(main())
