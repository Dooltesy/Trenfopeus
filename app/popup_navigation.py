"""Переиспользуемый движок клавиатурной навигации по попапам (шаг 135).

Модуль не зависит от конкретных окон: владелец передаёт host-виджет, а движок
ставит app-level eventFilter, пока host показан/привязан, и ведёт пространственный
выбор интерактивных виджетов стрелками, Enter/Esc и вкладками попапа.

Клавиши навигации читаются из `hotkeys.txt` (`CATEGORY_POPUPS`): 8 действий,
для цифровых вкладок разрешены цифры (`allow_digits=True`). Esc/Enter зашиты.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Mapping, Sequence

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLineEdit,
    QListWidget,
    QStyle,
    QStyleOptionFocusRect,
    QWidget,
)

from app import hotkeys_config as hc

POPUP_ACTION_IDS: tuple[str, ...] = (
    "popup_up",
    "popup_down",
    "popup_left",
    "popup_right",
    "popup_tab_info",
    "popup_tab_visual",
    "popup_tab_parameters",
    "popup_tab_hotkeys",
)

NAV_DIRECTION_BY_ACTION: dict[str, str] = {
    "popup_up": "up",
    "popup_down": "down",
    "popup_left": "left",
    "popup_right": "right",
}

POPUP_TAB_IDS: tuple[str, ...] = (
    "popup_tab_info",
    "popup_tab_visual",
    "popup_tab_parameters",
    "popup_tab_hotkeys",
)

# Коэффициент штрафа за боковое смещение при пространственном выборе.
_SPATIAL_SECONDARY_WEIGHT = 3.0

# Зарегистрированные (attach) навигаторы; WeakSet сам забывает удалённые QObject.
_REGISTERED_NAVIGATORS: weakref.WeakSet["PopupNavigator"] = weakref.WeakSet()


# --- Сопоставление клавиш события ---


def _build_qt_key_tokens() -> dict[int, str]:
    mapping: dict[int, str] = {}
    special_names: dict[str, tuple[str, ...]] = {
        "Esc": ("Key_Escape",),
        "Enter": ("Key_Return", "Key_Enter"),
        "Space": ("Key_Space",),
        ";": ("Key_Semicolon",),
        "/": ("Key_Slash",),
        ".": ("Key_Period",),
        ":": ("Key_Colon", "Key_Semicolon"),
        "?": ("Key_Question", "Key_Slash"),
        ">": ("Key_Greater", "Key_Period"),
    }
    for token in hc.KEY_TOKENS + hc.DIGIT_TOKENS + ("Esc", "Enter"):
        names = special_names.get(token, (f"Key_{token}",))
        for name in names:
            qt_key = getattr(Qt.Key, name, None)
            if qt_key is not None:
                mapping[int(qt_key.value)] = token
    return mapping


_QT_KEY_TO_TOKEN: dict[int, str] = _build_qt_key_tokens()


def _event_token(event: QEvent) -> str | None:
    """Канонический токен клавиши события (VK, затем fallback по Qt.Key)."""
    native = event.nativeVirtualKey()
    if native:
        token = hc.vk_to_token(int(native))
        if token is not None:
            return token
    key = event.key()
    value = int(key.value) if hasattr(key, "value") else int(key)
    return _QT_KEY_TO_TOKEN.get(value)


def _event_modifiers(event: QEvent) -> tuple[frozenset[str], bool]:
    """Ctrl/Alt/Shift без Keypad/CapsLock и отдельный признак Meta/Win."""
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


def _parse_popup_bindings(
    hotkeys_path: object | None = None,
) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    """Читает 8 popup-привязок из hotkeys.txt и разбирает их (allow_digits=True)."""
    try:
        bindings = hc.load_hotkeys(hotkeys_path)
    except Exception:
        bindings = dict(hc.DEFAULT_HOTKEYS)
    parsed: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
    for action_id in POPUP_ACTION_IDS:
        combo = bindings.get(action_id)
        if not isinstance(combo, str):
            continue
        result = hc.parse_combo(combo, allow_digits=True)
        if result is not None:
            parsed[action_id] = result
    return parsed


def _match_action_in(
    parsed: Mapping[str, tuple[frozenset[str], frozenset[str]]],
    event: QEvent,
) -> str | None:
    """Id popup-действия для события с точным набором Ctrl/Alt/Shift."""
    token = _event_token(event)
    if token is None:
        return None
    mods, meta = _event_modifiers(event)
    if meta:
        return None
    for action_id in POPUP_ACTION_IDS:
        entry = parsed.get(action_id)
        if entry is None:
            continue
        action_mods, action_keys = entry
        if token not in action_keys:
            continue
        if any(hc.token_requires_shift(key) for key in action_keys):
            if "Shift" not in mods:
                continue
            effective_mods = mods - {"Shift"}
        else:
            effective_mods = mods
        if action_mods == effective_mods:
            return action_id
    return None


def is_popup_navigation_event(
    event: QEvent, hotkeys_path: object | None = None
) -> bool:
    """True для KeyPress/KeyRelease клавиш навигации попапа или Esc/Enter.

    Сопоставляется с текущими 8 привязками `popups` (по точному набору
    модификаторов, Meta/Win не перехватывается); Esc/Enter зашиты всегда.
    """
    if event is None:
        return False
    if event.type() not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        return False
    token = _event_token(event)
    if token in ("Esc", "Enter"):
        return True
    if token is None:
        return False
    parsed = _parse_popup_bindings(hotkeys_path)
    return _match_action_in(parsed, event) is not None


# --- Регистрация активных хостов ---


def managed_popup_active() -> bool:
    """True, если хотя бы один привязанный видимый host сейчас активен (верхний)."""
    app = QApplication.instance()
    if app is None:
        return False
    active_popup = app.activePopupWidget()
    active_window = app.activeWindow()
    for navigator in list(_REGISTERED_NAVIGATORS):
        if navigator.is_suspended():
            continue
        host = navigator._host
        try:
            if host is None or not host.isVisible():
                continue
        except RuntimeError:
            continue
        if active_popup is not None:
            if active_popup is host:
                return True
            continue
        if active_window is host:
            return True
    return False


# --- Оверлей нативной рамки фокуса ---

# События, при которых нужно пересчитать/перепоказать оверлей рамки фокуса.
_OVERLAY_EVENT_TYPES = frozenset(
    {
        QEvent.Type.Resize,
        QEvent.Type.Move,
        QEvent.Type.Show,
        QEvent.Type.Hide,
        QEvent.Type.LayoutRequest,
        QEvent.Type.Scroll,
        QEvent.Type.ParentChange,
        QEvent.Type.WindowActivate,
        QEvent.Type.WindowDeactivate,
    }
)


class _PopupFocusOverlay(QWidget):
    """Прозрачный дочерний виджет host с нативной Windows-рамкой фокуса.

    Не входит в layout, не принимает мышь/фокус и не является нативным
    окном; рисует PE_FrameFocusRect тем же стилем/палитрой, что и список
    треков (State_HasFocus | State_KeyboardFocusChange).
    """

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self.setObjectName("popupNavFocusOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self.hide()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        try:
            rect = self.rect()
            if rect.isEmpty():
                return
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            # Чёткие 1px-линии без сглаживания (иначе рамка «мылится»).
            painter.setRenderHint(
                QPainter.RenderHint.Antialiasing, False
            )
            palette = self.palette()
            background = palette.color(QPalette.ColorRole.Window)
            # Яркость фона/палитры: на тёмном — белая подложка, на светлом —
            # чёрная, чтобы стандартная пунктирная рамка читалась на любом фоне.
            luminance = (
                0.299 * background.red()
                + 0.587 * background.green()
                + 0.114 * background.blue()
            )
            contrast = (
                QColor(255, 255, 255) if luminance < 128 else QColor(0, 0, 0)
            )
            # 1px контрастная подложка только по линии рамки (без заливки фона).
            halo_pen = QPen(contrast, 1)
            halo_pen.setStyle(Qt.PenStyle.SolidLine)
            halo_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.save()
            painter.setPen(halo_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            painter.restore()

            style = self.style()
            if style is None:
                return
            # Нативная Windows-рамка фокуса в 2px: два смежных прямоугольника.
            for frame_rect in (
                rect.adjusted(0, 0, -1, -1),
                rect.adjusted(1, 1, -2, -2),
            ):
                if frame_rect.width() <= 0 or frame_rect.height() <= 0:
                    continue
                option = QStyleOptionFocusRect()
                option.initFrom(self)
                option.rect = frame_rect
                option.state |= (
                    QStyle.StateFlag.State_HasFocus
                    | QStyle.StateFlag.State_KeyboardFocusChange
                )
                option.backgroundColor = background
                style.drawPrimitive(
                    QStyle.PrimitiveElement.PE_FrameFocusRect,
                    option,
                    painter,
                    self,
                )
        finally:
            painter.end()


# --- Навигатор ---


class PopupNavigator(QObject):
    """App-level навигатор по интерактивным виджетам одного попапа/окна."""

    def __init__(
        self,
        host: QWidget,
        *,
        on_cancel: Callable[[], None] | None = None,
        candidate_provider: Callable[[], list[QWidget]] | None = None,
        tab_actions: Mapping[str, Callable[[], None]]
        | Sequence[Callable[[], None]]
        | None = None,
        hotkeys_path: object | None = None,
        allow_mouse_transparent: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent if parent is not None else host)
        self._host = host
        self._on_cancel = on_cancel
        self._candidate_provider = candidate_provider
        self._tab_actions = tab_actions
        self._hotkeys_path = hotkeys_path
        # Явные кандидаты-кнопки могут быть прозрачны для мыши (TagButton в
        # строках списка тегов), но клавиатурой всё равно активируются.
        self._allow_mouse_transparent = bool(allow_mouse_transparent)
        self._parsed: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
        self._attached: bool = False
        self._filter_installed: bool = False
        self._suspended: bool = False
        self._selected: QWidget | None = None
        self._combo_popup: QComboBox | None = None
        self._combo_popup_index: int = -1
        self._consumed_tokens: set[tuple[int, frozenset[str]]] = set()
        self._overlay = _PopupFocusOverlay(host)
        self._tracked: set[QObject] = set()
        self._scroll_connections: list[tuple[QObject, object]] = []
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_overlay)
        self.reload_bindings()

    # --- Привязка / фильтр ---

    def attach(self) -> None:
        """Регистрирует host и ставит app-level eventFilter (идемпотентно)."""
        if self._attached:
            return
        self._attached = True
        _REGISTERED_NAVIGATORS.add(self)
        app = QApplication.instance()
        if app is not None and not self._filter_installed:
            app.installEventFilter(self)
            self._filter_installed = True

    def detach(self) -> None:
        """Снимает app-level фильтр и регистрацию (идемпотентно)."""
        self._exit_combo_popup_mode(hide=True)
        self._attached = False
        _REGISTERED_NAVIGATORS.discard(self)
        if self._filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._filter_installed = False
        self.clear_selection()
        try:
            self._refresh_timer.stop()
        except RuntimeError:
            pass
        self._consumed_tokens.clear()

    def reload_bindings(self) -> None:
        """Перечитывает hotkeys.txt и пересобирает разбор 8 popup-привязок."""
        self._parsed = _parse_popup_bindings(self._hotkeys_path)

    def set_suspended(self, suspended: bool) -> None:
        """Временно отключает перехват клавиш (например, на время захвата hotkey)."""
        self._suspended = bool(suspended)
        if self._suspended:
            self._exit_combo_popup_mode(hide=False)
        self._refresh_overlay()

    def is_suspended(self) -> bool:
        """True, если навигатор временно не перехватывает клавиши."""
        return self._suspended

    def is_active(self) -> bool:
        """True, если навигатор привязан, host видим и активен (верхний попап)."""
        if not self._attached or self._suspended:
            return False
        try:
            if not self._host.isVisible():
                return False
        except RuntimeError:
            return False
        # Combo-попап — отдельное Qt.Popup окно (не host): пока он открыт,
        # навигатор остаётся активным и обслуживает список сам.
        if self._combo_popup is not None:
            if self._combo_popup_still_open():
                return True
            self._exit_combo_popup_mode(hide=False)
        app = QApplication.instance()
        if app is None:
            return False
        active_popup = app.activePopupWidget()
        if active_popup is not None:
            return active_popup is self._host
        active_modal = app.activeModalWidget()
        if active_modal is not None and active_modal is not self._host:
            return False
        if app.activeWindow() is self._host:
            return True
        focus = app.focusWidget()
        if focus is not None:
            try:
                if focus is self._host or self._host.isAncestorOf(focus):
                    return True
            except RuntimeError:
                return False
        return False

    # --- Публичный API выбора ---

    def selected_widget(self) -> QWidget | None:
        """Текущий выбранный виджет или None (устаревший выбор сбрасывается)."""
        return self._validated_selection()

    def clear_selection(self) -> None:
        """Снимает визуальный выбор."""
        if self._combo_popup is not None:
            self._exit_combo_popup_mode(hide=False)
        old = self._selected
        self._selected = None
        self._install_visual_tracking(None)
        self._refresh_overlay()
        if old is not None:
            self._apply_selected_property(old, False)

    def select_widget(self, widget: QWidget | None) -> bool:
        """Явно выбирает кандидата (например, поле ввода при показе формы)."""
        if widget is None:
            self.clear_selection()
            return False
        if widget not in self._collect_candidates():
            self.clear_selection()
            return False
        self._select(widget)
        return True

    def navigate(self, direction: str) -> QWidget | None:
        """Пространственный шаг в направлении up/down/left/right."""
        if direction not in ("up", "down", "left", "right"):
            return self.selected_widget()
        candidates = self._collect_candidates()
        current = self._validated_selection()
        if current is not None and current not in candidates:
            self.clear_selection()
            current = None
        if not candidates:
            self.clear_selection()
            return None
        if current is None:
            first = min(candidates, key=lambda w: self._reading_key(w))
            self._select(first)
            return first
        target = self._spatial_target(current, candidates, direction)
        if target is None:
            return current
        self._select(target)
        return target

    def activate_current(self) -> bool:
        """Enter: click()/toggle для кнопки, native returnPressed для QLineEdit."""
        current = self._validated_selection()
        if isinstance(current, QAbstractButton):
            current.click()
            return True
        if isinstance(current, QComboBox):
            self._open_combo_popup(current)
            return True
        if isinstance(current, QLineEdit):
            return False
        if current is not None:
            activate = getattr(current, "popup_activate", None)
            if callable(activate):
                try:
                    activate()
                except RuntimeError:
                    pass
                return True
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        event_type = event.type()
        if event_type in _OVERLAY_EVENT_TYPES:
            try:
                self._handle_overlay_event(watched, event_type)
            except RuntimeError:
                pass
        if not self._attached or self._suspended:
            return False
        # Combo-режим проверяется ДО обычной активности: активный попап —
        # это popup-контейнер QComboBox, а не host.
        if self._combo_popup is not None:
            try:
                if self._handle_combo_popup_event(watched, event):
                    return True
            except RuntimeError:
                self._exit_combo_popup_mode(hide=False)
        if event_type not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if not self.is_active():
            return False
        try:
            return self._handle_key(event)
        except RuntimeError:
            return False

    # --- Оверлей рамки фокуса ---

    def _handle_overlay_event(self, watched: QObject, event_type: QEvent.Type) -> None:
        if event_type in (
            QEvent.Type.WindowActivate,
            QEvent.Type.WindowDeactivate,
        ):
            self._schedule_overlay_refresh()
            return
        if watched in self._tracked:
            self._refresh_overlay()
            if event_type in (QEvent.Type.Show, QEvent.Type.Hide):
                self._schedule_overlay_refresh()
            return
        if event_type in (QEvent.Type.Show, QEvent.Type.Hide):
            if isinstance(watched, QWidget) and watched.isWindow():
                # Показ/скрытие вложенного попапа меняет активный верхний host.
                self._schedule_overlay_refresh()

    def _schedule_overlay_refresh(self) -> None:
        try:
            if not self._refresh_timer.isActive():
                self._refresh_timer.start(0)
        except RuntimeError:
            pass

    def _install_visual_tracking(self, widget: QWidget | None) -> None:
        """Подменяет список отслеживаемых объектов и подписки на скроллбары."""
        for scrollbar, slot in self._scroll_connections:
            for signal_name in ("valueChanged", "rangeChanged"):
                try:
                    getattr(scrollbar, signal_name).disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._scroll_connections.clear()
        self._tracked.clear()
        if widget is None:
            return
        try:
            host = self._host
            self._tracked.add(host)
            slot = self._refresh_overlay
            node = widget
            while node is not None:
                self._tracked.add(node)
                if isinstance(node, QAbstractScrollArea):
                    viewport = node.viewport()
                    if viewport is not None:
                        self._tracked.add(viewport)
                    for bar in (
                        node.verticalScrollBar(),
                        node.horizontalScrollBar(),
                    ):
                        if bar is None:
                            continue
                        self._tracked.add(bar)
                        bar.valueChanged.connect(slot)
                        bar.rangeChanged.connect(slot)
                        self._scroll_connections.append((bar, slot))
                if node is host:
                    break
                node = node.parentWidget()
        except RuntimeError:
            pass

    def _overlay_rect(self, widget: QWidget) -> QRect | None:
        """Прямоугольник выбранного виджета в координатах host (с обрезкой)."""
        try:
            host = self._host
            origin = widget.mapTo(host, QPoint(0, 0))
            rect = QRect(origin, widget.size()).intersected(host.rect())
            if rect.isEmpty():
                return None
            node = widget.parentWidget()
            while node is not None and node is not host:
                if isinstance(node, QAbstractScrollArea):
                    viewport = node.viewport()
                    if viewport is not None:
                        vp_origin = viewport.mapTo(host, QPoint(0, 0))
                        vp_rect = QRect(vp_origin, viewport.size())
                        rect = rect.intersected(vp_rect)
                        if rect.isEmpty():
                            return None
                node = node.parentWidget()
            if isinstance(host, QAbstractScrollArea):
                viewport = host.viewport()
                if viewport is not None:
                    vp_origin = viewport.mapTo(host, QPoint(0, 0))
                    vp_rect = QRect(vp_origin, viewport.size())
                    rect = rect.intersected(vp_rect)
            if rect.isEmpty():
                return None
            return rect
        except RuntimeError:
            return None

    def _refresh_overlay(self, *_args) -> None:
        overlay = getattr(self, "_overlay", None)
        if overlay is None:
            return
        try:
            widget = self._selected
            if not self._attached or self._suspended or widget is None:
                overlay.hide()
                return
            host = self._host
            if not host.isVisible() or not widget.isVisible():
                overlay.hide()
                return
            if not widget.isEnabled() or not host.isAncestorOf(widget):
                overlay.hide()
                return
            if not self.is_active():
                overlay.hide()
                return
            rect = self._overlay_rect(widget)
            if rect is None or rect.isEmpty():
                overlay.hide()
                return
            if overlay.geometry() != rect:
                overlay.setGeometry(rect)
            overlay.raise_()
            if not overlay.isVisible():
                overlay.show()
            overlay.update()
        except RuntimeError:
            try:
                overlay.hide()
            except RuntimeError:
                pass

    # --- Combo-попап (управляемый список QComboBox) ---

    def combo_popup_active(self) -> bool:
        """True, пока открыт управляемый список QComboBox."""
        return self._combo_popup is not None

    def _combo_popup_view(self) -> QAbstractItemView | None:
        combo = self._combo_popup
        if combo is None:
            return None
        try:
            view = combo.view()
        except RuntimeError:
            return None
        return view if isinstance(view, QAbstractItemView) else None

    def _combo_popup_still_open(self) -> bool:
        combo = self._combo_popup
        if combo is None:
            return False
        try:
            if not combo.isVisible():
                return False
            view = combo.view()
            if view is None or not view.isVisible():
                return False
            window = view.window()
            if window is not None and window is not combo and not window.isVisible():
                return False
        except RuntimeError:
            return False
        return True

    def _open_combo_popup(self, combo: QComboBox) -> bool:
        """Enter на QComboBox: открыть список и запомнить выделенный пункт."""
        if not isinstance(combo, QComboBox):
            return False
        try:
            if combo.count() <= 0:
                return True
            # showPopup эмитит popupOpening (LanguageComboBox/IconPackComboBox),
            # который может перестроить модель до фактического показа.
            combo.showPopup()
            view = combo.view()
            if not isinstance(view, QAbstractItemView):
                try:
                    combo.hidePopup()
                except RuntimeError:
                    pass
                return True
            index = combo.currentIndex()
            if index < 0 or index >= combo.count():
                index = 0
            self._combo_popup = combo
            self._combo_popup_index = index
            self._highlight_combo_item(index)
            self._refresh_overlay()
        except RuntimeError:
            self._exit_combo_popup_mode(hide=False)
        return True

    def _highlight_combo_item(self, index: int) -> None:
        combo = self._combo_popup
        if combo is None:
            return
        try:
            view = combo.view()
            model = combo.model()
            if (
                not isinstance(view, QAbstractItemView)
                or model is None
                or index < 0
                or index >= combo.count()
            ):
                return
            model_index = model.index(index, combo.modelColumn())
            if not model_index.isValid():
                return
            view.setCurrentIndex(model_index)
            view.scrollTo(
                model_index, QAbstractItemView.ScrollHint.EnsureVisible
            )
        except RuntimeError:
            self._exit_combo_popup_mode(hide=False)

    def _move_combo_popup(self, direction: str) -> None:
        combo = self._combo_popup
        if combo is None:
            return
        try:
            count = combo.count()
            if count <= 0:
                return
            index = self._combo_popup_index
            if index < 0 or index >= count:
                index = combo.currentIndex()
            if index < 0 or index >= count:
                index = 0
            if direction == "up":
                index = max(0, index - 1)
            elif direction == "down":
                index = min(count - 1, index + 1)
            self._combo_popup_index = index
            self._highlight_combo_item(index)
        except RuntimeError:
            self._exit_combo_popup_mode(hide=False)

    def _confirm_combo_popup(self) -> None:
        combo = self._combo_popup
        index = self._combo_popup_index
        self._exit_combo_popup_mode(hide=True)
        if combo is None:
            return
        try:
            if 0 <= index < combo.count():
                if combo.currentIndex() != index:
                    combo.setCurrentIndex(index)
                # setCurrentIndex сам activated не эмитит — досылаем вручную,
                # чтобы сработали _on_language_selected/_on_icon_selected.
                combo.activated.emit(index)
        except RuntimeError:
            pass
        self._schedule_overlay_refresh()

    def _exit_combo_popup_mode(self, *, hide: bool) -> None:
        """Выход из combo-режима: выбор/оверлей остаётся на combo."""
        combo = self._combo_popup
        self._combo_popup = None
        self._combo_popup_index = -1
        if hide and combo is not None:
            try:
                combo.hidePopup()
            except RuntimeError:
                pass
        try:
            self._schedule_overlay_refresh()
        except RuntimeError:
            pass

    def _handle_combo_popup_event(self, watched: QObject, event: QEvent) -> bool:
        event_type = event.type()
        if event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            if not self._combo_popup_still_open():
                self._exit_combo_popup_mode(hide=False)
                return False
            return self._handle_combo_popup_key(event)
        if event_type in (QEvent.Type.Hide, QEvent.Type.Close):
            combo = self._combo_popup
            view = None
            window = None
            try:
                if combo is not None:
                    view = combo.view()
                    window = view.window() if view is not None else None
            except RuntimeError:
                pass
            if watched is view or (window is not None and watched is window):
                self._exit_combo_popup_mode(hide=False)
            return False
        if event_type in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
        ):
            combo = self._combo_popup
            targets: tuple[QObject, ...] = ()
            try:
                if combo is not None:
                    view = combo.view()
                    if view is not None:
                        window = view.window()
                        viewport = view.viewport()
                        targets = tuple(
                            t for t in (view, window, viewport) if t is not None
                        )
            except RuntimeError:
                pass
            if watched in targets:
                # Клик по списку/вне его: Qt закроет popup сам, режим снимаем,
                # событие не потребляем.
                self._exit_combo_popup_mode(hide=False)
            return False
        return False

    def _handle_combo_popup_key(self, event: QEvent) -> bool:
        is_press = event.type() == QEvent.Type.KeyPress
        auto = bool(event.isAutoRepeat())
        token = _event_token(event)
        key = event.key()
        # Esc: закрыть только список, выбор остаётся на combo.
        if token == "Esc" or key == Qt.Key.Key_Escape:
            if is_press and not auto:
                self._exit_combo_popup_mode(hide=True)
            return True
        # Enter: подтвердить выделенный пункт.
        if token == "Enter" or key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if is_press and not auto:
                self._confirm_combo_popup()
            return True
        action_id = _match_action_in(self._parsed, event)
        if action_id is None:
            return False
        direction = NAV_DIRECTION_BY_ACTION.get(action_id)
        if direction in ("up", "down"):
            if is_press:
                self._move_combo_popup(direction)
            return True
        # left/right и вкладки попапа: пока список открыт, окно не трогаем.
        return True

    # --- Обработка клавиш ---

    def _handle_key(self, event: QEvent) -> bool:
        event_type = event.type()
        is_press = event_type == QEvent.Type.KeyPress
        auto = bool(event.isAutoRepeat())
        token = _event_token(event)

        # Esc: закрыть/отменить (зашито, не редактируется).
        if token == "Esc" or event.key() == Qt.Key.Key_Escape:
            if not is_press:
                return True
            if auto:
                return True
            self._cancel_host()
            return True

        # Enter: активировать выбранную кнопку, QLineEdit пропустить нативно.
        if token == "Enter" or event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            if not is_press:
                return False
            if auto:
                return True
            focus = QApplication.focusWidget()
            if (
                isinstance(focus, QLineEdit)
                and self._is_interactive(focus)
                and self._widget_usable(focus)
            ):
                return False
            current = self._validated_selection()
            if isinstance(current, QAbstractButton):
                current.click()
                return True
            if isinstance(current, QComboBox):
                self._open_combo_popup(current)
                return True
            if isinstance(current, QLineEdit):
                return False
            if current is not None:
                activate = getattr(current, "popup_activate", None)
                if callable(activate):
                    try:
                        activate()
                    except RuntimeError:
                        pass
                    return True
            return True

        action_id = _match_action_in(self._parsed, event)
        if action_id is None:
            if not is_press:
                return False
            return False

        if action_id in POPUP_TAB_IDS:
            if self._tab_actions is None:
                return False
            if not is_press:
                return True
            if auto:
                return True
            self._invoke_tab_action(action_id)
            return True

        direction = NAV_DIRECTION_BY_ACTION.get(action_id)
        if direction is None:
            return False
        if not is_press:
            return True

        current = self._validated_selection()
        edit = current if isinstance(current, QLineEdit) else None
        if edit is None:
            focus = QApplication.focusWidget()
            if (
                isinstance(focus, QLineEdit)
                and self._is_interactive(focus)
                and self._widget_usable(focus)
            ):
                edit = focus
        if edit is not None:
            return self._handle_line_edit_key(edit, direction)
        self.navigate(direction)
        return True

    def _handle_line_edit_key(self, edit: QLineEdit, direction: str) -> bool:
        """Правила QLineEdit: каретка/выделение/выход на краях поля."""
        if direction in ("left", "right"):
            if edit.hasSelectedText():
                return False
            text = edit.text()
            position = edit.cursorPosition()
            if direction == "left":
                if position > 0:
                    return False
                return self._leave_line_edit(edit, "left")
            if position < len(text):
                return False
            return self._leave_line_edit(edit, "right")
        return self._leave_line_edit(edit, direction)

    def _leave_line_edit(self, edit: QLineEdit, direction: str) -> bool:
        """Выход из QLineEdit к пространственному кандидату или consume no-op."""
        candidates = self._collect_candidates()
        target: QWidget | None = None
        if direction in ("left", "right"):
            # Шаг 140: вбок из поля — сначала кандидаты той же строки
            # (пересекаются по вертикали с полем), а не соседний столбец
            # чуть выше/ниже (свотчи слева от поля имени шаблона).
            try:
                edit_rect = QRect(
                    edit.mapToGlobal(QPoint(0, 0)), edit.size()
                )
                same_row = []
                for candidate in candidates:
                    if candidate is edit:
                        continue
                    try:
                        rect = QRect(
                            candidate.mapToGlobal(QPoint(0, 0)),
                            candidate.size(),
                        )
                    except RuntimeError:
                        continue
                    if (
                        rect.top() <= edit_rect.bottom()
                        and rect.bottom() >= edit_rect.top()
                    ):
                        same_row.append(candidate)
                if same_row:
                    target = self._spatial_target(edit, same_row, direction)
            except RuntimeError:
                target = None
        if target is None:
            target = self._spatial_target(edit, candidates, direction)
        if target is None:
            return True
        self._select(target)
        return True

    def _cancel_host(self) -> None:
        if self._on_cancel is not None:
            try:
                self._on_cancel()
            except RuntimeError:
                pass
            return
        try:
            self._host.close()
        except RuntimeError:
            pass

    def _invoke_tab_action(self, action_id: str) -> None:
        callback = None
        actions = self._tab_actions
        if isinstance(actions, Mapping):
            callback = actions.get(action_id)
            if callback is None:
                try:
                    callback = actions.get(POPUP_TAB_IDS.index(action_id))
                except (ValueError, TypeError):
                    callback = None
        elif isinstance(actions, Sequence) and not isinstance(actions, (str, bytes)):
            index = POPUP_TAB_IDS.index(action_id)
            if 0 <= index < len(actions):
                callback = actions[index]
        if callable(callback):
            callback()

    # --- Кандидаты и геометрия ---

    @staticmethod
    def _is_interactive(widget: QWidget) -> bool:
        try:
            flag = widget.property("popupNavigable")
            if flag is True or flag == "true":
                return True
            if callable(getattr(widget, "popup_activate", None)):
                return True
        except RuntimeError:
            return False
        if isinstance(widget, (QAbstractButton, QComboBox, QLineEdit, QAbstractSpinBox)):
            if isinstance(widget, QLineEdit):
                parent = widget.parentWidget()
                while parent is not None:
                    if isinstance(parent, (QAbstractSpinBox, QComboBox)):
                        return False
                    parent = parent.parentWidget()
            return True
        return False

    def _widget_usable(self, widget: QWidget) -> bool:
        if widget is None:
            return False
        try:
            if widget is self._host:
                return False
            if not widget.isVisible() or not widget.isEnabled():
                return False
            if (
                not self._allow_mouse_transparent
                and widget.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            ):
                return False
            if widget.width() <= 0 or widget.height() <= 0:
                return False
            if widget is not self._host and not self._host.isAncestorOf(widget):
                return False
        except RuntimeError:
            return False
        return True

    def _collect_candidates(self) -> list[QWidget]:
        if self._candidate_provider is not None:
            try:
                raw = self._candidate_provider() or []
            except Exception:
                raw = []
            result: list[QWidget] = []
            for widget in raw:
                if isinstance(widget, QWidget) and self._widget_usable(widget):
                    result.append(widget)
            return result
        result = []
        try:
            children = self._host.findChildren(QWidget)
        except RuntimeError:
            return []
        for widget in children:
            if self._is_interactive(widget) and self._widget_usable(widget):
                result.append(widget)
        return result

    def _center_global(self, widget: QWidget) -> tuple[int, int]:
        center = widget.rect().center()
        point = widget.mapToGlobal(center)
        return point.x(), point.y()

    def _reading_key(self, widget: QWidget) -> tuple[int, int]:
        cx, cy = self._center_global(widget)
        return cy, cx

    def _spatial_target(
        self, current: QWidget, candidates: list[QWidget], direction: str
    ) -> QWidget | None:
        cur_cx, cur_cy = self._center_global(current)
        best: tuple[float, int, int, int, int] | None = None
        best_widget: QWidget | None = None
        for widget in candidates:
            if widget is current:
                continue
            cx, cy = self._center_global(widget)
            if direction == "up":
                if cy >= cur_cy:
                    continue
                primary = cur_cy - cy
                secondary = abs(cx - cur_cx)
            elif direction == "down":
                if cy <= cur_cy:
                    continue
                primary = cy - cur_cy
                secondary = abs(cx - cur_cx)
            elif direction == "left":
                if cx >= cur_cx:
                    continue
                primary = cur_cx - cx
                secondary = abs(cy - cur_cy)
            else:  # right
                if cx <= cur_cx:
                    continue
                primary = cx - cur_cx
                secondary = abs(cy - cur_cy)
            score = primary + _SPATIAL_SECONDARY_WEIGHT * secondary
            key = (score, primary, secondary, cy, cx)
            if best is None or key < best:
                best = key
                best_widget = widget
        return best_widget

    # --- Визуальный выбор ---

    def _validated_selection(self) -> QWidget | None:
        widget = self._selected
        if widget is None:
            return None
        try:
            alive = (
                widget.isVisible()
                and widget.isEnabled()
                and (widget is self._host or self._host.isAncestorOf(widget))
            )
        except RuntimeError:
            alive = False
        if not alive:
            self.clear_selection()
            return None
        return widget

    def _select(self, widget: QWidget) -> None:
        old = self._selected
        if old is widget:
            self._apply_selected_property(widget, True)
            self._reveal_widget(widget)
            self._refresh_overlay()
            return
        if old is not None:
            self._apply_selected_property(old, False)
        self._selected = widget
        self._apply_selected_property(widget, True)
        self._install_visual_tracking(widget)
        try:
            widget.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:
            pass
        self._reveal_widget(widget)
        self._refresh_overlay()
        self._schedule_overlay_refresh()

    @staticmethod
    def _apply_selected_property(widget: QWidget, selected: bool) -> None:
        try:
            widget.setProperty("popupNavSelected", "true" if selected else "false")
            style = widget.style()
            if style is not None:
                style.unpolish(widget)
                style.polish(widget)
            widget.update()
        except RuntimeError:
            pass

    def _reveal_widget(self, widget: QWidget) -> None:
        try:
            parent = widget.parentWidget()
            while parent is not None:
                if isinstance(parent, QListWidget):
                    for row in range(parent.count()):
                        item = parent.item(row)
                        if item is None:
                            continue
                        item_widget = parent.itemWidget(item)
                        if item_widget is None:
                            continue
                        # Кандидаты попапов тегов — кнопки ВНУТРИ item-виджета строки.
                        if item_widget is widget or item_widget.isAncestorOf(widget):
                            parent.scrollToItem(
                                item,
                                QAbstractItemView.ScrollHint.PositionAtCenter,
                            )
                            break
                parent = parent.parentWidget()
            parent = widget.parentWidget()
            while parent is not None:
                if isinstance(parent, QAbstractScrollArea):
                    parent.ensureWidgetVisible(widget)
                    break
                parent = parent.parentWidget()
        except (RuntimeError, TypeError, AttributeError):
            pass
