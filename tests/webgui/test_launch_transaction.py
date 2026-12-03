#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""启动前保存、规范化确认与独立 CLI 创建的事务测试。"""

import io
import threading

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_document import ConfigSaveError
from modules.config_document import read_document
from modules.config_document import save_document
from modules.webgui.launcher import CliLocationError


def _notice_codes(state):
    """返回状态中的结构化提示码。

    Args:
        state: 状态快照。

    Returns:
        list[str]: 提示码列表。
    """
    return [item['code'] for item in state.diagnostics
            if item.get('kind') == 'notice']


def _counters(h):
    """返回写盘、CLI 启动与解析调用的当前计数。"""
    return (h.total_writes, len(h.cli.spawned), len(h.resolver.calls))


def _add_unknown(h, text='\nprivate_section:\n  token: private-value\n'):
    """在磁盘配置末尾追加未知配置节并让会话重载。

    Args:
        h: 测试驱动。
        text: 追加的 YAML 文本。
    """
    h.external_write(h.path.read_text(encoding='utf-8') + text)
    h.advance(1000)


def _write_default_yaml(path):
    """把默认配置写入指定路径。

    Args:
        path: 目标配置文件路径。
    """
    stream = io.StringIO()
    _make_write_yaml().dump(
        get_default_config(for_file_creation=True), stream)
    path.write_text(stream.getvalue(), encoding='utf-8')


def test_clean_saved_config_launches_without_writes(h):
    reply = h.action('launch_cli')

    assert reply.status == 'ok'
    assert reply.code == 'launched'
    assert reply.state.launch is None
    assert h.state.launch is None
    assert h.writes == 0
    assert h.total_writes == 0
    assert len(h.resolver.calls) == 1
    assert len(h.cli.spawned) == 1
    command, config_path, environment = h.cli.spawned[0]
    assert command == h.resolver.command
    assert config_path == h.path
    assert environment is None
    assert h.resolver.calls[0]['frozen'] is False
    assert h.resolver.calls[0]['project_dir'] == h.session.program_dir


