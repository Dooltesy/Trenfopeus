# -*- mode: python ; coding: utf-8 -*-
import os
import shutil

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('LICENSE', '.')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Trenfopeus',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Trenfopeus',
)

# Копируем нужные файлы и папки из репозитория прямо рядом с Trenfopeus.exe
dist_dir = os.path.join('dist', 'Trenfopeus')

files_to_copy = ['LICENSE', 'libmpv-2.dll', 'styles.qss', 'theme.json']
for file_name in files_to_copy:
    if os.path.exists(file_name):
        shutil.copy2(file_name, os.path.join(dist_dir, file_name))

folders_to_copy = ['Themes', 'Icons']
for folder_name in folders_to_copy:
    if os.path.exists(folder_name):
        shutil.copytree(folder_name, os.path.join(dist_dir, folder_name), dirs_exist_ok=True)

# Встроенные языковые файлы (шаг 86): копируются ТОЛЬКО поимённо — пользовательские
# и лишние файлы Languages/ в сборку не попадают
languages_dist_dir = os.path.join(dist_dir, 'Languages')
os.makedirs(languages_dist_dir, exist_ok=True)
for language_file in ('english.txt', 'russian.txt'):
    language_source = os.path.join('Languages', language_file)
    if os.path.exists(language_source):
        shutil.copy2(language_source, os.path.join(languages_dist_dir, language_file))
