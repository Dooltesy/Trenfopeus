"""Горячие клавиши управления текущим треком — слой ввода, без mpv и без библиотеки.

Модуль не знает ни о `Library`, ни о `mpv`: наружу он отдаёт только сигналы-намерения,
а действия выполняет `MainWindow` через `PlayerController`. QShortcut/QAction здесь не
используются: они не дают KeyRelease, без которого нельзя сделать собственный автоповтор
стрелок, и перехватывают ввод даже там, где он должен остаться текстовым.

Набор действий и сочетаний читается из `hotkeys.txt` (`app.hotkeys_config`):
уникальная клавиша работает из любой активной области, `cross`-клавиша — только в
своей категории, внутрикатегорийный `conflict` не срабатывает вовсе. Активная область
(`active_track`/`controls`/`track_list`) живёт только в памяти; переключатели F1/F2/F3
переназначаются как остальные действия. Новые действия отдаются сигналом
`actionTriggered(action_id)`, а нажатие переключателя области дополнительно даёт
`areaSwitchRequested(category)`. Режимы `normal`/`mini`/`pip` фильтруют допустимые
действия и активные области; при активном выделении в `track_list` действия футера
имеют приоритет над действиями списка. Символы `;`/`/`/`.` — физические OEM-клавиши
без Shift, а `:`/`?`/`>` — те же OEM-клавиши с неявным Shift.

Фильтр ставится РОВНО один раз — на `QApplication`, поэтому ловит клавиатуру и колесо
независимо от того, какой виджет сейчас в фокусе, а гарды (`_is_blocked`, `_is_text_input`,
`_is_settings_window_active`, `_is_wheel_allowed`) отсекают чужие контексты.
"""

from pathlib import Path

from PyQt6.QtCore import QEvent, QObject, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from app import hotkeys_config as hc
from app.popup_navigation import is_popup_navigation_event, managed_popup_active
from app.settings import (
    DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS,
    DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS,
    MAX_KEY_SWITCH_INTERVAL_MS,
    MIN_KEY_SWITCH_INTERVAL_MS,
)

# Шаг стрелок Вверх/Вниз: 5% — достаточно крупно, чтобы не жать по десять раз.
VOLUME_STEP_KEY = 5
# Шаг одного «щелка» колеса: 1%, потому что колесом удобно подстраивать точно.
VOLUME_STEP_WHEEL = 1
# Шаг стрелок Влево/Вправо: 5 секунд — привычный размер перемотки в плеерах.
SEEK_STEP_MS = 5000
# Шаг цифр 0–9: каждая цифра перематывает на 10% прогресса (0→0%, 9→90%).
SEEK_DIGIT_PERCENT_STEP = 10
# Задержка перед началом автоповтора: 450 мс, чтобы короткое нажатие давало один шаг.
SEEK_REPEAT_DELAY_MS = 450
# Интервал автоповтора: 90 мс — примерно 11 шагов в секунду, без «прыжков» позиции.
SEEK_REPEAT_INTERVAL_MS = 90
# Один «щелчок» колеса в единицах angleDelta (стандарт Windows — 120).
WHEEL_UNITS_PER_STEP = 120

# Действия переключения тегов/треков: свой настраиваемый интервал автоповтора.
TAG_SWITCH_ACTIONS: frozenset[str] = frozenset({"previous_tag", "next_tag"})
TRACK_SWITCH_ACTIONS: frozenset[str] = frozenset(
    {"select_prev_track", "select_next_track"}
)
# Действия, которые шагают с автоповтором, пока клавиша(ы) удерживаются.
REPEATABLE_ACTIONS: frozenset[str] = frozenset(
    {"volume_up", "volume_down", "seek_backward", "seek_forward"}
) | TAG_SWITCH_ACTIONS | TRACK_SWITCH_ACTIONS
# Обычные (назначаемые) токены, которые отслеживаются как физически удержанные.
TRACKED_TOKENS: frozenset[str] = frozenset(hc.KEY_TOKENS)
# Токены, которые не перехватываются никогда.
IGNORED_TOKENS: frozenset[str] = frozenset({"Esc", "Enter"})

# Допустимые режимы движка.
MODE_NORMAL = "normal"
MODE_MINI = "mini"
MODE_PIP = "pip"
MODES: frozenset[str] = frozenset({MODE_NORMAL, MODE_MINI, MODE_PIP})

