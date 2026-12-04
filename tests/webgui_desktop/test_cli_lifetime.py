#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结 CLI 独立性：控制台子系统、GUI 退出与异常终止后仍存活。"""

import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import clr
import psutil
import pytest

_WPF = (Path(os.environ['SystemRoot']) / 'Microsoft.NET' / 'Framework64'
        / 'v4.0.30319' / 'WPF')
clr.AddReference(str(_WPF / 'UIAutomationClient.dll'))
clr.AddReference(str(_WPF / 'UIAutomationTypes.dll'))

from System import IntPtr
from System.Windows.Automation import AutomationElement
from System.Windows.Automation import ControlType
from System.Windows.Automation import ElementNotAvailableException
from System.Windows.Automation import InvokePattern
from System.Windows.Automation import PropertyCondition
from System.Windows.Automation import TreeScope

from desktop_support import CREATE_NEW_CONSOLE
from desktop_support import CREATE_NO_WINDOW
from desktop_support import GUI_TITLE
from desktop_support import IMAGE_SUBSYSTEM_CONSOLE
from desktop_support import has_attached_console
from desktop_support import pe_subsystem
from desktop_support import post_close
from desktop_support import record_metric
from desktop_support import restricted_env
from desktop_support import terminate
from desktop_support import wait_exit
from desktop_support import wait_for_window
from desktop_support import window_owner
from modules.config import _make_write_yaml
from modules.config import get_default_config

_CLI_ALIVE_SECONDS = 1.5
_GUI_EXIT_SECONDS = 15.0
_SAMPLE_INTERVAL = 0.02
_CONSOLE_SCREEN_PROBE = '''
import ctypes
import json
import sys
from ctypes import wintypes

class COORD(ctypes.Structure):
    _fields_ = [('X', ctypes.c_short), ('Y', ctypes.c_short)]

class SMALL_RECT(ctypes.Structure):
    _fields_ = [('Left', ctypes.c_short), ('Top', ctypes.c_short),
                ('Right', ctypes.c_short), ('Bottom', ctypes.c_short)]

class SCREEN_INFO(ctypes.Structure):
    _fields_ = [('dwSize', COORD), ('dwCursorPosition', COORD),
                ('wAttributes', wintypes.WORD), ('srWindow', SMALL_RECT),
                ('dwMaximumWindowSize', COORD)]

kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.AttachConsole.argtypes = [wintypes.DWORD]
kernel.AttachConsole.restype = wintypes.BOOL
kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
    wintypes.HANDLE]
kernel.CreateFileW.restype = wintypes.HANDLE
kernel.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE,
    ctypes.POINTER(SCREEN_INFO)]
kernel.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
kernel.ReadConsoleOutputCharacterW.argtypes = [wintypes.HANDLE,
    wintypes.LPWSTR, wintypes.DWORD, COORD, ctypes.POINTER(wintypes.DWORD)]
kernel.ReadConsoleOutputCharacterW.restype = wintypes.BOOL
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
kernel.CloseHandle.restype = wintypes.BOOL
kernel.FreeConsole.argtypes = []
kernel.FreeConsole.restype = wintypes.BOOL

kernel.FreeConsole()
if not kernel.AttachConsole(int(sys.argv[1])):
    raise ctypes.WinError(ctypes.get_last_error())
handle = kernel.CreateFileW('CONOUT$', 0x80000000, 3, None, 3, 0, None)
if handle == wintypes.HANDLE(-1).value:
    raise ctypes.WinError(ctypes.get_last_error())
try:
    info = SCREEN_INFO()
    if not kernel.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    width = info.srWindow.Right - info.srWindow.Left + 1
    lines = []
    for y in range(info.srWindow.Top, info.srWindow.Bottom + 1):
        buffer = ctypes.create_unicode_buffer(width + 1)
        count = wintypes.DWORD()
        if not kernel.ReadConsoleOutputCharacterW(
                handle, buffer, width, COORD(info.srWindow.Left, y),
                ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        lines.append(buffer[:count.value].rstrip())
    print(json.dumps('\\n'.join(lines), ensure_ascii=True))
finally:
    kernel.CloseHandle(handle)
    kernel.FreeConsole()
'''


