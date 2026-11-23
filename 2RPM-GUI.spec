# -*- mode: python ; coding: utf-8 -*-
"""2RPM 配置 GUI 最小宿主包：单文件、无控制台，内置 frontend/dist。"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()

analysis = Analysis(
    ['2RPM_gui.py'],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / 'frontend' / 'dist'), 'frontend/dist')],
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
    excludes=[],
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
)
