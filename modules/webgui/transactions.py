#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""文件、确认、冲突与退出事务：可恢复的单一交互事务。"""

import secrets
from dataclasses import dataclass
from pathlib import Path

from modules.config_document import ConfigConflictError
from modules.config_document import ConfigReadError
from modules.config_document import ConfigSaveError
from modules.config_document import new_document
from modules.config_document import normalize_config_path
from modules.config_document import read_document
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
    """宿主完成原生选择器后投递的内部事件。

    failed 为 True 表示对话框因窗口不可用或调度失败未能打开，
    与用户取消（selection 为 None 且 failed 为 False）相区分。
    """

    transaction_id: str
    document: object
    revision: int
    selection: str | None
    failed: bool = False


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
    resume: str | None = None


def _new_id():
    """生成不可预测的事务标识。

    Returns:
        str: 十六进制事务标识。
    """
    return secrets.token_hex(8)


def classify_save_target(target, current_path, baseline_fingerprint):
    """判断保存目标应直接安装还是先取得覆盖确认。

    Args:
        target: 规范化后的绝对目标路径。
        current_path: 当前文档路径；无路径时为 None。
        baseline_fingerprint: 当前文档基线指纹。

    Returns:
        tuple[str, str | None]: ('install', 期望指纹) 或
        ('overwrite', 当前目标指纹)。
    """
    current = fingerprint(target)
    if target == current_path and current == baseline_fingerprint:
        return 'install', current
    if current is None:
        return 'install', None
    return 'overwrite', current


