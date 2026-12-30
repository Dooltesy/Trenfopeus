"""Единый пользовательский конфиг плеера (settings.json в корне проекта).

Только стандартная библиотека — модуль не зависит от GUI-фреймворка.
Файл отдельный от library.json/tags.json/theme.json: это пользовательские
настройки, а не данные библиотеки, поэтому схемы существующих файлов не трогаются.

Схема v1:
    {
      "version": 1,
      "scroll": { "speed_1": 68, "speed_2": 340, "wheel_track_list_speed": 204, "wheel_tag_row_speed": 40, "key_tag_switch_interval": 100, "key_track_switch_interval": 100 },
      "volume": 100,
      "pinned": false,
      "mark_found_track": true,
      "reset_track_list_width": true,
      "auto_scroll_active_track": true,
      "keep_pin_between_modes": true,
      "show_tag_groups_on_scrollbar": false,
      "tag_group_size": 5,
      "language": "english",
      "icon_pack": "StandartIcons",
      "track_list_width": 504,
      "player_name": "Домашний плеер",
      "window": {
        "maximized": true,
        "x": 100,
        "y": 80,
        "width": 1600,
        "height": 900
      }
    }

speed_1 — внешняя зона drag-автопрокрутки (px за тик), speed_2 — внутренняя зона
у самого края. wheel_track_list_speed (шаг 106) — скорость прокрутки списка треков
колесом мыши, px за одно деление колеса (по умолчанию 204 = 3 строки × 68 px,
текущее штатное поведение QListWidget; диапазон 1..2000, не int/bool → default,
int вне диапазона → кламп; файл из-за ключа НЕ карантинится). wheel_tag_row_speed
(шаг 107) — скорость прокрутки горизонтального ряда тегов (TagRowScrollArea)
колесом мыши, px за одно деление колеса (по умолчанию 40 = прежний
TAG_SCROLL_STEP_PX; диапазон 1..2000, не int/bool → default, int вне диапазона →
кламп; файл из-за ключа НЕ карантинится). key_tag_switch_interval и
key_track_switch_interval — интервалы автоповтора переключения тегов и треков по
зажатой клавише, мс: int (bool исключён) в [10; 1000], отсутствует/неверный тип →
100 (в UI — «шагов в секунду», 1..100, дефолт 10), int вне диапазона → кламп,
файл из-за ключей НЕ карантинится; при save() оба
ключа пишутся всегда. volume — громкость плеера 0..200 (100 = без усиления, выше — усиление:
совпадает с MPV_VOLUME_MAX в playback.py, но playback здесь не импортируется).
pinned — необязательный ключ верхнего уровня: окно закреплено поверх остальных
(шаг 70); отсутствует/не bool → DEFAULT_PINNED, при save() пишется всегда, как volume.
mark_found_track (шаг 72) — «Перейти к треку» помечает найденный трек флагом new;
отсутствует/не bool → DEFAULT_MARK_FOUND_TRACK=True, при save() пишется всегда.
reset_track_list_width (шаг 72) — при запуске ширина панели треков сбрасывается на
TRACK_PANEL_DEFAULT_WIDTH (True — как раньше); отсутствует/не bool →
DEFAULT_RESET_TRACK_LIST_WIDTH=True, при save() пишется всегда. auto_scroll_active_track
(шаг 78) — список прокручивается к активному треку, когда его не видно; отсутствует/
не bool → DEFAULT_AUTO_SCROLL_ACTIVE_TRACK=True, при save() пишется всегда, файл
из-за него НЕ карантинится. keep_pin_between_modes (шаг 85) — закрепление окна
поверх остальных («Pin») сохраняется между обычным окном и Миниплеером (True —
один общий Pin, как раньше; False — у каждого режима свой Pin, в settings.json
пишется только Pin обычного окна); отсутствует/не bool → DEFAULT_KEEP_PIN_BETWEEN_MODES=True,
при save() пишется всегда, файл из-за него НЕ карантинится. show_tag_groups_on_scrollbar
(шаг 108) — показывать группы тегов на вертикальном скроллбаре списка; по умолчанию
выключено: отсутствует/не bool → DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR=False, при
save() пишется всегда, файл из-за него НЕ карантинится. tag_group_size (шаг 108) — размер группы подряд идущих
треков с одним тегом; int (bool исключён) в [1; 1000], отсутствует/неверный тип →
DEFAULT_TAG_GROUP_SIZE=5, int вне диапазона → кламп, при save() пишется всегда, файл
из-за него НЕ карантинится. language (шаг 86) —
необязательный ключ верхнего уровня: ключ языка интерфейса (stem файла
Languages/*.txt, например "english"/"russian"; непустая строка после strip() без
«/», «\», не «.»/«..»). Отсутствует/неверный тип/пустое значение → DEFAULT_LANGUAGE
("english"); при save() пишется всегда, плохой тип файл НЕ карантинит. icon_pack
(шаг 101) — имя пака иконок (папка Icons/<pack>): отсутствует/невалидное значение
(не str, пустое, с «/», «\», «.»/«..») → DEFAULT_ICON_PACK ("StandartIcons"), файл
НЕ карантинится; при save() пишется всегда; set_icon_pack меняет и сохраняет.
track_list_width
(шаг 72/74) — целевая (пользовательская) ширина панели треков, int (bool исключён)
> 0; ключа нет/плохое значение → None («ширина никогда не сохранялась»). При
загрузке она НЕ клампится и может быть больше текущего окна: кламп применяется
только при раскладке в MainWindow, а при закрытии пишется именно цель. save()
пишет его только при не-None и иначе удаляет, чтобы устаревшее значение не
осталось в файле.
player_name (шаг 73) — необязательный ключ верхнего уровня: кастомное название плеера
для шапки и заголовка окна. Допустимое значение — непустая строка ПОСЛЕ нормализации
(переводы строк и табуляция заменяются пробелом, затем strip()); ключа нет / не str /
пусто после нормализации → None, то есть «кастомного названия нет» и UI показывает
абсолютный путь BASE_DIR. Внутренние повторные пробелы не сжимаются, длина не
ограничивается. При save() значение None ключ удаляет (пустой ключ в файле не
остаётся), а плохой тип файл НЕ карантинит: load() читает player_name отдельно.
window — необязательный ключ верхнего уровня (шаг 71): состояние ОКНА плеера между
сессиями (maximized/обычная геометрия). Видео-fullscreen (режим _enter_fullscreen)
здесь НЕ сохраняется никогда. Поля валидируются НЕЗАВИСИМО: maximized — bool,
x/y — int (bool исключён) или отсутствуют/null, width/height — int (bool исключён) > 0;
плохое поле берёт свой default, а файл из-за window НЕ карантинится. window
отсутствует → состояние не загружено (_window_state = None), save() его и не добавляет:
первое сохранение громкости не должно преждевременно записать window. window со старым
ключом fullscreen (схема шага 71.0) считается незагруженным — видео-режим из прошлого
не должен влиять; при следующем сохранении ключ перезапишется без fullscreen.
Незнакомые ключи (и на верхнем уровне, внутри "scroll" и внутри "window") при
сохранении не теряются — файл один, будущие настройки живут в нём же.

Старый отдельный scroll_settings.json (схема v1: version/speed_1/speed_2)
мигрируется при первом load() и удаляется: файл настроек остаётся один.
"""

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.icon_packs import (
    DEFAULT_ICON_PACK as DEFAULT_ICON_PACK,
    normalize_icon_pack,
)

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_SCROLL_SPEED_1 = 68    # внешняя зона: px за тик (тик = 100 мс), ≈680 px/с
DEFAULT_SCROLL_SPEED_2 = 340   # внутренняя зона у самого края: px за тик, ≈3400 px/с
MIN_SCROLL_SPEED = 1           # px за тик
MAX_SCROLL_SPEED = 2000        # px за тик
# Скорость прокрутки списка треков колесом мыши (шаг 106): px за одно деление
# колеса. 204 = 3 строки × TRACK_ITEM_HEIGHT (68 px) — штатное поведение QListWidget.
DEFAULT_TRACK_LIST_WHEEL_SPEED = 204
# Скорость прокрутки горизонтального ряда тегов колесом мыши (шаг 107): px за одно
# деление колеса. 40 совпадает с прежним TAG_SCROLL_STEP_PX в app/tag_row.py.
DEFAULT_TAG_ROW_WHEEL_SPEED = 40
# Интервал автоповтора переключения тегов и треков по зажатой клавише (мс):
# меньше — быстрее. По умолчанию 100 мс (= 10 шагов/с в UI); диапазон 10..1000.
DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS = 100
DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS = 100
MIN_KEY_SWITCH_INTERVAL_MS = 10
MAX_KEY_SWITCH_INTERVAL_MS = 1000
# Показывать группы тегов на вертикальном скроллбаре списка треков (шаг 108).
# По умолчанию выключено; ключа в файле может не быть.
DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR = False
# Размер группы подряд идущих треков с одним тегом (шаг 108): int 1..1000.
DEFAULT_TAG_GROUP_SIZE = 5
MIN_TAG_GROUP_SIZE = 1
MAX_TAG_GROUP_SIZE = 1000
# Громкость: 100 — без усиления, выше 100 — реальное усиление (как MPV_VOLUME_MAX)
DEFAULT_VOLUME = 100
MIN_VOLUME = 0
MAX_VOLUME = 200
# Закрепление окна поверх остальных: по умолчанию выключено (в файле ключа может не быть)
DEFAULT_PINNED = False
# «Перейти к треку» помечает найденный трек флагом new (обводка #trackRowNewBorder).
# По умолчанию включено — поведение до шага 72; ключа может не быть.
DEFAULT_MARK_FOUND_TRACK = True
# Сбрасывать ширину списка треков при запуске на TRACK_PANEL_DEFAULT_WIDTH.
# По умолчанию включено — поведение до шага 72 (ключ "track_list_width" при этом
# продолжает сохраняться, чтобы значение не терялось при переключении настройки).
DEFAULT_RESET_TRACK_LIST_WIDTH = True
# Автоскролл активного трека (шаг 78): список прокручивается к активной строке,
# когда её не видно. По умолчанию включено; ключа в файле может не быть.
DEFAULT_AUTO_SCROLL_ACTIVE_TRACK = True
# Сохранение закрепления окна между режимами (шаг 85): True — Pin общий для
# обычного окна и Миниплеера (как раньше); False — у каждого режима свой Pin.
# По умолчанию включено; ключа в файле может не быть.
DEFAULT_KEEP_PIN_BETWEEN_MODES = True
# Язык интерфейса (шаг 86): ключ языка = stem файла Languages/*.txt. Должно
# совпадать с app.localization.DEFAULT_LANGUAGE; settings остаётся без Qt.
DEFAULT_LANGUAGE = "english"
# Кастомное название плеера (шаг 73): None — названия нет, UI показывает абсолютный
# путь BASE_DIR. Это значение по умолчанию В ФАЙЛ НЕ ПИШЕТСЯ (ключ player_name
# появляется только после set_player_name с непустой строкой) — путь вычисляет UI.
DEFAULT_PLAYER_NAME: str | None = None
# Состояние ОКНА плеера (шаг 71): необязательный ключ верхнего уровня "window".
# Видео-fullscreen здесь НЕ хранится. Defaults действуют, когда ключа нет или
# конкретное поле в нём неверного типа. По умолчанию окно открывается развёрнутым.
DEFAULT_WINDOW_MAXIMIZED = True
DEFAULT_WINDOW_WIDTH = 1920
DEFAULT_WINDOW_HEIGHT = 1040
# Имя старого файла: с ним рядом мигрируется legacy-настройка прокрутки
LEGACY_SCROLL_SETTINGS_NAME = "scroll_settings.json"


