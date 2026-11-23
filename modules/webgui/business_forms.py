#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""通知字段元数据与无副作用的模拟预览。"""

from collections.abc import Mapping
from dataclasses import dataclass

from onepush import get_notifier
from onepush.exceptions import NoSuchNotifierError

from modules.notification import _CHANNEL_AUTH_FIELDS
from modules.notification import _collect_template_fields
from modules.notification import _configured_screenshot_names
from modules.notification import _is_placeholder_root
from modules.notification import validate_template_fields
from modules.screenshot.targets import allocate_targets
from modules.utils import KNOWN_PROVIDERS
from modules.utils import parse_push_channels


_BASE_VALUES = {
    'host_name': '模拟主机',
    'current_time': '2000/01/01 12:00:00',
    'short_current_time': '12:00:00',
}
_EVENT_VALUES = {
    'on_end': {
        'process_name': '模拟程序.exe', 'process_pid': 1234,
        'process_run_time': '1m'},
    'on_timeout': {
        'process_name': '模拟程序.exe', 'process_pid': 1234,
        'process_run_time': '1m'},
    'on_wait_timeout': {
        'process_name': '模拟程序.exe', 'process_wait_time': '30s'},
    'on_external': {
        'process_name': '模拟程序.exe', 'process_pid': 1234,
        'external_program_name': '模拟程序.exe',
        'external_program_path': 'C:\\模拟\\程序.exe'},
}
_LABELS = {
    'password': '密码', 'host': '服务器', 'user': '用户',
    'token': '令牌', 'sckey': '推送密钥',
}
_EXCLUDED_FIELDS = frozenset({'title', 'content', 'msg', 'subject'})
_PREVIEW_PREFIX = '[模拟] '
_SCREENSHOT_PLACEHOLDER = '[模拟截图]'

_PUSH_MESSAGE = '通知模板结构无效'
_SCREENSHOT_MESSAGE = '截图配置结构无效'
_PREVIEW_MESSAGE = '通知模板变量或格式无效'


@dataclass(frozen=True)
class ProviderField:
    """已安装通道参数的最小表单描述。"""

    name: str
    required: bool
    secret: bool
    label: str


def _auth_name(name):
    """按通知发送侧规则归一化字段名，用于判定凭证字段。

    Args:
        name: OnePush 参数名。

    Returns:
        str: 去掉下划线与连字符的小写名称。
    """
    return name.lower().replace('_', '').replace('-', '')


def provider_fields(provider: str) -> tuple[ProviderField, ...]:
    """从已安装 OnePush 定义获取字段，未知通道不推测参数。

    Args:
        provider: 通道名。

    Returns:
        tuple[ProviderField, ...]: 必填与可选参数描述；未知通道为空元组。
    """
    if not isinstance(provider, str):
        return ()
    try:
        params = get_notifier(provider).params
    except NoSuchNotifierError:
        return ()
    return tuple(
        ProviderField(name, required, _auth_name(name) in _CHANNEL_AUTH_FIELDS,
                      _LABELS.get(name, name))
        for required, names in ((True, params['required']),
                                (False, params['optional']))
        for name in names if name not in _EXCLUDED_FIELDS)


def event_variables(template_key: str) -> dict[str, object]:
    """为选定事件提供固定的模拟值，不读取本机业务信息。

    Args:
        template_key: 事件模板键。

    Returns:
        dict[str, object]: 模拟变量副本。

    Raises:
        ValueError: 事件键未知。
    """
    if template_key not in _EVENT_VALUES:
        raise ValueError('未知通知事件')
    return {**_BASE_VALUES, **_EVENT_VALUES[template_key]}


def _mapping_section(value, message):
    """缺失节返回空映射，非映射节按结构异常拒绝。

    Args:
        value: 配置节点。
        message: 固定的结构异常文案。

    Returns:
        Mapping: 可用于后续读取的映射。

    Raises:
        ValueError: 节点存在但不是映射。
    """
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(message)
    return value


def _template_context(config: dict, template_key: str):
    """按发送流程的分配规则得到模板、模拟变量与截图输出名。

    Args:
        config: 配置草稿。
        template_key: 事件模板键。

    Returns:
        tuple: push 节、事件模板、模拟变量与已分配截图输出名。

    Raises:
        ValueError: 配置或模板结构非法。
    """
    if not isinstance(config, Mapping):
        raise ValueError(_PUSH_MESSAGE)
    push = _mapping_section(config.get('push'), _PUSH_MESSAGE)
    templates = _mapping_section(push.get('templates'), _PUSH_MESSAGE)
    template = _mapping_section(templates.get(template_key), _PUSH_MESSAGE)
    screenshot = push.get('screenshot')
    if screenshot is not None and not isinstance(screenshot, Mapping):
        raise ValueError(_SCREENSHOT_MESSAGE)
    section = screenshot if screenshot is not None else {}
    values = event_variables(template_key)
    names = _configured_screenshot_names(section, set(values))
    return push, template, values, names


def preview_template(config: dict, template_key: str) -> tuple[str, str]:
    """验证并渲染带模拟标记的标题及正文，不执行任何发送。

    Args:
        config: 配置草稿。
        template_key: 事件模板键。

    Returns:
        tuple[str, str]: 带 ``[模拟]`` 前缀的标题与正文。

    Raises:
        ValueError: 模板结构、变量或格式非法；消息不回显原文。
    """
    _, template, values, names = _template_context(config, template_key)
    title = template.get('title', '')
    content = template.get('content', '')
    if validate_template_fields(title, content, values, names):
        raise ValueError(_PREVIEW_MESSAGE)
    fields = _collect_template_fields(values, names, title, content)
    values.update({name: _SCREENSHOT_PLACEHOLDER for name in fields
                   if name not in values and _is_placeholder_root(name, names)})
    try:
        return (
            _PREVIEW_PREFIX + title.format(**values),
            _PREVIEW_PREFIX + content.format(**values),
        )
    except (ValueError, TypeError):
        raise ValueError(_PREVIEW_MESSAGE) from None


def screenshot_conditions(config: dict, template_key: str) -> dict[str, bool]:
    """分别说明截图事件开关、通道、有效引用和目标状态。

    Args:
        config: 配置草稿。
        template_key: 事件模板键。

    Returns:
        dict[str, bool]: enabled/channels/references/targets 四项条件。

    Raises:
        ValueError: 模板或截图节结构非法。
    """
    push, template, values, names = _template_context(config, template_key)
    title = template.get('title', '')
    content = template.get('content', '')
    fields = _collect_template_fields(values, names, title, content)
    section = push.get('screenshot')
    if section is not None and not isinstance(section, Mapping):
        raise ValueError(_SCREENSHOT_MESSAGE)
    section = section or {}
    targets, _ = allocate_targets(section.get('targets'), set(values))
    settings = push.get('push_channel_settings')
    channels = settings.get('channels') if isinstance(settings, Mapping) else None
    return {
        'enabled': (template.get('enable', True) is True
                    and template.get('capture_screenshot', True) is True),
        'channels': any(
            isinstance(channel, Mapping)
            and channel.get('provider') in KNOWN_PROVIDERS
            for channel in parse_push_channels(channels)),
        'references': fields is not None and not validate_template_fields(
            title, content, values, names) and any(
                name == 'screenshot' or name in names
                for name in fields if name not in values),
        'targets': any(target['error'] is None for target in targets),
    }