class Transactions:
    """独占会话的文件、确认、冲突与退出事务管理器。"""

    def __init__(self, session, *, dialogs=None):
        self._session = session
        self._dialogs = dialogs
        self._active = None
        self._conflict_backup = None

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

    def to_state(self):
        """把当前事务转为桥接 JSON 结构。

        Returns:
            dict | None: 含阶段、选项与规范化路径的字典。
        """
        active = self._active
        if active is None:
            return None
        transaction = Transaction(
            active.id, active.kind, active.document, active.revision,
            active.phase, active.choice, active.expected_fingerprint)
        return {
            'id': transaction.id,
            'kind': transaction.kind,
            'document': document_key_to_dict(transaction.document),
            'revision': transaction.revision,
            'phase': transaction.phase,
            'choice': transaction.choice,
            'expected_fingerprint': transaction.expected_fingerprint,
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
        active = self._active
        if active is not None and not (
                self.conflict_prompt and command.name == 'close'):
            return self._error(request_id, 'busy')
        if self._session.persistence.is_saving():
            return self._error(request_id, 'busy')
        if self.conflict_prompt and command.name == 'close':
            self._conflict_backup = active
        if command.name in ('save', 'save_as'):
            return self._begin_save_as(request_id)
        if command.name == 'open':
            return self._begin_open(request_id)
        if command.name == 'new':
            return self._begin_new(request_id)
        if command.name == 'close':
            return self._begin_close(request_id)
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
        if (active.kind == 'conflict' and session.test_active
                and command.choice != 'defer'):
            return self._error(command.request_id, 'test_active')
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
        if event.failed:
            session.notify('path_unavailable', '无法打开路径选择器')
            return self._abort_flow(FAILED, request_id)
        if event.selection is None:
            return self._abort_flow(CANCELLED, request_id)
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

    def on_conflict(self):
        """登记或刷新冲突处理菜单；不替换正在处理的文档。"""
        session = self._session
        active = self._active
        if active is not None:
            if active.kind == 'conflict':
                active.expected_fingerprint = self._current_fingerprint()
            return
        if not session.has_disk_block():
            return
        session.persistence.cancel_pending()
        self._active = _Active(
            _new_id(), 'conflict', session.document_key, session.revision,
            AWAITING_CHOICE, None, self._current_fingerprint(),
            options=('reload', 'save_as', 'defer'))
        session.touch()

    def dismiss_conflict(self):
        """磁盘状态恢复后关闭冲突处理菜单。"""
        if not self.conflict_prompt:
            return
        self._active = None
        self._session.touch()

    def cancel(self, command):
        """取消当前事务，恢复可编辑状态。

        Args:
            command: 取消事务动作命令。

        Returns:
            Reply: 取消结果；冲突菜单与无事务时拒绝。
        """
        active = self._active
        if active is None:
            return self._error(command.request_id, 'no_transaction')
        if active.kind == 'conflict':
            return self._error(command.request_id, 'unexpected_choice')
        if active.resume is not None:
            return self._abort_flow(CANCELLED, command.request_id)
        return self._cancel_current(command.request_id)

    def _cancel_current(self, request_id):
        """取消当前事务；仅当冲突备份仍属于当前文档且冲突未解决时还原。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 取消结果与还原后的冲突菜单。
        """
        backup = self._conflict_backup
        self._conflict_backup = None
        if backup is None:
            return self._finish(CANCELLED, request_id)
        session = self._session
        if backup.document != session.document_key or not session.has_disk_block():
            return self._finish(CANCELLED, request_id)
        self._active = backup
        session.touch()
        return self._ok(request_id, CANCELLED)

    def invalidate_for_edit(self):
        """普通输入使尚未进入保护期的原动作失效。

        冲突处理菜单不因编辑关闭，编辑后仍可重载、另存为或暂不处理。
        被编辑作废的事务不得再还原其冲突备份。
        """
        active = self._active
        if active is not None and not active.locked and active.kind != 'conflict':
            self._active = None
            self._conflict_backup = None

    def _begin_save_as(self, request_id):
        session = self._session
        if session.persistence.is_saving():
            return self._error(request_id, 'busy')
        if is_incomplete(session.draft_document.tree):
            return self._error(request_id, 'incomplete')
        session.forget(_FILE_NOTICES)
        session.persistence.cancel_pending()
        self._active = _Active(
            _new_id(), 'save_as', session.document_key, session.revision,
            AWAITING_PATH, None, None, options=('cancel',), locked=True)
        session.touch()
        self._request('save_as')
        return self._ok(request_id, PATH_REQUIRED)

    def _begin_open(self, request_id):
        session = self._session
        session.forget(_FILE_NOTICES)
        session.persistence.cancel_pending()
        if session.dirty:
            self._active = _Active(
                _new_id(), 'open', session.document_key, session.revision,
                AWAITING_CHOICE, None, None,
                options=('save', 'discard', 'cancel'))
            session.touch()
            return self._ok(request_id, CONFIRMATION_REQUIRED)
        return self._start_path(request_id, 'open')

    def _begin_new(self, request_id):
        session = self._session
        session.forget(_FILE_NOTICES)
        session.persistence.cancel_pending()
        if session.dirty:
            self._active = _Active(
                _new_id(), 'new', session.document_key, session.revision,
                AWAITING_CHOICE, None, None,
                options=('save', 'discard', 'cancel'))
            session.touch()
            return self._ok(request_id, CONFIRMATION_REQUIRED)
        return self._start_path(request_id, 'new')

    def _begin_close(self, request_id):
        session = self._session
        session.forget(_FILE_NOTICES)
        session.persistence.cancel_pending()
        if session.dirty:
            self._active = _Active(
                _new_id(), 'close', session.document_key, session.revision,
                AWAITING_CHOICE, None, None,
                options=('save', 'discard', 'cancel'))
            session.touch()
            return self._ok(request_id, CONFIRMATION_REQUIRED)
        self._active = None
        return self._after_close(request_id)

    def _after_close(self, request_id):
        """脏草稿确认后转入活动测试确认，无活动测试时完成退出。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 活动测试确认请求或退出完成结果。
        """
        session = self._session
        if not session.test_active:
            return self._finish(COMPLETED, request_id, exiting=True)
        active = self._active
        if active is None:
            active = _Active(
                _new_id(), 'close', session.document_key, session.revision,
                AWAITING_TEST, None, None, options=('end_test', 'cancel'))
            self._active = active
        else:
            active.kind = 'close'
            active.resume = None
            active.phase = AWAITING_TEST
            active.choice = None
            active.options = ('end_test', 'cancel')
            active.locked = False
            active.path = None
            active.expected_fingerprint = None
            active.document = session.document_key
            active.revision = session.revision
        session.touch()
        return self._ok(request_id, TEST_REQUIRED)

    def _start_path(self, request_id, kind):
        """进入原生选择器阶段并锁定编辑、保存与文档切换。

        Args:
            request_id: 请求标识。
            kind: 事务类型。

        Returns:
            Reply: 选择器已打开的结果。
        """
        session = self._session
        active = self._active
        if active is None:
            active = _Active(
                _new_id(), kind, session.document_key, session.revision,
                AWAITING_PATH, None, None, options=('cancel',), locked=True)
            self._active = active
        else:
            active.kind = kind
            active.phase = AWAITING_PATH
            active.choice = None
            active.options = ('cancel',)
            active.locked = True
        session.touch()
        self._request(kind)
        return self._ok(request_id, PATH_REQUIRED)

    def _advance(self, request_id):
        active = self._active
        if active.phase == AWAITING_PATH:
            return self._abort_flow(CANCELLED, request_id)
        if active.phase == AWAITING_OVERWRITE:
            return self._advance_overwrite(request_id)
        if active.phase == AWAITING_TEST:
            return self._advance_test(request_id)
        if active.phase == AWAITING_CHOICE:
            if active.path is not None:
                return self._advance_path_choice(request_id)
            return self._advance_primary(request_id)
        return self._error(request_id, 'unexpected_choice')

    def _advance_primary(self, request_id):
        active = self._active
        if active.kind == 'conflict':
            return self._resolve_conflict(request_id)
        if active.kind == 'close':
            return self._advance_close(request_id)
        if active.choice == 'cancel':
            return self._finish(CANCELLED, request_id)
        if active.choice == 'discard':
            return self._start_path(request_id, active.kind)
        if active.choice == 'save':
            return self._save_before(request_id)
        return self._error(request_id, 'unexpected_choice')

    def _advance_close(self, request_id):
        active = self._active
        if active.choice == 'cancel':
            return self._cancel_current(request_id)
        if active.choice == 'discard':
            return self._after_close(request_id)
        if active.choice == 'save':
            error = self._save_current(request_id)
            if error is not None:
                return error
            return self._after_close(request_id)
        return self._error(request_id, 'unexpected_choice')

    def _advance_test(self, request_id):
        choice = self._active.choice
        if choice == 'cancel':
            return self._cancel_current(request_id)
        if choice == 'end_test':
            return self._finish(COMPLETED, request_id, exiting=True)
        return self._error(request_id, 'unexpected_choice')

    def _save_before(self, request_id):
        """保存成功后继续打开或新建的路径选择。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 保存后的路径选择请求或失败结果；失败时保留原草稿。
        """
        reply = self._save_current(request_id)
        if reply is not None:
            return reply
        session = self._session
        active = self._active
        active.document = session.document_key
        active.revision = session.revision
        return self._start_path(request_id, active.kind)

    def _save_current(self, request_id):
        """同步保存当前草稿，成功时返回 None。

        无路径草稿转入另存为路径流程，完成后继续原动作。

        Args:
            request_id: 请求标识。

        Returns:
            Reply | None: 保存失败、转入路径流程或不允许时的回复。
        """
        session = self._session
        if is_incomplete(session.draft_document.tree):
            return self._error(request_id, 'incomplete')
        if session.persistence.is_saving():
            return self._error(request_id, 'busy')
        path = session.path
        if path is None or session.has_disk_block():
            return self._begin_resumed_save_as(request_id)
        key = session.document_key
        revision = session.revision
        try:
            saved = session.persistence.saver(
                session.draft_document, path,
                expected_fingerprint=session.baseline_fingerprint)
        except ConfigConflictError:
            return self._error(request_id, 'conflict')
        except (ConfigSaveError, OSError):
            session.mark_save_failed()
            return self._error(request_id, 'failed')
        session.adopt_saved(saved, key, revision)
        session.persistence.note_saved(saved.fingerprint)
        return None

    def _begin_resumed_save_as(self, request_id):
        """把无路径草稿转入另存为流程，成功后继续原动作。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 已打开路径选择器的结果。
        """
        session = self._session
        active = self._active
        active.resume = active.kind
        active.kind = 'save_as'
        active.phase = AWAITING_PATH
        active.choice = None
        active.options = ('cancel',)
        active.locked = True
        active.path = None
        active.expected_fingerprint = None
        session.touch()
        self._request('save_as')
        return self._ok(request_id, PATH_REQUIRED)

    def _advance_path_choice(self, request_id):
        active = self._active
        if active.choice == 'cancel':
            return self._abort_flow(CANCELLED, request_id)
        if active.choice == 'confirm' and active.path is not None:
            return self._prepare_target(request_id, active.path)
        return self._error(request_id, 'unexpected_choice')

    def _advance_overwrite(self, request_id):
        active = self._active
        if active.choice == 'cancel':
            return self._abort_flow(CANCELLED, request_id)
        if active.choice != 'overwrite':
            return self._error(request_id, 'unexpected_choice')
        return self._install(
            request_id, active.path, active.expected_fingerprint)

    def _resolve_conflict(self, request_id):
        choice = self._active.choice
        if choice == 'defer':
            self._active.choice = None
            self._session.touch()
            return self._ok(request_id, DEFERRED)
        if choice == 'save_as':
            return self._begin_save_as(request_id)
        if choice == 'reload':
            return self._reload(request_id)
        return self._error(request_id, 'unexpected_choice')

    def _reload(self, request_id):
        """把磁盘版本作为独立读取结果采用，不写盘也不继续原动作。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: reloaded、读取失败或拒绝。
        """
        session = self._session
        if session.persistence.is_saving():
            return self._error(request_id, 'busy')
        path = session.path
        self._active = None
        session.touch()
        if path is None:
            return self._error(request_id, 'no_document')
        try:
            document = read_document(path)
        except ConfigReadError:
            session.notify('reload_failed', '磁盘版本无法读取，已保留当前草稿')
            self.on_conflict()
            return self._error(request_id, 'failed')
        session.adopt_external(document)
        session.persistence.note_saved(document.fingerprint)
        self._conflict_backup = None
        return self._ok(request_id, RELOADED)

    def _prepare_target(self, request_id, target):
        """确定最终目标指纹，必要时先取得覆盖确认。

        Args:
            request_id: 请求标识。
            target: 规范化后的绝对目标路径。

        Returns:
            Reply: 覆盖确认请求、读取或写入结果、拒绝。
        """
        session = self._session
        active = self._active
        if active.kind == 'open':
            return self._read_target(request_id, target)
        if session.has_disk_block() and target == session.path:
            self._request('save_as')
            return self._error(request_id, 'same_path')
        decision, value = classify_save_target(
            target, None if active.kind == 'new' else session.path,
            session.baseline_fingerprint)
        if decision == 'install':
            return self._install(request_id, target, value)
        active.path = target
        active.expected_fingerprint = value
        active.phase = AWAITING_OVERWRITE
        active.choice = None
        active.options = ('overwrite', 'cancel')
        session.touch()
        return self._ok(request_id, OVERWRITE_REQUIRED)

    def _read_target(self, request_id, target):
        session = self._session
        try:
            document = read_document(target)
        except ConfigReadError:
            session.notify('open_failed', '无法读取所选配置，已保留当前草稿')
            return self._finish(FAILED, request_id)
        session.adopt_switched(document, 'open')
        session.persistence.note_saved(document.fingerprint)
        return self._finish(COMPLETED, request_id)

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
            saved = session.persistence.saver(
                document, target, expected_fingerprint=expected)
        except ConfigConflictError:
            code = 'new_conflict' if kind == 'new' else 'save_as_conflict'
            session.notify(code, '目标文件已变化，已保留当前草稿')
            return self._abort_flow(BLOCKED, request_id)
        except (ConfigSaveError, OSError):
            code = 'new_failed' if kind == 'new' else 'save_as_failed'
            session.notify(code, '写入目标文件失败，已保留当前草稿')
            return self._abort_flow(FAILED, request_id)
        resume = active.resume
        session.adopt_switched(saved, kind)
        session.persistence.note_saved(saved.fingerprint)
        self._conflict_backup = None
        if resume is not None:
            active.resume = None
            active.kind = resume
            active.document = session.document_key
            active.revision = session.revision
            active.path = None
            active.expected_fingerprint = None
            if resume == 'close':
                return self._after_close(request_id)
            return self._start_path(request_id, resume)
        return self._finish(COMPLETED, request_id)

    def _abort_flow(self, result, request_id):
        """取消或失败时结束路径流程；源自保存选项时恢复原选择提示。

        Args:
            result: 结果码。
            request_id: 请求标识。

        Returns:
            Reply: 终态结果或恢复后的原动作提示。
        """
        active = self._active
        if active is None or active.resume is None:
            return self._finish(result, request_id)
        self._restore_parent()
        code = CONFIRMATION_REQUIRED if result == CANCELLED else result
        return self._reply(request_id, code, ok=(result == CANCELLED))

    def _restore_parent(self):
        """把另存为路径流程还原为原动作的保存、放弃、取消提示。"""
        active = self._active
        session = self._session
        parent = active.resume
        active.resume = None
        active.kind = parent
        active.phase = AWAITING_CHOICE
        active.choice = None
        active.options = ('save', 'discard', 'cancel')
        active.locked = False
        active.path = None
        active.expected_fingerprint = None
        active.document = session.document_key
        active.revision = session.revision
        session.touch()

    def _finish(self, result, request_id, *, exiting=False):
        self._active = None
        self._conflict_backup = None
        session = self._session
        session.touch()
        if exiting:
            session.persistence.wait_for_save()
            if session.prepare_exit_with_update():
                session.request_exit()
            else:
                session.persistence.reschedule()
                session.persistence.check_external()
                if session.has_disk_block():
                    self.on_conflict()
        else:
            session.persistence.reschedule()
            session.persistence.check_external()
            if session.has_disk_block():
                self.on_conflict()
        return self._reply(
            request_id, result,
            ok=result in (COMPLETED, CANCELLED, RELOADED, DEFERRED))

    def _current_fingerprint(self):
        path = self._session.path
        if path is None:
            return None
        return fingerprint(path)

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
