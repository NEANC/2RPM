#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""页面命令的纯元数据、页面映射与无副作用预览组装。"""

from collections.abc import Mapping

from modules.notification import _RESERVED_VARIABLES
from modules.screenshot.targets import allocate_targets
from modules.webgui import fields
from modules.webgui.business_forms import preview_template
from modules.webgui.business_forms import provider_fields
from modules.webgui.business_forms import screenshot_conditions


PAGES = (
    'home',
    'monitor',
    'screenshot',
    'push',
    'external',
    'logs',
    'settings',
)

CHANNEL_PROVIDERS = (
    'bark',
    'discord',
    'telegram',
    'serverchan',
    'serverchanturbo',
    'wechatworkapp',
    'wechatworkbot',
    'pushplus',
    'gocqhttp',
    'qmsg',
    'dingtalk',
    'lark',
    'smtp',
)
CHANNEL_LABELS = {
    'bark': 'Bark',
    'discord': 'Discord',
    'telegram': 'Telegram',
    'serverchan': 'Server酱',
    'serverchanturbo': 'Server酱 Turbo',
    'wechatworkapp': '企业微信应用',
    'wechatworkbot': '企业微信机器人',
    'pushplus': 'PushPlus',
    'gocqhttp': 'go-cqhttp',
    'qmsg': 'Qmsg',
    'dingtalk': '钉钉',
    'lark': '飞书',
    'smtp': 'SMTP 邮件',
}

IMAGE_HOST_PROVIDERS = ('wmimg', 'beeimg', 'beeimg_cn', 'superbed', 'boltp')

LIST_PATHS = {
    'targets': ('push', 'screenshot', 'targets'),
    'image_host': ('push', 'screenshot', 'image_host'),
    'channels': fields.CHANNEL_LIST_PATH,
}

PREVIEW_ERROR = '预览失败，请检查消息模板或截图配置。'

_CONDITIONS = ('enabled', 'channels', 'references', 'targets')

_COMMON_VARIABLES = (
    ('host_name', '主机名称'),
    ('current_time', '当前时间'),
    ('short_current_time', '短当前时间'),
)
_EVENT_VARIABLE_ENTRIES = {
    'on_end': _COMMON_VARIABLES + (
        ('process_name', '进程名称'),
        ('process_pid', '进程 PID'),
        ('process_run_time', '已运行时长'),
    ),
    'on_timeout': _COMMON_VARIABLES + (
        ('process_name', '进程名称'),
        ('process_pid', '进程 PID'),
        ('process_run_time', '已运行时长'),
    ),
    'on_wait_timeout': _COMMON_VARIABLES + (
        ('process_name', '进程名称'),
        ('process_wait_time', '已等待时长'),
    ),
    'on_external': _COMMON_VARIABLES + (
        ('process_name', '进程名称'),
        ('process_pid', '进程 PID'),
        ('external_program_name', '外部程序名称'),
        ('external_program_path', '外部程序路径'),
    ),
}


def page_for_path(path):
    """把配置路径映射到承担该字段的页面。

    Args:
        path: 配置路径，可包含列表下标。

    Returns:
        str: home、monitor、screenshot、push、external、logs 或 settings。
    """
    path = tuple(path)
    if path[:3] == ('monitor', 'common', 'timeout_threshold'):
        return 'external'
    if path[:1] == ('monitor',):
        return 'monitor'
    if path[:2] == ('push', 'screenshot'):
        return 'screenshot'
    if path[:2] in (('push', 'templates'),
                    ('push', 'push_channel_settings'),
                    ('push', 'retry')):
        return 'push'
    if path[:1] == ('external',):
        return 'external'
    if path[:1] == ('log',):
        return 'logs'
    return 'home'


def field_hidden(path):
    """判断字段是否只保留在 YAML 中而不在页面渲染控件。

    Args:
        path: 配置路径。

    Returns:
        bool: cwd 与 capture_screenshot 为 True。
    """
    path = tuple(path)
    if path == ('monitor', 'launch', 'cwd'):
        return True
    return (len(path) == 4 and path[:2] == ('push', 'templates')
            and path[3] == 'capture_screenshot')


