"""Слой данных настраиваемых горячих клавиш (hotkeys.txt в корне проекта).

Только стандартная библиотека: модуль не зависит от PyQt6 и localization.
Хранит реестр действий, парсит/сериализует клавиши и одновременные сочетания
(до 2 обычных клавиш + модификаторы Ctrl/Alt/Shift), читает и атомарно пишет
пользовательский файл hotkeys.txt, анализирует конфликты между действиями.

Формат hotkeys.txt (UTF-8):
    # Trenfopeus hotkeys (action=key)
    area_active_track=F1
    playback_toggle=Space
    ...
Строки `action_id=key` пишутся для всех действий в порядке ACTIONS; пустые
строки и строки с `#` игнорируются, неизвестные action_id игнорируются,
невалидное значение или отсутствующее действие дают дефолт, из дубликатов
побеждает последнее валидное значение.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from app.paths import BASE_DIR

HOTKEYS_FILENAME = "hotkeys.txt"
HOTKEYS_PATH = BASE_DIR / HOTKEYS_FILENAME
FILE_HEADER = "# Trenfopeus hotkeys (action=key)"

# Категории действий (порядок важен для UI)
CATEGORY_ACTIVE_TRACK = "active_track"
CATEGORY_CONTROLS = "controls"
CATEGORY_TRACK_LIST = "track_list"
CATEGORY_POPUPS = "popups"
CATEGORY_ORDER: tuple[str, ...] = (
    CATEGORY_ACTIVE_TRACK,
    CATEGORY_CONTROLS,
    CATEGORY_TRACK_LIST,
    CATEGORY_POPUPS,
)
CATEGORY_TITLE_KEYS: dict[str, str] = {
    CATEGORY_ACTIVE_TRACK: "settings.hotkeys.category.active_track",
    CATEGORY_CONTROLS: "settings.hotkeys.category.controls",
    CATEGORY_TRACK_LIST: "settings.hotkeys.category.track_list",
    CATEGORY_POPUPS: "settings.hotkeys.category.popups",
}
TRACK_LIST_FOOTER_GROUP = "track_list_footer"


@dataclass
class HotkeyAction:
    """Описание действия, которому назначается горячая клавиша/сочетание."""

    id: str
    category: str
    title_key: str
    default: str
    is_area_switch: bool = False
    conflict_group: str = ""


ACTIONS: tuple[HotkeyAction, ...] = (
    HotkeyAction(
        "area_active_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.area_active_track",
        "F1",
        is_area_switch=True,
    ),
    HotkeyAction(
        "playback_toggle",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.playback_toggle",
        "Space",
    ),
    HotkeyAction(
        "fullscreen_toggle",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.fullscreen_toggle",
        "F",
    ),
    HotkeyAction(
        "volume_up",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.volume_up",
        "Up",
    ),
    HotkeyAction(
        "volume_down",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.volume_down",
        "Down",
    ),
    HotkeyAction(
        "seek_backward",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.seek_backward",
        "Left",
    ),
    HotkeyAction(
        "seek_forward",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.seek_forward",
        "Right",
    ),
    HotkeyAction(
        "seek_start",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.seek_start",
        "Insert",
    ),
    HotkeyAction(
        "active_loop_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_loop_track",
        "Z",
    ),
    HotkeyAction(
        "active_mute_toggle",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_mute_toggle",
        "V",
    ),
    HotkeyAction(
        "active_previous_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_previous_track",
        "Ctrl+Left",
    ),
    HotkeyAction(
        "active_next_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_next_track",
        "Ctrl+Right",
    ),
    HotkeyAction(
        "active_stop_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_stop_track",
        "S",
    ),
    HotkeyAction(
        "active_archive_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_archive_track",
        "O",
    ),
    HotkeyAction(
        "active_hide_track",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_hide_track",
        "P",
    ),
    HotkeyAction(
        "active_edit_title",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_edit_title",
        "G",
    ),
    HotkeyAction(
        "active_edit_description",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_edit_description",
        "H",
    ),
    HotkeyAction(
        "active_edit_tags",
        CATEGORY_ACTIVE_TRACK,
        "settings.hotkeys.action.active_edit_tags",
        "J",
    ),
    HotkeyAction(
        "area_controls",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.area_controls",
        "F2",
        is_area_switch=True,
    ),
    HotkeyAction(
        "switch_queue",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.switch_queue",
        "Q",
    ),
    HotkeyAction(
        "switch_all_tracks",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.switch_all_tracks",
        "A",
    ),
    HotkeyAction(
        "edit_player_name",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.edit_player_name",
        "F12",
    ),
    HotkeyAction(
        "pin_toggle",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.pin_toggle",
        "F5",
    ),
    HotkeyAction(
        "open_settings",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.open_settings",
        "F6",
    ),
    HotkeyAction(
        "toggle_mini",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.toggle_mini",
        "F7",
    ),
    HotkeyAction(
        "toggle_pip",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.toggle_pip",
        "F8",
    ),
    HotkeyAction(
        "open_no_tag",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.open_no_tag",
        "L",
    ),
    HotkeyAction(
        "open_archive",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.open_archive",
        ";",
    ),
    HotkeyAction(
        "previous_tag",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.previous_tag",
        "Shift+Left",
    ),
    HotkeyAction(
        "next_tag",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.next_tag",
        "Shift+Right",
    ),
    HotkeyAction(
        "focus_search",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.focus_search",
        "S",
    ),
    HotkeyAction(
        "toggle_manual_sort",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.toggle_manual_sort",
        "Y",
    ),
    HotkeyAction(
        "shuffle_playlist",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.shuffle_playlist",
        "X",
    ),
    HotkeyAction(
        "playlist_loop_toggle",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.playlist_loop_toggle",
        "Z",
    ),
    HotkeyAction(
        "loop_shuffle_toggle",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.loop_shuffle_toggle",
        "C",
    ),
    HotkeyAction(
        "open_tags_popup",
        CATEGORY_CONTROLS,
        "settings.hotkeys.action.open_tags_popup",
        "T",
    ),
    HotkeyAction(
        "area_track_list",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.area_track_list",
        "F3",
        is_area_switch=True,
    ),
    HotkeyAction(
        "select_prev_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.select_prev_track",
        "Ctrl+Up",
    ),
    HotkeyAction(
        "select_next_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.select_next_track",
        "Ctrl+Down",
    ),
    HotkeyAction(
        "list_edit_title",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_edit_title",
        "G",
    ),
    HotkeyAction(
        "list_edit_description",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_edit_description",
        "H",
    ),
    HotkeyAction(
        "list_edit_tags",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_edit_tags",
        "J",
    ),
    HotkeyAction(
        "list_add_queue",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_add_queue",
        "D",
    ),
    HotkeyAction(
        "list_add_queue_next",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_add_queue_next",
        "Ctrl+D",
    ),
    HotkeyAction(
        "list_play_playlist",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_play_playlist",
        "W",
    ),
    HotkeyAction(
        "list_play_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_play_track",
        "E",
    ),
    HotkeyAction(
        "list_archive_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_archive_track",
        "O",
    ),
    HotkeyAction(
        "list_hide_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_hide_track",
        "P",
    ),
    HotkeyAction(
        "list_reveal_file",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_reveal_file",
        "/",
    ),
    HotkeyAction(
        "list_goto_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_goto_track",
        ".",
    ),
    HotkeyAction(
        "list_move_up",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_move_up",
        "Shift+Up",
    ),
    HotkeyAction(
        "list_move_down",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_move_down",
        "Shift+Down",
    ),
    HotkeyAction(
        "list_toggle_selection",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_toggle_selection",
        "B",
    ),
    HotkeyAction(
        "list_range_selection",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_range_selection",
        "Shift+B",
    ),
    HotkeyAction(
        "list_clear_selection",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_clear_selection",
        "N",
    ),
    HotkeyAction(
        "list_select_all",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.list_select_all",
        "M",
    ),
    HotkeyAction(
        "footer_move_up",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_move_up",
        "Shift+Up",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "footer_move_down",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_move_down",
        "Shift+Down",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "footer_add_queue",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_add_queue",
        "D",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "footer_add_queue_next",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_add_queue_next",
        "Ctrl+D",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "footer_edit_tags",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_edit_tags",
        "J",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "footer_hide_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_hide_track",
        "P",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "footer_archive_track",
        CATEGORY_TRACK_LIST,
        "settings.hotkeys.action.footer_archive_track",
        "O",
        conflict_group=TRACK_LIST_FOOTER_GROUP,
    ),
    HotkeyAction(
        "popup_up",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_up",
        "Up",
    ),
    HotkeyAction(
        "popup_down",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_down",
        "Down",
    ),
    HotkeyAction(
        "popup_left",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_left",
        "Left",
    ),
    HotkeyAction(
        "popup_right",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_right",
        "Right",
    ),
    HotkeyAction(
        "popup_tab_info",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_tab_info",
        "1",
    ),
    HotkeyAction(
        "popup_tab_visual",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_tab_visual",
        "2",
    ),
    HotkeyAction(
        "popup_tab_parameters",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_tab_parameters",
        "3",
    ),
    HotkeyAction(
        "popup_tab_hotkeys",
        CATEGORY_POPUPS,
        "settings.hotkeys.action.popup_tab_hotkeys",
        "4",
    ),
)
ACTIONS_BY_ID: dict[str, HotkeyAction] = {action.id: action for action in ACTIONS}

# --- Модель клавиш и сочетаний ---

# Фиксированный порядок модификаторов в канонической строке
MODIFIER_ORDER: tuple[str, ...] = ("Ctrl", "Alt", "Shift")

# Обычные клавиши в фиксированном порядке токенов (для стабильной сортировки)
KEY_TOKENS: tuple[str, ...] = (
    tuple(chr(code) for code in range(ord("A"), ord("Z") + 1))
    + tuple(f"F{index}" for index in range(1, 25))
    + (
        "Up",
        "Down",
        "Left",
        "Right",
        "Space",
        "Insert",
        "Home",
        "End",
        "PageUp",
        "PageDown",
        "Delete",
        "Backspace",
        "Tab",
        ":",
        "?",
        ">",
        ";",
        "/",
        ".",
    )
)

# Символьные OEM-клавиши: физический Shift неявный и в комбинацию не пишется
SHIFT_SYMBOL_TOKENS: frozenset[str] = frozenset({":", "?", ">"})

# Зарезервированные/запрещённые для назначения токены (распознаются, но не валидны)
RESERVED_TOKENS: tuple[str, ...] = ("Esc", "Enter") + tuple(str(d) for d in range(10))
# Шаг 134: цифры 0–9 разрешены в сочетаниях только действиям категории popups.
DIGIT_TOKENS: tuple[str, ...] = tuple(str(d) for d in range(10))
_ESC_ENTER_TOKENS: tuple[str, ...] = ("Esc", "Enter")

_MODIFIER_LOOKUP: dict[str, str] = {m.lower(): m for m in MODIFIER_ORDER}
_FORBIDDEN_MODIFIERS: frozenset[str] = frozenset(
    {"win", "meta", "super", "windows", "cmd", "lwin", "rwin"}
)
_KEY_LOOKUP: dict[str, str] = {token.lower(): token for token in KEY_TOKENS}
_DIGIT_LOOKUP: dict[str, str] = {token.lower(): token for token in DIGIT_TOKENS}
_RESERVED_LOOKUP: dict[str, str] = {token.lower(): token for token in RESERVED_TOKENS}
_RESERVED_LOOKUP.update({"escape": "Esc", "return": "Enter"})
_ESC_ENTER_LOOKUP: dict[str, str] = {
    token.lower(): token for token in _ESC_ENTER_TOKENS
}
_ESC_ENTER_LOOKUP.update({"escape": "Esc", "return": "Enter"})
_KEY_ORDER_INDEX: dict[str, int] = {token: i for i, token in enumerate(KEY_TOKENS)}
_ALL_KEY_ORDER_INDEX: dict[str, int] = {
    token: i for i, token in enumerate(KEY_TOKENS + DIGIT_TOKENS)
}

DISPLAY_TOKENS: dict[str, str] = {
    "Up": "↑",
    "Down": "↓",
    "Left": "←",
    "Right": "→",
}


def _normalize_modifier(token: object) -> str | None:
    """Каноническое имя модификатора (Ctrl/Alt/Shift) или None."""
    if not isinstance(token, str):
        return None
    return _MODIFIER_LOOKUP.get(token.strip().lower())


def _normalize_key(token: object) -> str | None:
    """Канонический токен обычной (назначаемой) клавиши или None."""
    if not isinstance(token, str):
        return None
    return _KEY_LOOKUP.get(token.strip().lower())


def token_requires_shift(token: object) -> bool:
    """True для символьных клавиш `:`, `?`, `>`, требующих неявный Shift."""
    if not isinstance(token, str):
        return False
    return _normalize_key(token) in SHIFT_SYMBOL_TOKENS


def _canonical_from_tokens(
    modifiers: Iterable[str], keys: Iterable[str], allow_digits: bool = False
) -> str | None:
    """Собирает каноническую строку из уже нормализованных списков токенов."""
    order_index = _ALL_KEY_ORDER_INDEX if allow_digits else _KEY_ORDER_INDEX
    mods: list[str] = []
    for modifier in modifiers:
        if modifier not in MODIFIER_ORDER or modifier in mods:
            return None
        mods.append(modifier)
    key_list: list[str] = []
    for key in keys:
        if key not in order_index or key in key_list:
            return None
        key_list.append(key)
    if not key_list or len(key_list) > 2:
        return None
    if "Shift" in mods and any(key in SHIFT_SYMBOL_TOKENS for key in key_list):
        return None
    mods.sort(key=MODIFIER_ORDER.index)
    key_list.sort(key=order_index.__getitem__)
    return "+".join([*mods, *key_list])


def parse_combo(
    text: str, allow_digits: bool = False
) -> tuple[frozenset[str], frozenset[str]] | None:
    """Разбирает строку сочетания в (модификаторы, обычные клавиши).

    Возвращает None для невалидной/запрещённой комбинации: пустая строка,
    Win/Meta, Esc/Enter, цифры (если allow_digits=False), чисто модификаторная
    комбинация, 0 или >2 обычных клавиш, дубликаты, неизвестные токены.
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    parts = [part.strip() for part in stripped.split("+")]
    if any(not part for part in parts):
        return None
    modifiers: list[str] = []
    keys: list[str] = []
    seen: set[str] = set()
    for part in parts:
        lowered = part.lower()
        if lowered in _FORBIDDEN_MODIFIERS:
            return None
        if lowered in _MODIFIER_LOOKUP:
            modifier = _MODIFIER_LOOKUP[lowered]
            if modifier in modifiers or modifier in seen:
                return None
            modifiers.append(modifier)
            seen.add(modifier)
            continue
        if lowered in _ESC_ENTER_LOOKUP:
            return None
        if lowered in _DIGIT_LOOKUP:
            if not allow_digits:
                return None
            key = _DIGIT_LOOKUP[lowered]
        else:
            key = _KEY_LOOKUP.get(lowered)
        if key is None or key in keys or key in seen:
            return None
        keys.append(key)
        seen.add(key)
    if not keys or len(keys) > 2:
        return None
    if "Shift" in modifiers and any(key in SHIFT_SYMBOL_TOKENS for key in keys):
        return None
    return frozenset(modifiers), frozenset(keys)


