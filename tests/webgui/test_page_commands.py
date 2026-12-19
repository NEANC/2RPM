#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""七页命令、稳定列表、页面数据与诊断定位的契约测试。"""

import copy

import pytest

from conftest import GatedWindow
from conftest import _replace_dialogs
from modules.config_rules import Candidate
from modules.config_rules import Issue
from modules.webgui import page_commands
from modules.webgui import session as session_module
from modules.webgui.page_commands import field_hidden
from modules.webgui.page_commands import item_id_for_path
from modules.webgui.page_commands import page_for_path
from modules.webgui.transactions import DialogCompleted

PAGE_DATA_KEYS = {
    'summary', 'preferences', 'channel_catalog', 'image_host_providers',
    'event_variables', 'screenshot_variables', 'windows', 'preview',
}
EVENT_KEYS = ('on_end', 'on_timeout', 'on_wait_timeout', 'on_external')
COMMON_VARIABLES = {'host_name', 'current_time', 'short_current_time'}
LEGAL_VARIABLES = {
    'on_end': COMMON_VARIABLES | {'process_name', 'process_pid',
                                  'process_run_time'},
    'on_timeout': COMMON_VARIABLES | {'process_name', 'process_pid',
                                      'process_run_time'},
    'on_wait_timeout': COMMON_VARIABLES | {'process_name',
                                           'process_wait_time'},
    'on_external': COMMON_VARIABLES | {'process_name', 'process_pid',
                                       'external_program_name',
                                       'external_program_path'},
}
TARGETS_KEY = 'push.screenshot.targets'
IMAGE_HOST_KEY = 'push.screenshot.image_host'
CHANNELS_KEY = 'push.push_channel_settings.channels'


def _target(values):
    """从草稿树读取截图目标列表。

    Args:
        values: 配置草稿树。

    Returns:
        list: 截图目标列表。
    """
    return values['push']['screenshot']['targets']


def _content(values):
    """读取目标结束事件正文。

    Args:
        values: 配置草稿树。

    Returns:
        str: on_end 正文。
    """
    return values['push']['templates']['on_end']['content']


def _add_targets(h, count):
    """追加指定数量的截图目标并返回稳定身份列表。

    Args:
        h: 测试驱动。
        count: 追加数量。

    Returns:
        list[str]: 按草稿顺序排列的稳定身份。
    """
    for _index in range(count):
        reply = h.action('list_add', list='targets')
        assert reply.status == 'ok', reply.code
    return list(h.state.rows[TARGETS_KEY])


@pytest.mark.parametrize('path, expected', [
    (('monitor', 'mode'), 'monitor'),
    (('monitor', 'common', 'max_wait'), 'monitor'),
    (('monitor', 'common', 'timeout_threshold'), 'external'),
    (('monitor', 'launch', 'cwd'), 'monitor'),
    (('push', 'screenshot', 'targets', 1, 'target'), 'screenshot'),
    (('push', 'templates', 'on_end', 'title'), 'push'),
    (('push', 'templates', 'on_end', 'capture_screenshot'), 'push'),
    (('push', 'push_channel_settings', 'channels', 0, 'provider'), 'push'),
    (('push', 'retry', 'max_count'), 'push'),
    (('external', 'on_end'), 'external'),
    (('log', 'max_log_files'), 'logs'),
    ((), 'home'),
    (('unknown', 'value'), 'home'),
])
def test_page_for_path_maps_real_paths(path, expected):
    """真实字段、列表下标与未知路径映射到固定页面。"""
    assert page_for_path(path) == expected


def test_hidden_fields_cover_cwd_and_capture_screenshot():
    """cwd 与 capture_screenshot 标记为隐藏，其余可编辑字段不隐藏。"""
    assert field_hidden(('monitor', 'launch', 'cwd')) is True
    for event in EVENT_KEYS:
        assert field_hidden(
            ('push', 'templates', event, 'capture_screenshot')) is True
    assert field_hidden(('monitor', 'launch', 'args')) is False
    assert field_hidden(('push', 'templates', 'on_end', 'title')) is False


