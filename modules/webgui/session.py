#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""串行会话状态：文档身份、编辑序号、草稿、保存状态与只读快照。"""

import copy
import secrets
from pathlib import Path

from modules.config import get_default_config
from modules.config_document import patch_document
from modules.config_rules import Change
from modules.config_rules import analyze_config
from modules.utils import get_program_directory
from modules.webgui import fields
from modules.webgui.contracts import ACTION_NAMES
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import Reply
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import STATUS_OK
from modules.webgui.contracts import StateView
from modules.webgui.persistence import CONFLICT
from modules.webgui.persistence import FAILED
from modules.webgui.persistence import SAVED
from modules.webgui.persistence import SAVING
from modules.webgui.persistence import Persistence
from modules.webgui.persistence import is_incomplete
from modules.webgui.preferences import AUTO_SAVE_ENABLED_NOTICE
from modules.webgui.preferences import NOT_PERSISTED_NOTICE
from modules.webgui.preferences import THEMES
from modules.webgui.preferences import Preferences
from modules.webgui.preferences import default_preferences_path
from modules.webgui.preferences import load_preferences
from modules.webgui.preferences import save_preferences
from modules.webgui.test_service import TestService
from modules.webgui.transactions import Transactions


_FILE_ACTIONS = frozenset({'save_as', 'new', 'open'})
_STRUCTURE_ACTIONS = frozenset({'list_add', 'list_delete', 'list_move'})
_TEST_ACTIONS = frozenset({
    'prepare_test',
    'select_test',
    'cancel_test',
    'show_result',
    'hide_result',
    'retry_test',
})
_DISK_BLOCKED_ACTIONS = frozenset({
    'list_add',
    'list_delete',
    'list_move',
    'prepare_test',
    'launch_cli',
    'retry_test',
})


def _lookup(tree, path):
    """按路径逐段取值，缺失时返回 None。

    Args:
        tree: 配置树。
        path: 键路径，可包含列表下标。

    Returns:
        object | None: 找到的值；缺失时为 None。
    """
    node = tree
    for key in path:
        if isinstance(node, dict):
            node = node.get(key)
        elif isinstance(node, list) and isinstance(key, int):
            node = node[key] if -len(node) <= key < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _diagnose(tree, path):
    """用纯业务规则生成脱敏诊断列表。

    Args:
        tree: 当前草稿树。
        path: 文档路径；决定目标解析基准目录。

    Returns:
        tuple[dict, ...]: 诊断字典；规则失败时为空。
    """
    config_dir = Path(path).parent if path is not None else Path.cwd()
    try:
        candidate = analyze_config(
            tree, config_dir=config_dir,
            defaults=get_default_config(for_file_creation=True))
    except Exception:
        return ()
    return tuple(
        {
            'kind': 'issue',
            'path': list(issue.path),
            'code': issue.code,
            'severity': issue.severity,
            'message': issue.message,
        }
        for issue in candidate.issues
    )


