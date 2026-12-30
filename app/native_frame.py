"""Нативный Win32-слой окна: Snap-eligibility безрамочного окна и закрепление поверх.

Здесь же живёт set_window_always_on_top — нативное «поверх остальных» через
SetWindowPos: Qt-шный setWindowFlag(WindowStaysOnTopHint) пересоздаёт окно и
ломает геометрию, WS_THICKFRAME, видео-хост и fullscreen-переходы.

Windows считает окно кандидатом на Aero Snap (Win+←/→, перетаскивание к краям
и углам, превью и перенос на другой монитор), только если у него есть
WS_THICKFRAME — «sizing border». Qt у окна с FramelessWindowHint этот бит
снимает (стиль 0x960B0000), и Snap-менеджер оболочки такое окно отбрасывает:
Win+←/→ ничего не делают, а Win+↑/↓ работают лишь потому, что это системные
SC_MAXIMIZE/SC_RESTORE, доступные любому окну.

Лечение: вернуть ТОЛЬКО бит WS_THICKFRAME и «схлопнуть» non-client area через
WM_NCCALCSIZE, чтобы заголовок и рамка не рисовались. Собственной геометрии,
превью у краёв и переходов между мониторами здесь нет — это всё системное.

Модуль изолирован, как app/resize_edges.py: ни Library, ни mpv о нём не знают,
Qt-виджет приходит параметром. Только win32: на других ОС импорт безопасен,
user32 не поднимается.
"""

import ctypes
import os
import sys
from ctypes import wintypes

IS_WINDOWS: bool = sys.platform == "win32"

WS_THICKFRAME = 0x00040000
GWL_STYLE = -16
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_SIZING = 0x0214
HTCLIENT = 1
# Принудительная перерисовка после сворачивания/восстановления (шаг 96/98).
# RDW_ERASE не ставится: фон не стирается, мерцания нет.
# RDW_ALLCHILDREN НЕ ставится: при нативном дочернем видео-хосте (WA_NativeWindow)
# RedrawWindow с этим флагом возвращает True, но после свёрнуто/развёрнуто
# maximized-окна не восстанавливает синхронизацию экрана — Qt-визуал остаётся
# замороженным до ручного перетаскивания. Без него RDW_FRAME лечит устойчиво.
RDW_INVALIDATE = 0x0001
RDW_UPDATENOW = 0x0100
RDW_FRAME = 0x0400
RDW_REDRAW_FLAGS = RDW_INVALIDATE | RDW_UPDATENOW | RDW_FRAME
WMSZ_LEFT = 1
WMSZ_RIGHT = 2
WMSZ_TOP = 3
WMSZ_TOPLEFT = 4
WMSZ_TOPRIGHT = 5
WMSZ_BOTTOM = 6
WMSZ_BOTTOMLEFT = 7
WMSZ_BOTTOMRIGHT = 8
# Детект оверлея снятия скриншота (Win+Shift+S, Lightshot) — шаг 80.
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MONITOR_DEFAULTTONEAREST = 2
# Хвост класса окна оверлея Win+Shift+S
# (Microsoft-Windows-SnipperCaptureForm-WinShift-S).
SNIP_OVERLAY_CLASS_MARKERS = ("SnipperCaptureForm",)
# Процессы «Ножниц» и других оверлеев снятия скриншота: по ним узнаём
# topmost-окно во весь монитор (или во весь виртуальный экран — как у Lightshot),
# если класс окна не совпал с маркером.
SNIP_TOOL_PROCESS_NAMES = frozenset({
    "screensketch.exe",
    "snippingtool.exe",
    "screenclippinghost.exe",
    "lightshot.exe",
})
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
CLASS_NAME_BUFFER = 256  # WCHAR
PROCESS_PATH_BUFFER = 1024  # WCHAR
NATIVE_MSG_TYPES = (b"windows_generic_MSG", b"windows_dispatcher_MSG")


class MONITORINFO(ctypes.Structure):
    """MONITORINFO: cbSize + rcMonitor/rcWork (RECT) + dwFlags."""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


