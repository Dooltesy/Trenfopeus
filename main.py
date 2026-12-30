"""Точка входа приложения Trenfopeus."""

import logging
import sys

from PyQt6.QtWidgets import QApplication

from app.cover_art import ensure_auto_covers_manifest
from app.localization import init_localization
from app.main_window import MainWindow
from app.paths import BASE_DIR, LANGUAGES_DIR, ensure_data_folders
from app.settings import read_saved_language
from app.storage import Library
from app.tags_storage import TagsStore
from app.theme import apply_theme, load_colors
from app.tooltips import install_instant_tooltips


def main() -> int:
    """Создаёт приложение, тему, библиотеку и главное окно."""
    app = QApplication(sys.argv)
    app.setApplicationName("Trenfopeus")
    # Единые мгновенные подсказки (шаг 87) — до показа любых виджетов.
    install_instant_tooltips(app)
    ensure_data_folders()
    # Локализация (шаг 86): язык из settings.json читается до создания Settings/UI;
    # при отсутствии/ошибке файла — DEFAULT_LANGUAGE, сам файл не создаётся
    init_localization(LANGUAGES_DIR, read_saved_language(BASE_DIR / "settings.json"))
    # Первичная миграция манифеста автоматических обложек: все текущие файлы Covers
    # считаются автоматическими (шаг 71). Сбой не мешает запуску — только лог.
    try:
        ensure_auto_covers_manifest()
    except Exception:
        logging.exception("Не удалось создать манифест авто-обложек")
    apply_theme(app, load_colors())
    # Выносим создание хранилища тегов в безопасную зону ДО блоков try
    tags_store = TagsStore(BASE_DIR / "tags.json")

    try:
        library = Library.load()
    except Exception:
        logging.exception("Не удалось загрузить библиотеку")
        library = Library([], BASE_DIR / "library.json")

    # Тихая проверка путей: пропавшие файлы ищутся в Tracks/ (один save() на пакет)
    try:
        library.repair_missing_paths()
    except Exception:
        logging.exception("Не удалось проверить пути треков")

    # Теперь эта строка выполнится в любом случае, без ошибок
    tags_store.load()

    window = MainWindow(library, tags_store)
    # show_initial() вместо show(): восстанавливает состояние окна из settings.json
    # (позиция/размер/развёрнутость/fullscreen) с клампом в рабочую область экрана
    window.show_initial()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
