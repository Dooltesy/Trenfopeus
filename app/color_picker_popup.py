"""Попап выбора цвета: SV-квадрат + ползунок оттенка + HEX-поле."""

import re

from PyQt6.QtCore import QPoint, QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QColor, QHideEvent, QLinearGradient, QPainter, QShowEvent
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.localization import language_signals, tr
from app.popup_geometry import clamp_popup_position
from app.popup_navigation import PopupNavigator

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


class _SVSquare(QWidget):
    """Квадрат насыщенности/яркости: горизонталь white→hue, вертикаль transparent→black."""

    colorChanged = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("colorPickerSVSquare")
        self.setMinimumSize(160, 160)
        self._hue = 0
        self._sat = 255
        self._val = 255
        self.setMouseTracking(True)

    def set_hue(self, hue: int) -> None:
        self._hue = max(0, min(359, int(hue)))
        self.update()

    def set_sv(self, sat: int, val: int) -> None:
        self._sat = max(0, min(255, int(sat)))
        self._val = max(0, min(255, int(val)))
        self.update()

    def get_sv(self) -> tuple[int, int]:
        return self._sat, self._val

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        rect = self.rect()
        # PyQt6 требует QPointF для QLinearGradient
        h_grad = QLinearGradient(QPointF(rect.topLeft()), QPointF(rect.topRight()))
        h_grad.setColorAt(0.0, QColor(255, 255, 255))
        h_grad.setColorAt(1.0, QColor.fromHsv(self._hue, 255, 255))
        painter.fillRect(rect, h_grad)
        
        v_grad = QLinearGradient(QPointF(rect.topLeft()), QPointF(rect.bottomLeft()))
        v_grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        v_grad.setColorAt(1.0, QColor(0, 0, 0, 255))
        painter.fillRect(rect, v_grad)
        
        w = max(1, self.width())
        h = max(1, self.height())
        x = int(self._sat / 255 * (w - 1))
        y = int((1 - self._val / 255) * (h - 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QColor(255, 255, 255))
        painter.drawEllipse(QPoint(x, y), 5, 5)
        painter.setPen(QColor(0, 0, 0))
        painter.drawEllipse(QPoint(x, y), 6, 6)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._handle_pos(event.position().toPoint())

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._handle_pos(event.position().toPoint())

    def _handle_pos(self, pos: QPoint) -> None:
        w = max(1, self.width())
        h = max(1, self.height())
        x = max(0, min(w - 1, pos.x()))
        y = max(0, min(h - 1, pos.y()))
        self._sat = int(x / (w - 1) * 255) if w > 1 else 0
        self._val = int((1 - y / (h - 1)) * 255) if h > 1 else 255
        self._sat = max(0, min(255, self._sat))
        self._val = max(0, min(255, self._val))
        self.update()
        self.colorChanged.emit()


class _HueSlider(QWidget):
    """Вертикальный ползунок оттенка: радужный градиент 0° (верх) → 359° (низ)."""

    hueChanged = pyqtSignal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("colorPickerHueSlider")
        self.setFixedWidth(20)
        self._hue = 0

    def set_hue(self, hue: int) -> None:
        self._hue = max(0, min(359, int(hue)))
        self.update()

    def get_hue(self) -> int:
        return self._hue

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        rect = self.rect()
        # PyQt6 требует QPointF для QLinearGradient
        grad = QLinearGradient(QPointF(rect.topLeft()), QPointF(rect.bottomLeft()))
        for i in range(7):
            grad.setColorAt(i / 6.0, QColor.fromHsv((i * 60) % 360, 255, 255))
        painter.fillRect(rect, grad)
        
        h = max(1, self.height())
        y = int(self._hue / 360 * (h - 1))
        painter.setPen(QColor(255, 255, 255))
        painter.drawLine(0, y, self.width(), y)
        painter.setPen(QColor(0, 0, 0))
        if y + 1 < self.height():
            painter.drawLine(0, y + 1, self.width(), y + 1)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._handle_pos(event.position().toPoint())

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._handle_pos(event.position().toPoint())

    def _handle_pos(self, pos: QPoint) -> None:
        h = max(1, self.height())
        y = max(0, min(h - 1, pos.y()))
        hue = int(y / (h - 1) * 360) if h > 1 else 0
        self._hue = min(359, max(0, hue))
        self.update()
        self.hueChanged.emit(self._hue)


class ColorPickerPopup(QWidget):
    """Безрамочное окно выбора цвета; закрывается кликом вне (Qt.Popup)."""

    colorSelected = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("colorPickerPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(230, 300)

        self._hue = 0
        self._sat = 255
        self._val = 255
        self._last_valid_hex = "#FF0000"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        self._title_label = QLabel(tr("color_picker.title"))
        self._title_label.setObjectName("colorPickerTitle")
        title_row.addWidget(self._title_label)
        title_row.addStretch(1)
        close_button = QPushButton("✕")
        close_button.setObjectName("colorPickerCloseButton")
        close_button.setFixedSize(30, 30)
        close_button.setFlat(True)
        close_button.clicked.connect(self.close)
        title_row.addWidget(close_button)
        layout.addLayout(title_row)

        picker_row = QHBoxLayout()
        picker_row.setContentsMargins(0, 0, 0, 0)
        picker_row.setSpacing(8)
        self._sv_square = _SVSquare()
        self._sv_square.colorChanged.connect(self._on_sv_changed)
        picker_row.addWidget(self._sv_square, 1)
        self._hue_slider = _HueSlider()
        self._hue_slider.hueChanged.connect(self._on_hue_changed)
        picker_row.addWidget(self._hue_slider)
        layout.addLayout(picker_row, 1)

        self._hex_input = QLineEdit()
        self._hex_input.setObjectName("colorHexInput")
        self._hex_input.setPlaceholderText("#RRGGBB")
        self._hex_input.setMaxLength(7)
        self._hex_input.returnPressed.connect(self._on_hex_committed)
        self._hex_input.editingFinished.connect(self._on_hex_committed)
        layout.addWidget(self._hex_input)

        # шаг 138: стрелками доступно только HEX-поле; кнопка закрытия, SV и hue
        # остаются только для мыши.
        self._popup_navigator = PopupNavigator(
            host=self,
            on_cancel=self.close,
            candidate_provider=lambda: (
                [self._hex_input]
                if self._hex_input.isVisible() and self._hex_input.isEnabled()
                else []
            ),
        )
        self._sync_widgets_from_hsv()
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def retranslate(self, *_args) -> None:
        """Обновляет заголовок попапа под текущий язык."""
        self._title_label.setText(tr("color_picker.title"))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._popup_navigator.reload_bindings()
        self._popup_navigator.attach()
        self._popup_navigator.select_widget(self._hex_input)

    def hideEvent(self, event: QHideEvent) -> None:
        self._popup_navigator.detach()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._popup_navigator.detach()
        super().closeEvent(event)

    # --- Публичный API ---

    def set_color(self, hex_str: str) -> None:
        """Принимает HEX #RRGGBB; невалидный ввод игнорируется."""
        color = QColor(hex_str)
        if not color.isValid():
            return
        h, s, v, _ = color.getHsv()
        if h >= 0:
            self._hue = h
        self._sat = s
        self._val = v
        self._sync_widgets_from_hsv()

    def get_color(self) -> str:
        return self._current_hex()

    # --- Внутренняя синхронизация ---

    def _current_hex(self) -> str:
        return QColor.fromHsv(self._hue, self._sat, self._val).name().upper()

    def _sync_widgets_from_hsv(self) -> None:
        self._sv_square.set_hue(self._hue)
        self._sv_square.set_sv(self._sat, self._val)
        self._hue_slider.set_hue(self._hue)
        hex_str = self._current_hex()
        self._last_valid_hex = hex_str
        self._hex_input.setText(hex_str)

    def _emit_color(self, hex_str: str) -> None:
        self._last_valid_hex = hex_str
        self._hex_input.setText(hex_str)
        self.colorSelected.emit(hex_str)

    def _on_hue_changed(self, hue: int) -> None:
        self._hue = max(0, min(359, int(hue)))
        self._sv_square.set_hue(self._hue)
        self._emit_color(self._current_hex())

    def _on_sv_changed(self) -> None:
        self._sat, self._val = self._sv_square.get_sv()
        self._emit_color(self._current_hex())

    def _on_hex_committed(self) -> None:
        if not self.isVisible():
            return
        text = self._hex_input.text().strip().upper()
        if not _HEX_RE.match(text):
            self._hex_input.setText(self._last_valid_hex)
            return
        color = QColor(text)
        h, s, v, _ = color.getHsv()
        if h >= 0:
            self._hue = h
        self._sat = s
        self._val = v
        self._last_valid_hex = text
        self._sv_square.set_hue(self._hue)
        self._sv_square.set_sv(self._sat, self._val)
        self._hue_slider.set_hue(self._hue)
        self._hex_input.setText(text)
        self.colorSelected.emit(text)