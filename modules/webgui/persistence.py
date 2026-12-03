#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""单点保存调度、唯一保存互斥与外部磁盘检查。"""

import hashlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from modules.config_document import ConfigConflictError
from modules.config_document import ConfigReadError
from modules.config_document import ConfigSaveError
from modules.config_document import read_document
from modules.config_document import save_document
from modules.webgui import fields


AUTO_SAVE_DELAY_MS = 500
EXTERNAL_CHECK_INTERVAL_MS = 1000

SAVED = 'saved'
BUSY = 'busy'
NEEDS_PATH = 'needs_path'
INCOMPLETE = 'incomplete'
CONFLICT = 'conflict'
FAILED = 'failed'
SAVING = 'saving'

SaveOutcome = Literal[
    'saved',
    'saving',
    'busy',
    'needs_path',
    'incomplete',
    'conflict',
    'failed',
]

_REQUIRED_TEXT_PATHS = (
    ('monitor', 'target'),
    ('monitor', 'mode'),
)

_NUMERIC_SCALAR_PATHS = tuple(
    path for path, spec in fields.SCALAR_FIELDS.items() if spec.kind == 'number')

_SIGNS = frozenset('+-.')


class MonotonicClock:
    """生产用单调时钟，返回整数毫秒。"""

    def now_ms(self):
        """返回当前单调时间。

        Returns:
            int: 毫秒计数的单调时间。
        """
        return int(time.monotonic() * 1000)


@dataclass(frozen=True)
class SaveSnapshot:
    """一次保存开始时固定的草稿快照与磁盘基线。"""

    document: object
    revision: int
    path: Path
    draft: object
    fingerprint: str | None


@dataclass(frozen=True)
class SaveCompleted:
    """保存线程回投消费者的完成事件。"""

    snapshot: SaveSnapshot
    outcome: str
    saved: object | None


@dataclass(frozen=True)
class _Pending:
    document: object
    deadline_ms: int


def _lookup(tree, path):
    node = tree
    for key in path:
        if isinstance(node, dict):
            node = node.get(key)
        elif isinstance(node, list) and isinstance(key, int):
            if not -len(node) <= key < len(node):
                return None
            node = node[key]
        else:
            return None
    return node


def _number_incomplete(value):
    """判断数字字段的值是否仍处于未完成输入状态。

    Args:
        value: 草稿中的字段值。

    Returns:
        bool: 值为空串或仅含正负号、小数点时为 True。
    """
    if isinstance(value, str):
        stripped = value.strip()
        return not stripped or all(char in _SIGNS for char in stripped)
    return False


def is_incomplete(tree):
    """判断草稿是否含未完成输入，未完成时禁止任何写盘。

    Args:
        tree: 草稿配置树。

    Returns:
        bool: 含 '-'、空必需值等未完成输入时为 True。
    """
    if not isinstance(tree, dict):
        return True
    for path in _REQUIRED_TEXT_PATHS:
        value = _lookup(tree, path)
        if not isinstance(value, str) or not value.strip():
            return True
    for path in _NUMERIC_SCALAR_PATHS:
        if _number_incomplete(_lookup(tree, path)):
            return True
    for list_path in fields.LIST_PATHS:
        entries = _lookup(tree, list_path)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            specs = fields.item_fields(list_path, entry.get('provider'))
            for name, spec in specs.items():
                if spec.kind == 'number' and _number_incomplete(entry.get(name)):
                    return True
    return False


