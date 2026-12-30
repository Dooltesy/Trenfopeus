"""Системное изменение размера безрамочного окна за края и углы.

Ручки-виджеты (`ResizeEdge`) остались для обычного и мини-окна. PiP край так не
ловит: там видео занимает всю площадь, а полосы стоят вплотную к краям окна,
поэтому ресайз стартует из событий `video_area` и `PipBar` через общий
`start_system_resize_at` (§5.98/§5.101).
"""

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QCursor, QMouseEvent
from PyQt6.QtWidgets import QWidget

RESIZE_EDGE_THICKNESS = 6  # ширина чувствительной краевой зоны в px


def edges_for_window_position(window: QWidget, global_pos: QPoint) -> Qt.Edge:
    """Возвращает набор краёв (Qt.Edges), к которым близка точка, иначе пусто."""
    pos = window.mapFromGlobal(global_pos)
    t = RESIZE_EDGE_THICKNESS
    edges = Qt.Edge(0)
    if pos.x() <= t:
        edges |= Qt.Edge.LeftEdge
    if pos.x() >= window.width() - t:
        edges |= Qt.Edge.RightEdge
    if pos.y() <= t:
        edges |= Qt.Edge.TopEdge
    if pos.y() >= window.height() - t:
        edges |= Qt.Edge.BottomEdge
    return edges


def cursor_for_edges(edges: Qt.Edge) -> QCursor:
    """Курсор, соответствующий набору краёв (диагональ на углу)."""
    has_left = bool(edges & Qt.Edge.LeftEdge)
    has_right = bool(edges & Qt.Edge.RightEdge)
    has_top = bool(edges & Qt.Edge.TopEdge)
    has_bottom = bool(edges & Qt.Edge.BottomEdge)
    horizontal = has_left or has_right
    vertical = has_top or has_bottom
    if horizontal and vertical:
        if (has_left and has_top) or (has_right and has_bottom):
            return QCursor(Qt.CursorShape.SizeFDiagCursor)  # ↘
        return QCursor(Qt.CursorShape.SizeBDiagCursor)      # ↙
    if horizontal:
        return QCursor(Qt.CursorShape.SizeHorCursor)
    return QCursor(Qt.CursorShape.SizeVerCursor)


def start_system_resize_at(window: QWidget, global_pos: QPoint) -> bool:
    """Запускает системный resize окна, если точка у его края; True — запущен.

    Единый вход для всех, кто ловит край НЕ ручками-виджетами: `ResizeEdge`,
    полосы PiP (`PipBar`) и видео PiP. False — окна нет, оно развёрнуто, точка
    не у края или у окна ещё нет handle: событие остаётся обычному клику.
    """
    if window is None or window.isMaximized():
        return False
    edges = edges_for_window_position(window, global_pos)
    if not edges:
        return False
    handle = window.windowHandle()
    if handle is None:
        return False
    handle.startSystemResize(edges)
    return True


class ResizeEdge(QWidget):
    """Невидимая полоса вдоль одного края окна.

    Захват ЛКМ запускает системное изменение размера (startSystemResize —
    тот же механизм, что startSystemMove для перемещения). Курсор
    выставляется динамически по позиции, поэтому на пересечениях полос
    (углы окна) получаются диагональные курсор и resize.
    """

    def __init__(self, border: Qt.Edge, parent: QWidget) -> None:
        super().__init__(parent)
        self.border = border  # край, вдоль которого выравнивается полоса
        self.setMouseTracking(True)  # курсор должен меняться без нажатия

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            start_system_resize_at(
                self.window(), event.globalPosition().toPoint()
            )
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() == Qt.MouseButton.NoButton:
            edges = edges_for_window_position(
                self.window(), event.globalPosition().toPoint()
            )
            if edges:
                self.setCursor(cursor_for_edges(edges))
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)


def install_resize_edges(window: QWidget) -> list[ResizeEdge]:
    """Создаёт 4 полосы поверх центрального виджета и возвращает их."""
    edges = [
        ResizeEdge(border, window)
        for border in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge,
                       Qt.Edge.TopEdge, Qt.Edge.BottomEdge)
    ]
    for edge in edges:
        edge.raise_()  # полосы обязаны лежать выше central widget
    return edges


def update_edge_geometries(window: QWidget, edges: list[ResizeEdge]) -> None:
    """Раскладывает краевые полосы по краям окна после его ресайза.

    Арифметика ровно та же, что в MainWindow._update_edge_geometries (там она
    осталась приватным методом окна): полоса — узкая полоска толщиной
    RESIZE_EDGE_THICKNESS вдоль своего края. Вынесено модульной функцией, потому что
    у безрамочных окон теперь два хозяина ручек — главное окно и окно настроек,
    и дублировать четыре ветки в каждом не нужно.
    """
    t = RESIZE_EDGE_THICKNESS
    for edge in edges:
        if edge.border == Qt.Edge.LeftEdge:
            edge.setGeometry(0, 0, t, window.height())
        elif edge.border == Qt.Edge.RightEdge:
            edge.setGeometry(window.width() - t, 0, t, window.height())
        elif edge.border == Qt.Edge.TopEdge:
            edge.setGeometry(0, 0, window.width(), t)
        else:  # BottomEdge
            edge.setGeometry(0, window.height() - t, window.width(), t)
