"""Кнопка, различающая левый и правый клик, — для кнопок очереди на обложке и в футере.

Обычный QPushButton правую кнопку не потребляет, поэтому событие всплывает до
QListWidget и там срабатывает contextMenuEvent строки: открывается ПКМ-попап
«Скрыть / В Архив / Расположение файла». Для кнопок очереди это неверно: ПКМ на
них — отдельное действие («вставить/переместить сразу после активного»), оно не
должно ни открывать меню строки, ни приводить к удалению строки.

RightClickButton перехватывает ПКМ сама: mousePressEvent гасит нажатие (событие
не уходит предку), contextMenuEvent эмитит rightClicked() и тоже не пробрасывает
событие дальше. Левый и средний клики обрабатываются штатно — clicked() и
унаследованное поведение QPushButton не меняются.
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QContextMenuEvent, QMouseEvent
from PyQt6.QtWidgets import QPushButton


class RightClickButton(QPushButton):
    """QPushButton с дополнительным сигналом rightClicked() на правую кнопку мыши.

    Сигналы не заменяют друг друга: ЛКМ по-прежнему даёт clicked(), ПКМ — только
    rightClicked() (clicked на правую кнопку QPushButton не эмитит и без этого).
    """

    rightClicked = pyqtSignal()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """ПКМ потребляется здесь же, чтобы событие не всплыло до списка/строки."""
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """ПКМ = rightClicked(); меню не открывается, системный контекст не пробрасывается."""
        self.rightClicked.emit()
        event.accept()