def format_combo(
    modifiers: Iterable[str], keys: Iterable[str], allow_digits: bool = False
) -> str | None:
    """Валидирует и формирует каноническую строку сочетания или None."""
    try:
        mod_tokens = list(modifiers)
        key_tokens = list(keys)
    except TypeError:
        return None
    normalized_mods: list[str] = []
    for token in mod_tokens:
        if isinstance(token, str) and token.strip().lower() in _FORBIDDEN_MODIFIERS:
            return None
        modifier = _normalize_modifier(token)
        if modifier is None:
            return None
        normalized_mods.append(modifier)
    normalized_keys: list[str] = []
    for token in key_tokens:
        lowered = token.strip().lower() if isinstance(token, str) else None
        if lowered in _ESC_ENTER_LOOKUP:
            return None
        if lowered in _DIGIT_LOOKUP:
            if not allow_digits:
                return None
            key = _DIGIT_LOOKUP[lowered]
        else:
            key = _normalize_key(token)
        if key is None:
            return None
        normalized_keys.append(key)
    return _canonical_from_tokens(
        normalized_mods, normalized_keys, allow_digits=allow_digits
    )


def canonicalize_combo(text: str, allow_digits: bool = False) -> str | None:
    """Parse + format: каноническая строка сочетания или None."""
    parsed = parse_combo(text, allow_digits=allow_digits)
    if parsed is None:
        return None
    modifiers, keys = parsed
    return format_combo(modifiers, keys, allow_digits=allow_digits)


