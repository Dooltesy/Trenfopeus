"""Popup-окна тегов: список «поиск по тегам» и форма добавления/редактирования."""

from PyQt6.QtCore import QPoint, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollBar,
    QVBoxLayout,
    QWidget,
)

from app.color_picker_popup import ColorPickerPopup
from app.localization import language_signals, tr
from app.storage import Library
from app.tag_row import TagButton
from app.tags_storage import (
    DEFAULT_TAG_BG_COLOR,
    DEFAULT_TAG_TEXT_COLOR,
    TagRecord,
    TagsStore,
)
from app.popup_geometry import clamp_popup_position
from app.popup_navigation import PopupNavigator


ROW_BUTTON_SIZE = 30  # размер кнопки-якоря в строках списка треков
COLOR_SWATCH_SIZE = 20

class TagsPopup(QWidget):
    """Окно «поиск по тегам»: список с кнопками удаления и двойным кликом-редактированием; закрывается кликом вне (Qt.Popup)."""

    tagsChanged = pyqtSignal()
    # тег удалён глобально: имя тега; ссылки у треков уже вычищены в library.json
    tagDeleted = pyqtSignal(str)
    # тег переименован: (старое имя, новое имя). TagsStore переименовывает только tags.json,
    # ссылки у треков в library.json переписаны здесь же через Library.rename_tag_in_all
    tagRenamed = pyqtSignal(str, str)

    _title_key = "tags_popup.title.list"

    def __init__(
        self,
        library: Library,
        tags_store: TagsStore,
        parent=None,
        title: str | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._library = library
        self._tags_store = tags_store
        # Явный заголовок (если передан) показывается как есть; иначе — ключ tr().
        self._explicit_title = title
        self.setObjectName("tagsPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(230, 445)
        # Отложенное восстановление вертикального скролла списка тегов: clear() обнуляет
        # диапазон, поэтому значение возвращается после пересчёта layout (singleShot(0)).
        # pending защищает от серии быстрых пересборок (вторая не прочитает уже
        # сброшенный 0), generation отсекает устаревшие таймеры — приём как в settings_window.
        self._list_scroll_pending: int | None = None
        self._list_scroll_generation: int = 0

        self._add_popup = TagFormPopup(tags_store, parent=self)
        # preserve_scroll=True: добавление/переименование тега не должно сбрасывать список
        # в начало; новый тег вставляется в конец хранилища, скролл остаётся на месте.
        self._add_popup.tagAdded.connect(
            lambda _name: self.populate(preserve_scroll=True)
        )
        self._edit_form = TagFormPopup(tags_store, parent=self)
        # не lambda: при успешном переименовании TagsStore уже переименовал tags.json,
        # а каскад по библиотеке (ссылки тегов у треков) выполняет _on_tag_renamed
        self._edit_form.tagRenamed.connect(self._on_tag_renamed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_label = QLabel("")
        title_label.setObjectName("tagsPopupTitle")
        self._title_label = title_label
        title_row.addWidget(title_label)
        title_row.addStretch(1)
        close_button = QPushButton("✕")
        close_button.setObjectName("tagsPopupCloseButton")
        close_button.setFixedSize(30, 30)
        close_button.setFlat(True)
        close_button.clicked.connect(self.close)
        title_row.addWidget(close_button)
        self._close_button = close_button
        layout.addLayout(title_row)

        self.tag_list = QListWidget()
        self.tag_list.setObjectName("tagsPopupList")
        self.tag_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tag_list.itemDoubleClicked.connect(self._open_edit_popup)
        scrollbar = QScrollBar(Qt.Orientation.Vertical)
        scrollbar.setObjectName("tagsPopupScrollBar")
        self.tag_list.setVerticalScrollBar(scrollbar)
        self.tag_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.tag_list)

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.addStretch(1)
        self._add_new_button = QPushButton("")
        self._add_new_button.setObjectName("addTagButton")
        self._add_new_button.setFixedSize(30, 30)
        self._add_new_button.setToolTip(tr("tags_popup.add_tooltip"))
        self._add_new_button.clicked.connect(self._open_add_popup)
        bottom_row.addWidget(self._add_new_button)
        bottom_row.addSpacing(15)
        layout.addLayout(bottom_row)
        # шаг 137: клавиатурная навигация по кнопкам строк/закрытия/добавления
        self._popup_navigator = PopupNavigator(
            host=self,
            on_cancel=self.close,
            candidate_provider=self._nav_candidates,
            allow_mouse_transparent=True,
        )
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def _nav_candidates(self) -> list[QWidget]:
        """Реальные кнопки попапа: закрытие, кнопки строк списка, добавление."""
        result: list[QWidget] = [self._close_button]
        for row in range(self.tag_list.count()):
            item = self.tag_list.item(row)
            if item is None:
                continue
            row_widget = self.tag_list.itemWidget(item)
            if row_widget is not None:
                result.extend(row_widget.findChildren(QAbstractButton))
        result.append(self._add_new_button)
        return result

    def _reset_navigation_selection(self) -> None:
        """Сбрасывает выбор навигатора после пересборки списка."""
        navigator = getattr(self, "_popup_navigator", None)
        if navigator is not None:
            navigator.clear_selection()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._popup_navigator.reload_bindings()
        self._popup_navigator.attach()

    def hideEvent(self, event: QHideEvent) -> None:
        self._popup_navigator.detach()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._popup_navigator.detach()
        super().closeEvent(event)

    def retranslate(self, *_args) -> None:
        """Обновляет заголовок и подсказку попапа под текущий язык."""
        self._title_label.setText(
            self._explicit_title
            if self._explicit_title is not None
            else tr(self._title_key)
        )
        self._add_new_button.setToolTip(tr("tags_popup.add_tooltip"))

    def _begin_list_rebuild(self, preserve_scroll: bool) -> int:
        """Готовит пересборку списка тегов и возвращает generation этой пересборки.

        preserve_scroll=True — снимает текущий скролл (только если предыдущее
        восстановление ещё не выполнено: иначе серия быстрых пересборок прочитала бы
        уже сброшенный clear() ноль). preserve_scroll=False — новое открытие окна:
        список начинается с начала, а старый pending/его таймер отменяются generation.
        """
        if preserve_scroll:
            if self._list_scroll_pending is None:
                self._list_scroll_pending = self.tag_list.verticalScrollBar().value()
        else:
            self._list_scroll_pending = None
        self._list_scroll_generation += 1
        return self._list_scroll_generation

    def _finish_list_rebuild(self, generation: int, preserve_scroll: bool) -> None:
        """Планирует восстановление скролла: сразу после clear() диапазон ещё нулевой."""
        if not preserve_scroll:
            return
        QTimer.singleShot(0, lambda gen=generation: self._restore_list_scroll(gen))

    def _restore_list_scroll(self, generation: int) -> None:
        """Возвращает вертикальный скролл списка тегов после пересборки (кламп по max)."""
        if generation != self._list_scroll_generation:
            return
        if self._list_scroll_pending is None:
            return
        scrollbar = self.tag_list.verticalScrollBar()
        scrollbar.setValue(min(self._list_scroll_pending, scrollbar.maximum()))
        self._list_scroll_pending = None

    def populate(self, preserve_scroll: bool = False) -> None:
        """Перестраивает список строк тегов из текущего содержимого хранилища.

        preserve_scroll=True — вернуть вертикальный скролл (добавление/удаление/
        переименование тега не должно отбрасывать список в начало). Новое открытие
        окна (open_below) вызывает populate() без аргумента — скролл с начала.
        """
        generation = self._begin_list_rebuild(preserve_scroll)
        self._reset_navigation_selection()
        self.tag_list.clear()
        for tag in self._tags_store.tags():
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 28))
            item.setData(Qt.ItemDataRole.UserRole, tag.name)
            
            # --- ВОТ ЭТИ ТРИ СТРОКИ БЫЛИ ПОТЕРЯНЫ ---
            row = QWidget()
            row.setObjectName("tagRow")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            # ----------------------------------------
            
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 2, 8, 2)
            row_layout.setSpacing(4)
            row_layout.addWidget(TagButton(tag, draggable=False))
            row_layout.addStretch(1)
            
            delete_button = QPushButton("✕")
            delete_button.setObjectName("tagDeleteButton")
            delete_button.setFixedSize(15, 15)
            delete_button.setFlat(True)
            # захват имени через аргумент по умолчанию, иначе все кнопки удалят последний тег
            delete_button.clicked.connect(lambda checked=False, tag_name=tag.name: self._remove_tag(tag_name))
            row_layout.addWidget(delete_button)
            
            self.tag_list.addItem(item)
            self.tag_list.setItemWidget(item, row)
        self.tagsChanged.emit()
        self._finish_list_rebuild(generation, preserve_scroll)

    def _on_tag_renamed(self, old_name: str, new_name: str) -> None:
        """Тег переименован в TagsStore: переписать ссылки в библиотеке и обновить список.

        TagsStore отвечает только за tags.json; имена у треков, ручные позиции
        (tag_positions) и _manual_sort переносит Library.rename_tag_in_all — один save.
        populate() сам эмитит tagsChanged (панель пересоберёт кнопки тегов, список и чипы
        now playing), после чего tagRenamed сообщает панели про смену имени вкладки.
        """
        self._library.rename_tag_in_all(old_name, new_name)
        self.populate(preserve_scroll=True)
        self.tagRenamed.emit(old_name, new_name)

    def _remove_tag(self, name: str) -> None:
        """Каскадное удаление тега: сначала ссылки у всех треков (одним save), затем сам тег."""
        changed_ids = self._library.remove_tag_from_all(name)
        removed = self._tags_store.remove_tag(name)
        self.populate(preserve_scroll=True)  # удаление тега не сбрасывает список в начало
        if changed_ids or removed:
            self.tagDeleted.emit(name)

    def _open_add_popup(self) -> None:
        button_top = self._add_new_button.mapToGlobal(QPoint(0, 0)).y()
        clamp_popup_position(
            self._add_popup, self.x(), button_top - self._add_popup.height()
        )
        self._add_popup.show()


    def _open_edit_popup(self, item: QListWidgetItem) -> None:
        name = item.data(Qt.ItemDataRole.UserRole)
        if name is None:
            return
        self._edit_form.start_edit(name)
        clamp_popup_position(
            self._edit_form,
            self.x(),
            self.y() + (self.height() - self._edit_form.height()) // 2,
        )
        self._edit_form.show()


    def open_below(self, button: QWidget) -> None:
        self.populate()
        g = button.mapToGlobal(QPoint(0, 0))
        clamp_popup_position(
            self, g.x() + button.width() - self.width(), g.y() + button.height()
        )
        self.show()



