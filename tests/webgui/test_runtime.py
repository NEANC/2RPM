#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""运行时环境识别测试：打包数据根与冻结标志。"""

import sys
import types
from pathlib import Path

from modules.webgui import runtime


def test_bundle_root_prefers_meipass(monkeypatch, tmp_path):
    """存在 sys._MEIPASS 时优先作为打包数据根。"""
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)

    assert runtime.bundle_root() == tmp_path


def test_bundle_root_uses_nuitka_main_module(monkeypatch, tmp_path):
    """Nuitka onefile 使用主模块 __file__ 所在的临时解包目录。"""
    monkeypatch.delattr(sys, '_MEIPASS', raising=False)
    main_file = tmp_path / '2RPM_gui.py'
    main_file.write_text('', encoding='utf-8')
    main = types.SimpleNamespace(__file__=str(main_file))
    monkeypatch.setitem(sys.modules, '__main__', main)
    monkeypatch.setattr(runtime, 'is_nuitka', lambda: True)

    assert runtime.bundle_root() == tmp_path


def test_bundle_root_falls_back_to_repository(monkeypatch):
    """既非 PyInstaller 也非 Nuitka 时回退到仓库根目录。"""
    monkeypatch.delattr(sys, '_MEIPASS', raising=False)
    monkeypatch.setattr(runtime, 'is_nuitka', lambda: False)

    expected = Path(runtime.__file__).resolve().parents[2]

    assert runtime.bundle_root() == expected


def test_is_frozen_detects_pyinstaller_and_nuitka(monkeypatch):
    """冻结标志同时识别 PyInstaller 与 Nuitka 两种打包方式。"""
    monkeypatch.delattr(sys, 'frozen', raising=False)
    monkeypatch.delattr(sys, '_MEIPASS', raising=False)
    monkeypatch.setattr(runtime, 'is_nuitka', lambda: False)
    assert runtime.is_frozen() is False

    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    assert runtime.is_frozen() is True
    monkeypatch.delattr(sys, 'frozen', raising=False)

    monkeypatch.setattr(sys, '_MEIPASS', '/tmp/meipass', raising=False)
    assert runtime.is_frozen() is True
    monkeypatch.delattr(sys, '_MEIPASS', raising=False)

    monkeypatch.setattr(runtime, 'is_nuitka', lambda: True)
    assert runtime.is_frozen() is True