def test_item_id_maps_list_index_through_rows():
    """列表下标按会话稳定身份映射，无法映射时为空。"""
    rows = {TARGETS_KEY: ('first', 'second')}

    assert item_id_for_path(
        ('push', 'screenshot', 'targets', 1, 'target'), rows) == 'second'
    assert item_id_for_path(
        ('push', 'screenshot', 'targets', 5, 'target'), rows) is None
    assert item_id_for_path(('monitor', 'target'), rows) is None
    assert item_id_for_path(
        ('push', 'screenshot', 'image_host', 0, 'token'), rows) is None


def test_page_data_structure_and_catalogs(h):
    """页面数据固定结构，通道目录 13 项，变量只列合法项。"""
    page_data = h.state.page_data

    assert set(page_data) == PAGE_DATA_KEYS
    assert page_data['preferences'] == {
        'theme': h.session.effective_theme,
        'auto_save': True, 'allow_prerelease': False}
    assert page_data['summary']['monitor']['kind'] == 'process'
    providers = [item['provider'] for item in page_data['channel_catalog']]
    assert providers == list(page_commands.CHANNEL_PROVIDERS)
    assert len(providers) == 13
    for item in page_data['channel_catalog']:
        assert item['label']
        for field in item['fields']:
            assert set(field) == {'name', 'required', 'secret', 'label'}
            assert field['label']
    assert page_data['image_host_providers'] == [
        'wmimg', 'beeimg', 'beeimg_cn', 'superbed', 'boltp']
    assert set(page_data['event_variables']) == set(EVENT_KEYS)
    for event, entries in page_data['event_variables'].items():
        names = [entry['name'] for entry in entries]
        assert set(names) <= LEGAL_VARIABLES[event]
        assert COMMON_VARIABLES <= set(names)
        assert all(entry['label'] for entry in entries)
    assert page_data['screenshot_variables'][0]['name'] == 'screenshot'
    assert page_data['windows'] == []
    assert page_data['preview'] is None


def test_validate_reports_page_hidden_and_clears_after_edit(h):
    """校验写入页面、隐藏标记与稳定身份，编辑后诊断失效。"""
    h.edit('monitor.mode', 'launch')
    h.edit('monitor.target', 'C:\\Tools\\demo.exe')
    h.session._draft.tree['monitor']['launch']['cwd'] = 'relative'

    reply = h.action('validate')

    assert reply.status == 'ok', reply.code
    issues = [item for item in reply.state.diagnostics
              if item['kind'] == 'issue']
    cwd = [item for item in issues
           if item['path'] == ['monitor', 'launch', 'cwd']]
    assert len(cwd) == 1
    assert cwd[0]['page'] == 'monitor'
    assert cwd[0]['hidden'] is True
    assert cwd[0]['item_id'] is None
    for item in issues:
        assert item['page'] in page_commands.PAGES

    h.edit('monitor.common.timeout_interval', '30m')
    assert h.state.diagnostics == ()


def test_validate_maps_list_item_issue_to_stable_id(h, monkeypatch):
    """校验经会话把列表下标诊断映射到稳定行身份。"""
    h.action('set_preferences', auto_save=False)
    added = h.action('list_add', list='targets')
    target_id = added.state.rows[TARGETS_KEY][0]
    issue = Issue(
        ('push', 'screenshot', 'targets', 0, 'target'),
        'target', 'error', '目标无效')

    def fake_analyze(tree, *, config_dir, defaults):
        return Candidate(tree, (issue,), ())

    monkeypatch.setattr(session_module, 'analyze_config', fake_analyze)
    reply = h.action('validate')

    issues = [item for item in reply.state.diagnostics
              if item['kind'] == 'issue']
    assert len(issues) == 1
    assert issues[0]['item_id'] == target_id
    assert issues[0]['page'] == 'screenshot'


