#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""单消费者串行调度器：调用线程只入队与取快照。"""

import queue
import threading
from dataclasses import replace

from modules.webgui.contracts import ActionCommand
from modules.webgui.contracts import CommandError
from modules.webgui.contracts import ConfirmCommand
from modules.webgui.contracts import EditCommand
from modules.webgui.contracts import Reply
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import StateView
from modules.webgui.contracts import parse_command
from modules.webgui.contracts import reply_to_dict
from modules.webgui.contracts import state_to_dict
from modules.webgui.persistence import SaveCompleted
from modules.webgui.self_updater.self_updater import UpdateEvent
from modules.webgui.test_service import TestResult
from modules.webgui.transactions import DialogCompleted


_STOP = object()

_WAIT_SECONDS = 5.0

# shortcut: 空闲 50 ms 轮询使到期动作有 0–50 ms 偏差，且单次大步只补一次检查；
# 需要毫秒级补偿时改为按到期时间的最小堆调度，不在此处放大轮询频率。
_IDLE_SECONDS = 0.05


class _ClockAdvance:
    """内部事件：推进虚拟时钟并处理到期动作。"""

    __slots__ = ('milliseconds',)

    def __init__(self, milliseconds):
        self.milliseconds = milliseconds


class _ImageChoice:
    """内部图片选择校验事件，不执行原生选择器。"""

    def __init__(self, context, selection):
        """保存不可变准备身份及可选选择结果。"""
        self.context = context
        self.selection = selection


class _Job:
    """队列任务：命令、内部事件或快照请求。"""

    __slots__ = ('command', 'event', 'result', 'done', 'started', 'cancelled')

    def __init__(self, command=None, event=None):
        self.command = command
        self.event = event
        self.result = None
        self.done = threading.Event()
        self.started = False
        self.cancelled = False


class Dispatcher:
    """独占会话的消费者线程，按入队顺序串行处理命令与事件。"""

    def __init__(self, session):
        self._session = session
        self._last_state = session.state_view()
        session.persistence.publisher = self._publish
        session.persistence.events = self._post_event
        session.update_flow.post_event = self.post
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
            try:
                job = self._queue.get(timeout=_IDLE_SECONDS)
            except queue.Empty:
                self._tick_idle()
                continue
            if job is _STOP:
                return
            with self._lock:
                if job.cancelled:
                    continue
                job.started = True
            try:
                self._apply(job)
                if isinstance(job.result, Reply):
                    self._last_state = job.result.state
                elif isinstance(job.result, StateView):
                    self._last_state = job.result
            except Exception:
                request_id = getattr(job.command, 'request_id', '')
                job.result = Reply(
                    request_id, STATUS_ERROR, 'internal_error',
                    self._last_state)
            finally:
                job.done.set()

    def _tick_idle(self):
        """在空闲间隙推进到期保存与磁盘检查；异常转为提示后继续运行。"""
        try:
            changed = self._session.tick()
        except Exception:
            self._record_timer_failure()
            return
        if not changed:
            return
        try:
            self._last_state = self._session.state_view()
        except Exception:
            pass

    def _record_timer_failure(self):
        """把空闲计时异常写入一次性提示，避免生产驱动静默失效。"""
        try:
            self._session.mark_timer_failure()
            self._last_state = self._session.state_view()
        except Exception:
            pass

    def _publish(self, state):
        """供保存调度器发布进行中状态，保证轮询能读到保存中。"""
        self._last_state = state

    def _apply(self, job):
        if job.command is not None:
            if isinstance(job.command, EditCommand):
                job.result = self._session.apply_edit(job.command)
            elif isinstance(job.command, ActionCommand):
                job.result = self._session.apply_action(job.command)
            elif isinstance(job.command, ConfirmCommand):
                job.result = self._session.apply_confirm(job.command)
            return
        if isinstance(job.event, _ClockAdvance):
            self._session.advance_clock(job.event.milliseconds)
            job.result = self._session.state_view()
        elif isinstance(job.event, SaveCompleted):
            self._session.apply_save_result(job.event)
            job.result = self._session.state_view()
        elif isinstance(job.event, DialogCompleted):
            job.result = self._session.dialog_completed(job.event)
        elif isinstance(job.event, _ImageChoice):
            job.result = self._session.check_image_choice(
                job.event.context, job.event.selection)
        elif isinstance(job.event, TestResult):
            job.result = self._session.apply_test_reaped(job.event)
        elif isinstance(job.event, UpdateEvent):
            job.result = self._session.apply_update_event(job.event)
        elif job.event is None:
            job.result = self._session.state_view()

    def _post_event(self, event):
        """供保存线程投递完成事件，只入队不等待消费者。

        Args:
            event: 内部事件。

        Returns:
            bool: 调度器未关闭并成功入队时为 True。
        """
        return self._enqueue(_Job(event=event))

    def check_image_choice(self, context, selection=None):
        """串行检查或登记，超时取消尚未开始的任务以避免迟到登记。"""
        job = _Job(event=_ImageChoice(context, selection))
        if not self._enqueue(job):
            return False
        if not self._wait(job):
            with self._lock:
                if not job.started and not job.done.is_set():
                    job.cancelled = True
                    return False
            job.done.wait()
        return job.result is True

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
        if (isinstance(parsed, (EditCommand, ActionCommand))
                and self._session.transactions.locked
                and not (isinstance(parsed, ActionCommand)
                         and parsed.name == 'cancel_transaction')):
            return self._locked_reply(parsed.request_id)
        if (isinstance(parsed, ActionCommand) and parsed.name == 'save'
                and self._session.persistence.is_saving()):
            return self._busy_reply(parsed.request_id)
        job = _Job(command=parsed)
        if not self._enqueue(job):
            return self._closed_reply(parsed.request_id)
        if not self._wait(job):
            with self._lock:
                if not job.started and not job.done.is_set():
                    job.cancelled = True
                    return self._closed_reply(parsed.request_id, 'timeout')
            job.done.wait()
        return job.result

    def _locked_reply(self, request_id):
        """在事务保护期立即拒绝编辑、保存与切换，不排队也不写盘。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 保护期错误回复。
        """
        return Reply(request_id, STATUS_ERROR, 'locked', self._last_state)

    def _busy_reply(self, request_id):
        """在保存互斥被占用时立即回复 busy，不排队也不补写。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 保存中状态的错误回复。
        """
        state = replace(self._last_state, save_status='saving')
        return Reply(request_id, STATUS_ERROR, 'busy', state)

    def advance(self, milliseconds):
        """推进注入时钟并处理到期动作。

        Args:
            milliseconds: 推进的毫秒数。
        """
        job = _Job(event=_ClockAdvance(milliseconds))
        if not self._enqueue(job):
            return
        self._wait(job)

    def post(self, event):
        """投递内部事件并等待消费者处理完成。

        Args:
            event: 内部事件对象，例如对话框完成事件。

        Returns:
            object: 事件处理结果；调度器关闭或超时时返回 None。
        """
        job = _Job(event=event)
        if not self._enqueue(job):
            return None
        self._wait(job)
        return job.result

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
            elif isinstance(job.event, SaveCompleted):
                self._session.persistence.finish_save()
            elif job.event is None:
                job.result = self._last_state
            job.done.set()
        self._thread.join(timeout=_WAIT_SECONDS)
        self._session.persistence.wait_for_save()

    def _reject(self, request_id, code):
        return Reply(request_id, STATUS_ERROR, code, self.snapshot())
