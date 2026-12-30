"""Пути к служебным папкам проекта (портативность)."""
import sys
from pathlib import Path

# Корень проекта: рядом с .exe при сборке, либо на уровень выше app/ при запуске из Python
if getattr(sys, "frozen", False):
    BASE_DIR: Path = Path(sys.executable).resolve().parent
else:
    BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Служебные папки, создаваемые приложением при запуске
DATA_FOLDERS: list[str] = ["Tracks", "Orders", "Themes", "Covers", "Icons", "Languages"]

# Папки в корне проекта: обложки треков (производные файлы, в JSON не пишутся),
# иконки и языковые файлы (*.txt, шаг 86)
COVERS_DIR: Path = BASE_DIR / "Covers"
ICONS_DIR: Path = BASE_DIR / "Icons"
LANGUAGES_DIR: Path = BASE_DIR / "Languages"
# Стандартные иконки разделов (All Tracks/Queue): SVG окрашивается в цвет темы кодом
STANDART_ICONS_DIR: Path = ICONS_DIR / "StandartIcons"

# Папка файлов треков: по ней ищется файл, если сохранённый путь трека пропал
TRACKS_DIR: Path = BASE_DIR / "Tracks"

# Стандартная тема оформления
DEFAULT_THEME = BASE_DIR / "Themes" / "standart.json"
BASE_STYLES = BASE_DIR / "styles.qss"


def ensure_data_folders() -> None:
    """Создаёт служебные папки внутри BASE_DIR, если их ещё нет.

    Covers и Icons входят в DATA_FOLDERS, поэтому отдельного прохода по
    COVERS_DIR/ICONS_DIR нет: второй mkdir тех же папок не нужен.
    """
    for name in DATA_FOLDERS:
        (BASE_DIR / name).mkdir(parents=True, exist_ok=True)
