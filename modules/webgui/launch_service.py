#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""启动前保存、规范化确认与独立 CLI 创建事务。"""

import copy
import os
import secrets
import sys
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

from modules.config import get_default_config
from modules.config_document import ConfigConflictError
from modules.config_document import ConfigReadError
from modules.config_document import ConfigSaveError
from modules.config_document import normalize_config_path
from modules.config_document import patch_document
from modules.config_document import read_document
from modules.config_rules import analyze_config
from modules.webgui.build_identity import current_identity
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import STATUS_OK
from modules.webgui.contracts import Reply
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.launcher import CliLocationError
from modules.webgui.launcher import launch_cli
from modules.webgui.launcher import resolve_cli_command
from modules.webgui.persistence import CONFLICT
from modules.webgui.persistence import SAVED
from modules.webgui.persistence import SAVING
from modules.webgui.transactions import classify_save_target


SAVING_PHASE = 'saving'
AWAITING_NORMALIZE = 'awaiting_normalize'

SAVE_FAILED_NOTICE = 'launch_save_failed'
SAVE_FAILED_MESSAGE = '保存失败，未启动 CLI'

_HIDDEN_PREFIXES = (
    ('push', 'push_channel_settings'),
    ('push', 'screenshot', 'image_host'),
)
_HIDDEN_SEGMENTS = frozenset({
    'token', 'password', 'passwd', 'secret', 'sckey', 'sctkey', 'webhook',
    'access_token', 'apikey', 'api_key', 'key', 'user', 'chat_id', 'corpid',
    'corpsecret', 'agentid', 'host', 'port', 'proxy',
})
_NUMERIC_PREFIXES = (
    ('monitor', 'common'),
    ('log',),
    ('push', 'retry'),
    ('push', 'screenshot', 'retention'),
)


@dataclass
class _Pending:
    """启动事务的内部可变状态；只在消费者线程内变更。"""

    id: str
    document: object
    revision: int
    path: Path | None
    fingerprint: str | None
    phase: str = SAVING_PHASE
    options: tuple[str, ...] = ()
    changes: list = field(default_factory=list)
    raw_changes: tuple = ()


def _new_id(prefix):
    """生成不可预测的启动事务标识。

    Args:
        prefix: 标识前缀。

    Returns:
        str: 带前缀的十六进制标识。
    """
    return f'{prefix}-{secrets.token_hex(8)}'


def _path_text(path):
    """把键路径转成点号连接的安全可读文本。

    Args:
        path: 键路径，可含列表下标。

    Returns:
        str: 点号连接的路径文本。
    """
    return '.'.join(str(segment) for segment in path)


def _is_hidden(path):
    """判断路径是否属于凭证、通道或图床等敏感区域。

    Args:
        path: 键路径。

    Returns:
        bool: 需要隐藏取值时为 True。
    """
    for prefix in _HIDDEN_PREFIXES:
        if path[:len(prefix)] == prefix:
            return True
    return any(str(segment).lower() in _HIDDEN_SEGMENTS for segment in path)


def _is_numeric_path(path):
    """判断数值是否属于允许显示原文的常规参数区域。

    Args:
        path: 键路径。

    Returns:
        bool: 属于监视、日志、重试或保留参数时为 True。
    """
    for prefix in _NUMERIC_PREFIXES:
        if path[:len(prefix)] == prefix:
            return True
    return False


def _display_change(path, value):
    """把变更取值压缩为不含配置原文的安全摘要。

    Args:
        path: 变更路径。
        value: 变更前或后的原始取值。

    Returns:
        str: 安全摘要文案。
    """
    if _is_hidden(path):
        return '（已隐藏）'
    if value is None or value == '':
        return '（空）'
    if type(value) is bool:
        return '是' if value else '否'
    if isinstance(value, (dict, list, tuple)):
        return '（结构）'
    if type(value) in (int, float) and _is_numeric_path(path):
        return str(value)
    return '（已配置）'