def display_combo(text: str, allow_digits: bool = False) -> str:
    """Человекочитаемая подпись для кнопки; неизвестное возвращается как есть."""
    if not isinstance(text, str):
        return ""
    canonical = canonicalize_combo(text, allow_digits=allow_digits)
    if canonical is None:
        return text
    parts = [DISPLAY_TOKENS.get(part, part) for part in canonical.split("+")]
    return "+".join(parts)


# --- Windows VK коды ---

_VK_TO_TOKEN: dict[int, str] = {}
for _vk in range(0x41, 0x5A + 1):
    _VK_TO_TOKEN[_vk] = chr(_vk)
for _index in range(1, 24 + 1):
    _VK_TO_TOKEN[0x70 + _index - 1] = f"F{_index}"
_VK_TO_TOKEN.update(
    {
        0x25: "Left",
        0x26: "Up",
        0x27: "Right",
        0x28: "Down",
        0x20: "Space",
        0x2D: "Insert",
        0x24: "Home",
        0x23: "End",
        0x21: "PageUp",
        0x22: "PageDown",
        0x2E: "Delete",
        0x08: "Backspace",
        0x09: "Tab",
        0x1B: "Esc",
        0x0D: "Enter",
        0xBA: ";",
        0xBF: "/",
        0xBE: ".",
    }
)
for _digit in range(10):
    _VK_TO_TOKEN[0x30 + _digit] = str(_digit)