def test_validation_exception_is_not_a_clean_draft(h, monkeypatch):
    """规则执行异常时明确告知本次校验未完成，且不泄露异常原文。"""
    def fail_analysis(*args, **kwargs):
        """模拟规则运行失败。"""
        raise ValueError('secret-token')

    monkeypatch.setattr(session_module, 'analyze_config', fail_analysis)
    reply = h.action('validate')

    assert reply.status == 'error'
    assert reply.code == 'validation_unavailable'
    assert reply.state.diagnostics[0]['code'] == 'validation_unavailable'
    assert 'secret-token' not in str(reply.state.diagnostics)


def test_reloaded_issues_use_new_row_ids(h, monkeypatch):
    """重新加载会重建行身份，错误定位必须指向重建后的行。"""
    h.action('set_preferences', auto_save=False)
    h.action('list_add', list='targets')
    issue = Issue(('push', 'screenshot', 'targets', 0, 'target'),
                  'target', 'error', '目标无效')

    def analyze(tree, **kwargs):
        """返回可定位的目标错误。"""
        return Candidate(tree, (issue,), ())

    monkeypatch.setattr(session_module, 'analyze_config', analyze)
    h.session.adopt_external(h.session.draft_document)
    state = h.session.state_view()
    assert state.diagnostics[0]['item_id'] == state.rows[TARGETS_KEY][0]


def test_list_add_delete_move_keep_stable_ids(h):
    """三列表增删移动后稳定身份与草稿顺序一致。"""
    h.action('set_preferences', auto_save=False)
    targets = _add_targets(h, 2)
    h.edit('push.screenshot.targets.target', 'a', item_id=targets[0])
    h.edit('push.screenshot.targets.target', 'b', item_id=targets[1])

    before = h.state.revision
    moved = h.action('list_move', list='targets', item_id=targets[1],
                     offset=-1)

    assert moved.status == 'ok', moved.code
    assert moved.state.revision == before + 1
    assert list(moved.state.rows[TARGETS_KEY]) == [targets[1], targets[0]]
    assert [item['target'] for item in _target(h.draft_tree)] == ['b', 'a']

    deleted = h.action('list_delete', list='targets', item_id=targets[1])
    assert deleted.status == 'ok', deleted.code
    assert list(deleted.state.rows[TARGETS_KEY]) == [targets[0]]
    assert [item['target'] for item in _target(h.draft_tree)] == ['a']

    channel = h.action('list_add', list='channels', provider='bark')
    assert channel.status == 'ok', channel.code
    channel_id = channel.state.rows[CHANNELS_KEY][-1]
    discord = h.action('list_add', list='channels', provider='discord')
    discord_id = discord.state.rows[CHANNELS_KEY][-1]
    moved_channel = h.action(
        'list_move', list='channels', item_id=discord_id, offset=-1)
    assert moved_channel.status == 'ok', moved_channel.code
    assert list(moved_channel.state.rows[CHANNELS_KEY][-2:]) == [
        discord_id, channel_id]
    removed = h.action('list_delete', list='channels', item_id=channel_id)
    assert removed.status == 'ok', removed.code
    assert channel_id not in removed.state.rows[CHANNELS_KEY]
    assert discord_id in removed.state.rows[CHANNELS_KEY]

    host = h.action('list_add', list='image_host')
    assert host.status == 'ok', host.code
    host_id = host.state.rows[IMAGE_HOST_KEY][-1]
    catbox_id = host.state.rows[IMAGE_HOST_KEY][0]
    assert host.state.items[IMAGE_HOST_KEY][host_id]['provider'] == 'beeimg'
    moved_host = h.action(
        'list_move', list='image_host', item_id=host_id, offset=-1)
    assert moved_host.status == 'ok', moved_host.code
    assert list(moved_host.state.rows[IMAGE_HOST_KEY][-2:]) == [
        host_id, catbox_id]
    assert moved_host.state.items[IMAGE_HOST_KEY][catbox_id][
        'provider'] == 'catbox'
    removed_host = h.action(
        'list_delete', list='image_host', item_id=host_id)
    assert removed_host.status == 'ok', removed_host.code
    assert list(removed_host.state.rows[IMAGE_HOST_KEY]) == [catbox_id]

    invalid = h.action('list_add', list='channels', provider='catbox')
    assert invalid.status == 'error'
    assert invalid.code == 'unknown_provider'


