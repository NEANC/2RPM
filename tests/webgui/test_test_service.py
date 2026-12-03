import copy
import threading
import types
from pathlib import Path

import pytest

from modules.config_document import ConfigSaveError
from modules.config_document import new_document
from modules.config_document import save_document
from modules.webgui import entry
from modules.webgui.contracts import DocumentKey
from modules.webgui.test_service import TestResult as WorkerResult
from modules.webgui.transactions import DialogCompleted


def _counters(h):
    """返回全部写盘、宿主选择器与进程启动的当前计数。"""
    return (h.total_writes, len(h.dialogs.requests), len(h.spawned))


def _notice_codes(state):
    return [item['code'] for item in state.diagnostics
            if item.get('kind') == 'notice']


def _changed_text(h):
    text = h.path.read_text(encoding='utf-8')
    changed = text.replace('max_log_files: 15', 'max_log_files: 16')
    assert changed != text
    return changed


def _upload_image(h, name='upload.png'):
    """在会话目录写入并登记一张允许后缀的上传图片。

    Args:
        h: 测试驱动。
        name: 图片文件名。

    Returns:
        Path: 已登记图片的路径。
    """
    image = h.path.parent / name
    image.write_bytes(b'image')
    assert h.session.register_test_image(str(image))
    return image


@pytest.mark.parametrize(('first', 'second'), [
    ('capture', 'upload'),
    ('upload', 'notify'),
    ('notify', 'capture'),
])
def test_three_kinds_compete_for_prepare_right(h, first, second):
    prepared = h.action('prepare_test', kind=first)

    assert prepared.status == 'ok'
    assert prepared.code == 'test_parameters_required'
    assert h.state.test['stage'] == 'preparing'
    before = _counters(h)

    blocked = h.action('prepare_test', kind=second)

    assert blocked.status == 'error'
    assert blocked.code == 'test_busy'
    assert _counters(h) == before


