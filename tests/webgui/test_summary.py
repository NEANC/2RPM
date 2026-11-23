#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""主页安全摘要的结构、计数与脱敏测试。"""

from pathlib import Path

import pytest

from modules.config import get_default_config
from modules.webgui.summary import build_summary

EVENT_KEYS = ('on_end', 'on_timeout', 'on_wait_timeout', 'on_external')
EVENT_TITLES = ('目标结束', '运行超时', '等待启动超时', '外部程序执行通知')
EXTERNAL_KEYS = ('on_end', 'on_timeout', 'on_wait_timeout')
REASON_ORDER = (
    '事件或事件截图未启用',
    '未配置已知推送通道',
    '消息缺少有效截图变量引用',
    '未配置有效截图目标',
)


def _default():
    """返回可独立修改的默认配置草稿。

    Returns:
        dict: 新建配置结构。
    """
    return get_default_config(for_file_creation=True)


def test_summary_redacts_draft_targets_and_credentials(tmp_path):
    """草稿目标与凭证不出现在摘要中。"""
    config = _default()
    config['monitor']['target'] = 'C:/private/秘密程序.exe'
    config['push']['push_channel_settings']['channels'] = [
        {'provider': 'serverchan', 'sckey': 'private-token'}]

    result = build_summary(config, None, tmp_path)

    assert result['monitor']['target'] == '已配置'
    assert result['channels'] == {'count': 1, 'invalid': False}
    text = repr(result)
    assert '秘密程序' not in text
    assert 'private-token' not in text


def test_path_display_relative_full_and_unsaved(tmp_path):
    """配置路径区分程序目录内外的相对路径与未保存新配置。"""
    program = tmp_path / 'program'
    inside = program / 'configs' / 'a.yaml'
    inside.parent.mkdir(parents=True)
    inside.write_text('{}\n', encoding='utf-8')
    sibling = tmp_path / 'program-other' / 'b.yaml'
    sibling.parent.mkdir()
    sibling.write_text('{}\n', encoding='utf-8')

    saved = build_summary({}, inside, program)['path']

    assert saved == {
        'text': str(Path('configs') / 'a.yaml'),
        'full': str(inside.resolve()),
        'saved': True,
    }
    assert build_summary({}, None, program)['path'] == {
        'text': '未保存的新配置', 'full': '', 'saved': False}
    outside = build_summary({}, sibling, program)['path']
    assert outside['text'] == str(sibling.resolve())
    assert outside['full'] == str(sibling.resolve())
    assert outside['saved'] is True


def test_path_with_invalid_characters_does_not_crash(tmp_path):
    """无法解析的路径回退为原文本，不抛异常。"""
    result = build_summary({}, 'bad\x00name.yaml', tmp_path)['path']

    assert result == {
        'text': 'bad\x00name.yaml',
        'full': 'bad\x00name.yaml',
        'saved': True,
    }


def test_all_unmet_conditions_are_listed_in_fixed_order(tmp_path):
    """全部未满足原因逐项列出，已满足事件不列任何原因。"""
    config = _default()
    for key in EVENT_KEYS:
        config['push']['templates'][key]['capture_screenshot'] = False
        config['push']['templates'][key]['content'] = '没有变量'
    config['push']['push_channel_settings']['channels'] = []
    config['push']['screenshot']['targets'] = []

    events = build_summary(config, None, tmp_path)['events']

    for event in events:
        assert event['capture'] == '条件未满足'
        assert event['reasons'] == list(REASON_ORDER)

    satisfied = _default()
    satisfied['push']['templates']['on_end'].update(
        enable=True, capture_screenshot=True, content='{screenshot_1}')
    satisfied['push']['screenshot']['targets'] = [
        {'provider': 'window', 'target': 'demo'}]
    end = build_summary(satisfied, None, tmp_path)['events'][0]

    assert end == {
        'key': 'on_end', 'title': '目标结束', 'state': '启用',
        'capture': '条件满足', 'reasons': [],
    }


def test_empty_config_distinguishes_missing_and_zero(tmp_path):
    """空配置区分未选择、未配置与 0，且事件不列原因。"""
    result = build_summary({}, None, tmp_path)

    assert result['monitor'] == {
        'mode': '未选择', 'kind': 'unknown', 'target': '未配置',
        'max_wait': '未配置'}
    assert result['channels'] == {'count': 0, 'invalid': False}
    assert result['targets'] == {'count': 0, 'invalid': False}
    assert all(event['state'] == '未配置' for event in result['events'])
    assert all(event['capture'] == '待校验' for event in result['events'])
    assert all(event['reasons'] == [] for event in result['events'])
    assert all(item['state'] == '未配置' for item in result['external'])
    assert result['counts'] == {
        'channels': 0, 'targets': 0, 'enabled_events': 0,
        'capture_satisfied': 0, 'external_configured': 0,
    }


def test_broken_structure_shows_unverified(tmp_path):
    """损坏的监视、推送与外部程序结构显示待校验而不崩溃。"""
    config = {
        'monitor': {'mode': ['watch'], 'target': []},
        'push': 'broken',
        'external': 'broken',
    }

    result = build_summary(config, None, tmp_path)

    assert result['monitor']['mode'] == '待校验'
    assert result['monitor']['target'] == '待校验'
    assert result['channels'] == {'count': None, 'invalid': False}
    assert result['targets'] == {'count': None, 'invalid': False}
    assert all(event['state'] == '待校验' for event in result['events'])
    assert all(event['capture'] == '待校验' for event in result['events'])
    assert all(item['state'] == '待校验' for item in result['external'])