def _read_console_screen(pid, expected, timeout=12.0):
    """独立进程只读附加已确认 CLI 的控制台，等待可见提示出现。"""
    deadline = time.monotonic() + timeout
    last_screen = ''
    last_error = ''
    while time.monotonic() < deadline:
        completed = subprocess.run(
            [sys.executable, '-c', _CONSOLE_SCREEN_PROBE, str(pid)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=10, creationflags=CREATE_NO_WINDOW)
        if completed.returncode != 0:
            last_error = completed.stderr
            time.sleep(0.1)
            continue
        last_error = ''
        last_screen = json.loads(completed.stdout)
        if expected in last_screen:
            return last_screen
        time.sleep(0.1)
    assert not last_error, f'控制台读屏失败：{last_error}'
    return last_screen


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


def _gui_owners(gui, hwnd):
    """记录 GUI 引导进程和窗口进程的身份，供按钮启动时检查父进程。"""
    return {(process.pid, process.create_time()) for process in (
        psutil.Process(gui.pid), psutil.Process(window_owner(hwnd)))}


def _cli_processes(executable):
    """按完整可执行路径枚举此测试配对目录内的 CLI 进程。"""
    return {
        process.pid: process for process in psutil.process_iter(['exe'])
        if process.info['exe'] and Path(process.info['exe']) == executable
    }


def _invoke_launch_cli(hwnd, sampler, timeout=10.0):
    """仅调用目标 GUI 的启动按钮，并在调用前记录创建时刻下界。"""
    root = AutomationElement.FromHandle(IntPtr(hwnd))
    document_condition = PropertyCondition(
        AutomationElement.ControlTypeProperty, ControlType.Document)
    button_condition = PropertyCondition(
        AutomationElement.ControlTypeProperty, ControlType.Button)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            for document in root.FindAll(TreeScope.Descendants,
                                         document_condition):
                for button in document.FindAll(TreeScope.Descendants,
                                               button_condition):
                    if (button.Current.Name == '启动 CLI'
                            and button.Current.IsEnabled):
                        sampler.launched_after = time.time() - 1
                        button.GetCurrentPattern(InvokePattern.Pattern).Invoke()
                        return
        except ElementNotAvailableException:
            time.sleep(0.05)
            continue
        time.sleep(0.05)
    raise AssertionError('目标 WebView2 文档中未找到可调用的启动 CLI 按钮')


class _GuiCliSampler:
    """按钮操作期间持续记录 GUI 进程树产生的 CLI 身份。"""

    def __init__(self, executable, owners):
        """保存配对 CLI 路径和已经确认的 GUI 引导/窗口进程身份。"""
        self.executable = executable
        self.owners = owners
        self.confirmed = {}
        self.launched_after = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _sample(self):
        """按点击时刻、原始父 PID 和仍存活父级的创建时间识别 CLI。"""
        for process in _cli_processes(self.executable).values():
            try:
                created = process.create_time()
                if (self.launched_after is None or created < self.launched_after
                        or not process.is_running()):
                    continue
                owners = {stamp for pid, stamp in self.owners
                          if pid == process.ppid()}
                if not owners:
                    continue
                parent = process.parent()
                if parent is not None and parent.create_time() not in owners:
                    continue
                self.confirmed[(process.pid, created)] = process
            except psutil.NoSuchProcess:
                continue

    def _run(self):
        """后台采样直到测试请求停止，同时保留最后一轮观察。"""
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(_SAMPLE_INTERVAL)
        self._sample()

    def start(self):
        """在 UIA 点击之前启动采样。"""
        self._thread.start()

    def stop(self):
        """停止并等待采样线程完成，供清理读取全部已确认身份。"""
        self._stop.set()
        self._thread.join(timeout=5)
        assert not self._thread.is_alive(), 'CLI 采样线程未结束'


def _wait_launched_cli(executable, sampler, timeout=15.0):
    """等待本次 GUI 已确认归属的 CLI，而不是任意同路径进程。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for process in list(sampler.confirmed.values()):
            if process.is_running():
                return process
        time.sleep(0.05)
    raise AssertionError('点击启动 CLI 后未创建同目录冻结 CLI')


def _terminate_launched_cli(confirmed):
    """只回收已确认归属的 CLI 身份，不按同路径差集清理。"""
    if confirmed is None:
        return
    try:
        process = psutil.Process(confirmed.pid)
        if (process.create_time() != confirmed.create_time()
                or not process.is_running()):
            return
        descendants = process.children(recursive=True)
        for child in reversed(descendants):
            child.terminate()
        process.terminate()
        _, alive = psutil.wait_procs(descendants + [process], timeout=10)
        for item in alive:
            item.kill()
        psutil.wait_procs(alive, timeout=10)
    except psutil.NoSuchProcess:
        return


def _stop_and_clean(sampler):
    """采样停稳后只清理已确认 PID 与创建时间的 CLI。"""
    if sampler is None:
        return
    sampler.stop()
    for process in sampler.confirmed.values():
        _terminate_launched_cli(process)


def test_sampler_recognizes_cli_after_gui_parent_exits():
    """父级退出后仍以已记录的身份与进程创建时刻识别残留子进程。"""
    parent_code = (
        'import subprocess,sys,time; '
        'child=subprocess.Popen([sys.executable, "-c", '
        '"import time; time.sleep(12)"]); '
        'print(child.pid, flush=True); time.sleep(1)')
    parent = subprocess.Popen(
        [sys.executable, '-c', parent_code], stdout=subprocess.PIPE, text=True)
    cli = None
    try:
        child_pid = int(parent.stdout.readline())
        cli = psutil.Process(child_pid)
        owner_process = cli.parent()
        assert owner_process is not None
        owner = (owner_process.pid, owner_process.create_time())
        assert parent.wait(timeout=5) == 0
        assert cli.parent() is None, '前提：父级退出后不再可查询'
        assert owner[1] <= cli.create_time()
        assert cli.ppid() == owner[0]
        sampler = _GuiCliSampler(Path(sys.executable), {owner})
        sampler.launched_after = owner[1]
        sampler._sample()
        assert (cli.pid, cli.create_time()) in sampler.confirmed
    finally:
        if cli is not None:
            _terminate_launched_cli(cli)
        terminate(parent)


def test_unrelated_cli_is_not_gui_launch(paired_package):
    """外部启动的同目录 CLI 不得被误认成 GUI 按钮创建的进程。"""
    cli_path = paired_package['cli']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)
    gui_path = paired_package['gui']
    gui = None
    sampler = None
    outsider = None
    try:
        gui, hwnd = _start_gui(gui_path, config, cwd)
        outsider = subprocess.Popen(
            [str(cli_path), '-c', str(config)], cwd=str(cwd),
            creationflags=CREATE_NEW_CONSOLE)
        sampler = _GuiCliSampler(cli_path, _gui_owners(gui, hwnd))
        sampler.start()
        with pytest.raises(AssertionError, match='未创建同目录冻结 CLI'):
            _wait_launched_cli(cli_path, sampler, timeout=0.3)
        assert outsider.poll() is None, '点击前外部 CLI 未保持存活'
    finally:
        if sampler is not None:
            _stop_and_clean(sampler)
        if gui is not None:
            terminate(gui)
        if outsider is not None:
            terminate(outsider)
    assert outsider.poll() is not None, '点击前外部 CLI 未被回收'


def test_unconfirmed_cli_is_not_terminated(paired_package):
    """已确认进程退出后，同路径新启动的 CLI 不得被清理。"""
    cli_path = paired_package['cli']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)
    original = subprocess.Popen(
        [str(cli_path), '-c', str(config)], cwd=str(cwd),
        creationflags=CREATE_NEW_CONSOLE)
    confirmed = psutil.Process(original.pid)
    try:
        confirmed.create_time()
    finally:
        terminate(original)
    outsider = subprocess.Popen(
        [str(cli_path), '-c', str(config)], cwd=str(cwd),
        creationflags=CREATE_NEW_CONSOLE)
    try:
        _terminate_launched_cli(confirmed)
        assert outsider.poll() is None, '测试误杀外部创建的同目录 CLI'
    finally:
        terminate(outsider)


def test_launch_timeout_reaps_only_gui_owned_cli(paired_package, monkeypatch):
    """确认 GUI 已创建 CLI 后，即使等待路径超时也只能清理其进程。"""
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)
    gui = None
    outsider = None
    owned = None
    sampler = None
    try:
        gui, hwnd = _start_gui(gui_path, config, cwd)
        sampler = _GuiCliSampler(cli_path, _gui_owners(gui, hwnd))
        sampler.start()
        outsider = subprocess.Popen(
            [str(cli_path), '-c', str(config)], cwd=str(cwd),
            creationflags=CREATE_NEW_CONSOLE)
        _invoke_launch_cli(hwnd, sampler)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and not sampler.confirmed:
            time.sleep(0.05)
        assert sampler.confirmed, 'GUI 未产生用于超时回归的 CLI'
        owned = next(iter(sampler.confirmed.values()))
        monkeypatch.setattr(
            sys.modules[__name__], '_wait_launched_cli',
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError('模拟等待超时')))
        with pytest.raises(AssertionError, match='模拟等待超时'):
            _wait_launched_cli(cli_path, sampler)
        assert post_close(hwnd)
        assert wait_exit(gui, _GUI_EXIT_SECONDS)
        assert owned.is_running(), '前提：GUI 退出后 CLI 应仍存活'
        _stop_and_clean(sampler)
        sampler = None
        assert not owned.is_running(), '已创建的 GUI CLI 在超时后未清理'
    finally:
        if sampler is not None:
            _stop_and_clean(sampler)
        if gui is not None:
            terminate(gui)
        if outsider is not None:
            try:
                assert outsider.poll() is None, '测试错误清理外部 CLI'
            finally:
                terminate(outsider)


def test_gui_launch_cli_requires_button_invocation(paired_package):
    """不点击启动按钮时，打开冻结 GUI 不得创建同目录 CLI。"""
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)

    gui = None
    outsider = None
    sampler = None
    try:
        gui, hwnd = _start_gui(gui_path, config, cwd)
        sampler = _GuiCliSampler(cli_path, _gui_owners(gui, hwnd))
        sampler.start()
        outsider = subprocess.Popen(
            [str(cli_path), '-c', str(config)], cwd=str(cwd),
            creationflags=CREATE_NEW_CONSOLE)
        time.sleep(_CLI_ALIVE_SECONDS)
        assert not sampler.confirmed, '未点击启动按钮却出现 GUI 创建的 CLI'
    finally:
        if sampler is not None:
            _stop_and_clean(sampler)
        if gui is not None:
            terminate(gui)
        if outsider is not None:
            terminate(outsider)


def test_frozen_cli_is_console_and_survives_gui_close(paired_package):
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)

    assert pe_subsystem(cli_path) == IMAGE_SUBSYSTEM_CONSOLE
    gui = None
    sampler = None
    try:
        gui, hwnd = _start_gui(gui_path, config, cwd)
        sampler = _GuiCliSampler(cli_path, _gui_owners(gui, hwnd))
        sampler.start()
        assert not sampler.confirmed, 'GUI 点击启动前已有同目录 CLI'
        _invoke_launch_cli(hwnd, sampler)
        cli = _wait_launched_cli(cli_path, sampler)
        assert cli.exe() == str(cli_path), 'GUI 未启动配对目录中的 CLI'
        assert cli.cmdline() == [str(cli_path), '-c', str(config)], (
            'GUI 创建 CLI 的命令行与配置路径不符')
        time.sleep(_CLI_ALIVE_SECONDS)
        assert cli.is_running(), 'GUI 创建的 CLI 立即退出'
        assert has_attached_console(cli.pid), 'GUI 创建的 CLI 未附加独立控制台'

        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(gui, _GUI_EXIT_SECONDS), 'GUI 未在 15s 内正常退出'
        time.sleep(0.5)
        assert cli.is_running(), 'GUI 正常退出后冻结 CLI 被终止'
        record_metric('cli_survived_gui_close', True)
    finally:
        if sampler is not None:
            _stop_and_clean(sampler)
        if gui is not None:
            terminate(gui)


def test_gui_launched_cli_console_text_survives_gui_close(paired_package):
    """只读检查 GUI 按钮创建的 CLI 在 GUI 退出前后的可见屏幕文本。"""
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)

    gui = None
    sampler = None
    try:
        gui, hwnd = _start_gui(gui_path, config, cwd)
        sampler = _GuiCliSampler(cli_path, _gui_owners(gui, hwnd))
        sampler.start()
        assert not sampler.confirmed, 'GUI 点击启动前已有同目录 CLI'
        _invoke_launch_cli(hwnd, sampler)
        cli = _wait_launched_cli(cli_path, sampler)
        assert cli.exe() == str(cli_path)
        assert cli.cmdline() == [str(cli_path), '-c', str(config)]
        expected = '等待目标进程启动...'
        before = _read_console_screen(cli.pid, expected)
        assert expected in before, 'GUI 启动的 CLI 控制台未显示 watch 等待提示'
        print(f'GUI 退出前控制台可见提示：{expected!r}，CLI PID={cli.pid}')

        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(gui, _GUI_EXIT_SECONDS), 'GUI 未在 15s 内正常退出'
        assert cli.is_running(), 'GUI 退出后 CLI 未保持存活'
        after = _read_console_screen(cli.pid, expected)
        assert expected in after, 'GUI 退出后 CLI 控制台不再可读 watch 等待提示'
        print(f'GUI 退出后控制台可见提示：{expected!r}，CLI PID={cli.pid}')
    finally:
        if sampler is not None:
            _stop_and_clean(sampler)
        if gui is not None:
            terminate(gui)


def test_frozen_cli_survives_gui_termination(paired_package):
    cli_path = paired_package['cli']
    gui_path = paired_package['gui']
    cwd = paired_package['cwd']
    config = cwd / '监视 配置.yaml'
    _write_watch_config(config)

    gui = None
    sampler = None
    try:
        gui, hwnd = _start_gui(gui_path, config, cwd)
        sampler = _GuiCliSampler(cli_path, _gui_owners(gui, hwnd))
        sampler.start()
        assert not sampler.confirmed, 'GUI 点击启动前已有同目录 CLI'
        _invoke_launch_cli(hwnd, sampler)
        cli = _wait_launched_cli(cli_path, sampler)
        assert cli.cmdline() == [str(cli_path), '-c', str(config)], (
            'GUI 创建 CLI 的命令行与配置路径不符')
        time.sleep(_CLI_ALIVE_SECONDS)
        assert cli.is_running(), 'GUI 创建的 CLI 立即退出'
        assert has_attached_console(cli.pid), 'GUI 创建的 CLI 未附加独立控制台'

        window = psutil.Process(window_owner(hwnd))
        window.kill()
        window.wait(timeout=10)
        assert not window.is_running(), 'GUI 窗口进程未被异常终止'
        assert wait_exit(gui, 10.0), 'GUI 引导进程未在 10s 内退出'
        assert gui.poll() is not None, 'GUI 引导进程仍存活'
        time.sleep(0.5)
        assert cli.is_running(), 'GUI 被异常终止后冻结 CLI 被连带终止'
        record_metric('cli_survived_gui_termination', True)
    finally:
        if sampler is not None:
            _stop_and_clean(sampler)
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
