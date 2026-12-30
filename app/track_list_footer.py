"""Нижняя полоса списка треков: число/счётчик выделения, batch-кнопки и суммарная длительность."""

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtGui import QCursor, QResizeEvent, QShowEvent
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from app.localization import language_signals, tr
from app.now_playing import format_timecode
from app.right_click_button import RightClickButton
from app.tooltips import InstantTooltipPopup

TRACK_LIST_FOOTER_HEIGHT = 50
TRACK_COUNT_BUTTON_SIZE = 30
FOOTER_ACTION_BUTTON_SIZE = 30
FOOTER_ACTION_BUTTON_SPACING = 6
# Статус-блок (текст «N отсутствующих, ...») стоит на 10 px правее кнопки количества
# или последней видимой batch-кнопки.
FOOTER_STATUS_GAP = 10
# Текст статуса «пропадает» за 10 px до метки длительности — обычный клиппинг QLabel.
FOOTER_STATUS_DURATION_GAP = 10


class TrackListFooter(QWidget):
    """«Тупая» полоса отображения под списком: счётчик, 4 batch-кнопки и сумма duration_ms.

    Собственного состояния о списке не хранит и данных не читает: панель присылает
    готовые агрегаты через set_summary() и состояние выделения через set_selection_state().
    Кнопка-счётчик — тумблер «выделить всё / снять всё»: клик эмитит selectAllToggled,
    решение принимает TrackListWidget.toggle_select_all().
    """

    # клик по счётчику: выделить всё / снять всё (тумблер)
    selectAllToggled = pyqtSignal()
    # «В Очередь»: выбранные треки — в конец Queue одним save() (режимы default/archive)
    addQueueRequested = pyqtSignal()
    # ПКМ по той же кнопке вне Queue: выбранные треки — сразу после активной записи
    addQueueNextRequested = pyqtSignal()
    # «Из Очереди»: удалить выделенные строки Queue (режим queue)
    removeQueueRequested = pyqtSignal()
    # ПКМ по той же кнопке в Queue: переместить выделенные строки сразу после активной
    moveQueueNextRequested = pyqtSignal()
    # «Редактировать Теги»: открыть batch-редактор тегов для выбранных треков
    editTagsRequested = pyqtSignal()
    # «Скрыть»: выставить hidden=True выбранным трекам (режимы default/queue)
    hideRequested = pyqtSignal()
    # «Удалить»: удалить выделенные треки из библиотеки (режим archive)
    deleteRequested = pyqtSignal()
    # «В Архив»: перенести выбранные треки в Архив одним save()
    archiveRequested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("trackListFooter")
        # без атрибута QSS-фон #trackListFooter не закрасится (наследник QWidget)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(TRACK_LIST_FOOTER_HEIGHT)
        # последняя база из set_summary: нужна, чтобы вернуть длительность при снятии выделения
        self._total_duration_ms = 0
        # Режим вкладки задаёт панель через set_view_mode: "default" | "queue" | "archive".
        # От него зависят действия/подписи первых двух batch-кнопок (матрица — §5 карты).
        self._view_mode = "default"
        # состояние тумблеров из последнего set_selection_state (для _apply_action_labels)
        self._all_hidden = False
        self._all_archived = False
        # Миниплеер (шаг 78): в mini из четырёх batch-кнопок видна только «В Очередь»
        self._mini_mode: bool = False
        # число выделенных строк из последнего set_selection_state (видимость кнопок)
        self._selected_count: int = 0

        # счётчик: без выделения — число строк, с выделением — число выбранных
        self.count_button = QPushButton("0")
        self.count_button.setObjectName("trackCountButton")
        self.count_button.setFixedSize(TRACK_COUNT_BUTTON_SIZE, TRACK_COUNT_BUTTON_SIZE)
        self.count_button.setToolTip(tr("footer.tooltip.select_all"))
        self.count_button.clicked.connect(
            lambda checked=False: self.selectAllToggled.emit()
        )

        # 4 batch-кнопки 30×30; изначально скрыты — показываются только при непустом выделении.
        # В 30×30 длинные подписи Qt обрезает, поэтому короткие метки: +, T, H/U, A/R.
        # Переключаемые состояния H/U и A/R выставляет set_selection_state.
        self.add_queue_button = RightClickButton("+")
        self.add_queue_button.setObjectName("footerAddQueueButton")
        self.add_queue_button.setFixedSize(FOOTER_ACTION_BUTTON_SIZE, FOOTER_ACTION_BUTTON_SIZE)
        self.add_queue_button.setToolTip(tr("footer.tooltip.add_queue"))
        self.add_queue_button.clicked.connect(self._on_add_queue_clicked)
        # ПКМ — второе действие той же кнопки: вне Queue добавление после активного,
        # в Queue — перемещение выделенных строк после активного (решает _view_mode)
        self.add_queue_button.rightClicked.connect(self._on_add_queue_right_clicked)
        self.add_queue_button.hide()

        self.edit_tags_button = QPushButton("T")
        self.edit_tags_button.setObjectName("footerEditTagsButton")
        self.edit_tags_button.setFixedSize(FOOTER_ACTION_BUTTON_SIZE, FOOTER_ACTION_BUTTON_SIZE)
        self.edit_tags_button.setToolTip(tr("footer.tooltip.edit_tags"))
        self.edit_tags_button.clicked.connect(
            lambda checked=False: self.editTagsRequested.emit()
        )
        self.edit_tags_button.hide()

        self.hide_button = QPushButton("H")
        self.hide_button.setObjectName("footerHideButton")
        self.hide_button.setFixedSize(FOOTER_ACTION_BUTTON_SIZE, FOOTER_ACTION_BUTTON_SIZE)
        self.hide_button.setToolTip(tr("footer.tooltip.hide"))
        self.hide_button.clicked.connect(self._on_hide_clicked)
        self.hide_button.hide()

        self.archive_button = QPushButton("A")
        self.archive_button.setObjectName("footerArchiveButton")
        self.archive_button.setFixedSize(FOOTER_ACTION_BUTTON_SIZE, FOOTER_ACTION_BUTTON_SIZE)
        self.archive_button.setToolTip(tr("footer.tooltip.archive"))
        self.archive_button.clicked.connect(
            lambda checked=False: self.archiveRequested.emit()
        )
        self.archive_button.hide()

        self.total_duration_label = QLabel("0:00")
        self.total_duration_label.setObjectName("trackTotalDurationLabel")
        self.total_duration_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        # Статус-блок: текст и подсказку формирует панель, футер держит только геометрию.
        # Родитель — футер, в footer_layout НЕ входит ни одним item: позиция и ширина
        # считаются вручную (привязка к кнопкам и обрезка у длительности — геометрия).
        # Создаётся после batch-кнопок — сверху по z-порядку; кнопки всё равно поднимаются.
        self.status_label = QLabel("", self)
        self.status_label.setObjectName("trackListFooterStatus")
        self.status_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        # WA_TransparentForMouseEvents не ставим: подсказка статуса должна работать.
        self.status_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False
        )
        # WA_StyledBackground тоже не ставим: пустая метка не должна ничего закрашивать.
        # Подсказка со списком номеров — СВОЙ мгновенный попап (как таймкод), а не
        # системный QToolTip: тот появляется с задержкой Windows.
        self._status_tooltip_text = ""
        self._status_tooltip = InstantTooltipPopup(self)
        self.status_label.setMouseTracking(True)
        self.status_label.installEventFilter(self)

        footer_layout = QHBoxLayout(self)
        footer_layout.setContentsMargins(12, 0, 10, 0)
        footer_layout.setSpacing(0)
        footer_layout.addWidget(
            self.count_button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        footer_layout.addSpacing(FOOTER_ACTION_BUTTON_SPACING)
        footer_layout.addWidget(
            self.add_queue_button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        footer_layout.addSpacing(FOOTER_ACTION_BUTTON_SPACING)
        footer_layout.addWidget(
            self.edit_tags_button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        footer_layout.addSpacing(FOOTER_ACTION_BUTTON_SPACING)
        footer_layout.addWidget(
            self.hide_button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        footer_layout.addSpacing(FOOTER_ACTION_BUTTON_SPACING)
        footer_layout.addWidget(
            self.archive_button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        footer_layout.addStretch(1)
        footer_layout.addWidget(
            self.total_duration_label, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        # начальные тексты/подсказки — из того же метода, что и все дальнейшие изменения
        self._apply_action_labels()
        # Живое переключение языка: тултипы по текущему режиму/состоянию, без смены
        # видимости, подписей-глифов и режима.
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def retranslate(self, *_args) -> None:
        """Обновляет переводимые тултипы футера на текущем языке."""
        self.count_button.setToolTip(tr("footer.tooltip.select_all"))
        self._apply_action_labels()

    def set_mini_mode(self, enabled: bool) -> None:
        """Режим Миниплеера (шаг 78): из batch-кнопок остаётся только «В Очередь».

        Счётчик, суммарная длительность, статус-блок и ПКМ-режимы первой кнопки
        (+/− в Queue) сохраняются. Видимость пересчитывается сразу, без ожидания
        следующего выделения.
        """
        self._mini_mode = bool(enabled)
        self._apply_action_visibility()
        self.apply_status_geometry()

    def _apply_action_visibility(self) -> None:
        """Единственная точка видимости четырёх batch-кнопок.

        selected_count == 0 — скрыты все; в mini при непустом выделении видна только
        первая кнопка («В Очередь»), остальные три скрыты; в обычном режиме — все.
        """
        action_buttons = (
            self.add_queue_button,
            self.edit_tags_button,
            self.hide_button,
            self.archive_button,
        )
        if self._selected_count <= 0:
            for button in action_buttons:
                button.hide()
            self.apply_status_geometry()
            return
        if self._mini_mode:
            self.add_queue_button.show()
            self.edit_tags_button.hide()
            self.hide_button.hide()
            self.archive_button.hide()
        else:
            for button in action_buttons:
                button.show()
        self.apply_status_geometry()

    def set_view_mode(self, mode: str) -> None:
        """Режим открытой вкладки: "queue"/"archive" (иначе — "default").

        Меняет ТОЛЬКО действия/подписи первых двух batch-кнопок; видимость, счётчик
        и длительность остаются за set_selection_state/set_summary.
        """
        self._view_mode = mode if mode in ("queue", "archive") else "default"
        self._apply_action_labels()

    def _apply_action_labels(self) -> None:
        """Единственная точка установки текстов/подсказок 4 batch-кнопок.

        30×30 не вмещает полные названия, поэтому живут короткие подписи, а полный текст —
        в tooltip:
        - первая кнопка: "−" (убрать выделенные строки) в Queue, иначе "+" (в очередь);
        - вторая: "X" (удалить из программы) в Архиве, иначе "U"/"H" по _all_hidden;
        - третья: "T" (редактор тегов) — неизменна;
        - четвёртая: "R"/"A" по _all_archived.
        """
        if self._view_mode == "queue":
            self.add_queue_button.setText("-")
            self.add_queue_button.setToolTip(tr("footer.action.remove_queue"))
        else:
            self.add_queue_button.setText("+")
            self.add_queue_button.setToolTip(tr("footer.action.add_queue_next"))
        if self._view_mode == "archive":
            self.hide_button.setText("X")
            self.hide_button.setToolTip(tr("footer.action.delete"))
        else:
            self.hide_button.setText("U" if self._all_hidden else "H")
            self.hide_button.setToolTip(tr("footer.action.hide"))
        self.edit_tags_button.setText("T")
        self.edit_tags_button.setToolTip(tr("footer.action.edit_tags"))
        self.archive_button.setText("R" if self._all_archived else "A")
        self.archive_button.setToolTip(tr("footer.action.archive"))

    def _on_add_queue_clicked(self, checked: bool = False) -> None:
        """Первая batch-кнопка: в Queue — пакетно убрать строки, иначе — в конец очереди."""
        if self._view_mode == "queue":
            self.removeQueueRequested.emit()
        else:
            self.addQueueRequested.emit()

    def _on_add_queue_right_clicked(self) -> None:
        """ПКМ по первой batch-кнопке: в Queue — перенос строк после активной, иначе —
        добавление выбранных сразу после активной. Состав и решение — за MainWindow."""
        if self._view_mode == "queue":
            self.moveQueueNextRequested.emit()
        else:
            self.addQueueNextRequested.emit()

    def _on_hide_clicked(self, checked: bool = False) -> None:
        """Вторая batch-кнопка: в Архиве — удалить из библиотеки, иначе — скрыть/показать."""
        if self._view_mode == "archive":
            self.deleteRequested.emit()
        else:
            self.hideRequested.emit()

    def set_summary(self, count: int, total_duration_ms: int) -> None:
        """Показывает число строк и сумму их длительностей (значения без выделения).
        Дополнительно запоминает базу в _total_duration_ms — её восстановит
        set_selection_state(selected_count=0) при снятии выделения."""
        count = max(0, int(count))
        total_duration_ms = max(0, int(total_duration_ms))
        self._total_duration_ms = total_duration_ms
        self.count_button.setText(str(count))
        self.total_duration_label.setText(format_timecode(total_duration_ms))

    def set_status(self, text: str, tooltip: str = "") -> None:
        """Готовая строка статус-блока и подсказка; текст/числа формирует панель."""
        self._status_tooltip_text = tooltip
        self.status_label.setText(text)
        # Системную подсказку не используем; если она осталась от прошлых версий — чистим.
        self.status_label.setToolTip("")
        self.apply_status_geometry()
        # Текст обновился, пока курсор стоит над ним, — сразу перерисовываем попап.
        if self._status_tooltip.isVisible():
            if tooltip:
                self._status_tooltip.show_text(tooltip, QCursor.pos(), above=True)
            else:
                self._status_tooltip.hide_popup()

    def eventFilter(self, obj, event) -> bool:
        """Мгновенная подсказка статус-блока: Enter/Move показывают, Leave скрывает."""
        if obj is self.status_label:
            event_type = event.type()
            if event_type in (QEvent.Type.Enter, QEvent.Type.MouseMove):
                if self._status_tooltip_text:
                    self._status_tooltip.show_text(
                        self._status_tooltip_text, QCursor.pos(), above=True
                    )
            elif event_type == QEvent.Type.Leave:
                self._status_tooltip.hide_popup()
        return super().eventFilter(obj, event)

    def apply_status_geometry(self) -> None:
        """Единственная точка геометрии статус-блока (и z-порядка кнопок футера).

        layout.activate() обязателен: после show/hide batch-кнопок геометрия ещё не
        пересчитана, а нам нужны свежие координаты. isHidden(), а НЕ isVisible():
        isVisible() ложно, пока скрыт предок (до первого показа окна).
        """
        layout = self.layout()
        if layout is not None:
            layout.activate()
        left = self.count_button.geometry().right() + 1 + FOOTER_STATUS_GAP
        for button in (
            self.add_queue_button,
            self.edit_tags_button,
            self.hide_button,
            self.archive_button,
        ):
            if button.isHidden():
                continue
            left = max(left, button.geometry().right() + 1 + FOOTER_STATUS_GAP)
        right_limit = (
            self.total_duration_label.geometry().left() - FOOTER_STATUS_DURATION_GAP
        )
        width = max(0, right_limit - left)
        self.status_label.setGeometry(left, 0, width, self.height())
        # Статус-метка создана последней и лежит поверх кнопок: поднимаем кнопки и
        # метку длительности, чтобы клики/текст не перекрывались.
        self.count_button.raise_()
        for button in (
            self.add_queue_button,
            self.edit_tags_button,
            self.hide_button,
            self.archive_button,
        ):
            button.raise_()
        self.total_duration_label.raise_()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.apply_status_geometry()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        # при первом показе layout уже валиден — досчитываем геометрию статуса
        self.apply_status_geometry()

    def hideEvent(self, event) -> None:
        self._status_tooltip.hide_popup()
        super().hideEvent(event)

    def set_selection_state(
        self,
        selected_count: int,
        total_count: int,
        all_hidden: bool = False,
        all_archived: bool = False,
        selected_duration_ms: int = 0,
    ) -> None:
        """Состояние выделения: selected_count > 0 → счётчик показывает selected_count,
        batch-кнопки видны (в mini — только первая), trackTotalDurationLabel = сумма
        длительностей выделенных строк (selected_duration_ms); иначе — total_count,
        кнопки скрыты, trackTotalDurationLabel восстанавливается по последнему
        set_summary (self._total_duration_ms).

        all_hidden=True    → кнопка «U» (снять флаг), иначе «H».
        all_archived=True  → кнопка «R» (вернуть в All Tracks), иначе «A».
        Режим вкладки (queue/archive) учитывает _apply_action_labels().
        Видимость кнопок — `_apply_action_visibility`: в mini (шаг 78) при непустом
        выделении видна только первая кнопка, остальные скрыты."""
        selected_count = max(0, int(selected_count))
        total_count = max(0, int(total_count))
        selected_duration_ms = max(0, int(selected_duration_ms))
        self._all_hidden = bool(all_hidden)
        self._all_archived = bool(all_archived)
        self._selected_count = selected_count
        if selected_count > 0:
            self.count_button.setText(str(selected_count))
            self._apply_action_labels()
            self.total_duration_label.setText(format_timecode(selected_duration_ms))
        else:
            self.count_button.setText(str(total_count))
            self._apply_action_labels()
            self.total_duration_label.setText(format_timecode(self._total_duration_ms))
        # видимость кнопок — одна точка (обычный режим: все 4; mini: только первая)
        self._apply_action_visibility()