def item_id_for_path(path, rows):
    """把含列表下标的诊断路径映射到会话稳定身份。

    Args:
        path: 诊断路径，可包含列表下标。
        rows: 列表键到稳定身份元组的映射。

    Returns:
        str | None: 稳定身份；路径不含列表下标或无法映射时为 None。
    """
    path = tuple(path)
    for index, segment in enumerate(path):
        if type(segment) is not int:
            continue
        ids = rows.get(fields.list_key(path[:index]))
        if not isinstance(ids, (list, tuple)):
            continue
        if 0 <= segment < len(ids):
            return ids[segment]
        return None
    return None


def channel_catalog():
    """按固定顺序生成 13 类推送通道的字段目录。

    Returns:
        list[dict]: 每项含 provider、中文 label 与字段描述。
    """
    catalog = []
    for provider in CHANNEL_PROVIDERS:
        catalog.append({
            'provider': provider,
            'label': CHANNEL_LABELS[provider],
            'fields': [
                {'name': field.name, 'required': field.required,
                 'secret': field.secret, 'label': field.label}
                for field in provider_fields(provider)],
        })
    return catalog


def event_variable_catalog():
    """生成四个通知事件可用变量的中文说明。

    Returns:
        dict[str, list[dict]]: 事件键到变量项列表。
    """
    return {
        event: [{'name': name, 'label': label} for name, label in entries]
        for event, entries in _EVENT_VARIABLE_ENTRIES.items()
    }


def screenshot_variable_catalog(config):
    """列出聚合截图变量与当前草稿分配出的目标变量。

    Args:
        config: 配置草稿。

    Returns:
        list[dict]: 变量项；结构异常时为空列表，不抛异常。
    """
    try:
        push = config.get('push') if isinstance(config, Mapping) else None
        section = push.get('screenshot') if isinstance(push, Mapping) else None
        raw = section.get('targets') if isinstance(section, Mapping) else None
        targets, _warnings = allocate_targets(raw, _RESERVED_VARIABLES)
    except (KeyError, TypeError, ValueError):
        return []
    entries = [{'name': 'screenshot', 'label': '全部截图'}]
    for index, item in enumerate(targets, 1):
        output = item.get('out')
        if isinstance(output, str) and output:
            entries.append({'name': output, 'label': f'截图 {index}'})
    return entries


def preference_view(theme, auto_save, allow_prerelease=False):
    """把会话偏好转换为只含深色或浅色的页面数据。

    Args:
        theme: 会话偏好中的主题。
        auto_save: 自动保存开关。
        allow_prerelease: 是否允许预发布更新候选。

    Returns:
        dict: theme 仅为 dark/light，auto_save 与 allow_prerelease 为布尔值。
    """
    return {
        'theme': 'light' if theme == 'light' else 'dark',
        'auto_save': auto_save is True,
        'allow_prerelease': allow_prerelease is True,
    }


def default_item(list_name, provider=None):
    """返回列表新增项的默认结构。

    Args:
        list_name: targets、image_host 或 channels。
        provider: 图床或通道名；其余列表忽略。

    Returns:
        dict: 新增项。

    Raises:
        ValueError: 列表名未知或通道名不在支持范围。
    """
    if list_name == 'targets':
        return {'provider': 'window', 'target': ''}
    if list_name == 'image_host':
        return {'provider': provider or 'beeimg', 'token': ''}
    if list_name == 'channels':
        if provider not in CHANNEL_PROVIDERS:
            raise ValueError('未知推送通道')
        return {'provider': provider}
    raise ValueError('未知列表')


def preview_payload(config, template_key):
    """渲染不发送的模拟预览，并给出安全错误文案。

    Args:
        config: 配置草稿。
        template_key: 事件模板键。

    Returns:
        dict: template_key、标题、正文、截图条件与错误文案。
    """
    try:
        title, content = preview_template(config, template_key)
        conditions = screenshot_conditions(config, template_key)
    except (KeyError, TypeError, ValueError):
        return {
            'template_key': template_key,
            'title': '',
            'content': '',
            'conditions': {name: False for name in _CONDITIONS},
            'error': PREVIEW_ERROR,
        }
    return {
        'template_key': template_key,
        'title': title,
        'content': content,
        'conditions': {name: conditions[name] for name in _CONDITIONS},
        'error': '',
    }