# Действия, недоступные в mini (всё остальное, включая футер по правилам, работает).
_MINI_DISABLED_ACTIONS: frozenset[str] = frozenset(
    {
        "area_active_track",
        "open_settings",
        "edit_player_name",
        "active_edit_title",
        "active_edit_description",
        "active_edit_tags",
        "active_hide_track",
        "active_archive_track",
        "list_edit_title",
        "list_edit_description",
        "list_edit_tags",
        "list_hide_track",
        "list_archive_track",
        "list_reveal_file",
        "list_goto_track",
        "footer_edit_tags",
        "footer_hide_track",
        "footer_archive_track",
    }
)
# Действия, доступные в pip (плюс жёсткие цифры и колесо громкости).
_PIP_ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {
        "playback_toggle",
        "volume_up",
        "volume_down",
        "seek_backward",
        "seek_forward",
        "seek_start",
        "toggle_mini",
        "toggle_pip",
        "active_loop_track",
        "active_mute_toggle",
        "active_previous_track",
        "active_next_track",
    }
)

# Qt.Key → Windows VK для синтетических событий без nativeVirtualKey.
_QT_KEY_TO_VK: dict[int, int] = {}
for _token in hc.KEY_TOKENS:
    _vk = hc.token_to_vk(_token)
    _qt_key = getattr(Qt.Key, f"Key_{_token}", None)
    if _vk is not None and _qt_key is not None:
        _QT_KEY_TO_VK[int(_qt_key.value)] = _vk
# OEM-клавиши ; / . : Qt.Key_Semicolon/Slash/Period и варианты с Shift (Colon/Question/Greater).
for _vk, _qt_names in (
    (hc.token_to_vk(":"), ("Key_Colon", "Key_Semicolon")),
    (hc.token_to_vk("?"), ("Key_Question", "Key_Slash")),
    (hc.token_to_vk(">"), ("Key_Greater", "Key_Period")),
):
    if _vk is None:
        continue
    for _qt_name in _qt_names:
        _qt_key = getattr(Qt.Key, _qt_name, None)
        if _qt_key is not None:
            _QT_KEY_TO_VK[int(_qt_key.value)] = _vk


