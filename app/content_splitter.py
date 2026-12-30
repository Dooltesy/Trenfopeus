"""Горизонтальный сплиттер контента, сохраняющий ширину правой панели при ресайзе окна.

Политика: правый ребёнок (TrackPanel) держит свою ширину, весь прирост/убыль
ширины сначала забирает/отдаёт левый (NowPlayingArea); правый сжимается только
после достижения левым своей минимальной ширины, а при расширении возвращается
к цели.
"""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QResizeEvent
from PyQt6.QtWidgets import QSplitter


class ContentSplitter(QSplitter):
    """Сплиттер, у которого правая панель держит целевую ширину (шаг 74).

    Инвариант: правая панель равна clamp(цель, right_min, total − left_min);
    левая получает всё остальное; при total − left_min >= цель правая ровно
    равна цели. Ручной drag обновляет цель, программный setSizes() — нет
    (splitterMoved из setSizes в Qt 6.12 не эмитится).
    """

    def __init__(
        self, left_min_width: int, right_min_width: int, parent=None
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._left_min_width = left_min_width
        self._right_min_width = right_min_width
        self._target_width: int | None = None
        self.splitterMoved.connect(self._on_splitter_moved)

    @property
    def target_width(self) -> int | None:
        """Сохранённая целевая ширина правой панели; None — цель не задана."""
        return self._target_width

    def set_target_width(self, width: int | None) -> None:
        """Запоминает целевую ширину правой панели и сразу применяет раскладку.

        int (bool исключён) > 0 — цель (не меньше right_min_width); иначе цель
        сбрасывается в None. Применение безопасно выходит, если окно ещё не
        разложено или правая панель скрыта.
        """
        if isinstance(width, int) and not isinstance(width, bool) and width > 0:
            self._target_width = max(self._right_min_width, width)
        else:
            self._target_width = None
        self._apply_target_width()

    def _apply_target_width(self) -> None:
        """Раскладывает панели под цель, отдавая левой всё, что сверх минимумов."""
        if self._target_width is None:
            return
        if self.count() < 2:
            return
        right_widget = self.widget(1)
        if right_widget is None or not right_widget.isVisible():
            # Скрытая правая панель (видео-fullscreen) — политику не применяем
            return
        # Свойство handleWidth(), а НЕ фактическая ширина ручки: при
        # setHandleWidth(0) Qt даёт ручке минимальные 4 px, они перекрывают
        # детей и не входят в суммы sizes().
        total = self.width() - self.handleWidth()
        if total <= 0:
            return
        if total < self._left_min_width + self._right_min_width:
            return
        right = max(
            self._right_min_width,
            min(self._target_width, total - self._left_min_width),
        )
        left = total - right
        sizes = self.sizes()
        if len(sizes) == 2 and sizes == [left, right]:
            return
        self.setSizes([left, right])

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_target_width()

    def _on_splitter_moved(self, pos: int, index: int) -> None:
        """Ручной drag: запоминает новую ширину правой панели как цель.

        Повторный setSizes здесь не нужен: раскладку уже сделал сам drag.
        """
        sizes = self.sizes()
        if len(sizes) == 2 and sizes[1] > 0:
            self._target_width = max(self._right_min_width, sizes[1])
