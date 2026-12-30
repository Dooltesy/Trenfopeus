"""Загрузка, сохранение и применение цветовой темы плеера.

Единственная точка подстановки @cS-* переменных в styles.qss.
main.py вызывает apply_theme(app, load_colors()) при старте,
SettingsWindow — при превью/выборе шаблона.

Схема theme.json расширена (шаг 81): 6 цветов + 4 режима наведения
(«Затемнение»/«Осветление»). Производные hover/pressed-цвета в JSON
НЕ пишутся — они считаются от базовых при каждом apply_theme.
"""

import json
import logging
import os
import re
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from app.paths import BASE_DIR, BASE_STYLES, DEFAULT_THEME

# Фолбэк-цвета: если нет ни theme.json, ни Themes/standart.json
DEFAULT_COLORS: dict[str, str] = {
    "cS-background": "#021526",
    "cS-backElements": "#03346E",
    "cS-buttons": "#6EACDA",
    "cS-activeButton": "#E2E2B6",
    "cS-text": "#FFFFFF",
    "cS-notAccent": "#858585",
}

# Рабочий файл выбранных цветов (в корне проекта, переносится вместе с плеером)
THEME_FILE: Path = BASE_DIR / "theme.json"

# --- Режимы наведения (шаг 81) -------------------------------------------------
# База → ключ состояния в theme.json. Порядок словаря = порядок записи после цветов.
HOVER_STATE_KEYS: dict[str, str] = {
    "cS-text": "cS-textHoverMode",
    "cS-buttons": "cS-buttonsHoverMode",
    "cS-activeButton": "cS-activeButtonHoverMode",
    "cS-notAccent": "cS-notAccentHoverMode",
}
HOVER_STATE_VALUES: tuple[str, str] = ("dark", "light")
DEFAULT_HOVER_STATE: str = "dark"

# Величина сдвига на канал: hover — 0x22, pressed — 0x44 (от ИСХОДНОГО цвета).
_HOVER_SHIFT = 0x22
_PRESSED_SHIFT = 0x44
_HEX_COLOR_RE = re.compile(r"^#([0-9A-Fa-f]{6})$")

# Цвета, применённые последним apply_theme. Переменные @cS-* подставляются только в
# styles.qss, а виджеты, которые рисуют себя САМИ (градиент fullscreen-оверлея, иконки
# разделов), берут цвет отсюда — поэтому он меняется вместе с темой. Сброс/неудачное
# чтение styles.qss кэш не трогают: выбранная тема остаётся источником цвета.
_current_colors: dict[str, str] = dict(DEFAULT_COLORS)
# Режимы и производные цвета по 4 базам. Пустые до первого apply_theme — геттеры
# считают цвет «на лету» от current_color, поэтому не падают.
_current_hover_modes: dict[str, str] = {}
_current_hover_colors: dict[str, str] = {}
_current_pressed_colors: dict[str, str] = {}


class _ThemeSignals(QObject):
    """Модульные сигналы темы.

    themeChanged эмитится ровно один раз в конце apply_theme (и при ошибке чтения
    styles.qss — после обновления кэшей, но без установки QSS). Слушатели — виджеты,
    которые рисуют цвет сами: иконки разделов All Tracks/Queue.
    """

    themeChanged = pyqtSignal()


theme_signals = _ThemeSignals()


def _parse_hex_color(hex_color: str) -> tuple[int, int, int] | None:
    """#RRGGBB → (r, g, b); невалидный HEX → None (без исключений)."""
    if not isinstance(hex_color, str):
        return None
    match = _HEX_COLOR_RE.match(hex_color)
    if match is None:
        return None
    value = match.group(1)
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _shift_hex_color(hex_color: str, mode: str, amount: int) -> str:
    """Сдвигает каждый канал на amount: dark — вниз, light — вверх, кламп 0..0xFF.

    Невалидный цвет возвращается как есть. Цвет на выходе — #RRGGBB в верхнем регистре.
    """
    rgb = _parse_hex_color(hex_color)
    if rgb is None:
        return hex_color
    if mode == "light":
        shifted = tuple(min(0xFF, channel + amount) for channel in rgb)
    else:
        shifted = tuple(max(0x00, channel - amount) for channel in rgb)
    return "#{:02X}{:02X}{:02X}".format(*shifted)


def normalize_theme(colors: dict) -> dict:
    """Новый словарь: 6 цветов и 4 режима в стабильном порядке.

    Отсутствующий/нестроковый/пустой цвет заменяется на DEFAULT_COLORS,
    неизвестный/нестроковый режим — на DEFAULT_HOVER_STATE («dark»).
    Исходный словарь НЕ мутируется. Лишние ключи отбрасываются.
    """
    source = colors if isinstance(colors, dict) else {}
    normalized: dict[str, str] = {}
    for key, default_value in DEFAULT_COLORS.items():
        value = source.get(key)
        normalized[key] = (
            value if isinstance(value, str) and value else default_value
        )
    for state_key in HOVER_STATE_KEYS.values():
        value = source.get(state_key)
        normalized[state_key] = (
            value if value in HOVER_STATE_VALUES else DEFAULT_HOVER_STATE
        )
    return normalized


def current_colors() -> dict[str, str]:
    """Копия цветов, применённых последним apply_theme (или DEFAULT_COLORS)."""
    return dict(_current_colors)


def current_color(name: str, default: str | None = None) -> str | None:
    """Одна переменная применённой темы (например `cS-backElements`); нет — default."""
    return _current_colors.get(name, default)