def test_dirty_config_saves_before_launch(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.log_directory', 'logs2')

    reply = h.action('launch_cli')

    assert reply.code == 'launch_saving'
    launch = h.state.launch
    assert launch['phase'] == 'saving'
    assert launch['options'] == []
    assert launch['changes'] == []
    h.wait_save()
    state = h.state
    assert state.launch is None
    assert h.writes == 1
    assert len(h.cli.spawned) == 1


def test_save_failure_stops_before_launch(h, monkeypatch):
    def failing(document, path, *, expected_fingerprint):
        raise ConfigSaveError('private-detail')

    monkeypatch.setattr(h.session.persistence, 'saver', failing)
    h.action('set_preferences', auto_save=False)
    h.edit('log.log_directory', 'logs2')

    assert h.action('launch_cli').code == 'launch_saving'
    h.wait_save()
    state = h.state

    assert state.launch is None
    assert h.cli.spawned == []
    assert h.resolver.calls == []
    assert 'launch_save_failed' in _notice_codes(state)
    assert 'private-detail' not in repr(state.diagnostics)


def test_external_conflict_blocks_launch(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.log_directory', 'logs2')
    h.external_write(h.path.read_text(encoding='utf-8') + 'unknown: 1\n')
    h.advance(1000)
    before = _counters(h)

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'conflict'
    assert h.state.launch is None
    assert _counters(h) == before


def test_validation_error_blocks_launch(h):
    h.external_write('monitor:\n  mode: watch\n  launch:\n    args: null\n')
    h.advance(1000)
    before = _counters(h)

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'validation_failed'
    assert h.state.launch is None
    assert _counters(h) == before


def test_normalization_requires_safe_confirmation(h):
    _add_unknown(h)

    reply = h.action('launch_cli')

    assert reply.code == 'normalize_required'
    launch = h.state.launch
    assert launch['phase'] == 'awaiting_normalize'
    assert launch['options'] == ['confirm', 'cancel']
    assert launch['document'] == {'document_id': h.state.document.document_id,
                                  'generation': h.state.document.generation}
    assert launch['revision'] == h.state.revision
    paths = [change['path'] for change in launch['changes']]
    assert 'private_section' in paths
    assert 'private-value' not in repr(launch['changes'])
    assert all(set(change) == {'path', 'operation', 'before', 'after'}
               for change in launch['changes'])
    assert h.cli.spawned == []
    assert h.total_writes == 0


def test_launch_confirmation_is_not_taken_by_test_preparation(h):
    """待确认的 CLI 启动不与测试准备共存。"""
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'
    transaction_id = h.state.launch['transaction_id']

    prepare = h.action('prepare_test', kind='capture')

    assert prepare.status == 'error'
    assert h.state.test is None or h.state.test['stage'] != 'preparing'
    assert h.answer('confirm', transaction_id=transaction_id).code == 'launched'
    assert len(h.cli.spawned) == 1


def test_test_preparation_prevents_launch_confirmation_overlap(h):
    """测试准备权占用期间不会建立第二个启动确认事务。"""
    _add_unknown(h)
    assert h.action('prepare_test', kind='capture').status == 'ok'

    launch = h.action('launch_cli')

    assert launch.status == 'error'
    assert launch.code == 'test_busy'
    assert h.state.launch is None
    assert h.cli.spawned == []


def test_normalization_confirm_saves_and_launches(h):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'

    reply = h.answer('confirm')

    assert reply.status == 'ok'
    assert reply.code == 'launched'
    assert h.state.launch is None
    assert h.total_writes == 1
    assert len(h.cli.spawned) == 1
    assert 'private_section' not in h.path.read_text(encoding='utf-8')
    assert 'private_section' not in h.session.draft_document.tree


def test_normalization_save_exception_clears_pending(h, monkeypatch):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'

    def boom(*_args, **_kwargs):
        raise RuntimeError('private-value')

    monkeypatch.setattr(h.session.persistence, 'saver', boom)

    reply = h.answer('confirm')

    assert reply.status == 'error'
    assert reply.code == 'launch_stale'
    assert h.state.launch is None
    assert h.cli.spawned == []
    assert 'private-value' not in repr(reply.state)


def test_normalization_changes_hide_sensitive_paths(make_harness, tmp_path):
    path = tmp_path / 'config.yaml'
    path.write_text(
        'monitor:\n  target: ok.exe\n'
        'push:\n  push_channel_settings:\n    channels:\n'
        '      - sckey: private-secret\n        provider: serverchan\n',
        encoding='utf-8')
    h = make_harness(path)

    reply = h.action('launch_cli')

    assert reply.code == 'normalize_required'
    changes = h.state.launch['changes']
    channels = [change for change in changes
                if change['path'] == 'push.push_channel_settings.channels']
    assert len(channels) == 1
    assert channels[0]['before'] == '（已隐藏）'
    assert channels[0]['after'] == '（已隐藏）'
    assert 'private-secret' not in repr(changes)
    assert h.cli.spawned == []


def test_normalization_cancel_stops_without_write(h):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'
    before = _counters(h)

    reply = h.answer('cancel')

    assert reply.status == 'ok'
    assert reply.code == 'launch_cancelled'
    assert h.state.launch is None
    assert _counters(h) == before
    assert 'private_section' in h.path.read_text(encoding='utf-8')


def test_edit_before_confirm_is_stale(h):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'
    h.edit('log.max_log_files', '17')
    before = _counters(h)

    reply = h.answer('confirm')

    assert reply.status == 'error'
    assert reply.code == 'launch_stale'
    assert h.state.launch is None
    assert _counters(h) == before


def test_edit_before_confirm_with_pending_revision_is_stale(h):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'
    pending_revision = h.state.launch['revision']
    h.edit('log.max_log_files', '17')
    before = _counters(h)

    reply = h.answer('confirm', revision=pending_revision)

    assert reply.status == 'error'
    assert reply.code == 'launch_stale'
    assert h.state.launch is None
    assert _counters(h) == before


def test_frozen_pyinstaller_sets_reset_environment(h, monkeypatch):
    import platform
    import sys

    from modules.webgui.build_identity import BuildIdentity

    h.identity.identity = BuildIdentity(
        'v4.0.0-pyinstaller', 'PyInstaller', platform.machine(), 'a' * 40)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)

    reply = h.action('launch_cli')

    assert reply.code == 'launched'
    environment = h.cli.spawned[0][2]
    assert environment['PYINSTALLER_RESET_ENVIRONMENT'] == '1'


def test_frozen_nuitka_keeps_environment(h, monkeypatch):
    import platform
    import sys

    from modules.webgui.build_identity import BuildIdentity

    h.identity.identity = BuildIdentity(
        'v4.0.0-nuitka', 'Nuitka', platform.machine(), 'b' * 40)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)

    reply = h.action('launch_cli')

    assert reply.code == 'launched'
    assert h.cli.spawned[0][2] is None


