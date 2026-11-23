#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结 worker 门槛：注册验证包参数，缺失或没有交互桌面时直接失败。"""

import ctypes
from ctypes import wintypes
from pathlib import Path

import pytest

_USER32 = ctypes.WinDLL('user32', use_last_error=True)
_USER32.OpenInputDesktop.argtypes = [
    wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_USER32.OpenInputDesktop.restype = wintypes.HANDLE
_USER32.CloseDesktop.argtypes = [wintypes.HANDLE]
_USER32.CloseDesktop.restype = wintypes.BOOL

_DESKTOP_READOBJECTS = 0x0001


def pytest_addoption(parser):
    """注册冻结 worker 验证包路径参数。

    Args:
        parser: pytest 参数解析器。
    """
    parser.addoption(
        '--worker-smoke-exe', default=None, metavar='PATH',
        help='worker 通信验证包 2RPM-GUI.exe 的绝对路径')


def _has_interactive_desktop():
    """判断当前会话能否打开输入桌面。

    Returns:
        bool: 有交互桌面时为 True。
    """
    desktop = _USER32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not desktop:
        return False
    _USER32.CloseDesktop(desktop)
    return True


@pytest.fixture(scope='session')
def worker_smoke_exe(request):
    """返回验证包路径；缺失时失败而不是跳过。

    Args:
        request: pytest 会话请求对象。

    Returns:
        Path: 已存在的验证包路径。
    """
    value = request.config.getoption('--worker-smoke-exe')
    if not value:
        pytest.fail('缺少 --worker-smoke-exe：冻结 worker 通信未验收')
    path = Path(value)
    if not path.is_file():
        pytest.fail(f'worker 通信验证包不存在：{path}')
    return path


@pytest.fixture(scope='session', autouse=True)
def require_interactive_desktop():
    """没有交互桌面时让所有冻结门槛失败，避免用跳过冒充通过。"""
    if not _has_interactive_desktop():
        pytest.fail('当前会话没有交互桌面：冻结 worker 通信未验收')