def fingerprint(path):
    """读取文件指纹，缺失或不可读时返回 None。

    Args:
        path: 配置文件路径。

    Returns:
        str | None: SHA-256 十六进制指纹。
    """
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class Persistence:
    """会话内唯一的保存调度器；消费者固定快照，独立线程生成与安装。"""

    def __init__(self, session, *, clock=None, saver=None):
        self._session = session
        self._clock = clock or MonotonicClock()
        self.saver = saver or save_document
        self.publisher = None
        self.events = None
        self._lock = threading.Lock()
        self._saving = False
        self._pending = None
        self._worker = None
        self._observed_fingerprint = session.baseline_fingerprint
        self._external_due_ms = (
            self._clock.now_ms() + EXTERNAL_CHECK_INTERVAL_MS)

    def is_saving(self):
        """返回是否有保存事务正在写入。

        Returns:
            bool: 保存互斥被占用时为 True。
        """
        with self._lock:
            return self._saving

    def schedule(self, document, revision):
        """为符合条件的草稿登记延迟自动保存。

        Args:
            document: 登记时的文档身份。
            revision: 登记时的修订号；过期判定按文档身份进行。
        """
        session = self._session
        if (not session.auto_save_enabled or session.has_disk_block()
                or session.transactions.active is not None):
            return
        if document != session.document_key:
            return
        if is_incomplete(session.draft_document.tree):
            return
        self._pending = _Pending(
            document, self._clock.now_ms() + AUTO_SAVE_DELAY_MS)

    def cancel_pending(self):
        """取消尚未开始的延迟保存。"""
        self._pending = None

    def draft_changed(self):
        """编辑生效后重排延迟保存；未完成或受阻时撤销待执行保存。"""
        session = self._session
        if (not session.auto_save_enabled or session.has_disk_block()
                or is_incomplete(session.draft_document.tree)):
            self._pending = None
            return
        self.schedule(session.document_key, session.revision)

    def reschedule(self):
        """重新开启自动保存时为现有草稿登记延迟保存。"""
        session = self._session
        if not session.dirty:
            return
        self.schedule(session.document_key, session.revision)

    def tick(self):
        """按虚拟或真实时钟推进到期动作。

        Returns:
            bool: 发生了保存尝试或外部检查时为 True。
        """
        changed = False
        pending = self._pending
        session = self._session
        if pending is not None:
            if pending.document != session.document_key:
                self._pending = None
                changed = True
            elif (self._clock.now_ms() >= pending.deadline_ms
                    and not self.is_saving()):
                self._pending = None
                changed = True
                if (session.auto_save_enabled and session.dirty
                        and not session.has_disk_block()
                        and not is_incomplete(session.draft_document.tree)):
                    self.save_current()
        now = self._clock.now_ms()
        if now >= self._external_due_ms and not self.is_saving():
            self._external_due_ms = now + EXTERNAL_CHECK_INTERVAL_MS
            self.check_external()
            changed = True
        return changed

    def advance(self, milliseconds):
        """推进注入时钟并立即处理到期动作，供测试与宿主驱动。

        Args:
            milliseconds: 推进的毫秒数。

        Returns:
            bool: 与 tick 相同。
        """
        self._clock.advance(milliseconds)
        return self.tick()

    def save_current(self) -> SaveOutcome:
        """在消费者内固定快照并启动保存线程，不占用编辑通道。

        Returns:
            SaveOutcome: saved/saving/busy/needs_path/incomplete/conflict/failed。
        """
        if self.is_saving():
            return BUSY
        session = self._session
        if session.has_disk_block():
            return CONFLICT
        path = session.path
        if path is None:
            return NEEDS_PATH
        if is_incomplete(session.draft_document.tree):
            return INCOMPLETE
        if not session.dirty:
            if fingerprint(path) == session.baseline_fingerprint:
                return SAVED
            self.check_external()
            return CONFLICT if session.has_disk_block() else SAVED
        if not self._begin():
            return BUSY
        snapshot = SaveSnapshot(
            session.document_key, session.revision, path,
            session.draft_document, session.baseline_fingerprint)
        self._worker = threading.Thread(
            target=self._run_save, args=(snapshot,), name='webgui-save',
            daemon=True)
        self._worker.start()
        return SAVING

    def check_external(self):
        """检查磁盘变化：脏草稿记冲突，干净草稿重载并更换代次。

        存在活动事务时只记录外部变更与冲突标记，不重载、不更换文档身份，
        也不清除测试状态；干净草稿留到事务结束后由下一次检查重载。
        """
        session = self._session
        path = session.path
        if path is None:
            return
        current = fingerprint(path)
        if current == self._observed_fingerprint:
            return
        if session.transactions.active is not None:
            self._record_external(current)
            return
        if current is None:
            self._observed_fingerprint = current
            session.mark_unreadable()
            return
        try:
            document = read_document(path)
        except ConfigReadError:
            self._observed_fingerprint = current
            session.mark_unreadable()
            return
        if document.fingerprint == session.baseline_fingerprint:
            self._observed_fingerprint = current
            session.clear_disk_issues()
            self.reschedule()
            return
        if (session.dirty
                or is_incomplete(session.draft_document.tree)):
            self._observed_fingerprint = current
            session.clear_disk_issues()
            session.mark_conflict()
        elif session.test_service.active:
            return
        else:
            session.adopt_external(document)
            self._observed_fingerprint = document.fingerprint

    def _record_external(self, current):
        """事务进行中只记录外部变更，不重载也不更换文档身份。

        Args:
            current: 外部变更后的指纹；None 表示文件缺失或不可读。
        """
        session = self._session
        if current is None:
            session.mark_unreadable()
            self._observed_fingerprint = current
            return
        try:
            document = read_document(session.path)
        except ConfigReadError:
            session.mark_unreadable()
            self._observed_fingerprint = current
            return
        if document.fingerprint == session.baseline_fingerprint:
            session.clear_disk_issues()
            self._observed_fingerprint = current
            self.reschedule()
            return
        if session.dirty or is_incomplete(session.draft_document.tree):
            session.clear_disk_issues()
            session.mark_conflict()
            self._observed_fingerprint = current
        # 干净草稿保留旧观察指纹，事务结束后按规则重载

    def _begin(self):
        with self._lock:
            if self._saving:
                return False
            self._saving = True
        self._session.mark_saving()
        self._publish()
        return True

    def _run_save(self, snapshot):
        """在独立线程生成并安装快照，结果回投消费者。"""
        outcome = FAILED
        saved = None
        try:
            saved = self.saver(
                snapshot.draft, snapshot.path,
                expected_fingerprint=snapshot.fingerprint)
            outcome = SAVED
        except ConfigConflictError:
            outcome = CONFLICT
        except (ConfigSaveError, OSError):
            outcome = FAILED
        except Exception:
            outcome = FAILED
        poster = self.events
        posted = False
        if poster is not None:
            posted = poster(SaveCompleted(snapshot, outcome, saved))
        if not posted:
            self.finish_save()

    def note_saved(self, fingerprint):
        """采用保存结果后把已观察指纹同步为新基线。

        Args:
            fingerprint: 保存返回的新磁盘指纹。
        """
        self._observed_fingerprint = fingerprint

    def finish_save(self):
        """由消费者在采用或放弃结果后释放保存互斥。"""
        with self._lock:
            self._saving = False
        self._session.finish_saving()

    def wait_for_save(self, timeout=5.0):
        """等待在途保存线程结束，供测试与退出流程同步。

        Args:
            timeout: 最长等待秒数。
        """
        worker = self._worker
        if worker is not None:
            worker.join(timeout)

    def _publish(self):
        if self.publisher is None:
            return
        self.publisher(self._session.state_view())
