#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""专用 worker 进程：显式管道、句柄继承与可取消监督。"""

import ctypes
import msvcrt
import os
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path

from modules.webgui import worker_protocol
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.test_service import TestResult

ROOT = Path(__file__).resolve().parents[2]

POLL_SECONDS = 0.1
GRACE_SECONDS = 1.0
CLOSE_TIMEOUT = 10.0
IO_JOIN_TIMEOUT = 5.0
STALLED_RECHECK_SECONDS = 0.2

FAILURE_PROBLEM = '测试进程未能完成'
FAILURE_SOLUTION = '请重试；若问题持续，请重启界面后再试'
CANCELLED_PROBLEM = '测试已取消'
CANCELLED_SOLUTION = '如需继续，请重新选择测试参数'
STALLED_PROBLEM = '测试进程通信未能关闭'
STALLED_SOLUTION = '请重启界面后再试'

_CREATE_NO_WINDOW = 0x08000000
_HANDLE_FLAG_INHERIT = 0x1
_THREAD_TERMINATE = 0x0001

_KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)


class _SecurityAttributes(ctypes.Structure):
    """允许子进程继承管道的安全属性。"""

    _fields_ = [
        ('nLength', wintypes.DWORD),
        ('lpSecurityDescriptor', ctypes.c_void_p),
        ('bInheritHandle', wintypes.BOOL),
    ]


_KERNEL32.CreatePipe.argtypes = [
    ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
    ctypes.POINTER(_SecurityAttributes), wintypes.DWORD]
