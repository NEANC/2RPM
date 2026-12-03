#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""worker 传输与监督测试：显式管道、取消、单一终态与资源回收。"""

import ctypes
import gc
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import pytest

from modules.webgui import worker_transport as transport_module
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import DocumentKey
from modules.webgui.test_service import TestRequest as Request
from modules.webgui.worker_transport import WorkerTransport

PROBE = Path(__file__).parent / 'fixtures' / 'worker_probe.py'
REQUEST_ID = 'test-' + 'd' * 16
DOCUMENT = DocumentKey('e' * 32, 2)
LARGE_BYTES = 8 * 1024 * 1024
_GRANDCHILD_HOLDER = (
    "import subprocess, sys\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'],"
    " close_fds=False)\n"
)

_KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
_KERNEL32.GetCurrentProcess.restype = wintypes.HANDLE
_KERNEL32.GetProcessHandleCount.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_KERNEL32.GetProcessHandleCount.restype = wintypes.BOOL


def _request(config=None):
    """构造固定身份的测试请求。

    Args:
        config: 配置快照；None 时使用最小结构。

    Returns:
        TestRequest: 待交给 transport 的请求。
    """
    return Request(
        PROTOCOL_VERSION, REQUEST_ID, DOCUMENT, 4,
        {'push': {'channels': []}} if config is None else config,
        r'C:\configs', r'C:\previews', 'capture', {})


def _probe_command(mode, heartbeat=None):
    """构造探针命令前缀，transport 会在其后追加内部参数。

    Args:
        mode: 探针模式。
        heartbeat: 心跳文件路径。

    Returns:
        list[str]: 可执行文件与探针参数。
    """
    command = [sys.executable, str(PROBE), '--probe-mode', mode]
    if heartbeat is not None:
        command.extend(['--probe-heartbeat', str(heartbeat)])
    return command


def _handle_count():
    """返回当前进程句柄数量。

    Returns:
        int: 进程句柄计数。
    """
    count = wintypes.DWORD()
    assert _KERNEL32.GetProcessHandleCount(
        _KERNEL32.GetCurrentProcess(), ctypes.byref(count))
    return count.value


def _worker_threads():
    """返回仍存活的 worker 后台线程。

    Returns:
        list[threading.Thread]: 名称以 webgui-worker 开头的线程。
    """
    return [
        thread for thread in threading.enumerate()
        if thread.name.startswith('webgui-worker')]


def _wait_no_worker_threads(timeout=2.0):
    """等待监督线程在投递终态后退出。

    Args:
        timeout: 最长等待秒数。

    Returns:
        bool: 超时前已无 worker 线程时为 True。
    """
    return _wait_until(lambda: not _worker_threads(), timeout=timeout)


def _heartbeat_value(path):
    """读取探针心跳序号；写入中途读到空文件时重试。

    Args:
        path: 心跳文件路径。

    Returns:
        int: 最近一次心跳序号；始终不可读时为 0。
    """
    for _ in range(20):
        try:
            text = path.read_text(encoding='utf-8').strip()
            if text:
                return int(text)
        except (FileNotFoundError, ValueError):
            pass
        time.sleep(0.005)
    return 0