def test_target_move_and_delete_rewrite_template_references(h):
    """目标移动与删除按身份精确改写模板引用。"""
    h.action('set_preferences', auto_save=False)
    targets = _add_targets(h, 2)
    h.edit('push.screenshot.targets.target', 'a', item_id=targets[0])
    h.edit('push.screenshot.targets.target', 'b', item_id=targets[1])
    h.edit('push.templates.on_end.content',
           'A {screenshot_1} B {screenshot_2}', item_id=None)

    h.action('list_move', list='targets', item_id=targets[1], offset=-1)
    assert _content(h.draft_tree) == 'A {screenshot_2} B {screenshot_1}'

    h.action('list_delete', list='targets', item_id=targets[1])
    assert _content(h.draft_tree) == 'A {screenshot_1} B '
    assert 'screenshot_2' not in _content(h.draft_tree)


def test_unmappable_targets_reject_without_changes(h):
    """重复输出名导致映射失败时整次拒绝且零变更。"""
    h.action('set_preferences', auto_save=False)
    targets = _add_targets(h, 2)
    h.edit('push.screenshot.targets.target', 'a', item_id=targets[0])
    h.edit('push.screenshot.targets.target', 'b', item_id=targets[1])
    h.edit('push.screenshot.targets.out', 'same', item_id=targets[0])
    h.edit('push.screenshot.targets.out', 'same', item_id=targets[1])
    snapshot = copy.deepcopy(h.draft_tree)
    before = (h.writes, h.state.revision)

    reply = h.action('list_move', list='targets', item_id=targets[1],
                     offset=-1)

    assert reply.status == 'error'
    assert reply.code == 'list_reference_conflict'
    assert (h.writes, reply.state.revision) == before
    assert h.draft_tree == snapshot


def test_list_changes_manual_mode_does_not_write(h):
    """手动模式列表变更只改草稿，不触发写盘。"""
    h.action('set_preferences', auto_save=False)

    h.action('list_add', list='targets')
    h.advance(1000)

    assert h.writes == 0


def test_list_changes_auto_mode_uses_existing_scheduler(h):
    """自动模式列表变更由既有保存调度器写盘。"""
    h.action('list_add', list='targets')
    h.advance(500)
    h.wait_save()

    assert h.writes == 1


def test_monitor_target_kind_switches_without_side_effects(h):
    """切到计划任务清空参数，切到文件写入目标与父目录。"""
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.launch.args', '--demo')

    task = h.action('monitor_target_kind', kind='task',
                    target='\\2RPM\\Demo')
    tree = h.draft_tree
    assert task.status == 'ok', task.code
    assert tree['monitor']['target'] == '\\2RPM\\Demo'
    assert tree['monitor']['launch']['args'] == ''
    assert tree['monitor']['launch']['cwd'] in (None, '')

    file_reply = h.action('monitor_target_kind', kind='file',
                          target='C:\\Tools\\demo.exe')
    tree = h.draft_tree
    assert file_reply.status == 'ok', file_reply.code
    assert tree['monitor']['target'] == 'C:\\Tools\\demo.exe'
    assert tree['monitor']['launch']['cwd'] == 'C:\\Tools'


@pytest.mark.parametrize('target', [
    'notepad.exe',
    '.\\demo.exe',
    '\\\\?\\C:\\Tools\\demo.exe',
])
def test_monitor_target_kind_rejects_unsupported_targets(h, target):
    """裸进程名、相对路径与设备路径拒绝且零变更。"""
    h.action('set_preferences', auto_save=False)
    before = (h.state.revision, copy.deepcopy(h.draft_tree))

    reply = h.action('monitor_target_kind', kind='file', target=target)

    assert reply.status == 'error'
    assert reply.code == 'invalid_monitor_target'
    assert (reply.state.revision, h.draft_tree) == before
    notices = [item for item in reply.state.diagnostics
               if item['kind'] == 'notice']
    assert any(item['message'] == '此目标需在 YAML 中编辑'
               for item in notices)