def _safe_changes(changes):
    """把规范化变更转为安全差异摘要列表。

    Args:
        changes: 配置规则给出的变更序列。

    Returns:
        list[dict]: 只含安全摘要的变更列表。
    """
    return [
        {
            'path': _path_text(change.path),
            'operation': change.operation,
            'before': _display_change(change.path, change.before),
            'after': _display_change(change.path, change.after),
        }
        for change in changes
    ]


class LaunchService:
    """独占会话的启动前保存、规范化确认与 CLI 创建。"""

    def __init__(self, session, *, identity_provider=None, resolver=None,
                 process_launcher=None, resource_reader=None,
                 defaults_provider=None):
        self._session = session
        self._identity_provider = identity_provider or (
            lambda: current_identity(
                frozen=bool(getattr(sys, 'frozen', False)),
                executable=Path(sys.executable)))
        self._resolver = resolver or resolve_cli_command
        self._process_launcher = process_launcher or launch_cli
        self._resource_reader = resource_reader
        self._defaults_provider = defaults_provider or get_default_config
        self._pending = None
        self._internal_switch = False

    @property
    def pending(self):
        """返回是否存在待确认的启动事务。"""
        return self._pending is not None

    def state(self):
        """构造当前启动事务的只读状态；没有时返回 None。

        Returns:
            dict | None: 阶段、身份、选项与安全差异摘要。
        """
        pending = self._pending
        if pending is None:
            return None
        return {
            'phase': pending.phase,
            'transaction_id': pending.id,
            'document': document_key_to_dict(pending.document),
            'revision': pending.revision,
            'options': list(pending.options),
            'changes': copy.deepcopy(list(pending.changes)),
        }

    def prepare(self, request_id):
        """先补存当前配置，再复验磁盘并按需请求规范化确认。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 已启动、保存中、待规范化或安全拒绝结果。
        """
        session = self._session
        if self._pending is not None:
            return self._error(request_id, 'launch_busy')
        if session.transactions.active is not None:
            return self._error(request_id, 'busy')
        if session.has_disk_block():
            return self._error(request_id, 'conflict')
        path = session.path
        if path is None:
            return self._error(request_id, 'no_document')
        self._pending = _Pending(
            _new_id('launch'), session.document_key, session.revision,
            Path(path), session.baseline_fingerprint)
        if session.persistence.is_saving():
            self._publish()
            return self._ok(request_id, 'launch_saving')
        if session.dirty:
            outcome = session.persistence.save_current()
            if outcome == SAVING:
                self._publish()
                return self._ok(request_id, 'launch_saving')
            if outcome != SAVED:
                self._clear()
                code = 'conflict' if outcome == CONFLICT else 'save_failed'
                return self._error(request_id, code)
        return self._continue(request_id)

    def confirm(self, command):
        """处理规范化差异的确认或取消。

        Args:
            command: 确认命令。

        Returns:
            Reply: 已启动、已取消或安全拒绝结果。
        """
        request_id = command.request_id
        pending = self._pending
        session = self._session
        if pending is None:
            return self._error(request_id, 'no_transaction')
        if (command.transaction_id != pending.id
                or command.document != session.document_key
                or command.revision != session.revision
                or session.dirty):
            self._clear()
            return self._error(request_id, 'launch_stale')
        if command.choice not in pending.options:
            return self._error(request_id, 'unexpected_choice')
        if command.choice == 'cancel':
            self._clear()
            return self._ok(request_id, 'launch_cancelled')
        return self._apply_normalize(request_id)

    def on_save_completed(self, event):
        """在消费者采用补存结果后继续或终止启动。

        Args:
            event: 保存完成事件。
        """
        pending = self._pending
        if pending is None or pending.phase != SAVING_PHASE:
            return
        session = self._session
        if event.snapshot.document != session.document_key:
            return
        if event.outcome != SAVED:
            self._clear()
            session.notify(SAVE_FAILED_NOTICE, SAVE_FAILED_MESSAGE, 'error')
            return
        self._continue(pending.id)

    def on_document_changed(self):
        """文档身份切换时清空启动事务；内部规范化切换除外。"""
        if self._internal_switch or self._pending is None:
            return
        self._pending = None
        self._session.touch()

    def _continue(self, request_id):
        """保存完成后复验身份与草稿，再进入规范化目标处理。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 后续阶段结果或 launch_stale。
        """
        session = self._session
        pending = self._pending
        if pending is None:
            return self._error(request_id, 'launch_stale')
        if (pending.document != session.document_key
                or pending.revision != session.revision
                or session.dirty):
            self._clear()
            return self._error(request_id, 'launch_stale')
        if session.has_disk_block():
            self._clear()
            return self._error(request_id, 'conflict')
        pending.fingerprint = session.baseline_fingerprint
        return self._normalize(request_id)

    def _normalize(self, request_id):
        """把大写后缀等非规范路径先保存到规范目标，再校验磁盘候选。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 已启动、待规范化或安全拒绝结果。
        """
        session = self._session
        pending = self._pending
        path = session.path
        if path is None:
            self._clear()
            return self._error(request_id, 'no_document')
        try:
            target = normalize_config_path(
                Path(path), program_dir=session.program_dir)
        except (OSError, ValueError):
            self._clear()
            return self._error(request_id, 'launch_stale')
        if target != Path(path):
            return self._save_normalized_target(request_id, target)
        return self._inspect(request_id, Path(path))

    def _save_normalized_target(self, request_id, target):
        """即使未编辑也把当前草稿保存到规范化目标并切换会话。

        Args:
            request_id: 请求标识。
            target: 规范化后的绝对目标路径。

        Returns:
            Reply: 复验结果或保存失败。
        """
        session = self._session
        pending = self._pending
        decision, expected = classify_save_target(
            target, session.path, session.baseline_fingerprint)
        if decision != 'install':
            self._clear()
            return self._error(request_id, 'conflict')
        try:
            saved = session.persistence.saver(
                session.draft_document, target,
                expected_fingerprint=expected)
        except ConfigConflictError:
            self._clear()
            return self._error(request_id, 'conflict')
        except (ConfigSaveError, OSError):
            session.mark_save_failed()
            self._clear()
            return self._error(request_id, 'save_failed')
        except Exception:
            self._clear()
            return self._error(request_id, 'save_failed')
        self._internal_switch = True
        try:
            session.adopt_switched(saved, 'save_as', reseed=True)
        finally:
            self._internal_switch = False
        session.persistence.note_saved(saved.fingerprint)
        pending.document = session.document_key
        pending.revision = session.revision
        pending.path = Path(target)
        pending.fingerprint = saved.fingerprint
        return self._inspect(request_id, Path(target))

    def _inspect(self, request_id, path):
        """读取磁盘配置并校验，必要时进入规范化确认。

        Args:
            request_id: 请求标识。
            path: 规范化后的配置路径。

        Returns:
            Reply: 已启动、待规范化或校验失败结果。
        """
        session = self._session
        pending = self._pending
        try:
            disk = read_document(path)
        except ConfigReadError:
            self._clear()
            return self._error(request_id, 'launch_stale')
        if disk.fingerprint != session.baseline_fingerprint:
            self._clear()
            return self._error(request_id, 'launch_stale')
        try:
            candidate = analyze_config(
                disk.tree, config_dir=path.parent,
                defaults=self._defaults_provider())
        except Exception:
            self._clear()
            return self._error(request_id, 'launch_stale')
        if any(issue.severity == 'error' for issue in candidate.issues):
            self._clear()
            return self._error(request_id, 'validation_failed')
        if candidate.changes:
            pending.phase = AWAITING_NORMALIZE
            pending.options = ('confirm', 'cancel')
            pending.changes = _safe_changes(candidate.changes)
            pending.raw_changes = tuple(candidate.changes)
            pending.fingerprint = disk.fingerprint
            self._publish()
            return self._ok(request_id, 'normalize_required')
        return self._launch(request_id)

    def _apply_normalize(self, request_id):
        """确认后重新读取、写入规范化结果并复验，随后启动。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 已启动或 launch_stale。
        """
        session = self._session
        pending = self._pending
        path = session.path
        if path is None:
            self._clear()
            return self._error(request_id, 'launch_stale')
        try:
            disk = read_document(Path(path))
        except ConfigReadError:
            self._clear()
            return self._error(request_id, 'launch_stale')
        if disk.fingerprint != pending.fingerprint:
            self._clear()
            return self._error(request_id, 'launch_stale')
        try:
            normalized = patch_document(disk, pending.raw_changes)
            saved = session.persistence.saver(
                normalized, Path(path), expected_fingerprint=disk.fingerprint)
            verified = read_document(Path(path))
        except (ConfigConflictError, ConfigSaveError, ConfigReadError,
                OSError):
            self._clear()
            return self._error(request_id, 'launch_stale')
        if (verified.fingerprint != saved.fingerprint
                or verified.tree != saved.tree):
            self._clear()
            return self._error(request_id, 'launch_stale')
        self._internal_switch = True
        try:
            session.adopt_switched(saved, 'save_as', reseed=True)
        finally:
            self._internal_switch = False
        session.persistence.note_saved(saved.fingerprint)
        pending.document = session.document_key
        pending.revision = session.revision
        pending.fingerprint = saved.fingerprint
        try:
            candidate = analyze_config(
                verified.tree, config_dir=Path(path).parent,
                defaults=self._defaults_provider())
        except Exception:
            self._clear()
            return self._error(request_id, 'launch_stale')
        if (any(issue.severity == 'error' for issue in candidate.issues)
                or candidate.changes):
            self._clear()
            return self._error(request_id, 'launch_stale')
        return self._launch(request_id)

    def _launch(self, request_id):
        """解析精确 CLI 并创建独立控制台进程，只报告创建结果。

        Args:
            request_id: 请求标识。

        Returns:
            Reply: 已启动或安全拒绝结果。
        """
        session = self._session
        try:
            identity = self._identity_provider()
        except Exception:
            self._clear()
            return self._error(request_id, 'launch_failed')
        if identity is None:
            self._clear()
            return self._error(request_id, 'identity_unavailable')
        path = session.path
        if path is None:
            self._clear()
            return self._error(request_id, 'no_document')
        try:
            command = self._resolver(
                Path(sys.executable), bool(getattr(sys, 'frozen', False)),
                Path(session.program_dir), identity,
                resource_reader=self._resource_reader)
        except CliLocationError:
            self._clear()
            return self._error(request_id, 'cli_not_found')
        except Exception:
            self._clear()
            return self._error(request_id, 'launch_failed')
        environment = None
        if getattr(sys, 'frozen', False) and identity.tool == 'PyInstaller':
            environment = {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
        try:
            result = self._process_launcher(
                command, Path(path), environment=environment)
        except Exception:
            self._clear()
            return self._error(request_id, 'launch_failed')
        self._clear()
        if result.created:
            return self._ok(request_id, 'launched')
        return self._error(request_id, 'launch_failed')

    def _publish(self):
        """推进状态版本，使前端轮询读到启动阶段变化。"""
        self._session.touch()

    def _clear(self):
        """清空启动事务并推进状态版本。"""
        if self._pending is None:
            return
        self._pending = None
        self._session.touch()

    def _reply(self, request_id, code, *, ok):
        return Reply(
            request_id, STATUS_OK if ok else STATUS_ERROR, code,
            self._session.state_view())

    def _ok(self, request_id, code):
        return self._reply(request_id, code, ok=True)

    def _error(self, request_id, code):
        return self._reply(request_id, code, ok=False)