# user32/kernel32 поднимаются лениво и только на Windows: на других ОС import не падает.
_user32 = None
_kernel32 = None


def _get_user32():
    """Возвращает настроенный user32 (один раз на процесс, 64-битные сигнатуры)."""
    global _user32
    if _user32 is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # Цель — 64-битная Windows (libmpv-2.dll x86_64): LONG_PTR = c_ssize_t.
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [
            wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t
        ]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        # Перерисовка окна и дочерних HWND после восстановления из свёрнутого (шаг 96).
        user32.RedrawWindow.argtypes = [
            wintypes.HWND,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        user32.RedrawWindow.restype = wintypes.BOOL
        # Детект оверлея скриншота (шаг 80): перечисление окон и их геометрия.
        # Тип WNDENUMPROC берётся из той же фабрики: ctypes кэширует прототипы,
        # поэтому в is_screen_selection_overlay_active получается тот же тип.
        user32.EnumWindows.argtypes = [
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
            wintypes.LPARAM,
        ]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetClassNameW.argtypes = [
            wintypes.HWND, wintypes.LPWSTR, ctypes.c_int
        ]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowRect.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.RECT)
        ]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(MONITORINFO)
        ]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        _user32 = user32
    return _user32


def _get_kernel32():
    """Возвращает настроенный kernel32 (один раз на процесс, 64-битные сигнатуры)."""
    global _kernel32
    if _kernel32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        _kernel32 = kernel32
    return _kernel32


def install_native_frame(window) -> bool:
    """Делает безрамочное окно snap-eligible, не меняя его геометрию.

    True — стиль реально изменён; False — не Windows / нет handle / бит уже
    стоит. Идемпотентность обязательна: при установленном WS_THICKFRAME
    SetWindowPos НЕ вызывается, иначе на выходе из fullscreen появился бы
    лишний WM_NCCALCSIZE/Resize и видео-хост получил бы второй ресайз за
    переход (инвариант §5.25/§5.46/§5.49).
    """
    if not IS_WINDOWS:
        return False
    hwnd = int(window.winId())
    if hwnd == 0:
        return False
    user32 = _get_user32()
    style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE) & 0xFFFFFFFF
    if style & WS_THICKFRAME:
        return False  # уже включено: НИ ОДНОГО вызова SetWindowPos
    user32.SetWindowLongPtrW(hwnd, GWL_STYLE, style | WS_THICKFRAME)
    user32.SetWindowPos(
        hwnd,
        None,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )
    return True


def invalidate_and_redraw_window(window) -> bool:
    """Принудительно перерисовывает верхнеуровневое окно (шаг 96/98).

    RedrawWindow с RDW_INVALIDATE|RDW_UPDATENOW|RDW_FRAME без RDW_ERASE и без
    RDW_ALLCHILDREN: помечает область окна (включая non-client/frame) и сразу
    синхронно шлёт WM_PAINT. Нужно после восстановления из свёрнутого, когда
    Qt мог пропустить перерисовку и на экране осталась старая картинка.
    RDW_ALLCHILDREN запрещён: при нативном дочернем видео-хосте (WA_NativeWindow)
    он ломает восстановление синхронизации экрана (проверено на реальном окне,
    normal/maximized): вызов возвращает True, но картинка остаётся замороженной.
    Стиль/геометрия не меняются, SetWindowPos не вызывается — видео-хост mpv
    не дёргается. False — не Windows, HWND ещё 0 или вызов не удался.
    """
    if not IS_WINDOWS:
        return False
    try:
        hwnd = int(window.winId())
        if hwnd == 0:
            return False
        user32 = _get_user32()
        result = user32.RedrawWindow(hwnd, None, None, RDW_REDRAW_FLAGS)
        return bool(result)
    except Exception:
        return False