def test_prepare_busy_blocks_before_side_effect(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    prepared = h.action('prepare_test', kind='capture')

    assert prepared.code == 'confirmation_required'
    assert h.state.test['phase'] == 'awaiting_save'
    before = _counters(h)

    blocked = h.action('prepare_test', kind='upload')

    assert blocked.code == 'test_busy'
    assert _counters(h) == before


def test_manual_dirty_offers_save_or_cancel(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')

    prepared = h.action('prepare_test', kind='capture')

    assert prepared.status == 'ok'
    assert prepared.code == 'confirmation_required'
    assert h.state.test['phase'] == 'awaiting_save'
    assert h.state.test['options'] == ['save', 'cancel']
    before = _counters(h)

    cancelled = h.answer('cancel')

    assert cancelled.code == 'cancelled'
    assert h.state.test is None
    assert h.state.dirty is True
    assert _counters(h) == before


def test_manual_dirty_save_and_continue(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.action('prepare_test', kind='capture')

    saving = h.answer('save')

    assert saving.code == 'test_saving'
    h.wait_save()
    state = h.state
    assert state.test['stage'] == 'preparing'
    assert state.test['phase'] == 'awaiting_parameters'
    assert state.dirty is False
    assert h.writes == 1

    started = h.action('select_test', parameters={})

    assert started.code == 'test_started'
    assert h.state.test['active'] is True
    assert len(h.worker.spawned) == 1


def test_save_failure_stops_before_worker(h, monkeypatch):
    def failing_saver(document, path, *, expected_fingerprint):
        raise ConfigSaveError('磁盘已满')

    monkeypatch.setattr(h.session.persistence, 'saver', failing_saver)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.action('prepare_test', kind='capture')

    reply = h.answer('save')
    h.wait_save()

    assert reply.code == 'test_saving'
    state = h.state
    assert state.test is None
    assert state.dirty is True
    assert h.writes == 0
    assert h.spawned == []
    assert _notice_codes(state) == ['save_failed']


def test_auto_save_failure_stops_preparation(h, monkeypatch):
    def failing_saver(document, path, *, expected_fingerprint):
        raise ConfigSaveError('磁盘已满')

    monkeypatch.setattr(h.session.persistence, 'saver', failing_saver)
    h.edit('log.max_log_files', '16')

    prepared = h.action('prepare_test', kind='capture')

    assert prepared.code == 'test_saving'
    h.wait_save()

    state = h.state
    assert state.test is None
    assert h.writes == 0
    assert h.spawned == []
    assert _notice_codes(state) == ['save_failed']


def test_path_selection_cancel_zero_worker(h_new):
    prepared = h_new.action('prepare_test', kind='capture')

    assert prepared.code == 'path_required'
    assert h_new.dialogs.requests == ['save_as']
    before = _counters(h_new)

    cancelled = h_new.test_cancel_picker()

    assert cancelled.code == 'cancelled'
    assert h_new.state.test is None
    assert _counters(h_new) == before
    assert h_new.spawned == []


def test_prepare_allows_own_first_save_only(h_new):
    prepared = h_new.action('prepare_test', kind='capture')

    assert prepared.code == 'path_required'
    before = _counters(h_new)
    for name in ('open', 'new', 'save_as', 'save', 'close'):
        blocked = h_new.action(name)
        assert blocked.code == 'test_busy'
        assert _counters(h_new) == before

    target = h_new.path.with_name('picked.yaml')
    saved = h_new.test_pick(target)

    assert saved.code == 'test_parameters_required'
    assert target.exists()
    assert h_new.total_writes == 1
    assert h_new.dialogs.requests == ['save_as']
    assert h_new.state.test['phase'] == 'awaiting_parameters'
    assert h_new.state.document.generation == 2

    started = h_new.action('select_test', parameters={})

    assert started.code == 'test_started'
    assert len(h_new.worker.spawned) == 1


def test_first_save_rejects_incomplete_input_before_picker(h_new):
    """无路径草稿包含未完成数字时测试准备不得创建文件。"""
    assert h_new.edit('log.max_log_files', '-').code == 'applied'
    target = h_new.path.with_name('incomplete.yaml')

    reply = h_new.action('prepare_test', kind='capture')

    assert reply.code == 'incomplete'
    assert h_new.dialogs.requests == []
    assert not target.exists()
    assert h_new.total_writes == 0
    assert h_new.spawned == []


def test_saved_clean_does_not_require_save_confirmation(h):
    prepared = h.action('prepare_test', kind='capture')

    assert prepared.code == 'test_parameters_required'
    assert h.state.test['phase'] == 'awaiting_parameters'
    assert h.writes == 0
    assert h.dialogs.requests == []
    assert h.spawned == []


def test_upload_send_confirmation(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')

    selected = h.action(
        'select_test', parameters={
            'image_path': str(image), 'host_item_id': item_id})

    assert selected.code == 'confirmation_required'
    assert h.state.test['phase'] == 'awaiting_send'
    assert h.state.test['options'] == ['send', 'cancel']
    assert h.spawned == []

    sent = h.answer('send')

    assert sent.code == 'test_started'
    assert len(h.worker.spawned) == 1
    assert h.state.test['active'] is True
    assert h.session.test_image_registered(str(image)) is False


def test_stale_preparation_cancel_does_not_release_new_owner(h):
    """旧选择框不能取消同类型的新准备权。"""
    assert h.action('prepare_test', kind='capture').status == 'ok'
    old_id = h.state.test['transaction_id']
    assert h.action('cancel_test', transaction_id=old_id).code == 'cancelled'
    assert h.action('prepare_test', kind='capture').status == 'ok'
    new_id = h.state.test['transaction_id']

    stale = h.action('cancel_test', transaction_id=old_id)

    assert stale.status == 'error'
    assert h.state.test['transaction_id'] == new_id
    assert h.action('cancel_test', transaction_id=new_id).code == 'cancelled'


def test_old_selection_cannot_start_new_preparation(h):
    """旧选择框参数不得启动同文档的新准备事务。"""
    h.action('prepare_test', kind='capture')
    old_id = h.state.test['transaction_id']
    h.action('cancel_test', transaction_id=old_id)
    h.action('prepare_test', kind='capture')
    new_id = h.state.test['transaction_id']

    stale = h.action(
        'select_test', transaction_id=old_id,
        parameters={'source': 'window', 'target': '记事本'})

    assert stale.status == 'error'
    assert h.state.test['transaction_id'] == new_id
    assert h.worker.spawned == []


def test_cancel_send_does_not_start_worker(h):
    h.action('prepare_test', kind='notify')
    h.action('select_test', parameters={})
    assert h.state.test['phase'] == 'awaiting_send'

    cancelled = h.answer('cancel')

    assert cancelled.code == 'cancelled'
    assert h.state.test is None
    assert h.spawned == []


def test_cancel_send_keeps_saved_draft(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.action('prepare_test', kind='upload')
    h.answer('save')
    h.wait_save()
    assert h.writes == 1
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})

    cancelled = h.answer('cancel')

    assert cancelled.code == 'cancelled'
    assert h.writes == 1
    assert h.state.dirty is False
    assert h.spawned == []


def test_revalidate_after_send_confirmation(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})
    assert h.state.test['phase'] == 'awaiting_send'

    h.external_write(_changed_text(h))

    stale = h.answer('send')

    assert stale.status == 'error'
    assert stale.code == 'test_stale'
    assert h.state.test is None
    assert h.spawned == []
    assert _notice_codes(h.state) == ['test_stale']


def test_active_blocks_all_identity_changes_before_side_effect(h):
    h.action('set_preferences', auto_save=False)
    started = h.start_test('capture')

    assert started.code == 'test_started'
    before = _counters(h)
    for name in ('new', 'open', 'save_as'):
        reply = h.action(name)
        assert reply.code == 'test_active'
        assert _counters(h) == before

    h.edit('log.max_log_files', '16')
    h.external_write(_changed_text(h))
    h.advance(1000)
    assert h.transaction['kind'] == 'conflict'
    before = _counters(h)

    conflict_save_as = h.action('save_as')

    assert conflict_save_as.code == 'test_active'
    assert _counters(h) == before


def test_active_allows_edit_and_save(h):
    h.start_test('capture')
    assert h.state.test['active'] is True

    edited = h.edit('log.max_log_files', '16')

    assert edited.status == 'ok'
    assert h.state.dirty is True
    saved = h.action('save')
    assert saved.status == 'ok'
    assert saved.code in ('saved', 'saving')
    h.wait_save()
    assert h.state.test['active'] is True


def test_cancel_not_reaped_still_busy(h):
    h.start_test('capture')
    request = h.worker.spawned[0]

    cancelling = h.action('cancel_test', active_request_id=request.request_id)

    assert cancelling.code == 'cancelling'
    assert h.worker.cancelled == [request.request_id]
    state = h.state
    assert state.test['active'] is True
    assert state.test['stage'] == 'reaping'
    before = _counters(h)

    blocked = h.action('prepare_test', kind='capture')

    assert blocked.code == 'test_busy'
    assert _counters(h) == before

    reaped = h.reap('success')

    assert reaped.test['active'] is False
    assert reaped.test['stage'] == 'idle'
    assert reaped.test['result']['status'] == 'success'


def test_cancel_after_successful_upload_keeps_result(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})
    h.answer('send')
    h.action('cancel_test')

    reaped = h.reap('success', upload_url='https://example.test/a.png')

    assert reaped.test['result']['status'] == 'success'
    assert reaped.test['result']['upload_url'] == (
        'https://example.test/a.png')


def test_prepare_without_worker_reports_unavailable_once(h):
    h.session.test_service.worker = None
    before = _counters(h)

    first = h.action('prepare_test', kind='capture')
    second = h.action('prepare_test', kind='capture')

    assert first.code == 'test_unavailable'
    assert second.code == 'test_unavailable'
    assert _counters(h) == before
    assert _notice_codes(h.state).count('test_unavailable') == 1


def test_reaped_does_not_replay_rejected_switch(h):
    h.start_test('capture')
    original = h.state.document
    rejected = h.action('new')
    assert rejected.code == 'test_active'
    requests = list(h.dialogs.requests)

    reaped = h.reap('success')

    assert reaped.document == original
    assert reaped.test['result']['status'] == 'success'
    assert h.transaction is None
    assert h.dialogs.requests == requests
    assert len(h.worker.spawned) == 1


def test_edit_does_not_mutate_snapshot(h):
    h.start_test('capture')
    request = h.worker.spawned[0]
    snapshot = copy.deepcopy(request.config)

    assert h.edit('log.max_log_files', '16').status == 'ok'

    assert request.config == snapshot
    assert h.state.dirty is True
    assert h.state.test['active'] is True


def test_start_failure_releases_after_cleanup(h):
    h.worker.raise_on_start = True

    reply = h.start_test('capture')

    assert reply.status == 'error'
    assert reply.code == 'failed'
    assert h.worker.closed == 0
    assert h.state.test is None
    assert h.session.test_active is False

    h.worker.raise_on_start = False
    prepared = h.action('prepare_test', kind='capture')
    assert prepared.code == 'test_parameters_required'


def test_hide_does_not_release(h):
    h.start_test('capture')

    hidden = h.action('hide_result')

    assert hidden.code == 'hidden'
    assert h.state.test['active'] is True
    before = _counters(h)
    blocked = h.action('prepare_test', kind='capture')
    assert blocked.code == 'test_busy'
    assert _counters(h) == before


def test_reclick_capture_restores_result(h):
    h.start_test('capture')
    h.reap('success', preview_id='preview-1')

    restored = h.action('prepare_test', kind='capture')

    assert restored.status == 'ok'
    assert restored.code == 'test_result_available'
    assert len(h.worker.spawned) == 1
    state = h.state
    assert state.test['stage'] == 'idle'
    assert state.test['visible'] is True
    assert state.test['result']['preview_id'] == 'preview-1'
    assert h.action('hide_result').code == 'hidden'
    assert h.state.test['visible'] is False


def test_notify_entry_disabled_while_active(h):
    h.start_test('notify')
    h.answer('send')
    h.reap('partial')
    assert h.state.test['result']['status'] == 'partial'

    restarted = h.action('prepare_test', kind='notify')

    assert restarted.code == 'test_parameters_required'


def test_notify_entry_busy_during_active_test(h):
    h.action('prepare_test', kind='notify')
    h.action('select_test', parameters={})
    h.answer('send')
    before = _counters(h)

    blocked = h.action('prepare_test', kind='notify')

    assert blocked.code == 'test_busy'
    assert _counters(h) == before


def test_cancel_during_preparation_releases_right(h):
    h.action('prepare_test', kind='capture')

    cancelled = h.action(
        'cancel_test', transaction_id=h.state.test['transaction_id'])

    assert cancelled.code == 'cancelled'
    assert h.state.test is None
    assert h.spawned == []

    again = h.action('prepare_test', kind='capture')
    assert again.code == 'test_parameters_required'


def test_external_reload_aborts_preparation(h):
    h.action('prepare_test', kind='capture')
    h.external_write(_changed_text(h))

    h.advance(1000)

    assert h.state.test is None
    assert h.spawned == []
    assert _notice_codes(h.state) == ['test_stale']
    again = h.action('prepare_test', kind='capture')
    assert again.code == 'test_parameters_required'


def test_state_exposes_stage_and_result(h):
    h.start_test('capture')

    state = h.state.test
    assert state['stage'] == 'running'
    assert state['active'] is True
    assert state['kind'] == 'capture'
    assert state['result'] is None

    reaped = h.reap('failure', problem='网络不可用', solution='稍后重试')

    assert reaped.test['stage'] == 'idle'
    assert reaped.test['active'] is False
    assert reaped.test['visible'] is True
    assert reaped.test['result']['status'] == 'failure'
    assert reaped.test['result']['problem'] == '网络不可用'
    assert reaped.test['result']['solution'] == '稍后重试'


def test_conflict_menu_restricts_choices_while_test_active(h):
    h.action('set_preferences', auto_save=False)
    h.start_test('capture')
    h.edit('log.max_log_files', '16')
    h.external_write(_changed_text(h))
    h.advance(1000)
    assert h.transaction['kind'] == 'conflict'

    for choice in ('save_as', 'reload'):
        before = _counters(h)
        rejected = h.answer(choice)
        assert rejected.status == 'error'
        assert rejected.code == 'test_active'
        assert _counters(h) == before
        assert h.transaction['kind'] == 'conflict'
        assert h.state.test['active'] is True

    deferred = h.answer('defer')

    assert deferred.code == 'deferred'
    assert h.transaction['kind'] == 'conflict'
    assert h.state.test['active'] is True


def test_cancel_test_allowed_while_conflict_menu_active(h):
    h.action('set_preferences', auto_save=False)
    h.start_test('capture')
    request = h.session.test_service.request
    h.edit('log.max_log_files', '16')
    h.external_write(_changed_text(h))
    h.advance(1000)
    assert h.transaction['kind'] == 'conflict'

    cancelling = h.action('cancel_test', active_request_id=request.request_id)

    assert cancelling.status == 'ok'
    assert cancelling.code == 'cancelling'
    assert h.worker.cancelled == [request.request_id]
    assert h.transaction['kind'] == 'conflict'
    assert h.state.test['stage'] == 'reaping'
    assert h.state.test['active'] is True

    h.reap('success')

    assert h.state.test['active'] is False
    assert h.state.test['result']['status'] == 'success'
    assert h.transaction['kind'] == 'conflict'


def test_external_reload_clears_previous_result(h):
    h.start_test('capture')
    h.reap('success', preview_id='preview-old')
    assert h.state.test['result']['preview_id'] == 'preview-old'

    h.external_write(_changed_text(h))
    h.advance(1000)

    assert h.state.test is None
    again = h.action('prepare_test', kind='capture')
    assert again.code == 'test_parameters_required'


def test_save_as_clears_previous_result(h, tmp_path):
    h.start_test('capture')
    h.reap('success', preview_id='preview-old')
    target = tmp_path / 'copy.yaml'

    h.action('save_as')
    completed = h.pick(target)

    assert completed.code == 'completed'
    assert h.state.test is None
    again = h.action('prepare_test', kind='capture')
    assert again.code == 'test_parameters_required'


def _host_item(h):
    return h.state.rows['push.screenshot.image_host'][0]


def test_unknown_stable_item_rejected_at_select(h):
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')
    before = _counters(h)

    reply = h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': 'missing-item'})

    assert reply.status == 'error'
    assert reply.code == 'invalid_test_parameters'
    assert _counters(h) == before


def test_forged_host_is_replaced_with_draft_item(h):
    """前端提交的图床内容被替换为草稿中的真实稳定项。"""
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')

    selected = h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id,
        'host': {'provider': 'forged', 'token': 'forged-secret'}})
    assert selected.code == 'confirmation_required'
    h.answer('send')

    request = h.worker.spawned[0]
    assert request.parameters['host'] == {'provider': 'catbox', 'token': ''}
    assert request.parameters['host_item_id'] == item_id
    assert 'forged-secret' not in repr(request.parameters)


