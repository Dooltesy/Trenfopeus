"""Проверка обновлений через GitHub Releases, скачивание и запуск установки.

Модуль знает только QtCore/QtNetwork и stdlib: никаких виджетов и UI-решений здесь
нет. Сеть — асинхронная (QNetworkAccessManager), потоков нет: тяжёлая работа только
zipfile/shutil/subprocess. Видимость кнопки «Обновить» и диалоги — в app/main_window.py.

Работающий exe/DLL заменить нельзя, поэтому распакованный payload копирует внешний
помощник update_apply.bat (APPLY_SCRIPT ниже), лежащий в корне плеера и запущенный
ПОСЛЕ выхода плеера.

Установка портативна: staging — <BASE>\\_update, помощник — <BASE>\\update_apply.bat.
Ни системный TEMP, ни AppData в рабочем коде не используются: единственное
исключение — _cleanup_legacy() (уборка следов старых версий). Прав администратора
установка не требует: всё пишется в папку плеера.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from PyQt6.QtCore import QFile, QIODevice, QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from app.localization import tr

log = logging.getLogger(__name__)

GITHUB_OWNER = "Dooltesy"
GITHUB_REPO = "Trenfopeus"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
UPDATE_ASSET_NAME = "Trenfopeus_update.zip"
EXECUTABLE_NAME = "Trenfopeus.exe"
API_TIMEOUT_MS = 10_000
DOWNLOAD_IDLE_TIMEOUT_MS = 60_000     # нет данных дольше — обрыв
MSK_OFFSET_HOURS = 3                  # МСК = UTC+3, без перехода на летнее время
CHECK_HOURS_MSK = (0, 12)             # проверки в 00:00 и 12:00 МСК
STARTUP_CHECK_DELAY_MS = 2_500        # стартовая проверка не задерживает показ окна
SCHEDULE_TICK_MS = 30_000             # тик планировщика: граница суток/полудня
UPDATE_DIR_NAME = "_update"            # папка staging в корне плеера (портативность)
APPLY_SCRIPT_NAME = "update_apply.bat"  # помощник установки в корне плеера
ASSET_SPACE_FACTOR = 4                # запас места: zip + распакованный payload + запас
LEGACY_APP_PARTS = ("Trenfopeus", "update")  # только для уборки старых следов в AppData
MAX_PAYLOAD_BYTES = 2 * 1024 ** 3     # защита от zip-бомбы: 2 ГиБ распакованных данных
MIN_UPDATE_BYTES = 1024 * 1024        # меньше 1 МиБ — заведомо битое/пустое обновление
DOWNLOAD_WATCHDOG_MS = 60_000         # данных нет дольше — обрыв (редирект не должен «съесть» таймаут)
UPDATE_LOG_NAME = "update.log"        # журнал обновления рядом с плеером
UPDATE_FAILED_MARKER = "update_failed.txt"  # маркер «robocopy не смог» для следующего запуска
UPDATE_LOG_MAX_LINES = 20             # в журнале живут только последние строки (шаг 71)

# Схема версий проекта: v<мажор>s<шаг><строчные латинские буквы>, напр. v3s60c.
VERSION_PATTERN = re.compile(r"^v(\d+)s(\d+)([a-z]*)$", re.IGNORECASE)
FAILED_MARKER_PATTERN = re.compile(r"^rc=(\d+)$", re.IGNORECASE)

# Флаги CreateProcess для помощника: без окна консоли, своей группой процессов
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200

# Помощник установки: ЧИСТЫЙ ASCII (никакой кириллицы), все пути — аргументами.
# %~1 — PID плеера, %~2 — папка плеера, %~3 — папка payload, %~4 — папка staging.
# Алгоритм:
#   1) ждать завершения PID плеера: до 120 попыток по 1 с (tasklist /FI "PID eq"
#      /NH); после истечения — продолжить, чтобы не оставить пользователя без плеера;
#   2) cd /d в папку плеера — рабочий каталог не должен оказаться внутри удаляемой
#      папки staging;
#   3) удалить старый update_failed.txt;
#   4) robocopy /E (никогда /MIR, /PURGE, /MOV) с исключениями пользовательских
#      данных и служебных файлов: /XD Tracks Orders Covers Themes _update и
#      /XF library.json tags.json settings.json theme.json update.log
#      update_failed.txt update_apply.bat Trenfopeus_update.zip. Без /XD _update
#      источник оказался бы внутри приёмника; без /XF update_apply.bat помощник
#      затёр бы сам себя посреди работы. Папка Languages НЕ входит в /XD: в
#      архиве обновления только встроенные Languages/english.txt и
#      Languages/russian.txt; /E перезаписывает одноимённые встроенные файлы и
#      НЕ удаляет пользовательские файлы в Languages/ (нет /PURGE и /MIR);
#   5) код robocopy — в update.log (helper: robocopy rc=<код>); >= 8 — маркер
#      update_failed.txt (rc=<код> первой строкой) + helper: failed; иначе
#      helper: player restarted; плеер запускается в обеих ветках (при провале —
#      только если exe существует);
#   6) очистка: zip, затем rmdir /S /Q "%~4" до 5 попыток по 1 с (файлы
#      могут быть кратко заняты антивирусом), последним шагом — самоудаление.
# Ничего, кроме staging и update_failed.txt, не удаляется; папка плеера — никогда.
APPLY_SCRIPT = r"""@echo off
setlocal
set "ATTEMPTS=0"
:wait_loop
tasklist /FI "PID eq %~1" /NH 2>nul | find "%~1" >nul
if errorlevel 1 goto apply
set /a ATTEMPTS=ATTEMPTS+1
if %ATTEMPTS% geq 120 goto apply
timeout /t 1 /nobreak >nul
goto wait_loop
:apply
cd /d "%~2"
if exist "%~2\update_failed.txt" del /f /q "%~2\update_failed.txt" >nul 2>nul
robocopy "%~3" "%~2" /E /COPY:DAT /R:2 /W:1 /NFL /NDL /NJH /NJS /XD Tracks Orders Covers Themes _update /XF library.json tags.json settings.json theme.json update.log update_failed.txt update_apply.bat Trenfopeus_update.zip
set "RC=%ERRORLEVEL%"
if not defined RC set "RC=16"
>>"%~2\update.log" echo helper: robocopy rc=%RC%
if %RC% geq 8 goto failed
>>"%~2\update.log" echo helper: player restarted
start "" /D "%~2" "%~2\Trenfopeus.exe"
goto cleanup
:failed
>"%~2\update_failed.txt" echo rc=%RC%
>>"%~2\update.log" echo helper: failed
if exist "%~2\Trenfopeus.exe" start "" /D "%~2" "%~2\Trenfopeus.exe"
:cleanup
del /q "%~4\Trenfopeus_update.zip" >nul 2>nul
set "TRIES=0"
:cleanup_loop
rmdir /S /Q "%~4" >nul 2>nul
if not exist "%~4" goto cleanup_done
set /a TRIES=TRIES+1
if %TRIES% geq 5 goto cleanup_done
timeout /t 1 /nobreak >nul
goto cleanup_loop
:cleanup_done
(goto) 2>nul & del /f /q "%~f0" >nul 2>nul
endlocal
"""


def _version_key(text: str) -> tuple[int, int, str] | None:
    """v<мажор>s<шаг><суффикс> → (мажор, шаг, суффикс) или None для нестандартной."""
    if not isinstance(text, str):
        return None
    match = VERSION_PATTERN.match(text.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), match.group(3).lower()


def _is_newer_version(remote: str, current: str) -> bool:
    """True, только если remote строго новее current.

    Нестандартные и пустые версии сравниваются как строки — запасное правило,
    чтобы нестандартная схема не отключала обновления молча.
    """
    remote_key = _version_key(remote)
    current_key = _version_key(current)
    if remote_key is None or current_key is None:
        log.warning(
            "Нестандартная версия: удалённая %r, текущая %r — сравнение по строке",
            remote,
            current,
        )
        return (remote or "").strip() != (current or "").strip()
    return remote_key > current_key


class UpdateError(Exception):
    """Ожидаемая ошибка установки: текст показывается пользователю как есть."""


class UpdateManager(QObject):
    """Проверка релиза, скачивание ассета, распаковка и запуск помощника.

    Состояния (_state): "idle" → "checking" → "idle" → "downloading" →
    "installing". Пока состояние не "idle", новые проверки и скачивания не
    начинаются. После shutdown() объект сигналов не эмитит.

    Вся раскладка установки — внутри папки плеера: <BASE>/_update (архив и
    payload) и <BASE>/update_apply.bat. Прав администратора не требуется.
    """

    # (доступно?, версия с GitHub — пустая, если обновления нет)
    updateAvailabilityChanged = pyqtSignal(bool, str)
    downloadProgress = pyqtSignal(int)                 # 0..100
    updateFailed = pyqtSignal(str)                     # человекочитаемая причина
    restartRequested = pyqtSignal()                    # помощник запущен, окну нужно выйти

    def __init__(self, base_dir: Path, current_version: str, parent=None) -> None:
        super().__init__(parent)
        self._base_dir = Path(base_dir)
        self._current_version = current_version
        self._state: str = "idle"
        self._remote_version: str = ""
        self._download_url: str = ""
        self._asset_size: int | None = None
        self._staging_dir: Path | None = None
        self._zip_path: Path | None = None
        self._payload_dir: Path | None = None
        self._zip_file: QFile | None = None
        self._reply: QNetworkReply | None = None
        self._last_percent: int = -1
        self._received_bytes: int = 0
        self._last_boundary_key: str | None = None
        self._shutting_down: bool = False
        self._startup_cleanup_done: bool = False
        self._network = QNetworkAccessManager(self)
        # watchdog скачивания: перезапускается на каждый readyRead, стоп в finished.
        # setTransferTimeout на запросе страхует от «зависшего» соединения, а этот таймер —
        # от загрузки, где ответ пришёл, а данные перестали идти (редирект/прокси/сеть).
        self._download_watchdog = QTimer(self)
        self._download_watchdog.setSingleShot(True)
        self._download_watchdog.setInterval(DOWNLOAD_WATCHDOG_MS)
        self._download_watchdog.timeout.connect(self._on_download_watchdog_timeout)
        # стартовая проверка — одиночный таймер, чтобы окно показалось сразу
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.setInterval(STARTUP_CHECK_DELAY_MS)
        self._startup_timer.timeout.connect(self._on_startup_timeout)
        # планировщик: раз в 30 с сверяет текущую границу 00:00/12:00 МСК
        self._schedule_timer = QTimer(self)
        self._schedule_timer.setInterval(SCHEDULE_TICK_MS)
        self._schedule_timer.timeout.connect(self._on_schedule_tick)

    # --- Публичное API ---

    def start(self) -> None:
        """Запускает стартовую проверку и планировщик; окно не блокирует."""
        if self._shutting_down or self._state != "idle":
            return
        # Старый журнал мог разрастись (в т.ч. строками помощника update_apply.bat):
        # подрезаем его ДО стартовой проверки, чтобы новая запись не пропала за обрезкой
        self._trim_update_log()
        # Один раз за запуск: остатки прошлого сбоя в <BASE>\_update и следы
        # старых версий в AppData. Best-effort: сбой уборки не мешает.
        if not self._startup_cleanup_done:
            self._startup_cleanup_done = True
            self._cleanup_staging()
            self._cleanup_legacy()
        # Запоминаем границу ДО стартовой проверки: первый же тик не должен
        # инициировать вторую проверку в том же окне 00:00/12:00
        self._last_boundary_key = self._current_boundary_key()
        self._startup_timer.start()
        self._schedule_timer.start()

    def request_update(self) -> None:
        """Скачивает найденный ассет и запускает установку (без подтверждений)."""
        if self._shutting_down or self._state != "idle" or not self._remote_version:
            return
        if not getattr(sys, "frozen", False):
            self._fail(tr("updater.update_build_only"))
            return
        if sys.platform != "win32":
            # Установщик — cmd/robocopy, релизный конвейер Windows-only: не качаем
            # 100 МБ там, где установка всё равно не поддерживается.
            self._fail(tr("updater.update_windows_only"))
            return
        if not self._can_write_base_dir():
            self._fail(tr("updater.no_write_permission"))
            return
        space_error = self._check_free_space()
        if space_error is not None:
            self._fail(space_error)
            return
        staging_dir, staging_errors = self._prepare_staging()
        if staging_dir is None:
            details = "\n".join(staging_errors)
            log.warning("Не удалось подготовить папку обновления:\n%s", details)
            self._fail(
                "\n".join(
                    [tr("updater.staging_prepare_failed"), *staging_errors]
                )
            )
            return
        self._staging_dir = staging_dir
        self._zip_path = staging_dir / UPDATE_ASSET_NAME
        self._payload_dir = staging_dir / "payload"
        log.info("Папка обновления: %s", staging_dir)
        self._log_line(f"Папка обновления: {staging_dir}")
        self._zip_file = QFile(str(self._zip_path))
        if not self._zip_file.open(QIODevice.OpenModeFlag.WriteOnly):
            log.warning("Не удалось открыть файл обновления: %s", self._zip_file.errorString())
            self._fail_install(tr("updater.create_file_failed"))
            return
        self._state = "downloading"
        self._last_percent = -1
        self._received_bytes = 0
        self._log_line(
            f"Скачивание обновления: url={self._download_url}, "
            f"ожидаемый размер={self._asset_size} байт"
        )
        request = QNetworkRequest(QUrl(self._download_url))
        request.setRawHeader(b"User-Agent", self._user_agent())
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        request.setTransferTimeout(DOWNLOAD_IDLE_TIMEOUT_MS)
        reply = self._network.get(request)
        self._reply = reply
        reply.readyRead.connect(self._on_download_ready_read)
        reply.downloadProgress.connect(self._on_download_progress)
        reply.finished.connect(self._on_download_finished)
        self._download_watchdog.start()

    def shutdown(self) -> None:
        """Останавливает сеть и таймеры; идемпотентно. Файлы установки остаются целы."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._startup_timer.stop()
        self._schedule_timer.stop()
        self._download_watchdog.stop()
        reply = self._reply
        self._reply = None
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self._close_zip_file()
        # При "installing" файлы нужны уже запущенному помощнику — не удаляем
        if self._state != "installing":
            self._cleanup_staging()
        self._state = "idle"

    def consume_failed_marker(self) -> str | None:
        """Читает и удаляет маркер неудачной установки; None, если маркера нет.

        Не эмитит сигналов и не зависит от _state: вызывается один раз при старте,
        чтобы показать причину сбоя прошлого обновления (его пишет APPLY_SCRIPT).
        """
        marker = self._base_dir / UPDATE_FAILED_MARKER
        try:
            if not marker.is_file():
                return None
            raw = marker.read_bytes().decode("ascii", errors="ignore")
        except OSError as error:
            log.warning("Не удалось прочитать маркер обновления %s: %s", marker, error)
            return None
        try:
            marker.unlink()
        except OSError as error:
            log.warning("Не удалось удалить маркер обновления %s: %s", marker, error)
        log_path = self._base_dir / UPDATE_LOG_NAME
        lines = raw.splitlines()
        match = FAILED_MARKER_PATTERN.match(lines[0].strip()) if lines else None
        if match is not None:
            return "\n".join(
                [
                    tr("updater.marker_robocopy", code=match.group(1)),
                    tr("updater.marker_previous_version"),
                    tr("updater.marker_log", log_path=log_path),
                ]
            )
        return "\n".join(
            [
                tr("updater.marker_not_installed"),
                tr("updater.marker_log", log_path=log_path),
            ]
        )

    # --- Проверка версии ---

    def _current_boundary_key(self) -> str:
        """Ключ текущего окна проверки: "ГГГГ-ММ-ДДT00" или "…T12" по МСК."""
        now = datetime.now(timezone.utc) + timedelta(hours=MSK_OFFSET_HOURS)
        noon = CHECK_HOURS_MSK[1]
        hour = CHECK_HOURS_MSK[0] if now.hour < noon else noon
        return f"{now.date().isoformat()}T{hour:02d}"

    def _on_startup_timeout(self) -> None:
        if self._shutting_down or self._state != "idle":
            return
        self._check_now()

    def _on_schedule_tick(self) -> None:
        """Раз в 30 с: сменилось окно 00:00/12:00 МСК — проверить версию."""
        if self._shutting_down or self._state != "idle":
            return
        key = self._current_boundary_key()
        if key == self._last_boundary_key:
            return
        self._last_boundary_key = key
        self._check_now()

    def _check_now(self) -> None:
        """GET releases/latest: видимость кнопки, без модальных окон и без потоков."""
        if self._shutting_down or self._state != "idle":
            return
        self._state = "checking"
        request = QNetworkRequest(QUrl(RELEASES_API_URL))
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setRawHeader(b"User-Agent", self._user_agent())
        request.setRawHeader(b"X-GitHub-Api-Version", b"2022-11-28")
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        request.setTransferTimeout(API_TIMEOUT_MS)
        reply = self._network.get(request)
        self._reply = reply
        reply.finished.connect(self._on_check_finished)

    def _on_check_finished(self) -> None:
        """Разбор ответа GitHub: любые проблемы — только log.warning, без сигналов."""
        reply = self._reply
        self._reply = None
        if reply is not None:
            reply.deleteLater()
        if self._shutting_down:
            self._state = "idle"
            return
        if reply is None:
            self._log_line("Проверка обновлений: нет ответа, обновление не предлагается")
            self._state = "idle"
            return
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if status != 200:
            log.warning("Проверка обновлений: HTTP-статус %s", status)
            self._log_line(
                f"Проверка обновлений: HTTP-статус {status}, обновление не предлагается"
            )
            self._state = "idle"
            return
        try:
            payload = json.loads(bytes(reply.readAll()))
        except (ValueError, UnicodeDecodeError):
            log.warning("Проверка обновлений: ответ не является корректным JSON")
            self._log_line(
                "Проверка обновлений: ответ не является корректным JSON, обновление не предлагается"
            )
            self._state = "idle"
            return
        if not isinstance(payload, dict):
            log.warning("Проверка обновлений: корень ответа не объект")
            self._log_line(
                "Проверка обновлений: корень ответа не объект, обновление не предлагается"
            )
            self._state = "idle"
            return
        tag_name = payload.get("tag_name")
        if not isinstance(tag_name, str) or not tag_name.strip():
            log.warning("Проверка обновлений: в ответе нет tag_name")
            self._log_line(
                "Проверка обновлений: в ответе нет tag_name, обновление не предлагается"
            )
            self._state = "idle"
            return
        asset = self._find_update_asset(payload.get("assets"))
        if asset is None:
            self._log_line(
                "Проверка обновлений: ассет обновления не найден, обновление не предлагается"
            )
            self._state = "idle"
            return
        download_url, asset_size = asset
        remote_version = tag_name.strip()
        self._state = "idle"
        # Правило проекта: предлагается ЛЮБАЯ версия, отличающаяся от текущей
        # (в том числе более старая — так владелец проверяет механизм обновления).
        if remote_version == self._current_version.strip():
            self._log_line(
                f"Проверка обновлений: latest={remote_version}, "
                f"текущая={self._current_version}, предлагать=нет"
            )
            self._remote_version = ""
            self._download_url = ""
            self._asset_size = None
            self.updateAvailabilityChanged.emit(False, "")
            return
        if not _is_newer_version(remote_version, self._current_version):
            log.info(
                "Предлагается релиз %s, который не новее текущей версии %s — правило «любое отличие»",
                remote_version,
                self._current_version,
            )
        self._remote_version = remote_version
        self._download_url = download_url
        self._asset_size = asset_size
        self._log_line(
            f"Проверка обновлений: latest={remote_version}, "
            f"текущая={self._current_version}, предлагать=да"
        )
        self.updateAvailabilityChanged.emit(True, remote_version)

    @staticmethod
    def _find_update_asset(assets) -> tuple[str, int | None] | None:
        """Из assets достаёт (browser_download_url, size|None) нужного ассета."""
        if not isinstance(assets, list):
            log.warning("Проверка обновлений: в ответе нет списка assets")
            return None
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            if asset.get("name") != UPDATE_ASSET_NAME:
                continue
            url = asset.get("browser_download_url")
            if not isinstance(url, str) or not url:
                log.warning("Проверка обновлений: у ассета нет browser_download_url")
                return None
            size = asset.get("size")
            if isinstance(size, bool) or not isinstance(size, int):
                size = None
            return url, size
        log.warning("Проверка обновлений: в релизе нет ассета %s", UPDATE_ASSET_NAME)
        return None

    # --- Скачивание ---

    def _on_download_ready_read(self) -> None:
        """Данные пришли: дописываем их в файл кусками по 64 КиБ (потоков нет).

        Внимание: в PyQt6 QIODevice.read(maxlen) возвращает bytes, а не QByteArray —
        поэтому длина и пустота считаются через len()/truthiness, а не size()/isEmpty().
        """
        reply = self._reply
        if self._shutting_down or reply is None or self._zip_file is None:
            return
        while True:
            data = reply.read(64 * 1024)
            if not data:
                break
            self._zip_file.write(data)
            self._received_bytes += len(data)
        # Данные идут — сдвигаем watchdog: обрыв фиксируется только по тишине
        self._download_watchdog.start()

    def _on_download_progress(self, received: int, total: int) -> None:
        if self._shutting_down:
            return
        percent = received * 100 // total if total > 0 else 0
        percent = max(0, min(100, percent))
        if percent == self._last_percent:
            return
        self._last_percent = percent
        self.downloadProgress.emit(percent)

    def _on_download_watchdog_timeout(self) -> None:
        """Данных нет дольше DOWNLOAD_WATCHDOG_MS — обрываем загрузку.

        abort() эмитит finished: откат (cleanup + updateFailed) делает обычный
        обработчик, поэтому отдельной ветки ошибки здесь нет.
        """
        if self._shutting_down or self._state != "downloading":
            return
        log.warning(
            "Скачивание обновления: нет данных дольше %s мс (получено %s байт), обрыв",
            DOWNLOAD_WATCHDOG_MS,
            self._received_bytes,
        )
        reply = self._reply
        if reply is not None:
            reply.abort()

    def _on_download_finished(self) -> None:
        """Скачивание завершено: статус, размер и целостность, затем установка."""
        reply = self._reply
        self._reply = None
        self._download_watchdog.stop()
        if reply is not None:
            reply.deleteLater()
        if self._shutting_down:
            return
        # Дочитываем буфер ДО закрытия файла: последние readyRead-данные иначе
        # остались бы в QNetworkReply, а на диске получился бы обрезанный файл
        if reply is not None and self._zip_file is not None:
            data = reply.readAll()
            if data:
                self._zip_file.write(data)
                self._received_bytes += len(data)
        self._close_zip_file()
        if reply is None:
            self._log_download_failure(None, "", "нет ответа")
            self._fail_install(tr("updater.download_failed"))
            return
        error = reply.error()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        error_string = reply.errorString()
        if error != QNetworkReply.NetworkError.NoError:
            self._log_download_failure(status, error_string, "ошибка сети")
            self._fail_install(tr("updater.download_failed_reason", error=error_string))
            return
        if status != 200:
            self._log_download_failure(status, error_string, "HTTP-статус не 200")
            self._fail_install(tr("updater.download_http", status=status))
            return
        if self._asset_size is not None and self._asset_size <= 0:
            self._log_download_failure(status, error_string, "нулевой размер в релизе")
            self._fail_install(tr("updater.invalid_asset_size"))
            return
        received = self._received_bytes
        if received < MIN_UPDATE_BYTES:
            self._log_download_failure(status, error_string, "файл меньше 1 МиБ")
            if self._asset_size is None:
                self._fail_install(
                    tr("updater.download_empty_received", received=received)
                )
            else:
                self._fail_install(
                    tr(
                        "updater.download_empty_expected",
                        received=received,
                        expected=self._asset_size,
                    )
                )
            return
        if self._asset_size is not None and received != self._asset_size:
            self._log_download_failure(status, error_string, "размер не совпал")
            self._fail_install(
                tr(
                    "updater.download_size_mismatch",
                    received=received,
                    expected=self._asset_size,
                )
            )
            return
        on_disk = self._downloaded_size()
        if on_disk != received:
            self._log_download_failure(status, error_string, "файл на диске короче принятого")
            self._fail_install(
                tr(
                    "updater.download_save_failed",
                    on_disk=on_disk,
                    received=received,
                )
            )
            return
        log.info(
            "Обновление скачано: HTTP-статус=%s, ожидалось=%s байт, получено=%s байт, staging=%s",
            status,
            self._asset_size,
            received,
            self._staging_dir,
        )
        self._log_line(
            f"Обновление скачано: получено {received} байт, папка {self._staging_dir}"
        )
        self._state = "installing"
        if self._last_percent != 100:
            self._last_percent = 100
            self.downloadProgress.emit(100)
        # Распаковка и копирование идут в GUI-потоке: для 100 МБ это ~1–3 с,
        # допустимая заморозка — зато никаких потоков и гонок с выходом процесса.
        try:
            self._install()
        except zipfile.BadZipFile:
            log.warning("Установка обновления: архив повреждён (%s)", self._zip_path)
            self._fail_install(tr("updater.archive_corrupted"))
            return
        except UpdateError as error:
            log.warning("Установка обновления не удалась: %s", error)
            self._fail_install(str(error) or tr("updater.install_failed"))
            return
        except OSError as error:
            log.warning("Установка обновления: ошибка файловой системы (%s)", error)
            self._fail_install(tr("updater.extract_failed"))
            return
        self.restartRequested.emit()

    def _log_download_failure(self, status, error_string: str, reason: str) -> None:
        """Единый лог неудачного скачивания: status/expected/received/error/staging."""
        log.warning(
            "Скачивание обновления не удалось (%s): HTTP-статус=%s, ожидалось=%s байт, "
            "получено=%s байт, ошибка=%s, staging=%s",
            reason,
            status,
            self._asset_size,
            self._received_bytes,
            error_string,
            self._staging_dir,
        )
        self._log_line(
            f"Скачивание обновления не удалось ({reason}): HTTP-статус={status}, "
            f"ожидалось={self._asset_size} байт, получено={self._received_bytes} байт, "
            f"ошибка={error_string}"
        )

    def _downloaded_size(self) -> int:
        """Размер скачанного файла или -1, если его не удалось прочитать."""
        if self._zip_path is None:
            return -1
        try:
            return self._zip_path.stat().st_size
        except OSError:
            return -1

    def _user_agent(self) -> bytes:
        """User-Agent GitHub API/ассета: Trenfopeus/<текущая версия>."""
        return f"Trenfopeus/{self._current_version}".encode("utf-8")

    # --- Внутреннее: портативная папка установки ---

    def _prepare_staging(self) -> tuple[Path | None, list[str]]:
        """Создаёт <BASE>/_update, предварительно убрав остатки прошлого сбоя.

        Второго места нет и быть не должно: только папка плеера (никаких системных
        временных папок и AppData). Возвращает (путь | None, ошибки); ошибка — строка
        «<путь>: <системный текст OSError>», то есть настоящая причина.
        """
        staging = self._base_dir / UPDATE_DIR_NAME
        if staging.exists():
            # Остатки прошлого сбоя не должны смешиваться с новой загрузкой
            shutil.rmtree(staging, ignore_errors=True)
        try:
            staging.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            return None, [f"{staging}: {error}"]
        return staging, []

    def _check_free_space(self) -> str | None:
        """Текст ошибки, если места под установку заведомо не хватает, иначе None.

        Если размер ассета неизвестен, проверка пропускается; сбой stat тоже не
        валит обновление. Место нужно с запасом ASSET_SPACE_FACTOR: zip,
        распакованный payload и запас. Размеры в МиБ, округление вверх.
        """
        if (
            isinstance(self._asset_size, bool)
            or not isinstance(self._asset_size, int)
            or self._asset_size <= 0
        ):
            return None
        try:
            free = shutil.disk_usage(self._base_dir).free
        except OSError:
            return None
        mib = 1024 * 1024
        needed = self._asset_size * ASSET_SPACE_FACTOR
        if free >= needed:
            return None
        needed_mib = (needed + mib - 1) // mib
        free_mib = (free + mib - 1) // mib
        return tr(
            "updater.not_enough_space",
            needed_mib=needed_mib,
            free_mib=free_mib,
        )

    def _cleanup_staging(self) -> None:
        """Удаляет папку staging целиком (идемпотентно).

        В start() поля ещё пусты, а папка могла остаться от прошлого запуска,
        поэтому при отсутствии _staging_dir удаляется штатная <BASE>\\_update.
        """
        self._close_zip_file()
        staging_dir = self._staging_dir or (self._base_dir / UPDATE_DIR_NAME)
        self._staging_dir = None
        self._zip_path = None
        self._payload_dir = None
        shutil.rmtree(staging_dir, ignore_errors=True)

    def _cleanup_legacy(self) -> None:
        """Удаляет следы старых версий в %LOCALAPPDATA% (только Windows).

        Единственное место модуля, где читается LOCALAPPDATA: рабочий код
        портативен. %TEMP% не трогаем — там мог остаться каталог ещё работающего
        старого экземпляра, а Windows чистит TEMP сам. Ошибки — только
        log.warning, без диалогов и без исключений наружу.
        """
        if sys.platform != "win32":
            return
        local_appdata = os.environ.get("LOCALAPPDATA")
        if not local_appdata:
            return
        legacy_root = Path(local_appdata).joinpath(*LEGACY_APP_PARTS)
        parent = legacy_root.parent
        try:
            base = self._base_dir.resolve()
        except OSError:
            base = self._base_dir
        if legacy_root == base or legacy_root in base.parents:
            # Плеер сам лежит внутри служебной папки — удалять её нельзя
            log.warning(
                "Служебная папка прошлой версии совпадает с папкой плеера: %s", legacy_root
            )
            return
        removed = 0
        try:
            if legacy_root.is_dir():
                shutil.rmtree(legacy_root)
                removed += 1
        except OSError as error:
            log.warning(
                "Не удалось удалить служебную папку прошлой версии %s: %s", legacy_root, error
            )
        try:
            if parent.is_dir() and parent != base:
                # Удастся только если пусто: чужие данные в %LOCALAPPDATA%\Trenfopeus не трогаем
                parent.rmdir()
                removed += 1
        except OSError:
            pass
        if removed:
            self._log_line(f"Удалены служебные папки прошлых версий: {removed}")

    # --- Установка ---

    def _install(self) -> None:
        """Распаковка payload, запись помощника в корень плеера и его запуск."""
        if self._zip_path is None or self._staging_dir is None or self._payload_dir is None:
            raise UpdateError(tr("updater.install_missing_paths"))
        self._log_line(
            f"Установка обновления: распаковка {self._zip_path} в {self._payload_dir}"
        )
        self._extract_payload(self._zip_path, self._payload_dir)
        # Помощник — в корне плеера, а не в staging: из _update он не смог бы
        # удалить папку вместе с собой, а robocopy считал бы его частью источника.
        script_path = self._base_dir / APPLY_SCRIPT_NAME
        # ASCII + CRLF: батник не зависит ни от кодовой страницы консоли, ни от
        # переносов строк исходника (cmd.exe с одним LF путает метки и goto)
        script_path.write_bytes(
            APPLY_SCRIPT.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii")
        )
        try:
            subprocess.Popen(
                [
                    "cmd.exe",
                    "/c",
                    str(script_path),
                    str(os.getpid()),
                    str(self._base_dir),
                    str(self._payload_dir),
                    str(self._staging_dir),
                ],
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
        except OSError as error:
            # Батник уже записан: без запуска он никому не нужен
            try:
                script_path.unlink()
            except OSError:
                pass
            raise UpdateError(tr("updater.helper_start_failed")) from error
        self._log_line(f"Помощник обновления запущен: {script_path}")

    def _extract_payload(self, zip_path: Path, target: Path) -> None:
        """Распаковка с защитой от zip-slip и zip-бомбы; требует Trenfopeus.exe."""
        target.mkdir(parents=True, exist_ok=True)
        target_root = target.resolve()
        with zipfile.ZipFile(zip_path) as archive:
            entries: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
            total_bytes = 0
            for info in archive.infolist():
                if info.is_dir():
                    continue  # каталоги создаются родителями файлов
                parts = self._safe_entry_parts(info.filename)
                total_bytes += max(info.file_size, 0)
                if total_bytes > MAX_PAYLOAD_BYTES:
                    raise UpdateError(tr("updater.archive_too_big"))
                entries.append((info, parts))
            for info, parts in entries:
                destination = target.joinpath(*parts)
                try:
                    resolved = destination.resolve()
                    inside = os.path.commonpath([str(target_root), str(resolved)]) == str(
                        target_root
                    )
                except (OSError, ValueError) as error:
                    raise UpdateError(tr("updater.archive_invalid_path")) from error
                if not inside:
                    raise UpdateError(tr("updater.archive_invalid_path"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                archive.extract(info, target)
        if not (target / EXECUTABLE_NAME).is_file():
            raise UpdateError(tr("updater.archive_no_exe"))

    @staticmethod
    def _safe_entry_parts(name: str) -> tuple[str, ...]:
        """Имя записи архива → части пути; абсолютные пути и ".." отклоняются."""
        if not name or name.startswith(("/", "\\")):
            raise UpdateError(tr("updater.archive_invalid_path"))
        if os.path.splitdrive(name)[0]:
            raise UpdateError(tr("updater.archive_absolute_path"))
        # zip всегда хранит прямые слеши; обратные — на случай «самодельных» архивов
        parts = tuple(
            part
            for part in PurePosixPath(name.replace("\\", "/")).parts
            if part not in ("", ".")
        )
        if not parts:
            raise UpdateError(tr("updater.archive_invalid_filename"))
        if ".." in parts:
            raise UpdateError(tr("updater.archive_outside_path"))
        return parts

    # --- Внутреннее: права на запись, временные файлы ---

    def _can_write_base_dir(self) -> bool:
        """Проверка записи в папку программы: пробный файл, затем удаление."""
        try:
            probe = tempfile.NamedTemporaryFile(
                dir=self._base_dir, prefix=".write_test_", delete=False
            )
            probe.close()
            os.remove(probe.name)
        except OSError:
            return False
        return True

    def _fail_install(self, message: str) -> None:
        """Откат установки: staging в мусор, состояние idle, сигнал причины."""
        self._cleanup_staging()
        self._state = "idle"
        self._fail(message)

    def _fail(self, message: str) -> None:
        """Пользовательская ошибка: тот же текст уходит в update.log и в сигнал."""
        self._log_line(message)
        self.updateFailed.emit(message)

    def _log_line(self, message: str) -> None:
        """Дописывает строку с отметкой времени в <base_dir>/update.log.

        Никогда не бросает: нет прав/диска — только log.warning. Файл не держим
        открытым (один open на строку), журнал переживает удаление staging.
        После успешной дозаписи журнал обрезается до UPDATE_LOG_MAX_LINES строк
        (в это число входят и строки помощника update_apply.bat).
        """
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        path = self._base_dir / UPDATE_LOG_NAME
        written = False
        try:
            with open(path, "a", encoding="utf-8", newline="\n") as stream:
                stream.write(f"{stamp} {message}\n")
            written = True
        except OSError as error:
            log.warning("Не удалось записать журнал обновления %s: %s", path, error)
        if written:
            self._trim_update_log()

    def _trim_update_log(self) -> None:
        """Оставляет в update.log только последние UPDATE_LOG_MAX_LINES строк.

        Запись атомарная: update.log.tmp → os.replace, кодировка utf-8, newline="\\n".
        Файла нет/строк не больше лимита — перезаписи нет. Любая OSError — только
        log.warning (журнал не критичен). Из _log_line не вызывается — только наоборот.
        """
        path = self._base_dir / UPDATE_LOG_NAME
        if not path.exists():
            return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            log.warning("Не удалось прочитать журнал обновления %s: %s", path, error)
            return
        lines = text.splitlines()
        if len(lines) <= UPDATE_LOG_MAX_LINES:
            return
        keep = lines[-UPDATE_LOG_MAX_LINES:]
        tmp_path = path.with_name(path.name + ".tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as stream:
                stream.write("\n".join(keep) + "\n")
            os.replace(tmp_path, path)
        except OSError as error:
            log.warning("Не удалось обрезать журнал обновления %s: %s", path, error)
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _close_zip_file(self) -> None:
        """Закрывает QFile скачанного архива (идемпотентно)."""
        file = self._zip_file
        self._zip_file = None
        if file is None:
            return
        try:
            if file.isOpen():
                file.close()
        except RuntimeError:
            log.warning("Файл обновления уже недоступен при закрытии")