def set_window_always_on_top(window, enabled: bool) -> bool:
    """«Закрепить окно поверх остальных» нативно, без пересоздания окна.

    Qt-путь `setWindowFlag(WindowStaysOnTopHint, ...)` пересоздаёт (прячет и
    показывает) окно: сбрасывается геометрия и maximized-состояние, теряется
    WS_THICKFRAME (Snap), видео-хост mpv получает лишний Resize, а переход в
    fullscreen/из него ломается. Поэтому закрепление делается одним
    SetWindowPos: HWND_TOPMOST при enabled=True, HWND_NOTOPMOST при False,
    координаты/размеры 0 и флаги SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    (SWP_NOZORDER НЕ ставится — иначе Z-порядок не изменился бы).

    Стиль WS_THICKFRAME не трогается, install_native_frame не вызывается,
    окно не пересоздаётся. False — не Windows, HWND ещё равен 0 (окно не
    создано) или система отвергла вызов; в этом случае ничего не меняется.
    """
    if not IS_WINDOWS:
        return False
    hwnd = int(window.winId())
    if hwnd == 0:
        return False
    user32 = _get_user32()
    result = user32.SetWindowPos(
        hwnd,
        HWND_TOPMOST if enabled else HWND_NOTOPMOST,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )
    return bool(result)


def adjust_aspect_sizing(
    event_type,
    message,
    *,
    numerator: int,
    denominator: int,
    min_width: int,
    min_height: int,
    max_width: int,
    max_height: int,
    current_width: int,
    current_height: int,
) -> tuple[bool, int]:
    """WM_SIZING: подгоняет прямоугольник ресайза под пропорцию numerator/denominator.

    Вызывается из MainWindow.nativeEvent, пока активен PiP. Правка идёт ДО того,
    как Windows применит размер, поэтому окно не «прыгает» между состояниями и
    не мигает: за один шаг системного resize-loop получается ровно 16:9. Работает
    для любого края: тянем за левый/правый — высота считается из ширины, тянем за
    верхний/нижний — ширина из высоты, на углах решает большее смещение.

    Возвращает (True, 1), если сообщение обработано и rect изменён; иначе
    (False, 0). Исключения не пробрасываются: nativeEvent не должен падать.
    """
    if not IS_WINDOWS:
        return (False, 0)
    try:
        et = bytes(event_type)  # QByteArray -> bytes
        if et not in NATIVE_MSG_TYPES:
            return (False, 0)
        address = int(message)  # message — sip.voidptr
        if address == 0:
            return (False, 0)
        msg = wintypes.MSG.from_address(address)
        if msg.message != WM_SIZING:
            return (False, 0)
        rect = wintypes.RECT.from_address(int(msg.lParam))
        left, top = int(rect.left), int(rect.top)
        right, bottom = int(rect.right), int(rect.bottom)
        width = max(1, right - left)
        height = max(1, bottom - top)
        edge = int(msg.wParam)
        if edge in (WMSZ_LEFT, WMSZ_RIGHT):
            width_is_authoritative = True
        elif edge in (WMSZ_TOP, WMSZ_BOTTOM):
            width_is_authoritative = False
        else:
            # Угол: ведущая та ось, которую пользователь сдвинул сильнее.
            width_is_authoritative = abs(width - int(current_width)) >= abs(
                height - int(current_height)
            )
        limit_w = max_width if max_width > 0 else 10**9
        limit_h = max_height if max_height > 0 else 10**9
        left_edges = (WMSZ_LEFT, WMSZ_TOPLEFT, WMSZ_BOTTOMLEFT)
        top_edges = (WMSZ_TOP, WMSZ_TOPLEFT, WMSZ_TOPRIGHT)
        if width_is_authoritative:
            # Ведущая ширина: сначала кламп и неподвижный противоположный край,
            # затем высота из уже итоговой ширины (пропорция не разъезжается).
            width = max(min_width, min(limit_w, width))
            if edge in left_edges:
                left = right - width  # неподвижен правый край
            else:
                right = left + width  # неподвижен левый край
            target_h = max(
                min_height,
                min(limit_h, round(width * denominator / numerator)),
            )
            if edge in top_edges:
                top = bottom - target_h  # неподвижен нижний край
            else:
                bottom = top + target_h  # неподвижен верхний край
        else:
            # Ведущая высота — зеркально.
            height = max(min_height, min(limit_h, height))
            if edge in top_edges:
                top = bottom - height  # неподвижен нижний край
            else:
                bottom = top + height  # неподвижен верхний край
            target_w = max(
                min_width,
                min(limit_w, round(height * numerator / denominator)),
            )
            if edge in left_edges:
                left = right - target_w  # неподвижен правый край
            else:
                right = left + target_w  # неподвижен левый край
        rect.left = left
        rect.top = top
        rect.right = right
        rect.bottom = bottom
        return (True, 1)
    except Exception:
        return (False, 0)


