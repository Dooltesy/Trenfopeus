"""Утилита позиционирования popup-окон: кламп в availableGeometry экрана.

Единая точка для ВСЕХ попапов (теги, теги трека, форма тега, палитра, действия
трека) — попап никогда не вылезает за границы монитора.
"""

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QWidget


def clamp_popup_position(
    popup: QWidget, x: int, y: int, anchor: QPoint | None = None
) -> None:
    """Двигает popup в (x, y), клампя так, чтобы попап целиком помещался
    в availableGeometry() выбранного экрана.

    anchor — экранная точка привязки (кнопка-якорь). По ней выбирается экран —
    надёжнее, чем по желаемой позиции: желаемое (x, y) может быть уже за нижним
    или правым краем (именно это кламп и должен исправить), тогда screenAt
    вернёт None и мы уедем на primaryScreen — а якорь мог быть на другом мониторе.
    Если anchor не задан — экран определяется по (x, y), fallback — primaryScreen.

    Размер popup должен быть задан (setFixedSize / setFixedWidth+setFixedHeight
    либо adjustSize после show) ДО вызова: функция читает width()/height().
    """
    if anchor is not None:
        screen = QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
    else:
        screen = QGuiApplication.screenAt(QPoint(x, y)) or QGuiApplication.primaryScreen()
    if screen is None:
        popup.move(x, y)
        return
    available = screen.availableGeometry()
    width = popup.width()
    height = popup.height()
    x = max(available.left(), min(x, available.right() + 1 - width))
    y = max(available.top(), min(y, available.bottom() + 1 - height))
    popup.move(x, y)