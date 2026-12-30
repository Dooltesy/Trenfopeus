"""SVG-иконки кнопок с окраской в цвет темы (шаг 81).

render_svg_pixmap читает SVG и заливает непрозрачные пиксели заданным цветом через
QPainter.CompositionMode.SourceIn: сам SVG может быть любого цвета, на экране важна
только его форма. ThemeIconButton держит три заранее отрисованных pixmap
(normal/hover/pressed) и переключает их событиями мыши — QIcon-режимы
(Active/Selected) НЕ используются, чтобы поведение не зависело от стиля Qt.
"""

import logging
from pathlib import Path

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QPushButton


def render_svg_pixmap(
    svg_path: Path,
    color: str,
    size: int,
    dpr: float,
) -> QPixmap:
    """Отрисовывает SVG в прозрачный pixmap size×dpr и заливает его цветом.

    Невалидный/отсутствующий SVG — прозрачный pixmap + warning, без исключения.
    devicePixelRatio выставляется, чтобы иконка занимала ровно size логических px.
    """
    pixel_size = max(1, int(round(size * dpr)))
    pixmap = QPixmap(pixel_size, pixel_size)
    pixmap.fill(Qt.GlobalColor.transparent)
    try:
        data = Path(svg_path).read_bytes()
        renderer = QSvgRenderer(QByteArray(data))
        if not renderer.isValid():
            logging.warning("Невалидный SVG: %s", svg_path)
            return pixmap
        painter = QPainter(pixmap)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            renderer.render(
                painter, QRectF(0.0, 0.0, float(pixel_size), float(pixel_size))
            )
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceIn
            )
            painter.fillRect(pixmap.rect(), QColor(color))
        finally:
            painter.end()
    except Exception:
        logging.warning("Не удалось отрисовать SVG: %s", svg_path)
        pixmap.fill(Qt.GlobalColor.transparent)
        return pixmap
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


class ThemeIconButton(QPushButton):
    """Кнопка-иконка: прозрачный фон, цвет иконки задаётся set_colors.

    Три состояния (normal/hover/pressed) переключаются событиями мыши.
    Повторного рендера в событиях нет — все pixmap готовятся в set_colors.
    Уход курсора во время нажатия не сбрасывает pressed до release.
    """

    def __init__(self, svg_path: Path, size: int = 30, parent=None) -> None:
        super().__init__(parent)
        self._svg_path = Path(svg_path)
        self._icon_size = int(size)
        self._colors: tuple[str, str, str] | None = None
        self._normal_pixmap: QPixmap | None = None
        self._hover_pixmap: QPixmap | None = None
        self._pressed_pixmap: QPixmap | None = None
        self._state = "normal"
        self._mouse_inside = False
        self.setFlat(True)
        self.setIconSize(QSize(self._icon_size, self._icon_size))
        self.setText("")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_colors(self, normal: str, hover: str, pressed: str) -> None:
        """Готовит три pixmap и применяет текущее состояние (без повторного рендера)."""
        self._colors = (normal, hover, pressed)
        dpr = self.devicePixelRatioF()
        self._normal_pixmap = render_svg_pixmap(
            self._svg_path, normal, self._icon_size, dpr
        )
        self._hover_pixmap = render_svg_pixmap(
            self._svg_path, hover, self._icon_size, dpr
        )
        self._pressed_pixmap = render_svg_pixmap(
            self._svg_path, pressed, self._icon_size, dpr
        )
        self._apply_state(self._state)

    def set_svg_path(self, svg_path: Path) -> None:
        """Меняет SVG; если цвета уже заданы — перерисовывает с текущим состоянием."""
        self._svg_path = Path(svg_path)
        if self._colors is not None:
            self.set_colors(*self._colors)

    def _apply_state(self, state: str) -> None:
        """Ставит иконку состояния; неизвестное/неготовое — normal."""
        self._state = state
        pixmap = {
            "hover": self._hover_pixmap,
            "pressed": self._pressed_pixmap,
        }.get(state, self._normal_pixmap)
        if pixmap is None:
            return
        self.setIcon(QIcon(pixmap))

    def enterEvent(self, event) -> None:
        self._mouse_inside = True
        if not self.isDown():
            self._apply_state("hover")
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._mouse_inside = False
        if not self.isDown():
            self._apply_state("normal")
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._apply_state("pressed")
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            # isDown() уже снят super(): курсор внутри — hover, иначе normal
            self._mouse_inside = self.underMouse()
            self._apply_state("hover" if self._mouse_inside else "normal")