def test_monitor_target_kind_without_target_only_switches(h):
    """不带目标时只切换类型，切到文件不覆盖自定义工作目录。"""
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.launch.args', '--demo')
    h.session._draft.tree['monitor']['launch']['cwd'] = 'D:\\Custom'

    h.action('monitor_target_kind', kind='task')
    assert h.draft_tree['monitor']['launch']['args'] == ''
    assert h.draft_tree['monitor']['launch']['cwd'] == 'D:\\Custom'

    h.action('monitor_target_kind', kind='file')
    assert h.draft_tree['monitor']['launch']['cwd'] == 'D:\\Custom'


def test_monitor_target_kind_without_target_is_unchanged(h):
    """不带目标切到文件时零变更，不推进修订、不标脏、不清空派生状态。"""
    h.action('set_preferences', auto_save=False)
    h.action('validate')
    h.action('preview', template_key='on_end')
    assert h.state.page_data['preview'] is not None
    before = (
        h.state.revision,
        h.state.dirty,
        copy.deepcopy(h.state.diagnostics),
        copy.deepcopy(h.state.page_data['preview']),
    )

    reply = h.action('monitor_target_kind', kind='file')

    assert reply.status == 'ok'
    assert reply.code == 'unchanged'
    after = (
        reply.state.revision,
        reply.state.dirty,
        copy.deepcopy(reply.state.diagnostics),
        copy.deepcopy(reply.state.page_data['preview']),
    )
    assert after == before


def test_monitor_target_kind_task_with_empty_args_is_unchanged(h):
    """参数已为空时切到计划任务同样零变更。"""
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.launch.args', '')
    before = (h.state.revision, h.state.dirty)

    reply = h.action('monitor_target_kind', kind='task')

    assert reply.status == 'ok'
    assert reply.code == 'unchanged'
    assert (reply.state.revision, reply.state.dirty) == before


def test_monitor_target_kind_task_clears_args_and_marks_dirty(h):
    """参数非空时切到计划任务清空参数并标脏。"""
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.launch.args', '--demo')
    before = h.state.revision

    reply = h.action('monitor_target_kind', kind='task')

    assert reply.status == 'ok'
    assert reply.code == 'applied'
    assert reply.state.revision == before + 1
    assert reply.state.dirty is True
    assert h.draft_tree['monitor']['launch']['args'] == ''


def test_select_path_writes_field_and_cancel_keeps_draft(
        dialog_harness, tmp_path):
    """选择器结果按普通编辑写入字段，取消时零变更。

    完成事件由生产 WindowDialogs 在字段对话框放行后生成并投递。
    """
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)

    opened = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})

    assert opened.status == 'ok', opened.code
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    written = h.field_pick('C:\\Tools\\demo.exe')
    assert written.status == 'ok', written.code
    assert written.code == 'applied'
    assert h.draft_tree['external']['on_end'] == 'C:\\Tools\\demo.exe'
    assert written.state.revision == 1

    before = (written.state.revision, copy.deepcopy(h.draft_tree))
    opened = h.action('select_path', purpose='directory', field={
        'path': ['log', 'log_directory'], 'item_id': None})
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    cancelled = h.field_pick(None)

    assert cancelled.status == 'ok'
    assert cancelled.code == 'cancelled'
    assert (cancelled.state.revision, h.draft_tree) == before


def test_select_path_writes_directory_field(dialog_harness, tmp_path):
    """目录选择成功时按普通编辑写入日志目录字段。"""
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)
    selection = str(tmp_path / 'logs')

    opened = h.action('select_path', purpose='directory', field={
        'path': ['log', 'log_directory'], 'item_id': None})

    assert opened.status == 'ok', opened.code
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    written = h.field_pick(selection)
    assert written.status == 'ok', written.code
    assert h.draft_tree['log']['log_directory'] == selection
    assert written.state.revision == 1


