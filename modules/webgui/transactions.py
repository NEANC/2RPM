#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""文件、确认、冲突与退出事务：可恢复的单一交互事务。"""

import secrets
from dataclasses import dataclass
from pathlib import Path

from modules.config_document import ConfigConflictError
from modules.config_document import ConfigSaveError
from modules.config_document import new_document
from modules.config_document import normalize_config_path
from modules.config_document import save_document
from modules.webgui.contracts import Reply
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import STATUS_OK
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.persistence import fingerprint
from modules.webgui.persistence import is_incomplete


COMPLETED = 'completed'
CANCELLED = 'cancelled'
BLOCKED = 'blocked'
RELOADED = 'reloaded'
FAILED = 'failed'

SAVED = 'saved'
DEFERRED = 'deferred'
CONFIRMATION_REQUIRED = 'confirmation_required'
PATH_REQUIRED = 'path_required'
OVERWRITE_REQUIRED = 'overwrite_required'
TEST_REQUIRED = 'test_required'

AWAITING_CHOICE = 'awaiting_choice'
AWAITING_PATH = 'awaiting_path'
AWAITING_OVERWRITE = 'awaiting_overwrite'
AWAITING_TEST = 'awaiting_test'

_FILE_NOTICES = frozenset({
    'save_as_failed',
    'save_as_conflict',
    'new_failed',
    'new_conflict',
    'open_failed',
    'reload_failed',
})


@dataclass(frozen=True)
class DialogCompleted:
    """宿主完成原生选择器后投递的内部事件。"""

    transaction_id: str
    document: object
    revision: int
    selection: str | None


@dataclass(frozen=True)
class Transaction:
    """单一交互事务的只读视图；确认绑定 id、文档身份与修订号。"""

    id: str
    kind: str
    document: object
    revision: int
    phase: str
    choice: str | None
    expected_fingerprint: str | None


@dataclass
class _Active:
    """事务的内部可变状态；只在消费者线程内变更。"""

    id: str
    kind: str
    document: object
    revision: int
    phase: str
    choice: str | None
    expected_fingerprint: str | None
    options: tuple[str, ...] = ()
    path: Path | None = None
    locked: bool = False
    discard: bool = False


def _new_id():
    """生成不可预测的事务标识。

    Returns:
        str: 十六进制事务标识。
    """
    return secrets.token_hex(8)


