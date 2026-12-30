"""Ядро локализации Trenfopeus: встроенные языковые файлы Languages/*.txt.

Формат файла — простые пары «ключ=Текст» (UTF-8, допускается BOM; при ошибке
декодирования файл перечитывается как cp1251). Пустые строки и строки-комментарии
(начинаются с #) пропускаются, деление — по ПЕРВОМУ знаку «=»; ключ и значение
обрезаются по краям, дубликат ключа перекрывается последним значением. Ключ
language_name задаёт отображаемое имя языка в списке доступных.

Модуль, как и app/theme.py, держит один глобальный QObject-сигнал
language_signals.languageChanged(str) — ключ языка (stem файла без .txt).
Список доступных языков НЕ кэшируется: available_languages() каждый раз заново
сканирует папку Languages, поэтому пользовательские *.txt подхватываются без
перезапуска.
"""

import logging
import random
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

log = logging.getLogger(__name__)

LANGUAGE_FILE_SUFFIX = ".txt"
LANGUAGE_NAME_KEY = "language_name"
DEFAULT_LANGUAGE = "english"
TIP_KEY_PREFIX = "tip."


@dataclass(frozen=True)
class LanguageInfo:
    """Описание одного языкового файла в папке Languages."""

    key: str          # имя файла без .txt (english, russian, ...)
    path: Path
    display_name: str  # значение language_name, иначе key


class _LanguageSignals(QObject):
    """Модульные сигналы локализации.

    languageChanged эмитится в конце успешного set_language (включая повторный
    вызов с тем же ключом — это нужно после правки языкового файла).
    """

    languageChanged = pyqtSignal(str)


language_signals = _LanguageSignals()


def normalize_language_key(value: object) -> str | None:
    """Нормализует ключ языка (stem файла): только непустая строка без разделителей.

    Не str / пусто после strip() / содержит «/» или «\\» / равен «.» или «..» →
    None. Иначе — строка после strip().
    """
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if "/" in normalized or "\\" in normalized:
        return None
    if normalized in (".", ".."):
        return None
    return normalized