class PlaybackHotkeys(QObject):
    """App-level фильтр клавиатуры/колеса: превращает ввод в сигналы-намерения.

    Стрелки (и любые переназначенные на них действия) шагают сами: первый шаг сразу,
    затем пауза 450 мс и шаги каждые 90 мс. Переключение тегов/треков повторяется так же,
    но с настраиваемым интервалом (по умолчанию 90 мс, 10..1000). Остальные действия —
    однократно на нажатие.
    Цифры верхнего ряда и NumPad (с NumLock) жёстко дают долю прогресса 0.0–0.9;
    Esc/Enter не перехватываются; сочетания — Ctrl/Alt/Shift (exact match) + 1–2 клавиши,
    Meta/Win не перехватывается.
    """

    playbackToggleRequested = pyqtSignal()   # playback_toggle: пауза/продолжить
    fullscreenToggleRequested = pyqtSignal()  # fullscreen_toggle: fullscreen вкл/выкл
    volumeStepRequested = pyqtSignal(int)    # ±5 (клавиши) / ±1 (колесо), проценты
    seekStepRequested = pyqtSignal(int)      # ±5000 мс (перемотка)
    seekStartRequested = pyqtSignal()        # seek_start: в начало трека
    seekFractionRequested = pyqtSignal(float)  # цифры 0–9: доля прогресса 0.0..0.9
    sectionSwitchRequested = pyqtSignal(str)   # "queue" / "all"
    activeAreaChanged = pyqtSignal(str)        # id категории активной области
    areaSwitchRequested = pyqtSignal(str)      # нажатие F1/F2/F3 (id категории)
    actionTriggered = pyqtSignal(str)          # новые действия: action_id

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        hotkeys_path: Path | str | None = None,
    ) -> None:
        super().__init__(parent)
        self._hotkeys_path: Path | None = (
            Path(hotkeys_path) if hotkeys_path is not None else None
        )
        self._bindings: dict[str, str] = {}
        self._statuses: dict[str, str] = {}
        # action_id -> (модификаторы, токены клавиш, VK клавиш)
        self._parsed: dict[
            str, tuple[frozenset[str], frozenset[str], frozenset[int]]
        ] = {}
        self._active_area: str = hc.CATEGORY_ACTIVE_TRACK
        self._saved_normal_area: str = hc.CATEGORY_ACTIVE_TRACK
        self._mode: str = MODE_NORMAL
        self._selection_active: bool = False

        self._wheel_surfaces: list[QWidget] = []
        self._wheel_accum: int = 0
        self._shutdown_done: bool = False

        # Удерживаемые физически обычные VK в порядке нажатия (последний = активный).
        self._pressed_vks: list[int] = []
        # VK, чьи нажатия/отпускания были потреблены (чтобы парно глушить KeyRelease).
        self._consumed_vks: set[int] = set()
        # Текущий набор модификаторов обычного ввода (для проверки автоповтора).
        self._current_mods: frozenset[str] = frozenset()
        # Активный автоповтор: действие, требуемые VK и модификаторы.
        self._repeat_action: str | None = None
        self._repeat_keys: frozenset[int] = frozenset()
        self._repeat_mods: frozenset[str] = frozenset()
        # Интервалы автоповтора переключения тегов/треков (мс, 10..1000).
        self._tag_switch_interval_ms: int = DEFAULT_TAG_KEY_SWITCH_INTERVAL_MS
        self._track_switch_interval_ms: int = DEFAULT_TRACK_KEY_SWITCH_INTERVAL_MS

        self._delay_timer = QTimer(self)
        self._delay_timer.setSingleShot(True)
        self._delay_timer.setInterval(SEEK_REPEAT_DELAY_MS)
        self._delay_timer.timeout.connect(self._on_repeat_delay)
        self._repeat_timer = QTimer(self)
        self._repeat_timer.setInterval(SEEK_REPEAT_INTERVAL_MS)
        self._repeat_timer.timeout.connect(self._on_repeat_tick)

        self._load_bindings()

        app = QApplication.instance()
        if app is not None:
            # РОВНО один установщик: второго QApplication-фильтра в проекте быть не должно
            app.installEventFilter(self)

    # --- Публичный API ---

    @property
    def active_area(self) -> str:
        """Id активной категории горячих клавиш."""
        return self._active_area

    @property
    def mode(self) -> str:
        """Текущий режим окна: normal / mini / pip."""
        return self._mode

    @property
    def selection_active(self) -> bool:
        """True, если в списке треков есть активное выделение (приоритет футера)."""
        return self._selection_active

    @property
    def bindings(self) -> dict[str, str]:
        """Копия текущих привязок action_id → каноническая комбинация."""
        return dict(self._bindings)

    @property
    def tag_switch_interval(self) -> int:
        """Текущий интервал автоповтора переключения тегов, мс."""
        return self._tag_switch_interval_ms

    @property
    def track_switch_interval(self) -> int:
        """Текущий интервал автоповтора переключения треков, мс."""
        return self._track_switch_interval_ms

    def set_tag_switch_interval(self, ms: object) -> bool:
        """Задаёт интервал повтора тегов (мс): не int/bool игнорируется, кламп 10..1000."""
        if isinstance(ms, bool) or not isinstance(ms, int):
            return False
        value = max(
            MIN_KEY_SWITCH_INTERVAL_MS, min(ms, MAX_KEY_SWITCH_INTERVAL_MS)
        )
        if value == self._tag_switch_interval_ms:
            return False
        self._tag_switch_interval_ms = value
        if self._repeat_action in TAG_SWITCH_ACTIONS and self._repeat_timer.isActive():
            self._repeat_timer.setInterval(value)
        return True

    def set_track_switch_interval(self, ms: object) -> bool:
        """Задаёт интервал повтора треков (мс): не int/bool игнорируется, кламп 10..1000."""
        if isinstance(ms, bool) or not isinstance(ms, int):
            return False
        value = max(
            MIN_KEY_SWITCH_INTERVAL_MS, min(ms, MAX_KEY_SWITCH_INTERVAL_MS)
        )
        if value == self._track_switch_interval_ms:
            return False
        self._track_switch_interval_ms = value
        if (
            self._repeat_action in TRACK_SWITCH_ACTIONS
            and self._repeat_timer.isActive()
        ):
            self._repeat_timer.setInterval(value)
        return True

    def set_switch_intervals(self, tag_ms: object, track_ms: object) -> None:
        """Удобный сеттер обоих интервалов сразу (невалидные игнорируются)."""
        self.set_tag_switch_interval(tag_ms)
        self.set_track_switch_interval(track_ms)

    def _set_active_area(self, category: str) -> None:
        """Меняет активную область и эмитит activeAreaChanged только при смене."""
        if category == self._active_area:
            return
        self._active_area = category
        self.activeAreaChanged.emit(category)

    def set_active_area(self, category: str) -> None:
        """Переключает активную область (неизвестная/недоступная в режиме игнорируется)."""
        if not isinstance(category, str) or category not in hc.CATEGORY_ORDER:
            return
        if self._mode == MODE_MINI and category == hc.CATEGORY_ACTIVE_TRACK:
            return
        if self._mode == MODE_PIP and category != hc.CATEGORY_ACTIVE_TRACK:
            return
        if category == self._active_area:
            return
        self.stop_repeat()
        self._set_active_area(category)

    def set_mode(self, mode: str) -> None:
        """Переключает режим normal/mini/pip с сохранением/восстановлением области."""
        if not isinstance(mode, str) or mode not in MODES:
            return
        if mode == self._mode:
            return
        self.stop_repeat()
        if self._mode == MODE_NORMAL and self._active_area in hc.CATEGORY_ORDER:
            self._saved_normal_area = self._active_area
        self._mode = mode
        if mode == MODE_PIP:
            self._set_active_area(hc.CATEGORY_ACTIVE_TRACK)
        elif mode == MODE_MINI:
            if self._active_area not in hc.CATEGORY_ORDER or (
                self._active_area == hc.CATEGORY_ACTIVE_TRACK
            ):
                self._set_active_area(hc.CATEGORY_CONTROLS)
        else:
            target = self._saved_normal_area
            if target not in hc.CATEGORY_ORDER:
                target = (
                    self._active_area
                    if self._active_area in hc.CATEGORY_ORDER
                    else hc.CATEGORY_ACTIVE_TRACK
                )
            self._set_active_area(target)

    def set_selection_active(self, active: bool) -> None:
        """Включает/выключает приоритет действий футера в списке треков."""
        value = bool(active)
        if value == self._selection_active:
            return
        self._selection_active = value

    def reload_hotkeys(self) -> None:
        """Перечитывает hotkeys.txt с сохранённого пути и пересчитывает конфликты."""
        self.stop_repeat()
        self._load_bindings()
        if self._active_area not in hc.CATEGORY_ORDER:
            fallback = (
                hc.CATEGORY_CONTROLS
                if self._mode == MODE_MINI
                else hc.CATEGORY_ACTIVE_TRACK
            )
            self._set_active_area(fallback)
        if self._saved_normal_area not in hc.CATEGORY_ORDER:
            self._saved_normal_area = hc.CATEGORY_ACTIVE_TRACK

    def add_wheel_surface(self, widget: QWidget) -> None:
        """Регистрирует поверхность, над которой колесо меняет громкость (идемпотентно)."""
        if widget in self._wheel_surfaces:
            return
        self._wheel_surfaces.append(widget)

    def stop_repeat(self) -> None:
        """Останавливает автоповтор и забывает удержанные клавиши."""
        self._cancel_repeat()
        self._pressed_vks.clear()
        self._consumed_vks.clear()
        self._current_mods = frozenset()

    def shutdown(self) -> None:
        """Снимает app-level фильтр при выходе (идемпотентно)."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self.stop_repeat()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    # --- Загрузка привязок ---

    def _resolve_path(self) -> Path:
        """Сохранённый путь или актуальный HOTKEYS_PATH (вычисляется в момент вызова)."""
        if self._hotkeys_path is not None:
            return self._hotkeys_path
        return Path(hc.HOTKEYS_PATH)

    def _load_bindings(self) -> None:
        """Читает hotkeys.txt, пересобирает статусы конфликтов и разбор сочетаний."""
        self._bindings = hc.load_hotkeys(self._resolve_path())
        self._statuses = hc.analyze_hotkeys(self._bindings)
        self._parsed = {}
        for action_id, combo in self._bindings.items():
            action = hc.ACTIONS_BY_ID.get(action_id)
            if action is not None and action.category == hc.CATEGORY_POPUPS:
                # Шаг 134: клавиши попапов обслуживает отдельный движок, не плеер.
                continue
            parsed = hc.parse_combo(combo)
            if parsed is None:
                continue
            mods, key_tokens = parsed
            vks: set[int] = set()
            for token in key_tokens:
                vk = hc.token_to_vk(token)
                if vk is None:
                    break
                vks.add(vk)
            else:
                self._parsed[action_id] = (
                    frozenset(mods),
                    frozenset(key_tokens),
                    frozenset(vks),
                )

    def _is_action_allowed_in_mode(self, action_id: str) -> bool:
        """Фильтр допустимых действий по текущему режиму окна."""
        if self._mode == MODE_MINI:
            return action_id not in _MINI_DISABLED_ACTIONS
        if self._mode == MODE_PIP:
            return action_id in _PIP_ALLOWED_ACTIONS
        return True

    def _is_action_enabled_now(self, action_id: str) -> bool:
        """Режим + статус (ok/cross/conflict) + правило футера при выделении."""
        if not self._is_action_allowed_in_mode(action_id):
            return False
        action = hc.ACTIONS_BY_ID.get(action_id)
        if action is None:
            return False
        if hc.action_conflict_group(action) == hc.TRACK_LIST_FOOTER_GROUP:
            if (
                self._active_area != hc.CATEGORY_TRACK_LIST
                or not self._selection_active
            ):
                return False
        status = self._statuses.get(action_id, hc.HOTKEY_OK)
        if status == hc.HOTKEY_OK:
            return True
        if status == hc.HOTKEY_CROSS:
            return action.category == self._active_area
        return False

    def _select_action(self, enabled: list):
        """Выбирает действие: футер при выделении в track_list, иначе специфичное."""
        footer_candidates = [a for a in enabled if hc.is_footer_action(a)]
        if (
            self._active_area == hc.CATEGORY_TRACK_LIST
            and self._selection_active
            and footer_candidates
        ):
            pool = footer_candidates
        else:
            pool = enabled
        return max(
            pool,
            key=lambda a: (len(self._parsed[a.id][1]), -self._action_index(a.id)),
        )

    # --- Фильтр событий ---

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Порядок ветвлений важен: колесо → клавиши → потеря фокуса."""
        if self._shutdown_done:
            return False
        if not isinstance(watched, QWidget):
            # QApplication-фильтр получает события и НЕ-виджетов (например, таймеров)
            return False

        event_type = event.type()
        if event_type == QEvent.Type.Wheel:
            return self._handle_wheel(watched, event)
        if event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return self._handle_key(watched, event)
        if event_type in (QEvent.Type.FocusOut, QEvent.Type.WindowDeactivate):
            self.stop_repeat()
            return False
        return False

    # --- Клавиатура ---

    def _handle_key(self, watched: QWidget, event: QEvent) -> bool:
        """Обрабатывает клавиши/сочетания; чужие контексты отпускает дальше."""
        if managed_popup_active():
            # Управляемый попап: навигационные клавиши принадлежат ему, но остальные
            # горячие клавиши плеера продолжают работать (кроме текстового ввода).
            self.stop_repeat()
            if is_popup_navigation_event(event, self._resolve_path()):
                return False
        elif self._is_blocked():
            # Неуправляемый popup/модальное окно: прежняя полная блокировка.
            # Могли открыться при зажатой стрелке — не мотаем в фоне.
            self.stop_repeat()
            return False  # popup/модальное окно: не мешаем ему
        focus = QApplication.focusWidget() or watched
        if self._is_text_input(focus):
            self.stop_repeat()
            return False  # QLineEdit поиска, поля названия/описания, hex-ввод цвета
        if self._is_settings_window_active(watched, focus):
            # окно настроек (включая его захват клавиши) не должен перехватываться плеером
            self.stop_repeat()
            return False

        event_type = event.type()
        auto = event.isAutoRepeat()
        vk = self._event_vk(event)
        token = hc.vk_to_token(vk) if vk is not None else None
        if token in IGNORED_TOKENS or event.key() in (
            Qt.Key.Key_Escape,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            # Esc/Enter всегда идут дальше (диалоги, настройки, поиск)
            return False

        # Цифры 0–9 верхнего ряда/NumPad (с NumLock) без модификаторов — жёстко зашиты
        digit = self._digit_for_event(event)
        if digit is not None:
            if event_type == QEvent.Type.KeyPress and not auto:
                self.seekFractionRequested.emit(
                    digit * SEEK_DIGIT_PERCENT_STEP / 100.0
                )
            return True  # авто-повтор и KeyRelease цифры тоже глушим

        mods, meta = self._event_modifiers(event)
        if meta:
            # Win/Meta-сочетания зарезервированы ОС: не перехватываем и не срабатываем
            self.stop_repeat()
            return False

        self._update_modifiers(mods)

        if vk is None or token not in TRACKED_TOKENS:
            return False

        if event_type == QEvent.Type.KeyRelease:
            return self._handle_key_release(vk, auto)
        return self._handle_key_press(vk, mods, auto)

    def _update_modifiers(self, mods: frozenset[str]) -> None:
        """Запоминает модификаторы; при несоответствии останавливает автоповтор."""
        self._current_mods = mods
        if self._repeat_action is not None and self._repeat_mods != mods:
            self._cancel_repeat()

    def _handle_key_press(self, vk: int, mods: frozenset[str], auto: bool) -> bool:
        """KeyPress: первое нажатие запускает действие, ОС-повтор только глушится."""
        if auto:
            if vk in self._consumed_vks:
                return True
            if self._matching_actions(vk, mods):
                return True  # ОС-повтор не создаёт шагов: шагает наш таймер
            return False

        if vk in self._pressed_vks:
            self._pressed_vks.remove(vk)
        self._pressed_vks.append(vk)

        matches = self._matching_actions(vk, mods)
        if not matches:
            return False

        # Комбинация совпала с привязкой — потребляем нажатие в любом случае
        self._consumed_vks.add(vk)

        enabled = [a for a in matches if self._is_action_enabled_now(a.id)]
        if not enabled:
            # Все совпавшие действия запрещены (конфликт/чужая область) — без действий
            return True

        # Предпочитаем более специфичное сочетание (Q+W важнее одиночной Q)
        action = self._select_action(enabled)
        if action.is_area_switch:
            self.areaSwitchRequested.emit(action.category)
            self.set_active_area(action.category)
            # set_active_area мог очистить состояние — помним, что отпускание глушим
            self._consumed_vks.add(vk)
            return True

        self._emit_action(action.id)
        if action.id in REPEATABLE_ACTIONS:
            self._start_repeat(action.id)
        # Слот мог сменить режим/область и очистить состояние — отпускание глушим
        self._consumed_vks.add(vk)
        return True

    def _handle_key_release(self, vk: int, auto: bool) -> bool:
        """KeyRelease: убирает клавишу из удержания и корректно завершает повтор."""
        if auto:
            # авто-отпускание не меняет состав удерживаемых клавиш
            return vk in self._consumed_vks
        if vk in self._pressed_vks:
            self._pressed_vks.remove(vk)
        was_consumed = vk in self._consumed_vks
        self._consumed_vks.discard(vk)
        self._after_hold_changed()
        return was_consumed

    def _after_hold_changed(self) -> None:
        """Проверяет, что активный автоповтор всё ещё удерживается; иначе ищет замену."""
        if self._repeat_action is None:
            return
        if self._repeat_satisfied():
            return
        self._cancel_repeat()
        # Например, при отпускании Down продолжаем удерживаемый Up (как раньше)
        self._resume_repeat_from_held()

    def _resume_repeat_from_held(self) -> None:
        """Возобновляет автоповтор для другой удерживаемой клавиши направления."""
        if not self._pressed_vks:
            return
        for vk in reversed(self._pressed_vks):
            matches = [
                action
                for action in self._matching_actions(vk, self._current_mods)
                if action.id in REPEATABLE_ACTIONS and self._is_action_enabled_now(action.id)
            ]
            if not matches:
                continue
            action = self._select_action(matches)
            self._repeat_action = action.id
            self._repeat_keys = self._parsed[action.id][2]
            self._repeat_mods = self._parsed[action.id][0]
            self._delay_timer.stop()
            self._repeat_timer.stop()
            self._repeat_timer.setInterval(self._repeat_interval_for(action.id))
            self._delay_timer.start(SEEK_REPEAT_DELAY_MS)
            return

    def _matching_actions(self, vk: int, mods: frozenset[str]):
        """Действия, чья комбинация совпадает с модификаторами и удерживаемыми VK.

        Нажатая клавиша обязана входить в сочетание (иначе удержание Q и нажатие
        посторонней W повторно запускало бы одиночное действие Q); остальные клавиши
        сочетания должны быть среди удерживаемых.
        """
        held = set(self._pressed_vks)
        result = []
        for action in hc.ACTIONS:
            parsed = self._parsed.get(action.id)
            if parsed is None:
                continue
            action_mods, action_keys, action_vks = parsed
            if vk not in action_vks:
                continue
            if not action_vks.issubset(held):
                continue
            # Символы :/?/> — неявный физический Shift, в модификаторы не входит;
            # ; / . — обычные OEM-клавиши без Shift (модификаторы exact match).
            if any(hc.token_requires_shift(token) for token in action_keys):
                if "Shift" not in mods:
                    continue
                effective_mods = mods - {"Shift"}
            else:
                effective_mods = mods
            if action_mods != effective_mods:
                continue
            result.append(action)
        return result

    @staticmethod
    def _action_index(action_id: str) -> int:
        """Позиция действия в реестре ACTIONS (для стабильного выбора)."""
        for index, action in enumerate(hc.ACTIONS):
            if action.id == action_id:
                return index
        return len(hc.ACTIONS)

    # --- Автоповтор ---

    def _repeat_interval_for(self, action_id: str) -> int:
        """Интервал автоповтора для действия: теги/треки — свой, остальные — 90 мс."""
        if action_id in TAG_SWITCH_ACTIONS:
            return self._tag_switch_interval_ms
        if action_id in TRACK_SWITCH_ACTIONS:
            return self._track_switch_interval_ms
        return SEEK_REPEAT_INTERVAL_MS

    def _start_repeat(self, action_id: str) -> None:
        """Запускает автоповтор действия: пауза 450 мс, затем шаги с его интервалом."""
        parsed = self._parsed.get(action_id)
        if parsed is None:
            return
        self._repeat_action = action_id
        self._repeat_keys = parsed[2]
        self._repeat_mods = parsed[0]
        self._repeat_timer.stop()
        self._repeat_timer.setInterval(self._repeat_interval_for(action_id))
        self._delay_timer.start(SEEK_REPEAT_DELAY_MS)

    def _cancel_repeat(self) -> None:
        """Останавливает таймеры автоповтора, не трогая удерживаемые клавиши."""
        self._delay_timer.stop()
        self._repeat_timer.stop()
        self._repeat_action = None
        self._repeat_keys = frozenset()
        self._repeat_mods = frozenset()

    def _repeat_satisfied(self) -> bool:
        """True, если клавиши и модификаторы активного повтора всё ещё удерживаются."""
        if self._repeat_action is None:
            return False
        if self._repeat_mods != self._current_mods:
            return False
        return self._repeat_keys.issubset(set(self._pressed_vks))

    def _on_repeat_delay(self) -> None:
        """Пауза перед автоповтором истекла: первый повторный шаг и запуск интервала."""
        if not self._repeat_satisfied() or self._repeat_action is None:
            self._cancel_repeat()
            return
        self._repeat_timer.setInterval(
            self._repeat_interval_for(self._repeat_action)
        )
        self._emit_action(self._repeat_action)
        self._repeat_timer.start()

    def _on_repeat_tick(self) -> None:
        """Очередной шаг автоповтора; без удерживаемых клавиш повтор останавливается."""
        if not self._repeat_satisfied() or self._repeat_action is None:
            self._cancel_repeat()
            return
        self._emit_action(self._repeat_action)

    def _emit_action(self, action_id: str) -> None:
        """Превращает действие реестра в соответствующий сигнал-намерение."""
        if action_id == "playback_toggle":
            self.playbackToggleRequested.emit()
        elif action_id == "fullscreen_toggle":
            self.fullscreenToggleRequested.emit()
        elif action_id == "volume_up":
            self.volumeStepRequested.emit(VOLUME_STEP_KEY)
        elif action_id == "volume_down":
            self.volumeStepRequested.emit(-VOLUME_STEP_KEY)
        elif action_id == "seek_backward":
            self.seekStepRequested.emit(-SEEK_STEP_MS)
        elif action_id == "seek_forward":
            self.seekStepRequested.emit(SEEK_STEP_MS)
        elif action_id == "seek_start":
            self.seekStartRequested.emit()
        elif action_id == "switch_queue":
            self.sectionSwitchRequested.emit("queue")
        elif action_id == "switch_all_tracks":
            self.sectionSwitchRequested.emit("all")
        elif action_id in (
            "area_active_track",
            "area_controls",
            "area_track_list",
        ):
            return
        else:
            self.actionTriggered.emit(action_id)

    # --- Определение клавиш ---

    @staticmethod
    def _event_vk(event: QEvent) -> int | None:
        """Windows VK события: nativeVirtualKey, иначе запасное сопоставление Qt.Key."""
        native = event.nativeVirtualKey()
        if native:
            return int(native)
        key = event.key()
        value = int(key.value) if hasattr(key, "value") else int(key)
        return _QT_KEY_TO_VK.get(value)

    @staticmethod
    def _event_modifiers(event: QEvent) -> tuple[frozenset[str], bool]:
        """Ctrl/Alt/Shift без Keypad/CapsLock-флагов и отдельный признак Meta/Win."""
        modifiers = event.modifiers()
        names: set[str] = set()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            names.add("Ctrl")
        if modifiers & Qt.KeyboardModifier.AltModifier:
            names.add("Alt")
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            names.add("Shift")
        meta = bool(modifiers & Qt.KeyboardModifier.MetaModifier)
        return frozenset(names), meta

    @staticmethod
    def _digit_for_event(event: QEvent) -> int | None:
        """Цифра 0–9 верхнего ряда или NumPad (с NumLock) без Ctrl/Alt/Meta/Shift.

        KeypadModifier допустим: NumPad при включённом NumLock присылает те же
        Key_0..Key_9, что и верхний ряд. Shift+цифра (символ) и горячие сочетания
        не перехватываются.
        """
        digit_keys = (
            (Qt.Key.Key_0, 0),
            (Qt.Key.Key_1, 1),
            (Qt.Key.Key_2, 2),
            (Qt.Key.Key_3, 3),
            (Qt.Key.Key_4, 4),
            (Qt.Key.Key_5, 5),
            (Qt.Key.Key_6, 6),
            (Qt.Key.Key_7, 7),
            (Qt.Key.Key_8, 8),
            (Qt.Key.Key_9, 9),
        )
        key = event.key()
        digit = next((d for k, d in digit_keys if key == k), None)
        if digit is None:
            return None
        disallowed = (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
            | Qt.KeyboardModifier.ShiftModifier
        )
        if event.modifiers() & disallowed:
            return None
        return digit

    # --- Гарды ---

    @staticmethod
    def _is_blocked() -> bool:
        """True, если открыт popup (любой Qt.Popup) или модальное окно."""
        app = QApplication.instance()
        if app is None:
            return True
        if app.activePopupWidget() is not None:
            return True
        if app.activeModalWidget() is not None:
            return True
        return False

    @staticmethod
    def _is_text_input(widget: QWidget | None) -> bool:
        """Идёт вверх по родителям: ввод текста/чисел не перехватываем."""
        while widget is not None:
            if isinstance(
                widget, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
            ):
                return True
            widget = widget.parentWidget()
        return False

    @staticmethod
    def _is_settings_window_active(
        watched: QWidget | None, focus: QWidget | None
    ) -> bool:
        """True, если активно окно настроек (или фокус/событие внутри него)."""
        app = QApplication.instance()
        candidates: list[QWidget | None] = [watched, focus]
        if app is not None:
            candidates.insert(0, app.activeWindow())
        for candidate in candidates:
            widget = candidate
            while isinstance(widget, QWidget):
                if widget.objectName() == "settingsWindow":
                    return True
                widget = widget.parentWidget()
        return False

    # --- Колесо ---

    def _handle_wheel(self, watched: QWidget, event: QEvent) -> bool:
        """Колесо над поверхностями плеера меняет громкость; над остальными — не трогаем."""
        if not self._is_wheel_allowed(watched):
            return False

        dy = event.angleDelta().y()
        if dy == 0:
            # тачпады отдают pixelDelta: считаем один пиксель за один «щелчок»
            pixel_dy = event.pixelDelta().y()
            if pixel_dy > 0:
                dy = WHEEL_UNITS_PER_STEP
            elif pixel_dy < 0:
                dy = -WHEEL_UNITS_PER_STEP
            else:
                dy = 0

        self._wheel_accum += dy
        steps = int(self._wheel_accum / WHEEL_UNITS_PER_STEP)  # усечение к нулю
        if steps:
            self._wheel_accum -= steps * WHEEL_UNITS_PER_STEP
            self.volumeStepRequested.emit(steps * VOLUME_STEP_WHEEL)
        # потребляем ВСЕГДА на поверхности плеера: колесо там больше никому не нужно
        return True

    def _is_wheel_allowed(self, watched: QWidget) -> bool:
        """True, если получатель события — сама поверхность плеера или её ребёнок."""
        for surface in self._wheel_surfaces:
            if watched is surface or surface.isAncestorOf(watched):
                return True
        return False
