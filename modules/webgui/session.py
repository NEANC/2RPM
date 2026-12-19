#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""串行会话状态：文档身份、编辑序号、草稿、保存状态与只读快照。"""

import copy
import ntpath
import re
import secrets
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from modules.config import get_default_config
from modules.config_document import patch_document
from modules.config_rules import Change
from modules.config_rules import analyze_config
from modules.monitor_target import resolve_monitor_target
from modules.utils import get_program_directory
from modules.webgui import fields
from modules.webgui import page_commands
from modules.webgui import runtime
from modules.webgui import target_order
from modules.webgui.contracts import ACTION_NAMES
from modules.webgui.contracts import ActionCommand
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import Reply
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import STATUS_OK
from modules.webgui.contracts import StateView
from modules.webgui.launch_service import LaunchService
from modules.webgui.persistence import CONFLICT
from modules.webgui.persistence import FAILED
from modules.webgui.persistence import SAVED
from modules.webgui.persistence import SAVING
from modules.webgui.persistence import Persistence
from modules.webgui.persistence import is_incomplete
from modules.webgui.preferences import AUTO_SAVE_ENABLED_NOTICE
from modules.webgui.preferences import NOT_PERSISTED_NOTICE
from modules.webgui.preferences import THEMES
from modules.webgui.preferences import THEME_SYSTEM
from modules.webgui.preferences import system_app_theme
from modules.webgui.preferences import Preferences
from modules.webgui.preferences import default_preferences_path
from modules.webgui.preferences import load_preferences
from modules.webgui.preferences import save_preferences
from modules.webgui.self_updater import install as update_install
from modules.webgui.self_updater.self_updater import PHASE_CANCELLING
from modules.webgui.self_updater.self_updater import PHASE_CHECKING
from modules.webgui.self_updater.self_updater import PHASE_DOWNLOADING
from modules.webgui.self_updater.self_updater import PHASE_INSTALLING
from modules.webgui.self_updater.self_updater import PHASE_READY
from modules.webgui.self_updater.self_updater import PHASE_REVALIDATING
from modules.webgui.self_updater.self_updater import PHASE_VERIFYING
from modules.webgui.self_updater.self_updater import SelfUpdater
from modules.webgui.self_updater.self_updater import UpdateDownloadFinished
from modules.webgui.self_updater.self_updater import UpdateInstallFinished
from modules.webgui.self_updater.self_updater import UpdateRecoveryFinished
from modules.webgui.summary import build_summary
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

_TEST_IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg'})

