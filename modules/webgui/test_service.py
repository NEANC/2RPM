#!/usr/bin/env python3
# -_- coding: utf-8 -_
"""测试准备权、执行前保存、外发确认与单活动名额。"""

import copy
import secrets
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Literal

from modules.config_document import ConfigConflictError
from modules.config_document import ConfigSaveError
from modules.config_document import normalize_config_path
from modules.webgui import fields
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import STATUS_OK
from modules.webgui.contracts import Reply
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.persistence import NEEDS_PATH
from modules.webgui.persistence import SAVED
from modules.webgui.persistence import SAVING
from modules.webgui.persistence import fingerprint
from modules.webgui.persistence import is_incomplete
from modules.webgui.transactions import classify_save_target


KINDS = ('capture', 'upload', 'notify')
SEND_KINDS = frozenset({'upload', 'notify'})
RESULT_STATUSES = ('success', 'failure', 'partial', 'cancelled')
RESTORE_KINDS = frozenset({'capture', 'upload'})

_STABLE_ITEM_PARAMETERS = {
    'target_item_id': ('push', 'screenshot', 'targets'),
    'host_item_id': ('push', 'screenshot', 'image_host'),
    'channel_item_id': fields.CHANNEL_LIST_PATH,
}

_IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg'})

STALE_NOTICE = 'test_stale'
STALE_MESSAGE = '文档已变化，测试准备已取消，请重新选择参数'
START_FAILED_NOTICE = 'test_start_failed'
START_FAILED_MESSAGE = '测试启动失败，已释放测试名额'
UNAVAILABLE_NOTICE = 'test_unavailable'
UNAVAILABLE_MESSAGE = '测试功能暂不可用'

IDLE = 'idle'
PREPARING = 'preparing'
RUNNING = 'running'
REAPING = 'reaping'

AWAITING_SAVE = 'awaiting_save'
AWAITING_PARAMETERS = 'awaiting_parameters'
AWAITING_SEND = 'awaiting_send'
AWAITING_PATH = 'awaiting_path'
AWAITING_PATH_CONFIRM = 'awaiting_path_confirm'
AWAITING_OVERWRITE = 'awaiting_overwrite'


@dataclass(frozen=True)
class TestRequest:
    """固定配置快照后交给 worker 的测试请求。"""

    protocol_version: int
    request_id: str
    document: object
    revision: int
    config: dict
    config_dir: str
    session_dir: str
    kind: Literal['capture', 'upload', 'notify']
    parameters: dict


@dataclass(frozen=True)
class TestResult:
    """worker 回收完成后的唯一终态结果。"""

    protocol_version: int
    request_id: str
    document: object
    revision: int
    status: Literal['success', 'failure', 'partial', 'cancelled']
    problem: str = ''
    solution: str = ''
    preview_id: str | None = None
    upload_url: str | None = None
    channels: list = field(default_factory=list)


@dataclass
class _Preparation:
    """准备阶段的内部可变状态；只在消费者线程内变更。"""

    id: str
    kind: str
    document: object
    revision: int
    phase: str
    parameters: dict = field(default_factory=dict)
    options: tuple = ()
    path: Path | None = None
    target: Path | None = None
    expected: str | None = None


@dataclass
class _Active:
    """已占用活动名额的测试请求与取消信号。"""

    request: TestRequest
    cancel_requested: bool = False


def _new_id(prefix):
    """生成不可预测的测试标识。

    Args:
        prefix: 标识前缀。

    Returns:
        str: 带前缀的十六进制标识。
    """
    return f'{prefix}-{secrets.token_hex(8)}'