def test_non_mapping_host_item_rejected_at_select(h):
    """稳定 ID 对应的图床项不是映射时拒绝且不启动 worker。"""
    item_id = _host_item(h)
    image = _upload_image(h)
    h.draft_tree['push']['screenshot']['image_host'][0] = 'broken'
    h.session.touch()
    h.action('prepare_test', kind='upload')
    before = _counters(h)

    reply = h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})

    assert reply.status == 'error'
    assert reply.code == 'invalid_test_parameters'
    assert _counters(h) == before


def test_relative_image_path_rejected_at_select(h):
    item_id = _host_item(h)
    h.action('prepare_test', kind='upload')
    before = _counters(h)

    reply = h.action('select_test', parameters={
        'image_path': 'relative.png', 'host_item_id': item_id})

    assert reply.status == 'error'
    assert reply.code == 'invalid_test_parameters'
    assert _counters(h) == before


def test_unregistered_image_rejected_at_select(h):
    item_id = _host_item(h)
    image = h.path.parent / 'upload.png'
    image.write_bytes(b'image')
    h.action('prepare_test', kind='upload')
    before = _counters(h)

    reply = h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})

    assert reply.status == 'error'
    assert reply.code == 'invalid_test_parameters'
    assert _counters(h) == before
    assert h.state.test['phase'] == 'awaiting_parameters'


