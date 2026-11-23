#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""截图目标身份与事件模板引用的纯变换测试。"""

import copy

import pytest

from modules.webgui.target_order import delete_screenshot_target
from modules.webgui.target_order import move_screenshot_target


def _config(targets=None, content='{screenshot_1} / {screenshot_2}'):
    """构造保留非截图字段的配置草稿。

    Args:
        targets: 截图目标列表；None 时使用两个有效目标。
        content: 结束事件正文模板。

    Returns:
        dict: 含额外字段与图床配置的草稿。
    """
    return {'extra': {'hidden': 1}, 'push': {
        'screenshot': {
            'targets': targets or [
                {'provider': 'window', 'target': 'A'},
                {'provider': 'window', 'target': 'B'}],
            'image_host': [{'provider': 'catbox', 'token': 'secret'}],
        },
        'templates': {'on_end': {
            'title': '{{screenshot_1}} {screenshot_2}',
            'content': content,
            'extra': 4}},
    }}


def test_move_keeps_target_reference_identity():
    """移动整项目标并同时更新编号引用，不触碰转义或聚合变量。"""
    config = _config(content='{screenshot_1} / {screenshot_2} / {screenshot}')
    original = copy.deepcopy(config)

    updated = move_screenshot_target(config, 0, 1)

    assert updated['push']['screenshot']['targets'][0]['target'] == 'B'
    assert updated['push']['templates']['on_end']['content'] == (
        '{screenshot_2} / {screenshot_1} / {screenshot}')
    assert updated['push']['templates']['on_end']['title'] == (
        '{{screenshot_1}} {screenshot_1}')
    assert config == original
    assert updated['extra'] == config['extra']
    assert (updated['push']['screenshot']['image_host']
            == config['push']['screenshot']['image_host'])


def test_move_custom_output_follows_item():
    """自定义输出名随整项移动，存活目标按新位置重编号。"""
    config = _config([
        {'provider': 'window', 'target': 'A', 'out': 'custom'},
        {'provider': 'window', 'target': 'B'},
    ], content='{custom} {screenshot_2}')

    updated = move_screenshot_target(config, 0, 1)

    assert updated['push']['screenshot']['targets'][1]['out'] == 'custom'
    assert updated['push']['templates']['on_end']['content'] == (
        '{custom} {screenshot_1}')


def test_duplicate_output_blocks_reorder():
    """重复输出名的自动重命名不能猜测引用身份。"""
    config = _config([
        {'provider': 'window', 'target': 'A', 'out': 'same'},
        {'provider': 'window', 'target': 'B', 'out': 'same'},
    ])
    original = copy.deepcopy(config)

    with pytest.raises(ValueError):
        move_screenshot_target(config, 0, 1)

    assert config == original


def test_delete_removes_exact_reference_only():
    """删首项后只移除其精确占位符，存活目标重编号。"""
    config = _config(content='{screenshot_1} / {screenshot_2} / {screenshot}')

    updated = delete_screenshot_target(config, 0)

    assert updated['push']['templates']['on_end']['content'] == (
        ' / {screenshot_1} / {screenshot}')
    assert updated['push']['templates']['on_end']['title'] == (
        '{{screenshot_1}} {screenshot_1}')
    assert updated['push']['screenshot']['targets'][0]['target'] == 'B'
    assert config['push']['screenshot']['targets'][0]['target'] == 'A'


def test_delete_middle_target_maps_survivors_and_custom_out():
    """自定义输出名随整项保留，后继位置编号同步更新。"""
    config = _config([
        {'provider': 'window', 'target': 'A', 'out': 'custom'},
        {'provider': 'window', 'target': 'B'},
        {'provider': 'window', 'target': 'C'},
    ], content='{custom} {screenshot_2} {screenshot_3}')

    updated = delete_screenshot_target(config, 1)

    assert updated['push']['templates']['on_end']['content'] == (
        '{custom}  {screenshot_2}')
    assert updated['push']['screenshot']['targets'][0]['out'] == 'custom'


@pytest.mark.parametrize('content', ['{screenshot_9}', '{screenshot_1.attr}',
                                     '{screenshot_1!q}', '{'])
def test_invalid_reference_blocks_mutation(content):
    """悬空编号、字段访问、非法转换或格式错误一律拒绝且原样保留。"""
    config = _config(content=content)
    original = copy.deepcopy(config)

    with pytest.raises(ValueError):
        move_screenshot_target(config, 0, 1)
    with pytest.raises(ValueError):
        delete_screenshot_target(config, 0)

    assert config == original


@pytest.mark.parametrize('targets', [
    [{'provider': 'window', 'target': 'A', 'out': 'bad-name'},
     {'provider': 'window', 'target': 'B'}],
    [{'provider': 'window', 'target': 'A', 'out': 3},
     {'provider': 'window', 'target': 'B'}],
])
def test_invalid_outputs_block_without_partial_changes(targets):
    """非法输出名无法判定归属时拒绝事务。"""
    config = _config(targets)
    original = copy.deepcopy(config)

    with pytest.raises(ValueError):
        delete_screenshot_target(config, 0)

    assert config == original


@pytest.mark.parametrize('mutate', [
    lambda config: config.update({'push': None}),
    lambda config: config['push'].update({'templates': 'bad'}),
    lambda config: config['push']['templates'].update({'on_end': 'bad'}),
    lambda config: config['push'].update({'screenshot': 'bad'}),
])
def test_non_mapping_structure_raises_value_error(mutate):
    """push、模板或截图结构非映射时统一拒绝。"""
    config = _config()
    mutate(config)

    with pytest.raises(ValueError):
        move_screenshot_target(config, 0, 1)
    with pytest.raises(ValueError):
        delete_screenshot_target(config, 0)


@pytest.mark.parametrize(('index', 'offset'), [
    (0, 0), (0, 2), (0, -2), (-1, 1), (2, -1), ('0', 1), (0, '1'),
])
def test_move_rejects_invalid_index_and_offset(index, offset):
    """只允许列表内的相邻移动，非法参数不改变入参。"""
    config = _config()
    original = copy.deepcopy(config)

    with pytest.raises(ValueError):
        move_screenshot_target(config, index, offset)

    assert config == original


def test_delete_rejects_out_of_range_index():
    """越界删除被拒绝且不产生部分修改。"""
    config = _config()

    for index in (-1, 2, 3, '0', None):
        with pytest.raises(ValueError):
            delete_screenshot_target(config, index)

    assert config == _config()


def test_missing_templates_allows_target_reorder():
    """未配置 templates 等同于空模板，不影响目标重排。"""
    config = _config()
    config['push'].pop('templates')

    updated = move_screenshot_target(config, 0, 1)

    assert updated['push']['screenshot']['targets'][0]['target'] == 'B'


def test_result_is_deep_copy():
    """返回对象与入参完全隔离，未涉及字段逐值相等。"""
    config = _config()
    original = copy.deepcopy(config)

    updated = move_screenshot_target(config, 0, 1)
    updated['push']['screenshot']['targets'][0]['target'] = 'changed'
    updated['extra']['hidden'] = 2

    assert config == original
    assert config['extra']['hidden'] == 1
    assert updated['push']['templates']['on_end']['extra'] == 4
    assert delete_screenshot_target(config, 0) is not config
