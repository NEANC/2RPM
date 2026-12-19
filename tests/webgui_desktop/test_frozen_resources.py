#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结 GUI 资源与生命周期：PE 子系统、配对身份、解包与冷启动。"""

import io
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

import clr
import psutil

from desktop_support import GUI_TITLE
from desktop_support import IMAGE_SUBSYSTEM_CONSOLE
from desktop_support import IMAGE_SUBSYSTEM_WINDOWS_GUI
from desktop_support import MeiSampler
from desktop_support import conhost_children
from desktop_support import has_attached_console
from desktop_support import mei_dirs
from desktop_support import new_mei_dirs
from desktop_support import pe_subsystem
from desktop_support import post_close
from desktop_support import record_metric
from desktop_support import restricted_env
from desktop_support import terminate
from desktop_support import unexpected_runtime_children
from desktop_support import wait_exit
from desktop_support import wait_for_window
from desktop_support import webview_children
from desktop_support import window_owner
from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.webgui.build_identity import read_identity_resource

_WPF = (Path(os.environ['SystemRoot']) / 'Microsoft.NET' / 'Framework64'
        / 'v4.0.30319' / 'WPF')
clr.AddReference(str(_WPF / 'UIAutomationClient.dll'))
clr.AddReference(str(_WPF / 'UIAutomationTypes.dll'))

from System import IntPtr
from System.Windows.Automation import AutomationElement
from System.Windows.Automation import Condition
from System.Windows.Automation import ControlType
from System.Windows.Automation import ElementNotAvailableException
from System.Windows.Automation import PropertyCondition
from System.Windows.Automation import TreeScope


def _assert_webview_rendered(hwnd, timeout=10.0):
    """从目标窗口的 Web 文档确认 Vue 已执行并渲染主页，而非仅有进程。"""
    root = AutomationElement.FromHandle(IntPtr(hwnd))
    document_condition = PropertyCondition(
        AutomationElement.ControlTypeProperty, ControlType.Document)
    expected = {('Button', '新建配置'), ('Text', '当前配置'), ('Text', '配置检查'),
                ('Button', '启动 CLI')}
    deadline = time.monotonic() + timeout
    observed = set()
    while time.monotonic() < deadline:
        try:
            for document in root.FindAll(TreeScope.Descendants, document_condition):
                observed = {
                    (element.Current.ControlType.ProgrammaticName.split('.')[-1],
                     element.Current.Name)
                    for element in document.FindAll(
                        TreeScope.Descendants, Condition.TrueCondition)}
                if expected <= observed:
                    return
        except ElementNotAvailableException:
            # Vue 首次渲染会替换加载节点，下一轮从同一窗口重新采集完整文档。
            observed = set()
        time.sleep(0.05)
    raise AssertionError(f'WebView2 未渲染冻结主页：缺少 {expected - observed}')


def _write_clean_config(path):
    """写入一份可被冻结 GUI 直接打开的完整配置。

    Args:
        path: 目标配置文件路径。
    """
    stream = io.StringIO()
    _make_write_yaml().dump(
        get_default_config(for_file_creation=True), stream)
    path.write_text(stream.getvalue(), encoding='utf-8')


def _launch_gui(executable, cwd, arguments=()):
    """以收敛环境启动冻结 GUI，不重定向到管道。

    Args:
        executable: GUI 可执行文件路径。
        cwd: 无关工作目录。
        arguments: 附加参数序列。

    Returns:
        subprocess.Popen: 已启动的 GUI 进程。
    """
    return subprocess.Popen(
        [str(executable), *arguments], cwd=str(cwd), env=restricted_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)


def _wait_mei_cleared(baseline, timeout=5.0):
    """等待本次启动的解包目录被清理。

    Args:
        baseline: 启动前的解包目录集合。
        timeout: 最长等待秒数。

    Returns:
        set: 仍未清理的解包目录。
    """
    deadline = time.monotonic() + timeout
    remaining = new_mei_dirs(baseline)
    while remaining and time.monotonic() < deadline:
        time.sleep(0.1)
        remaining = new_mei_dirs(baseline)
    return remaining


def test_pair_identities_and_subsystems(paired_package):
    gui = paired_package['gui']
    cli = paired_package['cli']

    assert pe_subsystem(gui) == IMAGE_SUBSYSTEM_WINDOWS_GUI
    assert pe_subsystem(cli) == IMAGE_SUBSYSTEM_CONSOLE

    gui_identity = read_identity_resource(gui)
    cli_identity = read_identity_resource(cli)
    assert gui_identity is not None and cli_identity is not None
    assert gui_identity.product == '2RPM'
    assert cli_identity.product == '2RPM'
    assert gui_identity.component == 'gui'
    assert cli_identity.component == 'cli'
    assert gui_identity.architecture == cli_identity.architecture
    assert gui_identity.tool == 'PyInstaller'
    assert cli_identity.tool in ('PyInstaller', 'Nuitka')
    assert gui_identity == paired_package['gui_identity']
    assert cli_identity == paired_package['cli_identity']


