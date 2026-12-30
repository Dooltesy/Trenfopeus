"""Свой тайтл-бар безрамочного окна."""

import html

from PyQt6.QtCore import QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QMouseEvent, QResizeEvent
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget

from app.inline_edit import InlineEdit
from app.localization import language_signals, tr

# Высота шапки в px. Ей же равна высота кнопок окна: кнопки не должны выпирать
# за полосу. 30 px (было 24) — в шапке появилась кнопка «Настройки», и вместе с
# ней полоса читается как обычная панель инструментов.
TITLE_BAR_HEIGHT = 30

# Кастомное название плеера в шапке (шаг 73). PLAYER_NAME_GAP — зазор между версией
# и названием; COMFORT_WIDTH — сколько места нужно «Trenfopeus» + версии, чтобы
# оставить их на экране рядом с названием; MIN_WIDTH — минимум, при котором название
# вообще показывается; TEXT_MARGIN — запас справа под обрезку («…»);
# EDITOR_* — рамка inline-редактора правки названия.
PLAYER_NAME_GAP = 8
PLAYER_NAME_COMFORT_WIDTH = 160
PLAYER_NAME_MIN_WIDTH = 64
PLAYER_NAME_TEXT_MARGIN = 2
PLAYER_NAME_EDITOR_MIN_WIDTH = 120
PLAYER_NAME_EDITOR_VERTICAL_MARGIN = 2