def test_select_monitor_file_updates_target_and_parent_cwd(dialog_harness):
    """启动工作目录为空时选择程序文件同步补齐其父目录。"""
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.mode', 'launch')
    assert h.draft_tree['monitor']['launch']['cwd'] in (None, '')

    opened = h.action('select_path', purpose='file', field={
        'path': ['monitor', 'target'], 'item_id': None})
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    reply = h.field_pick('C:\\New\\app.exe')

    assert reply.code == 'applied'
    assert h.draft_tree['monitor']['target'] == 'C:\\New\\app.exe'
    assert h.draft_tree['monitor']['launch']['cwd'] == 'C:\\New'


@pytest.mark.parametrize('mode', ['watch', 'launch'])
def test_select_monitor_file_preserves_custom_cwd(dialog_harness, mode):
    """已有自定义工作目录不因重新选文件而被覆盖。"""
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.mode', mode)
    h.session._draft.tree['monitor']['launch']['cwd'] = 'D:\\Custom'
    opened = h.action('select_path', purpose='file', field={
        'path': ['monitor', 'target'], 'item_id': None})
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)

    reply = h.field_pick('C:\\New\\app.exe')

    assert reply.code == 'applied'
    assert h.draft_tree['monitor']['target'] == 'C:\\New\\app.exe'
    assert h.draft_tree['monitor']['launch']['cwd'] == 'D:\\Custom'


def test_select_monitor_file_preserves_legacy_cwd_matching_parent(
        dialog_harness):
    """旧配置显式工作目录即使等于目标父目录也不应被重写。"""
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.mode', 'launch')
    h.edit('monitor.target', 'C:\\Old\\app.exe')
    h.session._draft.tree['monitor']['launch']['cwd'] = 'C:\\Old'

    opened = h.action('select_path', purpose='file', field={
        'path': ['monitor', 'target'], 'item_id': None})
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    reply = h.field_pick('C:\\New\\app.exe')

    assert reply.code == 'applied'
    assert h.draft_tree['monitor']['launch']['cwd'] == 'C:\\Old'


@pytest.mark.parametrize('selection', [True, 5, ['C:\\Tools\\demo.exe']])
def test_select_path_invalid_selection_type_is_invalid_field(
        dialog_harness, selection, tmp_path):
    """非字符串选择结果返回 invalid_field 且零变更。"""
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    snapshot = copy.deepcopy(h.draft_tree)
    before = h.state.revision

    opened = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})

    assert opened.status == 'ok', opened.code
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    reply = h.field_pick(selection)
    assert reply.status == 'error'
    assert reply.code == 'invalid_field'
    assert reply.state.revision == before
    assert h.draft_tree == snapshot


@pytest.mark.parametrize('field', [
    {'path': ['push', 'screenshot', 'retention', 'enabled'],
     'item_id': None},
    {'path': ['monitor', 'launch', 'cwd'], 'item_id': None},
])
def test_select_path_rejects_boolean_and_hidden_fields(h, field):
    """布尔字段与隐藏字段不接受路径选择结果。"""
    reply = h.action('select_path', purpose='file', field=field)

    assert reply.status == 'error'
    assert reply.code == 'invalid_field'


def test_select_path_without_selector_is_unavailable(h):
    """没有选择器时返回 path_unavailable 且零变更。"""
    h.session._dialogs = None
    before = copy.deepcopy(h.draft_tree)

    reply = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})

    assert reply.status == 'error'
    assert reply.code == 'path_unavailable'
    assert h.draft_tree == before


def test_cross_dialog_event_does_not_swallow_field_pick(h):
    """字段选择挂起时文件对话框事件按归属路由，不吞事件也不清挂起。

    字段选择与文件事务对话框在生产里不能同时真实打开（单一窗口），
    文件事务事件以会话固定配对身份同步投递；字段挂起身份与生产
    一致，来自会话挂起时固定的配对。
    """
    h.action('set_preferences', auto_save=False)
    opened = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})
    assert opened.code == 'path_required'
    begun = h.action('save_as')
    assert begun.code == 'path_required'
    assert h.state.transaction['phase'] == 'awaiting_path'

    transaction = h.state.transaction
    file_reply = h.dispatcher.post(DialogCompleted(
        transaction['id'], h.state.document, h.state.revision, None))

    assert file_reply.status == 'ok', file_reply.code
    assert file_reply.code == 'cancelled'
    assert h.state.transaction is None
    assert h.session._path_pick is not None

    identity = h.session.field_pick_identity()
    assert identity is not None
    request_id, document, revision = identity
    written = h.dispatcher.post(DialogCompleted(
        request_id, document, revision, 'C:\\Tools\\demo.exe'))

    assert written.status == 'ok', written.code
    assert written.code == 'applied'
    assert h.draft_tree['external']['on_end'] == 'C:\\Tools\\demo.exe'