def current_hover_mode(base: str) -> str:
    """Режим наведения базы (dark/light); неизвестная база — DEFAULT_HOVER_STATE."""
    return _current_hover_modes.get(base, DEFAULT_HOVER_STATE)


def _base_source_color(base: str) -> str:
    """Базовый цвет для расчёта производного: кэш → DEFAULT_COLORS → чёрный."""
    color = current_color(base)
    if color is None:
        color = DEFAULT_COLORS.get(base, "#000000")
    return color


def current_hover_color(base: str) -> str:
    """Hover-цвет базы. При пустом кэше считается «на лету» от current_color."""
    color = _current_hover_colors.get(base)
    if color is not None:
        return color
    return _shift_hex_color(
        _base_source_color(base), current_hover_mode(base), _HOVER_SHIFT
    )


def current_pressed_color(base: str) -> str:
    """Pressed-цвет базы. При пустом кэше считается «на лету» от current_color."""
    color = _current_pressed_colors.get(base)
    if color is not None:
        return color
    return _shift_hex_color(
        _base_source_color(base), current_hover_mode(base), _PRESSED_SHIFT
    )


def adjust_color(hex_color: str, base: str, pressed: bool = False) -> str:
    """Сдвигает произвольный HEX по режиму базы (для тегов).

    Режим берётся у base, сдвиг — на 0x22 (hover) или 0x44 (pressed) на канал.
    Невалидный HEX возвращается как есть.
    """
    amount = _PRESSED_SHIFT if pressed else _HOVER_SHIFT
    return _shift_hex_color(hex_color, current_hover_mode(base), amount)


def load_colors() -> dict[str, str]:
    """Читает текущие цвета: theme.json → Themes/standart.json → DEFAULT_COLORS.

    При первом запуске (theme.json нет) копирует standart.json в theme.json.
    Возвращает НОРМАЛИЗОВАННЫЙ словарь из 10 ключей (старый файл без режимов
    читается как «Затемнение»). Любая ошибка чтения — переход к следующему источнику.
    """
    if THEME_FILE.exists():
        try:
            return normalize_theme(json.loads(THEME_FILE.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            logging.warning(
                "Не удалось прочитать theme.json, пробуем Themes/standart.json"
            )

    if DEFAULT_THEME.exists():
        try:
            colors = json.loads(DEFAULT_THEME.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logging.warning(
                "Не удалось прочитать Themes/standart.json, используем фолбэк"
            )
        else:
            colors = normalize_theme(colors)
            save_colors(colors)
            return colors

    fallback = normalize_theme({})
    save_colors(fallback)
    return fallback


def save_colors(colors: dict[str, str]) -> None:
    """Атомарно записывает нормализованные цвета и режимы в theme.json.

    Порядок: 6 цветов, затем 4 режима (tmp + os.replace).
    """
    normalized = normalize_theme(colors)
    tmp = THEME_FILE.with_suffix(".tmp")
    try:
        tmp.write_text(
            json.dumps(normalized, indent=4, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, THEME_FILE)
    except OSError:
        logging.warning("Не удалось сохранить theme.json")


def _update_caches(colors: dict[str, str]) -> None:
    """Обновляет 6 базовых цветов, 4 режима и 8 производных цветов."""
    for name in DEFAULT_COLORS:
        _current_colors[name] = colors[name]
    _current_hover_modes.clear()
    _current_hover_colors.clear()
    _current_pressed_colors.clear()
    for base, state_key in HOVER_STATE_KEYS.items():
        mode = colors[state_key]
        _current_hover_modes[base] = mode
        _current_hover_colors[base] = _shift_hex_color(
            colors[base], mode, _HOVER_SHIFT
        )
        _current_pressed_colors[base] = _shift_hex_color(
            colors[base], mode, _PRESSED_SHIFT
        )


def _qss_replacements() -> dict[str, str]:
    """Все 14 подстановок @cS-*: 6 базовых и 8 производных hover/pressed."""
    replacements = dict(_current_colors)
    for base in HOVER_STATE_KEYS:
        suffix = base.removeprefix("cS-")
        camel = suffix[:1].upper() + suffix[1:]
        replacements[f"cS-hover{camel}"] = current_hover_color(base)
        replacements[f"cS-pressed{camel}"] = current_pressed_color(base)
    return replacements


def apply_theme(app, colors: dict[str, str]) -> None:
    """Подставляет @cS-* переменные в styles.qss и применяет QSS к приложению.

    app — объект QApplication (из попапа — QApplication.instance()).
    Единственная разрешённая точка подстановки цветов в стили. Кэши (базовые цвета,
    режимы, hover/pressed) обновляются ДО чтения styles.qss: даже если файл не
    прочитался, выбранная тема остаётся источником цвета для собственной отрисовки.
    Замена — по ключам, отсортированным по длине убывания (страховка от префиксов).
    themeChanged эмитится РОВНО ОДИН РАЗ за вызов.
    """
    normalized = normalize_theme(colors)
    _update_caches(normalized)
    try:
        base_css = (
            BASE_STYLES.read_text(encoding="utf-8")
            if BASE_STYLES.exists()
            else ""
        )
    except OSError:
        logging.warning("Не удалось прочитать styles.qss")
        theme_signals.themeChanged.emit()
        return
    replacements = _qss_replacements()
    for name in sorted(replacements, key=len, reverse=True):
        base_css = base_css.replace(f"@{name}", replacements[name])
    app.setStyleSheet(base_css)
    theme_signals.themeChanged.emit()
