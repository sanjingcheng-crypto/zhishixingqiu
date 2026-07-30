# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


root = Path(SPECPATH).resolve()
hiddenimports = []
for package in (
    "bs4",
    "emoji",
    "markdownify",
    "pyautogui",
    "pycaw",
    "sounddevice",
    "soundfile",
    "win32com",
):
    hiddenimports.extend(collect_submodules(package))

datas = [
    (str(root / "vendor" / "playwright-browsers" / "chromium-1228"), "vendor/playwright-browsers/chromium-1228"),
    (str(root / "vendor" / "zsxq-cli"), "vendor/zsxq-cli"),
    (str(root / "vendor" / "pyweixin"), "vendor/pyweixin"),
    (str(root / "vendor" / "licenses"), "vendor/licenses"),
    (str(root / "THIRD-PARTY-NOTICES.md"), "."),
    (str(root / "DEPENDENCIES.txt"), "."),
    (str(root / "星球转发助手-产品规格.md"), "."),
]

a = Analysis(
    [str(root / "packaging_entry.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy.tests", "pytest"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="星球转发助手",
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
    name="星球转发助手",
)
