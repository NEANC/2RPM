#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""显式可编辑字段表、稳定行身份与呈现值规则。

呈现值键规则：
- 标量字段使用点号连接的真实配置路径，例如 ``log.max_log_files``。
- 列表项字段使用 ``列表路径[item_id].字段名``，例如
  ``push.push_channel_settings.channels[abc123].token``。
- 空值呈现为 ``None``，与布尔 ``False`` 明确区分。
"""

from dataclasses import dataclass
from typing import Literal

from modules.utils import CHANNEL_KEY_ALIASES
from modules.utils import all_providers
from modules.utils import get_provider_param_order


FieldKind = Literal['text', 'number', 'boolean']

CHANNEL_LIST_PATH = ('push', 'push_channel_settings', 'channels')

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
}

LIST_PATHS = (*_EDITABLE_LISTS, CHANNEL_LIST_PATH)

HIDDEN_FIELDS = frozenset({
    ('monitor', 'launch', 'cwd'),
    *(('push', 'templates', event, 'capture_screenshot')
      for event in _TRIGGERS),
})

_CHANNEL_PARAM_NAMES = {
    str(provider).strip().lower(): frozenset(get_provider_param_order(provider))
    for provider in all_providers()
}

_CHANNEL_KINDS = {'port': 'number', 'ssl': 'boolean'}

CHANNEL_SECRET_PARAMS = frozenset({
    'apikey',
    'corpsecret',
    'device_key',
    'device_keys',
    'key',
    'password',
    'pushkey',
    'sckey',
    'sctkey',
    'secret',
    'sign',
    'token',
    'webhook',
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
    return {name: FieldSpec(kind, secret)
            for name, (kind, secret) in entries.items()}


SCALAR_FIELDS = {
    path: FieldSpec(kind, secret)
    for path, (kind, secret) in _EDITABLE_SCALARS.items()
}

LIST_FIELDS = {
    path: _build_specs(entries) for path, entries in _EDITABLE_LISTS.items()
}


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


def channel_fields(provider):
    """按 OnePush 声明返回渠道允许编辑的参数名，不含 provider。

    Args:
        provider: 渠道名称。

    Returns:
        frozenset: 该渠道声明参数与有效别名键的集合；未知渠道为空。
    """
    if not isinstance(provider, str):
        return frozenset()
    name = provider.strip().lower()
    params = _CHANNEL_PARAM_NAMES.get(name)
    if not params:
        return frozenset()
    allowed = set(params)
    for alias, target in CHANNEL_KEY_ALIASES.get(name, {}).items():
        if target in params:
            allowed.add(alias)
    return frozenset(allowed)


def _channel_spec(name):
    return FieldSpec(
        _CHANNEL_KINDS.get(name, 'text'), name in CHANNEL_SECRET_PARAMS)


def item_fields(list_path, provider=None):
    """返回列表项可呈现的字段名与类型。

    Args:
        list_path: 列表的真实配置路径。
        provider: 推送通道名称；仅通道列表使用。

    Returns:
        dict: 字段名到 FieldSpec 的映射。
    """
    list_path = tuple(list_path)
    if list_path == CHANNEL_LIST_PATH:
        specs = {'provider': FieldSpec('text')}
        for name in channel_fields(provider):
            specs[name] = _channel_spec(name)
        return specs
    return dict(LIST_FIELDS.get(list_path, {}))


def list_path_for(path):
    """返回字段路径所属的已登记列表路径。

    Args:
        path: 前端提交的字段路径。

    Returns:
        tuple[str, ...] | None: 列表路径；不属于列表项时为 None。
    """
    path = tuple(path)
    for list_path in LIST_PATHS:
        if len(path) == len(list_path) + 1 and path[:len(list_path)] == list_path:
            return list_path
    return None


def present(value):
    """把配置值转为界面呈现值，数字统一为原始字符串。

    Args:
        value: 配置树中的值。

    Returns:
        str | bool | None: 文本、布尔或空值；空值保留 None 以区分 False。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return ''


def resolve(path, item_id, provider=None):
    """按白名单解析字段引用，未知或隐藏字段返回 None。

    Args:
        path: 前端提交的字段路径。
        item_id: 列表项的会话内身份；标量字段必须为 None。
        provider: 通道列表项的当前渠道名，用于参数声明校验。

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

    list_path = list_path_for(path)
    if list_path is None:
        return None
    name = path[-1]
    if list_path == CHANNEL_LIST_PATH:
        if name == 'provider':
            return ResolvedField(path, 'text', False, list_path, name)
        if name not in channel_fields(provider):
            return None
        spec = _channel_spec(name)
        return ResolvedField(path, spec.kind, spec.secret, list_path, name)
    spec = LIST_FIELDS[list_path].get(name)
    if spec is None:
        return None
    return ResolvedField(path, spec.kind, spec.secret, list_path, name)


def _sensitive_keys():
    keys = [scalar_key(path)
            for path, spec in SCALAR_FIELDS.items() if spec.secret]
    for list_path, spec_map in LIST_FIELDS.items():
        keys.extend(f'{list_key(list_path)}.{name}'
                    for name, spec in spec_map.items() if spec.secret)
    channel_secrets = set()
    for provider in _CHANNEL_PARAM_NAMES:
        channel_secrets |= channel_fields(provider) & CHANNEL_SECRET_PARAMS
    keys.extend(f'{list_key(CHANNEL_LIST_PATH)}.{name}'
                for name in channel_secrets)
    return tuple(sorted(set(keys)))


SENSITIVE_KEYS = _sensitive_keys()
