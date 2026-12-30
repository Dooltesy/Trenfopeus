"""Общий inline-редактор названия/описания трека (шаг 71).

Одно поле QLineEdit рисуется ПОВЕРХ лейбла строки списка или инфо-блока now playing:
лейбл не скрывается — редактор с непрозрачным фоном из QSS (#inlineFieldEditor)
закрывает его собой. Сохранение — Enter, потеря фокуса или клик мышью в любое место
вне поля (только если он включён параметром start), Esc отменяет. Клик вне поля НЕ
поглощается: его выполняет получатель (видео, лейбл, пустое место). Модуль не знает
ни Library, ни TrackRecord: наружу отдаёт только сигналы с готовым текстом.
"""

from PyQt6.QtCore import QEvent, QRect, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication, QLineEdit, QWidget


class InlineEdit(QLineEdit):
    """Поле правки поверх лейбла: committed(str) — сохранить, cancelled() — отменить.

    Сохранение — Enter, потеря фокуса или клик мышью в любое место вне поля (последнее
    только при start(commit_on_outside_press=True) и через app-фильтр); Esc отменяет.
    Клик вне поля НЕ поглощается — событие уходит получателю и выполняется как обычно.
    """

    committed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # objectName — единственная точка QSS-стиля редактора (styles.qss)
        self.setObjectName("inlineFieldEditor")
        self.setFrame(False)
        # защита от повторного завершения: Enter → hide() даёт FocusOut, Esc тоже
        self._finished = False
        # app-фильтр мыши «клик вне поля сохраняет»: ставится только по запросу
        # (now playing), снимается в _finish, чтобы не пережить объект
        self._outside_filter_installed: bool = False

    # --- Публичный API ---

    def start(
        self,
        rect: QRect,
        text: str,
        placeholder: str,
        commit_on_outside_press: bool = False,
    ) -> None:
        """Показывает редактор в прямоугольнике rect (координаты родителя лейбла).

        commit_on_outside_press — сохранять и по клику мышью вне поля. Нужно там, где
        клик вне редактора не забирает фокус (лейблы и пустое место инфо-блока — обычные
        QWidget с NoFocus), поэтому FocusOut не приходит и правка иначе завершалась бы
        только Enter. В списке треков клик уводит фокус на фокусируемый виджет, и
        app-фильтр там не нужен.
        """
        self._finished = False
        self.setGeometry(rect)
        self.setText(text)
        self.setPlaceholderText(placeholder)
        self.selectAll()
        self.show()
        self.raise_()
        self.setFocus()
        if commit_on_outside_press:
            self._install_outside_filter()

    def cancel(self) -> None:
        """Завершает редактирование без сохранения (Esc и принудительная отмена)."""
        self._finish(False)

    # --- События ---

    def keyPressEvent(self, event) -> None:
        """Esc — отмена, Enter/Return — сохранение, остальное — штатно."""
        if event.key() == Qt.Key.Key_Escape:
            self._finish(False)
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish(True)
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        """Уход фокуса сохраняет значение, если редактор ещё не завершён."""
        if not self._finished:
            self._finish(True)
        super().focusOutEvent(event)

    def eventFilter(self, obj, event) -> bool:
        """Любой клик мышью вне поля завершает правку сохранением.

        Фильтр стоит на QApplication (см. _install_outside_filter), поэтому сюда
        приходят нажатия по любым виджетам. Событие НЕ потребляется: вернуть True
        значило бы съесть клик, а он должен выполниться получателем (play/pause по
        видео, полоса прогресса и т.д.). Повторный вход защищён _finished.
        """
        if event.type() == QEvent.Type.MouseButtonPress:
            widget = obj if isinstance(obj, QWidget) else None
            inside = widget is self or (
                widget is not None and self.isAncestorOf(widget)
            )
            if not inside:
                self._finish(True)
        return super().eventFilter(obj, event)

    # --- Внутреннее ---

    def _install_outside_filter(self) -> None:
        """Ставит app-фильтр мыши: клик в любое место вне поля сохраняет значение.

        QApplication ещё не создан (теоретический вызов без приложения) — тихо выходим:
        флаг остаётся False, поведение откатывается к focusOut. Идемпотентно.
        """
        if self._outside_filter_installed:
            return
        app = QApplication.instance()
        if app is None:
            return
        app.installEventFilter(self)
        self._outside_filter_installed = True

    def _remove_outside_filter(self) -> None:
        """Снимает app-фильтр мыши; идемпотентно (повторный вызов — no-op)."""
        if not self._outside_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._outside_filter_installed = False

    def _finish(self, commit: bool) -> None:
        """Единственная точка завершения: скрыть, эмитить результат, удалить себя.

        Фильтр снимается ПЕРВЫМ: иначе он ловил бы клики до deleteLater и мог бы
        пережить объект. Дальше — прежний порядок: защита от повторного входа,
        чтение текста, hide(), сигнал, deleteLater.
        """
        self._remove_outside_filter()
        if self._finished:
            return
        self._finished = True
        text = self.text()
        self.hide()
        if commit:
            self.committed.emit(text)
        else:
            self.cancelled.emit()
        self.deleteLater()
