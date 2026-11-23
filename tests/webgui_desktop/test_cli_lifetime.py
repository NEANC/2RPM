#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结 CLI 独立性：控制台子系统、GUI 退出与异常终止后仍存活。"""

import io
import json
import subprocess
import sys
import time
from pathlib import Path

from desktop_support import CREATE_NEW_CONSOLE
from desktop_support import GUI_TITLE
from desktop_support import IMAGE_SUBSYSTEM_CONSOLE
from desktop_support import kill_tree
from desktop_support import pe_subsystem
from desktop_support import post_close
from desktop_support import record_metric
from desktop_support import restricted_env
from desktop_support import terminate
from desktop_support import wait_exit
from desktop_support import wait_for_window
from modules.config import _make_write_yaml
from modules.config import get_default_config

_CLI_ALIVE_SECONDS = 1.5
_GUI_EXIT_SECONDS = 15.0


def _write_watch_config(path):
    """写入 watch 模式的长等待配置，避免 CLI 立即结束。

    Args:
        path: 目标配置文件路径。
    """
    config = get_default_config(for_file_creation=True)
    config['monitor']['mode'] = 'watch'
    config['monitor']['target'] = 'notepad.exe'
    config['monitor']['common']['max_wait'] = '60m'
    config['monitor']['common']['check_interval'] = '1s'
    stream = io.StringIO()
    _make_write_yaml().dump(config, stream)
    path.write_text(stream.getvalue(), encoding='utf-8')


def _start_cli(executable, config, cwd):
    """在新控制台启动冻结 CLI，标准流沿用新控制台。

    Args:
        executable: CLI 可执行文件路径。
        config: 配置文件路径。
        cwd: 无关工作目录。

    Returns:
        subprocess.Popen: 已启动的 CLI 进程。
    """
    return subprocess.Popen(
        [str(executable), '-c', str(config)], cwd=str(cwd),
        stdin=None, stdout=None, stderr=None,
        creationflags=CREATE_NEW_CONSOLE)


def _start_gui(executable, config, cwd):
    """启动冻结 GUI 并等待可见窗口。

    Args:
        executable: GUI 可执行文件路径。
        config: 干净配置文件路径。
        cwd: 无关工作目录。

    Returns:
        tuple[subprocess.Popen, int]: GUI 进程与其窗口句柄。
    """
    process = subprocess.Popen(
        [str(executable), '-c', str(config)], cwd=str(cwd),
        env=restricted_env(), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    hwnd, _ = wait_for_window(
        process.pid, GUI_TITLE, timeout=20.0, require_webview2=True)
    if hwnd is None:
        terminate(process)
        raise AssertionError('冻结 GUI 未在 20s 内显示窗口')
    return process, hwnd


def test_frozen_cli_is_console_and_survives_gui_close(paired_package):
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)

    assert pe_subsystem(cli_path) == IMAGE_SUBSYSTEM_CONSOLE
    cli = _start_cli(cli_path, config, cwd)
    gui = None
    try:
        time.sleep(_CLI_ALIVE_SECONDS)
        assert cli.poll() is None, '冻结 CLI 启动后立即退出'

        gui, hwnd = _start_gui(gui_path, config, cwd)
        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(gui, _GUI_EXIT_SECONDS), 'GUI 未在 15s 内正常退出'
        time.sleep(0.5)
        assert cli.poll() is None, 'GUI 正常退出后冻结 CLI 被终止'
        record_metric('cli_survived_gui_close', True)
    finally:
        terminate(cli)
        if gui is not None:
            terminate(gui)


def test_frozen_cli_survives_gui_termination(paired_package):
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)

    cli = _start_cli(cli_path, config, cwd)
    gui = None
    try:
        time.sleep(_CLI_ALIVE_SECONDS)
        assert cli.poll() is None, '冻结 CLI 启动后立即退出'

        gui, _ = _start_gui(gui_path, config, cwd)
        kill_tree(gui)
        assert wait_exit(gui, 10.0), 'GUI 未能被异常终止'
        time.sleep(0.5)
        assert cli.poll() is None, 'GUI 被异常终止后冻结 CLI 被连带终止'
        record_metric('cli_survived_gui_termination', True)
    finally:
        terminate(cli)
        if gui is not None:
            terminate(gui)


def test_sandbox_cli_control(tmp_path):
    script = Path(__file__).resolve().parents[1] / 'webgui' / 'fixtures'
    script = script / 'sandbox_cli.py'
    report = tmp_path / '控制台 报告.json'
    process = subprocess.Popen(
        [sys.executable, str(script), '--hold', '5', '--report', str(report)],
        stdin=None, stdout=None, stderr=None,
        creationflags=CREATE_NEW_CONSOLE)
    try:
        deadline = time.monotonic() + 5.0
        while not report.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert report.is_file(), '控制组探针未写出报告'
        payload = json.loads(report.read_text(encoding='utf-8'))
        assert payload['console'] is True, '控制组探针未识别到独立控制台'
        assert process.poll() is None, '控制组探针未能保持存活'
    finally:
        terminate(process)
    assert process.poll() is not None, '控制组探针未能被回收'
