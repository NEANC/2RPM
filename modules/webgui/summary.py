#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""不依赖页面控件的安全摘要与事件截图条件。"""

from collections.abc import Mapping
from pathlib import Path

from modules.monitor_target import resolve_monitor_target
from modules.webgui.business_forms import screenshot_conditions


EVENTS = (
    ('on_end', '目标结束'),
    ('on_timeout', '运行超时'),
    ('on_wait_timeout', '等待启动超时'),
    ('on_external', '外部程序执行通知'),
)
EVENT_TITLES = dict(EVENTS)
EXTERNAL_KEYS = ('on_end', 'on_timeout', 'on_wait_timeout')
CONDITIONS = (
    ('enabled', '事件或事件截图未启用'),
    ('channels', '未配置已知推送通道'),
    ('references', '消息缺少有效截图变量引用'),
    ('targets', '未配置有效截图目标'),
)

UNSAVED_TEXT = '未保存的新配置'
MISSING = object()
INVALID = object()


def _lookup(config, path):
    """沿路径读取草稿；缺失返回 MISSING，中间节点类型异常返回 INVALID。

    Args:
        config: 配置草稿。
        path: 路径键序列。

    Returns:
        object: 读取到的节点、MISSING 或 INVALID。
    """
    node = config
    for key in path:
        if not isinstance(node, Mapping):
            return INVALID
        if key not in node:
            return MISSING
        node = node[key]
    return node


def _text_state(value):
    """把缺失、合法文本与损坏结构区分为未配置、已配置和待校验。

    Args:
        value: 配置节点。

    Returns:
        str: 已配置、未配置或待校验。
    """
    if value is MISSING:
        return '未配置'
    if isinstance(value, str):
        return '已配置' if value.strip() else '未配置'
    return '待校验'


def _mode_state(value):
    """运行方式缺失显示未选择，未知值或损坏结构显示待校验。

    Args:
        value: monitor.mode 节点。

    Returns:
        str: 等待目标运行、主动启动并监视、未选择或待校验。
    """
    if value is MISSING:
        return '未选择'
    if isinstance(value, str):
        return {'watch': '等待目标运行',
                'launch': '主动启动并监视'}.get(value, '待校验')
    return '待校验'


def _count(items):
    """统计有效列表项，非列表返回无计数并标注被跳过的无效项。

    Args:
        items: 列表节点。

    Returns:
        tuple[int | None, bool]: 有效映射数量与是否存在无效项。
    """
    if not isinstance(items, list):
        return None, False
    valid = sum(isinstance(item, Mapping) for item in items)
    return valid, valid != len(items)


def _list_state(value):
    """区分缺失列表、损坏结构与有效列表。

    Args:
        value: 列表节点。

    Returns:
        tuple[int | None, bool]: 计数与无效项标记。
    """
    if value is MISSING:
        return 0, False
    return _count(value)


def _event_status(event):
    """按事件映射的启用布尔返回配置状态。

    Args:
        event: 事件模板节点。

    Returns:
        str: 启用、关闭、未配置或待校验。
    """
    if event is MISSING:
        return '未配置'
    if not isinstance(event, Mapping):
        return '待校验'
    enable = event.get('enable', MISSING)
    if enable is MISSING:
        return '未配置'
    if enable is True:
        return '启用'
    if enable is False:
        return '关闭'
    return '待校验'


def _capture_state(config, template_key, event, templates):
    """计算事件截图条件与全部未满足原因。

    Args:
        config: 配置草稿。
        template_key: 事件模板键。
        event: 事件模板节点。
        templates: 事件模板映射节点。

    Returns:
        tuple[str, list[str]]: 条件状态与固定顺序的未满足原因。
    """
    if not isinstance(templates, Mapping) or not isinstance(event, Mapping):
        return '待校验', []
    try:
        conditions = screenshot_conditions(config, template_key)
    except (KeyError, TypeError, ValueError):
        return '待校验', []
    reasons = [label for name, label in CONDITIONS if not conditions[name]]
    return ('条件未满足' if reasons else '条件满足'), reasons


def _event_entry(config, template_key, templates):
    """构造单个通知事件的安全摘要项。

    Args:
        config: 配置草稿。
        template_key: 事件模板键。
        templates: 事件模板映射节点。

    Returns:
        dict: key、标题、状态、截图状态与原因。
    """
    title = EVENT_TITLES[template_key]
    if templates is MISSING:
        event = MISSING
    elif not isinstance(templates, Mapping):
        event = INVALID
    else:
        event = templates.get(template_key, MISSING)
    capture, reasons = _capture_state(config, template_key, event, templates)
    return {
        'key': template_key,
        'title': title,
        'state': _event_status(event),
        'capture': capture,
        'reasons': reasons,
    }


