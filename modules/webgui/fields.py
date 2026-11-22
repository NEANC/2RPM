#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""显式可编辑字段表、稳定行身份与呈现值规则。

呈现值键规则：
- 标量字段使用点号连接的真实配置路径，例如 ``log.max_log_files``。
- 列表项字段使用 ``列表路径[item_id].字段名``，例如
  ``push.push_channel_settings.channels[abc123].token``。
"""

from dataclasses import dataclass
from typing import Literal


FieldKind = Literal['text', 'number', 'boolean']

_TRIGGERS = ('on_end', 'on_timeout', 'on_wait_timeout', 'on_external')

_EDITABLE_SCALARS = {
    ('monitor', 'mode'): ('text', False),
    ('monitor', 'target'): ('text', False),
    ('monitor', 'common', 'timeout_interval'): ('text', False),
    ('monitor', 'common', 'loop_interval'): ('text', False),
    ('monitor', 'common', 'timeout_threshold'): ('number', False),
    ('monitor', 'common', 'max_wait'): ('text', False),
    ('monitor', 'common', 'check_interval'): ('text', False),
    ('monitor', 'launch', 'args'): ('text', False),
    ('monitor', 'watch', 'lookback_minutes'): ('number', False),
    ('push', 'screenshot', 'retention', 'enabled'): ('boolean', False),
    ('push', 'screenshot', 'retention', 'max_days'): ('number', False),
    ('push', 'retry', 'interval'): ('text', False),
    ('push', 'retry', 'max_count'): ('number', False),
    ('external', 'on_end'): ('text', False),
    ('external', 'on_timeout'): ('text', False),
    ('external', 'on_wait_timeout'): ('text', False),
    ('log', 'log_directory'): ('text', False),
    ('log', 'max_log_files'): ('number', False),
    ('log', 'retention_days'): ('number', False),
}

for _event in _TRIGGERS:
    _EDITABLE_SCALARS[('push', 'templates', _event, 'enable')] = ('boolean', False)
    _EDITABLE_SCALARS[('push', 'templates', _event, 'title')] = ('text', False)
    _EDITABLE_SCALARS[('push', 'templates', _event, 'content')] = ('text', False)

_CHANNEL_FIELDS = {
    'provider': ('text', False),
    'token': ('text', True),
    'key': ('text', True),
    'sckey': ('text', True),
    'sctkey': ('text', True),
    'secret': ('text', True),
    'webhook': ('text', True),
    'sign': ('text', True),
    'corpid': ('text', False),
    'corpsecret': ('text', True),
    'agentid': ('text', False),
    'userid': ('text', False),
    'user_id': ('text', False),
    'api_url': ('text', True),
    'endpoint': ('text', True),
    'user': ('text', False),
    'password': ('text', True),
    'host': ('text', False),
    'port': ('number', False),
    'ssl': ('boolean', False),
    'qq': ('text', False),
}

_EDITABLE_LISTS = {
    ('push', 'screenshot', 'targets'): {
        'provider': ('text', False),
        'target': ('text', False),
        'out': ('text', False),
    },
    ('push', 'screenshot', 'image_host'): {
        'provider': ('text', False),
        'token': ('text', True),
        'expiration': ('text', False),
    },
    ('push', 'push_channel_settings', 'channels'): _CHANNEL_FIELDS,
}

HIDDEN_FIELDS = frozenset({
    ('monitor', 'launch', 'cwd'),
    *(('push', 'templates', event, 'capture_screenshot')
      for event in _TRIGGERS),
})


@dataclass(frozen=True)
class FieldSpec:
    """单个可编辑字段的类型与敏感标记。"""

    kind: FieldKind
    secret: bool = False


@dataclass(frozen=True)
class ResolvedField:
    """解析后的字段引用；列表项同时带上列表路径与项内字段名。"""

    path: tuple[str, ...]
    kind: FieldKind
    secret: bool
    list_path: tuple[str, ...] | None = None
    item_field: str | None = None


def _build_specs(entries):
    return {name: FieldSpec(kind, secret) for name, (kind, secret) in entries.items()}


SCALAR_FIELDS = {
    path: FieldSpec(kind, secret)
    for path, (kind, secret) in _EDITABLE_SCALARS.items()
}

LIST_FIELDS = {
    path: _build_specs(entries) for path, entries in _EDITABLE_LISTS.items()
}


def _sensitive_keys():
    keys = [scalar_key(path)
            for path, spec in SCALAR_FIELDS.items() if spec.secret]
    for list_path, spec_map in LIST_FIELDS.items():
        for name, spec in spec_map.items():
            if spec.secret:
                keys.append(f'{list_key(list_path)}.{name}')
    return tuple(sorted(keys))


def scalar_key(path):
    """把标量字段路径转为呈现值键。

    Args:
        path: 真实配置路径。

    Returns:
        str: 点号连接的呈现值键。
    """
    return '.'.join(path)


def list_key(list_path):
    """把列表路径转为行集合键。

    Args:
        list_path: 列表的真实配置路径。

    Returns:
        str: 点号连接的列表键。
    """
    return '.'.join(list_path)


def item_key(list_path, item_id, name):
    """把列表项字段转为呈现值键。

    Args:
        list_path: 列表的真实配置路径。
        item_id: 会话内稳定行身份。
        name: 项内字段名。

    Returns:
        str: 形如 ``列表路径[item_id].字段名`` 的键。
    """
    return f'{list_key(list_path)}[{item_id}].{name}'


def present(value):
    """把配置值转为界面呈现值，数字统一为原始字符串。

    Args:
        value: 配置树中的值。

    Returns:
        str | bool: 文本或布尔呈现值；空值返回空字符串。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return ''


def resolve(path, item_id):
    """按白名单解析字段引用，未知或隐藏字段返回 None。

    Args:
        path: 前端提交的字段路径。
        item_id: 列表项的会话内身份；标量字段必须为 None。

    Returns:
        ResolvedField | None: 可编辑字段描述；不可编辑时为 None。
    """
    path = tuple(path)
    if item_id is None:
        if path in HIDDEN_FIELDS:
            return None
        spec = SCALAR_FIELDS.get(path)
        if spec is None:
            return None
        return ResolvedField(path, spec.kind, spec.secret)
    for list_path, spec_map in LIST_FIELDS.items():
        if len(path) != len(list_path) + 1:
            continue
        if path[:len(list_path)] != list_path:
            continue
        spec = spec_map.get(path[-1])
        if spec is None:
            return None
        return ResolvedField(
            path, spec.kind, spec.secret, list_path, path[-1])
    return None


SENSITIVE_KEYS = _sensitive_keys()
