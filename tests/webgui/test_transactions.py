import threading

from modules.config_document import ConfigSaveError
from modules.config_document import new_document
from modules.config_document import read_document
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.session import Session
from modules.webgui.transactions import DialogCompleted


class _Clock:
    """测试用虚拟时钟，单位为毫秒。"""

    def __init__(self):
        self._now = 0

    def now_ms(self):
        return self._now

    def advance(self, milliseconds):
        self._now += milliseconds


class _Selector:
    """只记录选择器打开请求的宿主替身。"""

    def __init__(self):
        self.requests = []

    def request(self, purpose):
        self.requests.append(purpose)


def _notice_codes(state):
    return [item['code'] for item in state.diagnostics
            if item.get('kind') == 'notice']


def _changed_text(h):
    text = h.path.read_text(encoding='utf-8')
    changed = text.replace('max_log_files: 15', 'max_log_files: 16')
    assert changed != text
    return changed


def _pathless_session(tmp_path):
    """建立无路径新文档的会话，返回会话、调度器与选择器替身。

    Args:
        tmp_path: 临时目录。

    Returns:
        tuple: (会话, 调度器, 选择器替身)。
    """
    selector = _Selector()
    session = Session(
        new_document(), clock=_Clock(),
        preferences_path=tmp_path / 'gui.ini',
        dialogs=selector, program_dir=tmp_path)
    return session, Dispatcher(session), selector


def _action_command(dispatcher, name):
    """构造动作命令，携带当前文档身份与已确认编辑序号。"""
    state = dispatcher.snapshot()
    return {
        'type': 'action',
        'request_id': f'action-{name}',
        'document': document_key_to_dict(state.document),
        'acknowledged_seq': state.acknowledged_seq,
        'name': name,
        'payload': {},
    }


def _edit_command(dispatcher, raw):
    """构造单字段编辑命令，序号紧接当前已确认序号。"""
    state = dispatcher.snapshot()
    return {
        'type': 'edit',
        'request_id': 'edit-1',
        'document': document_key_to_dict(state.document),
        'edit_seq': state.acknowledged_seq + 1,
        'field': {'path': ['log', 'max_log_files'], 'item_id': None},
        'raw': raw,
    }


def _confirm_command(dispatcher, choice):
    """为当前事务构造确认命令。"""
    state = dispatcher.snapshot()
    return {
        'type': 'confirm',
        'request_id': f'confirm-{choice}',
        'transaction_id': state.transaction['id'],
        'document': document_key_to_dict(state.document),
        'revision': state.revision,
        'choice': choice,
    }


