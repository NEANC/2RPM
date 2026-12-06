# -*- mode: python ; coding: utf-8 -*-
"""2RPM 配置 GUI 最小宿主包：单文件、无控制台，内置 frontend/dist。"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()

# 身份版本资源由 tools/build_webgui.py 生成；缺失时保持原有打包行为
version_file = ROOT / 'build' / 'webgui' / 'identity_version.txt'
version_info = str(version_file) if version_file.is_file() else None

analysis = Analysis(
    ['2RPM_gui.py'],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / 'frontend' / 'dist'), 'frontend/dist'),
        (str(ROOT / 'modules' / 'webgui' / 'update_helper.ps1'),
         'modules/webgui'),
    ],
    hiddenimports=[
        'webview',
        'webview.platforms.winforms',
        'modules.webgui.worker',
        'modules.webgui.worker_protocol',
        'modules.webgui.worker_transport',
        'modules.webgui.test_actions',
        'onepush',
        'ruamel.yaml',
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        'tkinter',
        'PyQt5',
        'PyQt6',
        'PySide2',
        'PySide6',
        'webview.platforms.cef',
        'webview.platforms.gtk',
        'webview.platforms.mshtml',
        'webview.platforms.qt',
        'webview.platforms.tk',
    ],
    noarchive=False,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name='2RPM-GUI',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    version=version_info,
)
