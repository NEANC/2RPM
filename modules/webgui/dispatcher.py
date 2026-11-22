#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""单消费者串行调度器：调用线程只入队与取快照。"""

import queue
import threading

from modules.webgui.contracts import ActionCommand
from modules.webgui.contracts import CommandError
from modules.webgui.contracts import ConfirmCommand
from modules.webgui.contracts import EditCommand
from modules.webgui.contracts import Reply
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import parse_command
from modules.webgui.contracts import reply_to_dict
from modules.webgui.contracts import state_to_dict


_STOP = object()

_WAIT_SECONDS = 5.0


class _Job:
    """队列任务：命令、内部事件或快照请求。"""

    __slots__ = ('command', 'event', 'result', 'done')

    def __init__(self, command=None, event=None):
        self.command = command
        self.event = event
        self.result = None
        self.done = threading.Event()


class Dispatcher:
    """独占会话的消费者线程，按入队顺序串行处理命令与事件。"""

    def __init__(self, session):
        self._session = session
        self._last_state = session.state_view()
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name='webgui-dispatch', daemon=True)
        self._thread.start()

    def _enqueue(self, job):
        """在关闭检查保护下入队任务。

        Args:
            job: 待处理任务。

        Returns:
            bool: 调度器未关闭并成功入队时为 True。
        """
        with self._lock:
            if self._closed:
                return False
            self._queue.put(job)
            return True

    def _wait(self, job):
        """等待任务完成，超时返回 False。

        Args:
            job: 已入队的任务。

        Returns:
            bool: 任务在超时前完成时为 True。
        """
        return job.done.wait(timeout=_WAIT_SECONDS)

    def _closed_reply(self, request_id, code='closed'):
        """以最近快照构造关闭或超时的错误回复。

        Args:
            request_id: 请求标识。
            code: 稳定错误码。

        Returns:
            Reply: 错误回复。
        """
        return Reply(request_id, STATUS_ERROR, code, self._last_state)

    def _run(self):
        while True:
            job = self._queue.get()
            if job is _STOP:
                return
            try:
                self._apply(job)
                if isinstance(job.result, Reply):
                    self._last_state = job.result.state
                elif job.result is not None:
                    self._last_state = job.result
            except Exception:
                request_id = getattr(job.command, 'request_id', '')
                job.result = Reply(
                    request_id, STATUS_ERROR, 'internal_error',
                    self._last_state)
            finally:
                job.done.set()

    def _apply(self, job):
        if job.command is not None:
            if isinstance(job.command, EditCommand):
                job.result = self._session.apply_edit(job.command)
            elif isinstance(job.command, ActionCommand):
                job.result = self._session.apply_action(job.command)
            elif isinstance(job.command, ConfirmCommand):
                job.result = self._session.apply_confirm(job.command)
            return
        if job.event is None:
            job.result = self._session.state_view()

    def submit(self, command):
        """解析并入队一条桥接命令，等待消费者处理完成。

        Args:
            command: 桥接命令字典。

        Returns:
            Reply: 命令回复；非法命令不触碰会话状态。
        """
        if not isinstance(command, dict):
            return self._reject('', 'invalid_command')
        try:
            parsed = parse_command(command)
        except CommandError as error:
            request_id = command.get('request_id')
            if type(request_id) is not str:
                request_id = ''
            return self._reject(request_id, error.code)
        job = _Job(command=parsed)
        if not self._enqueue(job):
            return self._closed_reply(parsed.request_id)
        if not self._wait(job):
            return self._closed_reply(parsed.request_id, 'timeout')
        return job.result

    def post(self, event):
        """投递内部事件并等待消费者处理完成。

        Args:
            event: 内部事件对象；本任务仅按序处理，不产生副作用。
        """
        job = _Job(event=event)
        if not self._enqueue(job):
            return
        self._wait(job)

    def snapshot(self):
        """读取与内部状态隔离的状态快照。

        Returns:
            StateView: 当前状态副本；关闭或超时时返回最近快照。
        """
        job = _Job()
        if not self._enqueue(job):
            return self._last_state
        if not self._wait(job):
            return self._last_state
        return job.result

    def dispatch(self, command):
        """桥接入口：执行命令并返回 JSON 结构回复。

        Args:
            command: 桥接命令字典。

        Returns:
            dict: 回复的 JSON 结构。
        """
        return reply_to_dict(self.submit(command))

    def poll(self, after_version):
        """桥接入口：直接读取最近发布的状态快照，不排队等待。

        Args:
            after_version: 前端已见的最新 state_version。

        Returns:
            dict: state_version 与状态；版本未前进时 state 为 None。
        """
        if type(after_version) is not int:
            after_version = 0
        state = self._last_state
        return {
            'state_version': state.state_version,
            'state': (state_to_dict(state)
                      if state.state_version > after_version else None),
        }

    def close(self):
        """停止消费者线程，清空队列并置位未完成任务；重复调用无副作用。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            pending = []
            while True:
                try:
                    pending.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            self._queue.put(_STOP)
        for job in pending:
            if job is _STOP:
                continue
            if job.command is not None:
                job.result = self._closed_reply(job.command.request_id)
            elif job.event is None:
                job.result = self._last_state
            job.done.set()
        self._thread.join(timeout=_WAIT_SECONDS)

    def _reject(self, request_id, code):
        return Reply(request_id, STATUS_ERROR, code, self.snapshot())