def test_save_as_locks_editing_saving_and_switching(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    original = h.path.read_bytes()

    reply = h.action('save_as')

    assert reply.status == 'ok'
    assert reply.code == 'path_required'
    assert h.transaction['kind'] == 'save_as'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.dialogs.requests == ['save_as']

    rejected = (
        h.edit('log.max_log_files', '17'),
        h.action('save'),
        h.action('open'),
        h.action('new'),
        h.action('close'),
        h.action('list_add', payload={'list': 'push.screenshot.targets'}),
    )
    for attempt in rejected:
        assert attempt.status == 'error'
        assert attempt.code == 'locked'

    assert h.state.raw['log.max_log_files'] == '16'
    assert h.state.revision == 1
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.spawned == []

    cancelled = h.cancel_picker()
    assert cancelled.code == 'cancelled'
    assert h.transaction is None
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_path_stage_cancel_unlocks_editing(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    original = h.path.read_bytes()
    h.action('save_as')

    assert h.transaction['phase'] == 'awaiting_path'
    assert h.transaction['options'] == ['cancel']
    assert h.edit('log.max_log_files', '17').code == 'locked'

    cancelled = h.answer('cancel')

    assert cancelled.status == 'ok'
    assert cancelled.code == 'cancelled'
    assert h.transaction is None
    assert h.state.dirty is True
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_save_as_success_adopts_new_identity_and_unlocks(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()
    target = tmp_path / 'copy.yaml'

    h.action('save_as')
    reply = h.pick(target)

    assert reply.status == 'ok'
    assert reply.code == 'completed'
    assert h.transaction is None
    assert target.exists()
    assert read_document(target).tree['log']['max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0

    state = h.state
    assert state.document.document_id == old.document_id
    assert state.document.generation == old.generation + 1
    assert state.revision == 0
    assert state.acknowledged_seq == 0
    assert state.dirty is False
    assert state.save_status == 'saved'
    assert state.raw['log.max_log_files'] == '16'
    assert h.session.path == target

    assert h.edit('log.max_log_files', '17').status == 'ok'
    assert h.action('save').code == 'saving'
    h.wait_save()
    assert target.exists()
    assert h.state.dirty is False


def test_save_as_cancel_keeps_identity_and_draft_and_unlocks(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    assert h.action('save_as').code == 'path_required'
    reply = h.cancel_picker()

    assert reply.code == 'cancelled'
    assert h.transaction is None
    state = h.state
    assert state.document == old
    assert state.dirty is True
    assert state.raw['log.max_log_files'] == '16'
    assert h.session.path == h.path
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_save_as_failure_keeps_identity_and_draft_and_unlocks(
        h, monkeypatch, tmp_path):
    persistence = h.session.persistence
    real = persistence.saver
    failing = {'enabled': True}

    def saver(document, destination, *, expected_fingerprint):
        if failing['enabled']:
            raise ConfigSaveError('磁盘已满')
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(persistence, 'saver', saver)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()
    target = tmp_path / 'copy.yaml'

    h.action('save_as')
    reply = h.pick(target)

    assert reply.status == 'error'
    assert reply.code == 'failed'
    assert h.transaction is None
    assert not target.exists()
    assert h.state.document == old
    assert h.state.dirty is True
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert _notice_codes(h.state) == ['save_as_failed']
    h.advance(1000)
    assert _notice_codes(h.state) == ['save_as_failed']
    assert h.edit('log.max_log_files', '17').status == 'ok'

    h.action('save_as')
    assert h.pick(target).code == 'failed'
    assert _notice_codes(h.state) == ['save_as_failed']

    h.action('save_as')
    failing['enabled'] = False
    assert h.pick(target).code == 'completed'
    assert target.exists()


def test_save_as_overwrite_confirmation_then_target_change_blocked(
        h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    target = tmp_path / 'existing.yaml'
    target.write_text('monitor: {target: old.exe}\n', encoding='utf-8')
    old = h.state.document
    original = h.path.read_bytes()

    h.action('save_as')
    reply = h.pick(target)

    assert reply.code == 'overwrite_required'
    assert h.transaction['phase'] == 'awaiting_overwrite'
    assert h.transaction['expected_fingerprint'] is not None

    changed = 'monitor: {target: changed.exe}\n'
    target.write_text(changed, encoding='utf-8')
    blocked = h.answer('overwrite')

    assert blocked.status == 'error'
    assert blocked.code == 'blocked'
    assert h.transaction is None
    assert target.read_text(encoding='utf-8') == changed
    assert h.state.document == old
    assert h.state.dirty is True
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert 'save_as_conflict' in _notice_codes(h.state)
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_save_as_absent_target_appearing_is_blocked(
        h, monkeypatch, tmp_path):
    persistence = h.session.persistence
    real = persistence.saver
    target = tmp_path / 'later.yaml'

    def racing(document, destination, *, expected_fingerprint):
        destination.write_text('appeared: true\n', encoding='utf-8')
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(persistence, 'saver', racing)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    h.action('save_as')
    reply = h.pick(target)

    assert reply.status == 'error'
    assert reply.code == 'blocked'
    assert h.transaction is None
    assert target.read_text(encoding='utf-8') == 'appeared: true\n'
    assert h.state.document == old
    assert h.state.dirty is True
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert 'save_as_conflict' in _notice_codes(h.state)


def test_save_as_uses_persistence_saver(h, monkeypatch, tmp_path):
    persistence = h.session.persistence
    real = persistence.saver
    calls = []

    def saver(document, destination, *, expected_fingerprint):
        calls.append((str(destination), expected_fingerprint))
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(persistence, 'saver', saver)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.action('save_as')
    target = tmp_path / 'via.yaml'

    completed = h.pick(target)

    assert completed.code == 'completed'
    assert calls == [(str(target), None)]
    assert read_document(target).tree['log']['max_log_files'] == '16'


def test_save_as_relative_path_requires_resolution_confirmation(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    (tmp_path / 'nested').mkdir()
    old = h.state.document

    h.action('save_as')
    reply = h.pick('nested/out')

    assert reply.code == 'confirmation_required'
    assert h.transaction['phase'] == 'awaiting_choice'
    assert h.transaction['options'] == ['confirm', 'cancel']
    assert h.transaction['path'] == str(tmp_path / 'nested' / 'out.yaml')
    assert not (tmp_path / 'nested' / 'out.yaml').exists()
    assert h.edit('log.max_log_files', '17').code == 'locked'

    accepted = h.answer('confirm')
    assert accepted.code == 'completed'
    assert (tmp_path / 'nested' / 'out.yaml').exists()
    assert h.state.document.generation == old.generation + 1


def test_pending_timer_cancelled_during_protection(h):
    h.edit('log.max_log_files', '16')
    original = h.path.read_bytes()

    h.action('save_as')
    h.advance(1000)

    assert h.writes == 0
    assert h.path.read_bytes() == original

    h.cancel_picker()
    h.advance(500)
    h.wait_save()
    assert h.writes == 1


def test_incomplete_save_as_does_not_open_picker(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '-')

    reply = h.action('save_as')

    assert reply.status == 'error'
    assert reply.code == 'incomplete'
    assert h.transaction is None
    assert h.dialogs.requests == []
    assert h.writes == 0


def test_discard_then_picker_cancel_keeps_draft(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    begin = h.action('open')

    assert begin.code == 'confirmation_required'
    assert h.transaction['kind'] == 'open'
    assert h.transaction['options'] == ['save', 'discard', 'cancel']
    assert h.dialogs.requests == []

    advanced = h.answer('discard')

    assert advanced.code == 'path_required'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.dialogs.requests == ['open']
    assert h.edit('log.max_log_files', '17').code == 'locked'

    cancelled = h.cancel_picker()

    assert cancelled.code == 'cancelled'
    assert h.transaction is None
    state = h.state
    assert state.document == old
    assert state.dirty is True
    assert state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.spawned == []
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_discard_then_read_failure_keeps_draft(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    h.action('open')
    h.answer('discard')
    reply = h.pick(tmp_path / 'missing.yaml')

    assert reply.status == 'error'
    assert reply.code == 'failed'
    assert h.transaction is None
    state = h.state
    assert state.document == old
    assert state.dirty is True
    assert state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.spawned == []
    assert _notice_codes(state) == ['open_failed']
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_stale_or_duplicate_answer_rejected(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    h.action('open')
    active = h.transaction

    stale = h.answer('discard', revision=active['revision'] + 1)
    assert stale.code == 'stale_revision'
    wrong_id = h.answer('discard', transaction_id='bogus')
    assert wrong_id.code == 'stale_transaction'
    wrong_key = h.answer(
        'discard',
        document=DocumentKey(old.document_id, old.generation - 1))
    assert wrong_key.code == 'stale_document'
    wrong_choice = h.answer('bogus')
    assert wrong_choice.code == 'unexpected_choice'
    assert h.transaction['phase'] == 'awaiting_choice'
    assert h.dialogs.requests == []

    assert h.answer('discard').code == 'path_required'
    duplicate = h.answer('discard')
    assert duplicate.code == 'unexpected_choice'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.dialogs.requests == ['open']

    h.cancel_picker()
    assert h.answer('discard').code == 'no_transaction'
    assert h.state.document == old
    assert h.state.dirty is True
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0


def test_external_change_during_picker_records_only(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document

    h.action('open')
    h.answer('discard')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)

    during = h.state
    assert during.document == old
    assert during.dirty is True
    assert during.conflict is not None
    assert during.save_status == 'conflict'
    assert during.raw['log.max_log_files'] == '16'
    assert during.transaction['phase'] == 'awaiting_path'
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.writes == 0

    h.cancel_picker()

    after = h.state
    assert after.document == old
    assert after.conflict is not None
    assert after.save_status == 'conflict'
    assert after.transaction['kind'] == 'conflict'
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.writes == 0


def test_external_change_during_test_confirmation_records_only(h):
    h.action('set_preferences', auto_save=False)
    h.set_test({'active': True, 'kind': 'capture', 'status': 'running'})
    old = h.state.document

    begin = h.action('close')
    assert begin.code == 'test_required'
    assert h.transaction['phase'] == 'awaiting_test'

    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)

    during = h.state
    assert during.transaction['kind'] == 'close'
    assert during.transaction['phase'] == 'awaiting_test'
    assert during.document == old
    assert during.revision == 0
    assert during.dirty is False
    assert during.test is not None
    assert during.test['active'] is True
    assert h.path.read_text(encoding='utf-8') == changed

    cancelled = h.answer('cancel')

    assert cancelled.code == 'cancelled'
    assert h.session.exit_requested is False
    after = h.state
    assert after.transaction is None
    assert after.document.generation == old.generation + 1
    assert after.revision == 0
    assert after.dirty is False
    assert after.test is None
    assert after.conflict is None
    assert after.raw['log.max_log_files'] == '16'
    assert h.writes == 0


def test_cancel_close_preserves_real_running_test_until_reaped(h):
    """取消关闭后外部变更不得在回收前替换活动测试的文档。"""
    h.start_test('capture')
    request = h.session.test_service.request
    assert h.action('close').code == 'test_required'
    h.external_write(_changed_text(h))
    h.advance(1000)

    assert h.answer('cancel').code == 'cancelled'
    assert h.session.document_key == request.document
    assert h.session.test_service.active is True
    assert h.state.test['active'] is True
    assert h.session.exit_requested is False
    h.reap('success')
    assert h.state.test['result']['status'] == 'success'


def test_reload_stops_original_operation(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document

    h.action('open')
    h.answer('discard')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)
    h.cancel_picker()
    assert h.transaction['kind'] == 'conflict'
    requested = list(h.dialogs.requests)

    reloaded = h.answer('reload')

    assert reloaded.status == 'ok'
    assert reloaded.code == 'reloaded'
    assert h.transaction is None
    state = h.state
    assert state.document.document_id == old.document_id
    assert state.document.generation == old.generation + 1
    assert state.revision == 0
    assert state.acknowledged_seq == 0
    assert state.dirty is False
    assert state.save_status == 'saved'
    assert state.conflict is None
    assert state.raw['log.max_log_files'] == '16'
    assert h.dialogs.requests == requested
    assert h.writes == 0
    assert h.spawned == []


def test_open_save_success_continues_to_picker(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    h.action('open')
    reply = h.answer('save')

    assert reply.status == 'ok'
    assert reply.code == 'path_required'
    assert h.transaction['kind'] == 'open'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.dialogs.requests == ['open']
    state = h.state
    assert state.document == old
    assert state.dirty is False
    assert h.writes == 1
    assert h.path.read_bytes() != original
    assert read_document(h.path).tree['log']['max_log_files'] == '16'

    other = tmp_path / 'other.yaml'
    other.write_text('monitor: {target: other.exe}\n', encoding='utf-8')
    completed = h.pick(other)

    assert completed.code == 'completed'
    assert h.session.path == other
    assert h.state.raw['monitor.target'] == 'other.exe'
    assert h.state.dirty is False


def test_new_save_success_continues_to_picker(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document
    original = h.path.read_bytes()

    h.action('new')
    reply = h.answer('save')

    assert reply.status == 'ok'
    assert reply.code == 'path_required'
    assert h.transaction['kind'] == 'new'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.dialogs.requests == ['new']
    assert h.state.document == old
    assert h.state.dirty is False
    assert h.writes == 1
    assert h.path.read_bytes() != original

    target = tmp_path / 'fresh.yaml'
    completed = h.pick(target)

    assert completed.code == 'completed'
    assert h.state.document.document_id != old.document_id
    assert h.session.path == target
    assert read_document(target).tree['monitor']['target'] == 'notepad.exe'
    assert h.state.raw['log.max_log_files'] == '15'


def test_new_same_path_requires_explicit_overwrite(h):
    """新建配置选回当前文件也须先确认覆盖。"""
    original = h.path.read_bytes()
    h.action('new')
    reply = h.pick(h.path)

    assert reply.code == 'overwrite_required'
    assert h.transaction['phase'] == 'awaiting_overwrite'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    cancelled = h.answer('cancel')
    assert cancelled.code == 'cancelled'
    assert h.path.read_bytes() == original


def test_conflict_save_as_requires_different_path(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    old = h.state.document

    h.external_write(_changed_text(h))
    h.advance(1000)
    assert h.state.conflict is not None
    assert h.transaction['kind'] == 'conflict'
    assert h.transaction['options'] == ['reload', 'save_as', 'defer']

    begun = h.answer('save_as')
    assert begun.code == 'path_required'
    assert h.transaction['kind'] == 'save_as'

    same = h.pick(h.path)
    assert same.status == 'error'
    assert same.code == 'same_path'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.state.dirty is True
    assert h.state.conflict is not None

    target = tmp_path / 'resolved.yaml'
    completed = h.pick(target)

    assert completed.code == 'completed'
    state = h.state
    assert state.conflict is None
    assert state.document.document_id == old.document_id
    assert state.document.generation == old.generation + 1
    assert h.session.path == target
    assert target.exists()
    assert read_document(target).tree['log']['max_log_files'] == '16'
    assert h.writes == 0


def test_unreadable_disk_rejects_save_as_to_same_path(h):
    h.action('set_preferences', auto_save=False)
    h.external_write('monitor: [')
    h.advance(1000)

    assert h.state.save_status == 'unreadable'
    assert h.transaction['kind'] == 'conflict'
    assert h.answer('save_as').code == 'path_required'

    same = h.pick(h.path)

    assert same.code == 'same_path'
    assert h.dialogs.requests == ['save_as', 'save_as']
    assert h.path.read_text(encoding='utf-8') == 'monitor: ['
    assert h.writes == 0

    assert h.cancel_picker().code == 'cancelled'
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_same_path_save_as_reopens_picker_and_cancel_unlocks(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)

    begun = h.answer('save_as')
    assert begun.code == 'path_required'

    same = h.pick(h.path)

    assert same.status == 'error'
    assert same.code == 'same_path'
    assert h.transaction['kind'] == 'save_as'
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.dialogs.requests == ['save_as', 'save_as']

    cancelled = h.cancel_picker()

    assert cancelled.code == 'cancelled'
    assert h.transaction['kind'] == 'conflict'
    assert h.edit('log.max_log_files', '17').status == 'ok'
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.writes == 0
    assert h.answer('reload').code == 'reloaded'
    assert h.state.conflict is None


def test_conflict_allows_field_edit_and_blocks_list_and_launch(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.external_write(_changed_text(h))
    h.advance(1000)

    assert h.edit('log.max_log_files', '17').status == 'ok'
    assert h.transaction['kind'] == 'conflict'
    assert h.action('list_add', payload={}).code == 'conflict'
    assert h.action('list_delete', payload={}).code == 'conflict'
    assert h.action('launch_cli', payload={}).code == 'conflict'
    assert h.action('prepare_test', payload={}).code == 'conflict'
    assert h.action('save').code == 'conflict'
    assert h.writes == 0


def test_conflict_defer_keeps_menu_and_allows_resolution(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)

    assert h.action('cancel_transaction').code == 'unexpected_choice'

    reply = h.answer('defer')

    assert reply.status == 'ok'
    assert reply.code == 'deferred'
    assert h.transaction['kind'] == 'conflict'
    assert h.transaction['choice'] is None
    assert h.state.conflict is not None
    assert h.state.save_status == 'conflict'
    assert h.edit('log.max_log_files', '17').status == 'ok'
    assert h.action('save').code == 'conflict'
    assert h.writes == 0

    begun = h.answer('save_as')
    assert begun.code == 'path_required'
    assert h.transaction['kind'] == 'save_as'
    assert h.cancel_picker().code == 'cancelled'
    assert h.transaction['kind'] == 'conflict'
    assert h.answer('reload').code == 'reloaded'
    assert h.state.conflict is None
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.writes == 0


def test_conflict_save_as_with_incomplete_input_keeps_menu(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.external_write(_changed_text(h))
    h.advance(1000)
    h.edit('log.max_log_files', '-')

    reply = h.answer('save_as')

    assert reply.status == 'error'
    assert reply.code == 'incomplete'
    assert h.transaction['kind'] == 'conflict'
    assert h.transaction['options'] == ['reload', 'save_as', 'defer']
    assert h.dialogs.requests == []
    assert h.state.raw['log.max_log_files'] == '-'
    assert h.writes == 0


def test_conflict_menu_blocks_other_file_actions(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)
    assert h.transaction['kind'] == 'conflict'
    requested = list(h.dialogs.requests)

    h.edit('log.max_log_files', '-')
    for name in ('open', 'new', 'save_as'):
        rejected = h.action(name)
        assert rejected.status == 'error'
        assert rejected.code == 'busy'

    assert h.transaction['kind'] == 'conflict'
    assert h.dialogs.requests == requested
    assert h.state.raw['log.max_log_files'] == '-'
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.writes == 0
    assert h.spawned == []


def test_new_write_failure_keeps_old_document(h, monkeypatch, tmp_path):
    def saver(document, destination, *, expected_fingerprint):
        raise ConfigSaveError('磁盘已满')

    monkeypatch.setattr(h.session.persistence, 'saver', saver)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.set_test({'active': False, 'kind': 'capture', 'status': 'success'})
    old = h.state.document
    original = h.path.read_bytes()
    target = tmp_path / 'fresh.yaml'

    h.action('new')
    assert h.answer('discard').code == 'path_required'
    reply = h.pick(target)

    assert reply.status == 'error'
    assert reply.code == 'failed'
    assert h.transaction is None
    state = h.state
    assert state.document == old
    assert state.dirty is True
    assert state.raw['log.max_log_files'] == '16'
    assert state.test is not None
    assert h.session.path == h.path
    assert not target.exists()
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.spawned == []
    assert _notice_codes(state) == ['new_failed']


def test_new_success_switches_and_clears_old_results(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.set_test({'active': False, 'kind': 'capture', 'status': 'success'})
    old = h.state.document
    original = h.path.read_bytes()
    target = tmp_path / 'fresh.yaml'

    h.action('new')
    advanced = h.answer('discard')
    assert advanced.code == 'path_required'
    completed = h.pick(target)

    assert completed.code == 'completed'
    state = h.state
    assert state.document.document_id != old.document_id
    assert state.document.generation == 1
    assert state.revision == 0
    assert state.acknowledged_seq == 0
    assert state.dirty is False
    assert state.test is None
    assert state.raw['log.max_log_files'] == '15'
    assert h.session.path == target
    assert target.exists()
    assert read_document(target).tree['monitor']['target'] == 'notepad.exe'
    assert h.path.read_bytes() == original
    assert h.writes == 0


def test_close_discard_then_test_exit_cancel_keeps_both(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.set_test({'active': True, 'kind': 'capture', 'status': 'running'})
    old = h.state.document

    begin = h.action('close')

    assert begin.code == 'confirmation_required'
    assert h.transaction['kind'] == 'close'
    assert h.transaction['options'] == ['save', 'discard', 'cancel']

    advanced = h.answer('discard')

    assert advanced.code == 'test_required'
    assert h.transaction['phase'] == 'awaiting_test'
    assert h.transaction['options'] == ['end_test', 'cancel']

    cancelled = h.answer('cancel')

    assert cancelled.code == 'cancelled'
    assert h.transaction is None
    state = h.state
    assert state.document == old
    assert state.dirty is True
    assert state.raw['log.max_log_files'] == '16'
    assert state.test is not None
    assert state.test['active'] is True
    assert h.session.exit_requested is False
    assert h.writes == 0
    assert h.spawned == []
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_close_clean_without_test_exits(h):
    reply = h.action('close')

    assert reply.status == 'ok'
    assert reply.code == 'completed'
    assert h.transaction is None
    assert h.session.exit_requested is True
    assert h.state.dirty is False
    assert h.writes == 0
    assert h.spawned == []


def test_close_clean_with_test_requires_confirmation(h):
    h.set_test({'active': True, 'kind': 'capture', 'status': 'running'})

    begin = h.action('close')

    assert begin.code == 'test_required'
    assert h.transaction['kind'] == 'close'
    assert h.transaction['phase'] == 'awaiting_test'

    completed = h.answer('end_test')

    assert completed.code == 'completed'
    assert h.session.exit_requested is True
    assert h.state.test is not None
    assert h.writes == 0


def test_close_save_success_proceeds_to_test_confirmation(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.set_test({'active': True, 'kind': 'capture', 'status': 'running'})
    original = h.path.read_bytes()

    h.action('close')
    reply = h.answer('save')

    assert reply.status == 'ok'
    assert reply.code == 'test_required'
    assert h.state.dirty is False
    assert h.transaction['phase'] == 'awaiting_test'
    assert h.writes == 1
    assert h.path.read_bytes() != original
    assert read_document(h.path).tree['log']['max_log_files'] == '16'
    assert h.session.exit_requested is False


def test_close_save_failure_keeps_confirmation(h, monkeypatch):
    def saver(document, destination, *, expected_fingerprint):
        raise ConfigSaveError('磁盘已满')

    monkeypatch.setattr(h.session.persistence, 'saver', saver)
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    original = h.path.read_bytes()

    h.action('close')
    reply = h.answer('save')

    assert reply.status == 'error'
    assert reply.code == 'failed'
    assert h.transaction['kind'] == 'close'
    assert h.transaction['phase'] == 'awaiting_choice'
    assert h.state.dirty is True
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.session.exit_requested is False

    assert h.answer('cancel').code == 'cancelled'
    assert h.transaction is None
    assert h.session.exit_requested is False


def test_edit_invalidates_close_confirmation(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.action('close')
    assert h.transaction['kind'] == 'close'

    accepted = h.edit('log.max_log_files', '17')

    assert accepted.status == 'ok'
    assert h.transaction is None
    assert h.answer('discard').code == 'no_transaction'
    assert h.state.dirty is True
    assert h.state.raw['log.max_log_files'] == '17'
    assert h.session.exit_requested is False


def test_test_active_blocks_file_switch_but_allows_save(h):
    h.action('set_preferences', auto_save=False)
    h.set_test({'active': True, 'kind': 'capture', 'status': 'running'})
    h.edit('log.max_log_files', '16')
    h.edit('log.max_log_files', '17')

    assert h.action('new').code == 'test_active'
    assert h.action('open').code == 'test_active'
    assert h.action('save_as').code == 'test_active'
    assert h.dialogs.requests == []
    assert h.writes == 0

    assert h.action('save').code == 'saving'
    h.wait_save()
    assert h.writes == 1
    assert h.state.dirty is False
    assert h.state.test['active'] is True

    assert h.action('open').code == 'test_active'
    assert h.action('new').code == 'test_active'
    assert h.transaction is None


def test_conflict_close_discard_exits_and_keeps_conflict(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)
    assert h.transaction['kind'] == 'conflict'

    begin = h.action('close')

    assert begin.status == 'ok'
    assert begin.code == 'confirmation_required'
    assert h.transaction['kind'] == 'close'

    discarded = h.answer('discard')

    assert discarded.status == 'ok'
    assert discarded.code == 'completed'
    assert h.session.exit_requested is True
    state = h.state
    assert state.dirty is True
    assert state.conflict is not None
    assert state.raw['log.max_log_files'] == '16'
    assert state.transaction is None
    assert h.writes == 0
    assert h.spawned == []
    assert h.path.read_text(encoding='utf-8') == changed


def test_conflict_close_cancel_restores_menu(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)

    h.action('close')
    cancelled = h.answer('cancel')

    assert cancelled.status == 'ok'
    assert cancelled.code == 'cancelled'
    assert h.session.exit_requested is False
    assert h.transaction['kind'] == 'conflict'
    assert h.transaction['options'] == ['reload', 'save_as', 'defer']
    assert h.state.dirty is True
    assert h.edit('log.max_log_files', '17').status == 'ok'
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.writes == 0

    begun = h.answer('save_as')
    assert begun.code == 'path_required'
    assert h.cancel_picker().code == 'cancelled'
    assert h.answer('reload').code == 'reloaded'
    assert h.state.conflict is None


def test_conflict_close_save_enters_save_as_with_new_path(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)
    original = h.path.read_bytes()

    h.action('close')
    saved = h.answer('save')

    assert saved.status == 'ok'
    assert saved.code == 'path_required'
    assert h.transaction['kind'] == 'save_as'

    same = h.pick(h.path)
    assert same.code == 'same_path'
    assert h.dialogs.requests == ['save_as', 'save_as']

    target = tmp_path / 'exit.yaml'
    completed = h.pick(target)

    assert completed.status == 'ok'
    assert completed.code == 'completed'
    assert h.session.exit_requested is True
    assert read_document(target).tree['log']['max_log_files'] == '16'
    assert h.path.read_bytes() == original
    assert h.writes == 0
    assert h.state.conflict is None
    assert h.session.path == target


def test_conflict_close_edit_discards_conflict_backup(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)
    stale_id = h.transaction['id']

    h.action('close')
    assert h.transaction['kind'] == 'close'

    assert h.edit('log.max_log_files', '17').status == 'ok'
    assert h.transaction is None
    assert h.session.transactions._conflict_backup is None

    assert h.action('close').code == 'confirmation_required'
    cancelled = h.answer('cancel')

    assert cancelled.code == 'cancelled'
    assert h.session.exit_requested is False
    assert h.session.transactions._conflict_backup is None
    assert h.transaction['kind'] == 'conflict'
    assert h.transaction['id'] != stale_id
    assert h.transaction['revision'] == h.state.revision
    assert h.state.dirty is True
    assert h.path.read_text(encoding='utf-8') == changed
    assert h.answer('reload').code == 'reloaded'
    assert h.state.conflict is None


def test_conflict_close_save_success_does_not_revive_menu(h, tmp_path):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    changed = _changed_text(h)
    h.external_write(changed)
    h.advance(1000)
    h.set_test({'active': True, 'kind': 'capture', 'status': 'running'})

    h.action('close')
    assert h.answer('save').code == 'path_required'
    target = tmp_path / 'exit.yaml'
    asked = h.pick(target)

    assert asked.code == 'test_required'
    assert h.transaction['kind'] == 'close'
    assert h.session.transactions._conflict_backup is None
    assert read_document(target).tree['log']['max_log_files'] == '16'
    assert h.state.conflict is None

    cancelled = h.answer('cancel')

    assert cancelled.status == 'ok'
    assert cancelled.code == 'cancelled'
    assert h.session.exit_requested is False
    assert h.transaction is None
    assert h.session.transactions._conflict_backup is None
    assert h.state.conflict is None
    blocked = h.action('save_as')
    assert blocked.code == 'test_active'

    h.session._test = None
    assert h.action('save_as').code == 'path_required'
    h.cancel_picker()


def test_close_during_save_returns_busy_then_exits_after_unlock(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    persistence = h.session.persistence
    real = persistence.saver
    started = threading.Event()
    release = threading.Event()
    calls = []

    def saver(document, destination, *, expected_fingerprint):
        calls.append(destination)
        started.set()
        release.wait(timeout=5)
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)

    persistence.saver = saver
    try:
        assert h.action('save').code == 'saving'
        assert started.wait(timeout=5), '保存未进入写入阶段'

        busy = h.action('close')

        assert busy.status == 'error'
        assert busy.code == 'busy'
        assert h.transaction is None
        assert len(calls) == 1

        release.set()
        h.wait_save()
    finally:
        release.set()
        persistence.saver = real
    h.session.persistence.wait_for_save()

    assert len(calls) == 1
    assert h.writes == 1
    assert h.state.dirty is False
    assert h.state.save_status == 'saved'

    completed = h.action('close')

    assert completed.status == 'ok'
    assert completed.code == 'completed'
    assert h.session.exit_requested is True
    assert h.writes == 1


def test_exit_waits_for_save_before_requesting_exit(h):
    observed = {}
    persistence = h.session.persistence
    original = persistence.wait_for_save

    def tracked(timeout=5.0):
        observed['exit_before_wait'] = h.session.exit_requested
        return original(timeout)

    persistence.wait_for_save = tracked
    try:
        reply = h.action('close')
    finally:
        persistence.wait_for_save = original

    assert reply.status == 'ok'
    assert reply.code == 'completed'
    assert observed['exit_before_wait'] is False
    assert h.session.exit_requested is True
    assert h.writes == 0


def test_save_without_path_enters_save_as_transaction(tmp_path):
    selector = _Selector()
    session = Session(
        new_document(), clock=_Clock(),
        preferences_path=tmp_path / 'gui.ini',
        dialogs=selector, program_dir=tmp_path)
    dispatcher = Dispatcher(session)
    try:
        state = dispatcher.snapshot()
        reply = dispatcher.submit({
            'type': 'action',
            'request_id': 'save-1',
            'document': document_key_to_dict(state.document),
            'acknowledged_seq': state.acknowledged_seq,
            'name': 'save',
            'payload': {},
        })

        assert reply.status == 'ok'
        assert reply.code == 'path_required'
        transaction = dispatcher.snapshot().transaction
        assert transaction['kind'] == 'save_as'
        assert selector.requests == ['save_as']

        target = tmp_path / 'fresh.yaml'
        saved = dispatcher.post(DialogCompleted(
            transaction['id'], state.document, state.revision, str(target)))

        assert saved.code == 'completed'
        assert target.exists()
        assert dispatcher.snapshot().dirty is False
        assert dispatcher.snapshot().revision == 0
    finally:
        dispatcher.close()


def test_pathless_close_save_enters_save_as_then_asks_test(tmp_path):
    session, dispatcher, selector = _pathless_session(tmp_path)
    try:
        assert dispatcher.submit(_edit_command(dispatcher, '16')).code == 'applied'
        session._test = {'active': True, 'kind': 'capture', 'status': 'running'}

        begin = dispatcher.submit(_action_command(dispatcher, 'close'))
        assert begin.code == 'confirmation_required'

        saved = dispatcher.submit(_confirm_command(dispatcher, 'save'))
        assert saved.code == 'path_required'
        assert saved.state.transaction['kind'] == 'save_as'
        assert selector.requests == ['save_as']

        target = tmp_path / 'saved.yaml'
        asked = dispatcher.post(DialogCompleted(
            saved.state.transaction['id'], saved.state.document,
            saved.state.revision, str(target)))

        assert asked.code == 'test_required'
        assert read_document(target).tree['log']['max_log_files'] == '16'
        assert dispatcher.snapshot().test is not None
        assert session.path == target

        done = dispatcher.submit(_confirm_command(dispatcher, 'end_test'))

        assert done.code == 'completed'
        assert session.exit_requested is True
    finally:
        dispatcher.close()


def test_pathless_open_save_enters_save_as_then_continues(tmp_path):
    session, dispatcher, selector = _pathless_session(tmp_path)
    try:
        assert dispatcher.submit(_edit_command(dispatcher, '16')).code == 'applied'

        begin = dispatcher.submit(_action_command(dispatcher, 'open'))
        assert begin.code == 'confirmation_required'

        saved = dispatcher.submit(_confirm_command(dispatcher, 'save'))
        assert saved.code == 'path_required'
        assert saved.state.transaction['kind'] == 'save_as'

        target = tmp_path / 'saved.yaml'
        resumed = dispatcher.post(DialogCompleted(
            saved.state.transaction['id'], saved.state.document,
            saved.state.revision, str(target)))

        assert resumed.code == 'path_required'
        assert resumed.state.transaction['kind'] == 'open'
        assert resumed.state.transaction['phase'] == 'awaiting_path'
        assert selector.requests == ['save_as', 'open']
        assert read_document(target).tree['log']['max_log_files'] == '16'

        other = tmp_path / 'other.yaml'
        other.write_text('monitor: {target: other.exe}\n', encoding='utf-8')
        completed = dispatcher.post(DialogCompleted(
            resumed.state.transaction['id'], resumed.state.document,
            resumed.state.revision, str(other)))

        assert completed.code == 'completed'
        assert session.path == other
        assert dispatcher.snapshot().raw['monitor.target'] == 'other.exe'
        assert dispatcher.snapshot().dirty is False
    finally:
        dispatcher.close()


def test_pathless_save_cancel_restores_original_prompt(tmp_path):
    session, dispatcher, selector = _pathless_session(tmp_path)
    try:
        assert dispatcher.submit(_edit_command(dispatcher, '16')).code == 'applied'
        dispatcher.submit(_action_command(dispatcher, 'open'))

        saved = dispatcher.submit(_confirm_command(dispatcher, 'save'))
        assert saved.code == 'path_required'

        cancelled = dispatcher.post(DialogCompleted(
            saved.state.transaction['id'], saved.state.document,
            saved.state.revision, None))

        assert cancelled.code == 'confirmation_required'
        state = dispatcher.snapshot()
        assert state.transaction['kind'] == 'open'
        assert state.transaction['phase'] == 'awaiting_choice'
        assert state.transaction['options'] == ['save', 'discard', 'cancel']
        assert state.dirty is True
        assert state.raw['log.max_log_files'] == '16'
        assert session.path is None
        assert selector.requests == ['save_as']
    finally:
        dispatcher.close()


def test_pathless_save_dialog_failure_is_not_cancel(tmp_path):
    """文件对话框未打开（失败）必须终止事务为失败，不能冒充取消。"""
    session, dispatcher, selector = _pathless_session(tmp_path)
    try:
        state = dispatcher.snapshot()
        reply = dispatcher.submit({
            'type': 'action',
            'request_id': 'save-1',
            'document': document_key_to_dict(state.document),
            'acknowledged_seq': state.acknowledged_seq,
            'name': 'save',
            'payload': {},
        })

        assert reply.code == 'path_required'
        transaction = dispatcher.snapshot().transaction
        failed = dispatcher.post(DialogCompleted(
            transaction['id'], state.document, state.revision, None,
            failed=True))

        assert failed.status == 'error'
        assert failed.code == 'failed'
        assert dispatcher.snapshot().transaction is None
        assert 'path_unavailable' in _notice_codes(dispatcher.snapshot())
    finally:
        dispatcher.close()