def test_non_image_suffix_rejected_at_select(h):
    item_id = _host_item(h)
    document = h.path.parent / 'notes.txt'
    document.write_bytes(b'image')
    assert h.session.register_test_image(str(document)) is False
    h.action('prepare_test', kind='upload')
    before = _counters(h)

    reply = h.action('select_test', parameters={
        'image_path': str(document), 'host_item_id': item_id})

    assert reply.status == 'error'
    assert reply.code == 'invalid_test_parameters'
    assert _counters(h) == before


def test_registered_image_accepted_at_select(h):
    item_id = _host_item(h)
    image = _upload_image(h, 'UPLOAD.PNG')
    h.action('prepare_test', kind='upload')

    selected = h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})

    assert selected.code == 'confirmation_required'
    assert h.state.test['phase'] == 'awaiting_send'


def test_missing_host_item_id_rejected_at_select(h):
    """upload 缺省稳定图床身份时拒绝且不进入外发确认。"""
    h.action('prepare_test', kind='upload')
    before = _counters(h)

    reply = h.action('select_test', parameters={'image_path': str(h.path)})

    assert reply.status == 'error'
    assert reply.code == 'invalid_test_parameters'
    assert _counters(h) == before
    assert h.worker.spawned == []
    assert h.state.test['phase'] == 'awaiting_parameters'


