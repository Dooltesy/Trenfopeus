"""Рамка активного раздела по горячей клавише (шаг 129).

При нажатии F1/F2/F3 (`PlaybackHotkeys.areaSwitchRequested`) поверх целевого
раздела на 1 секунду показывается рамка цвета `cS-activeButton`. Видео-зона
`NowPlayingArea.video_area` — нативный HWND-хост mpv (`WA_NativeWindow`), поэтому
обычный дочерний QWidget поверх неё не виден (см. `fullscreen_overlay.py`).
Рамка — отдельное прозрачное top-level окно (`Qt.Tool`), не забирающее фокус и
прозрачное для мыши/раскладки: геометрия ставится в глобальных координатах,
целевые виджеты и layout не трогаются.

Цвет читается из текущей темы в `paintEvent` и обновляется по
`theme_signals.themeChanged`, пока рамка видима. Таймер single-shot на 1000 мс;
повторный `show_around` перезапускает его с полных 1000 мс.
"""

from PyQt6.QtCore import QEvent, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from app.theme import DEFAULT_COLORS, current_color, theme_signals

# Длительность показа рамки и толщина линии (px).
AREA_FLASH_DURATION_MS = 1000
AREA_FLASH_BORDER_WIDTH = 2
# Цвет рамки — переменная темы; фолбэк только если тема ещё не применена.
AREA_FLASH_COLOR_NAME = "cS-activeButton"
AREA_FLASH_FALLBACK_COLOR = DEFAULT_COLORS[AREA_FLASH_COLOR_NAME]


class AreaFlashOverlay(QWidget):
    """Прозрачная top-level рамка вокруг раздела (без заливки центра).

    Окно — владелец MainWindow (`Qt.Tool`), не забирает активацию, не принимает
    фокус и полностью прозрачно для мыши (`WindowTransparentForInput` +
    `WA_TransparentForMouseEvents`), поэтому клики/наведение доходят до раздела
    под рамкой. В layout не добавляется и геометрию целевых виджетов не меняет.
    """

    def __init__(self, owner: QWidget | None = None) -> None:
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        transparent_input = getattr(
            Qt.WindowType, "WindowTransparentForInput", None
        )
        if transparent_input is not None:
            flags |= transparent_input
        super().__init__(owner, flags)
        self.setObjectName("areaFlashOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._rect = QRect()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(AREA_FLASH_DURATION_MS)
        self._timer.timeout.connect(self._on_timeout)
        theme_signals.themeChanged.connect(self._on_theme_changed)
        self.hide()

    # --- Публичный API ---

    def target_rect(self) -> QRect:
        """Последний прямоугольник цели в глобальных координатах (копия)."""
        return QRect(self._rect)

    def flash_color(self) -> QColor:
        """Цвет рамки из текущей темы (`cS-activeButton`), иначе фолбэк."""
        value = current_color(AREA_FLASH_COLOR_NAME, AREA_FLASH_FALLBACK_COLOR)
        if not isinstance(value, str) or not value.strip():
            value = AREA_FLASH_FALLBACK_COLOR
        color = QColor(value)
        if not color.isValid():
            color = QColor(AREA_FLASH_FALLBACK_COLOR)
        return color

    def show_around(
        self, rect: QRect, duration_ms: int = AREA_FLASH_DURATION_MS
    ) -> None:
        """Показать рамку вокруг rect (глобальные координаты) и перезапустить таймер."""
        if not isinstance(rect, QRect):
            rect = QRect(rect)
        if rect.width() <= 0 or rect.height() <= 0:
            self.hide()
            return
        self._rect = QRect(rect)
        self.setGeometry(self._rect)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        try:
            duration = max(1, int(duration_ms))
        except (TypeError, ValueError):
            duration = AREA_FLASH_DURATION_MS
        self._timer.start(duration)

    def update_around(self, rect: QRect) -> None:
        """Перепозиционировать видимую рамку без перезапуска таймера."""
        if not self.isVisible():
            return
        if not isinstance(rect, QRect):
            rect = QRect(rect)
        if rect.width() <= 0 or rect.height() <= 0:
            self.hide()
            return
        self._rect = QRect(rect)
        self.setGeometry(self._rect)
        self.update()

    def hide(self) -> None:
        """Скрыть рамку и остановить таймер (безопасно до/после показа)."""
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.stop()
        super().hide()

    # --- Внутреннее ---

    def _on_timeout(self) -> None:
        """Время показа истекло: убрать рамку с экрана."""
        self.hide()

    def _on_theme_changed(self) -> None:
        """Тема изменилась, пока рамка видима: перекрасить её."""
        try:
            if self.isVisible():
                self.update()
        except RuntimeError:
            pass

    def changeEvent(self, event) -> None:
        """Смена QSS/темы приложения тоже перекрашивает рамку."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self.update()

    def paintEvent(self, event) -> None:
        """Рисует только рамку (без заливки центра) цветом текущей темы."""
        if self._rect.isEmpty():
            return
        rect = self.rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        painter = QPainter(self)
        try:
            pen = QPen(self.flash_color(), AREA_FLASH_BORDER_WIDTH)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            half = AREA_FLASH_BORDER_WIDTH / 2.0
            inner = QRectF(rect).adjusted(half, half, -half, -half)
            if inner.width() > 0 and inner.height() > 0:
                painter.drawRect(inner)
        finally:
            painter.end()
