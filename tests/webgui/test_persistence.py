import io
import threading

import pytest

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_document import ConfigSaveError
from modules.config_document import new_document
from modules.config_document import read_document
from modules.webgui.contracts import EditCommand
from modules.webgui.contracts import FieldRef
from modules.webgui.persistence import AUTO_SAVE_DELAY_MS
from modules.webgui.session import Session


class Clock:
    """测试用虚拟时钟，单位为毫秒。"""

    def __init__(self):
        self._now = 0

    def now_ms(self):
        return self._now

    def advance(self, milliseconds):
        self._now += milliseconds


def _write_config(path):
    stream = io.StringIO()
    _make_write_yaml().dump(
        get_default_config(for_file_creation=True), stream)
    path.write_text(stream.getvalue(), encoding='utf-8')
    return path


def _changed_text(h):
    text = h.path.read_text(encoding='utf-8')
    changed = text.replace('max_log_files: 15', 'max_log_files: 16')
    assert changed != text
    return changed


def _session(path, clock=None):
    return Session(
        read_document(path), clock=clock or Clock(),
        preferences_path=path.parent / 'gui.ini')


def _edit(session, field, raw, seq=1):
    key = session.state_view().document
    return session.apply_edit(EditCommand(
        f'edit-{seq}', key, seq, FieldRef(tuple(field.split('.')), None), raw))


def _blocking_saver(real, started, release):
    def saver(document, destination, *, expected_fingerprint):
        started.set()
        if not release.wait(timeout=5):
            raise ConfigSaveError('测试等待超时')
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)
    return saver


def test_auto_save_writes_after_500ms(h):
    h.edit('log.max_log_files', '16')
    h.advance(499)
    assert h.writes == 0
    h.advance(1)
    assert h.writes == 1
    assert h.state.dirty is False
    assert h.state.save_status == 'saved'

    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '17')
    h.advance(2000)
    assert h.writes == 1
    assert h.state.dirty is True
    assert h.state.raw['log.max_log_files'] == '17'


def test_auto_save_skips_incomplete_and_resumes_on_complete(h):
    h.edit('log.max_log_files', '16')
    h.edit('log.max_log_files', '-')
    h.advance(1000)
    assert h.writes == 0

    h.edit('log.max_log_files', '17')
    h.advance(499)
    assert h.writes == 0
    h.advance(1)
    assert h.writes == 1


def test_disable_cancels_pending_not_completed_write(h):
    h.edit('log.max_log_files', '16')
    started = threading.Event()
    release = threading.Event()
    persistence = h.session.persistence
    persistence.saver = _blocking_saver(
        persistence.saver, started, release)
    outcomes = {}

    advance_thread = threading.Thread(
        target=lambda: h.dispatcher.advance(AUTO_SAVE_DELAY_MS), daemon=True)
    advance_thread.start()
    assert started.wait(timeout=5), '自动保存在 500 ms 时未启动'

    disable_thread = threading.Thread(
        target=lambda: outcomes.setdefault(
            'disable', h.action('set_preferences', auto_save=False)),
        daemon=True)
    disable_thread.start()
    release.set()
    advance_thread.join(timeout=5)
    disable_thread.join(timeout=5)
    assert not advance_thread.is_alive()
    assert not disable_thread.is_alive()

    assert outcomes['disable'].code == 'accepted'
    assert h.writes == 1
    assert h.session.preferences.auto_save is False
    assert h.state.save_status == 'saved'

    h.advance(2000)
    assert h.writes == 1