def _wait_until(predicate, timeout=10.0):
    """轮询等待条件成立。

    Args:
        predicate: 返回布尔值的条件。
        timeout: 最长等待秒数。

    Returns:
        bool: 条件在超时前成立时为 True。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def make_transport():
    """返回自动关闭的 transport 工厂，并在收尾后检查无后台线程。"""
    created = []

    def factory(mode='echo', heartbeat=None, command=None):
        results = []
        done = threading.Event()

        def on_reaped(result):
            results.append((result, transport.active))
            done.set()

        transport = WorkerTransport(
            on_reaped=on_reaped,
            command=command if command is not None else _probe_command(
                mode, heartbeat))
        created.append(transport)
        return transport, results, done

    try:
        yield factory
    finally:
        for transport in created:
            transport.close()
        assert all(transport.active is False for transport in created)
        assert _wait_until(lambda: not _worker_threads(), timeout=5.0)


def _reaped(results, done, timeout=10.0):
    """等待终态投递并返回唯一结果。

    Args:
        results: 回调记录的结果列表。
        done: 终态事件。
        timeout: 最长等待秒数。

    Returns:
        TestResult: 唯一终态结果。
    """
    assert done.wait(timeout), 'worker 未在超时内回收'
    assert len(results) == 1, results
    return results[0][0]


def test_success_result_delivered_once_after_full_cleanup(make_transport):
    transport, results, done = make_transport('echo')

    transport.start(_request())

    assert transport.active is True
    result = _reaped(results, done)
    received, active_at_callback = results[0]
    assert received is result
    assert result.request_id == REQUEST_ID
    assert result.document == DOCUMENT
    assert result.revision == 4
    assert result.status == 'success'
    assert active_at_callback is False
    assert transport.active is False
    assert _wait_no_worker_threads()


def test_active_stays_true_while_process_still_alive(make_transport):
    transport, results, done = make_transport('linger')

    transport.start(_request())

    assert _wait_until(lambda: transport.active, timeout=1.0)
    time.sleep(0.2)
    assert done.is_set() is False
    assert transport.active is True
    assert _reaped(results, done).status == 'success'


def test_eof_before_exit_does_not_release_active(make_transport):
    transport, results, done = make_transport('eof-linger')

    transport.start(_request())

    time.sleep(0.2)
    assert done.is_set() is False
    assert transport.active is True
    result = _reaped(results, done)
    assert result.status == 'failure'
    assert result.request_id == REQUEST_ID
    assert transport.active is False


@pytest.mark.parametrize('mode', ['invalid-json', 'truncated', 'extra'])
def test_malformed_result_is_failure(make_transport, mode):
    transport, results, done = make_transport(mode)

    transport.start(_request())

    result = _reaped(results, done)
    assert result.status == 'failure'
    assert result.request_id == REQUEST_ID
    assert result.document == DOCUMENT
    assert result.revision == 4
    assert 'oops' not in result.problem
    assert 'Traceback' not in result.problem
    assert 'Traceback' not in result.solution


def test_empty_result_is_failure(make_transport):
    transport, results, done = make_transport('empty')

    transport.start(_request())

    result = _reaped(results, done)
    assert result.status == 'failure'
    assert result.problem == '测试进程未能完成'


def test_nonzero_exit_is_failure(make_transport):
    transport, results, done = make_transport('nonzero')

    transport.start(_request())

    assert _reaped(results, done).status == 'failure'


def test_failure_result_is_delivered_verbatim(make_transport):
    transport, results, done = make_transport('fail')

    transport.start(_request())

    result = _reaped(results, done)
    assert result.status == 'failure'
    assert result.problem == '探针报告失败'
    assert result.solution == '请重新测试'


def test_cancel_during_spawn_is_cancelled(make_transport):
    transport, results, done = make_transport('delay')

    transport.start(_request())
    transport.cancel(REQUEST_ID)

    started = time.monotonic()
    result = _reaped(results, done)
    assert result.status == 'cancelled'
    assert time.monotonic() - started < 5.0
    assert transport.active is False


def test_cancel_ignores_unknown_request_id(make_transport):
    transport, results, done = make_transport('echo')

    transport.start(_request())
    transport.cancel('test-unknown')

    assert _reaped(results, done).status == 'success'


def test_cancel_after_terminal_commit_is_noop(make_transport):
    transport, results, done = make_transport('echo')

    transport.start(_request())
    assert _reaped(results, done).status == 'success'

    transport.cancel(REQUEST_ID)
    time.sleep(0.2)
    assert len(results) == 1
    assert transport.active is False


def test_cancel_race_delivers_single_terminal(make_transport):
    transport, results, done = make_transport('linger')

    transport.start(_request())
    threads = [
        threading.Thread(target=transport.cancel, args=(REQUEST_ID,))
        for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    result = _reaped(results, done)
    assert result.status in ('success', 'cancelled')
    time.sleep(0.2)
    assert len(results) == 1
    assert transport.active is False


def test_large_request_nonreading_child_cancel(make_transport, tmp_path):
    heartbeat = tmp_path / 'heartbeat'
    transport, results, done = make_transport(
        'nonreading', heartbeat=heartbeat)

    transport.start(_request(config={'blob': 'x' * LARGE_BYTES}))

    assert _wait_until(lambda: _heartbeat_value(heartbeat) >= 2)
    first = _heartbeat_value(heartbeat)
    time.sleep(0.25)
    second = _heartbeat_value(heartbeat)
    assert second > first, '子进程在请求写入阻塞时不再心跳'

    started = time.monotonic()
    transport.cancel(REQUEST_ID)
    result = _reaped(results, done)
    elapsed = time.monotonic() - started

    assert result.status == 'cancelled'
    assert elapsed < 5.0
    assert _heartbeat_value(heartbeat) >= second
    assert transport.active is False
    assert _wait_no_worker_threads()


def test_io_finishing_during_recheck_is_adopted(make_transport, monkeypatch):
    real_io_owner = WorkerTransport._io_owner
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 0.2)
    monkeypatch.setattr(
        transport_module, 'STALLED_RECHECK_SECONDS', 0.3)

    def delayed_io_owner(self, generation, request, request_fd, result_fd):
        time.sleep(0.45)
        return real_io_owner(
            self, generation, request, request_fd, result_fd)

    monkeypatch.setattr(WorkerTransport, '_io_owner', delayed_io_owner)
    transport, results, done = make_transport('empty')

    transport.start(_request())
    result = _reaped(results, done, timeout=10.0)

    assert result.status == 'failure'
    assert result.problem == transport_module.FAILURE_PROBLEM


def test_cancel_wins_over_stalled_io(make_transport, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 0.2)
    monkeypatch.setattr(
        transport_module, 'STALLED_RECHECK_SECONDS', 0.2)
    _install_stalling_io(monkeypatch, release)
    transport, results, done = make_transport('echo')

    transport.start(_request())
    transport.cancel(REQUEST_ID)
    assert not done.wait(1.0)
    assert transport.active is True
    release.set()
    result = _reaped(results, done, timeout=5.0)
    assert result.status == 'cancelled'
    assert transport.active is False
    assert _wait_no_worker_threads(timeout=5.0)


def test_close_during_spawn_aborts_start(make_transport, monkeypatch):
    real_spawn = WorkerTransport._spawn
    spawned = threading.Event()
    proceed = threading.Event()

    def slow_spawn(self, *args):
        spawned.set()
        proceed.wait(5)
        return real_spawn(self, *args)

    monkeypatch.setattr(WorkerTransport, '_spawn', slow_spawn)
    transport, results, done = make_transport('echo')
    errors = []

    def starter():
        try:
            transport.start(_request())
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=starter, name='starter')
    thread.start()
    assert spawned.wait(5)
    transport.close()
    proceed.set()
    thread.join(5)

    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    assert transport.active is False
    assert transport.pid is None
    assert _wait_no_worker_threads(timeout=1.0)


def test_close_before_supervisor_start_aborts_pending_start(make_transport, monkeypatch):
    """监督线程尚未启动时关闭也须使启动回退且清除活动请求。"""
    real_start = threading.Thread.start
    reached = threading.Event()
    proceed = threading.Event()

    def paused_start(thread):
        if thread.name == 'webgui-worker-supervisor':
            reached.set()
            assert proceed.wait(5)
        return real_start(thread)

    monkeypatch.setattr(threading.Thread, 'start', paused_start)
    transport, results, done = make_transport('echo')
    errors = []

    def start_worker():
        try:
            transport.start(_request())
        except RuntimeError as error:
            errors.append(error)

    starter = threading.Thread(target=start_worker, name='starter')
    starter.start()
    assert reached.wait(5)
    try:
        transport.close()
    finally:
        proceed.set()
    starter.join(5)
    assert not starter.is_alive()
    assert errors
    assert done.is_set()
    assert transport.active is False
    assert transport.pid is None


def test_start_encodes_off_caller_thread(make_transport, monkeypatch):
    calls = []
    real_encode = transport_module.worker_protocol.encode_message

    def recording_encode(payload):
        calls.append(threading.get_ident())
        return real_encode(payload)

    monkeypatch.setattr(
        transport_module.worker_protocol, 'encode_message', recording_encode)
    transport, results, done = make_transport('echo')
    ticks = []
    stop = threading.Event()

    def heartbeat():
        while not stop.is_set():
            ticks.append(time.monotonic())
            time.sleep(0.01)

    beater = threading.Thread(target=heartbeat, name='probe-heartbeat')
    beater.start()
    try:
        transport.start(_request(config={'blob': 'x' * LARGE_BYTES}))
        result = _reaped(results, done)
    finally:
        stop.set()
        beater.join()

    gaps = [later - earlier for earlier, later in zip(ticks, ticks[1:])]
    assert calls and calls[0] != threading.get_ident()
    assert result.status == 'success'
    assert max(gaps) < 0.5


def test_repeated_runs_do_not_leak_handles(make_transport):
    transport, results, done = make_transport('echo')

    def cycle():
        results.clear()
        done.clear()
        transport.start(_request())
        assert _reaped(results, done).status == 'success'
        assert _wait_no_worker_threads()

    cycle()
    gc.collect()
    baseline = _handle_count()
    for _ in range(3):
        cycle()
    gc.collect()

    assert _handle_count() <= baseline
    assert _wait_no_worker_threads()


def test_start_failure_closes_handles(make_transport, tmp_path):
    transport, _, _ = make_transport(
        command=[str(tmp_path / 'missing-worker.exe')])
    handles_before = _handle_count()

    with pytest.raises(OSError):
        transport.start(_request())

    assert transport.active is False
    assert _handle_count() == handles_before
    assert not _worker_threads()


def test_start_while_active_is_rejected(make_transport):
    transport, results, done = make_transport('linger')

    transport.start(_request())
    with pytest.raises(RuntimeError):
        transport.start(_request())

    assert _reaped(results, done).status == 'success'


def test_cancel_sends_terminate_then_kill(make_transport, monkeypatch):
    transport, results, done = make_transport('nonreading')
    calls = []
    real_terminate = subprocess.Popen.terminate
    real_kill = subprocess.Popen.kill

    def terminate(process):
        calls.append('terminate')
        return real_terminate(process)

    def kill(process):
        calls.append('kill')
        return real_kill(process)

    monkeypatch.setattr(subprocess.Popen, 'terminate', terminate)
    monkeypatch.setattr(subprocess.Popen, 'kill', kill)

    transport.start(_request())
    transport.cancel(REQUEST_ID)

    assert _reaped(results, done).status == 'cancelled'
    assert calls[0] == 'terminate'
    assert 'kill' not in calls


def test_start_failure_after_spawn_allows_restart(
        make_transport, monkeypatch):
    real_start = threading.Thread.start
    calls = []
    armed = {'value': False}

    def failing_start(thread):
        if (thread.name == 'webgui-worker-io' and armed['value']
                and not calls):
            calls.append(thread.name)
            raise RuntimeError('模拟线程启动失败')
        return real_start(thread)

    monkeypatch.setattr(threading.Thread, 'start', failing_start)
    transport, results, done = make_transport('echo')
    opened = []
    real_open_pipes = WorkerTransport._open_pipes

    def recording_open_pipes(self):
        handles = real_open_pipes(self)
        opened.append(handles[:2])
        return handles

    monkeypatch.setattr(
        WorkerTransport, '_open_pipes', recording_open_pipes)
    transport.start(_request())
    assert _reaped(results, done).status == 'success'
    results.clear()
    done.clear()
    opened.clear()
    assert _wait_no_worker_threads()
    gc.collect()
    handles_before = _handle_count()

    armed['value'] = True
    with pytest.raises(RuntimeError):
        transport.start(_request())
    armed['value'] = False

    assert transport.active is False
    assert transport.pid is None
    assert not _worker_threads()
    gc.collect()
    assert _handle_count() <= handles_before + 1
    assert len(opened) == 1
    for fd in opened[0]:
        with pytest.raises(OSError):
            os.fstat(fd)

    transport.start(_request())

    assert _reaped(results, done).status == 'success'
    assert transport.active is False


def test_io_join_timeout_commits_failure(make_transport, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 0.2)

    def stalled_io_owner(self, generation, payload, request_fd, result_fd):
        os.close(request_fd)
        release.wait(10)
        os.close(result_fd)

    monkeypatch.setattr(
        WorkerTransport, '_io_owner', stalled_io_owner)
    transport, results, done = make_transport('echo')

    transport.start(_request())
    try:
        assert not done.wait(1.0)
        assert transport.active is True
        assert transport.pid is not None
    finally:
        release.set()
    result = _reaped(results, done, timeout=5.0)
    assert result.status == 'failure'
    assert transport.active is False
    assert _wait_until(lambda: not _worker_threads(), timeout=5.0)


def test_fast_reap_does_not_restore_stale_process(make_transport, monkeypatch):
    """监督线程先完成时启动函数不得重新登记已退出进程。"""
    real_start = threading.Thread.start
    completed = threading.Event()

    def supervised_start(thread):
        result = real_start(thread)
        if thread.name == 'webgui-worker-supervisor':
            assert completed.wait(5)
        return result

    monkeypatch.setattr(threading.Thread, 'start', supervised_start)
    transport, results, done = make_transport('echo')
    original = transport.on_reaped

    def record(result):
        try:
            original(result)
        finally:
            completed.set()

    transport.on_reaped = record
    transport.start(_request())
    assert done.is_set()
    assert transport.active is False
    assert transport.pid is None


def _install_stalling_io(monkeypatch, release, stall_generation=1):
    """让指定代际的 I/O 所有者卡住，其余代际走真实实现。

    Args:
        monkeypatch: pytest 的猴子补丁对象。
        release: 测试用来放行卡住线程的事件。
        stall_generation: 需要卡住的代际号。
    """
    real_io_owner = WorkerTransport._io_owner

    def stalling_io_owner(self, generation, payload, request_fd, result_fd):
        if generation != stall_generation:
            return real_io_owner(
                self, generation, payload, request_fd, result_fd)
        os.close(request_fd)
        release.wait(10)
        os.close(result_fd)
        self._store_io_result(generation, [], True)

    monkeypatch.setattr(WorkerTransport, '_io_owner', stalling_io_owner)


def test_retired_io_owner_does_not_touch_new_generation(
        make_transport, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 0.2)
    _install_stalling_io(monkeypatch, release)
    transport, results, done = make_transport('delay')

    transport.start(_request())
    assert not done.wait(1.0)
    assert transport.active is True
    release.set()
    assert _reaped(results, done, timeout=5.0).status == 'failure'
    results.clear()
    done.clear()

    transport.start(_request())
    time.sleep(0.2)
    state = transport._io_thread_state
    assert state is not None, '旧代际清除了新一轮 I/O 线程登记'
    assert state[0] == transport._generation

    transport.cancel(REQUEST_ID)

    assert _reaped(results, done, timeout=5.0).status == 'cancelled'
    assert transport.active is False


def test_cancel_aborts_blocked_synchronous_read(make_transport, monkeypatch):
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 2.0)
    transport, results, done = make_transport(
        command=[sys.executable, '-c', _GRANDCHILD_HOLDER])

    transport.start(_request())
    time.sleep(0.5)
    started = time.monotonic()
    transport.cancel(REQUEST_ID)
    result = _reaped(results, done, timeout=8.0)
    elapsed = time.monotonic() - started

    assert result.status == 'cancelled'
    assert elapsed < 1.5, '取消没有解除同步读取阻塞'


def test_cancel_targets_io_thread_synchronous_cancellation(
        make_transport, monkeypatch):
    calls = []
    monkeypatch.setattr(
        transport_module, '_cancel_thread_io', calls.append)
    transport, results, done = make_transport('linger')

    transport.start(_request())
    assert _wait_until(lambda: transport._io_thread_state is not None)
    thread_id = transport._io_thread_state[1]

    transport.cancel(REQUEST_ID)

    assert calls == [thread_id]
    assert _reaped(results, done, timeout=5.0).status in (
        'success', 'cancelled')


def test_close_returns_when_io_never_finishes(make_transport, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 0.2)
    monkeypatch.setattr(transport_module, 'CLOSE_TIMEOUT', 0.2)
    _install_stalling_io(monkeypatch, release)
    transport, results, done = make_transport('echo')

    transport.start(_request())
    try:
        assert not done.wait(1.0)
        assert transport.active is True
        started = time.monotonic()
        transport.close()
        elapsed = time.monotonic() - started
        assert elapsed < 2.0, 'close 未在有限时间内返回'
        assert transport.active is True
    finally:
        release.set()
    assert _reaped(results, done, timeout=5.0).status == 'cancelled'
    assert _wait_no_worker_threads(timeout=5.0)


def test_close_waits_for_retired_io_thread(make_transport, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(transport_module, 'IO_JOIN_TIMEOUT', 0.2)
    _install_stalling_io(monkeypatch, release)
    transport, results, done = make_transport('echo')

    transport.start(_request())
    assert not done.wait(1.0)
    assert transport.active is True
    release.set()
    assert _reaped(results, done, timeout=5.0).status == 'failure'

    closer = threading.Thread(target=transport.close, name='closer')
    closer.start()
    closer.join(5.0)
    assert not closer.is_alive()


def test_pipe_inheritance_failure_releases_parent_handles(
        make_transport, monkeypatch):
    transport, results, done = make_transport('echo')
    transport.start(_request())
    assert _reaped(results, done).status == 'success'
    results.clear()
    done.clear()
    handles_before = _handle_count()

    real_set_inheritable = transport_module._set_inheritable
    calls = []

    def flaky_set_inheritable(handle, inheritable):
        calls.append(handle)
        if len(calls) == 1:
            raise OSError('模拟继承设置失败')
        return real_set_inheritable(handle, inheritable)

    monkeypatch.setattr(
        transport_module, '_set_inheritable', flaky_set_inheritable)

    with pytest.raises(OSError):
        transport.start(_request())

    assert transport.active is False
    assert _handle_count() <= handles_before
    assert not _worker_threads()

    transport.start(_request())

    assert _reaped(results, done).status == 'success'


def test_terminate_escalates_to_kill():
    transport = WorkerTransport(grace_seconds=0.1)
    calls = []

    class FakeProcess:
        """记录 terminate/wait/kill 顺序的进程替身。"""

        def terminate(self):
            calls.append('terminate')

        def wait(self, timeout=None):
            calls.append(('wait', timeout))
            if timeout is not None and 'kill' not in calls:
                raise subprocess.TimeoutExpired('worker', timeout)
            return 1

        def kill(self):
            calls.append('kill')

    transport._terminate(FakeProcess())

    assert calls == [
        'terminate', ('wait', 0.1), 'kill', ('wait', None)]


def test_cancel_before_start_is_noop(make_transport):
    transport, results, done = make_transport('echo')

    transport.cancel(REQUEST_ID)
    transport.start(_request())

    assert _reaped(results, done).status == 'success'


def test_probe_reports_real_standard_stream_flags(make_transport):
    transport, results, done = make_transport('echo')

    transport.start(_request())
    result = _reaped(results, done)

    assert result.channels == [
        {'stream': 'stdout', 'is_none': False},
        {'stream': 'stderr', 'is_none': False},
    ]