def test_frozen_gui_starts_from_copied_package(paired_package):
    """确认复制包能起窗并拉起 WebView2；不验证入口与分块实际渲染。"""
    gui = paired_package['gui']
    cwd = paired_package['cwd']
    baseline = mei_dirs()
    sampler = MeiSampler(baseline)
    sampler.start()
    started = time.monotonic()
    process = _launch_gui(gui, cwd)
    try:
        hwnd, _ = wait_for_window(
            process.pid, GUI_TITLE, timeout=20.0, require_webview2=True)
        cold_ms = (time.monotonic() - started) * 1000
        assert hwnd is not None, '冻结 GUI 未在 20s 内显示窗口与 WebView2'
        assert webview_children(process.pid), '未出现 msedgewebview2 子进程'
        assert not unexpected_runtime_children(process.pid), (
            f'进程树出现解释器或开发服务器：{unexpected_runtime_children(process.pid)}')
        sampler.stop()

        record_metric('gui_cold_start_ms', round(cold_ms, 1))
        record_metric('gui_exe_bytes', gui.stat().st_size)
        record_metric('gui_mei_peak_bytes', sampler.peak)
        record_metric('gui_webview_processes', len(webview_children(process.pid)))

        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(process, 15.0), '空草稿关闭未在 15s 内退出'

        remaining = _wait_mei_cleared(baseline)
        record_metric('gui_mei_remaining_after_empty_close', len(remaining))
        assert not remaining, f'空草稿退出后未清理解包目录：{remaining}'
    finally:
        terminate(process)
        sampler.stop()


def test_frozen_gui_serves_bundled_entry_and_assets(paired_package):
    """从复制包的实际 loopback 服务读取入口及其引用的静态分块。"""
    process = _launch_gui(paired_package['gui'], paired_package['cwd'])
    try:
        hwnd, _ = wait_for_window(
            process.pid, GUI_TITLE, timeout=20.0, require_webview2=True)
        assert hwnd is not None, '冻结 GUI 未显示窗口与 WebView2'
        deadline = time.monotonic() + 10.0
        ports = []
        while time.monotonic() < deadline and not ports:
            try:
                descendants = psutil.Process(process.pid).children(
                    recursive=True)
                for candidate in [psutil.Process(process.pid), *descendants]:
                    if candidate.name().lower() != '2rpm-gui.exe':
                        continue
                    ports.extend(connection.laddr.port for connection in
                                 candidate.net_connections(kind='tcp')
                                 if connection.status == 'LISTEN'
                                 and connection.laddr.ip == '127.0.0.1')
            except psutil.Error:
                ports.clear()
            if not ports:
                time.sleep(0.05)
        assert len(ports) == 1, f'冻结 GUI loopback 端口异常：{ports}'
        _assert_webview_rendered(hwnd)
        base = f'http://127.0.0.1:{ports[0]}'
        with urlopen(base + '/', timeout=5) as response:
            html = response.read().decode('utf-8')
        assert '<div id="app"></div>' in html
        assets = re.findall(r'(?:src|href)="(\./assets/[^\"]+)"', html)
        assert assets and any(asset.endswith('.js') for asset in assets)
        for asset in assets:
            with urlopen(base + '/' + asset[2:], timeout=5) as response:
                assert response.status == 200
                assert response.read(), f'冻结分块为空：{asset}'
        assert post_close(hwnd), '冻结 GUI 关闭请求失败'
        assert wait_exit(process, 15.0), '冻结 GUI 未在 15s 内退出'
    finally:
        terminate(process)


def test_frozen_stream_probe_reports_no_standard_streams(paired_package):
    """以不继承控制台句柄的方式启动冻结探针，实测标准流为 None。"""
    gui = paired_package['gui']
    cwd = paired_package['cwd']
    report = cwd / '流 状态.json'
    process = subprocess.Popen(
        [str(gui), '--internal-stream-probe', str(report)],
        cwd=str(cwd), env=restricted_env(),
        creationflags=subprocess.DETACHED_PROCESS)
    try:
        assert wait_exit(process, 30.0), '冻结标准流探针未在 30s 内退出'
        assert process.returncode == 0, '冻结标准流探针返回非零'
        payload = json.loads(report.read_text(encoding='utf-8'))
        assert payload['stdout'] is False, '冻结 GUI 的 sys.stdout 不是 None'
        assert payload['stderr'] is False, '冻结 GUI 的 sys.stderr 不是 None'
        assert payload['frozen'] is True, '冻结 GUI 未标记 frozen'
        record_metric('gui_stream_stdout_none', payload['stdout'] is False)
        record_metric('gui_stream_stderr_none', payload['stderr'] is False)
        record_metric('gui_stream_frozen', payload['frozen'])
    finally:
        terminate(process)


def test_frozen_gui_windowed_has_no_attached_console(paired_package):
    gui = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '干净 配置.yaml'
    _write_clean_config(config)
    baseline = mei_dirs()
    process = _launch_gui(gui, cwd, ('-c', str(config)))
    try:
        hwnd, _ = wait_for_window(
            process.pid, GUI_TITLE, timeout=20.0, require_webview2=True)
        assert hwnd is not None, '干净配置的冻结 GUI 未显示窗口'
        assert pe_subsystem(gui) == IMAGE_SUBSYSTEM_WINDOWS_GUI
        assert conhost_children(process.pid) == [], '窗口进程出现 conhost 子进程'
        app_pid = window_owner(hwnd)
        assert has_attached_console(app_pid) is False, '窗口进程附加了控制台'

        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(process, 15.0), '干净配置关闭未在 15s 内退出'
    finally:
        terminate(process)

    remaining = _wait_mei_cleared(baseline)
    record_metric('gui_mei_remaining_after_exit', len(remaining))
    assert not remaining, f'退出后未清理解包目录：{remaining}'