@pytest.mark.parametrize('mode', [['watch'], {'mode': 'watch'}])
def test_summary_tolerates_unhashable_monitor_mode(tmp_path, mode):
    """模式值为列表或映射时只显示待校验。"""
    config = _default()
    config['monitor']['mode'] = mode

    assert build_summary(config, None, tmp_path)['monitor']['mode'] == '待校验'


def test_non_mapping_items_mark_invalid_and_count_valid_only(tmp_path):
    """列表中的非映射项只计入 invalid，计数只统计有效映射。"""
    config = _default()
    config['push']['push_channel_settings']['channels'] = [
        {'provider': 'bark'}, 'bad', 3]
    config['push']['screenshot']['targets'] = [
        {'provider': 'window', 'target': 'demo'}, 'bad']

    result = build_summary(config, None, tmp_path)

    assert result['channels'] == {'count': 1, 'invalid': True}
    assert result['targets'] == {'count': 1, 'invalid': True}
    assert result['counts']['channels'] == 1
    assert result['counts']['targets'] == 1


def test_non_list_structure_has_no_count(tmp_path):
    """非列表结构计数为 None，也不标记列表项无效。"""
    config = _default()
    config['push']['push_channel_settings']['channels'] = 'broken'
    config['push']['screenshot']['targets'] = 'broken'

    result = build_summary(config, None, tmp_path)

    assert result['channels'] == {'count': None, 'invalid': False}
    assert result['targets'] == {'count': None, 'invalid': False}


def test_broken_screenshot_section_keeps_events_unverified(tmp_path):
    """截图节损坏时事件截图条件显示待校验且不输出原文。"""
    config = _default()
    config['push']['screenshot'] = 'broken'

    result = build_summary(config, None, tmp_path)

    assert all(event['capture'] == '待校验' for event in result['events'])
    assert result['targets'] == {'count': None, 'invalid': False}
    assert 'broken' not in repr(result)


def test_event_and_external_order_and_shape(tmp_path):
    """事件与外部程序顺序固定，返回结构键名固定。"""
    result = build_summary(_default(), None, tmp_path)

    assert set(result) == {
        'path', 'monitor', 'channels', 'targets', 'events', 'external', 'counts'}
    assert set(result['monitor']) == {
        'mode', 'kind', 'target', 'max_wait'}
    assert set(result['counts']) == {
        'channels', 'targets', 'enabled_events', 'capture_satisfied',
        'external_configured'}
    assert [event['key'] for event in result['events']] == list(EVENT_KEYS)
    assert [event['title'] for event in result['events']] == list(EVENT_TITLES)
    assert set(result['events'][0]) == {
        'key', 'title', 'state', 'capture', 'reasons'}
    assert [item['key'] for item in result['external']] == list(EXTERNAL_KEYS)
    assert set(result['external'][0]) == {'key', 'title', 'state'}
    assert all(item['state'] == '已配置' for item in result['external'])


def test_counts_reflect_enabled_events_and_satisfied_capture(tmp_path):
    """计数反映启用事件、条件满足、通道、目标与外部程序。"""
    config = _default()
    config['push']['screenshot']['targets'] = [
        {'provider': 'window', 'target': 'demo'}]
    for key in EVENT_KEYS:
        config['push']['templates'][key].update(
            enable=True, capture_screenshot=True, content='{screenshot_1}')

    result = build_summary(config, None, tmp_path)

    assert result['counts'] == {
        'channels': 5, 'targets': 1, 'enabled_events': 4,
        'capture_satisfied': 4, 'external_configured': 3,
    }

    config['push']['templates']['on_external']['enable'] = False
    result = build_summary(config, None, tmp_path)

    assert result['counts']['enabled_events'] == 3
    assert result['counts']['capture_satisfied'] == 3
    assert result['events'][3]['state'] == '关闭'


def test_monitor_kind_classifies_file_task_and_process(tmp_path):
    """监视目标按程序目录分类为文件、计划任务、进程或未知。"""
    config = _default()
    config['monitor']['mode'] = 'watch'

    config['monitor']['target'] = 'notepad.exe'
    assert (build_summary(config, None, tmp_path)['monitor']['kind']
            == 'process')

    config['monitor']['target'] = str(tmp_path / 'demo.exe')
    assert build_summary(config, None, tmp_path)['monitor']['kind'] == 'file'

    config['monitor']['target'] = '\\2RPM\\Demo'
    assert build_summary(config, None, tmp_path)['monitor']['kind'] == 'task'

    config['monitor']['mode'] = 'launch'
    config['monitor']['target'] = 'notepad.exe'
    assert (build_summary(config, None, tmp_path)['monitor']['kind']
            == 'unknown')

    config['monitor']['target'] = ''
    assert (build_summary(config, None, tmp_path)['monitor']['kind']
            == 'unknown')


def test_monitor_kind_does_not_echo_target(tmp_path):
    """摘要不输出监视目标原文。"""
    config = _default()
    config['monitor']['target'] = 'C:\\private\\秘密程序.exe'

    result = build_summary(config, None, tmp_path)

    assert result['monitor']['kind'] == 'file'
    assert '秘密程序' not in repr(result)


def test_missing_event_template_has_no_reasons(tmp_path):
    """模板映射缺少事件时状态为未配置且不列原因。"""
    config = _default()
    config['push']['templates'].pop('on_end')

    event = build_summary(config, None, tmp_path)['events'][0]

    assert event == {
        'key': 'on_end', 'title': '目标结束', 'state': '未配置',
        'capture': '待校验', 'reasons': [],
    }
