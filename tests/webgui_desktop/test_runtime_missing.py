#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""WebView2 缺失时只显示原生提示，不建窗、不回退 MSHTML。"""

import sys
import types

import pytest

from modules.webgui import host as host_module
from modules.webgui.host import Host


class _FakeWebview:
    """记录建窗与启动调用的 pywebview 替身，不加载真实渲染器。"""

    def __init__(self):
        self.created = []
        self.started = []

    def create_window(self, *args, **kwargs):
        """记录建窗请求并返回空窗口替身。"""
        self.created.append((args, kwargs))
        return types.SimpleNamespace(events=types.SimpleNamespace())

    def start(self, **kwargs):
        """记录启动请求。"""
        self.started.append(kwargs)


def _host(webview, *, message_box, open_url, probe):
    """构造只覆盖启动分流所需依赖的宿主。

    Args:
        webview: pywebview 模块替身。
        message_box: 原生提示记录器。
        open_url: 外部链接记录器。
        probe: WebView2 探测函数。

    Returns:
        Host: 已注入替身的宿主。
    """
    return Host(
        types.SimpleNamespace(), types.SimpleNamespace(),
        webview_module=webview, webview2_probe=probe,
        message_box=message_box, open_url=open_url)


@pytest.fixture(autouse=True)
def fixed_pywebview_version(monkeypatch):
    """固定版本检查，避免测试依赖本机安装版本。"""
    monkeypatch.setattr(
        host_module, '_installed_webview_version',
        lambda: host_module.EXPECTED_WEBVIEW_VERSION)


def test_missing_webview2_shows_native_prompt_without_window():
    webview = _FakeWebview()
    messages = []
    opened = []

    _host(
        webview,
        message_box=lambda text, caption, style: (
            messages.append((text, caption, style)), host_module.IDOK)[1],
        open_url=opened.append,
        probe=lambda: False,
    ).run(types.SimpleNamespace())

    assert webview.created == []
    assert webview.started == []
    assert len(messages) == 1
    text, caption, _ = messages[0]
    assert 'WebView2' in text
    assert caption == host_module.TITLE
    assert 'MSHTML' not in text.upper()
    assert opened == [host_module.WEBVIEW2_DOWNLOAD_URL]


def test_missing_webview2_cancel_does_not_open_download():
    webview = _FakeWebview()
    opened = []

    _host(
        webview,
        message_box=lambda text, caption, style: 2,
        open_url=opened.append,
        probe=lambda: False,
    ).run(types.SimpleNamespace())

    assert webview.created == []
    assert webview.started == []
    assert opened == []


def test_webview2_probe_false_without_registry(monkeypatch):
    class _MissingRegistry:
        """所有注册表键都视为缺失的 winreg 替身。"""

        HKEY_CURRENT_USER = 1
        HKEY_LOCAL_MACHINE = 2

        def OpenKey(self, hive, path):
            """模拟键缺失。

            Raises:
                OSError: 始终抛出，表示键不存在。
            """
            raise OSError(2, 'missing')

    monkeypatch.setitem(sys.modules, 'winreg', _MissingRegistry())

    assert host_module.webview2_installed() is False
