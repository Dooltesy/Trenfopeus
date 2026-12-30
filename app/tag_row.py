"""Ряд тегов правой панели: кнопки-теги, drag&drop сортировка, автоскролл.

Модуль содержит только виджеты ряда тегов; он ничего не знает про Library
и TagsStore — наружу отдаёт намерение tagMoveRequested(str, int), решение
о сохранении принимает TrackPanel через TagsStore.move_tag.
"""

from PyQt6.QtCore import QMimeData, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QDrag, QPainter, QPixmap, QWheelEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QPushButton,
    QScrollArea,
    QWidget,
)
from app.settings import (
    DEFAULT_TAG_ROW_WHEEL_SPEED,
    MAX_SCROLL_SPEED,
    MIN_SCROLL_SPEED,
)
from app.tags_storage import TagRecord
from app.theme import adjust_color

TAG_BUTTON_HEIGHT = 15              # высота кнопок тегов
TAG_ROW_SPACING = 10                # дублирует setSpacing(10) в TrackPanel.content_layout
# Стандартная скорость колеса над рядом тегов (шаг 107): 40 px горизонтали за
# одно деление; имя оставлено для совместимости, wheelEvent читает _wheel_scroll_speed.
TAG_SCROLL_STEP_PX = DEFAULT_TAG_ROW_WHEEL_SPEED
TAG_INSERT_ZONE_WIDTH = 33          # видимый зазор между двумя тегами при наведении
TAG_INSERT_BAR_WIDTH = 3
TAG_INSERT_BAR_HEIGHT = 15
TAG_INDICATOR_WIDTH = TAG_INSERT_ZONE_WIDTH - 2 * TAG_ROW_SPACING   # = 13
TAG_DRAG_GHOST_OFFSET = 5           # призрак при захвате смещён на 5 px вниз
TAG_AUTO_SCROLL_MARGIN = 40         # полоса у края viewport
TAG_AUTO_SCROLL_INTERVAL_MS = 30
TAG_AUTO_SCROLL_STEP_PX = 5

TAG_MIME_TYPE = "application/x-trenfopeus-tag-name"  # payload — UTF-8 имя тега


class TagButton(QPushButton):
    """Кнопка тега, умеющая начинать QDrag при протяжке ЛКМ.

    Единая точка визуала тега: конструктор принимает TagRecord (не str) и флаг
    draggable; при draggable=False кнопка прозрачна для мыши (клик/двойной клик
    проваливаются к строке списка) и не стартует QDrag.
    """

    def __init__(self, tag: TagRecord, parent=None, draggable: bool = True) -> None:
        super().__init__(tag.name, parent)
        self._tag_record = tag
        self._tag_name = tag.name
        self._draggable = draggable
        self._press_pos: QPoint | None = None
        self._hovered = False
        self._pressed = False
        self.setObjectName("tagButton")
        self.setFixedHeight(TAG_BUTTON_HEIGHT)
        self.setToolTip(tag.name)
        if not draggable:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._apply_tag_visuals()

    @property
    def tag_name(self) -> str:
        return self._tag_name

    @property
    def tag_record(self) -> TagRecord:
        return self._tag_record

    def _apply_tag_visuals(self) -> None:
        # Цвета берутся из TagRecord: единая точка визуала тега для панели,
        # попапов и чипов now playing. При hover/pressed меняется ТОЛЬКО фон:
        # текст/шрифт/отступы/рамка остаются прежними.
        background = self._tag_record.bg_color
        if self._draggable and (self._pressed or self._hovered):
            background = adjust_color(
                self._tag_record.bg_color, "cS-buttons", self._pressed
            )
        self.setStyleSheet(
            f"color: {self._tag_record.text_color}; "
            f"background-color: {background}; "
            f"border: none; font-weight: bold; font-size: 10px; "
            f"padding-left: 5px; padding-right: 5px;"
        )

    def _reset_tag_visuals(self) -> None:
        """Возврат к обычному фону чипа (после drag/ухода курсора)."""
        self._hovered = False
        self._pressed = False
        self._apply_tag_visuals()

    def enterEvent(self, event) -> None:
        if self._draggable:
            self._hovered = True
            self._apply_tag_visuals()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._draggable:
            self._hovered = False
            if not self._pressed:
                self._apply_tag_visuals()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if not self._draggable:
            super().mousePressEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            self._pressed = True
            self._apply_tag_visuals()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self._draggable:
            super().mouseMoveEvent(event)
            return
        if (
            self._press_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._press_pos).manhattanLength()
                >= QApplication.startDragDistance()
        ):
            press_pos = self._press_pos
            self._press_pos = None
            self._start_drag(press_pos)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if not self._draggable:
            super().mouseReleaseEvent(event)
            return
        self._press_pos = None
        self._pressed = False
        self._hovered = self.rect().contains(event.position().toPoint())
        self._apply_tag_visuals()
        super().mouseReleaseEvent(event)

    def _start_drag(self, press_pos: QPoint) -> None:
        # Призрак — «приподнятый на 5 px вниз» pixmap: содержимое рисуется
        # на y=TAG_DRAG_GHOST_OFFSET, hotspot оставляем в координатах padded-pixmap,
        # поэтому визуально кнопка едет ровно на 5 px ниже курсора.
        pixmap = self.grab()
        padded = QPixmap(pixmap.width(), pixmap.height() + TAG_DRAG_GHOST_OFFSET)
        padded.fill(Qt.GlobalColor.transparent)
        painter = QPainter(padded)
        painter.drawPixmap(0, TAG_DRAG_GHOST_OFFSET, pixmap)
        painter.end()

        mime = QMimeData()
        mime.setData(TAG_MIME_TYPE, self._tag_name.encode("utf-8"))

        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(padded)
        drag.setHotSpot(QPoint(press_pos.x(), press_pos.y()))
        # перед drag — normal: иначе pressed-фон «залипнет» после отпускания
        self._reset_tag_visuals()
        drag.exec(Qt.DropAction.MoveAction)
        # drag завершён: если курсор ещё над чипом — вернуть hover-фон
        self._hovered = self.underMouse()
        self._apply_tag_visuals()



