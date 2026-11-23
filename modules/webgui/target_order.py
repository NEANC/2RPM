#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""在单次纯变换中维护截图目标身份及事件模板引用。"""

import copy
import re
from collections.abc import Mapping
from string import Formatter

from modules.notification import _RESERVED_VARIABLES
from modules.screenshot.targets import allocate_targets


_FIELD = re.compile(r'\{\{|\}\}|\{([^{}]*)\}')
_SCREENSHOT_NAME = re.compile(r'screenshot_[0-9]+')

_TEMPLATE_MESSAGE = '消息模板结构无效，无法安全更新引用'
_SCREENSHOT_MESSAGE = '截图目标列表结构无效，无法安全更新'
_NAMES_MESSAGE = '截图输出名重复、无效或与保留变量冲突，无法安全更新消息引用'
_FORMAT_MESSAGE = '消息模板格式无效，无法安全更新引用'
_COMPLEX_MESSAGE = '消息模板含嵌套字段，无法安全更新引用'
_FIELD_ACCESS_MESSAGE = '截图变量使用复杂格式，无法安全更新引用'
_UNKNOWN_MESSAGE = '消息引用了未配置的截图编号，无法安全更新'
_UNPARSED_MESSAGE = '消息模板包含无法解析的引用，无法安全更新'
_TEXT_MESSAGE = '消息模板不是文本，无法安全更新引用'
_RANGE_MESSAGE = '截图目标序号超出范围'
_BOUNDARY_MESSAGE = '截图目标不能越过列表边界'
_OFFSET_MESSAGE = '只允许相邻目标交换位置'


def _names(targets):
    """按发送端分配规则取得各目标的唯一无歧义输出名。

    Args:
        targets: 截图目标列表。

    Returns:
        list[str]: 按原顺序排列的输出名。

    Raises:
        ValueError: 输出名重复、非法或与保留变量冲突。
    """
    allocated, warnings = allocate_targets(targets, _RESERVED_VARIABLES)
    if warnings or len(allocated) != len(targets):
        raise ValueError(_NAMES_MESSAGE)
    return [item['out'] for item in allocated]


def _rewrite(text, replacements):
    """同时替换精确引用，转义花括号和其他文本保持原样。

    Args:
        text: 事件模板文本。
        replacements: 旧输出名到新输出名的映射；None 表示删除。

    Returns:
        str: 重写后的模板。

    Raises:
        ValueError: 模板不是文本、格式非法或引用无法安全判定。
    """
    if not isinstance(text, str):
        raise ValueError(_TEXT_MESSAGE)
    try:
        list(Formatter().parse(text))
    except ValueError as exc:
        raise ValueError(_FORMAT_MESSAGE) from exc

    def replace(match):
        """按一次匹配的原始字段身份生成替换，避免连锁改名。

        Args:
            match: 正则匹配对象。

        Returns:
            str: 替换文本或原始匹配。

        Raises:
            ValueError: 字段为嵌套、复杂格式或未知编号。
        """
        field = match.group(1)
        if field is None:
            return match.group()
        if '{' in field or '}' in field:
            raise ValueError(_COMPLEX_MESSAGE)
        if field in replacements:
            name = replacements[field]
            return '{' + name + '}' if name is not None else ''
        root = re.split(r'[.\[!:]', field, 1)[0]
        if root in replacements and field != root:
            raise ValueError(_FIELD_ACCESS_MESSAGE)
        if _SCREENSHOT_NAME.fullmatch(root) and root not in replacements:
            raise ValueError(_UNKNOWN_MESSAGE)
        return match.group()

    result = _FIELD.sub(replace, text)
    if '{' in _FIELD.sub('', text) or '}' in _FIELD.sub('', text):
        raise ValueError(_UNPARSED_MESSAGE)
    return result


def _validated_copy(config):
    """验证配置结构并返回可修改的深复制、目标列表与模板。

    Args:
        config: 配置草稿。

    Returns:
        tuple: 深复制配置、截图目标列表与事件模板映射。

    Raises:
        ValueError: push、截图节或事件模板结构非法。
    """
    if not isinstance(config, Mapping):
        raise ValueError(_TEMPLATE_MESSAGE)
    push = config.get('push')
    if not isinstance(push, Mapping):
        raise ValueError(_TEMPLATE_MESSAGE)
    screenshot = push.get('screenshot')
    if not isinstance(screenshot, Mapping):
        raise ValueError(_SCREENSHOT_MESSAGE)
    targets = screenshot.get('targets')
    if not isinstance(targets, list):
        raise ValueError(_SCREENSHOT_MESSAGE)
    templates = push.get('templates', {})
    if not isinstance(templates, Mapping) or not all(
            isinstance(template, Mapping) for template in templates.values()):
        raise ValueError(_TEMPLATE_MESSAGE)
    updated = copy.deepcopy(config)
    return (updated, updated['push']['screenshot']['targets'],
            updated['push'].get('templates', {}))


def _apply_templates(templates, replacements):
    """按原字段身份重写所有事件模板的标题与正文。

    Args:
        templates: 事件模板映射。
        replacements: 输出名映射。
    """
    for template in templates.values():
        for key in ('title', 'content'):
            if key in template:
                template[key] = _rewrite(template[key], replacements)


def _transform(config, index, destination=None):
    """深复制配置，先验证双向映射再更新目标和模板。

    Args:
        config: 配置草稿。
        index: 需要移动或删除的目标序号。
        destination: 目标的新位置；None 表示删除。

    Returns:
        dict: 更新后的独立配置副本。

    Raises:
        ValueError: 结构、序号或模板引用无法安全更新。
    """
    updated, targets, templates = _validated_copy(config)
    if not isinstance(index, int) or not 0 <= index < len(targets):
        raise ValueError(_RANGE_MESSAGE)
    if destination is not None and not 0 <= destination < len(targets):
        raise ValueError(_BOUNDARY_MESSAGE)
    before = _names(targets)
    identities = list(range(len(targets)))
    item = targets.pop(index)
    identities.pop(index)
    if destination is not None:
        targets.insert(destination, item)
        identities.insert(destination, index)
    after = _names(targets)
    replacements = {name: None for name in before}
    for identity, new_name in zip(identities, after):
        replacements[before[identity]] = new_name
    _apply_templates(templates, replacements)
    return updated


def move_screenshot_target(config: dict, index: int, offset: int) -> dict:
    """仅按相邻偏移移动整项截图目标并维护模板身份。

    Args:
        config: 配置草稿。
        index: 需要移动的目标序号。
        offset: 仅允许 -1 或 1。

    Returns:
        dict: 更新后的独立配置副本。

    Raises:
        ValueError: 偏移、序号或引用无法安全更新。
    """
    if not isinstance(offset, int) or offset not in (-1, 1):
        raise ValueError(_OFFSET_MESSAGE)
    if not isinstance(index, int):
        raise ValueError(_RANGE_MESSAGE)
    return _transform(config, index, index + offset)


def delete_screenshot_target(config: dict, index: int) -> dict:
    """删除目标及其精确引用，重新编号存活目标的引用。

    Args:
        config: 配置草稿。
        index: 需要删除的目标序号。

    Returns:
        dict: 更新后的独立配置副本。

    Raises:
        ValueError: 序号或引用无法安全更新。
    """
    return _transform(config, index)