class TagFormPopup(QWidget):
    """Форма тега: «Добавить тег» либо (после start_edit) «Редактировать тег»; при дубле остаётся открытой."""

    tagAdded = pyqtSignal(str)
    tagRenamed = pyqtSignal(str, str)

    def __init__(self, tags_store: TagsStore, parent=None, editing_name: str | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._tags_store = tags_store
        self._editing_name = editing_name
        self._editing_tag: TagRecord | None = None
        self._text_color = DEFAULT_TAG_TEXT_COLOR
        self._bg_color = DEFAULT_TAG_BG_COLOR
        self._color_target: str | None = None
        self.setObjectName("addTagPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(230, 230)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        self._title_label = QLabel(tr("tags_popup.form.add_title"))
        self._title_label.setObjectName("addTagTitle")
        title_row.addWidget(self._title_label)
        title_row.addStretch(1)
        close_button = QPushButton("✕")
        close_button.setObjectName("addTagCloseButton")
        close_button.setFixedSize(30, 30)
        close_button.setFlat(True)
        close_button.clicked.connect(self.close)
        title_row.addWidget(close_button)
        self._close_button = close_button
        layout.addLayout(title_row)

        self.tagNameInput = QLineEdit()
        self.tagNameInput.setObjectName("tagNameInput")
        self.tagNameInput.setPlaceholderText(tr("tags_popup.form.name_placeholder"))
        self.tagNameInput.returnPressed.connect(self._on_confirm)
        layout.addWidget(self.tagNameInput)

        text_color_row = QHBoxLayout()
        text_color_row.setContentsMargins(0, 0, 0, 0)
        self._text_color_label = QLabel(tr("tags_popup.form.text_color"))
        self._text_color_label.setObjectName("tagColorLabel")
        text_color_row.addWidget(self._text_color_label)
        text_color_row.addStretch(1)
        self._text_color_swatch = QPushButton("")
        self._text_color_swatch.setObjectName("tagColorSwatch")
        self._text_color_swatch.setFixedSize(COLOR_SWATCH_SIZE, COLOR_SWATCH_SIZE)
        self._text_color_swatch.setFlat(True)
        self._text_color_swatch.clicked.connect(self._on_color_swatch_clicked)
        text_color_row.addWidget(self._text_color_swatch)
        layout.addLayout(text_color_row)

        bg_color_row = QHBoxLayout()
        bg_color_row.setContentsMargins(0, 0, 0, 0)
        self._bg_color_label = QLabel(tr("tags_popup.form.bg_color"))
        self._bg_color_label.setObjectName("tagColorLabel")
        bg_color_row.addWidget(self._bg_color_label)
        bg_color_row.addStretch(1)
        self._bg_color_swatch = QPushButton("")
        self._bg_color_swatch.setObjectName("tagColorSwatch")
        self._bg_color_swatch.setFixedSize(COLOR_SWATCH_SIZE, COLOR_SWATCH_SIZE)
        self._bg_color_swatch.setFlat(True)
        self._bg_color_swatch.clicked.connect(self._on_color_swatch_clicked)
        bg_color_row.addWidget(self._bg_color_swatch)
        layout.addLayout(bg_color_row)

        confirm_row = QHBoxLayout()
        confirm_row.setContentsMargins(0, 0, 0, 0)
        confirm_row.addStretch(1)
        self._confirm_button = QPushButton(tr("tags_popup.form.confirm_add"))
        self._confirm_button.setObjectName("tagConfirmButton")
        self._confirm_button.setFixedSize(30, 30)
        self._confirm_button.clicked.connect(self._on_confirm)
        confirm_row.addWidget(self._confirm_button)
        layout.addLayout(confirm_row)
        self._picker_popup = ColorPickerPopup(self.window())
        self._picker_popup.colorSelected.connect(self._on_picker_color_selected)
        # шаг 137: поле ввода, свотчи, подтверждение и закрытие — кандидаты
        self._popup_navigator = PopupNavigator(
            host=self,
            on_cancel=self.close,
            candidate_provider=self._nav_candidates,
        )
        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def _nav_candidates(self) -> list[QWidget]:
        """Кандидаты формы: поле имени, свотчи, подтверждение, закрытие."""
        return [
            self.tagNameInput,
            self._text_color_swatch,
            self._bg_color_swatch,
            self._confirm_button,
            self._close_button,
        ]

    def retranslate(self, *_args) -> None:
        """Обновляет тексты формы по текущему языку и режиму (add/edit).

        Введённый текст, цвета, режим и фокус не меняются.
        """
        editing = self._editing_name is not None
        self._title_label.setText(
            tr("tags_popup.form.edit_title")
            if editing
            else tr("tags_popup.form.add_title")
        )
        self._confirm_button.setText(
            tr("tags_popup.form.confirm_save")
            if editing
            else tr("tags_popup.form.confirm_add")
        )
        self.tagNameInput.setPlaceholderText(
            tr("tags_popup.form.name_placeholder")
        )
        self._text_color_label.setText(tr("tags_popup.form.text_color"))
        self._bg_color_label.setText(tr("tags_popup.form.bg_color"))

    def start_edit(self, name: str) -> None:
        """Переключает форму в режим редактирования тега name."""
        self._editing_name = name
        self._editing_tag = None
        for tag in self._tags_store.tags():
            if tag.name == name:
                self._editing_tag = tag
                break
        if self._editing_tag is not None:
            self._text_color = self._editing_tag.text_color
            self._bg_color = self._editing_tag.bg_color
        else:
            self._text_color = DEFAULT_TAG_TEXT_COLOR
            self._bg_color = DEFAULT_TAG_BG_COLOR
        self.retranslate()
        self.tagNameInput.setText(name)
        self.tagNameInput.selectAll()
        self._refresh_color_swatches()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._editing_name is None:
            # форму могут открыть снова после редактирования — сброс в режим добавления
            self._editing_tag = None
            self._text_color = DEFAULT_TAG_TEXT_COLOR
            self._bg_color = DEFAULT_TAG_BG_COLOR
            self.retranslate()
            self.tagNameInput.clear()
            self._refresh_color_swatches()
        self.tagNameInput.setFocus()
        self._popup_navigator.reload_bindings()
        self._popup_navigator.attach()
        self._popup_navigator.select_widget(self.tagNameInput)

    def hideEvent(self, event: QHideEvent) -> None:
        self._popup_navigator.detach()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._popup_navigator.detach()
        super().closeEvent(event)

    def _refresh_color_swatches(self) -> None:
        # Стиль задаётся inline, чтобы при будущем редактировании цветов перекрашивать
        # свотч одной строкой; QSS-границу не добавляем — фон @cS-backElements
        # достаточно контрастен.
        self._text_color_swatch.setStyleSheet(f"background-color: {self._text_color};")
        self._bg_color_swatch.setStyleSheet(f"background-color: {self._bg_color};")

    def _on_color_swatch_clicked(self) -> None:
        sender = self.sender()
        if sender is self._text_color_swatch:
            self._color_target = "text"
            current = self._text_color
            anchor_widget = self._text_color_swatch
        elif sender is self._bg_color_swatch:
            self._color_target = "bg"
            current = self._bg_color
            anchor_widget = self._bg_color_swatch
        else:
            return
        self._picker_popup.set_color(current)
        anchor = anchor_widget.mapToGlobal(QPoint(0, 0))
        clamp_popup_position(
            self._picker_popup,
            anchor.x(),
            anchor.y() + anchor_widget.height() + 4,
            anchor=anchor,
        )
        self._picker_popup.show()

    def _on_picker_color_selected(self, hex_color: str) -> None:
        if self._color_target == "text":
            self._text_color = hex_color
            self._text_color_swatch.setStyleSheet(f"background-color: {hex_color};")
        elif self._color_target == "bg":
            self._bg_color = hex_color
            self._bg_color_swatch.setStyleSheet(f"background-color: {hex_color};")

    def _on_confirm(self) -> None:
        name = self.tagNameInput.text().strip()
        if not name:
            return
        if self._editing_name is None:
            if self._tags_store.add_tag(name, self._text_color, self._bg_color):
                self.tagAdded.emit(name)
                self.close()
        else:
            if self._editing_tag is not None and (
                self._text_color != self._editing_tag.text_color
                or self._bg_color != self._editing_tag.bg_color
            ):
                self._tags_store.set_tag_colors(
                    self._editing_name, self._text_color, self._bg_color
                )
            if self._tags_store.rename_tag(self._editing_name, name):
                self.tagRenamed.emit(self._editing_name, name)
                self.close()




class TrackTagsPopup(TagsPopup):
    """Окно тегов трека: список «поиск по тегам» с чекбоксами назначения тегов треку.

    Наследник переопределяет только populate; _remove_tag, _open_add_popup, _open_edit_popup,
    геометрия, objectName tagsPopup и сигнал tagsChanged наследуются как есть — унаследованные
    методы вызывают self.populate(), который диспатчится в переопределение.
    Открытие — только open_at(track_id, глобальная точка клика) / open_for_many (мультивыбор).
    """

    # id трека: теги РЕАЛЬНО изменились (не открытие окна) — UI пересобирает чипы
    trackTagsChanged = pyqtSignal(str)
    # список затронутых id: теги РЕАЛЬНО изменились в мульти-режиме
    multiTrackTagsChanged = pyqtSignal(list)

    _title_key = "tags_popup.title.track_tags"

    def __init__(self, library: Library, tags_store: TagsStore, parent=None) -> None:
        super().__init__(library, tags_store, parent)
        self._track_id: str | None = None       # одиночный режим
        self._track_ids: list[str] | None = None  # мульти-режим; None — одиночный

    def populate(self, preserve_scroll: bool = False) -> None:
        """Перестраивает список тегов с чекбоксами.

        Одиночный режим (_track_ids is None): чекбокс отмечен, если тег входит в track.tags.
        Мульти-режим: ВСЕ чекбоксы сняты — не показываем состояние «есть хотя бы у одного»;
        пользователь ставит/снимает галочку — тег применяется ко ВСЕМ выделенным трекам.

        preserve_scroll=True — пересборка после добавления/удаления/переименования тега:
        вертикальный скролл сохраняется. open_at/open_for_many зовут populate() без
        аргумента — новое открытие окна начинается с начала списка.
        """
        generation = self._begin_list_rebuild(preserve_scroll)
        self._reset_navigation_selection()
        if self._track_ids is not None:
            force_unchecked = True
            track_tags: list[str] = []
        else:
            force_unchecked = False
            track = self._library.get(self._track_id) if self._track_id is not None else None
            track_tags = track.tags if track is not None else []
        self.tag_list.clear()
        for tag in self._tags_store.tags():
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 28))
            item.setData(Qt.ItemDataRole.UserRole, tag.name)

            row = QWidget()
            row.setObjectName("tagRow")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 2, 8, 2)
            row_layout.setSpacing(4)

            checkbox = QCheckBox()
            checkbox.setObjectName("tagCheckBox")
            # СТРОГО ДО connect: setChecked до подписки, иначе populate сам запишет теги
            if force_unchecked:
                checkbox.setChecked(False)
            else:
                checkbox.setChecked(tag.name in track_tags)
            checkbox.toggled.connect(
                lambda checked, tag_name=tag.name: self._on_track_tag_toggled(tag_name, checked)
            )
            row_layout.addWidget(checkbox)

            row_layout.addWidget(TagButton(tag, draggable=False))
            row_layout.addStretch(1)

            delete_button = QPushButton("✕")
            delete_button.setObjectName("tagDeleteButton")
            delete_button.setFixedSize(15, 15)
            delete_button.setFlat(True)
            delete_button.clicked.connect(
                lambda checked=False, tag_name=tag.name: self._remove_tag(tag_name)
            )
            row_layout.addWidget(delete_button)

            self.tag_list.addItem(item)  # строго ДО setItemWidget
            self.tag_list.setItemWidget(item, row)
        self.tagsChanged.emit()
        self._finish_list_rebuild(generation, preserve_scroll)



    def _on_track_tag_toggled(self, tag_name: str, checked: bool) -> None:
        """Назначает/снимает тег у трека (одиночный режим) или у набора треков (мульти).
        Идемпотентность: если у конкретного трека тег уже в нужном состоянии —
        set_tags не вызывается, save() не пишется. Архивные треки пропускаются (инвариант 14)."""
        if self._track_ids is not None:
            changed_ids: list[str] = []
            for tid in self._track_ids:
                track = self._library.get(tid)
                if track is None or track.section != "all":
                    continue
                if checked and tag_name not in track.tags:
                    self._library.set_tags(tid, track.tags + [tag_name])
                    changed_ids.append(tid)
                elif not checked and tag_name in track.tags:
                    self._library.set_tags(tid, [t for t in track.tags if t != tag_name])
                    changed_ids.append(tid)
            if changed_ids:
                self.multiTrackTagsChanged.emit(changed_ids)
            return
        # одиночный режим — существующее поведение
        if self._track_id is None:
            return
        track = self._library.get(self._track_id)
        if track is None:
            self.close()
            return
        if track.section != "all":
            return
        if checked and tag_name not in track.tags:
            self._library.set_tags(track.id, track.tags + [tag_name])
        elif not checked and tag_name in track.tags:
            self._library.set_tags(track.id, [t for t in track.tags if t != tag_name])
        else:
            return
        self.trackTagsChanged.emit(track.id)


    def open_at(self, track_id: str, anchor_global: QPoint) -> None:
        """Привязывает окно к треку и показывает его ПОД точкой клика (по X — от точки
        вправо), с клампом в пределах экрана."""
        if self._library.get(track_id) is None:
            return
        self._track_ids = None
        self._track_id = track_id
        self.populate()
        clamp_popup_position(
            self,
            anchor_global.x(),
            anchor_global.y() + ROW_BUTTON_SIZE,
        )
        self.show()


    def open_for_many(self, track_ids: list[str], anchor_global: QPoint) -> None:
        """Открывает окно для набора треков: чекбоксы стартуют ВСЕ снятыми
        (не показываем «есть хотя бы у одного»). Позиционируется как open_at;
        кламп гарантирует, что попап 230×445 не окажется за краем экрана."""
        if not track_ids:
            return
        self._track_id = None
        self._track_ids = list(track_ids)
        self.populate()
        clamp_popup_position(
            self,
            anchor_global.x() + ROW_BUTTON_SIZE - self.width(),
            anchor_global.y() + ROW_BUTTON_SIZE,
        )
        self.show()