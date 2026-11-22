#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""串行会话状态：文档身份、编辑序号、草稿与只读快照。"""

import copy
import secrets

from modules.config_document import patch_document
from modules.config_rules import Change
from modules.webgui import fields
from modules.webgui.contracts import ACTION_NAMES
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import Reply
from modules.webgui.contracts import STATUS_ERROR
from modules.webgui.contracts import STATUS_OK
from modules.webgui.contracts import StateView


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


class Session:
    """独占可变编辑状态的串行会话，只由调度器消费者线程调用。"""

    def __init__(self, document):
        self._baseline = document
        self._draft = document
        self._key = DocumentKey(secrets.token_hex(16), 1)
        self._revision = 0
        self._edit_seq = 0
        self._state_version = 1
        self._dirty = False
        self._save_status = 'saved'
        self._conflict = None
        self._diagnostics = ()
        self._transaction = None
        self._test = None
        self._rows = {}
        self._seed()

    def _seed(self):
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
            save_status=self._save_status,
            conflict=copy.deepcopy(self._conflict),
            diagnostics=copy.deepcopy(self._diagnostics),
            transaction=copy.deepcopy(self._transaction),
            test=copy.deepcopy(self._test),
        )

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
        self._state_version += 1
        return self._ok(command.request_id, 'applied')

    def apply_action(self, command):
        """校验并接受动作命令；动作业务留给后续任务。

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
        return self._ok(command.request_id, 'accepted')

    def apply_confirm(self, command):
        """校验事务确认命令；事务未建立时拒绝且不改变状态。

        Args:
            command: 确认命令。

        Returns:
            Reply: 拒绝结果。
        """
        stale = self._guard_document(command)
        if stale is not None:
            return stale
        if command.revision != self._revision:
            return self._error(command.request_id, 'stale_revision')
        return self._error(command.request_id, 'no_transaction')

    def _guard_document(self, command):
        if command.document != self._key:
            return self._error(command.request_id, 'stale_document')
        return None

    def _ok(self, request_id, code):
        return Reply(request_id, STATUS_OK, code, self.state_view())

    def _error(self, request_id, code):
        return Reply(request_id, STATUS_ERROR, code, self.state_view())