def _clamp_speed(value: int) -> int:
    """Кламп целого в [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]."""
    return max(MIN_SCROLL_SPEED, min(value, MAX_SCROLL_SPEED))


def _clamp_volume(value: int) -> int:
    """Кламп целого в [MIN_VOLUME; MAX_VOLUME]."""
    return max(MIN_VOLUME, min(value, MAX_VOLUME))


def _clamp_tag_group_size(value: int) -> int:
    """Кламп целого в [MIN_TAG_GROUP_SIZE; MAX_TAG_GROUP_SIZE]."""
    return max(MIN_TAG_GROUP_SIZE, min(value, MAX_TAG_GROUP_SIZE))


def _clamp_key_switch_interval(value: int) -> int:
    """Кламп целого в [MIN_KEY_SWITCH_INTERVAL_MS; MAX_KEY_SWITCH_INTERVAL_MS]."""
    return max(MIN_KEY_SWITCH_INTERVAL_MS, min(value, MAX_KEY_SWITCH_INTERVAL_MS))


def normalize_language(value: object) -> str | None:
    """Ключ языка: непустая str после strip() без «/», «\\», не «.»/«..»; иначе None."""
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


def read_saved_language(path: Path) -> str:
    """Только читает language из settings.json; любая ошибка/нет файла → DEFAULT_LANGUAGE.

    Ничего не создаёт, не переименовывает и не карантинит: это раннее чтение языка
    для локализации до создания Settings. Файл utf-8-sig; корень не объект/битый
    JSON/OSError/невалидный language → DEFAULT_LANGUAGE.
    """
    try:
        with open(path, encoding="utf-8-sig") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return DEFAULT_LANGUAGE
    if not isinstance(data, dict):
        return DEFAULT_LANGUAGE
    normalized = normalize_language(data.get("language"))
    return normalized if normalized is not None else DEFAULT_LANGUAGE