_KERNEL32.CreatePipe.restype = wintypes.BOOL
_KERNEL32.SetHandleInformation.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
_KERNEL32.SetHandleInformation.restype = wintypes.BOOL
_KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
_KERNEL32.CloseHandle.restype = wintypes.BOOL
_KERNEL32.OpenThread.argtypes = [
    wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_KERNEL32.OpenThread.restype = wintypes.HANDLE
_KERNEL32.CancelSynchronousIo.argtypes = [wintypes.HANDLE]
_KERNEL32.CancelSynchronousIo.restype = wintypes.BOOL


def _close_handle(handle):
    """关闭原始句柄；0 与 None 视为无需关闭。

    Args:
        handle: 待关闭的 OS 句柄。
    """
    if handle:
        _KERNEL32.CloseHandle(handle)


def _create_pipe():
    """创建可继承的双向端点对。

    Returns:
        tuple[int, int]: 读端与写端原始句柄。

    Raises:
        OSError: 创建管道失败。
    """
    read_handle = wintypes.HANDLE()
    write_handle = wintypes.HANDLE()
    attributes = _SecurityAttributes(
        ctypes.sizeof(_SecurityAttributes), None, True)
    created = _KERNEL32.CreatePipe(
        ctypes.byref(read_handle), ctypes.byref(write_handle),
        ctypes.byref(attributes), 0)
    if not created:
        raise OSError(ctypes.get_last_error(), '创建 worker 管道失败')
    return read_handle.value, write_handle.value


def _set_inheritable(handle, inheritable):
    """设置句柄是否可被子进程继承。

    Args:
        handle: 目标句柄。
        inheritable: True 允许继承，False 禁止继承。

    Raises:
        OSError: 设置失败。
    """
    flags = _HANDLE_FLAG_INHERIT if inheritable else 0
    if not _KERNEL32.SetHandleInformation(
            handle, _HANDLE_FLAG_INHERIT, flags):
        raise OSError(ctypes.get_last_error(), '设置 worker 句柄继承失败')


def _parent_fd(handle, flags):
    """把父端句柄转为拥有所有权的文件描述符。

    Args:
        handle: 原始句柄。
        flags: os.O_RDONLY 或 os.O_WRONLY。

    Returns:
        int: 文件描述符。
    """
    return msvcrt.open_osfhandle(handle, flags | os.O_BINARY)


def _cancel_thread_io(native_id):
    """按线程取消其阻塞中的同步管道读写。

    Args:
        native_id: 目标线程的原生线程号。
    """
    thread_handle = _KERNEL32.OpenThread(
        _THREAD_TERMINATE, False, native_id)
    if not thread_handle:
        return
    try:
        _KERNEL32.CancelSynchronousIo(thread_handle)
    finally:
        _KERNEL32.CloseHandle(thread_handle)


def _write_all(fd, data):
    """把全部字节写入文件描述符。

    Args:
        fd: 目标文件描述符。
        data: 待写入字节。
    """
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _default_command():
    """返回源码脚本或实际 EXE 的 worker 启动前缀。

    Returns:
        list[str]: 可执行文件与可选脚本路径。
    """
    if getattr(sys, 'frozen', False):
        return [sys.executable]
    return [sys.executable, str(ROOT / '2RPM_gui.py')]


def _default_cwd():
    """返回源码根或实际 EXE 目录。

    Returns:
        Path: worker 的固定工作目录。
    """
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent
    return ROOT


def _cancelled_result(request):
    """构造取消终态。

    Args:
        request: 已固定的测试请求。

    Returns:
        TestResult: cancelled 状态结果。
    """
    return TestResult(
        PROTOCOL_VERSION, request.request_id, request.document,
        request.revision, 'cancelled', CANCELLED_PROBLEM, CANCELLED_SOLUTION)


def _failure_result(request):
    """构造脱敏的失败终态。

    Args:
        request: 已固定的测试请求。

    Returns:
        TestResult: failure 状态结果。
    """
    return TestResult(
        PROTOCOL_VERSION, request.request_id, request.document,
        request.revision, 'failure', FAILURE_PROBLEM, FAILURE_SOLUTION)


def _terminal_result(request, frames, io_failed, exit_code, cancelled,
                     stalled=False):
    """按唯一结果、退出码与取消状态决定终态。

    Args:
        request: 已固定的测试请求。
        frames: 从结果管道读到的全部消息。
        io_failed: 写入或读取是否失败。
        exit_code: 子进程退出码。
        cancelled: 终态提交前是否已请求取消。
        stalled: I/O 所有者是否在超时后仍未收尾。

    Returns:
        TestResult: 唯一终态结果。
    """
    if stalled:
        if cancelled:
            return _cancelled_result(request)
        return TestResult(
            PROTOCOL_VERSION, request.request_id, request.document,
            request.revision, 'failure', STALLED_PROBLEM, STALLED_SOLUTION)
    if exit_code == 0 and not io_failed and len(frames) == 1:
        outcome = worker_protocol.parse_result(frames[0], request)
        if outcome is not None:
            if cancelled and outcome['status'] == 'success':
                return _cancelled_result(request)
            return TestResult(
                PROTOCOL_VERSION, request.request_id, request.document,
                request.revision, outcome['status'], outcome['problem'],
                outcome['solution'], outcome['preview_id'],
                outcome['upload_url'], outcome['channels'])
    if cancelled:
        return _cancelled_result(request)
    return _failure_result(request)


class WorkerTransport:
    """以专用管道启动 worker，并由非 daemon 线程监督与收尾。"""

    def __init__(self, on_reaped=None, *, command=None, cwd=None,
                 poll_seconds=POLL_SECONDS, grace_seconds=GRACE_SECONDS):
        self.on_reaped = on_reaped
        self._command = list(command) if command is not None else None
        self._cwd = Path(cwd) if cwd is not None else None
        self._poll_seconds = poll_seconds
        self._grace_seconds = grace_seconds
        self._lock = threading.Lock()
        self._handles_lock = threading.Lock()
        self._request = None
        self._process = None
        self._threads = []
        self._cancel_requested = False
        self._closed = False
        self._frames = []
        self._io_failed = False
        self._io_thread_state = None
        self._generation = 0

    @property
    def active(self):
        """返回进程、通信与 I/O 是否尚未全部收尾。

        Returns:
            bool: 仍有活动测试时为 True。
        """
        with self._lock:
            return self._request is not None

    @property
    def pid(self):
        """返回当前 worker 进程号。

        Returns:
            int | None: 活动进程号；没有活动进程时为 None。
        """
        with self._lock:
            return None if self._process is None else self._process.pid

    def start(self, request):
        """创建管道与 worker 进程，再启动 I/O 所有者与监督线程。

        Args:
            request: 测试服务固定的请求快照。

        Raises:
            RuntimeError: 已关闭或已有活动测试。
            OSError: 创建管道或进程失败；已建句柄全部关闭。
        """
        with self._lock:
            if self._closed:
                raise RuntimeError('worker 已关闭')
            if self._request is not None:
                raise RuntimeError('worker 忙')
            self._request = request
            self._cancel_requested = False
            self._frames = []
            self._io_failed = False
            self._threads = [thread for thread in self._threads
                             if thread.is_alive()]
            self._generation += 1
            generation = self._generation
        try:
            request_fd, result_fd, child_handles = self._open_pipes()
        except BaseException:
            with self._lock:
                self._request = None
            raise
        try:
            process = self._spawn(*child_handles)
        except BaseException:
            os.close(request_fd)
            os.close(result_fd)
            for handle in child_handles:
                _close_handle(handle)
            with self._lock:
                self._request = None
            raise
        for handle in child_handles:
            _close_handle(handle)
        with self._lock:
            closed = self._closed
        if closed:
            self._abort_start(process, request_fd, result_fd, [])
            raise RuntimeError('worker 已关闭')
        io_thread = threading.Thread(
            target=self._io_owner,
            args=(generation, request, request_fd, result_fd),
            name='webgui-worker-io', daemon=False)
        supervisor = threading.Thread(
            target=self._supervise,
            args=(request, process, io_thread, generation),
            name='webgui-worker-supervisor', daemon=False)
        started = []
        try:
            io_thread.start()
            started.append(io_thread)
            supervisor.start()
            started.append(supervisor)
        except BaseException:
            self._abort_start(process, request_fd, result_fd, started)
            raise
        with self._lock:
            if self._request is request and self._generation == generation:
                self._process = process
            self._threads.extend([io_thread, supervisor])
            closed = self._closed
        if closed:
            self.cancel(request.request_id)
            self._terminate(process)
            io_thread.join(timeout=IO_JOIN_TIMEOUT)
            supervisor.join(timeout=CLOSE_TIMEOUT)
            raise RuntimeError('worker 已关闭')

    def _abort_start(self, process, request_fd, result_fd, started):
        """启动后段失败时杀死进程、收尾 I/O 并复位为可再次启动。

        Args:
            process: 已创建的 worker 进程。
            request_fd: 父端请求写描述符。
            result_fd: 父端结果读描述符。
            started: 已启动的 I/O 或监督线程。
        """
        if started:
            self._cancel_io()
        self._terminate(process)
        if started:
            for thread in started:
                thread.join(timeout=IO_JOIN_TIMEOUT)
        else:
            os.close(request_fd)
            os.close(result_fd)
        with self._lock:
            self._request = None
            self._process = None
            self._frames = []
            self._io_failed = False

    def cancel(self, request_id):
        """只为匹配的活动请求设置取消信号并中止堵塞 I/O。

        Args:
            request_id: 需要取消的测试请求标识。
        """
        with self._lock:
            request = self._request
            if request is None or request.request_id != request_id:
                return
            self._cancel_requested = True
        self._cancel_io()

    def close(self):
        """终止活动 worker、等待线程收尾并拒绝后续启动。"""
        with self._lock:
            self._closed = True
            threads = list(self._threads)
            request = self._request
            process = self._process
            if request is not None:
                self._cancel_requested = True
        if request is not None:
            self._cancel_io()
            if process is not None:
                self._terminate(process)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=CLOSE_TIMEOUT)

    def _open_pipes(self):
        """创建请求与结果管道，父端不可继承、子端交给 STARTUPINFO。

        Returns:
            tuple[int, int, tuple[int, int]]: 父端请求写、父端结果读与子端句柄。

        Raises:
            OSError: 管道或文件描述符创建失败；已建句柄全部关闭。
        """
        request_child, request_parent = _create_pipe()
        try:
            result_parent, result_child = _create_pipe()
        except OSError:
            _close_handle(request_child)
            _close_handle(request_parent)
            raise
        request_fd = None
        result_fd = None
        try:
            _set_inheritable(request_parent, False)
            _set_inheritable(result_parent, False)
            request_fd = _parent_fd(request_parent, os.O_WRONLY)
            result_fd = _parent_fd(result_parent, os.O_RDONLY)
        except BaseException:
            if request_fd is None:
                _close_handle(request_parent)
            else:
                os.close(request_fd)
            if result_fd is None:
                _close_handle(result_parent)
            else:
                os.close(result_fd)
            _close_handle(request_child)
            _close_handle(result_child)
            raise
        return request_fd, result_fd, (request_child, result_child)

    def _spawn(self, request_handle, result_handle):
        """以仅含内部标记与两个句柄号的 argv 启动 worker。

        Args:
            request_handle: 子端请求读句柄。
            result_handle: 子端结果写句柄。

        Returns:
            subprocess.Popen: 已创建的 worker 进程。
        """
        command = (
            list(self._command) if self._command is not None
            else _default_command())
        command.extend([
            worker_protocol.INTERNAL_WORKER_ARG,
            worker_protocol.REQUEST_HANDLE_ARG, str(request_handle),
            worker_protocol.RESULT_HANDLE_ARG, str(result_handle),
        ])
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {
            'handle_list': [request_handle, result_handle]}
        return subprocess.Popen(
            command, cwd=str(self._cwd or _default_cwd()),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=_CREATE_NO_WINDOW, startupinfo=startup)

    def _io_owner(self, generation, request, request_fd, result_fd):
        """唯一的编码、写入、读取与关闭者；登记线程供同步 I/O 取消。

        Args:
            generation: 本轮启动的代际号。
            request: 测试服务固定的请求快照。
            request_fd: 父端请求写描述符。
            result_fd: 父端结果读描述符。
        """
        tid = threading.get_native_id()
        with self._handles_lock:
            if self._generation == generation:
                self._io_thread_state = (generation, tid)
        failed = False
        frames = []
        try:
            payload = worker_protocol.encode_message(
                worker_protocol.build_request(request))
        except worker_protocol.ProtocolError:
            payload = None
            failed = True
        if payload is not None:
            try:
                _write_all(request_fd, payload)
            except OSError:
                failed = True
        os.close(request_fd)
        try:
            while True:
                message = worker_protocol.read_message(
                    lambda size: os.read(result_fd, size))
                if message is None:
                    break
                frames.append(message)
        except (OSError, worker_protocol.ProtocolError):
            failed = True
        finally:
            os.close(result_fd)
            with self._handles_lock:
                if self._io_thread_state == (generation, tid):
                    self._io_thread_state = None
        self._store_io_result(generation, frames, failed)

    def _store_io_result(self, generation, frames, failed):
        """仅当前代际可写入本轮帧与 I/O 失败标志。

        Args:
            generation: 产出结果的代际号。
            frames: 读到的全部结果消息。
            failed: 读写是否失败。
        """
        with self._lock:
            if self._generation == generation:
                self._frames = frames
                self._io_failed = failed

    def _cancel_io(self):
        """中止 I/O 线程上仍在阻塞的同步读写。

        `CancelIoEx` 只对重叠 I/O 有效，这里按线程调用
        `CancelSynchronousIo`，避免子进程后代持有管道写端时永久阻塞。
        """
        with self._handles_lock:
            state = self._io_thread_state
        if state is None:
            return
        _cancel_thread_io(state[1])

    def _terminate(self, process):
        """先 terminate，宽限期内未退出再 kill。

        Args:
            process: 待终止的 worker 进程。
        """
        try:
            process.terminate()
        except OSError:
            return
        try:
            process.wait(timeout=self._grace_seconds)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            process.wait()

    def _supervise(self, request, process, io_thread, generation):
        """等待取消或自然退出，再完成 I/O 收尾并提交唯一终态。

        Args:
            request: 已固定的测试请求。
            process: worker 进程。
            io_thread: I/O 所有者线程。
            generation: 本轮启动的代际号。
        """
        while True:
            with self._lock:
                cancelled = self._cancel_requested
            if cancelled:
                self._terminate(process)
                break
            try:
                process.wait(timeout=self._poll_seconds)
                break
            except subprocess.TimeoutExpired:
                continue
        io_thread.join(timeout=IO_JOIN_TIMEOUT)
        if io_thread.is_alive():
            self._cancel_io()
            io_thread.join(timeout=STALLED_RECHECK_SECONDS)
        stalled = io_thread.is_alive()
        if stalled:
            io_thread.join()
        with self._lock:
            frames = list(self._frames)
            io_failed = self._io_failed
        exit_code = process.returncode
        self._commit(
            request, frames, io_failed or stalled, exit_code, stalled,
            generation)

    def _commit(self, request, frames, io_failed, exit_code, stalled,
                generation):
        """在进程退出与 I/O 收尾后投递唯一终态。

        Args:
            request: 已固定的测试请求。
            frames: 读到的全部结果消息。
            io_failed: 读写是否失败。
            exit_code: 子进程退出码。
            stalled: I/O 所有者是否在超时后仍未收尾。
            generation: 本轮启动的代际号；不匹配时不再提交。
        """
        with self._lock:
            if self._request is not request or self._generation != generation:
                return
            cancelled = self._cancel_requested
            self._request = None
            self._process = None
            callback = self.on_reaped
        result = _terminal_result(
            request, frames, io_failed, exit_code, cancelled, stalled)
        if callback is None:
            return
        try:
            callback(result)
        except Exception:
            pass