class Session:
    """独占可变编辑状态的串行会话，只由调度器消费者线程调用。"""

    def __init__(self, document, *, clock=None, preferences_path=None,
                 saver=None, dialogs=None, program_dir=None, test_worker=None,
                 session_dir=None):
        self._baseline = document
        self._draft = document
        self._key = DocumentKey(secrets.token_hex(16), 1)
        self._revision = 0
        self._edit_seq = 0
        self._state_version = 1
        self._dirty = False
        self._saving = False
        self._save_failed = False
        self._unreadable = False
        self._conflict = None
        self._notices = []
        self._diagnostics = ()
        self._test = None
        self._exit_requested = False
        self._rows = {}
        self._program_dir = (
            Path(program_dir) if program_dir is not None
            else Path(get_program_directory()))
        self._preferences_path = (
            Path(preferences_path) if preferences_path is not None
            else default_preferences_path())
        self._preferences = load_preferences(self._preferences_path)
        self._persistence = Persistence(self, clock=clock, saver=saver)
        self._transactions = Transactions(self, dialogs=dialogs)
        self._test_service = TestService(
            self, worker=test_worker, dialogs=dialogs, session_dir=session_dir)
        self._seed()

    @property
    def persistence(self):
        """返回会话唯一的保存调度器。"""
        return self._persistence

    @property
    def transactions(self):
        """返回会话唯一的文件与退出事务管理器。"""
        return self._transactions

    @property
    def program_dir(self):
        """返回相对配置路径的程序目录基准。"""
        return self._program_dir

    @property
    def test_service(self):
        """返回会话唯一的测试服务。"""
        return self._test_service

    @property
    def test_active(self):
        """返回是否已接受测试并占用活动名额。"""
        return (self._test_service.active
                or bool(self._test and self._test.get('active')))

    @property
    def exit_requested(self):
        """返回全部退出确认完成后是否已请求宿主退出。"""
        return self._exit_requested

    @property
    def preferences(self):
        """返回当前内存中的 GUI 偏好。"""
        return self._preferences

    @property
    def auto_save_enabled(self):
        """返回自动保存开关是否开启。"""
        return self._preferences.auto_save

    @property
    def document_key(self):
        """返回当前文档身份。"""
        return self._key

    @property
    def revision(self):
        """返回当前修订号。"""
        return self._revision

    @property
    def edit_seq(self):
        """返回前端已确认的编辑序号。"""
        return self._edit_seq

    @property
    def path(self):
        """返回当前文档的磁盘路径；新配置为 None。"""
        return self._baseline.path

    @property
    def baseline_fingerprint(self):
        """返回成功读取或保存时的磁盘指纹。"""
        return self._baseline.fingerprint

    @property
    def draft_document(self):
        """返回当前草稿文档。"""
        return self._draft

    @property
    def dirty(self):
        """返回草稿是否包含尚未确认的修改。"""
        return self._dirty

    def has_disk_block(self):
        """返回外部冲突或磁盘不可读是否阻止写盘。

        Returns:
            bool: 需要先解决磁盘状态时为 True。
        """
        return self._conflict is not None or self._unreadable

    def has_stable_item(self, list_path, item_id):
        """判断列表内是否仍存在指定稳定项。

        Args:
            list_path: 列表真实路径。
            item_id: 会话分配的稳定行身份。

        Returns:
            bool: 该身份仍属于当前列表时为 True。
        """
        ids = self._rows.get(fields.list_key(tuple(list_path)), ())
        return item_id in ids

    def stable_item(self, list_path, item_id):
        """按稳定身份取回草稿列表中的整项深复制。

        Args:
            list_path: 列表真实路径。
            item_id: 会话分配的稳定行身份。

        Returns:
            object | None: 该身份的列表项副本；身份不存在、列表结构损坏
            或索引越界时为 None。
        """
        ids = self._rows.get(fields.list_key(tuple(list_path)), ())
        try:
            index = ids.index(item_id)
        except (ValueError, TypeError):
            return None
        values = _lookup(self._draft.tree, tuple(list_path))
        if not isinstance(values, list) or not 0 <= index < len(values):
            return None
        return copy.deepcopy(values[index])

    def _seed(self):
        self._rows = {}
        tree = self._draft.tree
        for list_path in fields.LIST_PATHS:
            key = fields.list_key(list_path)
            values = _lookup(tree, list_path)
            entries = values if isinstance(values, list) else []
            ids = []
            for _entry in entries:
                ids.append(self._new_item_id(ids))
            self._rows[key] = tuple(ids)

    @staticmethod
    def _new_item_id(ids):
        while True:
            candidate = secrets.token_hex(4)
            if candidate not in ids:
                return candidate

    def _render(self):
        """从草稿树派生白名单呈现值与列表项值，保持单一来源。

        Returns:
            tuple[dict, dict]: (呈现值, 列表项呈现值)。
        """
        tree = self._draft.tree
        raw = {}
        items = {}
        for path in fields.SCALAR_FIELDS:
            raw[fields.scalar_key(path)] = fields.present(_lookup(tree, path))
        for list_path in fields.LIST_PATHS:
            key = fields.list_key(list_path)
            ids = self._rows.get(key, ())
            rendered = {}
            for index, item_id in enumerate(ids):
                entry = _lookup(tree, list_path + (index,))
                mapping = entry if isinstance(entry, dict) else {}
                specs = fields.item_fields(list_path, mapping.get('provider'))
                values = {name: fields.present(mapping.get(name))
                          for name in specs}
                rendered[item_id] = values
                for name, value in values.items():
                    raw[fields.item_key(list_path, item_id, name)] = value
            items[key] = rendered
        return raw, items

    def _save_status(self):
        """按冲突、不可读、保存中与草稿版本派生状态栏文字。"""
        if self._unreadable:
            return 'unreadable'
        if self._conflict is not None:
            return 'conflict'
        if self._saving:
            return 'saving'
        if self._save_failed:
            return 'failed'
        if (self._baseline.path is None or self._dirty
                or is_incomplete(self._draft.tree)):
            return 'dirty'
        return 'saved'

    def state_view(self):
        """生成当前状态的独立副本。

        Returns:
            StateView: 与内部可变状态完全隔离的快照。
        """
        raw, items = self._render()
        return StateView(
            document=self._key,
            revision=self._revision,
            acknowledged_seq=self._edit_seq,
            state_version=self._state_version,
            raw=raw,
            rows=dict(self._rows),
            items=items,
            sensitive=fields.SENSITIVE_KEYS,
            dirty=self._dirty,
            save_status=self._save_status(),
            conflict=copy.deepcopy(self._conflict),
            diagnostics=(copy.deepcopy(self._diagnostics)
                         + copy.deepcopy(tuple(self._notices))),
            transaction=self._transactions.to_state(),
            test=copy.deepcopy(self._test),
            path=None if self.path is None else str(self.path),
        )

    def touch(self):
        """推进状态版本，使轮询能读到事务或退出状态变化。"""
        self._state_version += 1

    def publish_test(self, state):
        """安装测试服务发布的只读状态并推进状态版本。

        Args:
            state: 测试状态字典；空闲且无结果时为 None。
        """
        self._test = state
        self._state_version += 1

    def notify(self, code, message, severity='warning'):
        """追加一条去重后的结构化提示。

        Args:
            code: 稳定提示码。
            message: 安全文案。
            severity: 级别。
        """
        self._add_notice(code, message, severity)
        self._state_version += 1

    def forget(self, codes):
        """移除指定提示码，使新的尝试能重新产生提示。

        Args:
            codes: 需要移除的提示码集合。
        """
        self._drop_notices(set(codes))
        self._state_version += 1

    def request_exit(self):
        """记录全部确认已完成，宿主可在回收完成后释放资源。"""
        self._exit_requested = True
        self._state_version += 1

    def _add_notice(self, code, message, severity='warning'):
        """追加一条结构化提示，同一尝试内相同 code 只出现一次。

        Args:
            code: 稳定提示码。
            message: 安全文案。
            severity: 级别。
        """
        if any(notice['code'] == code for notice in self._notices):
            return
        self._notices.append({
            'kind': 'notice',
            'path': [],
            'code': code,
            'severity': severity,
            'message': message,
        })

    def _drop_notices(self, codes):
        """移除指定提示码，使后续同类提示可再次出现。

        Args:
            codes: 需要移除的提示码集合。
        """
        self._notices = [
            notice for notice in self._notices
            if notice['code'] not in codes]

    def tick(self):
        """处理到期的延迟保存与外部磁盘检查。

        Returns:
            bool: 发生了保存尝试、磁盘检查或提示清除时为 True。
        """
        result = self._persistence.tick()
        if any(notice['code'] == 'timer_failed'
               for notice in self._notices):
            self._drop_notices({'timer_failed'})
            self._state_version += 1
            return True
        return result

    def mark_timer_failure(self):
        """记录计时驱动异常，避免自动保存与检查静默失效。"""
        self._add_notice(
            'timer_failed', '保存计时器异常，自动保存与磁盘检查可能暂停')
        self._state_version += 1

    def advance_clock(self, milliseconds):
        """推进注入时钟并处理到期动作。

        Args:
            milliseconds: 推进的毫秒数。
        """
        self._persistence.advance(milliseconds)

    def mark_saving(self):
        """标记保存事务开始写入；新尝试清除上一次失败提示。"""
        self._saving = True
        self._save_failed = False
        self._drop_notices({'save_failed'})
        self._state_version += 1

    def finish_saving(self):
        """标记保存事务结束；保持已记录的失败状态。"""
        self._saving = False

    def mark_save_failed(self):
        """记录保存失败，草稿保持不变。"""
        self._saving = False
        self._save_failed = True
        self._add_notice('save_failed', '保存失败，已保留当前草稿')
        self._state_version += 1

    def mark_conflict(self, code='external_change',
                      message='配置文件已在外部更改，已保留当前草稿'):
        """记录外部变更冲突，禁止以草稿覆盖磁盘。

        Args:
            code: 稳定的冲突码。
            message: 安全提示文案。
        """
        self._conflict = {'code': code, 'message': message}
        self._save_failed = False
        self._add_notice(code, message)
        self._state_version += 1
        self._transactions.on_conflict()

    def mark_unreadable(self):
        """记录磁盘不可读或不可解析，保留最后有效内容。"""
        self._unreadable = True
        self._save_failed = False
        self._add_notice('unreadable', '磁盘配置无法读取，已保留最后有效内容')
        self._state_version += 1
        self._transactions.on_conflict()

    def clear_disk_issues(self):
        """磁盘状态恢复为成功基线时清除冲突与失败标记。"""
        if (self._conflict is None and not self._unreadable
                and not self._save_failed):
            return
        self._conflict = None
        self._unreadable = False
        self._save_failed = False
        self._drop_notices({'external_change', 'unreadable', 'save_failed'})
        self._state_version += 1
        self._transactions.dismiss_conflict()

    def apply_save_result(self, event):
        """在消费者采用保存线程的结果，按文档身份与修订号双条件校验。

        Args:
            event: 保存完成事件。
        """
        self._persistence.finish_save()
        snapshot = event.snapshot
        if snapshot.document != self._key:
            return
        if event.outcome == SAVED and event.saved is not None:
            if self.adopt_saved(
                    event.saved, snapshot.document, snapshot.revision):
                self._persistence.note_saved(event.saved.fingerprint)
        elif event.outcome == CONFLICT:
            self._persistence.check_external()
            if not self.has_disk_block():
                self.mark_conflict()
        elif event.outcome == FAILED:
            self.mark_save_failed()
        self._test_service.on_save_completed(event)

    def adopt_saved(self, saved, snapshot_document, snapshot_revision):
        """采用成功保存的新基线，只确认快照内且身份一致的修改。

        Args:
            saved: 保存成功后返回的文档。
            snapshot_document: 固定快照时的文档身份。
            snapshot_revision: 固定快照时的修订号。

        Returns:
            bool: 身份一致并采用基线时为 True。
        """
        if snapshot_document != self._key:
            return False
        self._baseline = saved
        self._saving = False
        self._unreadable = False
        self._conflict = None
        self._save_failed = False
        self._drop_notices({'save_failed', 'external_change', 'unreadable'})
        self._dirty = self._revision != snapshot_revision
        self._diagnostics = _diagnose(self._draft.tree, saved.path)
        self._state_version += 1
        return True

    def adopt_external(self, document):
        """采用磁盘版本并更换代次，重置修订与编辑序号。

        Args:
            document: 从磁盘重新读取的文档。
        """
        self._baseline = document
        self._draft = document
        self._key = DocumentKey(
            self._key.document_id, self._key.generation + 1)
        self._revision = 0
        self._edit_seq = 0
        self._dirty = False
        self._saving = False
        self._save_failed = False
        self._unreadable = False
        self._conflict = None
        self._test = None
        self._transactions.dismiss_conflict()
        self._drop_notices({'save_failed', 'external_change', 'unreadable'})
        self._diagnostics = _diagnose(document.tree, document.path)
        self._seed()
        self._state_version += 1
        self._test_service.on_document_changed()

    def adopt_switched(self, document, kind):
        """事务成功切换文档身份，重置修订、编辑序号与旧测试资源。

        Args:
            document: 成功读取或写入的文档。
            kind: 事务类型；另存为保留文档 ID 并只增长代次。
        """
        if kind == 'save_as':
            self._key = DocumentKey(
                self._key.document_id, self._key.generation + 1)
        else:
            self._key = DocumentKey(secrets.token_hex(16), 1)
        self._baseline = document
        self._draft = document
        self._revision = 0
        self._edit_seq = 0
        self._dirty = False
        self._saving = False
        self._save_failed = False
        self._unreadable = False
        self._conflict = None
        if kind != 'save_as':
            self._test = None
        self._transactions.dismiss_conflict()
        self._drop_notices({
            'save_failed',
            'external_change',
            'unreadable',
            'save_as_failed',
            'save_as_conflict',
            'new_failed',
            'new_conflict',
            'open_failed',
            'reload_failed',
        })
        self._diagnostics = _diagnose(document.tree, document.path)
        if kind != 'save_as':
            self._seed()
        self._state_version += 1
        self._test_service.on_document_changed()

    def apply_edit(self, command):
        """应用一条单字段编辑，任何拒绝都不改变状态。

        Args:
            command: 编辑命令。

        Returns:
            Reply: 编辑结果与当时的状态快照。
        """
        stale = self._guard_document(command)
        if stale is not None:
            return stale
        if self._transactions.locked:
            return self._error(command.request_id, 'locked')
        if command.edit_seq <= self._edit_seq:
            return self._error(command.request_id, 'stale_edit')
        if command.edit_seq != self._edit_seq + 1:
            return self._error(command.request_id, 'out_of_order')

        list_path = None
        index = None
        entry = None
        provider = None
        if command.field.item_id is not None:
            list_path = fields.list_path_for(command.field.path)
            if list_path is not None:
                ids = self._rows.get(fields.list_key(list_path), ())
                if command.field.item_id not in ids:
                    return self._error(command.request_id, 'unknown_item')
                index = ids.index(command.field.item_id)
                entry = _lookup(self._draft.tree, list_path + (index,))
                if not isinstance(entry, dict):
                    return self._error(command.request_id, 'unknown_item')
                provider = entry.get('provider')

        resolved = fields.resolve(
            command.field.path, command.field.item_id, provider)
        if resolved is None:
            return self._error(command.request_id, 'unknown_field')
        if resolved.kind == 'boolean':
            representable = type(command.raw) is bool
        else:
            representable = type(command.raw) is str
        if not representable:
            return self._error(command.request_id, 'unrepresentable')

        if resolved.list_path is None:
            tree_path = resolved.path
            before = _lookup(self._draft.tree, tree_path)
        else:
            tree_path = list_path + (index, resolved.item_field)
            before = entry.get(resolved.item_field)

        try:
            draft = patch_document(
                self._draft,
                (Change(tree_path, before, command.raw, 'set'),))
        except Exception:
            return self._error(command.request_id, 'unrepresentable')

        self._draft = draft
        self._edit_seq = command.edit_seq
        self._revision += 1
        self._dirty = True
        self._diagnostics = ()
        self._transactions.invalidate_for_edit()
        self._state_version += 1
        self._persistence.draft_changed()
        return self._ok(command.request_id, 'applied')

    def apply_action(self, command):
        """校验并接受动作命令；保存与偏好在此落地。

        Args:
            command: 动作命令。

        Returns:
            Reply: 接受或拒绝结果。
        """
        stale = self._guard_document(command)
        if stale is not None:
            return stale
        if command.acknowledged_seq != self._edit_seq:
            return self._error(command.request_id, 'unacknowledged_edit')
        if command.name not in ACTION_NAMES:
            return self._error(command.request_id, 'unknown_action')
        if (self._transactions.locked
                and command.name != 'cancel_transaction'):
            return self._error(command.request_id, 'locked')
        if self.has_disk_block() and command.name in _DISK_BLOCKED_ACTIONS:
            return self._error(command.request_id, 'conflict')
        if (self._transactions.active is not None
                and command.name in _STRUCTURE_ACTIONS):
            return self._error(command.request_id, 'busy')
        if (self._transactions.active is not None
                and not self._transactions.conflict_prompt
                and command.name == 'save'):
            return self._error(command.request_id, 'busy')
        if (self._test_service.preparing
                and (command.name in _FILE_ACTIONS
                     or command.name in ('save', 'close'))):
            return self._error(command.request_id, 'test_busy')
        if command.name in _TEST_ACTIONS:
            if (self._transactions.active is not None
                    and command.name != 'cancel_test'):
                return self._error(command.request_id, 'busy')
            return self._test_service.handle(command)
        if (self.test_active
                and (command.name in _FILE_ACTIONS
                     or (command.name == 'save' and self.path is None))):
            return self._error(command.request_id, 'test_active')
        if command.name == 'save':
            if self.path is None:
                return self._transactions.begin(command)
            if self.has_disk_block():
                return self._error(command.request_id, 'conflict')
            return self._save_reply(command.request_id)
        if command.name in ('save_as', 'new', 'open', 'close'):
            return self._transactions.begin(command)
        if command.name == 'cancel_transaction':
            return self._transactions.cancel(command)
        if command.name == 'set_preferences':
            return self._set_preferences(command)
        return self._ok(command.request_id, 'accepted')

    def apply_confirm(self, command):
        """校验事务确认命令；没有事务时按修订号区分过期与缺失。

        Args:
            command: 确认命令。

        Returns:
            Reply: 事务推进结果或拒绝。
        """
        stale = self._guard_document(command)
        if stale is not None:
            return stale
        active = self._transactions.active
        if active is None:
            if self._test_service.preparing:
                return self._test_service.confirm(command)
            if command.revision != self._revision:
                return self._error(command.request_id, 'stale_revision')
            return self._error(command.request_id, 'no_transaction')
        if active.kind != 'conflict' and command.revision != self._revision:
            return self._error(command.request_id, 'stale_revision')
        return self._transactions.answer(command)

    def dialog_completed(self, event):
        """在消费者内采用宿主选择器结果。

        Args:
            event: 宿主投递的对话框完成事件。

        Returns:
            Reply: 事务推进或拒绝结果。
        """
        if (self._transactions.active is None
                and self._test_service.preparing):
            return self._test_service.dialog_completed(event)
        return self._transactions.dialog_completed(event)

    def apply_test_reaped(self, result):
        """在消费者内提交测试终态并返回最新状态。

        Args:
            result: worker 回收完成后的终态结果。

        Returns:
            StateView: 释放名额后的状态快照。
        """
        self._test_service.on_reaped(result)
        return self.state_view()

    def _save_reply(self, request_id):
        outcome = self._persistence.save_current()
        status = (STATUS_OK if outcome in (SAVED, SAVING)
                  else STATUS_ERROR)
        return Reply(request_id, status, outcome, self.state_view())

    def _set_preferences(self, command):
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'auto_save', 'theme'}:
            return self._error(request_id, 'invalid_preferences')
        theme = payload.get('theme', self._preferences.theme)
        auto_save = payload.get('auto_save', self._preferences.auto_save)
        if type(auto_save) is not bool:
            return self._error(request_id, 'invalid_preferences')
        if not isinstance(theme, str) or theme not in THEMES:
            return self._error(request_id, 'invalid_preferences')
        enabling = auto_save and not self._preferences.auto_save
        self._preferences = Preferences(theme=theme, auto_save=auto_save)
        self._drop_notices({'auto_save_enabled', 'not_persisted'})
        if not auto_save:
            self._persistence.cancel_pending()
        elif enabling:
            self._persistence.reschedule()
            self._add_notice(
                'auto_save_enabled', AUTO_SAVE_ENABLED_NOTICE, 'info')
        self._state_version += 1
        try:
            save_preferences(self._preferences_path, self._preferences)
        except OSError:
            self._add_notice('not_persisted', NOT_PERSISTED_NOTICE)
            return self._ok(request_id, 'not_persisted')
        return self._ok(request_id, 'accepted')

    def _guard_document(self, command):
        if command.document != self._key:
            return self._error(command.request_id, 'stale_document')
        return None

    def _ok(self, request_id, code):
        return Reply(request_id, STATUS_OK, code, self.state_view())

    def _error(self, request_id, code):
        return Reply(request_id, STATUS_ERROR, code, self.state_view())