_TOKEN_TO_VK: dict[str, int] = {token: vk for vk, token in _VK_TO_TOKEN.items()}
# Старые символы : ? > — те же физические OEM-клавиши с явным Shift.
_TOKEN_TO_VK.update({":": 0xBA, "?": 0xBF, ">": 0xBE})
# Для combo_from_vk: при физическом Shift OEM-клавиши дают старые символы.
_SHIFT_OEM_VK_TO_TOKEN: dict[int, str] = {0xBA: ":", 0xBF: "?", 0xBE: ">"}


def vk_to_token(vk: int) -> str | None:
    """Windows VK код → канонический токен клавиши (включая зарезервированные)."""
    if isinstance(vk, bool) or not isinstance(vk, int):
        return None
    return _VK_TO_TOKEN.get(vk)


def token_to_vk(token: str) -> int | None:
    """Канонический (или в другом регистре) токен клавиши → Windows VK код."""
    if not isinstance(token, str):
        return None
    lowered = token.strip().lower()
    if lowered in _RESERVED_LOOKUP:
        return _TOKEN_TO_VK.get(_RESERVED_LOOKUP[lowered])
    key = _KEY_LOOKUP.get(lowered)
    if key is None:
        return None
    return _TOKEN_TO_VK.get(key)


def combo_from_vk(
    vks: Iterable[int],
    ctrl: bool = False,
    alt: bool = False,
    shift: bool = False,
    meta: bool = False,
    allow_digits: bool = False,
) -> str | None:
    """Собирает каноническую комбинацию из удерживаемых VK и флагов модификаторов.

    meta=True, неизвестный/зарезервированный VK, цифровой VK (если
    allow_digits=False), дубликаты, >2 клавиш или отсутствие обычных клавиш → None.
    """
    if meta:
        return None
    try:
        vk_list = list(vks)
    except TypeError:
        return None
    keys: list[str] = []
    for vk in vk_list:
        token = vk_to_token(vk)
        if token is not None and shift:
            token = _SHIFT_OEM_VK_TO_TOKEN.get(vk, token)
        if token is None or token in _ESC_ENTER_LOOKUP or token in keys:
            return None
        if token in _DIGIT_LOOKUP and not allow_digits:
            return None
        keys.append(token)
    if not keys or len(keys) > 2:
        return None
    has_shift_symbol = any(key in SHIFT_SYMBOL_TOKENS for key in keys)
    if has_shift_symbol and not shift:
        return None
    modifiers: list[str] = []
    if ctrl:
        modifiers.append("Ctrl")
    if alt:
        modifiers.append("Alt")
    if shift and not has_shift_symbol:
        modifiers.append("Shift")
    return format_combo(modifiers, keys, allow_digits=allow_digits)


