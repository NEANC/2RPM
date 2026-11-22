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
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name='webgui-dispatch', daemon=True)
        self._thread.start()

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
        self._queue.put(job)
        job.done.wait()
        return job.result

    def post(self, event):
        """投递内部事件并等待消费者处理完成。

        Args:
            event: 内部事件对象；本任务仅按序处理，不产生副作用。
        """
        job = _Job(event=event)
        self._queue.put(job)
        job.done.wait()

    def snapshot(self):
        """读取与内部状态隔离的状态快照。

        Returns:
            StateView: 当前状态副本。
        """
        job = _Job()
        self._queue.put(job)
        job.done.wait()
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
        """桥接入口：读取指定状态版本之后的状态。

        Args:
            after_version: 前端已见的最新 state_version。

        Returns:
            dict: state_version 与状态；版本未前进时 state 为 None。
        """
        if type(after_version) is not int:
            after_version = 0
        state = self.snapshot()
        return {
            'state_version': state.state_version,
            'state': (state_to_dict(state)
                      if state.state_version > after_version else None),
        }

    def close(self):
        """停止消费者线程；重复调用无副作用。"""
        if self._closed:
            return
        self._closed = True
        self._queue.put(_STOP)
        self._thread.join(timeout=5)

    def _reject(self, request_id, code):
        return Reply(request_id, STATUS_ERROR, code, self.snapshot())