def test_field_pick_stale_after_edit_is_rejected(dialog_harness, tmp_path):
    """挂起期间编辑后，按动态身份构造的旧结果不得写入字段。

    字段选择挂起期间发生编辑会推进修订号；此时若完成事件的
    身份/修订取自动态当前值，必须与挂起时固定的身份配对不一致
    而被拒绝，否则旧对话框结果会写入字段。完成事件由生产
    WindowDialogs 生成，身份取自会话挂起时固定的配对。
    """
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)
    opened = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})
    assert opened.status == 'ok', opened.code
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)

    h.edit('log.max_log_files', '16')
    before = copy.deepcopy(h.draft_tree)
    before_revision = h.state.revision

    reply = h.field_pick('C:\\Tools\\demo.exe')

    assert reply.status == 'error', reply.code
    assert reply.code == 'stale_revision'
    assert reply.state.revision == before_revision
    assert h.draft_tree == before
    assert h.session._path_pick is None


def test_field_pick_event_carries_pending_fixed_identity(
        dialog_harness, tmp_path):
    """字段挂起完成事件的身份必须是挂起时固定的配对。

    生产 WindowDialogs 对字段选择从会话读取挂起时固定的身份配对，
    测试不得用编辑后的动态当前值构造事件，否则无法验证
    stale_document / stale_revision 拒绝逻辑的输入。事件必须由
    真实生产选择器生成，而不是用测试替身手工构造。
    """
    h = dialog_harness
    window = GatedWindow(None)
    _replace_dialogs(h, window)
    h.action('set_preferences', auto_save=False)
    opened = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})
    assert opened.code == 'path_required'
    assert window.opened.wait(5.0)
    fixed = h.session.field_pick_identity()
    assert fixed is not None

    h.edit('log.max_log_files', '16')
    h.field_pick('C:\\Tools\\demo.exe')

    assert len(h._field_events) == 1
    event = h._field_events[0]
    assert (event.transaction_id, event.document, event.revision) == fixed


def test_field_pick_rejected_while_transaction_locked(h, tmp_path):
    """文件事务锁定期间字段选择结果不得写入草稿。

    文件事务对话框与字段对话框在生产里不能同时真实打开，锁定分支
    由会话挂起固定的身份配对构造完成事件来验证；身份来源与生产
    一致，事件投递保持同步替身以便控制事务锁定窗口。
    """
    h.action('set_preferences', auto_save=False)
    opened = h.action('select_path', purpose='file', field={
        'path': ['external', 'on_end'], 'item_id': None})
    assert opened.code == 'path_required'
    begun = h.action('save_as')
    assert begun.code == 'path_required'
    assert h.state.transaction['phase'] == 'awaiting_path'
    before = copy.deepcopy(h.draft_tree)

    identity = h.session.field_pick_identity()
    assert identity is not None
    request_id, document, revision = identity
    reply = h.dispatcher.post(DialogCompleted(
        request_id, document, revision, str(tmp_path / 'demo.exe')))

    assert reply.status == 'error'
    assert reply.code == 'locked'
    assert h.draft_tree == before
    assert reply.state.transaction['phase'] == 'awaiting_path'


