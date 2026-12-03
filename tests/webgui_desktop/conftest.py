#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""桌面验收驱动：显式可执行文件、配对身份与临时发布目录。"""

import ctypes
import hashlib
import shutil
from ctypes import wintypes
from pathlib import Path

import pytest

from modules.webgui.build_identity import read_identity_resource

_USER32 = ctypes.WinDLL('user32', use_last_error=True)
_USER32.OpenInputDesktop.argtypes = [
    wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_USER32.OpenInputDesktop.restype = wintypes.HANDLE
_USER32.CloseDesktop.argtypes = [wintypes.HANDLE]
_USER32.CloseDesktop.restype = wintypes.BOOL

_DESKTOP_READOBJECTS = 0x0001
_REQUIRED_TOOL = 'PyInstaller'
_CHUNK = 1024 * 1024


def pytest_addoption(parser):
    """注册桌面验收参数；保留独立 worker 验证包入口。

    Args:
        parser: pytest 参数解析器。
    """
    parser.addoption(
        '--worker-smoke-exe', default=None, metavar='PATH',
        help='worker 通信验证包 2RPM-GUI.exe 的绝对路径')
    parser.addoption(
        '--nonreading-probe-exe', default=None, metavar='PATH',
        help='独立冻结非读取管道探针的绝对路径')
    parser.addoption(
        '--gui-exe', default=None, metavar='PATH',
        help='完整配对包中的 GUI 可执行文件路径')
    parser.addoption(
        '--cli-exe', default=None, metavar='PATH',
        help='同次同源码构建的 CLI 可执行文件路径')
    parser.addoption(
        '--require-desktop', action='store_true', default=False,
        help='声明本次运行为桌面验收，必须提供 GUI 与 CLI')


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


def _provided_path(request, option):
    """读取显式传入的路径；未传入时为 None，传入但不可用时直接失败。

    Args:
        request: pytest 会话请求对象。
        option: 参数名。

    Returns:
        Path | None: 已确认存在的文件路径。
    """
    value = request.config.getoption(option)
    if not value:
        return None
    path = Path(value)
    if not path.is_file():
        pytest.fail(f'{option} 指向的文件不存在：{path}')
    return path


def _read_identity(path, option):
    """读取可执行文件的四字段构建身份；缺失时直接失败。

    Args:
        path: 可执行文件路径。
        option: 参数名，用于失败信息。

    Returns:
        BuildIdentity: 已读取的构建身份。
    """
    identity = read_identity_resource(path)
    if identity is None:
        pytest.fail(f'{option} 读取不到构建身份：{path}')
    return identity


def _require_mz(path, option):
    """确认显式传入的文件是 Windows 可执行文件。

    只校验 MZ 头，不要求内嵌构建身份，兼容任务 9 早期的验证包。

    Args:
        path: 文件路径。
        option: 参数名，用于失败信息。
    """
    with Path(path).open('rb') as stream:
        header = stream.read(2)
    if header != b'MZ':
        pytest.fail(f'{option} 不是 Windows 可执行文件（缺少 MZ 头）：{path}')


def _sha256(path):
    """计算文件 SHA-256。

    Args:
        path: 文件路径。

    Returns:
        str: 十六进制摘要。
    """
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()


@pytest.fixture(scope='session', autouse=True)
def require_interactive_desktop():
    """没有交互桌面时让所有冻结门槛失败，避免用跳过冒充通过。"""
    if not _has_interactive_desktop():
        pytest.fail('当前会话没有交互桌面：桌面验收未执行')


@pytest.fixture(scope='session', autouse=True)
def validate_desktop_options(request):
    """显式传入的可执行文件必须存在且带身份；声明验收时两者齐全。"""
    gui = _provided_path(request, '--gui-exe')
    cli = _provided_path(request, '--cli-exe')
    worker = _provided_path(request, '--worker-smoke-exe')
    if worker is not None:
        _require_mz(worker, '--worker-smoke-exe')
    if request.config.getoption('--require-desktop'):
        if gui is None or cli is None:
            pytest.fail('--require-desktop 需要同时提供 --gui-exe 与 --cli-exe')
    if gui is not None:
        _read_identity(gui, '--gui-exe')
    if cli is not None:
        _read_identity(cli, '--cli-exe')


@pytest.fixture(scope='session')
def gui_exe(request):
    """返回完整 GUI 可执行文件；缺失时失败而不是跳过。

    Args:
        request: pytest 会话请求对象。

    Returns:
        Path: 已确认存在的 GUI 路径。
    """
    path = _provided_path(request, '--gui-exe')
    if path is None:
        pytest.fail('缺少 --gui-exe：GUI 桌面验收未提供可执行文件')
    _read_identity(path, '--gui-exe')
    return path


@pytest.fixture(scope='session')
def cli_exe(request):
    """返回同源码 CLI 可执行文件；缺失时失败而不是跳过。

    Args:
        request: pytest 会话请求对象。

    Returns:
        Path: 已确认存在的 CLI 路径。
    """
    path = _provided_path(request, '--cli-exe')
    if path is None:
        pytest.fail('缺少 --cli-exe：CLI 独立性验收未提供可执行文件')
    _read_identity(path, '--cli-exe')
    return path


@pytest.fixture(scope='session')
def worker_smoke_exe(request):
    """返回 worker 验证包；优先独立包，未提供时回退完整 GUI。

    Args:
        request: pytest 会话请求对象。

    Returns:
        Path: 已存在的验证包路径。
    """
    path = _provided_path(request, '--worker-smoke-exe')
    if path is not None:
        _require_mz(path, '--worker-smoke-exe')
        return path
    path = _provided_path(request, '--gui-exe')
    if path is not None:
        return path
    pytest.fail(
        '缺少 --worker-smoke-exe 或 --gui-exe：冻结 worker 通信未验收')


@pytest.fixture(scope='session')
def nonreading_probe_exe(request):
    """返回独立冻结探针；缺失或与正式 GUI 相同时拒绝验收。"""
    path = _provided_path(request, '--nonreading-probe-exe')
    if path is None:
        pytest.fail('缺少 --nonreading-probe-exe：非读取管道未验收')
    _require_mz(path, '--nonreading-probe-exe')
    gui = _provided_path(request, '--gui-exe')
    if gui is not None and path.resolve() == gui.resolve():
        pytest.fail('非读取探针不能使用正式 GUI 可执行文件')
    return path


@pytest.fixture(scope='session')
def paired_package(gui_exe, cli_exe, tmp_path_factory):
    """把配对包复制到中文与空格目录，校验身份并返回安全运行上下文。

    Args:
        gui_exe: 完整 GUI 可执行文件。
        cli_exe: 同源码 CLI 可执行文件。
        tmp_path_factory: pytest 临时目录工厂。

    Returns:
        dict: 含 gui、cli、cwd 与 package 的发布目录上下文。
    """
    gui_identity = _read_identity(gui_exe, '--gui-exe')
    cli_identity = _read_identity(cli_exe, '--cli-exe')
    if gui_identity != cli_identity:
        pytest.fail(
            f'GUI 与 CLI 构建身份不一致：{gui_identity} != {cli_identity}')
    if gui_identity.tool != _REQUIRED_TOOL:
        pytest.fail(f'构建工具不是 {_REQUIRED_TOOL}：{gui_identity.tool}')

    base = tmp_path_factory.mktemp('发布 包')
    package = base / '发布 目录'
    unrelated = base / '无关 工作目录'
    package.mkdir()
    unrelated.mkdir()

    gui = package / gui_exe.name
    cli = package / cli_exe.name
    shutil.copy2(gui_exe, gui)
    shutil.copy2(cli_exe, cli)

    for source, target in ((gui_exe, gui), (cli_exe, cli)):
        if _sha256(source) != _sha256(target):
            pytest.fail(f'复制后的可执行文件摘要不一致：{target}')
        if read_identity_resource(target) is None:
            pytest.fail(f'复制后的可执行文件读不到构建身份：{target}')
    if (read_identity_resource(gui) != gui_identity
            or read_identity_resource(cli) != cli_identity):
        pytest.fail('复制后的构建身份与源文件不一致')

    return {
        'gui': gui,
        'cli': cli,
        'cwd': unrelated,
        'package': package,
        'identity': gui_identity,
    }