class _PlayerNameLabel(QLabel):
    """Лейбл кастомного названия плеера: обрезка по ширине и двойной клик правки.

    Обычный QLabel здесь не годится: шапка перетаскивается системным move-loop по
    ЛЮБОМУ нажатию ЛКМ, поэтому события мыши лейбл потребляет сам — иначе
    startSystemMove увёл бы окно за мышью, а двойной клик до лейбла не дошёл бы.
    Текст хранится ПОЛНЫЙ (_full_text), а на экран выводится обрезанный по реальной
    ширине: длинный путь или длинное название не должны раздвигать шапку.
    """

    # двойной клик ЛКМ: начать правку названия (решение — TitleBar)
    doubleClicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text: str = ""
        # сжимаемость: при нехватке места ширина забирается ИМЕННО у названия,
        # кнопки шапки остаются со своими sizeHint/minimumWidth
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_full_text(self, text: str) -> None:
        """Запоминает полный текст и сразу применяет обрезку по текущей ширине."""
        self._full_text = str(text)
        # размер запроса места зависит от ПОЛНОГО текста — раскладку надо пересчитать
        self.updateGeometry()
        self._apply_elide()

    def sizeHint(self) -> QSize:
        """Ширина — по ПОЛНОМУ тексту (+ запас под обрезку), высота — штатная.

        Без этого sizeHint шёл бы за ОБРЕЗАННЫМ текстом, и получился бы цикл:
        layout выдал меньше → текст обрезан → sizeHint уменьшился → layout выдал ещё
        меньше, и имя «съёживалось» бы до одного многоточия. Запрос места от обрезки
        не зависит — поэтому раскладка стабильна и полный текст виден, когда место есть.
        """
        metrics = self.fontMetrics()
        width = max(
            metrics.horizontalAdvance(self._full_text),
            metrics.boundingRect(self._full_text).width(),
        )
        return QSize(
            max(0, width + PLAYER_NAME_TEXT_MARGIN), super().sizeHint().height()
        )

    def minimumSizeHint(self) -> QSize:
        """Минимальная ширина — 0: иначе лейбл не сжимается и «съедает» кнопки.

        У QLabel без переноса minimumSizeHint равен ширине полного текста, и даже
        Expanding не помог бы: при сужении окна лишнее место забралось бы у кнопок
        шапки. Высота остаётся штатной (одна строка).
        """
        return QSize(0, super().minimumSizeHint().height())

    # --- События ---

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """ЛКМ потребляется здесь: иначе она всплывёт в TitleBar и начнёт move-loop.

        super() на ЛКМ НЕ вызывается — событие всплыло бы до шапки, окно поехало бы
        за мышью, а двойной клик потерялся бы. Остальные кнопки — штатно.
        """
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Двойной клик ЛКМ просит правку названия; окно НЕ разворачивается."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        """При смене ширины пересчитывает обрезку полного текста."""
        super().resizeEvent(event)
        self._apply_elide()

    # --- Внутреннее ---

    def _apply_elide(self) -> None:
        """Обрезает полный текст по фактической ширине лейбла (ElideRight).

        setText вызывается ТОЛЬКО при отличии от текущего текста: иначе любое
        изменение текста дёргало бы updateGeometry и могло уйти в цикл ресайза.
        """
        available = max(0, self.width() - PLAYER_NAME_TEXT_MARGIN)
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, available
        )
        if elided != self.text():
            self.setText(elided)


class TitleBar(QWidget):
    """Полоса заголовка 30 px: текст, версия и кнопка обновления, ЧЕТЫРЕ кнопки действий
    («Pin», «Настройки», «Mini» и «PiP»), кнопки окна справа.

    Перетаскивание — системный move-loop (startSystemMove). Снап к краям и
    углам, системное превью, перенос на другой монитор и восстановление
    maximized-окна при перетаскивании делает Windows: у окна для этого есть
    WS_THICKFRAME (см. app/native_frame.py). Собственной геометрии и «доснапа»
    после отпускания мыши здесь НЕТ — они бы спорили с системным результатом.
    Двойной клик — сигнал разворота/восстановления для главного окна.

    Кнопка «Настройки» открывает отдельное окно настроек (app/settings_window.py),
    поэтому сама ничего не хранит — только эмитит settingsRequested().
    Кнопка «PiP» просит режим «картинка в картинке» (pictureInPictureRequested) и
    гасится, когда активного трека нет (set_pip_available).
    Кнопка «Mini» (шаг 78) просит Миниплеер (miniPlayerRequested) и доступна всегда:
    вход в компактный режим разрешён и без активного трека.
    Кнопка «Pin» — checkable-тумблер закрепления окна поверх остальных: она эмитит
    pinToggled(bool) новым состоянием (клик), а фактическое состояние окна живёт в
    MainWindow. Программная синхронизация — set_pinned() (setChecked сигнал не эмитит).

    Название плеера (шаг 73) — _PlayerNameLabel справа от версии. Текст задаёт
    MainWindow::_apply_player_name (кастомное название или абсолютный путь BASE_DIR);
    двойной клик по лейблу открывает InlineEdit прямо в шапке и после сохранения
    эмитит playerNameEdited(str). При нехватке ширины сначала прячутся «Trenfopeus» и
    версия, затем название — кнопки не сжимаются никогда (_update_text_priority).
    """

    minimizeRequested = pyqtSignal()
    maximizeToggleRequested = pyqtSignal()
    closeRequested = pyqtSignal()
    # клик по «Обновить»: решение и сеть — в app/updater.py через главное окно
    updateRequested = pyqtSignal()
    # клик по «Настройки»: окно настроек открывает панель треков (через главное окно)
    settingsRequested = pyqtSignal()
    # новое checked-состояние кнопки «Pin» (клик checkable-кнопки)
    pinToggled = pyqtSignal(bool)
    # клик по «PiP»: вход в режим «картинка в картинке» (режим живёт в MainWindow)
    pictureInPictureRequested = pyqtSignal()
    # клик по «Mini»: вход в компактный Миниплеер (режим живёт в MainWindow)
    miniPlayerRequested = pyqtSignal()
    # сохранённый текст названия плеера из inline-редактора шапки ("" = сброс названия)
    playerNameEdited = pyqtSignal(str)

    def __init__(self, title: str, version: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("titleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(TITLE_BAR_HEIGHT)
        # полный текст названия (лейбл показывает обрезанный вариант)
        self._player_name_full: str = ""
        # активный inline-редактор названия; None — правки нет
        self._name_editor: InlineEdit | None = None
        # версия запоминается: пустую версию правило приоритета не показывает никогда
        self._version_text: str = version
        # состояние для retranslate(): язык меняется на лету без повторных сеттеров
        self._is_maximized: bool = False
        self._update_available: bool = False
        self._update_remote_version: str = ""
        # None — загрузка/установка не идёт (подпись «Обновить»)
        self._update_progress_percent: int | None = None
        # кнопка PiP по умолчанию доступна (enabled), MainWindow уточняет при trackChanged
        self._pip_available: bool = True

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # название программы — атрибут: при сужении шапка прячет его первой
        self.title_label = QLabel(title)
        self.title_label.setObjectName("titleBarTitle")
        layout.addWidget(self.title_label)

        # версия сборки: свой размер шрифта задан в QSS (#titleBarVersion)
        layout.addSpacing(8)
        self.version_label = QLabel(version)
        self.version_label.setObjectName("titleBarVersion")
        self.version_label.setToolTip(tr("title_bar.version_tooltip"))
        layout.addWidget(self.version_label)
        if not version:
            self.version_label.hide()

        # кастомное название плеера: сжимаемый лейбл сразу справа от версии
        layout.addSpacing(PLAYER_NAME_GAP)
        self.player_name_label = _PlayerNameLabel(self)
        self.player_name_label.setObjectName("titleBarPlayerName")
        # PlainText: название может содержать «<», HTML интерпретироваться не должен
        self.player_name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.player_name_label.setMinimumWidth(0)
        self.player_name_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.player_name_label.doubleClicked.connect(self._begin_player_name_edit)
        layout.addWidget(self.player_name_label)

        # кнопка появляется только когда GitHub сообщил о новой версии
        layout.addSpacing(8)
        self.update_button = QPushButton(tr("title_bar.update"))
        self.update_button.setObjectName("updateButton")
        self.update_button.setFlat(True)
        self.update_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.update_button.setFixedHeight(20)
        self.update_button.setToolTip(tr("title_bar.update_tooltip"))
        self.update_button.hide()
        # clicked(bool) всегда передаёт аргумент: без checked=False в лямбде PyQt
        # не найдёт слот без параметров и вызов упадёт
        self.update_button.clicked.connect(lambda checked=False: self.updateRequested.emit())
        layout.addWidget(self.update_button)

        layout.addStretch(1)

        # Порядок справа: [stretch][Pin][Settings][—][▢][✕]. Pin — checkable-тумблер:
        # clicked(bool) приходит новым состоянием, фактическое окно переключает MainWindow
        self.pin_button = QPushButton("Pin")
        self.pin_button.setObjectName("pinWindowButton")
        self.pin_button.setToolTip(tr("title_bar.pin_tooltip"))
        self.pin_button.setCheckable(True)
        self.pin_button.setChecked(False)
        self._setup_button(self.pin_button)
        # clicked, а НЕ toggled: программный setChecked (set_pinned) не должен
        # выглядеть как действие пользователя
        self.pin_button.clicked.connect(self.pinToggled.emit)
        layout.addWidget(self.pin_button)

        # последний виджет перед кнопками окна: справа от растяжки, слева от «Свернуть»
        self.settings_button = QPushButton("Settings")
        self.settings_button.setObjectName("settingsButton")
        self.settings_button.setToolTip(tr("title_bar.settings_tooltip"))
        self._setup_button(self.settings_button)
        # кнопка не checkable: окно настроек немодальное и отдельное, «включённого»
        # состояния у неё нет — только запрос на открытие
        self.settings_button.clicked.connect(
            lambda checked=False: self.settingsRequested.emit()
        )
        layout.addWidget(self.settings_button)

        # Mini (шаг 78): между «Settings» и «PiP», слева от PiP. Вход в Миниплеер
        # разрешён БЕЗ активного трека, поэтому кнопка никогда не гасится.
        self.mini_player_button = QPushButton("Mini")
        self.mini_player_button.setObjectName("miniPlayerButton")
        self.mini_player_button.setToolTip(tr("title_bar.mini_tooltip"))
        self._setup_button(self.mini_player_button)
        self.mini_player_button.clicked.connect(
            lambda checked=False: self.miniPlayerRequested.emit()
        )
        layout.addWidget(self.mini_player_button)

        # PiP (шаг 77): между «Settings» и «Свернуть». Доступность зависит от
        # активного трека — её выставляет MainWindow через set_pip_available().
        self.pip_button = QPushButton("PiP")
        self.pip_button.setObjectName("pictureInPictureButton")
        self.pip_button.setToolTip(tr("title_bar.pip_tooltip"))
        self._setup_button(self.pip_button)
        self.pip_button.clicked.connect(
            lambda checked=False: self.pictureInPictureRequested.emit()
        )
        layout.addWidget(self.pip_button)

        self.btnMinimize = QPushButton("—")
        self.btnMinimize.setObjectName("btnMinimize")
        self.btnMinimize.setToolTip(tr("title_bar.minimize_tooltip"))
        self._setup_button(self.btnMinimize)
        self.btnMinimize.clicked.connect(self.minimizeRequested)

        self.btnMaximize = QPushButton("▢")
        self.btnMaximize.setObjectName("btnMaximize")
        self.btnMaximize.setToolTip(tr("title_bar.maximize_tooltip"))
        self._setup_button(self.btnMaximize)
        self.btnMaximize.clicked.connect(self.maximizeToggleRequested)

        self.btnClose = QPushButton("✕")
        self.btnClose.setObjectName("btnClose")
        self.btnClose.setToolTip(tr("title_bar.close_tooltip"))
        self._setup_button(self.btnClose)
        self.btnClose.clicked.connect(self.closeRequested)

        layout.addWidget(self.btnMinimize)
        layout.addWidget(self.btnMaximize)
        layout.addWidget(self.btnClose)

        language_signals.languageChanged.connect(self.retranslate)
        self.retranslate()

    def _setup_button(self, button: QPushButton) -> None:
        button.setFlat(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setFixedHeight(TITLE_BAR_HEIGHT)
        button.setMinimumWidth(36)

    def retranslate(self, *_args) -> None:
        """Переставляет все подсказки и подписи шапки под текущий язык.

        Состояние (checked/enabled/видимость, прогресс обновления, развёрнутость)
        не меняется и сигналы не эмитятся — только текст по сохранённым полям.
        """
        self.version_label.setToolTip(tr("title_bar.version_tooltip"))
        self._apply_player_name_tooltip()
        self._apply_update_button_ui()
        self.pin_button.setToolTip(
            tr("title_bar.unpin_tooltip")
            if self.pin_button.isChecked()
            else tr("title_bar.pin_tooltip")
        )
        self.settings_button.setToolTip(tr("title_bar.settings_tooltip"))
        self.mini_player_button.setToolTip(tr("title_bar.mini_tooltip"))
        self.pip_button.setToolTip(
            tr("title_bar.pip_tooltip")
            if self._pip_available
            else tr("title_bar.pip_unavailable_tooltip")
        )
        self.btnMinimize.setToolTip(tr("title_bar.minimize_tooltip"))
        self.btnMaximize.setToolTip(
            tr("title_bar.restore_tooltip")
            if self._is_maximized
            else tr("title_bar.maximize_tooltip")
        )
        self.btnClose.setToolTip(tr("title_bar.close_tooltip"))

    def _apply_update_button_ui(self) -> None:
        """Ставит подпись и tooltip кнопки обновления по сохранённому состоянию."""
        if self._update_progress_percent is None:
            self.update_button.setText(tr("title_bar.update"))
        elif self._update_progress_percent >= 100:
            self.update_button.setText(tr("title_bar.installing"))
        else:
            self.update_button.setText(
                tr("title_bar.downloading", percent=self._update_progress_percent)
            )
        if self._update_available:
            self.update_button.setToolTip(
                tr(
                    "title_bar.update_available_tooltip",
                    version=self._update_remote_version,
                )
            )
        else:
            self.update_button.setToolTip(tr("title_bar.update_tooltip"))

    def set_maximized_state(self, is_maximized: bool) -> None:
        self._is_maximized = bool(is_maximized)
        self.btnMaximize.setText("❐" if self._is_maximized else "▢")
        self.btnMaximize.setToolTip(
            tr("title_bar.restore_tooltip")
            if self._is_maximized
            else tr("title_bar.maximize_tooltip")
        )

    # --- Закрепление окна ---

    def set_pinned(self, checked: bool) -> None:
        """Программно синхронизирует кнопку «Pin» с фактическим состоянием окна.

        setChecked не эмитит clicked, поэтому pinToggled здесь не срабатывает и
        рекурсии «клик → окно → кнопка» нет. Подсказка меняется по состоянию.
        """
        checked = bool(checked)
        self.pin_button.setChecked(checked)
        self.pin_button.setToolTip(
            tr("title_bar.unpin_tooltip")
            if checked
            else tr("title_bar.pin_tooltip")
        )

    def set_pin_visible(self, visible: bool) -> None:
        """Показывает «Pin» только в оконном режиме: не fullscreen и не maximized.

        В fullscreen шапка скрыта целиком, но кнопка всё равно гасится явно — так
        видимость не зависит от того, кто и когда показывает/скрывает title_bar.
        Скрытая кнопка не занимает места в layout (QHBoxLayout пропускает hidden).
        """
        self.pin_button.setVisible(bool(visible))
        # видимость кнопки меняет свободное место — пересчитываем приоритет текстов
        self._update_text_priority()

    def set_pip_available(self, available: bool) -> None:
        """Доступность кнопки «PiP»: без активного трека режим не включается.

        Сигналов не эмитит: кнопка только гасится/включается, а tooltip объясняет
        причину. Вызывает MainWindow на каждом trackChanged (и один раз на старте).
        """
        available = bool(available)
        self._pip_available = available
        self.pip_button.setEnabled(available)
        self.pip_button.setToolTip(
            tr("title_bar.pip_tooltip")
            if available
            else tr("title_bar.pip_unavailable_tooltip")
        )

    # --- Кастомное название плеера (шаг 73) ---

    def set_player_name(self, full_text: str) -> None:
        """Показывает название плеера в шапке (полный текст; на экране он обрезается).

        Сигналов НЕ эмитит: единственный источник значения — MainWindow, он же и
        вызывает метод после загрузки settings.json и после правки. Подсказка
        экранируется: Qt рисует tooltip как rich text, если строка похожа на HTML,
        а название/путь могут содержать «<», «&» и кавычки.
        """
        self._player_name_full = str(full_text)
        self.player_name_label.set_full_text(self._player_name_full)
        self._apply_player_name_tooltip()
        self._update_text_priority()

    def _apply_player_name_tooltip(self) -> None:
        """Tooltip названия: экранированный текст + переведённая подсказка правки."""
        tooltip = html.escape(self._player_name_full, quote=False)
        if self._player_name_full:
            tooltip += "\n" + tr("title_bar.player_name_edit_hint")
        self.player_name_label.setToolTip(tooltip)

    def cancel_player_name_edit(self) -> None:
        """Принудительно отменяет правку названия (fullscreen, закрытие окна).

        Образец — NowPlayingArea.cancel_inline_edit. Поле обнуляется ДО cancel():
        InlineEdit при отмене эмитит cancelled, и без этого слот _on_player_name_cancelled
        снова зашёл бы в метод (рекурсия). Правки нет — тихий выход.
        """
        editor = self._name_editor
        if editor is None:
            return
        self._name_editor = None
        editor.cancel()

    def begin_player_name_edit(self) -> None:
        """Публичный вход по горячей клавише F12: начать правку названия плеера.

        Тот же путь, что двойной клик по названию: уже открытая правка или скрытый
        лейбл — тихий no-op.
        """
        self._begin_player_name_edit()

    def _begin_player_name_edit(self) -> None:
        """Двойной клик по названию: показать inline-редактор поверх лейбла.

        commit_on_outside_press=True обязателен: шапка и её лейблы фокус не забирают
        (NoFocus), FocusOut не придёт, и без app-фильтра сохранял бы только Enter.
        Esc — отмена, Enter — сохранение, клик вне поля — сохранение (всё в InlineEdit).
        """
        if self._name_editor is not None:
            return  # правка уже открыта — второй редактор не создаём
        if self.player_name_label.isHidden():
            return  # названия на экране нет — править нечего
        editor = InlineEdit(self)
        editor.start(
            self._name_editor_rect(),
            self._player_name_full,
            tr("title_bar.player_name_placeholder"),
            commit_on_outside_press=True,
        )
        # шрифт копируем у лейбла: редактор выглядит как тот же текст, а не как поле ввода
        editor.setFont(self.player_name_label.font())
        editor.committed.connect(self._on_player_name_committed)
        editor.cancelled.connect(self._on_player_name_cancelled)
        self._name_editor = editor

    def _on_player_name_committed(self, value: str) -> None:
        """Правка сохранена (Enter/клик вне): поле снимается ДО эмита сигнала."""
        # None ДО эмита: получатель может сразу позвать set_player_name/cancel
        self._name_editor = None
        self.playerNameEdited.emit(value)

    def _on_player_name_cancelled(self) -> None:
        """Правка отменена (Esc): просто забываем редактор, сигнал наружу не нужен."""
        self._name_editor = None

    def _name_editor_rect(self) -> QRect:
        """Рамка inline-редактора в координатах шапки (поверх лейбла названия).

        Ширина берётся по лейблу, но не меньше PLAYER_NAME_EDITOR_MIN_WIDTH. Справа
        рамка не заходит на кнопку «Обновить», если та видима, и не вылезает за шапку.
        Слишком узкое место (меньше 80 px) не подрезаем дополнительно — иначе поле
        стало бы непригодным для ввода; пусть лучше немного наедет на пустую растяжку.
        """
        rect = self.player_name_label.geometry()  # координаты TitleBar
        width = max(rect.width(), PLAYER_NAME_EDITOR_MIN_WIDTH)
        right_limit = self.width() - PLAYER_NAME_TEXT_MARGIN
        if not self.update_button.isHidden():
            right_limit = min(right_limit, self.update_button.geometry().left())
        if right_limit - rect.x() >= 80:
            width = min(width, right_limit - rect.x())
        return QRect(
            rect.x(),
            PLAYER_NAME_EDITOR_VERTICAL_MARGIN,
            width,
            TITLE_BAR_HEIGHT - 2 * PLAYER_NAME_EDITOR_VERTICAL_MARGIN,
        )

    def _update_text_priority(self) -> None:
        """Прячет «Trenfopeus» и версию, когда рядом с названием нет места.

        Правило зависит ТОЛЬКО от width() и sizeHint() (не от фактической ширины
        названия): иначе возможен цикл «спрятали → название стало шире → показали →
        стало уже → спрятали». Измеряются только ВИДИМЫЕ кнопки (isHidden(), а не
        isVisible(): у скрытого окна isVisible() ложно для всех кнопок). Кнопки не
        трогаются никогда — лишнее место забирает только Expanding-лейбл названия.
        """
        if self.width() <= 0:
            return  # до первого показа ширина 0 — решать нечего
        buttons = 0
        for button in (
            self.update_button,
            self.pin_button,
            self.settings_button,
            self.mini_player_button,
            self.pip_button,
            self.btnMinimize,
            self.btnMaximize,
            self.btnClose,
        ):
            if not button.isHidden():
                buttons += button.sizeHint().width()
        gaps = 3 * 8  # три addSpacing шапки, они занимают место всегда
        budget = self.width() - buttons - gaps
        need_texts = self.title_label.sizeHint().width()
        if self._version_text:
            need_texts += self.version_label.sizeHint().width()
        if budget - need_texts < PLAYER_NAME_COMFORT_WIDTH:
            self.title_label.hide()
            self.version_label.hide()
        else:
            self.title_label.show()
            # пустую версию не показываем никогда, даже в самой широкой шапке
            if self._version_text:
                self.version_label.show()
        if not self._player_name_full or budget < PLAYER_NAME_MIN_WIDTH:
            self.player_name_label.hide()
        else:
            self.player_name_label.show()

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Ресайз шапки: редактор переставляется, затем пересчитывается приоритет.

        Порядок как в NowPlayingArea.resizeEvent: сначала геометрия редактора по
        новому месту лейбла, потом видимость текстов, и только затем super().
        """
        if self._name_editor is not None:
            self._name_editor.setGeometry(self._name_editor_rect())
        self._update_text_priority()
        super().resizeEvent(event)

    # --- Обновление ---

    def set_update_available(self, available: bool, remote_version: str = "") -> None:
        """Показывает или скрывает кнопку «Обновить» по результату проверки."""
        if available:
            self._update_available = True
            self._update_remote_version = str(remote_version)
            self._update_progress_percent = None
            self.update_button.setEnabled(True)
            self.update_button.show()
            # кнопка заняла место — приоритет текстов пересчитывается
            self._update_text_priority()
            self._apply_update_button_ui()
            return
        self._update_available = False
        self._update_remote_version = ""
        self._update_progress_percent = None
        self.update_button.hide()
        self._apply_update_button_ui()
        # место освободилось — «Trenfopeus» и версия могут вернуться
        self._update_text_priority()

    def set_update_progress(self, percent: int) -> None:
        """Текст кнопки по ходу скачивания: «Загрузка N%», на 100 — «Установка…»."""
        self._update_progress_percent = int(percent)
        self._apply_update_button_ui()
        self.update_button.setEnabled(False)

    def reset_update_button(self) -> None:
        """Откат кнопки после ошибки: подпись и доступность, tooltip не трогаем."""
        self._update_progress_percent = None
        self.update_button.setText(tr("title_bar.update"))
        self.update_button.setEnabled(True)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # системный move-loop: снап/превью/перенос между мониторами — нативные
            handle = self.window().windowHandle()
            if handle is not None:
                handle.startSystemMove()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.maximizeToggleRequested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)
