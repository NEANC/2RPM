#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结 worker 门槛：无控制台、专用 IPC、8 MiB 取消与不额外开窗。"""

import ctypes
import os
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import psutil
import pytest

from modules.webgui import worker_protocol
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import DocumentKey
from modules.webgui.test_service import TestRequest as Request
from modules.webgui.worker_transport import WorkerTransport
from modules.webgui.worker_transport import _close_handle
from modules.webgui.worker_transport import _create_pipe
from modules.webgui.worker_transport import _parent_fd
from modules.webgui.worker_transport import _set_inheritable
from modules.webgui.worker_transport import _write_all

REQUEST_ID = 'test-' + 'f' * 16
DOCUMENT = DocumentKey('a' * 32, 6)
LARGE_BYTES = 8 * 1024 * 1024
WINDOW_TITLE = '2RPM 配置'

_IMAGE_SUBSYSTEM_WINDOWS_GUI = 2

_USER32 = ctypes.WinDLL('user32', use_last_error=True)
_ENUM_PROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_USER32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
_USER32.EnumWindows.restype = wintypes.BOOL
_USER32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
_USER32.IsWindowVisible.argtypes = [wintypes.HWND]
_USER32.IsWindowVisible.restype = wintypes.BOOL


def _request(config=None):
    """构造固定身份的冻结 worker 请求。

    Args:
        config: 配置快照。

    Returns:
        Request: 测试请求。
    """
    return Request(
        PROTOCOL_VERSION, REQUEST_ID, DOCUMENT, 2,
        {'push': {'channels': []}} if config is None else config,
        r'C:\configs', r'C:\previews', 'capture', {})


def _pe_subsystem(path):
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


def _visible_windows(pid):
    """返回进程可见顶层窗口数量。

    Args:
        pid: 目标进程号。

    Returns:
        int: 可见顶层窗口数。
    """
    found = []

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _USER32.IsWindowVisible(hwnd):
            found.append(hwnd)
            return False
        return True

    _USER32.EnumWindows(_ENUM_PROC(callback), 0)
    return len(found)


def _webview_children(pid):
    """返回进程树中 WebView2 渲染进程名。

    Args:
        pid: 目标进程号。

    Returns:
        list[str]: 名称含 msedgewebview2 的子进程名。
    """
    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return []
    return [
        child.name() for child in children
        if 'msedgewebview2' in child.name().lower()]


def _wait_reaped(done, results, timeout=20.0):
    """等待唯一终态。

    Args:
        done: 终态事件。
        results: 结果记录。
        timeout: 最长等待秒数。

    Returns:
        object: 唯一终态结果。
    """
    assert done.wait(timeout), '冻结 worker 未在超时内回收'
    assert len(results) == 1, results
    return results[0]


def _run_raw_worker(command, request, cwd=None, timeout=20.0):
    """用专用管道运行 worker 命令并读回原始结果帧。

    Args:
        command: 可执行文件与可选参数前缀。
        request: 测试请求。
        cwd: worker 工作目录；None 时沿用 transport 默认。
        timeout: 进程退出等待秒数。

    Returns:
        tuple[int, list[dict]]: 退出码与读到的全部结果消息。
    """
    request_child, request_parent = _create_pipe()
    result_parent, result_child = _create_pipe()
    request_fd = None
    result_fd = None
    process = None
    try:
        _set_inheritable(request_parent, False)
        _set_inheritable(result_parent, False)
        request_fd = _parent_fd(request_parent, os.O_WRONLY)
        request_parent = None
        result_fd = _parent_fd(result_parent, os.O_RDONLY)
        result_parent = None
        transport = WorkerTransport(command=command, cwd=cwd)
        process = transport._spawn(request_child, result_child)
        _close_handle(request_child)
        request_child = None
        _close_handle(result_child)
        result_child = None
        _write_all(
            request_fd,
            worker_protocol.encode_message(
                worker_protocol.build_request(request)))
        os.close(request_fd)
        request_fd = None
        frames = []
        while True:
            message = worker_protocol.read_message(
                lambda size: os.read(result_fd, size))
            if message is None:
                break
            frames.append(message)
        os.close(result_fd)
        result_fd = None
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        return process.returncode, frames
    finally:
        for fd in (request_fd, result_fd):
            if fd is not None:
                os.close(fd)
        for handle in (request_child, result_child,
                       request_parent, result_parent):
            if handle:
                _close_handle(handle)
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()


def _assert_worker_protocol_reply(command, request, cwd=None):
    """断言命令返回唯一协议帧与匹配的三元身份。

    Args:
        command: 可执行文件与可选参数前缀。
        request: 测试请求。
        cwd: worker 工作目录。

    Returns:
        dict: 已校验的终态字段。
    """
    exit_code, frames = _run_raw_worker(command, request, cwd=cwd)
    assert exit_code == 0, f'worker 退出码非零：{exit_code}'
    assert len(frames) == 1, frames
    outcome = worker_protocol.parse_result(frames[0], request)
    assert outcome is not None, '结果不是版本 1 协议帧或身份不匹配'
    assert outcome['request_id'] == request.request_id
    assert outcome['document'] == {
        'document_id': request.document.document_id,
        'generation': request.document.generation,
    }
    assert outcome['revision'] == request.revision
    return outcome


def test_worker_smoke_exe_is_windowed_gui(worker_smoke_exe):
    assert _pe_subsystem(worker_smoke_exe) == _IMAGE_SUBSYSTEM_WINDOWS_GUI