# --- Дефолты и реестр ---

DEFAULT_HOTKEYS: dict[str, str] = {}
for _action in ACTIONS:
    _default_combo = canonicalize_combo(
        _action.default,
        allow_digits=_action.category == CATEGORY_POPUPS,
    )
    assert _default_combo is not None, _action.default
    DEFAULT_HOTKEYS[_action.id] = _default_combo


def actions_for_category(category: str) -> list[HotkeyAction]:
    """Действия категории в порядке ACTIONS; переключатель области всегда первый."""
    return sorted(
        (action for action in ACTIONS if action.category == category),
        key=lambda action: 0 if action.is_area_switch else 1,
    )


def _resolve_action(action_or_id: HotkeyAction | str) -> HotkeyAction | None:
    if isinstance(action_or_id, HotkeyAction):
        return action_or_id
    if isinstance(action_or_id, str):
        return ACTIONS_BY_ID.get(action_or_id)
    return None


def action_conflict_group(action_or_id: HotkeyAction | str) -> str:
    """Группа конфликтов действия: conflict_group или category."""
    action = _resolve_action(action_or_id)
    if action is None:
        return ""
    return action.conflict_group or action.category


def is_footer_action(action_or_id: HotkeyAction | str) -> bool:
    """True для действий футера списка треков."""
    return action_conflict_group(action_or_id) == TRACK_LIST_FOOTER_GROUP