class Transactions:
    """独占会话的文件、确认、冲突与退出事务管理器。"""

    def __init__(self, session, *, dialogs=None):
        self._session = session
        self._dialogs = dialogs
        self._active = None

    @property
    def active(self):
        """返回当前活动事务；没有时为 None。"""
        return self._active

    @property
    def locked(self):
        """返回是否处于编辑、保存与文档切换保护期。"""
        return self._active is not None and self._active.locked

    @property
    def conflict_prompt(self):
        """返回当前事务是否为冲突处理菜单。"""
        return self._active is not None and self._active.kind == 'conflict'

    def view(self):
        """返回当前事务的只读视图。

        Returns:
            Transaction | None: 事务视图；没有活动事务时为 None。
        """
        active = self._active
        if active is None:
            return None
        return Transaction(
            active.id, active.kind, active.document, active.revision,
            active.phase, active.choice, active.expected_fingerprint)

    def to_state(self):
        """把当前事务转为桥接 JSON 结构。

        Returns:
            dict | None: 含阶段、选项与规范化路径的字典。
        """
        active = self._active
        if active is None:
            return None
        return {
            'id': active.id,
            'kind': active.kind,
            'document': document_key_to_dict(active.document),
            'revision': active.revision,
            'phase': active.phase,
            'choice': active.choice,
            'expected_fingerprint': active.expected_fingerprint,
            'options': list(active.options),
            'path': None if active.path is None else str(active.path),
        }

    def begin(self, command):
        """受理文件类动作，建立单一交互事务并进入首个阶段。

        Args:
            command: 已通过身份与编辑序号校验的动作命令。

        Returns:
            Reply: 首个阶段的结果；拒绝时不产生任何副作用。
        """
        request_id = command.request_id
        if self._active is not None:
            return self._error(request_id, 'busy')
        if self._session.persistence.is_saving():
            return self._error(request_id, 'busy')
        if command.name in ('save', 'save_as'):
            return self._begin_save_as(command)
        return self._error(request_id, 'unknown_action')

    def answer(self, command):
        """校验并推进事务确认，拒绝重复、过期或错文档的回答。

        Args:
            command: 确认命令。

        Returns:
            Reply: 阶段推进结果；拒绝时保持全部状态不变。
        """
        session = self._session
        if command.document != session.document_key:
            return self._error(command.request_id, 'stale_document')
        active = self._active
        if active is None:
            return self._error(command.request_id, 'no_transaction')
        if command.transaction_id != active.id:
            return self._error(command.request_id, 'stale_transaction')
        if active.kind != 'conflict' and command.revision != session.revision:
            return self._error(command.request_id, 'stale_revision')
        if command.choice not in active.options:
            return self._error(command.request_id, 'unexpected_choice')
        active.choice = command.choice
        session.touch()
        return self._advance(command.request_id)

    def dialog_completed(self, event):
        """采用宿主选择器结果，推进路径确认、覆盖确认与写入。

        Args:
            event: 宿主投递的对话框完成事件。

        Returns:
            Reply: 写入或取消结果；拒绝时保持原身份、路径与草稿。
        """
        request_id = event.transaction_id
        session = self._session
        if event.document != session.document_key:
            return self._error(request_id, 'stale_document')
        active = self._active
        if active is None:
            return self._error(request_id, 'no_transaction')
        if event.transaction_id != active.id:
            return self._error(request_id, 'stale_transaction')
        if event.revision != session.revision:
            return self._error(request_id, 'stale_revision')
        if active.phase != AWAITING_PATH:
            return self._error(request_id, 'unexpected_dialog')
        if event.selection is None:
            return self._finish(CANCELLED, request_id)
        native = Path(str(event.selection))
        target = normalize_config_path(native, program_dir=session.program_dir)
        if not native.is_absolute():
            active.path = target
            active.phase = AWAITING_CHOICE
            active.choice = None
            active.options = ('confirm', 'cancel')
            session.touch()
            return self._ok(request_id, CONFIRMATION_REQUIRED)
        return self._prepare_target(request_id, target)

    def cancel(self, command):
        """取消当前事务，恢复可编辑状态。

        Args:
            command: 取消事务动作命令。

        Returns:
            Reply: 取消结果；没有事务时拒绝。
        """
        if self._active is None:
            return self._error(command.request_id, 'no_transaction')
        return self._finish(CANCELLED, command.request_id)

    def invalidate_for_edit(self):
        """普通输入使尚未进入保护期的原动作失效。

        冲突处理菜单不因编辑关闭，编辑后仍可重载、另存为或暂不处理。
        """
        active = self._active
        if active is not None and not active.locked and active.kind != 'conflict':
            self._active = None

    def _begin_save_as(self, command):
        session = self._session
        if is_incomplete(session.draft_document.tree):
            return self._error(command.request_id, 'incomplete')
        session.forget(_FILE_NOTICES)
        session.persistence.cancel_pending()
        self._active = _Active(
            _new_id(), 'save_as', session.document_key, session.revision,
            AWAITING_PATH, None, None, locked=True)
        session.touch()
        self._request('save_as')
        return self._ok(command.request_id, PATH_REQUIRED)

    def _advance(self, request_id):
        active = self._active
        if active.phase == AWAITING_OVERWRITE:
            return self._advance_overwrite(request_id)
        if active.phase == AWAITING_CHOICE:
            return self._advance_path_choice(request_id)
        return self._error(request_id, 'unexpected_choice')

    def _advance_path_choice(self, request_id):
        active = self._active
        if active.choice == 'cancel':
            return self._finish(CANCELLED, request_id)
        if active.choice == 'confirm' and active.path is not None:
            return self._prepare_target(request_id, active.path)
        return self._error(request_id, 'unexpected_choice')

    def _advance_overwrite(self, request_id):
        active = self._active
        if active.choice == 'cancel':
            return self._finish(CANCELLED, request_id)
        if active.choice != 'overwrite':
            return self._error(request_id, 'unexpected_choice')
        return self._install(
            request_id, active.path, active.expected_fingerprint)

    def _prepare_target(self, request_id, target):
        """确定最终目标指纹，必要时先取得覆盖确认。

        Args:
            request_id: 请求标识。
            target: 规范化后的绝对目标路径。

        Returns:
            Reply: 覆盖确认请求、写入结果或拒绝。
        """
        session = self._session
        active = self._active
        if session.has_disk_block() and target == session.path:
            return self._error(request_id, 'same_path')
        current = fingerprint(target)
        if target == session.path and current == session.baseline_fingerprint:
            return self._install(request_id, target, current)
        if current is None:
            return self._install(request_id, target, None)
        active.path = target
        active.expected_fingerprint = current
        active.phase = AWAITING_OVERWRITE
        active.choice = None
        active.options = ('overwrite', 'cancel')
        session.touch()
        return self._ok(request_id, OVERWRITE_REQUIRED)

    def _install(self, request_id, target, expected):
        """在保护期内同步写入目标并采用新基线。

        Args:
            request_id: 请求标识。
            target: 规范化后的绝对目标路径。
            expected: 写入前必须保持的目标指纹；None 表示目标必须仍不存在。

        Returns:
            Reply: 完成、拒绝或失败结果。
        """
        session = self._session
        active = self._active
        kind = active.kind
        document = new_document() if kind == 'new' else session.draft_document
        try:
            saved = save_document(
                document, target, expected_fingerprint=expected)
        except ConfigConflictError:
            session.notify('save_as_conflict', '目标文件已变化，已保留当前草稿')
            return self._finish(BLOCKED, request_id)
        except (ConfigSaveError, OSError):
            session.notify('save_as_failed', '另存为失败，已保留当前草稿')
            return self._finish(FAILED, request_id)
        session.adopt_switched(saved, kind)
        session.persistence.note_saved(saved.fingerprint)
        return self._finish(COMPLETED, request_id)

    def _finish(self, result, request_id, *, exiting=False):
        self._active = None
        session = self._session
        session.touch()
        if exiting:
            session.request_exit()
        else:
            session.persistence.reschedule()
            session.persistence.check_external()
        return self._reply(
            request_id, result,
            ok=result in (COMPLETED, CANCELLED, RELOADED, SAVED, DEFERRED))

    def _request(self, purpose):
        if self._dialogs is not None:
            self._dialogs.request(purpose)

    def _reply(self, request_id, code, *, ok):
        return Reply(
            request_id, STATUS_OK if ok else STATUS_ERROR, code,
            self._session.state_view())

    def _ok(self, request_id, code):
        return self._reply(request_id, code, ok=True)

    def _error(self, request_id, code):
        return self._reply(request_id, code, ok=False)