class TestService:
    """独占会话的测试准备权、执行前保存与单活动名额。"""

    def __init__(self, session, *, worker=None, dialogs=None,
                 session_dir=None):
        self._session = session
        self.worker = worker
        self._dialogs = dialogs
        self._session_dir = (
            Path(session_dir) if session_dir is not None
            else Path(tempfile.gettempdir()) / '2RPM')
        self._preparing = None
        self._active = None
        self._result = None
        self._visible = False
        self._internal_switch = False

    @property
    def preparing(self):
        """返回是否持有准备权。"""
        return self._preparing is not None

    @property
    def active(self):
        """返回是否已占用活动测试名额。"""
        return self._active is not None

    @property
    def request(self):
        """返回当前活动测试请求；没有时为 None。"""
        if self._active is None:
            return None
        return self._active.request

    def _state(self):
        """构造当前测试状态；从未使用时返回 None。

        Returns:
            dict | None: 测试阶段、确认信息与结果标识。
        """
        prep = self._preparing
        active = self._active
        stage = IDLE
        kind = None
        document = None
        revision = 0
        request_id = None
        if prep is not None:
            stage = PREPARING
            kind = prep.kind
            document = prep.document
            revision = prep.revision
        elif active is not None:
            stage = REAPING if active.cancel_requested else RUNNING
            kind = active.request.kind
            document = active.request.document
            revision = active.request.revision
            request_id = active.request.request_id
        elif self._result is None:
            return None
        if kind is None:
            kind = self._result['kind']
            document = self._session.document_key
            revision = self._session.revision
        return {
            'active': active is not None,
            'stage': stage,
            'kind': kind,
            'document': (
                document_key_to_dict(document) if document is not None
                else None),
            'revision': revision,
            'transaction_id': None if prep is None else prep.id,
            'phase': None if prep is None else prep.phase,
            'options': [] if prep is None else list(prep.options),
            'path': (str(prep.target) if prep and prep.phase == AWAITING_PATH_CONFIRM
                     else str(prep.path) if prep and prep.phase == AWAITING_OVERWRITE
                     else None),
            'request_id': request_id,
            'result': copy.deepcopy(self._result),
            'visible': self._visible,
        }

    def _refresh(self):
        self._session.publish_test(self._state())

    def _reply(self, request_id, code, *, ok):
        return Reply(
            request_id, STATUS_OK if ok else STATUS_ERROR, code,
            self._session.state_view())

    def _ok(self, request_id, code):
        return self._reply(request_id, code, ok=True)

    def _error(self, request_id, code):
        return self._reply(request_id, code, ok=False)

    def handle(self, command):
        """受理测试相关动作命令。

        Args:
            command: 已通过身份与编辑序号校验的动作命令。

        Returns:
            Reply: 动作结果；拒绝时不产生任何副作用。
        """
        name = command.name
        request_id = command.request_id
        if name == 'prepare_test':
            kind = command.payload.get('kind')
            if kind not in KINDS:
                return self._error(request_id, 'invalid_test_kind')
            return self.prepare(
                kind, command.document, command.acknowledged_seq,
                request_id=request_id)
        if name == 'select_test':
            return self.select(command)
        if name == 'cancel_test':
            return self.cancel(
                request_id, transaction_id=command.payload.get('transaction_id'),
                active_request_id=command.payload.get('active_request_id'))
        if name == 'show_result':
            return self.show_result(request_id)
        if name == 'hide_result':
            return self.hide_result(request_id)
        if name == 'retry_test':
            return self.retry(request_id)
        return self._error(request_id, 'unknown_action')

    def prepare(self, kind, document, acknowledged_seq, *, request_id='',
                restore=True):
        """先抢准备权，再按保存、参数与外发确认顺序推进。

        Args:
            kind: 测试类型。
            document: 请求的文档身份。
            acknowledged_seq: 前端已确认的编辑序号。
            request_id: 动作请求标识。
            restore: 已有同类型结果时是否只恢复结果。

        Returns:
            Reply: 准备阶段结果；竞争失败时不触碰保存、选择器或 worker。
        """
        session = self._session
        if document != session.document_key:
            return self._error(request_id, 'stale_document')
        if acknowledged_seq != session.edit_seq:
            return self._error(request_id, 'unacknowledged_edit')
        if self.worker is None:
            session.notify(UNAVAILABLE_NOTICE, UNAVAILABLE_MESSAGE)
            return self._error(request_id, 'test_unavailable')
        if self._preparing is not None:
            return self._error(request_id, 'test_busy')
        if self._active is not None:
            return self._error(request_id, 'test_busy')
        if (restore and kind in RESTORE_KINDS
                and self._result is not None
                and self._result['kind'] == kind):
            self._visible = True
            self._refresh()
            return self._ok(request_id, 'test_result_available')
        if self._transactions_busy():
            return self._error(request_id, 'busy')
        if session.has_disk_block():
            return self._error(request_id, 'conflict')

        session.forget({STALE_NOTICE, START_FAILED_NOTICE})
        self._preparing = _Preparation(
            _new_id('test'), kind, session.document_key, session.revision,
            AWAITING_SAVE, parameters={})
        return self._begin(request_id)

    def _transactions_busy(self):
        """返回是否存在文件事务等占用测试准备的情况。

        Returns:
            bool: 存在活动文件事务时为 True。
        """
        return self._session.transactions.active is not None

    def _begin(self, request_id):
        """按保存模式决定是否先补存、路径选择或直接进入参数阶段。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 当前准备阶段结果。
        """
        session = self._session
        if session.auto_save_enabled:
            if session.dirty or session.path is None:
                return self._save_for_test(request_id)
            return self._after_save(request_id)
        if session.dirty or session.path is None:
            prep = self._preparing
            prep.phase = AWAITING_SAVE
            prep.options = ('save', 'cancel')
            self._refresh()
            return self._ok(request_id, 'confirmation_required')
        return self._after_save(request_id)

    def _save_for_test(self, request_id):
        """复用会话唯一保存入口补存当前草稿。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 保存启动、路径选择或失败结果。
        """
        session = self._session
        if session.has_disk_block():
            return self._abort(request_id, 'conflict')
        if is_incomplete(session.draft_document.tree):
            return self._abort(request_id, 'incomplete')
        outcome = session.persistence.save_current()
        if outcome == SAVED:
            return self._after_save(request_id)
        if outcome == SAVING:
            prep = self._preparing
            prep.phase = AWAITING_SAVE
            prep.options = ()
            self._refresh()
            return self._ok(request_id, 'test_saving')
        if outcome == NEEDS_PATH:
            return self._begin_path(request_id)
        return self._abort(request_id, outcome)

    def _after_save(self, request_id):
        """保存完成后复验磁盘一致性并进入参数选择。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 参数阶段、冲突或文档变化结果。
        """
        session = self._session
        prep = self._preparing
        path = session.path
        if path is not None and (
                fingerprint(path) != session.baseline_fingerprint):
            session.persistence.check_external()
            if session.has_disk_block():
                return self._abort(request_id, 'conflict')
            if session.document_key != prep.document:
                return self._abort(request_id, 'test_stale', notice=True)
        prep.document = session.document_key
        prep.revision = session.revision
        prep.phase = AWAITING_PARAMETERS
        prep.options = ('cancel',)
        self._refresh()
        return self._ok(request_id, 'test_parameters_required')

    def _begin_path(self, request_id):
        """为无路径草稿打开首次保存的原生路径选择器。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 路径选择请求。
        """
        prep = self._preparing
        prep.phase = AWAITING_PATH
        prep.options = ('cancel',)
        self._refresh()
        self._request_dialog('save_as')
        return self._ok(request_id, 'path_required')

    def _request_dialog(self, purpose):
        if self._dialogs is not None:
            self._dialogs.request(purpose)

    def dialog_completed(self, event):
        """采用测试准备阶段的原生选择器结果。

        挂起等待路径期间发生编辑或文档变化会令准备上下文失效，
        过期回调必须释放准备名额并记录提示，避免测试服务停留在
        awaiting_path 无法恢复。

        Args:
            event: 宿主投递的对话框完成事件。

        Returns:
            Reply: 覆盖确认、写入结果或取消。
        """
        request_id = event.transaction_id
        prep = self._preparing
        if prep is None or prep.phase != AWAITING_PATH:
            return self._error(request_id, 'unexpected_dialog')
        session = self._session
        if event.document != session.document_key:
            return self._error(request_id, 'stale_document')
        if event.transaction_id != prep.id:
            return self._error(request_id, 'stale_transaction')
        if event.revision != session.revision:
            return self._abort(request_id, 'stale_revision', notice=True)
        if event.failed:
            session.notify('path_unavailable', '无法打开路径选择器')
            return self._abort(request_id, 'path_unavailable')
        if event.selection is None:
            return self._abort(request_id, 'cancelled', ok=True)
        native = Path(str(event.selection))
        target = normalize_config_path(native, program_dir=session.program_dir)
        if not native.is_absolute():
            prep.target = target
            prep.phase = AWAITING_PATH_CONFIRM
            prep.options = ('confirm', 'cancel')
            self._refresh()
            return self._ok(request_id, 'confirmation_required')
        return self._select_target(request_id, target)

    def _select_target(self, request_id, target):
        """确定首次保存目标指纹，必要时取得覆盖确认。

        Args:
            request_id: 请求标识。
            target: 规范化后的绝对目标路径。

        Returns:
            Reply: 覆盖确认、写入结果或拒绝。
        """
        session = self._session
        prep = self._preparing
        decision, value = classify_save_target(
            target, session.path, session.baseline_fingerprint)
        if decision == 'install':
            return self._install(request_id, target, value)
        prep.path = target
        prep.expected = value
        prep.phase = AWAITING_OVERWRITE
        prep.options = ('overwrite', 'cancel')
        self._refresh()
        return self._ok(request_id, 'overwrite_required')

    def _install(self, request_id, target, expected):
        """同步写入首次保存目标并刷新准备阶段的文档身份。

        Args:
            request_id: 请求标识。
            target: 规范化后的绝对目标路径。
            expected: 写入前必须保持的目标指纹；None 表示目标必须不存在。

        Returns:
            Reply: 参数阶段、失败或冲突结果。
        """
        session = self._session
        prep = self._preparing
        if session.persistence.is_saving():
            return self._abort(request_id, 'busy')
        if is_incomplete(session.draft_document.tree):
            return self._abort(request_id, 'incomplete')
        try:
            saved = session.persistence.saver(
                session.draft_document, target,
                expected_fingerprint=expected)
        except ConfigConflictError:
            return self._abort(request_id, 'blocked')
        except (ConfigSaveError, OSError):
            session.mark_save_failed()
            return self._abort(request_id, 'failed')
        self._internal_switch = True
        try:
            session.adopt_switched(saved, 'save_as')
        finally:
            self._internal_switch = False
        session.persistence.note_saved(saved.fingerprint)
        prep.document = session.document_key
        prep.revision = session.revision
        return self._after_save(request_id)

    def confirm(self, command):
        """处理准备阶段的保存、发送、路径与覆盖确认。

        Args:
            command: 确认命令。

        Returns:
            Reply: 阶段推进结果或拒绝。
        """
        request_id = command.request_id
        prep = self._preparing
        if prep is None:
            return self._error(request_id, 'no_transaction')
        session = self._session
        if command.transaction_id != prep.id:
            return self._error(request_id, 'stale_transaction')
        if command.document != session.document_key:
            return self._error(request_id, 'stale_document')
        if command.revision != session.revision:
            return self._error(request_id, 'stale_revision')
        if command.choice not in prep.options:
            return self._error(request_id, 'unexpected_choice')
        choice = command.choice
        if choice == 'cancel':
            return self._abort(request_id, 'cancelled', ok=True)
        if prep.phase == AWAITING_SAVE:
            return self._save_for_test(request_id)
        if prep.phase == AWAITING_SEND:
            return self._accept(request_id)
        if prep.phase == AWAITING_PATH_CONFIRM:
            return self._select_target(request_id, prep.target)
        if prep.phase == AWAITING_OVERWRITE:
            return self._install(request_id, prep.path, prep.expected)
        return self._error(request_id, 'unexpected_choice')

    def select(self, command):
        """采用前端提交的测试参数，随后进入外发确认或直接执行。

        Args:
            command: select_test 动作命令。

        Returns:
            Reply: 外发确认、直接启动或参数拒绝。
        """
        request_id = command.request_id
        prep = self._preparing
        if prep is None:
            return self._error(request_id, 'no_test')
        if command.payload.get('transaction_id') != prep.id:
            return self._error(request_id, 'stale_transaction')
        if command.document != self._session.document_key:
            return self._error(request_id, 'stale_document')
        if prep.phase != AWAITING_PARAMETERS:
            return self._error(request_id, 'unexpected_choice')
        parameters = command.payload.get('parameters')
        if (not isinstance(parameters, dict)
                or any(type(key) is not str for key in parameters)):
            return self._error(request_id, 'invalid_test_parameters')
        if not self._parameters_valid(prep.kind, parameters):
            return self._error(request_id, 'invalid_test_parameters')
        if prep.kind == 'upload':
            parameters = dict(parameters)
            parameters.pop('host', None)
            item_id = parameters.get('host_item_id')
            if type(item_id) is not str or not item_id:
                return self._error(request_id, 'invalid_test_parameters')
            host = self._session.stable_item(
                ('push', 'screenshot', 'image_host'), item_id)
            if not isinstance(host, Mapping):
                return self._error(request_id, 'invalid_test_parameters')
            parameters['host'] = host
        prep.parameters = copy.deepcopy(parameters)
        if prep.kind in SEND_KINDS:
            prep.phase = AWAITING_SEND
            prep.options = ('send', 'cancel')
            self._refresh()
            return self._ok(request_id, 'confirmation_required')
        return self._accept(request_id)

    def _parameters_valid(self, kind, parameters):
        """按测试类型检查必需参数、绝对图片路径与稳定项身份。

        Args:
            kind: 测试类型。
            parameters: 前端提交的参数。

        Returns:
            bool: 参数合法且所选稳定项仍属于当前列表时为 True。
        """
        if kind == 'upload':
            image_path = parameters.get('image_path')
            if type(image_path) is not str or not image_path:
                return False
            if not Path(image_path).is_absolute():
                return False
            if Path(image_path).suffix.lower() not in _IMAGE_SUFFIXES:
                return False
            if not self._session.test_image_registered(image_path):
                return False
        return self._stable_items_valid(parameters)

    def _stable_items_valid(self, parameters):
        """校验参数携带的稳定项身份仍存在于对应列表。

        Args:
            parameters: 已确定的测试参数。

        Returns:
            bool: 全部稳定项仍存在时为 True。
        """
        for name, list_path in _STABLE_ITEM_PARAMETERS.items():
            if name not in parameters:
                continue
            item_id = parameters[name]
            if type(item_id) is not str or not item_id:
                return False
            if not self._session.has_stable_item(list_path, item_id):
                return False
        return True

    def _image_available(self, parameters):
        """判断上传参数中的图片仍为存在的绝对文件。

        Args:
            parameters: 已确定的测试参数。

        Returns:
            bool: 上传图片仍可读取时为 True。
        """
        image_path = parameters.get('image_path')
        if image_path is None:
            return True
        return Path(image_path).is_file()

    def _accept(self, request_id):
        """复验文档、修订、磁盘与参数后原子占用活动名额。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 启动结果、过期或启动失败。
        """
        session = self._session
        prep = self._preparing
        if prep.document != session.document_key:
            return self._abort(request_id, 'test_stale', notice=True)
        if prep.revision != session.revision:
            return self._abort(request_id, 'test_stale', notice=True)
        if session.has_disk_block():
            return self._abort(request_id, 'conflict')
        path = session.path
        if path is None:
            return self._abort(request_id, 'no_document')
        if fingerprint(path) != session.baseline_fingerprint:
            return self._abort(request_id, 'test_stale', notice=True)
        if is_incomplete(session.draft_document.tree):
            return self._abort(request_id, 'incomplete')
        if (not self._stable_items_valid(prep.parameters)
                or not self._image_available(prep.parameters)):
            return self._abort(request_id, 'test_stale', notice=True)
        config_dir = Path(path).resolve().parent
        session_dir = Path(self._session_dir).resolve()
        request = TestRequest(
            PROTOCOL_VERSION, _new_id('test'), session.document_key,
            session.revision, copy.deepcopy(session.draft_document.tree),
            str(config_dir), str(session_dir), prep.kind,
            copy.deepcopy(prep.parameters))
        self._preparing = None
        self._result = None
        self._visible = False
        self._active = _Active(request)
        self._refresh()
        try:
            self.worker.start(request)
        except Exception:
            self._active = None
            session.clear_test_image()
            session.notify(START_FAILED_NOTICE, START_FAILED_MESSAGE)
            self._refresh()
            return self._error(request_id, 'failed')
        session.clear_test_image()
        return self._ok(request_id, 'test_started')

    def cancel(self, request_id='', *, transaction_id=None,
               active_request_id=None):
        """准备阶段释放准备权；运行阶段只设置取消信号。

        Args:
            request_id: 请求标识。
            transaction_id: 指定准备事务的身份。
            active_request_id: 指定运行请求身份。

        Returns:
            Reply: 取消或回收中结果。
        """
        if self._preparing is not None:
            if transaction_id != self._preparing.id:
                return self._error(request_id, 'stale_transaction')
            return self._abort(request_id, 'cancelled', ok=True)
        active = self._active
        if active is None:
            return self._error(request_id, 'no_test')
        if transaction_id is not None:
            return self._error(request_id, 'stale_transaction')
        if active_request_id != active.request.request_id:
            return self._error(request_id, 'test_stale')
        if not active.cancel_requested:
            active.cancel_requested = True
            self.worker.cancel(active.request.request_id)
        self._refresh()
        return self._ok(request_id, 'cancelling')

    def on_reaped(self, result):
        """释放活动名额并提交唯一终态；重复或错请求调用无副作用。

        Args:
            result: worker 回收完成后的终态结果。
        """
        active = self._active
        if active is None or result.request_id != active.request.request_id:
            return
        request = active.request
        if (request.document != self._session.document_key
                or result.document != request.document
                or result.revision != request.revision):
            self._active = None
            self._session.notify(STALE_NOTICE, STALE_MESSAGE)
            self._refresh()
            return
        status = (
            result.status if result.status in RESULT_STATUSES else 'failure')
        self._result = {
            'kind': active.request.kind,
            'request_id': active.request.request_id,
            'document': document_key_to_dict(active.request.document),
            'revision': active.request.revision,
            'status': status,
            'problem': result.problem,
            'solution': result.solution,
            'preview_id': result.preview_id,
            'upload_url': result.upload_url,
            'channels': list(result.channels),
        }
        self._visible = True
        self._active = None
        self._refresh()

    def on_save_completed(self, event):
        """在消费者采用补存结果后继续或终止准备。

        Args:
            event: 保存完成事件。
        """
        prep = self._preparing
        if prep is None or prep.phase != AWAITING_SAVE:
            return
        session = self._session
        if event.snapshot.document != session.document_key:
            return
        if event.outcome != SAVED:
            self._preparing = None
            self._refresh()
            return
        if session.dirty:
            self._abort(prep.id, 'test_stale', notice=True)
            return
        self._after_save(prep.id)

    def on_document_changed(self):
        """文档身份变化时清除旧结果，并在非内部保存时结束准备动作。"""
        self._session.clear_test_image()
        had_result = self._result is not None or self._visible
        self._result = None
        self._visible = False
        if self._preparing is None or self._internal_switch:
            if had_result or self._active is not None:
                self._refresh()
            return
        self._preparing = None
        self._session.notify(STALE_NOTICE, STALE_MESSAGE)
        self._refresh()

    def show_result(self, request_id=''):
        """恢复已有结果弹窗；不解除活动名额。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 显示结果、运行中或缺失结果。
        """
        if self._result is not None:
            self._visible = True
            self._refresh()
            return self._ok(request_id, 'shown')
        if self._active is not None:
            return self._ok(request_id, 'test_running')
        return self._error(request_id, 'no_result')

    def hide_result(self, request_id=''):
        """只隐藏结果弹窗，不释放活动名额。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 隐藏结果；没有测试时为 no_result。
        """
        if self._result is None and self._preparing is None \
                and self._active is None:
            return self._error(request_id, 'no_result')
        self._visible = False
        self._refresh()
        return self._ok(request_id, 'hidden')

    def retry(self, request_id=''):
        """再次发起上一次结果对应的测试，不重放被拒绝的切换。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 新一轮准备结果。
        """
        if self._active is not None or self._preparing is not None:
            return self._error(request_id, 'test_busy')
        if self._result is None:
            return self._error(request_id, 'no_result')
        session = self._session
        return self.prepare(
            self._result['kind'], session.document_key, session.edit_seq,
            request_id=request_id, restore=False)

    def _abort(self, request_id, code, *, ok=False, notice=False):
        """释放准备权并返回结果。

        Args:
            request_id: 请求标识。
            code: 稳定结果码。
            ok: 是否为可接受的取消结果。
            notice: 是否记录一次文档变化提示。

        Returns:
            Reply: 释放后的状态回复。
        """
        self._preparing = None
        self._session.clear_test_image()
        if notice:
            self._session.notify(STALE_NOTICE, STALE_MESSAGE)
        self._refresh()
        return self._reply(request_id, code, ok=ok)
