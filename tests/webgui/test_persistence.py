import hashlib
import io
import threading
import time
from typing import get_args

import pytest

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_document import ConfigSaveError
from modules.config_document import new_document
from modules.config_document import read_document
from modules.config_document import save_document
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import EditCommand
from modules.webgui.contracts import FieldRef
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.persistence import AUTO_SAVE_DELAY_MS
from modules.webgui.persistence import SAVED
from modules.webgui.persistence import SaveCompleted
from modules.webgui.persistence import SaveOutcome
from modules.webgui.persistence import SaveSnapshot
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


def _changed_text(h, old='max_log_files: 15', new='max_log_files: 16'):
    text = h.path.read_text(encoding='utf-8')
    changed = text.replace(old, new)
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


def _notice_codes(state):
    return [item['code'] for item in state.diagnostics
            if item.get('kind') == 'notice']


def test_auto_save_writes_after_500ms(h):
    original = h.path.read_bytes()
    h.edit('log.max_log_files', '16')
    h.advance(499)
    assert h.writes == 0
    h.advance(1)
    h.wait_save()
    assert h.writes == 1
    assert h.path.read_bytes() != original
    assert read_document(h.path).tree['log']['max_log_files'] == '16'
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
    h.wait_save()
    assert h.writes == 1


def test_auto_save_resumes_when_external_conflict_disappears(h):
    """外部文件恢复基线后应自动保存仍有效的脏草稿。"""
    original = h.path.read_text(encoding='utf-8')
    h.edit('log.max_log_files', '-')
    h.external_write(_changed_text(h))
    h.advance(1000)
    assert h.state.save_status == 'conflict'
    h.edit('log.max_log_files', '17')

    h.external_write(original)
    h.advance(1000)
    assert h.state.save_status == 'dirty'
    h.advance(500)
    h.wait_save()
    assert read_document(h.path).tree['log']['max_log_files'] == '17'
    assert h.state.dirty is False


def test_conflict_recovery_does_not_save_during_transaction(h):
    """保护事务中磁盘恢复也不得自动写盘。"""
    original = h.path.read_text(encoding='utf-8')
    h.edit('log.max_log_files', '17')
    h.action('save_as')
    assert h.transaction['phase'] == 'awaiting_path'

    h.external_write(_changed_text(h))
    h.advance(1000)
    assert h.state.save_status == 'conflict'
    h.external_write(original)
    h.advance(1000)
    h.advance(500)
    h.wait_save()
    assert h.transaction['phase'] == 'awaiting_path'
    assert h.writes == 0
    assert h.path.read_text(encoding='utf-8') == original


def test_pending_cancel_without_write_in_flight(h):
    before = h.path.read_bytes()
    h.edit('log.max_log_files', '16')
    h.action('set_preferences', auto_save=False)

    h.advance(500)

    assert h.writes == 0
    assert h.path.read_bytes() == before
    assert h.state.raw['log.max_log_files'] == '16'
    assert h.state.dirty is True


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
    h.wait_save()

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
    h.wait_save()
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


def test_external_check_two_consecutive_periods(h):
    h.action('set_preferences', auto_save=False)
    first = h.state.document
    h.external_write(_changed_text(h))
    h.advance(1000)
    second = h.state
    assert second.document.generation == first.generation + 1
    assert second.raw['log.max_log_files'] == '16'

    h.external_write(_changed_text(
        h, 'max_log_files: 16', 'max_log_files: 17'))
    h.advance(1000)
    third = h.state
    assert third.document.generation == second.document.generation + 1
    assert third.raw['log.max_log_files'] == '17'
    assert h.writes == 0


def test_external_reload_does_not_repeat_without_new_change(h):
    """外部文件未再次变化时文档代次保持稳定。"""
    h.external_write(_changed_text(h))
    h.advance(1000)
    adopted = h.state.document
    assert adopted.generation == 2
    assert h.session.persistence._observed_fingerprint == (
        h.session.baseline_fingerprint)
    h.advance(1000)
    assert h.state.document == adopted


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
    assert _notice_codes(h.state) == ['unreadable']
    blocked = h.path.read_bytes()

    h.advance(1000)
    assert _notice_codes(h.state) == ['unreadable']

    h.edit('log.max_log_files', '16')
    h.advance(500)
    h.wait_save()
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
    assert first.code == 'saving'
    h.wait_save()
    assert h.state.save_status == 'failed'
    assert h.state.raw['log.max_log_files'] == '16'
    assert _notice_codes(h.state) == ['save_failed']
    assert h.writes == 0

    h.advance(1000)
    h.advance(1000)
    assert _notice_codes(h.state) == ['save_failed']
    assert h.state.save_status == 'failed'

    second = h.action('save')
    assert second.code == 'saving'
    h.wait_save()
    assert _notice_codes(h.state) == ['save_failed']

    h.session.persistence.saver = save_document
    h.action('save')
    h.wait_save()
    assert h.state.save_status == 'saved'
    assert 'save_failed' not in _notice_codes(h.state)
    assert h.writes == 1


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
    h.wait_save()

    assert outcomes['first'].code == 'saving'
    assert h.writes == 1
    h.advance(2000)
    assert h.writes == 1
    assert h.state.dirty is False


