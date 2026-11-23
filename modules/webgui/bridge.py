#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""受限桥接：只暴露调度、轮询与已登记预览，先验证再交给调度器。"""

from modules.webgui.contracts import CommandError
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import parse_command


class Bridge:
    """网页唯一可见的 Python 能力，不提供窗口、路径或通用执行。"""

    def __init__(self, dispatcher, resources=None):
        self._dispatcher = dispatcher
        self._resources = resources

    def dispatch(self, command):
        """验证命令结构后交给调度器，任何异常都转为安全错误码。

        Args:
            command: 网页传入的命令字典。

        Returns:
            dict: 命令回复；非法或内部失败时为安全错误回复。
        """
        request_id = ''
        try:
            if isinstance(command, dict):
                candidate = command.get('request_id')
                if type(candidate) is str:
                    request_id = candidate
            try:
                parse_command(command)
            except CommandError as error:
                return self._error(request_id, error.code)
            reply = self._dispatcher.dispatch(command)
            if not isinstance(reply, dict):
                return self._error(request_id, 'internal_error')
            self._observe(reply.get('state'))
            return reply
        except Exception:
            return self._error(request_id, 'internal_error')

    def poll(self, after_version=0):
        """只读返回最近快照，不入队也不触发命令。

        Args:
            after_version: 前端已见的最新 state_version。

        Returns:
            dict: state_version 与可选状态；失败时返回空快照。
        """
        if type(after_version) is not int:
            after_version = 0
        try:
            result = self._dispatcher.poll(after_version)
        except Exception:
            return {'state_version': 0, 'state': None}
        if not isinstance(result, dict):
            return {'state_version': 0, 'state': None}
        self._observe(result.get('state'))
        return result

    def preview(self, preview_id):
        """把已登记测试图像转为 data URL，未登记 ID 一律拒绝。

        Args:
            preview_id: 后端登记后返回的预览 ID。

        Returns:
            str | None: data URL；未登记、非法或资源异常时为 None。
        """
        if self._resources is None:
            return None
        try:
            return self._resources.preview(preview_id)
        except Exception:
            return None

    def _observe(self, state):
        """把状态中的文档身份交给资源登记表，切换时清理预览。

        Args:
            state: 回复或轮询中的状态字典。
        """
        if self._resources is None or not isinstance(state, dict):
            return
        self._resources.observe_document(state.get('document'))

    def _latest_state(self):
        """读取最近状态用于构造错误回复，不影响任何队列。

        Returns:
            dict: 最近状态；不可用时为空字典。
        """
        try:
            snapshot = self._dispatcher.poll(-1)
        except Exception:
            return {}
        if not isinstance(snapshot, dict):
            return {}
        state = snapshot.get('state')
        return state if isinstance(state, dict) else {}

    def _error(self, request_id, code):
        """构造与正常回复同形状的安全错误回复。

        Args:
            request_id: 请求标识；未知时为空字符串。
            code: 稳定错误码。

        Returns:
            dict: 含状态与错误码的回复。
        """
        state = self._latest_state()
        if state:
            self._observe(state)
        return {
            'request_id': request_id,
            'status': STATUS_ERROR,
            'code': code,
            'state': state or {},
        }