def action_allows_digits(action_or_id: HotkeyAction | str) -> bool:
    """Шаг 134: цифры 0–9 в сочетаниях разрешены только категории popups."""
    action = _resolve_action(action_or_id)
    return action is not None and action.category == CATEGORY_POPUPS


def canonicalize_action_combo(
    action_or_id: HotkeyAction | str, text: str
) -> str | None:
    """Action-aware canonicalize: allow_digits только для категории popups."""
    return canonicalize_combo(text, allow_digits=action_allows_digits(action_or_id))


def _normalize_bindings(bindings: Mapping[str, str] | None) -> dict[str, str]:
    """Все действия в порядке ACTIONS с каноническими значениями (иначе дефолт)."""
    source: Mapping[str, str] = bindings if isinstance(bindings, Mapping) else {}
    normalized: dict[str, str] = {}
    for action in ACTIONS:
        value = source.get(action.id)
        canonical = (
            canonicalize_action_combo(action, value) if isinstance(value, str) else None
        )
        normalized[action.id] = canonical if canonical is not None else DEFAULT_HOTKEYS[action.id]
    return normalized


# --- Хранение hotkeys.txt ---

def _resolve_path(path: Path | str | None) -> Path:
    return Path(path) if path is not None else HOTKEYS_PATH


def load_hotkeys(path: Path | str | None = None) -> dict[str, str]:
    """Читает hotkeys.txt; нет файла — создаёт с дефолтами и возвращает их копию.

    Возвращает dict со всеми action_id в порядке ACTIONS и каноническими
    значениями. Ошибки чтения → дефолты без падения.
    """
    target = _resolve_path(path)
    if not target.exists():
        save_hotkeys(DEFAULT_HOTKEYS, target)
        return dict(DEFAULT_HOTKEYS)
    try:
        with open(target, "r", encoding="utf-8-sig") as file:
            text = file.read()
    except (OSError, UnicodeError):
        return dict(DEFAULT_HOTKEYS)
    result = dict(DEFAULT_HOTKEYS)
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        action_id, _, value = line.partition("=")
        action_id = action_id.strip()
        if action_id not in ACTIONS_BY_ID:
            continue
        action = ACTIONS_BY_ID[action_id]
        canonical = canonicalize_action_combo(action, value.strip())
        if canonical is None:
            continue
        result[action_id] = canonical
    return {action.id: result[action.id] for action in ACTIONS}


