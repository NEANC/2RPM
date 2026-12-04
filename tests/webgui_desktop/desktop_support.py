#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""桌面验收底层工具：窗口、进程树、解包目录、控制台与指标记录。"""

import ctypes
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from datetime import datetime
from datetime import timezone
from pathlib import Path

import psutil

GUI_TITLE = '2RPM 配置'
IMAGE_SUBSYSTEM_WINDOWS_GUI = 2
IMAGE_SUBSYSTEM_CONSOLE = 3
WM_CLOSE = 0x0010
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NO_WINDOW = 0x08000000
RESTRICTED_PATH = r'C:\Windows\System32;C:\Windows'
METRICS_PATH = Path(tempfile.gettempdir()) / '2rpm-task14-metrics.jsonl'

_ENUM_PROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_USER32 = ctypes.WinDLL('user32', use_last_error=True)
_USER32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
_USER32.EnumWindows.restype = wintypes.BOOL
_USER32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
_USER32.IsWindowVisible.argtypes = [wintypes.HWND]
_USER32.IsWindowVisible.restype = wintypes.BOOL
_USER32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_USER32.GetWindowTextLengthW.restype = ctypes.c_int
_USER32.GetWindowTextW.argtypes = [
    wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_USER32.GetWindowTextW.restype = ctypes.c_int
_USER32.PostMessageW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_USER32.PostMessageW.restype = wintypes.BOOL

_CONSOLE_PROBE = (
    'import ctypes, sys\n'
    'pid = int(sys.argv[1])\n'
    'kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)\n'
    'kernel32.FreeConsole()\n'
    'attached = kernel32.AttachConsole(pid)\n'
    'if attached:\n'
    '    sys.exit(3)\n'
    'error = ctypes.get_last_error()\n'
    'sys.stderr.write(str(error))\n'
    'sys.exit(0 if error == 6 else 4)\n'
)


def pe_subsystem(path):
    """读取 PE 可选头的子系统。

    Args:
        path: 可执行文件路径。

    Returns:
        int: IMAGE_SUBSYSTEM_* 值。
    """
    data = Path(path).read_bytes()
    offset = struct.unpack_from('<I', data, 0x3C)[0]
    assert data[offset:offset + 4] == b'PE\0\0'
    optional = offset + 24
    magic = struct.unpack_from('<H', data, optional)[0]
    assert magic in (0x10B, 0x20B)
    return struct.unpack_from('<H', data, optional + 68)[0]


def process_tree_pids(pid):
    """返回进程自身及其全部子进程号。

    PyInstaller onefile 的引导进程会再启动一个同名子进程承载应用与窗口。

    Args:
        pid: 引导进程号。

    Returns:
        list[int]: 进程树内的进程号。
    """
    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return [pid]
    return [pid] + [child.pid for child in children]


def visible_windows(pid):
    """返回进程树内全部可见顶层窗口与标题。

    Args:
        pid: 引导进程号。

    Returns:
        list[tuple[int, str]]: (窗口句柄, 标题) 列表。
    """
    pids = set(process_tree_pids(pid))
    found = []

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value not in pids or not _USER32.IsWindowVisible(hwnd):
            return True
        length = _USER32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        _USER32.GetWindowTextW(hwnd, buffer, length + 1)
        found.append((hwnd, buffer.value))
        return True

    _USER32.EnumWindows(_ENUM_PROC(callback), 0)
    return found


def window_owner(hwnd):
    """返回窗口所属进程号。

    Args:
        hwnd: 窗口句柄。

    Returns:
        int: 进程号。
    """
    owner = wintypes.DWORD()
    _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return owner.value


def wait_for_window(pid, title=GUI_TITLE, *, timeout=20.0,
                    require_webview2=False):
    """等待目标进程出现指定标题的可见窗口。

    Args:
        pid: 目标进程号。
        title: 期望的窗口标题。
        timeout: 最长等待秒数。
        require_webview2: 是否同时要求出现 WebView2 子进程。

    Returns:
        tuple[int | None, float]: 窗口句柄（超时为 None）与耗时秒数。
    """
    start = time.monotonic()
    deadline = start + timeout
    while time.monotonic() < deadline:
        for hwnd, text in visible_windows(pid):
            if title in text:
                if not require_webview2 or webview_children(pid):
                    return hwnd, time.monotonic() - start
        time.sleep(0.02)
    return None, time.monotonic() - start


def child_names(pid):
    """返回进程树中全部子进程名。

    Args:
        pid: 目标进程号。

    Returns:
        list[str]: 子进程名列表；进程已退出时为空。
    """
    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return []
    names = []
    for child in children:
        try:
            name = child.name()
        except psutil.NoSuchProcess:
            continue
        names.append(name)
    return names


def webview_children(pid):
    """返回进程树中的 WebView2 渲染进程名。

    Args:
        pid: 目标进程号。

    Returns:
        list[str]: 名称含 msedgewebview2 的子进程名。
    """
    return [
        name for name in child_names(pid)
        if 'msedgewebview2' in name.lower()]


def unexpected_runtime_children(pid):
    """返回进程树中不应出现的解释器或开发服务器进程名。

    Args:
        pid: 目标进程号。

    Returns:
        list[str]: 匹配 python、node 或 vite 的子进程名。
    """
    matched = []
    for name in child_names(pid):
        lowered = name.lower()
        if (lowered.startswith('python') or lowered.startswith('node')
                or 'vite' in lowered):
            matched.append(name)
    return matched


def conhost_children(pid):
    """返回进程树中的 conhost 子进程名。

    Args:
        pid: 目标进程号。

    Returns:
        list[str]: 名称为 conhost.exe 的子进程名。
    """
    return [
        name for name in child_names(pid) if name.lower() == 'conhost.exe']


def has_attached_console(pid):
    """在子进程中探测目标是否有控制台，不干扰当前测试进程。

    Args:
        pid: 目标进程号。

    Returns:
        bool: 目标进程附加了控制台时为 True。

    Raises:
        RuntimeError: 探测返回无法区分“有/无控制台”的失败。
    """
    completed = subprocess.run(
        [sys.executable, '-c', _CONSOLE_PROBE, str(pid)],
        capture_output=True, text=True, timeout=30,
        creationflags=CREATE_NO_WINDOW)
    if completed.returncode == 3:
        return True
    if completed.returncode == 0:
        return False
    raise RuntimeError(
        f'控制台探测失败：{completed.returncode} {completed.stderr}')


def post_close(hwnd):
    """向窗口投递 WM_CLOSE。

    Args:
        hwnd: 目标窗口句柄。

    Returns:
        bool: 投递成功时为 True。
    """
    return bool(_USER32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def wait_exit(process, timeout):
    """等待进程退出。

    Args:
        process: subprocess.Popen 实例。
        timeout: 最长等待秒数。

    Returns:
        bool: 在超时内退出时为 True。
    """
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    return True


def _tree_processes(process):
    """返回 Popen 引导进程及其全部子进程对象。

    Args:
        process: subprocess.Popen 实例。

    Returns:
        list[psutil.Process]: 子进程在前、引导进程在后的列表。
    """
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
    except psutil.Error:
        return []
    return list(reversed(children)) + [parent]


def terminate(process):
    """优雅终止整棵进程树并回收；已退出时无副作用。

    Args:
        process: subprocess.Popen 实例。
    """
    for item in _tree_processes(process):
        try:
            item.terminate()
        except psutil.Error:
            continue
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        kill_tree(process)


def kill_tree(process):
    """强制终止整棵进程树，用于模拟 GUI 被异常终止。

    Args:
        process: subprocess.Popen 实例。
    """
    for item in _tree_processes(process):
        try:
            item.kill()
        except psutil.Error:
            continue
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        return


def restricted_env():
    """返回收敛 PATH 且不携带 Python 路径变量的环境。

    Returns:
        dict[str, str]: 可供冻结 GUI 使用的环境变量。
    """
    env = os.environ.copy()
    for name in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
        env.pop(name, None)
    env['PATH'] = RESTRICTED_PATH
    return env


def mei_dirs():
    """返回系统临时目录下当前存在的 PyInstaller 解包目录。

    Returns:
        set[Path]: ``_MEI*`` 目录集合。
    """
    root = Path(tempfile.gettempdir())
    return {path for path in root.glob('_MEI*') if path.is_dir()}


def dir_size(path):
    """统计目录内文件的字节总量。

    Args:
        path: 目录路径。

    Returns:
        int: 字节数；读取失败的文件忽略。
    """
    total = 0
    try:
        for entry in Path(path).rglob('*'):
            try:
                if entry.is_file():
                    total += entry.stat().st_size
            except OSError:
                continue
    except OSError:
        return total
    return total


def new_mei_dirs(baseline):
    """返回本次启动后新出现的解包目录。

    Args:
        baseline: 启动前记录的目录集合。

    Returns:
        set[Path]: 新出现的 ``_MEI*`` 目录。
    """
    return mei_dirs() - baseline


class MeiSampler:
    """轮询记录本次启动解包目录的字节峰值。"""

    def __init__(self, baseline, interval=0.15):
        self._baseline = baseline
        self._interval = interval
        self._stop = threading.Event()
        self.peak = 0
        self._thread = threading.Thread(
            target=self._run, name='desktop-mei-sampler', daemon=True)

    def _run(self):
        while not self._stop.wait(self._interval):
            total = sum(dir_size(path) for path in new_mei_dirs(self._baseline))
            self.peak = max(self.peak, total)

    def start(self):
        """启动采样线程。"""
        self._thread.start()

    def stop(self):
        """停止采样并做最后一次测量。"""
        self._stop.set()
        self._thread.join(timeout=5.0)
        total = sum(dir_size(path) for path in new_mei_dirs(self._baseline))
        self.peak = max(self.peak, total)


def record_metric(name, value):
    """把实测指标追加到临时 JSONL，供验收记录复核多次运行。

    Args:
        name: 指标名。
        value: 指标值，必须可 JSON 序列化。
    """
    timestamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    entry = {
        'timestamp': timestamp,
        'run_id': os.environ.get('PYTEST_CURRENT_TEST', ''),
        'name': name,
        'value': value,
    }
    line = json.dumps(entry, ensure_ascii=False)
    with METRICS_PATH.open('a', encoding='utf-8') as stream:
        stream.write(line + '\n')