@dataclass
class WindowState:
    """Состояние ОКНА плеера между сессиями (ключ "window" в settings.json).

    maximized — окно было развёрнуто (кнопка «Развернуть»/maximized); видео-fullscreen
    сюда НЕ входит и не сохраняется. x/y — левый верхний угол окна в глобальных
    координатах; None — позиция не сохранена, окно центрируется в рабочей области.
    width/height — размер обычного (не развёрнутого) окна. По умолчанию окно
    открывается развёрнутым.
    """

    maximized: bool = DEFAULT_WINDOW_MAXIMIZED
    x: int | None = None
    y: int | None = None
    width: int = DEFAULT_WINDOW_WIDTH
    height: int = DEFAULT_WINDOW_HEIGHT


class Settings:
    """Пользовательские настройки плеера с автосохранением в settings.json.

    Конструктор ставит значения по умолчанию и файл НЕ читает: загрузка — явный
    load(); значения в памяти — источник истины для UI.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._speed_1: int = DEFAULT_SCROLL_SPEED_1
        self._speed_2: int = DEFAULT_SCROLL_SPEED_2
        # Скорость прокрутки списка треков колесом мыши (шаг 106), px за деление
        self._track_list_wheel_speed: int = DEFAULT_TRACK_LIST_WHEEL_SPEED
        # Скорость прокрутки ряда тегов колесом мыши (шаг 107), px за деление
        self._tag_row_wheel_speed: int = DEFAULT_TAG_ROW_WHEEL_SPEED
        # Интервалы автоповтора переключения тегов/треков по клавише, мс
        self._tag_key_switch_interval: int = DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS
        self._track_key_switch_interval: int = DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS
        self._volume: int = DEFAULT_VOLUME
        self._pinned: bool = DEFAULT_PINNED
        self._mark_found_track: bool = DEFAULT_MARK_FOUND_TRACK
        self._reset_track_list_width: bool = DEFAULT_RESET_TRACK_LIST_WIDTH
        self._auto_scroll_active_track: bool = DEFAULT_AUTO_SCROLL_ACTIVE_TRACK
        self._keep_pin_between_modes: bool = DEFAULT_KEEP_PIN_BETWEEN_MODES
        # Группы тегов на скроллбаре (шаг 108): флаг показа и размер группы
        self._show_tag_groups_on_scrollbar: bool = DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR
        self._tag_group_size: int = DEFAULT_TAG_GROUP_SIZE
        # Язык интерфейса (шаг 86): ключ языка, по умолчанию DEFAULT_LANGUAGE
        self._language: str = DEFAULT_LANGUAGE
        # Пак иконок (шаг 101): имя папки в Icons, по умолчанию DEFAULT_ICON_PACK
        self._icon_pack: str = DEFAULT_ICON_PACK
        # Запомненная ширина панели треков; None — ширина никогда не сохранялась,
        # save() в этом случае ключ "track_list_width" из файла удаляет
        self._track_list_width: int | None = None
        # Кастомное название плеера (шаг 73); None — названия нет, UI показывает путь
        self._player_name: str | None = DEFAULT_PLAYER_NAME
        # Состояние окна: None — в файле не было ключа "window" (или он не загружался),
        # save() в этом случае ключ НЕ добавляет (см. docstring модуля)
        self._window_state: WindowState | None = None
        # Сырой корень JSON: при save() незнакомые ключи возвращаются в файл как есть
        self._data: dict = {}

    # --- Чтение (файл не меняют) ---

    @property
    def speed_1(self) -> int:
        """Скорость внешней зоны прокрутки, px за тик."""
        return self._speed_1

    @property
    def speed_2(self) -> int:
        """Скорость внутренней зоны у самого края, px за тик."""
        return self._speed_2

    @property
    def track_list_wheel_speed(self) -> int:
        """Скорость прокрутки списка треков колесом мыши, px за деление (шаг 106)."""
        return self._track_list_wheel_speed

    @property
    def tag_row_wheel_speed(self) -> int:
        """Скорость прокрутки ряда тегов колесом мыши, px за деление (шаг 107)."""
        return self._tag_row_wheel_speed

    @property
    def tag_key_switch_interval(self) -> int:
        """Интервал автоповтора переключения тегов по клавише, мс (10..1000, default 100)."""
        return self._tag_key_switch_interval

    @property
    def track_key_switch_interval(self) -> int:
        """Интервал автоповтора переключения треков по клавише, мс (10..1000, default 100)."""
        return self._track_key_switch_interval

    @property
    def show_tag_groups_on_scrollbar(self) -> bool:
        """Показывать группы тегов на скроллбаре списка (default False, шаг 108)."""
        return self._show_tag_groups_on_scrollbar

    @property
    def tag_group_size(self) -> int:
        """Размер группы подряд идущих треков с одним тегом (default 5, шаг 108)."""
        return self._tag_group_size

    @property
    def volume(self) -> int:
        """Сохранённая громкость плеера, 0..200 (100 — без усиления)."""
        return self._volume

    @property
    def pinned(self) -> bool:
        """Окно закреплено поверх остальных (ключ "pinned", по умолчанию False)."""
        return self._pinned

    @property
    def mark_found_track(self) -> bool:
        """«Перейти к треку» помечает найденный трек новым (по умолчанию True)."""
        return self._mark_found_track

    @property
    def reset_track_list_width(self) -> bool:
        """При запуске ширина панели треков сбрасывается (по умолчанию True)."""
        return self._reset_track_list_width

    @property
    def auto_scroll_active_track(self) -> bool:
        """Список прокручивается к активному треку, когда его не видно (default True)."""
        return self._auto_scroll_active_track

    @property
    def keep_pin_between_modes(self) -> bool:
        """Pin сохраняется между обычным окном и Миниплеером (default True, шаг 85)."""
        return self._keep_pin_between_modes

    @property
    def language(self) -> str:
        """Ключ языка интерфейса из settings.json (default "english", шаг 86)."""
        return self._language

    @property
    def icon_pack(self) -> str:
        """Имя пака иконок из settings.json (default "StandartIcons", шаг 101)."""
        return self._icon_pack

    @property
    def track_list_width(self) -> int | None:
        """Целевая ширина панели треков; может быть больше окна; None — не сохранялась."""
        return self._track_list_width

    @property
    def player_name(self) -> str | None:
        """Кастомное название плеера; None — названия нет, UI показывает путь."""
        return self._player_name

    @property
    def window_state(self) -> WindowState:
        """Копия состояния окна; ключа "window" не было — WindowState() с defaults.

        Копия обязательна: вызывающая сторона не должна менять store через поля.
        """
        state = self._window_state
        if state is None:
            return WindowState()
        return WindowState(
            maximized=state.maximized,
            x=state.x,
            y=state.y,
            width=state.width,
            height=state.height,
        )

    # --- Загрузка и сохранение ---

    def load(self) -> None:
        """Загружает настройки и никогда не бросает исключений.

        settings.json нет, а legacy scroll_settings.json рядом есть — скорости
        читаются по старой схеме, сразу же пишется settings.json, после успешной
        записи legacy удаляется (при OSError — только log.warning, legacy остаётся).
        Legacy повреждён — он переименовывается в scroll_settings.corrupt-<штамп>.json,
        значения — по умолчанию, settings.json не создаётся.

        settings.json есть: корень не объект / версия не int (bool исключён) / версия
        не равна SCHEMA_VERSION — файл повреждён: переименовывается в
        settings.corrupt-<штамп>.json, значения — по умолчанию, а legacy рядом
        удаляется best-effort (единый файл настроек остаётся один).
        Валидный settings.json тоже удаляет legacy рядом: файл настроек один всегда.
        Нормализованный файл на load НЕ перезаписывается. Скорость колеса списка
        (шаг 106) читается из scroll отдельно: нет/не int/bool → default 204, int вне
        диапазона → кламп, файл НЕ карантинится. Скорость колеса ряда тегов (шаг 107)
        читается так же отдельно: нет/не int/bool → default 40, int вне диапазона →
        кламп, файл НЕ карантинится. Интервалы автоповтора переключения тегов и треков
        (scroll.key_tag_switch_interval, scroll.key_track_switch_interval) читаются так
        же отдельно: нет/не int/bool → 100, int вне 10..1000 → кламп, файл НЕ
        карантинится. Показ групп тегов на скроллбаре (шаг 108)
        читается отдельно: нет/не bool → DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR (False);
        размер группы (шаг 108) — нет/не int/bool → DEFAULT_TAG_GROUP_SIZE (5), int
        вне [1; 1000] → кламп; файл НЕ карантинится. Громкость читается отдельно
        от scroll: отсутствует/bool/не int → DEFAULT_VOLUME, число вне 0..200 → кламп;
        валидный файл из-за плохого volume НЕ карантинится. Так же отдельно читается
        pinned: отсутствует/не bool → DEFAULT_PINNED; плохой pinned файл НЕ карантинит.
        Ещё три ключа (шаг 72) читаются так же независимо и файл не карантинят:
        mark_found_track (не bool → DEFAULT_MARK_FOUND_TRACK), reset_track_list_width
        (не bool → DEFAULT_RESET_TRACK_LIST_WIDTH) и track_list_width (int кроме bool > 0,
        иначе None — «никогда не сохранялась»). Автоскролл активного трека (шаг 78)
        читается так же: не bool → DEFAULT_AUTO_SCROLL_ACTIVE_TRACK, файл НЕ карантинится.
        keep_pin_between_modes (шаг 85) читается так же: отсутствует/не bool →
        DEFAULT_KEEP_PIN_BETWEEN_MODES (True), файл НЕ карантинится.
        Язык интерфейса language (шаг 86) читается так же отдельно: отсутствует/не str/
        пусто/с «/», «\», «.»/«..» → DEFAULT_LANGUAGE, файл НЕ карантинится.
        Пак иконок icon_pack (шаг 101) читается так же: невалид/нет → DEFAULT_ICON_PACK,
        файл НЕ карантинится.
        Кастомное название плеера (шаг 73) тоже
        читается отдельно: не str / пусто после нормализации → None, файл НЕ карантинится.
        Ключ window читается отдельно и тоже НЕ карантинит файл: нет ключа → состояние
        окна не загружено (None), не объект → defaults, объект → каждое поле отдельно
        (bool/int/size валидируются независимо, плохое заменяется своим default'ом).
        window со старым ключом fullscreen (схема шага 71.0) считается незагруженным
        (None): видео-fullscreen в settings.json больше не хранится и не читается.
        """
        if not self.path.exists():
            self._load_legacy()
            return
        try:
            data = self._read_json_object(self.path)
        except (OSError, ValueError):
            # ValueError покрывает json.JSONDecodeError и UnicodeDecodeError
            self._reset_defaults()
            self._quarantine(self.path)
            self._remove_legacy()
            return
        self._data = dict(data)
        scroll = data.get("scroll")
        if not isinstance(scroll, dict):
            scroll = {}
        self._speed_1 = self._parse_speed(scroll.get("speed_1"), DEFAULT_SCROLL_SPEED_1)
        self._speed_2 = self._parse_speed(scroll.get("speed_2"), DEFAULT_SCROLL_SPEED_2)
        self._track_list_wheel_speed = self._parse_speed(
            scroll.get("wheel_track_list_speed"), DEFAULT_TRACK_LIST_WHEEL_SPEED
        )
        self._tag_row_wheel_speed = self._parse_speed(
            scroll.get("wheel_tag_row_speed"), DEFAULT_TAG_ROW_WHEEL_SPEED
        )
        # Интервалы автоповтора переключения тегов/треков: нет/не int/bool → 100,
        # int вне 10..1000 → кламп, файл НЕ карантинится
        self._tag_key_switch_interval = self._parse_key_switch_interval(
            scroll.get("key_tag_switch_interval"), DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS
        )
        self._track_key_switch_interval = self._parse_key_switch_interval(
            scroll.get("key_track_switch_interval"), DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS
        )
        # шаг 108: группы тегов на скроллбаре читаются независимо, файл НЕ карантинится
        show_tag_groups = data.get("show_tag_groups_on_scrollbar")
        self._show_tag_groups_on_scrollbar = (
            show_tag_groups
            if isinstance(show_tag_groups, bool)
            else DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR
        )
        self._tag_group_size = self._parse_tag_group_size(
            data.get("tag_group_size"), DEFAULT_TAG_GROUP_SIZE
        )
        self._volume = self._parse_volume(data.get("volume"), DEFAULT_VOLUME)
        # pinned не связан с scroll/volume: не-bool/отсутствует — значение по умолчанию,
        # и сам файл из-за этого не карантинится
        pinned = data.get("pinned")
        self._pinned = pinned if isinstance(pinned, bool) else DEFAULT_PINNED
        # шаг 72: три ключа читаются НЕЗАВИСИМО и файл из-за них НЕ карантинят.
        # Не-bool → свой default; ширина — int (bool исключён) > 0, иначе None
        # («ширина никогда не сохранялась»)
        mark_found = data.get("mark_found_track")
        self._mark_found_track = (
            mark_found if isinstance(mark_found, bool) else DEFAULT_MARK_FOUND_TRACK
        )
        reset_width = data.get("reset_track_list_width")
        self._reset_track_list_width = (
            reset_width
            if isinstance(reset_width, bool)
            else DEFAULT_RESET_TRACK_LIST_WIDTH
        )
        # шаг 78: автоскролл активного трека — так же отдельно, файл НЕ карантинит
        auto_scroll = data.get("auto_scroll_active_track")
        self._auto_scroll_active_track = (
            auto_scroll
            if isinstance(auto_scroll, bool)
            else DEFAULT_AUTO_SCROLL_ACTIVE_TRACK
        )
        # шаг 85: Pin между режимами — отдельно, файл НЕ карантинит
        keep_pin = data.get("keep_pin_between_modes")
        self._keep_pin_between_modes = (
            keep_pin
            if isinstance(keep_pin, bool)
            else DEFAULT_KEEP_PIN_BETWEEN_MODES
        )
        # шаг 86: язык интерфейса — отдельно, файл НЕ карантинит; невалид/нет → default
        self._language = normalize_language(data.get("language")) or DEFAULT_LANGUAGE
        # шаг 101: пак иконок — отдельно, файл НЕ карантинит; невалид/нет → default
        self._icon_pack = normalize_icon_pack(data.get("icon_pack")) or DEFAULT_ICON_PACK
        width = data.get("track_list_width")
        self._track_list_width = (
            width
            if isinstance(width, int) and not isinstance(width, bool) and width > 0
            else None
        )
        # шаг 73: кастомное название читается ОТДЕЛЬНО и файл из-за него не карантинится:
        # не str / пусто после нормализации → None («кастомного названия нет»)
        self._player_name = self._normalize_player_name(data.get("player_name"))
        # window: нет ключа — состояние НЕ загружено (save его не добавит);
        # не объект — defaults для всех полей; объект — каждое поле отдельно.
        # Старый fullscreen (схема шага 71.0) — состояние не загружено: видео-режим
        # из прошлого запуска не должен применяться, а следующее save() перепишет
        # window уже без этого ключа.
        if "window" not in data:
            self._window_state = None
        else:
            raw_window = data.get("window")
            if isinstance(raw_window, dict) and "fullscreen" not in raw_window:
                self._window_state = self._parse_window_state(raw_window)
            elif isinstance(raw_window, dict):
                self._window_state = None
            else:
                self._window_state = WindowState()
        # Валидный settings.json — единственный файл настроек: старый legacy рядом
        # (остался от неудачной миграции) удаляется best-effort и здесь
        self._remove_legacy()

    def save(self) -> None:
        """Атомарная запись: сначала settings.json.tmp, затем os.replace.

        Берётся копия сырого корня: version принудительно 1, "scroll" — объект с
        текущими скоростями (speed_1, speed_2, wheel_track_list_speed — шаг 106,
        wheel_tag_row_speed — шаг 107, key_tag_switch_interval и
        key_track_switch_interval — всегда, как и остальные ключи scroll),
        volume — текущая громкость (пишется всегда), pinned —
        текущее закрепление окна (тоже пишется всегда), остальные ключи (и верхнего
        уровня, и внутри scroll) сохраняются как есть. mark_found_track,
        reset_track_list_width, auto_scroll_active_track и keep_pin_between_modes
        пишутся так же ВСЕГДА (шаг 72; автоскролл — шаг 78; Pin между режимами —
        шаг 85), show_tag_groups_on_scrollbar и tag_group_size (шаг 108), language
        (шаг 86) и icon_pack (шаг 101) — тоже ВСЕГДА; track_list_width —
        только при не-None, иначе ключ удаляется, чтобы устаревшая ширина не осталась.
        Кастомное название плеера (шаг 73) пишется по тому же правилу: при не-None —
        строкой, при None — payload.pop("player_name", None). "window" пишется ТОЛЬКО
        если состояние окна уже загружено/задано: берётся
        существующий объект (незнакомые ключи внутри window сохраняются), в него
        перезаписываются maximized/width/height, а x/y пишутся только при не-None
        (иначе ключи удаляются). Старый ключ fullscreen удаляется всегда — видео-
        fullscreen в settings.json не хранится. Если состояние не загружено — ключ
        "window" не добавляется; уже существующий объект window не наполняется, но
        устаревший fullscreen из него удаляется.
        OSError может пробросить наружу — его гасят только set_speeds()/
        set_track_list_wheel_speed()/set_tag_row_wheel_speed()/set_volume()/
        set_pinned()/set_mark_found_track()/set_auto_scroll_active_track()/
        set_keep_pin_between_modes()/set_reset_track_list_width()/
        set_track_list_width()/set_window_state()/set_player_name()/set_language()/
        set_icon_pack()/set_show_tag_groups_on_scrollbar()/set_tag_group_size()/
        set_tag_key_switch_interval()/set_track_key_switch_interval().
        """
        payload = dict(self._data)
        payload["version"] = SCHEMA_VERSION
        scroll = payload.get("scroll")
        scroll = dict(scroll) if isinstance(scroll, dict) else {}
        scroll["speed_1"] = self._speed_1
        scroll["speed_2"] = self._speed_2
        scroll["wheel_track_list_speed"] = self._track_list_wheel_speed
        scroll["wheel_tag_row_speed"] = self._tag_row_wheel_speed
        scroll["key_tag_switch_interval"] = self._tag_key_switch_interval
        scroll["key_track_switch_interval"] = self._track_key_switch_interval
        payload["scroll"] = scroll
        # volume пишется ВСЕГДА, даже если его не было в файле: значение — источник истины
        payload["volume"] = self._volume
        # pinned — так же всегда: восстановление при следующем запуске не должно зависеть
        # от того, был ли ключ в старом файле
        payload["pinned"] = self._pinned
        # шаг 72: настройки-переключатели пишутся всегда (как volume/pinned) — иначе
        # переключение «в false» при отсутствии ключа зависело бы от старого файла
        payload["mark_found_track"] = self._mark_found_track
        payload["reset_track_list_width"] = self._reset_track_list_width
        # шаг 78: автоскролл активного трека — всегда, как остальные переключатели
        payload["auto_scroll_active_track"] = self._auto_scroll_active_track
        # шаг 85: Pin между режимами — всегда, как остальные переключатели
        payload["keep_pin_between_modes"] = self._keep_pin_between_modes
        # шаг 108: группы тегов на скроллбаре — всегда, как остальные настройки
        payload["show_tag_groups_on_scrollbar"] = self._show_tag_groups_on_scrollbar
        payload["tag_group_size"] = self._tag_group_size
        # шаг 86: язык интерфейса — всегда, как volume/pinned
        payload["language"] = self._language
        # шаг 101: пак иконок — всегда, как language
        payload["icon_pack"] = self._icon_pack
        # ширина панели — только если реально известна: устаревшее значение из файла
        # удаляется, иначе следующий запуск с выключенным сбросом взял бы старое число
        if self._track_list_width is None:
            payload.pop("track_list_width", None)
        else:
            payload["track_list_width"] = self._track_list_width
        # шаг 73: кастомное название — только при не-None: сброс названия удаляет ключ,
        # а не оставляет в файле пустую строку
        if self._player_name is None:
            payload.pop("player_name", None)
        else:
            payload["player_name"] = self._player_name
        # window — только при загруженном/заданном состоянии окна: иначе изменение
        # громкости на файле без ключа преждевременно записало бы window
        if self._window_state is not None:
            window = payload.get("window")
            window = dict(window) if isinstance(window, dict) else {}
            # старый ключ шага 71.0 (видео-fullscreen) не должен оставаться в файле
            window.pop("fullscreen", None)
            window["maximized"] = self._window_state.maximized
            window["width"] = self._window_state.width
            window["height"] = self._window_state.height
            if self._window_state.x is None:
                window.pop("x", None)
            else:
                window["x"] = self._window_state.x
            if self._window_state.y is None:
                window.pop("y", None)
            else:
                window["y"] = self._window_state.y
            payload["window"] = window
        elif isinstance(payload.get("window"), dict):
            # состояние не загружено (старый fullscreen из шага 71.0 или файл без
            # состояния): сам window не наполняем, но устаревший ключ убираем, чтобы
            # он не остался в файле после ближайшего сохранения
            stale_window = dict(payload["window"])
            stale_window.pop("fullscreen", None)
            payload["window"] = stale_window
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)

    # --- Изменение ---

    def set_speeds(self, speed_1: int, speed_2: int) -> bool:
        """Задаёт обе скорости прокрутки: валидация, кламп, запись в память и в файл.

        Не int (bool тоже не int) в любом из аргументов — False, ничего не меняется.
        Оба значения клампятся в [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]. Если оба уже
        совпадают с текущими — False без save(). Иначе значения присваиваются, затем
        save() в try/except OSError (настройка не критична, приложение не падает) и
        возвращается True — значения в памяти изменились.
        """
        if isinstance(speed_1, bool) or isinstance(speed_2, bool):
            return False
        if not isinstance(speed_1, int) or not isinstance(speed_2, int):
            return False
        speed_1 = _clamp_speed(speed_1)
        speed_2 = _clamp_speed(speed_2)
        if speed_1 == self._speed_1 and speed_2 == self._speed_2:
            return False
        self._speed_1 = speed_1
        self._speed_2 = speed_2
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить настройки в %s, значения применены только в памяти",
                self.path.name,
            )
        return True

    def set_track_list_wheel_speed(self, speed: int) -> bool:
        """Задаёт скорость прокрутки списка треков колесом мыши (шаг 106).

        Не int (bool тоже не int) — False, ничего не меняется. Значение клампится в
        [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]. Совпадает с текущим — False без save().
        Иначе присваивание, затем save() в try/except OSError (настройка не критична,
        приложение не падает) и True — значение в памяти применено.
        """
        if isinstance(speed, bool) or not isinstance(speed, int):
            return False
        speed = _clamp_speed(speed)
        if speed == self._track_list_wheel_speed:
            return False
        self._track_list_wheel_speed = speed
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить скорость прокрутки списка колесом мыши в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_tag_row_wheel_speed(self, speed: int) -> bool:
        """Задаёт скорость прокрутки ряда тегов колесом мыши (шаг 107).

        Не int (bool тоже не int) — False, ничего не меняется. Значение клампится в
        [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]. Совпадает с текущим — False без save().
        Иначе присваивание, затем save() в try/except OSError (настройка не критична,
        приложение не падает) и True — значение в памяти применено.
        """
        if isinstance(speed, bool) or not isinstance(speed, int):
            return False
        speed = _clamp_speed(speed)
        if speed == self._tag_row_wheel_speed:
            return False
        self._tag_row_wheel_speed = speed
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить скорость прокрутки ряда тегов колесом мыши в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_tag_key_switch_interval(self, value: int) -> bool:
        """Задаёт интервал автоповтора переключения тегов по клавише, мс (10..1000).

        Не int (bool тоже не int) — False, ничего не меняется. Значение клампится в
        [MIN_KEY_SWITCH_INTERVAL_MS; MAX_KEY_SWITCH_INTERVAL_MS]. Совпадает с текущим —
        False без save(). Иначе присваивание, затем save() в try/except OSError
        (настройка не критична, приложение не падает) и True.
        """
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        value = _clamp_key_switch_interval(value)
        if value == self._tag_key_switch_interval:
            return False
        self._tag_key_switch_interval = value
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить интервал переключения тегов в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_track_key_switch_interval(self, value: int) -> bool:
        """Задаёт интервал автоповтора переключения треков по клавише, мс (10..1000).

        Не int (bool тоже не int) — False, ничего не меняется. Значение клампится в
        [MIN_KEY_SWITCH_INTERVAL_MS; MAX_KEY_SWITCH_INTERVAL_MS]. Совпадает с текущим —
        False без save(). Иначе присваивание, затем save() в try/except OSError
        (настройка не критична, приложение не падает) и True.
        """
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        value = _clamp_key_switch_interval(value)
        if value == self._track_key_switch_interval:
            return False
        self._track_key_switch_interval = value
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить интервал переключения треков в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_show_tag_groups_on_scrollbar(self, flag: bool) -> bool:
        """Задаёт показ групп тегов на скроллбаре списка (шаг 108).

        Не bool — False, ничего не меняется. Совпадает с текущим — False без save().
        Иначе присваивание, затем save() в try/except OSError (настройка не критична,
        приложение не падает) и True — значение в памяти применено.
        """
        if not isinstance(flag, bool):
            return False
        if flag == self._show_tag_groups_on_scrollbar:
            return False
        self._show_tag_groups_on_scrollbar = flag
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить показ групп тегов на скроллбаре в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_tag_group_size(self, size: int) -> bool:
        """Задаёт размер группы подряд идущих треков с одним тегом (шаг 108).

        Не int (bool тоже не int) — False, ничего не меняется. Значение клампится в
        [MIN_TAG_GROUP_SIZE; MAX_TAG_GROUP_SIZE]. Совпадает с текущим — False без save().
        Иначе присваивание, затем save() в try/except OSError (настройка не критична,
        приложение не падает) и True — значение в памяти применено.
        """
        if isinstance(size, bool) or not isinstance(size, int):
            return False
        size = _clamp_tag_group_size(size)
        if size == self._tag_group_size:
            return False
        self._tag_group_size = size
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить размер группы тегов в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_volume(self, percent: int) -> bool:
        """Задаёт громкость 0..200: валидация, кламп, запись в память и в файл.

        Не int (bool тоже не int) — False, ничего не меняется. Значение клампится в
        [MIN_VOLUME; MAX_VOLUME]. Совпадает с текущим — False без save(). Иначе
        присваивание, затем save() в try/except OSError (настройка не критична,
        приложение не падает) и True — значение в памяти применено.
        """
        if isinstance(percent, bool) or not isinstance(percent, int):
            return False
        percent = _clamp_volume(percent)
        if percent == self._volume:
            return False
        self._volume = percent
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить громкость в %s, значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_pinned(self, pinned: bool) -> bool:
        """Задаёт закрепление окна поверх остальных: запись в память и в файл.

        Не bool — False, ничего не меняется. Совпадает с текущим — False без save().
        Иначе присваивание, затем save() в try/except OSError (настройка не критична,
        приложение не падает) и True — значение в памяти применено.
        """
        if not isinstance(pinned, bool):
            return False
        if pinned == self._pinned:
            return False
        self._pinned = pinned
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить закрепление окна в %s, значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_mark_found_track(self, flag: bool) -> bool:
        """Задаёт «Перейти к треку» помечает найденный трек новым: память и файл.

        Не bool — False, ничего не меняется (точно как set_pinned). Совпадает с
        текущим — False без save(). Иначе присваивание, затем save() в try/except
        OSError (настройка не критична, приложение не падает) и True — значение
        в памяти применено.
        """
        if not isinstance(flag, bool):
            return False
        if flag == self._mark_found_track:
            return False
        self._mark_found_track = flag
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить настройку «Отмечать найденный трек» в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_auto_scroll_active_track(self, flag: bool) -> bool:
        """Задаёт автоскролл активного трека и сразу пишет его в settings.json.

        Не bool — False, ничего не меняется (образец set_mark_found_track).
        Совпадает с текущим — False без save(). Иначе присваивание, затем save()
        в try/except OSError (настройка не критична, приложение не падает) и True —
        значение в памяти применено.
        """
        if not isinstance(flag, bool):
            return False
        if flag == self._auto_scroll_active_track:
            return False
        self._auto_scroll_active_track = flag
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить настройку автоскролла активного трека в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_keep_pin_between_modes(self, flag: bool) -> bool:
        """Задаёт сохранение Pin между режимами и сразу пишет его в settings.json.

        Не bool — False, ничего не меняется (образец set_auto_scroll_active_track).
        Совпадает с текущим — False без save(). Иначе присваивание, затем save()
        в try/except OSError (настройка не критична, приложение не падает) и True —
        значение в памяти применено.
        """
        if not isinstance(flag, bool):
            return False
        if flag == self._keep_pin_between_modes:
            return False
        self._keep_pin_between_modes = flag
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить настройку «Сохранять закрепление окна между "
                "режимами» в %s, значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_reset_track_list_width(self, flag: bool) -> bool:
        """Задаёт сброс ширины панели треков при запуске: память и файл.

        Не bool — False, ничего не меняется (образец set_pinned). Совпадает с
        текущим — False без save(). Иначе присваивание, затем save() в try/except
        OSError и True — значение в памяти применено.
        """
        if not isinstance(flag, bool):
            return False
        if flag == self._reset_track_list_width:
            return False
        self._reset_track_list_width = flag
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить настройку сброса ширины списка треков в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_language(self, value: str) -> bool:
        """Задаёт язык интерфейса и сразу пишет его в settings.json (шаг 86).

        Значение нормализуется (normalize_language: strip(), непустая строка без
        «/», «\\», не «.»/«..»); невалидное значение трактуется как DEFAULT_LANGUAGE.
        Совпадает с текущим — False без save(). Иначе присваивание, затем save() в
        try/except OSError (настройка не критична, приложение не падает) и True.
        """
        normalized = normalize_language(value)
        target = normalized if normalized is not None else DEFAULT_LANGUAGE
        if target == self._language:
            return False
        self._language = target
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить язык интерфейса в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_icon_pack(self, value: str) -> bool:
        """Задаёт пак иконок и сразу пишет его в settings.json (шаг 101).

        Значение нормализуется (normalize_icon_pack: strip(), непустая строка без
        «/», «\\», не «.»/«..»); невалидное значение трактуется как DEFAULT_ICON_PACK.
        Совпадает с текущим — False без save(). Иначе присваивание, затем save() в
        try/except OSError (настройка не критична, приложение не падает) и True.
        """
        normalized = normalize_icon_pack(value)
        target = normalized if normalized is not None else DEFAULT_ICON_PACK
        if target == self._icon_pack:
            return False
        self._icon_pack = target
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить пак иконок в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_track_list_width(self, width: int | None) -> bool:
        """Запоминает ширину панели треков и сразу пишет её в settings.json.

        None — очистка значения (следующий save() удалит ключ из файла). Не int
        (bool тоже не int) или int <= 0 — False, ничего не меняется. Совпадает с
        текущим — False без save(). Иначе присваивание, save() в try/except OSError
        (настройка не критична, приложение не падает) и True.
        """
        if width is None:
            if self._track_list_width is None:
                return False
        elif isinstance(width, bool) or not isinstance(width, int) or width <= 0:
            return False
        elif width == self._track_list_width:
            return False
        self._track_list_width = width
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить ширину списка треков в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_player_name(self, name: str | None) -> bool:
        """Задаёт кастомное название плеера и сразу пишет его в settings.json.

        None — сброс названия (следующий save() удалит ключ из файла). Не str и не
        None — False, ничего не меняется. Строка нормализуется (_normalize_player_name:
        переводы строк и табуляция → пробел, затем strip()); пусто после нормализации
        означает None, то есть сброс. Совпадает с текущим — False без save(). Иначе
        присваивание, save() в try/except OSError (настройка не критична, приложение не
        падает) и True — новое значение уже в памяти. Образец — set_track_list_width.
        """
        if name is None:
            target = None
        elif not isinstance(name, str):
            return False
        else:
            target = self._normalize_player_name(name)
        if target == self._player_name:
            return False
        self._player_name = target
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить название плеера в %s, "
                "значение применено только в памяти",
                self.path.name,
            )
        return True

    def set_window_state(self, state: WindowState) -> bool:
        """Запоминает состояние ОКНА плеера и сразу пишет его в settings.json.

        Не WindowState или неверный тип любого поля (maximized — bool,
        x/y — int кроме bool либо None, width/height — int кроме bool > 0) — False,
        ничего не меняется. Состояние совпадает с текущим — False без save().
        Иначе состояние запоминается, save() вызывается в try/except OSError
        (настройка не критична, приложение не падает) и возвращается True.
        Видео-fullscreen (режим _enter_fullscreen) в состояние НЕ входит.
        """
        if not isinstance(state, WindowState):
            return False
        if not self._is_valid_window_state(state):
            return False
        current = self.window_state
        if (
            state.maximized == current.maximized
            and state.x == current.x
            and state.y == current.y
            and state.width == current.width
            and state.height == current.height
        ):
            return False
        self._window_state = WindowState(
            maximized=state.maximized,
            x=state.x,
            y=state.y,
            width=state.width,
            height=state.height,
        )
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось сохранить состояние окна в %s, значение применено только в памяти",
                self.path.name,
            )
        return True

    # --- Внутреннее ---

    def _load_legacy(self) -> None:
        """Миграция старого scroll_settings.json (схема v1) в settings.json."""
        legacy_path = self.path.with_name(LEGACY_SCROLL_SETTINGS_NAME)
        if not legacy_path.exists():
            return
        try:
            data = self._read_json_object(legacy_path)
        except (OSError, ValueError):
            self._reset_defaults()
            self._quarantine(legacy_path)
            return
        self._speed_1 = self._parse_speed(data.get("speed_1"), DEFAULT_SCROLL_SPEED_1)
        self._speed_2 = self._parse_speed(data.get("speed_2"), DEFAULT_SCROLL_SPEED_2)
        # Скорости колеса и интервалы переключения по клавише в legacy нет —
        # остаются default и уйдут в save()
        self._track_list_wheel_speed = DEFAULT_TRACK_LIST_WHEEL_SPEED
        self._tag_row_wheel_speed = DEFAULT_TAG_ROW_WHEEL_SPEED
        self._tag_key_switch_interval = DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS
        self._track_key_switch_interval = DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS
        # Групп тегов на скроллбаре в legacy нет — сбрасываем в defaults для save()
        self._show_tag_groups_on_scrollbar = DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR
        self._tag_group_size = DEFAULT_TAG_GROUP_SIZE
        # Громкости в legacy нет — она остаётся значением по умолчанию
        self._volume = DEFAULT_VOLUME
        # Новая схема: старые ключи верхнего уровня (version/speed_1/speed_2) не тащим
        self._data = {}
        try:
            self.save()
        except OSError:
            log.warning(
                "Не удалось создать %s при миграции %s, значения применены только в памяти",
                self.path.name,
                LEGACY_SCROLL_SETTINGS_NAME,
            )
            return
        try:
            os.remove(legacy_path)
        except OSError:
            log.warning(
                "Не удалось удалить %s после миграции в %s",
                LEGACY_SCROLL_SETTINGS_NAME,
                self.path.name,
            )

    def _remove_legacy(self) -> None:
        """Best-effort удаление старого файла: единый файл настроек остаётся один."""
        legacy_path = self.path.with_name(LEGACY_SCROLL_SETTINGS_NAME)
        if not legacy_path.exists():
            return
        try:
            os.remove(legacy_path)
        except OSError:
            log.warning("Не удалось удалить устаревший %s", LEGACY_SCROLL_SETTINGS_NAME)

    @staticmethod
    def _read_json_object(path: Path) -> dict:
        """Читает JSON-объект схемы v1; любое отклонение — ValueError (или OSError)."""
        # utf-8-sig терпит BOM после правки файла блокнотом
        with open(path, encoding="utf-8-sig") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            raise ValueError("корень файла не объект")
        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise ValueError("версия схемы не целое")
        if version != SCHEMA_VERSION:
            raise ValueError("неизвестная версия схемы")
        return data

    @staticmethod
    def _parse_window_state(window: dict) -> WindowState:
        """Собирает WindowState из объекта "window": каждое поле валидируется отдельно."""
        maximized = window.get("maximized")
        return WindowState(
            maximized=(
                maximized if isinstance(maximized, bool) else DEFAULT_WINDOW_MAXIMIZED
            ),
            x=Settings._parse_window_coordinate(window.get("x")),
            y=Settings._parse_window_coordinate(window.get("y")),
            width=Settings._parse_window_size(window.get("width"), DEFAULT_WINDOW_WIDTH),
            height=Settings._parse_window_size(window.get("height"), DEFAULT_WINDOW_HEIGHT),
        )

    @staticmethod
    def _parse_window_coordinate(value) -> int | None:
        """int (bool исключён) — координата; отсутствует/null/неверный тип → None."""
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    @staticmethod
    def _parse_window_size(value, default: int) -> int:
        """int (bool исключён) > 0 — размер; отсутствует/неверного типа/<= 0 → default."""
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return default
        return value

    @staticmethod
    def _is_valid_window_state(state: WindowState) -> bool:
        """Проверка типов полей WindowState перед set_window_state."""
        if not isinstance(state.maximized, bool):
            return False
        for coordinate in (state.x, state.y):
            if coordinate is None:
                continue
            if isinstance(coordinate, bool) or not isinstance(coordinate, int):
                return False
        for size in (state.width, state.height):
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                return False
        return True

    @staticmethod
    def _normalize_player_name(value) -> str | None:
        """Нормализует кастомное название плеера (одна точка для load и сеттера).

        Не str → None. Переводы строк и табуляция заменяются пробелом (однострочный
        лейбл шапки и заголовок окна не должны разъезжаться), затем strip(). Пусто
        после нормализации → None («кастомного названия нет»). Внутренние повторные
        пробелы НЕ сжимаются и длина НЕ ограничивается: пользователь вправе расставить
        пробелы сам, а обрезку по ширине делает лейбл шапки.
        """
        if not isinstance(value, str):
            return None
        normalized = (
            value.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
        )
        if not normalized:
            return None
        return normalized

    @staticmethod
    def _parse_speed(value, default: int) -> int:
        """int (bool исключён) → кламп в [MIN; MAX]; отсутствует/неверного типа → default."""
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return _clamp_speed(value)

    @staticmethod
    def _parse_tag_group_size(value, default: int) -> int:
        """int (bool исключён) → кламп в [MIN_TAG_GROUP_SIZE; MAX_TAG_GROUP_SIZE]; иначе default."""
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return _clamp_tag_group_size(value)

    @staticmethod
    def _parse_key_switch_interval(value, default: int) -> int:
        """int (bool исключён) → кламп в [MIN; MAX] мс; отсутствует/неверного типа → default."""
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return _clamp_key_switch_interval(value)

    @staticmethod
    def _parse_volume(value, default: int = DEFAULT_VOLUME) -> int:
        """int (bool исключён) → кламп в [MIN_VOLUME; MAX_VOLUME]; иначе default."""
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return _clamp_volume(value)

    def _reset_defaults(self) -> None:
        """Значения по умолчанию и пустой сырой корень."""
        self._speed_1 = DEFAULT_SCROLL_SPEED_1
        self._speed_2 = DEFAULT_SCROLL_SPEED_2
        self._track_list_wheel_speed = DEFAULT_TRACK_LIST_WHEEL_SPEED
        self._tag_row_wheel_speed = DEFAULT_TAG_ROW_WHEEL_SPEED
        self._tag_key_switch_interval = DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS
        self._track_key_switch_interval = DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS
        self._volume = DEFAULT_VOLUME
        self._pinned = DEFAULT_PINNED
        self._mark_found_track = DEFAULT_MARK_FOUND_TRACK
        self._reset_track_list_width = DEFAULT_RESET_TRACK_LIST_WIDTH
        self._auto_scroll_active_track = DEFAULT_AUTO_SCROLL_ACTIVE_TRACK
        self._keep_pin_between_modes = DEFAULT_KEEP_PIN_BETWEEN_MODES
        self._show_tag_groups_on_scrollbar = DEFAULT_SHOW_TAG_GROUPS_ON_SCROLLBAR
        self._tag_group_size = DEFAULT_TAG_GROUP_SIZE
        self._language = DEFAULT_LANGUAGE
        self._track_list_wheel_speed = DEFAULT_TRACK_LIST_WHEEL_SPEED
        # Карантин файла: ширина панели «никогда не сохранялась»
        self._track_list_width = None
        # Карантин файла: кастомного названия нет — UI покажет путь BASE_DIR
        self._player_name = DEFAULT_PLAYER_NAME
        # Карантин файла: состояние окна не загружено, save() не добавит ключ "window"
        self._window_state = None
        self._data = {}

    def _quarantine(self, path: Path) -> None:
        """Переименовывает повреждённый файл в <имя>.corrupt-<YYYYMMDD-HHMMSS>.json."""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}")
        try:
            os.replace(path, backup_path)
        except OSError:
            log.warning(
                "Не удалось переименовать повреждённый файл настроек %s, "
                "взяты значения по умолчанию",
                path.name,
            )
            return
        log.warning(
            "Файл настроек %s повреждён, переименован в %s, взяты значения по умолчанию",
            path.name,
            backup_path.name,
        )
