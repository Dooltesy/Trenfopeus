"""Прозрачные top-level полосы fullscreen-оверлея (шаг 75).

Видео-зона `NowPlayingArea.video_area` — нативный HWND-хост mpv (`wid` задаётся один
раз), поэтому НЕнативные Qt-виджеты, нарисованные поверх её прямоугольника, оказываются
ПОД ним, а дочернее нативное окно (`WA_NativeWindow`) прозрачности над видео не даёт.
Поэтому оверлей — два ОТДЕЛЬНЫХ top-level окна (Qt.Tool без рамки, полупрозрачные),
в которые на время fullscreen ПЕРЕНОСЯТСЯ существующие виджеты now playing; сам хост
не переносится, не скрывается, `wid` не меняется.
"""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QPainter
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from app.theme import DEFAULT_COLORS, current_color

INFO_OVERLAY_OBJECT_NAME = "fullscreenInfoOverlay"
CONTROLS_OVERLAY_OBJECT_NAME = "fullscreenControlsOverlay"

# --- Подложка полос: единственное место настройки градиента (шаги 75.1/75.2) ----
# ЦВЕТ берётся из ТЕКУЩЕЙ ТЕМЫ плеера: переменная темы `OVERLAY_BACKGROUND_THEME_COLOR`
# (`cS-backElements`), значение которой подставляет `apply_theme`. Градиент читает её
# при каждой перерисовке, поэтому меняется вместе с темой (и при превью темы тоже).
# `OVERLAY_BACKGROUND_COLOR` — только фолбэк, если тема ещё не применена.
OVERLAY_BACKGROUND_THEME_COLOR = "cS-backElements"
OVERLAY_BACKGROUND_COLOR: str = DEFAULT_COLORS[OVERLAY_BACKGROUND_THEME_COLOR]
# Градиент по высоте полосы: (доля пути ОТ КРАЯ ЭКРАНА к внутренней границе, альфа 0..255).
# 0.0 — самый край экрана (задний элемент виден максимально),
# 1.0 — внутренняя граница полосы (полностью прозрачно, видео не перекрыто).
# Стопов можно задать сколько угодно, порядок не важен; пустой кортеж — подложки нет.
# Примеры готовых вариантов:
#   ((0.0, 255), (1.0, 0))               — ровный спад от края (сейчас)
#   ((0.0, 255), (0.55, 200), (1.0, 0))  — плотная полоса с обрывом у конца
#   ((0.0, 220), (0.4, 120), (1.0, 0))   — мягкий длинный хвост
OVERLAY_BACKGROUND_STOPS: tuple[tuple[float, int], ...] = ((0.0, 255), (1.0, 0))


class FullscreenOverlayBar(QWidget):
    """Прозрачная полоса-окно, в которую на время fullscreen переносят виджеты.

    Верхняя полоса держит инфо-блок (название/описание/теги), нижняя — прогресс и
    панель кнопок. Между ними видео полностью открыто для кликов и двойного клика.

    Задний элемент полосы — градиент цвета текущей темы (`cS-backElements`) со стопами
    из `OVERLAY_BACKGROUND_STOPS`: у края экрана он непрозрачен, к внутренней границе
    полосы уходит в прозрачность (рисует paintEvent).

    `WA_NativeWindow` НЕ ставится (нативное окно перестало бы быть прозрачным), а
    `Qt.Popup` не используется (попап держит захват мыши, закрывается от клика и не
    может быть владельцем чужих виджетов длительное время). Окно не забирает
    активацию: клики по кнопкам оверлея не должны деактивировать главное окно.
    """

    def __init__(
        self, owner: QWidget | None = None, *, edge_at_bottom: bool = False
    ) -> None:
        super().__init__(
            owner,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # фон окна не заливается палитрой: прозрачность даёт только QSS/альфа-канал
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._content_layout = QVBoxLayout(self)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(0)
        # Какая граница полосы — «край экрана»: от неё строится градиент подложки.
        # У верхней полосы край сверху, у нижней — снизу.
        self._edge_at_bottom = bool(edge_at_bottom)
        self.hide()

    def content_layout(self) -> QVBoxLayout:
        """Layout для переноса виджетов (единственная точка add/remove — ниже)."""
        return self._content_layout

    def add_content(self, widget: QWidget) -> None:
        """Ставит виджет в полосу (обёртка над content_layout().addWidget)."""
        self._content_layout.addWidget(widget)

    def remove_content(self, widget: QWidget) -> None:
        """Снимает виджет с полосы, не удаляя и не переparent'я его."""
        self._content_layout.removeWidget(widget)

    def set_edge_at_bottom(self, edge_at_bottom: bool) -> None:
        """Меняет край экрана: False — верхняя полоса, True — нижняя (градиент)."""
        edge_at_bottom = bool(edge_at_bottom)
        if edge_at_bottom == self._edge_at_bottom:
            return
        self._edge_at_bottom = edge_at_bottom
        self.update()

    def place(self, x: int, y: int, width: int) -> None:
        """Ставит полосу в точку (x, y) шириной width; высоту задаёт setFixedHeight.

        Видимая полоса поднимается: она top-level и должна быть над окном плеера.
        """
        self.setGeometry(x, y, width, self.height())
        if self.isVisible():
            self.raise_()

    # --- Задний элемент полосы (градиент) ---

    def paintEvent(self, event) -> None:
        """Рисует подложку-градиент: у края экрана видно, к внутренней границе — нет.

        Дети (инфо-блок, прогресс, панель кнопок) рисуются после родителя, поэтому
        градиент стоит ПОД ними и не перекрывает ни текст, ни кнопки. Цвет берётся из
        темы (`OVERLAY_BACKGROUND_THEME_COLOR`), а настраиваются только альфы —
        `OVERLAY_BACKGROUND_STOPS`.
        """
        if not OVERLAY_BACKGROUND_STOPS:
            return
        rect = self.rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        painter = QPainter(self)
        painter.fillRect(rect, self._background_gradient())
        painter.end()

    def _background_gradient(self) -> QLinearGradient:
        """Градиент подложки: t = 0.0 — край экрана, t = 1.0 — внутренняя граница.

        Цвет — переменная ТЕКУЩЕЙ темы (`cS-backElements`) через
        `app.theme.current_color`, поэтому градиент идёт в ногу со сменой темы; меняются
        только альфы из `OVERLAY_BACKGROUND_STOPS`.
        """
        height = max(1, self.height())
        if self._edge_at_bottom:
            # нижняя полоса: край экрана — её низ, поэтому ось градиента снизу вверх
            gradient = QLinearGradient(0, height, 0, 0)
        else:
            gradient = QLinearGradient(0, 0, 0, height)
        base = QColor(self._background_color_value())
        if not base.isValid():
            base = QColor(OVERLAY_BACKGROUND_COLOR)
        for position, alpha in OVERLAY_BACKGROUND_STOPS:
            color = QColor(base)
            color.setAlpha(max(0, min(255, int(alpha))))
            gradient.setColorAt(max(0.0, min(1.0, float(position))), color)
        return gradient

    @staticmethod
    def _background_color_value() -> str:
        """Цвет подложки из применённой темы; тема недоступна — фолбэк модуля."""
        value = current_color(OVERLAY_BACKGROUND_THEME_COLOR, OVERLAY_BACKGROUND_COLOR)
        if not isinstance(value, str) or not value.strip():
            return OVERLAY_BACKGROUND_COLOR
        return value

    def changeEvent(self, event) -> None:
        """Смена QSS/темы приложения перекрашивает подложку (цвет из темы)."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self.update()