def test_stable_item_removed_before_send_is_stale(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})
    assert h.state.test['phase'] == 'awaiting_send'

    h.remove_item(('push', 'screenshot', 'image_host'), item_id)
    before = _counters(h)
    stale = h.answer('send')

    assert stale.status == 'error'
    assert stale.code == 'test_stale'
    assert _counters(h) == before
    assert h.state.test is None


def test_missing_image_file_before_send_is_stale(h, tmp_path):
    image = _upload_image(h)
    item_id = _host_item(h)
    h.action('prepare_test', kind='upload')
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})
    assert h.state.test['phase'] == 'awaiting_send'

    image.unlink()
    before = _counters(h)
    stale = h.answer('send')

    assert stale.code == 'test_stale'
    assert _counters(h) == before


def test_save_completion_after_newer_edit_is_stale(h, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def blocking_saver(document, path, *, expected_fingerprint):
        started.set()
        assert release.wait(5.0)
        return save_document(
            document, path, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(h.session.persistence, 'saver', blocking_saver)
    h.edit('log.max_log_files', '16')
    prepared = h.action('prepare_test', kind='capture')
    assert prepared.code == 'test_saving'
    try:
        assert started.wait(5.0)
        assert h.edit('log.max_log_files', '17').status == 'ok'
    finally:
        release.set()
    h.wait_save()

    state = h.state
    assert state.test is None
    assert _notice_codes(state) == ['test_stale']
    assert h.spawned == []


def test_reaped_result_with_wrong_document_releases_only(h):
    h.start_test('capture')
    request = h.session.test_service.request
    wrong = WorkerResult(
        1, request.request_id, DocumentKey('other-document', 1),
        request.revision, 'success', preview_id='preview-old')

    h.dispatcher.post(wrong)

    state = h.state
    assert state.test is None
    assert _notice_codes(state) == ['test_stale']
    assert len(h.worker.spawned) == 1
    assert h.action('prepare_test', kind='capture').code == (
        'test_parameters_required')


def test_reaped_result_with_wrong_revision_releases_only(h):
    h.start_test('capture')
    request = h.session.test_service.request
    wrong = WorkerResult(
        1, request.request_id, request.document, request.revision + 1,
        'success', preview_id='preview-old')

    h.dispatcher.post(wrong)

    state = h.state
    assert state.test is None
    assert _notice_codes(state) == ['test_stale']
    assert h.action('prepare_test', kind='capture').code == (
        'test_parameters_required')


def test_reaped_after_external_reload_does_not_commit(h):
    h.start_test('capture')
    request = h.session.test_service.request
    h.external_write(_changed_text(h))
    h.advance(1000)

    assert h.session.document_key == request.document
    assert h.state.test['active'] is True
    h.reap('success', preview_id='preview-old')

    assert h.state.test['result']['status'] == 'success'
    h.advance(1000)
    adopted = h.session.document_key
    assert adopted != request.document
    h.advance(1000)
    assert h.session.document_key == adopted


def test_first_save_aborts_while_saving(h_new, monkeypatch):
    h_new.action('prepare_test', kind='capture')
    monkeypatch.setattr(
        h_new.session.persistence, 'is_saving', lambda: True)
    before = _counters(h_new)

    reply = h_new.test_pick(h_new.path)

    assert reply.status == 'error'
    assert reply.code == 'busy'
    assert _counters(h_new) == before
    assert h_new.state.test is None


def test_entry_shares_preview_root_with_session(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, 'get_program_directory', lambda: str(tmp_path))
    preview = tmp_path / 'preview'
    preview.mkdir()
    resources = types.SimpleNamespace(preview_root=preview)

    session = entry._create_session(new_document(), resources)

    assert session.test_service._session_dir == preview.resolve()


def test_second_prepare_busy_while_awaiting_send(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})
    assert h.state.test['phase'] == 'awaiting_send'
    before = _counters(h)

    blocked = h.action('prepare_test', kind='capture')

    assert blocked.code == 'test_busy'
    assert _counters(h) == before
    assert h.worker.spawned == []


def test_second_prepare_busy_while_awaiting_path(h_new):
    h_new.action('prepare_test', kind='capture')
    assert h_new.state.test['phase'] == 'awaiting_path'
    before = _counters(h_new)

    blocked = h_new.action('prepare_test', kind='upload')

    assert blocked.code == 'test_busy'
    assert _counters(h_new) == before


def test_upload_result_restore(h):
    item_id = _host_item(h)
    image = _upload_image(h)
    h.action('prepare_test', kind='upload')
    h.action('select_test', parameters={
        'image_path': str(image), 'host_item_id': item_id})
    h.answer('send')
    h.reap('success', upload_url='https://example.test/a.png')

    restored = h.action('prepare_test', kind='upload')

    assert restored.code == 'test_result_available'
    assert len(h.worker.spawned) == 1
    assert h.state.test['result']['upload_url'] == (
        'https://example.test/a.png')


def test_prepare_save_dialog_failure_is_not_cancel(h_new):
    """测试前保存对话框未打开时终止准备，不能冒充用户取消。"""
    h_new.action('set_preferences', auto_save=True)
    reply = h_new.action('prepare_test', kind='capture')
    assert reply.code == 'path_required'
    test = h_new.state.test
    assert test['phase'] == 'awaiting_path'

    failed = h_new.dispatcher.post(DialogCompleted(
        test['transaction_id'], h_new.state.document, h_new.state.revision,
        None, failed=True))
    h_new._sync()

    assert failed.status == 'error'
    assert failed.code == 'path_unavailable'
    assert h_new.state.test is None
    assert 'path_unavailable' in _notice_codes(h_new.state)
    assert h_new.worker.spawned == []