def test_two_manual_saves_write_once(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')

    first = h.action('save')
    second = h.action('save')
    h.wait_save()

    assert first.code in ('saving', 'saved')
    assert second.code in ('busy', 'saved')
    assert h.writes == 1
    assert h.state.dirty is False
    assert read_document(h.path).tree['log']['max_log_files'] == '16'


def test_clean_manual_save_writes_nothing(h):
    before = h.path.read_bytes()
    reply = h.action('save')
    assert reply.code == 'saved'
    assert h.writes == 0
    assert h.path.read_bytes() == before
    assert h.state.save_status == 'saved'


def test_save_snapshot_keeps_later_edit_dirty(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    started = threading.Event()
    release = threading.Event()
    persistence = h.session.persistence
    persistence.saver = _blocking_saver(
        persistence.saver, started, release)

    first = h.action('save')
    assert first.code == 'saving'
    assert started.wait(timeout=5), '保存未进入写入阶段'

    begin = time.monotonic()
    edit = h.edit('log.max_log_files', '17')
    elapsed = time.monotonic() - begin
    assert edit.status == 'ok'
    assert elapsed < 1.0, '保存期间编辑被排队或超时'

    release.set()
    h.wait_save()

    assert read_document(h.path).tree['log']['max_log_files'] == '16'
    assert h.state.raw['log.max_log_files'] == '17'
    assert h.state.dirty is True
    assert h.state.save_status == 'dirty'

    second = h.action('save')
    assert second.code == 'saving'
    h.wait_save()
    assert h.writes == 2
    assert read_document(h.path).tree['log']['max_log_files'] == '17'
    assert h.state.dirty is False


def test_saved_fingerprint_tracks_new_baseline(h):
    h.action('set_preferences', auto_save=False)
    original = h.path.read_text(encoding='utf-8')
    h.edit('log.max_log_files', '16')
    assert h.action('save').code == 'saving'
    h.wait_save()
    saved = h.state.document
    assert h.state.save_status == 'saved'

    h.external_write(original)
    h.advance(1000)

    state = h.state
    assert state.document.generation == saved.generation + 1
    assert state.raw['log.max_log_files'] == '15'
    assert h.writes == 1


def test_closed_dispatcher_releases_save_mutex(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    started = threading.Event()
    release = threading.Event()

    def fail(_document, _destination, *, expected_fingerprint):
        started.set()
        release.wait(timeout=5)
        raise ConfigSaveError('调度器已关闭')

    h.session.persistence.saver = fail
    assert h.action('save').code == 'saving'
    assert started.wait(timeout=5), '保存未进入写入阶段'

    h.dispatcher.close()
    release.set()
    h.session.persistence.wait_for_save()
    assert h.session.persistence.is_saving() is False

    h.session.persistence.saver = save_document
    replacement = Dispatcher(h.session)
    try:
        state = replacement.snapshot()
        reply = replacement.submit({
            'type': 'action',
            'request_id': 'after-close',
            'document': document_key_to_dict(state.document),
            'acknowledged_seq': state.acknowledged_seq,
            'name': 'save',
            'payload': {},
        })
        assert reply.status == 'ok'
        assert reply.code == 'saving'
        h.session.persistence.wait_for_save()
        assert h.writes == 1
        assert read_document(h.path).tree['log']['max_log_files'] == '16'
    finally:
        replacement.close()


def test_clean_manual_save_after_external_change_returns_saved(h):
    h.action('set_preferences', auto_save=False)
    before = h.state.document
    h.external_write(_changed_text(h))

    reply = h.action('save')

    assert reply.status == 'ok'
    assert reply.code == 'saved'
    state = h.state
    assert state.document.generation == before.generation + 1
    assert state.raw['log.max_log_files'] == '16'
    assert state.save_status == 'saved'
    assert h.writes == 0


def test_tick_failure_surfaces_notice(h, monkeypatch):
    original = h.session.tick

    def explode():
        raise RuntimeError('计时失败')

    monkeypatch.setattr(h.session, 'tick', explode)
    h.dispatcher._tick_idle()
    codes = [item['code'] for item in h.state.diagnostics
             if item.get('kind') == 'notice']
    assert codes == ['timer_failed']

    h.dispatcher._tick_idle()
    codes = [item['code'] for item in h.state.diagnostics
             if item.get('kind') == 'notice']
    assert codes == ['timer_failed']

    monkeypatch.setattr(h.session, 'tick', original)
    h.dispatcher._tick_idle()
    codes = [item['code'] for item in h.state.diagnostics
             if item.get('kind') == 'notice']
    assert 'timer_failed' not in codes


def test_timer_failure_notice_visible_in_poll_and_cleared(h, monkeypatch):
    original = h.session.tick
    seen = h.dispatcher.poll(0)
    version = seen['state_version']

    def explode():
        raise RuntimeError('计时失败')

    monkeypatch.setattr(h.session, 'tick', explode)
    h.dispatcher._tick_idle()
    polled = h.dispatcher.poll(version)
    assert polled['state'] is not None
    codes = [item['code'] for item in polled['state']['diagnostics']
             if item.get('kind') == 'notice']
    assert codes == ['timer_failed']
    version = polled['state_version']

    monkeypatch.setattr(h.session, 'tick', original)
    h.dispatcher._tick_idle()
    cleared = h.dispatcher.poll(version)
    assert cleared['state'] is not None
    codes = [item['code'] for item in cleared['state']['diagnostics']
             if item.get('kind') == 'notice']
    assert 'timer_failed' not in codes


def test_close_waits_for_save_thread(h, monkeypatch):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    started = threading.Event()
    release = threading.Event()
    persistence = h.session.persistence
    persistence.saver = _blocking_saver(
        persistence.saver, started, release)
    assert h.action('save').code == 'saving'
    assert started.wait(timeout=5), '保存未进入写入阶段'

    entered = threading.Event()
    original_wait = persistence.wait_for_save

    def tracked(timeout=5.0):
        entered.set()
        return original_wait(timeout)

    monkeypatch.setattr(persistence, 'wait_for_save', tracked)
    closer = threading.Thread(target=h.dispatcher.close, daemon=True)
    closer.start()
    try:
        assert entered.wait(timeout=5), '关闭未等待保存线程'
        assert closer.is_alive(), '保存未结束时关闭已返回'
    finally:
        release.set()
    closer.join(timeout=5)

    assert not closer.is_alive()
    assert persistence.is_saving() is False
    assert list(h.path.parent.glob('*.tmp')) == []
    assert read_document(h.path).tree['log']['max_log_files'] == '16'


def test_manual_save_without_path_returns_needs_path(tmp_path):
    session = Session(
        new_document(), clock=Clock(),
        preferences_path=tmp_path / 'gui.ini')

    assert session.persistence.save_current() == 'needs_path'
    assert session.state_view().save_status == 'dirty'


def test_old_document_completion_is_discarded(tmp_path):
    path = _write_config(tmp_path / 'config.yaml')
    session = _session(path)
    before = session.state_view()
    baseline = session.baseline_fingerprint
    saved = read_document(path)
    snapshot = SaveSnapshot(
        DocumentKey('other-document', 1), 0, path,
        session.draft_document, baseline)

    session.apply_save_result(SaveCompleted(snapshot, SAVED, saved))

    after = session.state_view()
    assert after.document == before.document
    assert after.revision == 0
    assert after.raw == before.raw
    assert after.dirty is False
    assert after.save_status == 'saved'
    assert session.baseline_fingerprint == baseline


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
    assert h.action('save').code == 'saving'
    h.wait_save()
    assert h.writes == 1


def test_complete_but_invalid_value_is_saved_and_diagnosed(h):
    h.action('set_preferences', auto_save=False)
    h.edit('monitor.mode', 'bogus')

    reply = h.action('save')
    assert reply.code == 'saving'
    state = h.wait_save()

    assert h.writes == 1
    codes = [item['code'] for item in state.diagnostics]
    assert 'mode' in codes
    assert read_document(h.path).tree['monitor']['mode'] == 'bogus'


def test_save_document_retries_transient_permission_error(
        tmp_path, monkeypatch):
    """目标文件被瞬时占用时原子替换应重试成功，而非直接报保存失败。

    同时回归实际落盘内容：返回指纹必须等于磁盘上真实内容的 SHA-256，
    读回文档的指纹与树也应以实际输出为准。
    """
    import modules.config_document as document_module
    path = _write_config(tmp_path / 'config.yaml')
    document = read_document(path)
    real_replace = document_module.os.replace
    calls = []

    def flaky_replace(source, destination, *args, **kwargs):
        calls.append((source, destination))
        if len(calls) == 1:
            raise PermissionError(13, '拒绝访问', None, 5)
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(document_module.os, 'replace', flaky_replace)
    saved = save_document(
        document, path, expected_fingerprint=document.fingerprint)
    assert len(calls) == 2
    assert saved.fingerprint == hashlib.sha256(path.read_bytes()).hexdigest()
    assert read_document(path).fingerprint == saved.fingerprint
    assert read_document(path).tree['log']['max_log_files'] == 15


def test_check_fingerprint_read_retries_transient_permission_error(
        tmp_path, monkeypatch):
    """指纹校验读取遇 WinError 5 瞬时占用时应重试，而非让保存直接失败。

    与原子替换一致：保存线程替换目标文件瞬间，读取方同样可能短暂
    抛拒绝访问，指纹读取必须短暂重试而不是把瞬时占用当作保存失败。
    """
    import modules.config_document as document_module
    path = _write_config(tmp_path / 'config.yaml')
    document = read_document(path)
    real_read_bytes = document_module.Path.read_bytes
    calls = []

    def flaky_read(self):
        calls.append(self)
        if len(calls) == 1:
            raise PermissionError(13, '拒绝访问', None, 5)
        return real_read_bytes(self)

    monkeypatch.setattr(document_module.Path, 'read_bytes', flaky_read)
    saved = save_document(
        document, path, expected_fingerprint=document.fingerprint)
    assert len(calls) >= 2
    assert saved.fingerprint == hashlib.sha256(path.read_bytes()).hexdigest()
    assert read_document(path).tree['log']['max_log_files'] == 15


def test_write_count_records_once_after_successful_replace(
        monkeypatch, tmp_path):
    """成功原子替换返回后恰好计为一次；替换执行期间计数不可见。

    计数与实际替换共享同一把锁：成功才记录，主线程摘要同步看不到
    “文件已更新但计数未加”或“计数先于替换完成”的中间态，无需预记
    计数与失败回退。
    """
    import os
    import conftest as webgui_conftest
    import modules.config_document as document_module
    path = _write_config(tmp_path / 'config.yaml')
    writes = []
    total = []
    real_replace = os.replace
    observed = []

    def probing_replace(source, destination, *args, **kwargs):
        observed.append(list(writes))
        return real_replace(source, destination, *args, **kwargs)

    # 先装探针再装计数 wrapper：探针成为 wrapper 内部的真实替换，
    # 得以观察计数与原子替换之间的先后顺序
    monkeypatch.setattr(document_module.os, 'replace', probing_replace)
    webgui_conftest._install_write_counter(
        monkeypatch, path, writes, total)
    document = read_document(path)
    save_document(document, path, expected_fingerprint=document.fingerprint)
    assert observed
    # 替换执行期间计数尚未出现（成功才记录），完成后恰好一次
    assert observed[0] == []
    assert writes == [str(path)]


def test_write_count_not_visible_before_replace_completes(h, monkeypatch):
    """替换进行时摘要同步须等待计数完成。"""
    import conftest as webgui_conftest
    import modules.config_document as document_module

    path = h.path
    source = path.parent / 'new.yaml'
    source.write_text('log:\n  max_log_files: 16\n', encoding='utf-8')
    writes = []
    h._writes = writes
    entered = threading.Event()
    gate = threading.Event()
    synced = threading.Event()
    real_replace = document_module.os.replace

    def gated_replace(source, destination, *args, **kwargs):
        """暂停在真实替换前，等待测试放行。

        Args:
            source: 临时文件路径。
            destination: 目标路径。

        Returns:
            object: 真实替换的返回值。

        Raises:
            AssertionError: 门闩超时未放行。
        """
        entered.set()
        assert gate.wait(5.0), '测试未放行原子替换'
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(document_module.os, 'replace', gated_replace)
    webgui_conftest._install_write_counter(monkeypatch, path, writes, [])
    writer = threading.Thread(target=lambda: document_module.os.replace(
        source, path))
    reader = threading.Thread(target=lambda: (h._sync(0), synced.set()))
    writer.start()
    try:
        assert entered.wait(5.0), '替换线程未进入原子替换'
        reader.start()
        assert not synced.wait(0.05)
    finally:
        gate.set()
        writer.join(timeout=5)
        if reader.ident is not None:
            reader.join(timeout=5)
    assert synced.is_set()
    assert len(writes) == 1
    assert h._digest == hashlib.sha256(path.read_bytes()).hexdigest()


def test_write_count_ignores_failed_replace_after_nested_success(
        monkeypatch, tmp_path):
    """失败的外层替换不能吞掉成功的内层计数。"""
    import conftest as webgui_conftest
    import modules.config_document as document_module

    original = document_module.os.replace
    outer = tmp_path / 'outer.yaml'
    inner = tmp_path / 'inner.yaml'
    outer_source = tmp_path / 'outer.tmp'
    inner_source = tmp_path / 'inner.tmp'
    outer_source.write_text('outer', encoding='utf-8')
    inner_source.write_text('inner', encoding='utf-8')
    writes = []
    total = []

    def nested_replace(source, destination, *args, **kwargs):
        if destination == outer:
            document_module.os.replace(inner_source, inner)
            raise PermissionError(13, '拒绝访问', None, 5)
        return original(source, destination, *args, **kwargs)

    monkeypatch.setattr(document_module.os, 'replace', nested_replace)
    webgui_conftest._install_write_counter(monkeypatch, outer, writes, total)

    with pytest.raises(PermissionError):
        document_module.os.replace(outer_source, outer)
    assert writes == []
    assert total == [str(inner)]
    assert inner.read_text(encoding='utf-8') == 'inner'


def test_write_count_waits_between_replace_and_record(h, monkeypatch):
    """真实替换完成但计数尚未记录时，摘要同步不能虚增写入。"""
    import conftest as webgui_conftest
    import modules.config_document as document_module

    path = h.path
    source = path.parent / 'new.yaml'
    source.write_text('log:\n  max_log_files: 16\n', encoding='utf-8')
    writes = []
    h._writes = writes
    entered = threading.Event()
    gate = threading.Event()
    synced = threading.Event()
    real_replace = document_module.os.replace

    def replaced_then_wait(source_path, destination, *args, **kwargs):
        result = real_replace(source_path, destination, *args, **kwargs)
        entered.set()
        assert gate.wait(5.0), '测试未放行写入计数'
        return result

    monkeypatch.setattr(document_module.os, 'replace', replaced_then_wait)
    webgui_conftest._install_write_counter(monkeypatch, path, writes, [])

    writer = threading.Thread(target=lambda: document_module.os.replace(
        source, path), daemon=True)
    reader = threading.Thread(target=lambda: (h._sync(0), synced.set()),
                              daemon=True)
    writer.start()
    try:
        assert entered.wait(5.0), '替换线程未完成真实替换'
        lock = webgui_conftest._WRITE_COUNTER_LOCK
        acquired = lock.acquire(blocking=False)
        if acquired:
            lock.release()
        assert not acquired, '真实替换后计数前不应释放同步锁'
        reader.start()
    finally:
        gate.set()
        writer.join(timeout=5)
        if reader.ident is not None:
            reader.join(timeout=5)
    assert not writer.is_alive()
    assert not reader.is_alive()
    assert synced.is_set()
    assert writes == [str(path)]
    assert h._digest == hashlib.sha256(path.read_bytes()).hexdigest()


def test_action_does_not_double_count_background_atomic_write(h, monkeypatch):
    """背景原子替换落在 _call 的同步窗口时，不得把真实写入虚增为两次。"""
    h.edit('log.max_log_files', '16')
    raced = []
    original_sync = h._sync

    def racing_sync(atomic_before=None):
        original_sync(atomic_before)
        if atomic_before is None and not raced:
            raced.append(1)
            # 模拟保存线程此刻完成原子替换：写入计数器已捕获、文件已更新，
            # 而摘要仍停留在旧值，与真实线程交错一致
            h._writes.append(str(h.path))
            h.path.write_text('log:\n  max_log_files: 16\n',
                              encoding='utf-8')

    monkeypatch.setattr(h, '_sync', racing_sync)
    h.action('set_preferences', auto_save=False)
    assert raced == [1]
    assert h.writes == 1


def test_sync_digest_read_retries_transient_permission_error(
        h, monkeypatch):
    """摘要读取在 Windows 上被瞬时占用时应重试，而非让调用线程崩溃。"""
    from pathlib import Path
    original_read = Path.read_bytes
    calls = []

    def flaky_read(self):
        calls.append(self)
        if len(calls) == 1:
            raise PermissionError(13, '拒绝访问', None, 5)
        return original_read(self)

    monkeypatch.setattr(Path, 'read_bytes', flaky_read)
    h._sync()
    assert len(calls) == 2


def test_save_outcome_exposes_public_values():
    values = set(get_args(SaveOutcome))
    assert {
        'saved',
        'busy',
        'needs_path',
        'incomplete',
        'conflict',
        'failed',
    } <= values