def load_language_file(path: Path) -> dict[str, str]:
    """Читает языковой файл в словарь ключ→текст; при любой ошибке — {}.

    Чтение utf-8-sig (BOM от блокнота), при UnicodeDecodeError — повтор как cp1251.
    OSError или повторная ошибка декодирования — log.warning и пустой словарь:
    локализация никогда не роняет приложение.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = path.read_text(encoding="cp1251")
        except (OSError, UnicodeDecodeError) as error:
            log.warning("Не удалось прочитать языковой файл %s: %s", path, error)
            return {}
    except OSError as error:
        log.warning("Не удалось прочитать языковой файл %s: %s", path, error)
        return {}

    entries: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.lstrip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        raw_key, raw_value = line.split("=", 1)
        key = raw_key.strip()
        if not key:
            continue
        # Дубликат ключа перекрывается последним значением
        entries[key] = raw_value.strip()
    return entries


class Localization:
    """Хранилище текущего языка и его строк с запасным english-словарём."""

    def __init__(self, languages_dir: Path) -> None:
        self._languages_dir = Path(languages_dir)
        self._current_key: str | None = None
        self._entries: dict[str, str] = {}
        self._fallback_entries: dict[str, str] = {}

    @property
    def languages_dir(self) -> Path:
        """Папка с языковыми файлами *.txt."""
        return self._languages_dir

    def available_languages(self) -> list[LanguageInfo]:
        """Сканирует папку языков заново (без кэша): только файлы *.txt верхнего уровня.

        Каждый файл разбирается ради display_name (language_name, иначе stem).
        Пустой/нечитаемый .txt тоже попадает в список (display_name = stem).
        Сортировка — по (display_name.casefold(), key.casefold()).
        """
        try:
            if not self._languages_dir.is_dir():
                return []
            candidates = list(self._languages_dir.iterdir())
        except OSError as error:
            log.warning("Не удалось прочитать папку языков %s: %s", self._languages_dir, error)
            return []
        languages: list[LanguageInfo] = []
        for path in candidates:
            try:
                if path.suffix.lower() != LANGUAGE_FILE_SUFFIX:
                    continue
                if not path.is_file():
                    continue
            except OSError:
                continue
            key = path.stem
            entries = load_language_file(path)
            display_name = entries.get(LANGUAGE_NAME_KEY) or key
            languages.append(LanguageInfo(key=key, path=path, display_name=display_name))
        languages.sort(key=lambda lang: (lang.display_name.casefold(), lang.key.casefold()))
        return languages

    @property
    def current_language(self) -> str | None:
        """Ключ текущего языка; None — язык ещё не выбран/доступных файлов нет."""
        return self._current_key

    def set_language(self, key: str) -> bool:
        """Выбирает язык и загружает его словарь.

        Нормализованный key ищется среди доступных файлов; нет такого — откат на
        DEFAULT_LANGUAGE (если есть), иначе на первый доступный. Доступных нет —
        сброс в None и False. При успехе эмитит language_signals.languageChanged
        (даже если ключ не изменился — перечитывание файла после правок).
        """
        normalized = normalize_language_key(key)
        languages = self.available_languages()
        by_key = {lang.key: lang for lang in languages}
        effective: str | None = None
        if normalized is not None and normalized in by_key:
            effective = normalized
        elif DEFAULT_LANGUAGE in by_key:
            effective = DEFAULT_LANGUAGE
        elif languages:
            effective = languages[0].key

        if effective is None:
            self._current_key = None
            self._entries = {}
            self._fallback_entries = {}
            return False

        entries = load_language_file(by_key[effective].path)
        if effective == DEFAULT_LANGUAGE:
            fallback_entries = entries
        else:
            english = by_key.get(DEFAULT_LANGUAGE)
            fallback_entries = load_language_file(english.path) if english is not None else {}
        self._current_key = effective
        self._entries = entries
        self._fallback_entries = fallback_entries
        language_signals.languageChanged.emit(effective)
        return True

    def reload(self) -> bool:
        """Перечитывает файлы: set_language(current или DEFAULT_LANGUAGE)."""
        return self.set_language(self._current_key or DEFAULT_LANGUAGE)

    def tr(self, key: str, **kwargs) -> str:
        """Переводит key: текущий язык → запасной english → сам ключ.

        Если kwargs пуст — шаблон возвращается как есть. Иначе — format(**kwargs);
        отсутствующий плейсхолдер/ошибка формата — warning и шаблон без изменений.
        """
        if key in self._entries:
            template = self._entries[key]
        elif key in self._fallback_entries:
            template = self._fallback_entries[key]
        else:
            return key
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError, ValueError, AttributeError) as error:
            log.warning(
                "Не удалось отформатировать строку %s (шаблон %r): %s",
                key,
                template,
                error,
            )
            return template

    def tip_text(self, key: str) -> str:
        """Текст совета key: текущий язык → запасной english → пустая строка."""
        value = self._entries.get(key)
        if value is not None and value.strip():
            return value
        value = self._fallback_entries.get(key)
        if value is not None and value.strip():
            return value
        return ""

    def tip_keys(self) -> list[str]:
        """Ключи советов tip.* с непустым текстом в натуральном порядке."""
        candidates = set(self._entries) | set(self._fallback_entries)
        keys = [
            key
            for key in candidates
            if key.startswith(TIP_KEY_PREFIX)
            and len(key) > len(TIP_KEY_PREFIX)
            and self.tip_text(key)
        ]
        return sorted(keys, key=_tip_sort_key)

    def random_tip(self) -> tuple[str, str] | None:
        """Случайный совет (key, text) с равными шансами; None, если советов нет."""
        items = [(key, self.tip_text(key)) for key in self.tip_keys()]
        if not items:
            return None
        return random.choice(items)


def _tip_sort_key(key: str) -> tuple[int, int, str]:
    """Ключ сортировки советов: tip.<цифры> по числу, остальные — после."""
    suffix = key[len(TIP_KEY_PREFIX):] if key.startswith(TIP_KEY_PREFIX) else ""
    if suffix and suffix.isascii() and suffix.isdigit():
        return (0, int(suffix), key)
    return (1, 0, key)


_global_localization: Localization | None = None


def init_localization(languages_dir: Path, language: str | None = None) -> Localization:
    """Создаёт новый глобальный экземпляр Localization и выбирает язык."""
    global _global_localization
    localization = Localization(languages_dir)
    _global_localization = localization
    localization.set_language(language or DEFAULT_LANGUAGE)
    return localization


def get_localization() -> Localization:
    """Глобальный экземпляр; при первом обращении — лениво с app.paths.LANGUAGES_DIR."""
    global _global_localization
    if _global_localization is None:
        from app.paths import LANGUAGES_DIR

        init_localization(LANGUAGES_DIR, DEFAULT_LANGUAGE)
    assert _global_localization is not None
    return _global_localization


def tr(key: str, **kwargs) -> str:
    """Перевод строки key в глобальном экземпляре."""
    return get_localization().tr(key, **kwargs)


def available_languages() -> list[LanguageInfo]:
    """Доступные языки глобального экземпляра (скан папки заново)."""
    return get_localization().available_languages()


def current_language() -> str | None:
    """Ключ текущего языка глобального экземпляра."""
    return get_localization().current_language


def set_language(key: str) -> bool:
    """Переключить язык глобального экземпляра."""
    return get_localization().set_language(key)


def reload() -> bool:
    """Перечитать файлы глобального экземпляра."""
    return get_localization().reload()


def tip_text(key: str) -> str:
    """Текст совета key в глобальном экземпляре."""
    return get_localization().tip_text(key)


def tip_keys() -> list[str]:
    """Ключи советов глобального экземпляра."""
    return get_localization().tip_keys()


def random_tip() -> tuple[str, str] | None:
    """Случайный совет глобального экземпляра."""
    return get_localization().random_tip()
