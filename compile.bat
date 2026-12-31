@echo off
chcp 65001 > nul
set "PATH=%PATH%;C:\Program Files\GitHub CLI"
setlocal EnableExtensions
cd /d "%~dp0"

rem Пути/labels/errorlevel: любой сбой — немедленный выход с кодом 1.
set "APP_DIR=dist\Trenfopeus"
set "ZIP_PATH=dist\Trenfopeus_update.zip"
set "INFO_PATH=dist\Trenfopeus_update.json"
set "SPEC=Trenfopeus.spec"

echo 1. Останавливаем запущенный плеер этой папки...
rem Играющий плеер держит свои файлы открытыми, поэтому его надо снять до удаления
rem dist\Trenfopeus. Убийство по ИМЕНИ образа (/IM) здесь недопустимо: оно гасит ВСЕ
rem копии Trenfopeus.exe, включая открытый экземпляр из другой папки. Поэтому путь
rem передаётся явно, а app.player_process сверяет ПОЛНЫЙ путь образа процесса.
set "PLAYER_EXE=%CD%\%APP_DIR%\Trenfopeus.exe"
python -m app.player_process --stop "%PLAYER_EXE%"
if errorlevel 1 (
    echo [ОШИБКА] Плеер этой папки не закрылся, закройте его вручную.
    goto :fail
)
timeout /t 1 /nobreak >nul 2>nul

echo 2. Удаляем старые артефакты прошлой сборки...
if exist "%ZIP_PATH%" del /f /q "%ZIP_PATH%"
if exist "%INFO_PATH%" del /f /q "%INFO_PATH%"
if exist "%APP_DIR%" rmdir /S /Q "%APP_DIR%"
if exist "%APP_DIR%" (
    echo [ОШИБКА] Папка %APP_DIR% занята другим процессом.
    echo Закройте проводник или терминал с текущим каталогом в этой папке, либо Trenfopeus.exe.
    goto :fail
)

echo 3. Компиляция Trenfopeus.exe...
python -m PyInstaller --noconfirm "%SPEC%"
if errorlevel 1 (
    echo [ОШИБКА] PyInstaller не собрал приложение.
    goto :fail
)

echo 4. Проверка результата сборки...
if not exist "%APP_DIR%\Trenfopeus.exe" (
    echo [ОШИБКА] В сборке нет файла %APP_DIR%\Trenfopeus.exe
    goto :fail
)
if not exist "%APP_DIR%\_internal" (
    echo [ОШИБКА] В сборке нет папки %APP_DIR%\_internal
    goto :fail
)

echo 5. Сборка и проверка архива обновления...
python build_release.py
if errorlevel 1 (
    echo [ОШИБКА] Архив обновления не собран или не прошёл проверку.
    goto :fail
)

echo 6. Читаем версию сборки...
set "VER="
for /f "usebackq delims=" %%V in (`python -c "from app.version import APP_VERSION; print(APP_VERSION)"`) do set "VER=%%V"
if not defined VER (
    echo [ОШИБКА] Не удалось прочитать версию из app\version.py.
    goto :fail
)
echo Собрана версия %VER%. Тег релиза должен быть ровно %VER%.

set "TAG="
set /p "TAG=Введите тег релиза для загрузки на GitHub или нажмите Enter для пропуска: "
if not defined TAG goto :done

if not "%TAG%"=="%VER%" (
    echo [ОШИБКА] Тег "%TAG%" не совпадает с версией сборки %VER%.
    echo Иначе клиенты будут предлагать одно и то же обновление бесконечно.
    goto :fail
)
where gh >nul 2>nul
if errorlevel 1 (
    echo [ОШИБКА] GitHub CLI gh не найден в PATH. Релиз не опубликован.
    goto :fail
)

echo 7. Отправляем свежий исходный код в ветку main...
git add -A
if errorlevel 1 (
    echo [ОШИБКА] Не удалось подготовить изменения для git commit.
    goto :fail
)
git commit -m "Release %TAG%"
if errorlevel 1 (
    echo Изменений для коммита нет — продолжаем с текущим состоянием ветки main.
)
git push origin main
if errorlevel 1 (
    echo [ОШИБКА] Не удалось отправить исходный код в origin/main.
    goto :fail
)

gh release view "%TAG%" >nul 2>nul
if errorlevel 1 (
    echo 8. Публикуем новый релиз %TAG%...
    gh release create "%TAG%" "%ZIP_PATH%" --repo Dooltesy/Trenfopeus --title "%TAG%" --notes "Обновление %TAG%" --latest
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось опубликовать релиз %TAG% на GitHub.
        goto :fail
    )
) else (
    echo 8. Релиз %TAG% уже есть — обновляем ассет...
    gh release upload "%TAG%" "%ZIP_PATH%" --clobber
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось загрузить архив в существующий релиз %TAG%.
        goto :fail
    )
    gh release edit "%TAG%" --latest
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось пометить релиз %TAG% как latest.
        goto :fail
    )
)
echo Релиз %TAG% опубликован.

:done
echo.
echo Готово. Архив обновления: %ZIP_PATH%
pause
exit /b 0

:fail
echo.
echo Сборка прервана. Причина — в сообщении об ошибке выше.
pause
exit /b 1
