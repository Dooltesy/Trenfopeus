"""Единые мгновенные подсказки (вместо системного QToolTip)."""

from PyQt6.QtCore import QEvent, QObject, QPoint, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QLabel, QToolTip, QWidget

from app.localization import language_signals
from app.popup_geometry import clamp_popup_position

# Смещение всплывающей подсказки от курсора: вправо-вниз, как у обычной подсказки,
# но показывается СРАЗУ (своё окно вместо системного QToolTip с его задержкой).
TIME_POPUP_OFFSET_X = 12
TIME_POPUP_OFFSET_Y = 16
# Подсказка, открывающаяся ВВЕРХ (статус-блок футера у нижнего края окна).
TIME_POPUP_ABOVE_GAP = 8


class InstantTooltipPopup(QLabel):
    """Мгновенная подсказка: своё окно вместо системного QToolTip.

    Windows-подсказка показывается с задержкой; этот попап обновляется на КАЖДОМ
    движении курсора, не забирает активацию у главного окна и прозрачен для мыши.
    Визуал — QSS `#instantTooltipPopup` (таймкод использует тот же стиль).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("instantTooltipPopup")
        self.setWindowFlags(
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hide()

    def show_text(
        self, text: str, cursor_global: QPoint, *, above: bool = False
    ) -> None:
        """Показывает/двигает подсказку у курсора; above — открыть вверх."""
        self.setText(text)
        # QSS-padding применяется после полировки — иначе adjustSize() ошибётся.
        self.ensurePolished()
        self.adjustSize()
        x = cursor_global.x() + TIME_POPUP_OFFSET_X
        if above:
            y = cursor_global.y() - self.height() - TIME_POPUP_ABOVE_GAP
        else:
            y = cursor_global.y() + TIME_POPUP_OFFSET_Y
        clamp_popup_position(self, x, y, anchor=cursor_global)
        if not self.isVisible():
            self.show()
        self.raise_()

    def hide_popup(self) -> None:
        self.hide()


class InstantTooltipManager(QObject):
    """Перехватывает системные QToolTip-события и показывает свой попап.

    Один попап на приложение; фильтр вешается на QApplication. Перехват
    `QEvent.Type.ToolTip` (QHelpEvent) потребляет событие и показывает
    InstantTooltipPopup вместо системной подсказки Windows с её задержкой.
    """

    def __init__(self, app: QApplication, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app = app
        self._target: QWidget | None = None
        self.popup = InstantTooltipPopup()
        app.installEventFilter(self)
        # Смена языка: старый текст подсказки устарел — прячем до нового показа.
        language_signals.languageChanged.connect(
            lambda *_: self.hide_tooltip()
        )
        if app is not None:
            try:
                app.aboutToQuit.connect(lambda: self.hide_tooltip())
            except Exception:
                pass

    def eventFilter(self, obj, event) -> bool:
        event_type = event.type()
        if event_type == QEvent.Type.ToolTip:
            if isinstance(obj, QWidget):
                text = obj.toolTip()
                if not text:
                    self.hide_tooltip()
                    return False
                QToolTip.hideText()
                self._target = obj
                global_pos = event.globalPos()
                if global_pos is None:
                    global_pos = QCursor.pos()
                self.popup.show_text(text, global_pos)
                return True
            return False
        if event_type in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.Wheel,
            QEvent.Type.KeyPress,
        ):
            self.hide_tooltip()
            return False
        if event_type in (QEvent.Type.Leave, QEvent.Type.Hide):
            if obj is self._target:
                self.hide_tooltip()
            return False
        if event_type == QEvent.Type.WindowDeactivate:
            self.hide_tooltip()
            return False
        return super().eventFilter(obj, event)

    def hide_tooltip(self) -> None:
        self.popup.hide_popup()
        self._target = None


_manager: InstantTooltipManager | None = None


def install_instant_tooltips(
    app: QApplication | None = None,
) -> InstantTooltipManager | None:
    """Устанавливает единый менеджер подсказок (идемпотентно)."""
    global _manager
    if _manager is not None:
        return _manager
    if app is None:
        app = QApplication.instance()
    if app is None:
        return None
    _manager = InstantTooltipManager(app)
    return _manager


def instant_tooltip_manager() -> InstantTooltipManager | None:
    return _manager


def hide_instant_tooltips() -> None:
    QToolTip.hideText()
    if _manager is not None:
        _manager.hide_tooltip()
