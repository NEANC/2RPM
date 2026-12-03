#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""受限桥接：只暴露调度、轮询与已登记预览，先验证再交给调度器。"""

from modules.webgui.contracts import CommandError
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import parse_command

MAX_COMMAND_STRING_LENGTH = 1024 * 1024


def _contains_oversized_string(payload):
    """检查命令内任意字符串字段是否超过上限。

    Args:
        payload: 网页传入的任意 JSON 结构。

    Returns:
        bool: 存在超过 1 MiB 的字符串时为 True。
    """
    pending = [payload]
    while pending:
        value = pending.pop()
        if type(value) is str:
            if len(value) > MAX_COMMAND_STRING_LENGTH:
                return True
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple)):
            pending.extend(value)
    return False


def _test_preview_id(state):
    """从状态快照提取测试结果中的预览标识。

    Args:
        state: 回复或轮询中的状态字典。

    Returns:
        str | None: 合法预览标识；缺失或类型不符时为 None。
    """
    test = state.get('test')
    if not isinstance(test, dict):
        return None
    result = test.get('result')
    if not isinstance(result, dict):
        return None
    preview_id = result.get('preview_id')
    if type(preview_id) is not str or not preview_id:
        return None
    return preview_id


def _default_choose_image():
    """使用宿主窗口的图片选择器返回本地路径；不可用时返回 None。

    Returns:
        str | None: 所选图片的绝对路径。
    """
    import webview

    windows = getattr(webview, 'windows', None) or []
    if not windows:
        return None
    selection = windows[0].create_file_dialog(
        webview.OPEN_DIALOG,
        file_types=('图片 (*.png;*.jpg;*.jpeg)',))
    if isinstance(selection, (list, tuple)):
        selection = selection[0] if selection else None
    return selection


class Bridge:
    """网页唯一可见的 Python 能力，不提供窗口、路径或通用执行。"""

    def __init__(self, dispatcher, resources=None, image_chooser=None):
        self._dispatcher = dispatcher
        self._resources = resources
        self._image_chooser = image_chooser

    def choose_image(self, context=None):
        """用受限图片选择器返回本地图片路径，异常或取消返回 None。

        Returns:
            str | None: 已登记到当前会话的图片绝对路径。
        """
        chooser = (
            self._image_chooser if self._image_chooser is not None
            else _default_choose_image)
        try:
            if not isinstance(context, dict) or _contains_oversized_string(context):
                return None
            command = parse_command({
                **context, 'type': 'confirm', 'request_id': 'choose-image',
                'choice': 'choose-image',
            })
            if self._dispatcher.check_image_choice(command) is not True:
                return None
            selection = chooser()
        except Exception:
            return None
        if type(selection) is not str or not selection.strip():
            return None
        try:
            registered = self._dispatcher.check_image_choice(command, selection)
        except Exception:
            return None
        if registered is not True:
            return None
        return selection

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
                if (type(candidate) is str
                        and len(candidate) <= MAX_COMMAND_STRING_LENGTH):
                    request_id = candidate
            if _contains_oversized_string(command):
                return self._error(request_id, 'command_too_large')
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
            if not isinstance(result, dict):
                return {'state_version': 0, 'state': None}
            self._observe(result.get('state'))
            return result
        except Exception:
            return {'state_version': 0, 'state': None}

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
        """把状态中的文档身份交给资源登记表，并登记测试预览。

        Args:
            state: 回复或轮询中的状态字典。
        """
        if self._resources is None or not isinstance(state, dict):
            return
        self._resources.observe_document(state.get('document'))
        register = getattr(self._resources, 'register_preview_id', None)
        preview_id = _test_preview_id(state)
        if register is None or preview_id is None:
            return
        try:
            register(preview_id)
        except Exception:
            return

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
        return {
            'request_id': request_id,
            'status': STATUS_ERROR,
            'code': code,
            'state': state or {},
        }
