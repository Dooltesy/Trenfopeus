"""Одноразовый попап действий над строкой трека: от одного до четырёх кнопок 30×30 без рамки и фона.

Ни `Library`, ни `TrackRecord` не знает: наружу отдаёт ТОЛЬКО ключ действия
(`actionTriggered(str)`), а что с ним делать, решает `TrackListWidget`.
Контейнер прозрачный (`WA_TranslucentBackground`), поэтому зазор между кнопками
не закрашивается прямоугольником. Позиционирование — единственная точка проекта
`clamp_popup_position` (прямой self.move() запрещён).
"""

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from app.popup_geometry import clamp_popup_position

ACTION_BUTTON_SIZE = 30
ACTION_BUTTON_SPACING = 10
ACTION_BUTTON_MAX_COUNT = 4   # кнопок максимум: 3 действия + «Перейти к треку» при поиске
ACTION_POPUP_HEIGHT = ACTION_BUTTON_SIZE                             # 30
# смещение левого верхнего угла первой кнопки от курсора: попап «почти под курсором»
ACTION_POPUP_CURSOR_OFFSET = 2


class TrackActionsPopup(QWidget):
    """Попап из одного-четырёх кнопок 30×30 с зазором 10 px: левый верхний угол — курсор + 2 px.

    Окно `Qt.Popup` (клик вне закрывает) без рамки и без тени, фон контейнера
    прозрачный. Кнопки создаются один раз в конструкторе (`ACTION_BUTTON_MAX_COUNT`),
    `open_at` только показывает нужное их число, меняет подписи/tooltip и ключи.
    Ширина считается из количества действий (30 px для одного, 70 px для двух,
    110 px для трёх, 150 px для четырёх): отдельной константы ширины нет. После
    клика попап закрывается ДО эмита сигнала, чтобы действие применялось уже без
    висящего над списком окна.
    """

    actionTriggered = pyqtSignal(str)  # ключ действия: "toggle_hide" | "archive" | "delete" | "restore" | "reveal_file" | "goto_track"

    def __init__(self, parent=None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("trackActionsPopup")
        # Прозрачный контейнер: между кнопками не должно быть прямоугольника/тени.
        # WA_StyledBackground НЕ ставим — фон рисуют только сами кнопки.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(ACTION_BUTTON_SPACING)
        buttons: list[QPushButton] = []
        for index in range(ACTION_BUTTON_MAX_COUNT):
            button = QPushButton("")
            button.setObjectName("trackActionButton")
            button.setFixedSize(ACTION_BUTTON_SIZE, ACTION_BUTTON_SIZE)
            # лямбда с default-аргументом: правило проекта против захвата переменной цикла
            button.clicked.connect(
                lambda checked=False, i=index: self._on_button_clicked(i)
            )
            layout.addWidget(button)
            buttons.append(button)
        self._buttons: list[QPushButton] = buttons
        self._action_keys: list[str] = []

    def open_at(self, global_pos: QPoint, actions: list[tuple[str, str]]) -> None:
        """Показывает попап в точке global_pos с 1–4 действиями (ключ, подпись).

        `_action_keys` — ровно ключи переданных действий. Лишние кнопки скрываются:
        они не должны занимать место и показывать старый текст. Ширина — из числа
        действий: 1 → 30 px, 2 → 70 px, 3 → 110 px, 4 → 150 px; высота —
        `ACTION_POPUP_HEIGHT`.
        """
        count = len(actions)
        if count < 1 or count > ACTION_BUTTON_MAX_COUNT:
            return  # defensive: попап на 1–4 кнопки
        for index in range(ACTION_BUTTON_MAX_COUNT):
            button = self._buttons[index]
            if index < count:
                _key, label = actions[index]
                button.setText(label)
                button.setToolTip(label)
                button.show()
            else:
                button.hide()
        self._action_keys = [key for key, _label in actions]
        width = count * ACTION_BUTTON_SIZE + (count - 1) * ACTION_BUTTON_SPACING
        # размер обязан быть задан ДО клампа: clamp_popup_position читает width()/height()
        self.setFixedSize(width, ACTION_POPUP_HEIGHT)
        x = global_pos.x() + ACTION_POPUP_CURSOR_OFFSET
        y = global_pos.y() + ACTION_POPUP_CURSOR_OFFSET
        clamp_popup_position(self, x, y, anchor=global_pos)
        self.show()
        self.raise_()

    def _on_button_clicked(self, index: int) -> None:
        """Клик кнопки: закрыть попап, затем эмитить ключ (список успеет измениться)."""
        key = self._action_keys[index] if 0 <= index < len(self._action_keys) else ""
        self.close()
        if key:
            self.actionTriggered.emit(key)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)