def _external_entries(config):
    """按固定顺序构造外部程序的安全摘要项。

    Args:
        config: 配置草稿。

    Returns:
        list[dict]: 每项仅含 key、标题与状态。
    """
    external = _lookup(config, ('external',))
    entries = []
    for key in EXTERNAL_KEYS:
        if external is MISSING:
            state = '未配置'
        elif not isinstance(external, Mapping):
            state = '待校验'
        else:
            state = _text_state(external.get(key, MISSING))
        entries.append({
            'key': key, 'title': EVENT_TITLES[key], 'state': state})
    return entries


def _path_summary(document_path, program):
    """按程序目录判断配置路径的展示形式。

    Args:
        document_path: 当前文档路径；未保存时为 None。
        program: 已解析的程序目录。

    Returns:
        dict: text、full 与 saved。
    """
    if document_path is None:
        return {'text': UNSAVED_TEXT, 'full': '', 'saved': False}
    try:
        resolved = Path(document_path).resolve()
    except (OSError, ValueError, TypeError):
        text = str(document_path)
        return {'text': text, 'full': text, 'saved': True}
    try:
        text = str(resolved.relative_to(program))
    except ValueError:
        text = str(resolved)
    return {'text': text, 'full': str(resolved), 'saved': True}


def _config_dir(document_path, program):
    """按文档路径决定目标分类基准目录。

    Args:
        document_path: 当前文档路径；未保存时为 None。
        program: 已解析的程序目录。

    Returns:
        Path: 配置文件所在目录或程序目录。
    """
    if document_path is None:
        return program
    try:
        return Path(document_path).resolve().parent
    except (OSError, ValueError, TypeError):
        return program


def _monitor_kind(mode, target, config_dir):
    """把监视目标分类为文件、计划任务、进程或未知。

    Args:
        mode: monitor.mode 节点。
        target: monitor.target 节点。
        config_dir: 目标解析基准目录。

    Returns:
        str: file、task、process 或 unknown。
    """
    if not isinstance(mode, str) or not isinstance(target, str):
        return 'unknown'
    try:
        kind = resolve_monitor_target(
            mode, target, str(config_dir)).kind
    except (ValueError, TypeError):
        return 'unknown'
    return kind if kind in ('file', 'task', 'process') else 'unknown'


def build_summary(config: dict, document_path, program_dir) -> dict:
    """仅返回安全状态，不包含目标值、凭证及未知原文。

    Args:
        config: 配置草稿。
        document_path: 当前文档路径；None 表示未保存的新配置。
        program_dir: 程序目录，用于判断相对路径展示。

    Returns:
        dict: 路径、监视、列表、事件、外部程序与计数的固定结构。
    """
    config = config if isinstance(config, Mapping) else {}
    program = Path(program_dir).resolve()
    mode_value = _lookup(config, ('monitor', 'mode'))
    target = _lookup(config, ('monitor', 'target'))
    wait = _lookup(config, ('monitor', 'common', 'max_wait'))
    channel_value = _lookup(
        config, ('push', 'push_channel_settings', 'channels'))
    target_value = _lookup(config, ('push', 'screenshot', 'targets'))
    templates = _lookup(config, ('push', 'templates'))
    channel_count, channel_invalid = _list_state(channel_value)
    target_count, target_invalid = _list_state(target_value)
    events = [
        _event_entry(config, key, templates)
        for key, _title in EVENTS]
    external = _external_entries(config)
    target_dir = _config_dir(document_path, program)
    return {
        'path': _path_summary(document_path, program),
        'monitor': {
            'mode': _mode_state(mode_value),
            'kind': _monitor_kind(mode_value, target, target_dir),
            'target': _text_state(target),
            'max_wait': _text_state(wait),
        },
        'channels': {'count': channel_count, 'invalid': channel_invalid},
        'targets': {'count': target_count, 'invalid': target_invalid},
        'events': events,
        'external': external,
        'counts': {
            'channels': channel_count,
            'targets': target_count,
            'enabled_events': sum(
                event['state'] == '启用' for event in events),
            'capture_satisfied': sum(
                event['capture'] == '条件满足' for event in events),
            'external_configured': sum(
                item['state'] == '已配置' for item in external),
        },
    }
