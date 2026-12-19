#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结资源证明不得依赖短连接恰好仍处于 ESTABLISHED。"""

import ctypes
from ctypes import wintypes
from types import SimpleNamespace

import psutil
import pytest

import test_frozen_resources as resources


def test_resources_loaded_after_short_connections_close(
        paired_package, monkeypatch):
    """隐藏瞬时连接，保留真实监听端口、冻结 GUI 与 WebView2 加载。"""
    original = psutil.Process.net_connections

    def without_established(process, kind='inet'):
        """模拟采样发生在 HTTP/1.0 短连接结束之后。"""
        return [connection for connection in original(process, kind=kind)
                if connection.status != psutil.CONN_ESTABLISHED]

    monkeypatch.setattr(psutil.Process, 'net_connections', without_established)
    resources.test_frozen_gui_serves_bundled_entry_and_assets(paired_package)


def test_native_window_without_web_document_is_rejected():
    """只有同名原生窗口不能冒充 WebView2 已加载并渲染的页面。"""
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    hwnd = user32.CreateWindowExW(
        0, 'STATIC', resources.GUI_TITLE, 0, 0, 0, 200, 100,
        None, None, None, None)
    assert hwnd
    try:
        with pytest.raises(AssertionError, match='WebView2 未渲染冻结主页'):
            resources._assert_webview_rendered(hwnd, timeout=0.1)
    finally:
        user32.DestroyWindow(hwnd)


def test_render_sampling_retries_replaced_loading_node(monkeypatch):
    """加载节点失效后重新采样，同一份文档必须包含全部主页控件。"""
    samples = []

    def find_elements(*args):
        """第一帧失效，第二帧才返回完整的主页。"""
        samples.append(1)
        if len(samples) == 1:
            raise resources.ElementNotAvailableException()
        return [
            SimpleNamespace(Current=SimpleNamespace(
                ControlType=SimpleNamespace(ProgrammaticName='ControlType.' + kind),
                Name=name))
            for kind, name in [('Button', '新建配置'), ('Text', '当前配置'),
                               ('Text', '配置检查'), ('Button', '启动 CLI')]
        ]

    document = SimpleNamespace(FindAll=find_elements)
    root = SimpleNamespace(FindAll=lambda *_: [document])
    monkeypatch.setattr(resources, 'AutomationElement', SimpleNamespace(
        FromHandle=lambda _: root,
        ControlTypeProperty=resources.AutomationElement.ControlTypeProperty))
    resources._assert_webview_rendered(1, timeout=1.0)
    assert len(samples) == 2