_UPDATE_ACTIONS = frozenset({
    'check_updates',
    'prepare_update',
    'confirm_update',
    'cancel_update',
})
_UPDATE_METHODS = {
    'check_updates': 'check',
    'prepare_update': 'prepare',
    'confirm_update': 'confirm',
    'cancel_update': 'cancel',
}
_UPDATE_BUSY_PHASES = frozenset({
    PHASE_CHECKING,
    PHASE_REVALIDATING,
    PHASE_DOWNLOADING,
    PHASE_VERIFYING,
    PHASE_INSTALLING,
    PHASE_CANCELLING,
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


def _diagnose(tree, path, program_dir=None, rows=None):
    """用纯业务规则生成脱敏诊断列表并映射页面定位。

    Args:
        tree: 当前草稿树。
        path: 文档路径；决定目标解析基准目录。
        program_dir: 程序目录；未保存文档时作为解析基准。
        rows: 列表键到稳定身份元组的映射。

    Returns:
        tuple[dict, ...]: 诊断字典，规则执行失败时返回脱敏提示。
    """
    if path is not None:
        config_dir = Path(path).parent
    elif program_dir is not None:
        config_dir = Path(program_dir)
    else:
        config_dir = Path.cwd()
    try:
        candidate = analyze_config(
            tree, config_dir=config_dir,
            defaults=get_default_config(for_file_creation=True))
    except Exception:
        return ({
            'kind': 'notice', 'code': 'validation_unavailable',
            'message': '校验未能完成，请重试或检查配置文件格式。',
        },)
    rows = rows if rows is not None else {}
    return tuple(
        {
            'kind': 'issue',
            'path': list(issue.path),
            'code': issue.code,
            'severity': issue.severity,
            'message': issue.message,
            'page': page_commands.page_for_path(issue.path),
            'item_id': page_commands.item_id_for_path(issue.path, rows),
            'hidden': page_commands.field_hidden(issue.path),
        }
        for issue in candidate.issues
    )


class Session:
    """独占可变编辑状态的串行会话，只由调度器消费者线程调用。"""

    def __init__(self, document, *, clock=None, preferences_path=None,
                 saver=None, dialogs=None, program_dir=None, test_worker=None,
                 session_dir=None, directory_opener=None, url_opener=None,
                 window_lister=None, launch_identity=None, cli_resolver=None,
                 cli_launcher=None, identity_reader=None, update_fetch=None,
                 update_find=None, update_download=None, local_versions=None,
                 update_now=None, update_inspect=None, update_recover=None):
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
        self._windows = []
        self._preview = None
        self._test_image = None
        self._path_pick = None
        self._channel_catalog = page_commands.channel_catalog()
        self._directory_opener = directory_opener
        self._url_opener = url_opener
        self._window_lister = window_lister
        self._dialogs = dialogs
        self._program_dir = (
            Path(program_dir) if program_dir is not None
            else Path(get_program_directory()))
        self._preferences_path = (
            Path(preferences_path) if preferences_path is not None
            else default_preferences_path())
        self._preferences = load_preferences(self._preferences_path)
        self._system_theme = system_app_theme()
        self._persistence = Persistence(self, clock=clock, saver=saver)
        self._transactions = Transactions(self, dialogs=dialogs)
        self._test_service = TestService(
            self, worker=test_worker, dialogs=dialogs, session_dir=session_dir)
        self._launch_service = LaunchService(
            self, identity_provider=launch_identity, resolver=cli_resolver,
            process_launcher=cli_launcher,
            resource_reader=identity_reader)
        self._update_flow = SelfUpdater(
            local_versions=local_versions, fetch_releases=update_fetch,
            find_updates=update_find, download=update_download,
            now=update_now)
        self._update_flow.allow_prerelease = self._preferences.allow_prerelease
        self._update_inspect = (
            update_install.inspect_installation
            if update_inspect is None else update_inspect)
        self._update_recover = (
            update_install.request_recovery
            if update_recover is None else update_recover)
        self._install_transaction_id = None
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
    def launch_service(self):
        """返回会话唯一的启动服务。"""
        return self._launch_service

    @property
    def update_flow(self):
        """返回会话唯一的更新流程状态机。"""
        return self._update_flow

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
    def effective_theme(self):
        """网页与原生窗口共用启动时的系统配色或用户明确选择的配色。"""
        theme = self._preferences.theme
        return self._system_theme if theme == THEME_SYSTEM else theme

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

    def check_image_choice(self, command, selection=None):
        """在消费者中校验上传准备身份，复验成功后才登记图片。"""
        test = self._test
        if self._transactions.locked or test is None:
            return False
        if (test['kind'] != 'upload'
                or test['phase'] != 'awaiting_parameters'
                or test['transaction_id'] != command.transaction_id
                or command.document != self._key
                or command.revision != self._revision
                or test['revision'] != command.revision
                or test['document'] != {
                    'document_id': command.document.document_id,
                    'generation': command.document.generation,
                }):
            return False
        return selection is None or self.register_test_image(selection)

    def register_test_image(self, path):
        """登记本会话选择的上传图片，只接受绝对路径与允许的图片后缀。

        Args:
            path: 图片选择器返回的本地路径。

        Returns:
            bool: 已登记时为 True；非法路径不登记并返回 False。
        """
        if type(path) is not str or not path.strip():
            return False
        if not ntpath.isabs(path):
            return False
        if Path(path).suffix.lower() not in _TEST_IMAGE_SUFFIXES:
            return False
        try:
            resolved = Path(path).resolve()
        except (OSError, ValueError):
            return False
        self._test_image = str(resolved)
        return True

    def test_image_registered(self, path):
        """判断路径是否为本会话已登记的上传图片。

        Args:
            path: 待校验的本地图片路径。

        Returns:
            bool: 与本会话登记路径一致时为 True。
        """
        if self._test_image is None or type(path) is not str or not path.strip():
            return False
        try:
            return str(Path(path).resolve()) == self._test_image
        except (OSError, ValueError):
            return False

    def clear_test_image(self):
        """清除本会话登记的上传图片。"""
        self._test_image = None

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

    def _page_data(self):
        """组装七页共享的只读页面数据。

        Returns:
            dict: 摘要、偏好、通道目录、变量、窗口与预览的独立副本。
        """
        return {
            'summary': build_summary(
                self._draft.tree, self.path, self._program_dir),
            'preferences': page_commands.preference_view(
                self.effective_theme, self._preferences.auto_save,
                self._preferences.allow_prerelease),
            'channel_catalog': copy.deepcopy(self._channel_catalog),
            'image_host_providers': list(page_commands.IMAGE_HOST_PROVIDERS),
            'event_variables': page_commands.event_variable_catalog(),
            'screenshot_variables': page_commands.screenshot_variable_catalog(
                self._draft.tree),
            'windows': list(self._windows),
            'preview': copy.deepcopy(self._preview),
        }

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
            page_data=self._page_data(),
            launch=self._launch_service.state(),
            update={
                **self._update_flow.state(),
                'install_enabled': update_install.PRODUCTION_INSTALL_ENABLED,
            },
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
        self._launch_service.on_save_completed(event)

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
        self._diagnostics = _diagnose(
            self._draft.tree, saved.path, self._program_dir, self._rows)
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
        self._windows = []
        self._preview = None
        self._seed()
        self._diagnostics = _diagnose(
            document.tree, document.path, self._program_dir, self._rows)
        self._state_version += 1
        self._test_service.on_document_changed()
        self._launch_service.on_document_changed()

    def adopt_switched(self, document, kind, *, reseed=None):
        """事务成功切换文档身份，重置修订、编辑序号与旧测试资源。

        Args:
            document: 成功读取或写入的文档。
            kind: 事务类型；另存为保留文档 ID 并只增长代次。
            reseed: 是否重建列表行身份；None 时除另存为外都重建。
        """
        if reseed is None:
            reseed = kind != 'save_as'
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
        self._windows = []
        self._preview = None
        if reseed:
            self._seed()
        self._diagnostics = _diagnose(
            document.tree, document.path, self._program_dir, self._rows)
        self._state_version += 1
        self._test_service.on_document_changed()
        self._launch_service.on_document_changed()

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
        self._preview = None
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
        if command.name in _UPDATE_ACTIONS:
            if (self._test_service.preparing or self._launch_service.pending
                    or self._transactions.active is not None):
                return self._error(command.request_id, 'busy')
            if command.name == 'check_updates':
                pending = self._foreign_update_pending(allow_owned=True)
                if pending is not None:
                    return self._error(command.request_id, pending)
            return self._update_action(command)
        if command.name == 'retry_recovery':
            return self._retry_recovery(command)
        if command.name in _TEST_ACTIONS:
            if (command.name in ('prepare_test', 'retry_test')
                    and self._launch_service.pending):
                return self._error(command.request_id, 'busy')
            if (self._transactions.active is not None
                    and command.name != 'cancel_test'):
                return self._error(command.request_id, 'busy')
            return self._test_service.handle(command)
        if (self.test_active
                and (command.name in _FILE_ACTIONS
                     or (command.name == 'save' and self.path is None))):
            return self._error(command.request_id, 'test_active')
        if command.name == 'launch_cli':
            if self._test_service.preparing:
                return self._error(command.request_id, 'test_busy')
            if command.payload:
                return self._error(command.request_id, 'invalid_command')
            pending = self._foreign_update_pending()
            if pending is not None:
                return self._error(command.request_id, pending)
            return self._launch_service.prepare(command.request_id)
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
        if command.name == 'list_add':
            return self._list_add(command)
        if command.name == 'list_delete':
            return self._list_delete(command)
        if command.name == 'list_move':
            return self._list_move(command)
        if command.name == 'monitor_target_kind':
            return self._monitor_target_kind(command)
        if command.name == 'select_path':
            return self._select_path(command)
        if command.name == 'list_windows':
            return self._list_windows(command)
        if command.name == 'validate':
            return self._validate(command)
        if command.name == 'preview':
            return self._preview_action(command)
        if command.name == 'open_log_dir':
            return self._open_log_dir(command)
        if command.name == 'open_external':
            return self._open_external(command)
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
            if self._launch_service.pending:
                return self._launch_service.confirm(command)
            if command.revision != self._revision:
                return self._error(command.request_id, 'stale_revision')
            return self._error(command.request_id, 'no_transaction')
        if active.kind != 'conflict' and command.revision != self._revision:
            return self._error(command.request_id, 'stale_revision')
        return self._transactions.answer(command)

    def dialog_completed(self, event):
        """在消费者内采用宿主选择器结果。

        按事件归属路由：挂起的字段选择只消费自身的事件，文件事务
        与测试准备事件按各自状态处理，避免交叉吞事件或误清挂起。

        Args:
            event: 宿主投递的对话框完成事件。

        Returns:
            Reply: 字段写入、事务推进或拒绝结果。
        """
        pick = self._path_pick
        if pick is not None and event.transaction_id == pick['request_id']:
            return self._complete_path_pick(event)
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

    def apply_update_event(self, event):
        """在消费者内应用更新后台事件并推进状态版本。

        下载完成后按计划选择进入关闭交接：含 GUI 时先走既有脏文档
        保存与关闭确认，用户取消则不启动 Helper；仅 CLI 时直接启动。

        Args:
            event: 检查或下载线程投递的事件。

        Returns:
            StateView: 应用后的状态快照；过期事件不改变状态。
        """
        if self._update_flow.apply_event(event):
            self._state_version += 1
            if (isinstance(event, UpdateDownloadFinished)
                    and self._update_flow.state()['phase'] == PHASE_READY):
                self._begin_update_install()
                self._state_version += 1
        return self.state_view()

    def prepare_exit_with_update(self):
        """GUI 关闭确认后启动安装，仅在 Helper ready 时允许退出。

        Returns:
            bool: 允许宿主退出时为 True；安装失败需要保留窗口时为
            False。生产门禁关闭时不安装但仍允许正常退出。
        """
        if not self._update_flow.downloaded_members():
            return True
        if not update_install.PRODUCTION_INSTALL_ENABLED:
            self._update_flow.fail_install('install_disabled')
            self._state_version += 1
            return True
        return self._start_update_install(exit_gui=True)

    def _begin_update_install(self):
        """下载完成后按组件选择进入关闭事务或直接安装 CLI。"""
        components = self._update_flow.selected_components()
        if not components:
            return
        if not update_install.PRODUCTION_INSTALL_ENABLED:
            self._update_flow.fail_install('install_disabled')
            return
        if 'gui' in components:
            command = ActionCommand(
                request_id='update-' + secrets.token_hex(8),
                document=self._key,
                acknowledged_seq=self._edit_seq,
                name='close',
                payload={})
            self._transactions.begin(command)
            return
        self._start_update_install(exit_gui=False)

    def _start_update_install(self, *, exit_gui):
        """准备计划、启动 Helper，并仅在关闭路径等待 ready。

        Args:
            exit_gui: 是否属于 GUI 关闭交接。

        Returns:
            bool: 允许继续时为 True；失败需保留窗口时为 False。
        """
        if not update_install.PRODUCTION_INSTALL_ENABLED:
            self._update_flow.fail_install('install_disabled')
            self._state_version += 1
            return False
        members = self._update_flow.downloaded_members()
        if not members:
            self._update_flow.fail_install('install_failed')
            self._state_version += 1
            return False
        inputs = tuple(
            (candidate, self._install_target(candidate), Path(downloaded))
            for candidate, downloaded in members)
        try:
            plan = update_install.prepare_install(
                inputs,
                restart_gui=self._update_flow.restart_gui,
                config_path=self._config_path())
        except Exception:
            self._update_flow.fail_install('install_failed')
            self._state_version += 1
            return False
        self._install_transaction_id = plan.plan_id
        state = self._update_flow.state()
        generation = state['generation']
        flow_plan_id = state['plan_id']
        self._update_flow.mark_handed_off()
        self._state_version += 1
        try:
            process = update_install.start_install(plan)
        except Exception:
            update_install.discard_transaction(plan.install_root, plan.plan_id)
            self._update_flow.fail_install('install_failed')
            self._state_version += 1
            return False
        if exit_gui and not update_install.wait_for_ready(
                plan.install_root, plan.plan_id, process=process):
            self._update_flow.fail_install('install_failed')
            self._state_version += 1
            return False
        self._update_flow.mark_installing()
        self._state_version += 1
        if not exit_gui and flow_plan_id is not None:
            self._start_install_waiter(
                generation, flow_plan_id, plan, process)
        return True

    def _start_install_waiter(self, generation, plan_id, plan, process):
        """启动后台线程等待 CLI 安装终态，避免阻塞消费者线程。

        Args:
            generation: 当前更新代次。
            plan_id: 状态机计划标识。
            plan: 安装计划。
            process: 已启动的 Helper 进程。
        """
        thread = threading.Thread(
            target=self._await_install_terminal,
            args=(generation, plan_id, plan, process),
            name='webgui-install-wait', daemon=True)
        thread.start()

    def _await_install_terminal(self, generation, plan_id, plan, process):
        """后台只读等待安装终态并投递回调度器。

        Args:
            generation: 当前更新代次。
            plan_id: 状态机计划标识。
            plan: 安装计划。
            process: 已启动的 Helper 进程。
        """
        terminal = update_install.wait_for_terminal(
            plan.install_root, plan.plan_id, process=process)
        self._update_flow.post_event(
            UpdateInstallFinished(generation, plan_id, terminal))

    def _foreign_update_pending(self, *, allow_owned=False):
        """只读检查外来未决安装事务并映射为稳定拒绝码。

        Returns:
            str | None: active 返回 busy，recoverable 或 blocked 返回
            install_recovery_required；clear 或本会话自身事务返回 None。
        """
        report = self._update_inspect(self._install_root())
        status = report.get('status')
        if status == 'clear':
            return None
        if (allow_owned and report.get('transaction_id') is not None
                and report.get('transaction_id')
                == self._install_transaction_id):
            return None
        if status == 'active':
            return 'busy'
        return 'install_recovery_required'

    def _retry_recovery(self, command):
        """校验负载与可恢复性后启动独立恢复 Helper。

        Args:
            command: 恢复动作命令。

        Returns:
            Reply: 已受理、稳定错误码或无效负载。
        """
        payload = command.payload
        if set(payload) != {'transaction_id'}:
            return self._error(command.request_id, 'invalid_command')
        transaction_id = payload.get('transaction_id')
        if (type(transaction_id) is not str
                or re.fullmatch(r'[0-9a-f]{32}', transaction_id) is None):
            return self._error(command.request_id, 'invalid_command')
        recovery = self._update_flow.state()['recovery']
        if (recovery is not None
                and recovery.get('status') == 'started'):
            return self._error(command.request_id, 'busy')
        root = self._install_root()
        report = self._update_inspect(root)
        status = report.get('status')
        if status == 'active':
            return self._error(command.request_id, 'busy')
        if status == 'clear':
            return self._error(command.request_id, 'no_plan')
        if (status != 'recoverable'
                or report.get('transaction_id') != transaction_id):
            return self._error(
                command.request_id, 'install_recovery_required')
        try:
            process = self._update_recover(root, transaction_id)
        except Exception:
            return self._error(
                command.request_id, 'install_recovery_required')
        generation = self._update_flow.state()['generation']
        self._update_flow.begin_recovery(transaction_id)
        self._state_version += 1
        thread = threading.Thread(
            target=self._await_recovery_terminal,
            args=(generation, root, transaction_id, process),
            name='webgui-recovery-wait', daemon=True)
        thread.start()
        return self._ok(command.request_id, 'recovery_started')

    def _await_recovery_terminal(self, generation, root, transaction_id,
                                 process):
        """后台只读等待恢复终态并投递回调度器。

        Args:
            generation: 受理恢复时的更新代次。
            root: 安装根目录。
            transaction_id: 事务标识。
            process: 已启动的恢复 Helper 进程。
        """
        terminal = update_install.wait_for_terminal(
            root, transaction_id, process=process)
        self._update_flow.post_event(
            UpdateRecoveryFinished(generation, transaction_id, terminal))

    def _install_root(self):
        """返回安装目录：冻结时取当前 EXE 目录，源码取程序目录。

        Returns:
            Path: 安装根目录。
        """
        if runtime.is_frozen():
            return Path(sys.executable).parent
        return self._program_dir

    def _install_target(self, candidate):
        """按组件稳定名解析安装目标。

        Args:
            candidate: 已下载候选。

        Returns:
            Path: 安装目录内的稳定目标路径。
        """
        return (
            self._install_root() /
            update_install.STABLE_NAMES[candidate.component])

    def _config_path(self):
        """返回当前配置文件路径。

        Returns:
            Path | None: 新建草稿尚未保存时为 None。
        """
        return None if self.path is None else Path(self.path)

    def _update_action(self, command):
        """把更新动作路由到状态机并构造回复。

        Args:
            command: 动作命令。

        Returns:
            Reply: 接受或稳定错误码回复。
        """
        method = getattr(self._update_flow, _UPDATE_METHODS[command.name])
        code = method(command.payload)
        self._state_version += 1
        if code is None:
            return self._ok(command.request_id, 'accepted')
        return self._error(command.request_id, code)

    def _save_reply(self, request_id):
        outcome = self._persistence.save_current()
        status = (STATUS_OK if outcome in (SAVED, SAVING)
                  else STATUS_ERROR)
        return Reply(request_id, status, outcome, self.state_view())

    def _set_preferences(self, command):
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'auto_save', 'theme', 'allow_prerelease'}:
            return self._error(request_id, 'invalid_preferences')
        theme = payload.get('theme', self._preferences.theme)
        auto_save = payload.get('auto_save', self._preferences.auto_save)
        allow_prerelease = payload.get(
            'allow_prerelease', self._preferences.allow_prerelease)
        if type(auto_save) is not bool or type(allow_prerelease) is not bool:
            return self._error(request_id, 'invalid_preferences')
        if not isinstance(theme, str) or theme not in THEMES:
            return self._error(request_id, 'invalid_preferences')
        previous_prerelease = self._preferences.allow_prerelease
        prerelease_changed = allow_prerelease != previous_prerelease
        if (prerelease_changed
                and self._update_flow.state()['phase'] in _UPDATE_BUSY_PHASES):
            return self._error(request_id, 'busy')
        enabling = auto_save and not self._preferences.auto_save
        self._preferences = Preferences(
            theme=theme, auto_save=auto_save,
            allow_prerelease=allow_prerelease)
        self._update_flow.allow_prerelease = allow_prerelease
        self._drop_notices({'auto_save_enabled', 'not_persisted'})
        if not auto_save:
            self._persistence.cancel_pending()
        elif enabling:
            self._persistence.reschedule()
            self._add_notice(
                'auto_save_enabled', AUTO_SAVE_ENABLED_NOTICE, 'info')
        self._state_version += 1
        persisted = True
        try:
            save_preferences(self._preferences_path, self._preferences)
        except OSError:
            persisted = False
            self._preferences = Preferences(
                theme=theme, auto_save=auto_save,
                allow_prerelease=previous_prerelease)
            self._update_flow.allow_prerelease = previous_prerelease
            self._add_notice('not_persisted', NOT_PERSISTED_NOTICE)
        if persisted and prerelease_changed:
            self._update_flow.invalidate()
        if not persisted:
            return self._ok(request_id, 'not_persisted')
        return self._ok(request_id, 'accepted')

    def _mark_structure_changed(self):
        """列表、目标类型或路径写入成功后统一推进修订与清除派生状态。"""
        self._revision += 1
        self._dirty = True
        self._diagnostics = ()
        self._preview = None
        self._transactions.invalidate_for_edit()
        self._state_version += 1
        self._persistence.draft_changed()

    def _commit_changes(self, request_id, changes, rows=None):
        """在单一补丁中写入草稿；失败时保持零变更。

        Args:
            request_id: 请求标识。
            changes: 需要应用的 Change 序列。
            rows: 可选的稳定身份映射更新。

        Returns:
            Reply: 写入或拒绝结果。
        """
        try:
            draft = patch_document(self._draft, tuple(changes))
        except Exception:
            return self._error(request_id, 'unrepresentable')
        self._draft = draft
        if rows is not None:
            self._rows.update(rows)
        self._mark_structure_changed()
        return self._ok(request_id, 'applied')

    def _list_action_target(self, list_name, request_id):
        """校验列表名并返回路径与行集合键。

        Args:
            list_name: targets、image_host 或 channels。
            request_id: 请求标识。

        Returns:
            tuple | None: (列表路径, 行集合键)；列表名非法时为 None。
        """
        list_path = page_commands.LIST_PATHS.get(list_name)
        if list_path is None:
            return None
        return list_path, fields.list_key(list_path)

    def _list_add(self, command):
        """追加列表默认项并分配新的稳定身份。

        Args:
            command: list_add 动作命令。

        Returns:
            Reply: 追加结果；拒绝时零变更。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'list', 'provider'}:
            return self._error(request_id, 'invalid_command')
        provider = payload.get('provider')
        if provider is not None and type(provider) is not str:
            return self._error(request_id, 'invalid_command')
        target = self._list_action_target(payload.get('list'), request_id)
        if target is None:
            return self._error(request_id, 'unknown_list')
        list_path, key = target
        try:
            item = page_commands.default_item(payload.get('list'), provider)
        except ValueError:
            return self._error(request_id, 'unknown_provider')
        values = _lookup(self._draft.tree, list_path)
        if not isinstance(values, list):
            return self._error(request_id, 'invalid_list')
        ids = list(self._rows.get(key, ()))
        ids.append(self._new_item_id(ids))
        entries = list(values)
        entries.append(item)
        return self._commit_changes(
            request_id,
            (Change(list_path, values, entries, 'set'),),
            {key: tuple(ids)})

    def _list_delete(self, command):
        """删除整项及稳定身份，目标列表同步模板引用。

        Args:
            command: list_delete 动作命令。

        Returns:
            Reply: 删除结果；引用无法映射时整次拒绝。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'list', 'item_id'}:
            return self._error(request_id, 'invalid_command')
        item_id = payload.get('item_id')
        if type(item_id) is not str or not item_id:
            return self._error(request_id, 'invalid_command')
        target = self._list_action_target(payload.get('list'), request_id)
        if target is None:
            return self._error(request_id, 'unknown_list')
        list_path, key = target
        ids = list(self._rows.get(key, ()))
        if item_id not in ids:
            return self._error(request_id, 'unknown_item')
        index = ids.index(item_id)
        values = _lookup(self._draft.tree, list_path)
        if not isinstance(values, list):
            return self._error(request_id, 'invalid_list')
        changes = []
        if list_path == ('push', 'screenshot', 'targets'):
            try:
                updated = target_order.delete_screenshot_target(
                    self._draft.tree, index)
            except ValueError:
                return self._error(request_id, 'list_reference_conflict')
            changes.append(Change(
                list_path, values,
                updated['push']['screenshot']['targets'], 'set'))
            if 'templates' in updated['push']:
                changes.append(Change(
                    ('push', 'templates'),
                    _lookup(self._draft.tree, ('push', 'templates')),
                    updated['push']['templates'], 'set'))
        else:
            entries = list(values)
            del entries[index]
            changes.append(Change(list_path, values, entries, 'set'))
        ids.pop(index)
        return self._commit_changes(
            request_id, changes, {key: tuple(ids)})

    def _list_move(self, command):
        """整项相邻移动并同步稳定身份与模板引用。

        Args:
            command: list_move 动作命令。

        Returns:
            Reply: 移动结果；越界或引用冲突时零变更。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'list', 'item_id', 'offset'}:
            return self._error(request_id, 'invalid_command')
        item_id = payload.get('item_id')
        offset = payload.get('offset')
        if type(item_id) is not str or not item_id:
            return self._error(request_id, 'invalid_command')
        if type(offset) is not int or offset not in (-1, 1):
            return self._error(request_id, 'invalid_command')
        target = self._list_action_target(payload.get('list'), request_id)
        if target is None:
            return self._error(request_id, 'unknown_list')
        list_path, key = target
        ids = list(self._rows.get(key, ()))
        if item_id not in ids:
            return self._error(request_id, 'unknown_item')
        index = ids.index(item_id)
        destination = index + offset
        if not 0 <= destination < len(ids):
            return self._error(request_id, 'out_of_range')
        values = _lookup(self._draft.tree, list_path)
        if not isinstance(values, list):
            return self._error(request_id, 'invalid_list')
        changes = []
        if list_path == ('push', 'screenshot', 'targets'):
            try:
                updated = target_order.move_screenshot_target(
                    self._draft.tree, index, offset)
            except ValueError:
                return self._error(request_id, 'list_reference_conflict')
            changes.append(Change(
                list_path, values,
                updated['push']['screenshot']['targets'], 'set'))
            if 'templates' in updated['push']:
                changes.append(Change(
                    ('push', 'templates'),
                    _lookup(self._draft.tree, ('push', 'templates')),
                    updated['push']['templates'], 'set'))
        else:
            entries = list(values)
            entries.insert(destination, entries.pop(index))
            changes.append(Change(list_path, values, entries, 'set'))
        ids.insert(destination, ids.pop(index))
        return self._commit_changes(
            request_id, changes, {key: tuple(ids)})

    def _target_config_dir(self):
        """返回监视目标解析使用的绝对目录。

        Returns:
            str: 配置文件所在目录或程序目录。
        """
        base = self._program_dir
        if self.path is not None:
            base = Path(self.path).parent
        try:
            return str(Path(base).resolve())
        except OSError:
            return str(base)

    def _reject_monitor_target(self, request_id):
        """拒绝无法分类的监视目标并提示改用 YAML 编辑。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: invalid_monitor_target 错误回复。
        """
        self.notify('invalid_monitor_target', '此目标需在 YAML 中编辑')
        return self._error(request_id, 'invalid_monitor_target')

    def _monitor_target_kind(self, command):
        """显式切换监视目标类型，必要时写入目标与工作目录。

        Args:
            command: monitor_target_kind 动作命令。

        Returns:
            Reply: 切换结果；无法分类时零变更。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'kind', 'target'}:
            return self._error(request_id, 'invalid_command')
        kind = payload.get('kind')
        if kind not in ('file', 'task'):
            return self._error(request_id, 'invalid_monitor_target')
        target = payload.get('target')
        if target is not None and (type(target) is not str
                                   or not target.strip()):
            return self._reject_monitor_target(request_id)
        tree = self._draft.tree
        changes = []
        if target is not None:
            text = target.strip()
            if not ntpath.isabs(text):
                return self._reject_monitor_target(request_id)
            mode = _lookup(tree, ('monitor', 'mode'))
            if not isinstance(mode, str):
                return self._reject_monitor_target(request_id)
            try:
                resolved = resolve_monitor_target(
                    mode, text, self._target_config_dir())
            except (ValueError, TypeError, OSError):
                return self._reject_monitor_target(request_id)
            if resolved.kind != kind:
                return self._reject_monitor_target(request_id)
            changes.append(Change(
                ('monitor', 'target'),
                _lookup(tree, ('monitor', 'target')),
                resolved.value, 'set'))
            if kind == 'file':
                changes.append(Change(
                    ('monitor', 'launch', 'cwd'),
                    _lookup(tree, ('monitor', 'launch', 'cwd')),
                    ntpath.dirname(resolved.value), 'set'))
        if kind == 'task':
            before_args = _lookup(tree, ('monitor', 'launch', 'args'))
            if before_args not in (None, ''):
                changes.append(Change(
                    ('monitor', 'launch', 'args'), before_args, '', 'set'))
        changes = [change for change in changes
                   if change.before != change.after]
        if not changes:
            return self._ok(request_id, 'unchanged')
        return self._commit_changes(request_id, changes)

    def _select_path(self, command):
        """挂起字段选择并异步打开原生选择器。

        选择结果由 dialog_completed 事件采用，消费者线程不被
        对话框阻塞，超时后也不会在对话框结束后再写入值。

        Args:
            command: select_path 动作命令。

        Returns:
            Reply: 已请求选择、不可用或拒绝结果。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'purpose', 'field'}:
            return self._error(request_id, 'invalid_command')
        purpose = payload.get('purpose')
        if purpose not in ('file', 'directory'):
            return self._error(request_id, 'invalid_command')
        field_raw = payload.get('field')
        if not isinstance(field_raw, dict) or set(field_raw) - {
                'path', 'item_id'}:
            return self._error(request_id, 'invalid_command')
        raw_path = field_raw.get('path')
        if (not isinstance(raw_path, (list, tuple)) or not raw_path
                or any(type(segment) is not str or not segment
                       for segment in raw_path)):
            return self._error(request_id, 'invalid_command')
        item_id = field_raw.get('item_id')
        if item_id is not None and (type(item_id) is not str or not item_id):
            return self._error(request_id, 'invalid_command')
        path = tuple(raw_path)
        list_path = None
        index = None
        provider = None
        if item_id is not None:
            list_path = fields.list_path_for(path)
            if list_path is None:
                return self._error(request_id, 'invalid_field')
            ids = self._rows.get(fields.list_key(list_path), ())
            if item_id not in ids:
                return self._error(request_id, 'unknown_item')
            index = ids.index(item_id)
            entry = _lookup(self._draft.tree, list_path + (index,))
            if not isinstance(entry, dict):
                return self._error(request_id, 'unknown_item')
            provider = entry.get('provider')
        resolved = fields.resolve(path, item_id, provider)
        if (resolved is None or resolved.kind != 'text'
                or page_commands.field_hidden(resolved.path)):
            return self._error(request_id, 'invalid_field')
        dialogs = self._dialogs
        if dialogs is None or getattr(dialogs, 'request', None) is None:
            return self._error(request_id, 'path_unavailable')
        if self._path_pick is not None:
            return self._error(request_id, 'busy')
        self._path_pick = {
            'request_id': request_id,
            'document': self._key,
            'revision': self._revision,
            'list_path': list_path,
            'index': index,
            'resolved': resolved,
        }
        self._state_version += 1
        dialogs.request(purpose, field=field_raw)
        return self._ok(request_id, 'path_required')

    def field_pick_identity(self):
        """返回挂起字段选择的对话框身份。

        身份与修订固定在挂起发起时，不随后续编辑或文档切换漂移，
        保证完成事件携带的配对能与当前状态正确比对。

        Returns:
            tuple | None: (request_id, 文档身份, 修订号)；
            没有挂起字段选择时为 None。
        """
        pick = self._path_pick
        if pick is None:
            return None
        return pick['request_id'], pick['document'], pick['revision']

    def _complete_path_pick(self, event):
        """采用挂起的字段选择结果，区分失败、取消与写值。

        事件确认归属前不清除挂起，避免交叉事件误清状态；完成事件的
        身份与修订必须同时匹配挂起时固定的配对和当前状态，任一不一致
        即视为过期结果丢弃，挂起期间任何编辑推进修订号也会命中该判断。

        Args:
            event: 宿主投递的对话框完成事件。

        Returns:
            Reply: 写入、取消或拒绝结果。
        """
        pick = self._path_pick
        request_id = event.transaction_id
        if pick is None or event.transaction_id != pick['request_id']:
            return self._error(request_id, 'stale_dialog')
        if (event.document != pick['document']
                or event.document != self._key):
            self._path_pick = None
            return self._error(request_id, 'stale_document')
        if (event.revision != pick['revision']
                or event.revision != self._revision):
            self._path_pick = None
            return self._error(request_id, 'stale_revision')
        self._path_pick = None
        self._state_version += 1
        if event.failed:
            self.notify('path_unavailable', '无法打开路径选择器')
            return self._error(request_id, 'path_unavailable')
        if event.selection is None:
            return self._ok(request_id, 'cancelled')
        if type(event.selection) is not str or not event.selection.strip():
            return self._error(request_id, 'invalid_field')
        if self._transactions.locked:
            return self._error(request_id, 'locked')
        return self._commit_path_pick(pick, event.selection, request_id)

    def _commit_path_pick(self, pick, selection, request_id):
        """把字段选择结果按普通编辑规则写入挂起时定位的字段。

        Args:
            pick: 挂起时的字段选择上下文。
            selection: 已校验的路径字符串。
            request_id: 请求标识。

        Returns:
            Reply: 写入结果。
        """
        resolved = pick['resolved']
        if resolved.list_path is None:
            tree_path = resolved.path
        else:
            tree_path = pick['list_path'] + (pick['index'],
                                             resolved.item_field)
        changes = [Change(tree_path, _lookup(self._draft.tree, tree_path),
                          selection, 'set')]
        if tree_path == ('monitor', 'target'):
            mode = _lookup(self._draft.tree, ('monitor', 'mode'))
            try:
                target = resolve_monitor_target(
                    mode, selection, self._target_config_dir())
            except (ValueError, TypeError, OSError):
                return self._reject_monitor_target(request_id)
            if target.kind != 'file':
                return self._reject_monitor_target(request_id)
            if mode == 'launch':
                cwd_path = ('monitor', 'launch', 'cwd')
                current_cwd = _lookup(self._draft.tree, cwd_path)
                if current_cwd in (None, ''):
                    changes.append(Change(
                        cwd_path, current_cwd,
                        ntpath.dirname(target.value), 'set'))
        return self._commit_changes(
            request_id, changes)

    def _list_windows(self, command):
        """枚举可见窗口标题，去重并过滤空串。

        Args:
            command: list_windows 动作命令。

        Returns:
            Reply: 枚举结果；失败时保留旧列表。
        """
        request_id = command.request_id
        if command.payload:
            return self._error(request_id, 'invalid_command')
        if self._window_lister is None:
            return self._error(request_id, 'windows_unavailable')
        try:
            titles = self._window_lister()
        except Exception:
            return self._error(request_id, 'windows_unavailable')
        if not isinstance(titles, (list, tuple)):
            return self._error(request_id, 'windows_unavailable')
        filtered = []
        for title in titles:
            if not isinstance(title, str) or not title.strip():
                continue
            if title not in filtered:
                filtered.append(title)
        self._windows = filtered
        self._state_version += 1
        return self._ok(request_id, 'windows_listed')

    def _validate(self, command):
        """计算当前草稿诊断并写入状态。

        Args:
            command: validate 动作命令。

        Returns:
            Reply: 校验结果。
        """
        request_id = command.request_id
        if command.payload:
            return self._error(request_id, 'invalid_command')
        self._diagnostics = _diagnose(
            self._draft.tree, self.path, self._program_dir, self._rows)
        self._state_version += 1
        if any(item['code'] == 'validation_unavailable'
               for item in self._diagnostics):
            return self._error(request_id, 'validation_unavailable')
        return self._ok(request_id, 'validated')

    def _preview_action(self, command):
        """渲染模拟消息与截图条件，不发送、不截图。

        Args:
            command: preview 动作命令。

        Returns:
            Reply: 预览结果；失败时只写入安全错误文案。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'template_key'}:
            return self._error(request_id, 'invalid_command')
        template_key = payload.get('template_key')
        if type(template_key) is not str or not template_key:
            return self._error(request_id, 'invalid_command')
        self._preview = page_commands.preview_payload(
            self._draft.tree, template_key)
        self._state_version += 1
        return self._ok(request_id, 'previewed')

    def _log_directory(self):
        """按程序目录解析日志目录。

        Returns:
            Path | None: 绝对日志目录；配置无效时为 None。
        """
        value = _lookup(self._draft.tree, ('log', 'log_directory'))
        if not isinstance(value, str) or not value.strip():
            return None
        candidate = Path(value.strip())
        if not candidate.is_absolute():
            candidate = self._program_dir / candidate
        try:
            return candidate.resolve()
        except (OSError, ValueError):
            return None

    def _open_log_dir(self, command):
        """只打开已存在的日志目录，不创建目录也不读取日志。

        Args:
            command: open_log_dir 动作命令。

        Returns:
            Reply: 打开结果或稳定错误码。
        """
        request_id = command.request_id
        if command.payload:
            return self._error(request_id, 'invalid_command')
        directory = self._log_directory()
        if directory is None or not directory.is_dir():
            self.notify('log_dir_missing', '日志目录不存在，请检查配置。')
            return self._error(request_id, 'log_dir_missing')
        if self._directory_opener is None:
            self.notify('open_failed', '无法打开日志目录')
            return self._error(request_id, 'open_failed')
        try:
            self._directory_opener(directory)
        except OSError:
            self.notify('open_failed', '无法打开日志目录')
            return self._error(request_id, 'open_failed')
        return self._ok(request_id, 'opened')

    def _open_external(self, command):
        """只允许 http/https 且有主机的地址交给注入的打开器。

        Args:
            command: open_external 动作命令。

        Returns:
            Reply: 打开结果或稳定错误码。
        """
        request_id = command.request_id
        payload = command.payload
        if set(payload) - {'url'}:
            return self._error(request_id, 'invalid_command')
        url = payload.get('url')
        if type(url) is not str:
            return self._error(request_id, 'invalid_url')
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            return self._error(request_id, 'invalid_url')
        if self._url_opener is None:
            self.notify('open_failed', '无法打开外部链接')
            return self._error(request_id, 'open_failed')
        try:
            self._url_opener(url)
        except OSError:
            self.notify('open_failed', '无法打开外部链接')
            return self._error(request_id, 'open_failed')
        return self._ok(request_id, 'opened')

    def _guard_document(self, command):
        if command.document != self._key:
            return self._error(command.request_id, 'stale_document')
        return None

    def _ok(self, request_id, code):
        return Reply(request_id, STATUS_OK, code, self.state_view())

    def _error(self, request_id, code):
        return Reply(request_id, STATUS_ERROR, code, self.state_view())
