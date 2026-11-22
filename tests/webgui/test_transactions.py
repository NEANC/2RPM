from modules.config_document import ConfigSaveError
from modules.config_document import new_document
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
    import modules.webgui.transactions as transactions_module

    real = transactions_module.save_document
    failing = {'enabled': True}

    def saver(document, destination, *, expected_fingerprint):
        if failing['enabled']:
            raise ConfigSaveError('磁盘已满')
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(transactions_module, 'save_document', saver)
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