def handle_native_message(event_type, message) -> tuple[bool, int]:
    """Обработчик для MainWindow.nativeEvent.

    WM_NCCALCSIZE → (True, 0) только при wParam != 0: клиентская область =
    прямоугольник окна, Windows не рисует заголовок/рамку. При wParam == 0
    возвращается (False, 0): валидацию клиентской области делает Qt/DefWindowProc
    (шаг 96; истинная причина зависания после сворачивания — RDW_ALLCHILDREN при
    нативном видео-хосте, см. invalidate_and_redraw_window, шаг 98). WM_NCHITTEST
    → (True, HTCLIENT): вся мышь остаётся у Qt (свои ручки ресайза, свой
    тайтл-бар), во fullscreen окно нельзя растянуть за системный бордюр.

    Всё остальное — (False, 0): другие сообщения не перехватываются, иначе
    сломаются минимизация/закрытие/максимизация. super().nativeEvent(...) в
    PyQt6 6.12 аварийно завершает процесс, а исключение наружу тоже даёт abort,
    поэтому try/except внутри и «не обработано» = (False, 0). От полей окна
    функция не зависит: её могут вызвать на самых ранних сообщениях создания.
    """
    if not IS_WINDOWS:
        return (False, 0)
    try:
        et = bytes(event_type)  # QByteArray -> bytes
        if et not in NATIVE_MSG_TYPES:
            return (False, 0)
        address = int(message)  # message — sip.voidptr
        if address == 0:
            return (False, 0)  # нулевой указатель нельзя разыменовывать
        msg = wintypes.MSG.from_address(address)
        if msg.message == WM_NCCALCSIZE:
            if msg.wParam != 0:
                return (True, 0)
            return (False, 0)
        if msg.message == WM_NCHITTEST:
            return (True, HTCLIENT)
    except Exception:
        return (False, 0)
    return (False, 0)


# --- Детект оверлея снятия скриншота (Win+Shift+S, Lightshot; шаг 80) ----------
# PiP-полосы поднимаются на каждом place(), поэтому при topmost-оверлее
# скриншота они лезли выше него. Главное окно на время оверлея снимает topmost и
# прячет полосы, а детект живёт здесь: только Win32, без Qt-геометрии.


def _window_class_name(hwnd) -> str:
    """Имя класса окна; при любой ошибке — пустая строка."""
    try:
        user32 = _get_user32()
        buffer = ctypes.create_unicode_buffer(CLASS_NAME_BUFFER)
        length = user32.GetClassNameW(hwnd, buffer, CLASS_NAME_BUFFER)
        if length <= 0:
            return ""
        return buffer.value
    except Exception:
        return ""


def _window_process_basename(hwnd) -> str:
    """Имя exe-файла процесса окна в нижнем регистре; любая неудача — "".

    GetWindowThreadProcessId → OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) →
    QueryFullProcessImageNameW → basename. Хендл закрывается в finally всегда,
    даже если путь получить не удалось.
    """
    kernel32 = None
    handle = None
    try:
        user32 = _get_user32()
        kernel32 = _get_kernel32()
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == 0:
            return ""
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
        )
        if not handle:
            return ""
        buffer = ctypes.create_unicode_buffer(PROCESS_PATH_BUFFER)
        size = wintypes.DWORD(PROCESS_PATH_BUFFER)
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return ""
        return os.path.basename(buffer.value).lower()
    except Exception:
        return ""
    finally:
        if kernel32 is not None and handle:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass


def _window_covers_its_monitor(hwnd) -> bool:
    """True, если окно занимает весь свой монитор (допуск ±2 px по стороне).

    Сравниваются ТОЛЬКО Win32-координаты GetWindowRect и rcMonitor
    (физические пиксели): на мониторах с масштабом 125/150 % логические
    координаты Qt с ними не совпадут, поэтому Qt-геометрию сюда не передают.
    """
    try:
        user32 = _get_user32()
        monitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return False
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return False
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        monitor_rect = info.rcMonitor
        tolerance = 2  # px на каждую сторону
        return (
            abs(int(rect.left) - int(monitor_rect.left)) <= tolerance
            and abs(int(rect.top) - int(monitor_rect.top)) <= tolerance
            and abs(int(rect.right) - int(monitor_rect.right)) <= tolerance
            and abs(int(rect.bottom) - int(monitor_rect.bottom)) <= tolerance
        )
    except Exception:
        return False


def _window_covers_virtual_screen(hwnd) -> bool:
    """True, если окно покрывает ВЕСЬ виртуальный экран (допуск ±2 px).

    Некоторые оверлеи снятия скриншота (например, Lightshot) растягиваются
    сразу на все мониторы: такое окно не совпадает ни с одним rcMonitor из
    `MonitorFromWindow`, но оно полноэкранное и topmost. Сравнение — снова
    только Win32-координаты (физические пиксели), без Qt-геометрии.
    """
    try:
        user32 = _get_user32()
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        if width <= 0 or height <= 0:
            return False
        tolerance = 2  # px на каждую сторону
        return (
            abs(int(rect.left) - left) <= tolerance
            and abs(int(rect.top) - top) <= tolerance
            and abs(int(rect.right) - (left + width)) <= tolerance
            and abs(int(rect.bottom) - (top + height)) <= tolerance
        )
    except Exception:
        return False


def is_screen_selection_overlay_active() -> bool:
    """True, если на экране оверлей снятия скриншота (Win+Shift+S, Lightshot).

    Детект по двум признакам: имя класса окна содержит маркер из
    `SNIP_OVERLAY_CLASS_MARKERS` (Microsoft-Windows-SnipperCaptureForm-WinShift-S)
    ЛИБО видимое topmost-окно занимает весь свой монитор или ВЕСЬ виртуальный
    экран (Lightshot растягивается на все мониторы), а его процесс — один из
    `SNIP_TOOL_PROCESS_NAMES`. Не Windows → False. Любое исключение → False:
    функция вызывается из таймера и бросать из неё нельзя.
    """
    if not IS_WINDOWS:
        return False
    try:
        user32 = _get_user32()
        wndenumproc = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )
        found = False

        def _callback(hwnd, _lparam):
            nonlocal found
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                class_name = _window_class_name(hwnd).lower()
                if any(
                    marker.lower() in class_name
                    for marker in SNIP_OVERLAY_CLASS_MARKERS
                ):
                    found = True
                    return False  # остановить перечисление
                ex_style = (
                    user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
                )
                if (
                    ex_style & WS_EX_TOPMOST
                    and (
                        _window_covers_its_monitor(hwnd)
                        or _window_covers_virtual_screen(hwnd)
                    )
                    and _window_process_basename(hwnd) in SNIP_TOOL_PROCESS_NAMES
                ):
                    found = True
                    return False  # остановить перечисление
            except Exception:
                return True
            return True

        # Ссылка на callback обязана жить до конца EnumWindows: без неё ctypes
        # освободил бы тромполин, и перечисление упало бы.
        callback = wndenumproc(_callback)
        user32.EnumWindows(callback, 0)
        return found
    except Exception:
        return False