def save_hotkeys(bindings: Mapping[str, str], path: Path | str | None = None) -> bool:
    """Атомарно пишет hotkeys.txt (.tmp + os.replace); True при успехе."""
    target = _resolve_path(path)
    normalized = _normalize_bindings(bindings)
    lines = [FILE_HEADER]
    lines.extend(f"{action.id}={normalized[action.id]}" for action in ACTIONS)
    content = "\n".join(lines) + "\n"
    tmp_path = target.with_name(target.name + ".tmp")
    try:
        if target.parent and not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as file:
            file.write(content)
        os.replace(tmp_path, target)
        return True
    except OSError:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False


def is_customized(bindings: Mapping[str, str], action_id: str) -> bool:
    """True, если каноническое значение действия отличается от дефолта."""
    if action_id not in DEFAULT_HOTKEYS:
        return False
    source: Mapping[str, str] = bindings if isinstance(bindings, Mapping) else {}
    value = source.get(action_id)
    canonical = (
        canonicalize_action_combo(action_id, value) if isinstance(value, str) else None
    )
    effective = canonical if canonical is not None else DEFAULT_HOTKEYS[action_id]
    return effective != DEFAULT_HOTKEYS[action_id]


def reset_action(bindings: dict[str, str], action_id: str) -> None:
    """Возвращает действию значение по умолчанию (мутирует bindings)."""
    if action_id in DEFAULT_HOTKEYS:
        bindings[action_id] = DEFAULT_HOTKEYS[action_id]


def reset_all_hotkeys(bindings: dict[str, str]) -> None:
    """Возвращает все действия к значениям по умолчанию (мутирует bindings)."""
    for action in ACTIONS:
        bindings[action.id] = DEFAULT_HOTKEYS[action.id]


# --- Конфликты ---

HOTKEY_OK = "ok"
HOTKEY_CROSS = "cross"
HOTKEY_CONFLICT = "conflict"


def analyze_hotkeys(bindings: Mapping[str, str]) -> dict[str, str]:
    """Анализ конфликтов: ok / cross (другие группы) / conflict (своя группа).

    Если в группе одной клавиши ≥2 действий группы конфликтов действия — conflict;
    иначе если в группе ≥2 действий из разных групп — cross; иначе ok.
    """
    normalized = _normalize_bindings(bindings)
    groups: dict[str, list[str]] = {}
    for action in ACTIONS:
        combo = normalized[action.id]
        groups.setdefault(combo, []).append(action.id)
    statuses: dict[str, str] = {}
    for action in ACTIONS:
        combo = normalized[action.id]
        group = groups[combo]
        my_group = action_conflict_group(action)
        same_group = sum(
            1 for other_id in group if action_conflict_group(other_id) == my_group
        )
        if same_group >= 2:
            statuses[action.id] = HOTKEY_CONFLICT
        elif len(group) >= 2:
            statuses[action.id] = HOTKEY_CROSS
        else:
            statuses[action.id] = HOTKEY_OK
    return statuses


def is_action_enabled(
    bindings: Mapping[str, str], action_id: str, active_category: str
) -> bool:
    """Доступно ли действие при активной категории области."""
    action = ACTIONS_BY_ID.get(action_id)
    if action is None:
        return False
    status = analyze_hotkeys(bindings).get(action_id, HOTKEY_OK)
    if status == HOTKEY_OK:
        return True
    if status == HOTKEY_CROSS:
        return action.category == active_category
    return False