def test_uppercase_suffix_saved_to_normalized_target(make_harness, tmp_path):
    path = tmp_path / 'config.YAML'
    _write_default_yaml(path)
    original = path.read_bytes()
    h = make_harness(path)

    reply = h.action('launch_cli')

    assert reply.code == 'launched'
    target = tmp_path / 'config.YAML.yaml'
    assert target.is_file()
    assert path.read_bytes() == original
    assert h.session.path == target
    assert h.cli.spawned[0][1] == target
    assert h.writes == 0
    assert h.total_writes == 1


def test_existing_normalized_target_is_conflict(make_harness, tmp_path):
    path = tmp_path / 'config.YAML'
    _write_default_yaml(path)
    target = tmp_path / 'config.YAML.yaml'
    target.write_text(
        'monitor:\n  mode: watch\n  target: existing.exe\n', encoding='utf-8')
    original = target.read_bytes()
    h = make_harness(path)

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'conflict'
    assert h.state.launch is None
    assert h.cli.spawned == []
    assert h.resolver.calls == []
    assert target.read_bytes() == original


def test_normalize_rebuilds_row_identity(make_harness, tmp_path):
    path = tmp_path / 'config.yaml'
    path.write_text('monitor:\n  target: ok.exe\n', encoding='utf-8')
    h = make_harness(path)
    channels_key = 'push.push_channel_settings.channels'
    assert h.state.rows[channels_key] == ()

    assert h.action('launch_cli').code == 'normalize_required'
    reply = h.answer('confirm')

    assert reply.code == 'launched'
    disk = read_document(path)
    channels = disk.tree['push']['push_channel_settings']['channels']
    assert len(channels) > 0
    assert len(h.state.rows[channels_key]) == len(channels)


def test_unexpected_launcher_failure_clears_pending(h, monkeypatch):
    def broken(_command, _path, *, environment=None):
        raise RuntimeError('private-detail')

    monkeypatch.setattr(
        h.session.launch_service, '_process_launcher', broken)

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'launch_failed'
    assert h.state.launch is None
    assert 'private-detail' not in repr(reply.state.diagnostics)

    monkeypatch.setattr(
        h.session.launch_service, '_process_launcher', h.cli)
    again = h.action('launch_cli')

    assert again.code == 'launched'


def test_external_reload_clears_launch(h):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'

    h.external_write(h.path.read_text(encoding='utf-8') + 'more: 1\n')
    h.advance(1000)

    assert h.state.launch is None
    assert h.cli.spawned == []


def test_second_launch_is_busy(h):
    _add_unknown(h)
    assert h.action('launch_cli').code == 'normalize_required'

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'launch_busy'
    assert h.resolver.calls == []


def test_missing_identity_blocks_launch(h):
    h.identity.identity = None

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'identity_unavailable'
    assert h.state.launch is None
    assert h.cli.spawned == []


def test_cli_not_found_blocks_launch(h):
    h.resolver.error = CliLocationError('未找到匹配的 CLI 程序')

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == 'cli_not_found'
    assert h.state.launch is None
    assert h.cli.spawned == []


def test_launch_payload_is_rejected(h):
    reply = h.action('launch_cli', payload={'unexpected': True})

    assert reply.status == 'error'
    assert reply.code == 'invalid_command'
    assert h.resolver.calls == []
    assert h.cli.spawned == []


def test_save_in_flight_waits_then_launches(h, monkeypatch):
    gate = threading.Event()

    def slow(document, path, *, expected_fingerprint):
        gate.wait(5)
        return save_document(
            document, path, expected_fingerprint=expected_fingerprint)

    monkeypatch.setattr(h.session.persistence, 'saver', slow)
    h.action('set_preferences', auto_save=False)
    h.edit('log.log_directory', 'logs2')
    assert h.action('save').code == 'saving'

    reply = h.action('launch_cli')

    assert reply.code == 'launch_saving'
    assert h.state.launch['phase'] == 'saving'
    gate.set()
    h.wait_save()
    assert h.state.launch is None
    assert len(h.cli.spawned) == 1


def test_save_failure_in_flight_only_notifies(h, monkeypatch):
    gate = threading.Event()

    def slow_failure(_document, _path, *, expected_fingerprint):
        gate.wait(5)
        raise ConfigSaveError('private-detail')

    monkeypatch.setattr(h.session.persistence, 'saver', slow_failure)
    h.action('set_preferences', auto_save=False)
    h.edit('log.log_directory', 'logs2')
    assert h.action('save').code == 'saving'

    assert h.action('launch_cli').code == 'launch_saving'
    gate.set()
    h.wait_save()
    state = h.state

    assert state.launch is None
    assert h.cli.spawned == []
    assert 'launch_save_failed' in _notice_codes(state)
    assert 'private-detail' not in repr(state.diagnostics)