class TagRowContent(QWidget):
    """Контейнер ряда тегов: теги + [индикатор при показе] + archive + stretch."""

    tagMoveRequested = pyqtSignal(str, int)  # (имя тега, целевой индекс после изъятия)
    dragActiveChanged = pyqtSignal(bool)     # true на dragEnter, false на dragLeave/drop

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._target_gap: int | None = None
        self._indicator_widget: QWidget | None = None

    # --- Поиск кнопок/проверка mime ---

    def _tag_buttons(self) -> list[TagButton]:
        layout = self.layout()
        if layout is None:
            return []
        buttons: list[TagButton] = []
        for i in range(layout.count()):
            widget = layout.itemAt(i).widget()
            if isinstance(widget, TagButton):
                buttons.append(widget)
        return buttons

    @staticmethod
    def _is_tag_drag(mime) -> bool:
        return mime is not None and mime.hasFormat(TAG_MIME_TYPE)

    # --- Drag&drop ---

    def dragEnterEvent(self, event) -> None:
        if not self._is_tag_drag(event.mimeData()):
            event.ignore()
            return
        event.acceptProposedAction()
        self.dragActiveChanged.emit(True)
        self.update_drop_target(event.position().toPoint())

    def dragMoveEvent(self, event) -> None:
        if not self._is_tag_drag(event.mimeData()):
            event.ignore()
            return
        event.acceptProposedAction()
        self.update_drop_target(event.position().toPoint())

    def dragLeaveEvent(self, event) -> None:
        self._clear_indicator()
        self.dragActiveChanged.emit(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        if not self._is_tag_drag(event.mimeData()):
            event.ignore()
            return
        event.acceptProposedAction()
        target_gap = self._target_gap            # читаем ДО _clear_indicator (он сбрасывает)
        self._clear_indicator()
        self.dragActiveChanged.emit(False)
        if target_gap is None:
            return
        try:
            tag_name = bytes(event.mimeData().data(TAG_MIME_TYPE)).decode("utf-8")
        except UnicodeDecodeError:
            return
        if not tag_name:
            return
        buttons = self._tag_buttons()
        old_index: int | None = None
        for i, button in enumerate(buttons):
            if button.tag_name == tag_name:
                old_index = i
                break
        if old_index is None:
            return
        # target_gap — «щель» после изъятия; если она правее старой позиции,
        # сдвигаемся на 1, потому что сам тег из старой позиции уже выйдет.
        new_index = target_gap - 1 if target_gap > old_index else target_gap
        self.tagMoveRequested.emit(tag_name, new_index)

    def update_drop_target(self, pos: QPoint) -> None:
        gap = self._compute_target_gap(pos)
        if gap == self._target_gap:
            return
        # ВАЖНО: порядок именно такой. _show_indicator внутри вызывает
        # _clear_indicator(), который сбрасывает _target_gap = None; поэтому
        # присваивание _target_gap = gap идёт ПОСЛЕ _show_indicator — иначе
        # dropEvent всегда видел бы None и дроп бы не срабатывал.
        self._show_indicator(gap)
        self._target_gap = gap

    def _compute_target_gap(self, pos: QPoint) -> int:
        buttons = self._tag_buttons()
        for i, button in enumerate(buttons):
            if pos.x() < button.geometry().center().x():
                return i
        return len(buttons)

    # --- Индикатор ---

    def _show_indicator(self, gap: int) -> None:
        self._clear_indicator()  # на всякий случай: он сбросит и _target_gap
        layout = self.layout()
        if layout is None:
            return
        indicator = QFrame()
        indicator.setObjectName("tagInsertIndicator")
        indicator.setFixedSize(TAG_INDICATOR_WIDTH, TAG_BUTTON_HEIGHT)
        bar = QFrame(indicator)
        bar.setObjectName("dropTagInsertBar")
        bar.setFixedSize(TAG_INSERT_BAR_WIDTH, TAG_INSERT_BAR_HEIGHT)
        x = (TAG_INDICATOR_WIDTH - TAG_INSERT_BAR_WIDTH) // 2  # = 5
        y = (TAG_BUTTON_HEIGHT - TAG_INSERT_BAR_HEIGHT) // 2   # = 0
        bar.move(x, y)
        indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.insertWidget(gap, indicator)  # gap == N вставит перед archive_button
        layout.activate()                    # принудительный пересчёт геометрии кнопок
        self._indicator_widget = indicator

    def _clear_indicator(self) -> None:
        if self._indicator_widget is not None:
            layout = self.layout()
            if layout is not None:
                layout.removeWidget(self._indicator_widget)
            self._indicator_widget.hide()
            self._indicator_widget.deleteLater()
            self._indicator_widget = None
        self._target_gap = None


class TagRowScrollArea(QScrollArea):
    """Горизонтальная скролл-область ряда тегов + автоскролл при перетаскивании."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tagScrollArea")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedHeight(30)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.viewport().setAutoFillBackground(False)

        self._drag_active = False
        # Скорость прокрутки колесом (шаг 107), px за одно деление колеса
        self._wheel_scroll_speed: int = DEFAULT_TAG_ROW_WHEEL_SPEED
        self._auto_scroll_timer = QTimer(self)
        self._auto_scroll_timer.setInterval(TAG_AUTO_SCROLL_INTERVAL_MS)
        self._auto_scroll_timer.timeout.connect(self._auto_scroll_tick)

    def set_wheel_scroll_speed(self, speed: int) -> None:
        """Задаёт скорость прокрутки колесом мыши, px за деление (шаг 107).

        Не int (bool тоже не int) — игнорируется. Значение клампится в
        [MIN_SCROLL_SPEED; MAX_SCROLL_SPEED]. Только запоминает значение: позиция
        скроллбара и сигналы не трогаются, следующее событие колеса читает новое.
        """
        if isinstance(speed, bool) or not isinstance(speed, int):
            return
        self._wheel_scroll_speed = max(MIN_SCROLL_SPEED, min(speed, MAX_SCROLL_SPEED))

    def attach_content(self, content: TagRowContent) -> None:
        """Назначает контент и подписывается на его dragActiveChanged."""
        self.setWidget(content)
        content.dragActiveChanged.connect(self._on_drag_active_changed)

    def center_on_widget(self, widget) -> None:
        """Прокручивает ряд так, чтобы widget был по центру viewport (мгновенно).

        Цель клампится в 0..maximum() (при помещающемся ряде — 0). Скрытый ряд,
        нулевая ширина viewport или отсутствующий widget — безопасный no-op.
        """
        if widget is None:
            return
        content = self.widget()
        viewport = self.viewport()
        if content is None or viewport is None:
            return
        if not self.isVisible() or viewport.width() <= 0:
            return
        layout = content.layout()
        if layout is not None:
            layout.activate()
        try:
            center_x = widget.geometry().center().x()
        except RuntimeError:
            return
        sb = self.horizontalScrollBar()
        target = center_x - viewport.width() // 2
        target = max(0, min(target, sb.maximum()))
        sb.setValue(target)

    def wheelEvent(self, event: QWheelEvent) -> None:
        dy = event.angleDelta().y()
        delta_px = round(dy / 120.0 * self._wheel_scroll_speed)
        sb = self.horizontalScrollBar()
        sb.setValue(sb.value() - delta_px)
        event.accept()

    def _on_drag_active_changed(self, active: bool) -> None:
        self._drag_active = active
        if active:
            self._auto_scroll_timer.start()
        else:
            self._auto_scroll_timer.stop()

    def _auto_scroll_tick(self) -> None:
        if not self._drag_active:
            self._auto_scroll_timer.stop()
            return
        viewport = self.viewport()
        pos = viewport.mapFromGlobal(QCursor.pos())
        if not viewport.rect().contains(pos):
            return
        step = 0
        if pos.x() <= TAG_AUTO_SCROLL_MARGIN:
            step = -TAG_AUTO_SCROLL_STEP_PX
        elif pos.x() >= viewport.width() - TAG_AUTO_SCROLL_MARGIN:
            step = TAG_AUTO_SCROLL_STEP_PX
        if step == 0:
            return
        sb = self.horizontalScrollBar()
        sb.setValue(sb.value() + step)  # setValue клампится сам
        content = self.widget()
        if isinstance(content, TagRowContent):
            content.update_drop_target(content.mapFromGlobal(QCursor.pos()))