def test_frozen_worker_returns_protocol_frame(worker_smoke_exe):
    outcome = _assert_worker_protocol_reply(
        [str(worker_smoke_exe)], _request(),
        cwd=str(Path(worker_smoke_exe).parent))

    assert outcome['status'] == 'failure'
    assert outcome['problem'] == '截图来源或目标无效'
    assert outcome['preview_id'] is None
    assert outcome['upload_url'] is None
    assert outcome['channels'] == []


def test_worker_entry_prefers_smoke_and_falls_back_to_paired_gui(
        request, worker_smoke_exe):
    """独立验证包优先；未提供时完整配对包的 GUI 必须可直接作为入口。"""
    explicit = request.config.getoption('--worker-smoke-exe')
    gui = request.config.getoption('--gui-exe')
    expected = Path(explicit) if explicit else Path(gui)
    assert worker_smoke_exe == expected


def test_gate_rejects_package_without_worker_support():
    command = [sys.executable, '-c', 'raise SystemExit(9)']

    with pytest.raises(AssertionError):
        _assert_worker_protocol_reply(command, _request())


def test_worker_mode_delivers_single_result_without_window(
        worker_smoke_exe):
    results = []
    done = threading.Event()

    def on_reaped(result):
        results.append(result)
        done.set()

    transport = WorkerTransport(
        on_reaped=on_reaped, command=[str(worker_smoke_exe)])
    windows = []
    children = []
    try:
        transport.start(_request(config={'blob': 'x' * LARGE_BYTES}))
        deadline = time.monotonic() + 15.0
        while transport.active and time.monotonic() < deadline:
            pid = transport.pid
            if pid is not None:
                windows.append(_visible_windows(pid))
                children.extend(_webview_children(pid))
            time.sleep(0.01)
        result = _wait_reaped(done, results)
    finally:
        transport.close()

    assert result.request_id == REQUEST_ID
    assert result.document == DOCUMENT
    assert result.revision == 2
    assert result.status == 'failure'
    assert result.channels == []
    assert not any(windows), '内部 worker 不应创建可见窗口'
    assert children == [], '内部 worker 不应启动 WebView2 进程'
    assert transport.active is False
    assert not [
        thread for thread in threading.enumerate()
        if thread.name.startswith('webgui-worker')]


def test_large_request_cancel_keeps_parent_responsive(worker_smoke_exe):
    results = []
    done = threading.Event()
    ticks = []
    stop = threading.Event()

    def heartbeat():
        while not stop.is_set():
            ticks.append(time.monotonic())
            time.sleep(0.02)

    transport = WorkerTransport(
        on_reaped=lambda result: (results.append(result), done.set()),
        command=[str(worker_smoke_exe)])
    beater = threading.Thread(target=heartbeat, name='desktop-heartbeat')
    beater.start()
    try:
        transport.start(_request(config={'blob': 'x' * LARGE_BYTES}))
        transport.cancel(REQUEST_ID)
        _wait_reaped(done, results)
    finally:
        stop.set()
        beater.join()
        transport.close()

    result = results[0]
    assert result.status == 'cancelled'
    assert len(ticks) >= 5, '取消与回收期间父进程心跳不足'
    gaps = [later - earlier for earlier, later in zip(ticks, ticks[1:])]
    assert max(gaps) < 0.5, '父进程在取消或回收期间被阻塞'
    assert transport.active is False
    assert not [
        thread for thread in threading.enumerate()
        if thread.name.startswith('webgui-worker')]


def test_frozen_nonreading_large_request_cancel(
        nonreading_probe_exe, tmp_path, monkeypatch):
    """独立冻结探针不读取 8 MiB 请求时，取消后才回收通信线程。"""
    heartbeat = tmp_path / 'heartbeat'
    results = []
    done = threading.Event()
    write_started = threading.Event()
    write_finished = threading.Event()
    from modules.webgui import worker_transport
    original_write = worker_transport._write_all

    def record_write(*args):
        write_started.set()
        try:
            return original_write(*args)
        finally:
            write_finished.set()

    monkeypatch.setattr(worker_transport, '_write_all', record_write)
    transport = WorkerTransport(
        on_reaped=lambda result: (results.append(result), done.set()),
        command=[str(nonreading_probe_exe), '--probe-mode', 'nonreading',
                 '--probe-heartbeat', str(heartbeat)])
    try:
        transport.start(_request(config={'blob': 'x' * LARGE_BYTES}))
        deadline = time.monotonic() + 20
        count = 0
        while time.monotonic() < deadline:
            try:
                count = int(heartbeat.read_text(encoding='utf-8'))
            except (FileNotFoundError, ValueError, PermissionError):
                pass
            if count >= 2:
                break
            time.sleep(0.02)
        assert count >= 2, '冻结子进程未持有请求管道'
        assert write_started.wait(5), '写请求线程尚未进入管道写入'
        deadline = time.monotonic() + 2
        next_count = count
        while time.monotonic() < deadline and next_count <= count:
            try:
                next_count = int(heartbeat.read_text(encoding='utf-8'))
            except (FileNotFoundError, ValueError, PermissionError):
                pass
            time.sleep(0.02)
        assert next_count > count, '写请求阻塞期间子进程心跳未递增'
        assert transport.active is True
        assert not done.is_set()
        assert not write_finished.is_set(), '请求写入尚未证实被管道阻塞'
        cancellation_started = time.monotonic()
        transport.cancel(REQUEST_ID)
        remaining = 5.0 - (time.monotonic() - cancellation_started)
        assert remaining > 0, '取消调用超过五秒'
        assert _wait_reaped(done, results, timeout=remaining).status == 'cancelled'
        assert time.monotonic() - cancellation_started < 5.0
        assert transport.active is False
    finally:
        transport.close()
    assert not [
        thread for thread in threading.enumerate()
        if thread.name.startswith('webgui-worker')]