def test_list_windows_deduplicates_and_keeps_old_on_failure(h):
    """窗口标题去重并过滤空串；枚举失败保留旧列表。"""
    h.windows.titles = ['编辑器', '编辑器', '', '   ', '浏览器']
    listed = h.action('list_windows')

    assert listed.status == 'ok', listed.code
    assert listed.state.page_data['windows'] == ['编辑器', '浏览器']

    h.windows.fail = True
    failed = h.action('list_windows')

    assert failed.status == 'error'
    assert failed.code == 'windows_unavailable'
    assert failed.state.page_data['windows'] == ['编辑器', '浏览器']


def test_preview_renders_without_sending_and_reports_blocked_capture(h):
    """预览不发送、不截图，并反映草稿中的截图开关与未满足原因。"""
    h.action('set_preferences', auto_save=False)
    h.session._draft.tree['push']['templates']['on_end'][
        'capture_screenshot'] = False

    reply = h.action('preview', template_key='on_end')

    assert reply.status == 'ok', reply.code
    preview = reply.state.page_data['preview']
    assert preview['template_key'] == 'on_end'
    assert preview['title'].startswith('[模拟] ')
    assert preview['content'].startswith('[模拟] ')
    assert preview['conditions']['enabled'] is False
    assert preview['error'] == ''
    events = reply.state.page_data['summary']['events']
    on_end = [event for event in events if event['key'] == 'on_end'][0]
    assert on_end['capture'] == '条件未满足'
    assert '事件或事件截图未启用' in on_end['reasons']
    assert h.spawned == []


def test_preview_invalid_template_returns_safe_error(h):
    """非法模板返回安全错误，不把异常抛到前端。"""
    reply = h.action('preview', template_key='not_a_template')

    assert reply.status == 'ok'
    preview = reply.state.page_data['preview']
    assert preview['title'] == ''
    assert preview['content'] == ''
    assert preview['error']
    assert set(preview['conditions']) == {
        'enabled', 'channels', 'references', 'targets'}


def test_preview_is_cleared_after_edit(h):
    """编辑后旧预览被清空。"""
    h.action('preview', template_key='on_end')
    assert h.state.page_data['preview'] is not None

    h.edit('push.retry.max_count', '5')

    assert h.state.page_data['preview'] is None


def test_open_log_dir_missing_only_notifies(h, tmp_path):
    """日志目录缺失只提示，不创建目录。"""
    log_dir = tmp_path / 'logs'
    assert not log_dir.exists()

    reply = h.action('open_log_dir')

    assert reply.status == 'error'
    assert reply.code == 'log_dir_missing'
    assert not log_dir.exists()
    assert h.open_directory.calls == []
    codes = [item['code'] for item in reply.state.diagnostics
             if item['kind'] == 'notice']
    assert 'log_dir_missing' in codes


def test_open_log_dir_existing_uses_injected_opener(h, tmp_path):
    """存在日志目录时调用注入的目录打开器。"""
    log_dir = tmp_path / 'logs'
    log_dir.mkdir()

    reply = h.action('open_log_dir')

    assert reply.status == 'ok', reply.code
    assert h.open_directory.calls == [str(log_dir)]


def test_open_log_dir_opener_failure_reports_safe_code(h, tmp_path):
    """目录打开失败返回稳定错误码并保留提示。"""
    (tmp_path / 'logs').mkdir()
    h.open_directory.fail = True

    reply = h.action('open_log_dir')

    assert reply.status == 'error'
    assert reply.code == 'open_failed'


@pytest.mark.parametrize('url', [
    'https://example.com/path',
    'http://example.com',
])
def test_open_external_allows_http_urls(h, url):
    """仅 http/https 且有主机的地址交给注入的打开器。"""
    reply = h.action('open_external', url=url)

    assert reply.status == 'ok', reply.code
    assert h.open_url.calls == [url]


@pytest.mark.parametrize('url', [
    'file:///C:/secret.txt',
    'javascript:alert(1)',
    'https://',
    '',
])
def test_open_external_rejects_other_urls(h, url):
    """非 http/https 或缺主机的地址拒绝且不打开。"""
    reply = h.action('open_external', url=url)

    assert reply.status == 'error'
    assert reply.code == 'invalid_url'
    assert h.open_url.calls == []