def test_enable_schedules_existing_eligible_draft(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.advance(2000)
    assert h.writes == 0

    h.action('set_preferences', auto_save=True)
    h.advance(499)
    assert h.writes == 0
    h.advance(1)
    assert h.writes == 1


@pytest.mark.parametrize('auto_save', [True, False])
def test_external_check_every_1000ms_in_both_modes(h, auto_save):
    h.action('set_preferences', auto_save=auto_save)
    before = h.state.document
    h.external_write(_changed_text(h))

    h.advance(999)
    assert h.state.document == before

    h.advance(1)
    assert h.state.document.generation == before.generation + 1
    assert h.state.save_status == 'saved'
    assert h.writes == 0


def test_dirty_external_change_keeps_raw(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    external = _changed_text(h)
    h.external_write(external)

    h.advance(999)
    assert h.state.save_status == 'dirty'

    h.advance(1)
    state = h.state
    assert state.save_status == 'conflict'
    assert state.conflict is not None
    assert state.raw['log.max_log_files'] == '16'
    assert h.path.read_text(encoding='utf-8') == external
    assert h.writes == 0

    reply = h.action('save')
    assert reply.code == 'conflict'
    assert h.writes == 0
    assert h.path.read_text(encoding='utf-8') == external


def test_clean_external_reload_changes_generation(h):
    old = h.state.document
    external = _changed_text(h)
    h.external_write(external)

    h.advance(1000)

    state = h.state
    assert state.document.document_id == old.document_id
    assert state.document.generation == old.generation + 1
    assert state.revision == 0
    assert state.acknowledged_seq == 0
    assert state.dirty is False
    assert state.save_status == 'saved'
    assert state.raw['log.max_log_files'] == '16'
    assert h.writes == 0


def test_unreadable_disk_blocks_overwrite(h):
    original = h.path.read_text(encoding='utf-8')
    h.external_write('monitor: [')
    h.advance(1000)
    assert h.state.save_status == 'unreadable'
    blocked = h.path.read_bytes()

    h.edit('log.max_log_files', '16')
    h.advance(500)
    assert h.state.save_status == 'unreadable'
    assert h.writes == 0

    reply = h.action('save')
    assert reply.code == 'conflict'
    assert reply.state.save_status == 'unreadable'
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.path.read_bytes() == blocked
    assert h.writes == 0

    recovered = original.replace('max_log_files: 15', 'max_log_files: 20')
    assert recovered != original
    h.external_write(recovered)
    h.advance(1000)
    assert h.state.save_status == 'conflict'
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.writes == 0


def test_failure_notice_once_until_new_attempt(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')

    def fail(_document, _destination, *, expected_fingerprint):
        raise ConfigSaveError('磁盘已满')

    h.session.persistence.saver = fail

    first = h.action('save')
    assert first.status == 'error'
    assert first.code == 'failed'
    assert h.state.save_status == 'failed'
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.dispatcher.take_notice()['code'] == 'save_failed'
    assert h.dispatcher.take_notice() is None

    h.advance(1000)
    h.advance(1000)
    assert h.dispatcher.take_notice() is None
    assert h.state.save_status == 'failed'
    assert h.writes == 0

    second = h.action('save')
    assert second.code == 'failed'
    assert h.dispatcher.take_notice()['code'] == 'save_failed'


def test_repeated_manual_save_returns_busy_without_extra_write(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    started = threading.Event()
    release = threading.Event()
    persistence = h.session.persistence
    persistence.saver = _blocking_saver(
        persistence.saver, started, release)
    document = h.state.document
    ack = h.state.acknowledged_seq
    outcomes = {}

    worker = threading.Thread(
        target=lambda: outcomes.setdefault(
            'first', h.action('save', ack=ack, document=document)),
        daemon=True)
    worker.start()
    assert started.wait(timeout=5), '首次保存未进入写入阶段'

    busy = h.action('save', ack=ack, document=document)
    assert busy.status == 'error'
    assert busy.code == 'busy'
    assert busy.state.save_status == 'saving'

    release.set()
    worker.join(timeout=5)
    assert not worker.is_alive()

    assert outcomes['first'].code == 'saved'
    assert h.writes == 1
    h.advance(2000)
    assert h.writes == 1
    assert h.state.dirty is False


def test_save_snapshot_keeps_later_edit_dirty(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    persistence = h.session.persistence
    real = persistence.saver

    def saver(document, destination, *, expected_fingerprint):
        session = h.session
        _edit(session, 'log.max_log_files', '17', seq=2)
        return real(
            document, destination, expected_fingerprint=expected_fingerprint)

    persistence.saver = saver

    reply = h.action('save')

    assert reply.code == 'saved'
    assert h.writes == 1
    assert read_document(h.path).tree['log']['max_log_files'] == '16'
    assert h.state.raw['log.max_log_files'] == '17'
    assert h.state.dirty is True
    assert h.state.save_status == 'dirty'

    assert h.action('save').code == 'saved'
    assert h.writes == 2
    assert read_document(h.path).tree['log']['max_log_files'] == '17'
    assert h.state.dirty is False


def test_manual_save_without_path_returns_needs_path(tmp_path):
    session = Session(
        new_document(), clock=Clock(),
        preferences_path=tmp_path / 'gui.ini')

    assert session.persistence.save_current() == 'needs_path'
    assert session.state_view().save_status == 'dirty'


def test_stale_timer_does_not_touch_new_document(tmp_path):
    path = _write_config(tmp_path / 'config.yaml')
    clock = Clock()
    session = _session(path, clock)
    assert _edit(session, 'log.max_log_files', '16').status == 'ok'
    old = session.state_view()
    changed = path.read_text(encoding='utf-8').replace(
        'max_log_files: 15', 'max_log_files: 20')
    path.write_text(changed, encoding='utf-8')

    session.adopt_external(read_document(path))
    assert session.state_view().document.generation == (
        old.document.generation + 1)

    clock.advance(AUTO_SAVE_DELAY_MS)
    session.tick()

    assert path.read_text(encoding='utf-8') == changed
    assert session.state_view().dirty is False
    assert session.state_view().save_status == 'saved'


def test_incomplete_input_is_not_written(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '-')

    reply = h.action('save')
    assert reply.code == 'incomplete'
    assert h.writes == 0
    assert h.state.raw['log.max_log_files'] == '-'
    assert h.state.dirty is True

    h.edit('monitor.target', '')
    assert h.action('save').code == 'incomplete'
    assert h.writes == 0

    h.edit('monitor.target', 'notepad.exe')
    h.edit('log.max_log_files', '16')
    assert h.action('save').code == 'saved'
    assert h.writes == 1


def test_complete_but_invalid_value_is_saved_and_diagnosed(h):
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.mode', 'bogus')

    reply = h.action('save')

    assert reply.code == 'saved'
    assert h.writes == 1
    codes = [item['code'] for item in reply.state.diagnostics]
    assert 'mode' in codes
    assert read_document(h.path).tree['monitor']['mode'] == 'bogus'
