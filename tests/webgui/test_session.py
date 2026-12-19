import copy
import hashlib
import os
import re
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.config_document import new_document
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import release_names
from modules.webgui.self_updater import install as update_install
from modules.webgui.self_updater import self_utils
from modules.webgui.self_updater.catalog import Candidate
from modules.webgui.self_updater.self_updater import UpdateChecked
from modules.webgui.self_updater.self_updater import UpdateDownloadFinished
from modules.webgui.self_updater.self_updater import UpdateInstallFinished
from modules.webgui.self_updater.self_updater import UpdateProgress
from modules.webgui.self_updater.self_updater import UpdateRecoveryFinished
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.fields import item_key
from modules.webgui.fields import list_key
from modules.webgui.session import Session


def test_edit_order(h):
    original = h.path.read_bytes()
    first = h.edit('log.max_log_files', '-', seq=1)
    assert first.status == 'ok'
    assert first.code == 'applied'
    assert h.state.raw['log.max_log_files'] == '-'
    assert h.state.dirty is True
    assert h.draft_tree['log']['max_log_files'] == '-'
    assert h.path.read_bytes() == original
    assert h.writes == 0

    duplicate = h.edit('log.max_log_files', '4', seq=1)
    assert duplicate.status == 'error'
    assert duplicate.code == 'stale_edit'
    jumped = h.edit('log.max_log_files', '7', seq=3)
    assert jumped.status == 'error'
    assert jumped.code == 'out_of_order'
    assert h.state.raw['log.max_log_files'] == '-'
    assert h.draft_tree['log']['max_log_files'] == '-'
    assert h.state.revision == 1
    assert h.state.acknowledged_seq == 1
    assert h.path.read_bytes() == original
    assert h.writes == 0

    second = h.edit('log.max_log_files', '0', seq=2)
    assert second.status == 'ok'
    assert h.state.raw['log.max_log_files'] == '0'
    assert h.draft_tree['log']['max_log_files'] == '0'
    assert h.state.revision == 2
    assert h.state.acknowledged_seq == 2
    assert h.path.read_bytes() == original
    assert h.writes == 0


def test_action_requires_ack(h):
    assert h.edit('log.max_log_files', '16', seq=1).status == 'ok'
    assert h.edit('log.max_log_files', '17', seq=2).status == 'ok'
    before = h.state
    draft_before = copy.deepcopy(h.draft_tree)
    file_before = h.path.read_bytes()

    reply = h.action('save', ack=1)

    assert reply.status == 'error'
    assert reply.code == 'unacknowledged_edit'
    after = h.state
    assert after.revision == before.revision == 2
    assert after.acknowledged_seq == 2
    assert after.state_version == before.state_version
    assert after.raw == before.raw
    assert h.draft_tree == draft_before
    assert h.path.read_bytes() == file_before
    assert h.writes == 0


def test_old_document_rejected(h):
    assert h.edit('monitor.target', 'a.exe', seq=1).status == 'ok'
    current = h.state.document
    before = h.state
    draft_before = copy.deepcopy(h.draft_tree)
    file_before = h.path.read_bytes()

    stale_keys = (
        DocumentKey(current.document_id, current.generation - 1),
        DocumentKey('another-document', current.generation),
    )
    for stale in stale_keys:
        reply = h.edit('monitor.target', 'b.exe', seq=2, document=stale)
        assert reply.status == 'error'
        assert reply.code == 'stale_document'
    action = h.action(
        'save', ack=1,
        document=DocumentKey(current.document_id, current.generation - 1))
    assert action.code == 'stale_document'

    after = h.state
    assert after.raw['monitor.target'] == 'a.exe'
    assert after.revision == before.revision
    assert after.state_version == before.state_version
    assert h.draft_tree == draft_before
    assert h.path.read_bytes() == file_before
    assert h.writes == 0


def test_snapshot_is_isolated(h):
    assert h.edit('monitor.target', 'keep.exe', seq=1).status == 'ok'
    snapshot = h.state
    snapshot.raw['monitor.target'] = 'tampered.exe'
    snapshot.raw['injected'] = 'x'
    snapshot.items['push.push_channel_settings.channels'] = {}

    assert h.state.raw['monitor.target'] == 'keep.exe'
    assert 'injected' not in h.state.raw
    assert h.state.items['push.push_channel_settings.channels']

    polled = h.dispatcher.poll(0)
    assert polled['state']['raw']['monitor.target'] == 'keep.exe'
    assert 'injected' not in polled['state']['raw']
    assert polled['state_version'] == h.state.state_version
    assert h.dispatcher.poll(polled['state_version'])['state'] is None


def test_bridge_nested_state_is_isolated_between_polls(h):
    """调用方修改桥接返回的嵌套状态不应污染下一次轮询。"""
    original = h.dispatcher.poll(0)['state']
    assert isinstance(original['page_data']['summary'], dict)
    original['page_data']['summary']['tampered'] = 'injected'

    repeated = h.dispatcher.poll(0)['state']
    assert 'tampered' not in repeated['page_data']['summary']
    assert 'tampered' not in h.dispatcher.snapshot().page_data['summary']


def test_list_item_edit_keeps_raw_and_items_consistent(h):
    list_path = ('push', 'screenshot', 'image_host')
    key = list_key(list_path)
    item_id = h.state.rows[key][0]

    reply = h.edit(
        'push.screenshot.image_host.token', '${NEW_TOKEN}',
        seq=1, item_id=item_id)

    assert reply.status == 'ok'
    state = h.state
    assert state.raw[item_key(list_path, item_id, 'token')] == '${NEW_TOKEN}'
    assert state.items[key][item_id]['token'] == '${NEW_TOKEN}'
    assert h.draft_tree['push']['screenshot']['image_host'][0]['token'] == (
        '${NEW_TOKEN}')


def test_boolean_null_is_distinct_from_false(h):
    key = 'push.screenshot.retention.enabled'
    assert h.state.raw[key] is None

    assert h.edit(key, False, seq=1).status == 'ok'
    assert h.state.raw[key] is False

    assert h.edit(key, True, seq=2).status == 'ok'
    assert h.state.raw[key] is True


def _local_versions():
    """返回 GUI 与 CLI 都可更新的本地版本映射。"""
    return {
        'gui': {'version': 'v4.0.0', 'tool': 'PyInstaller',
                'architecture': 'AMD64'},
        'cli': {'version': 'v4.0.0', 'tool': 'PyInstaller',
                'architecture': 'AMD64'},
    }


def _candidate(component, version='v4.0.1', *, size=10, sha256='a' * 64,
               release_id=1, asset_id=2):
    """构造指定组件的固定下载候选。"""
    tool = 'PyInstaller'
    name = release_names(tool, version)[0 if component == 'gui' else 1]
    return Candidate(
        component=component,
        version=version,
        tool=tool,
        architecture='AMD64',
        release_id=release_id,
        asset_id=asset_id,
        asset_name=name,
        url=f'https://example.test/{name}',
        size=size,
        sha256=sha256,
        prerelease=False,
    )


def _download_candidate(component, data=b'x' * 10):
    """构造与下载替身写入字节完全匹配的候选。"""
    return _candidate(
        component, size=len(data),
        sha256=hashlib.sha256(data).hexdigest())


class _FetchStub:
    """发布拉取替身，可注入异常、门闩并记录调用次数。"""

    def __init__(self):
        self.calls = 0
        self.error = None
        self.releases = []
        self.block = False
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self):
        self.calls += 1
        if self.block:
            self.started.set()
            if not self.release.wait(5.0):
                raise RuntimeError('复核门闩超时')
        if self.error is not None:
            raise self.error
        return list(self.releases)


class _FindStub:
    """候选选择替身，记录参数并返回预设结果。"""

    def __init__(self):
        self.calls = []
        self.error = None
        self.result = {}

    def __call__(self, releases, local_versions, allow_prerelease):
        self.calls.append({
            'releases': releases,
            'local_versions': local_versions,
            'allow_prerelease': allow_prerelease,
        })
        if self.error is not None:
            raise self.error
        return dict(self.result)


class _DownloadStub:
    """下载替身，可注入异常、门闩与进度回报。"""

    def __init__(self):
        self.calls = []
        self.error = None
        self.block = False
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, candidate, destination, *, on_progress=None):
        destination = Path(destination)
        self.calls.append((candidate, destination))
        if on_progress is not None:
            on_progress(3, candidate.size)
        if self.block:
            self.started.set()
            if not self.release.wait(5.0):
                raise RuntimeError('下载门闩超时')
        if self.error is not None:
            raise self.error
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b'x' * candidate.size)
        if on_progress is not None:
            on_progress(candidate.size, candidate.size)
        return destination


class _UpdateHarness:
    """用真实会话与调度器驱动更新动作，注入检查与下载替身。"""

    def __init__(self, tmp_path):
        self.fetch = _FetchStub()
        self.find = _FindStub()
        self.download = _DownloadStub()
        self.local = _local_versions()
        self.session = Session(
            new_document(), preferences_path=tmp_path / 'gui.ini',
            program_dir=tmp_path, local_versions=lambda: dict(self.local),
            update_fetch=self.fetch, update_find=self.find,
            update_download=self.download)
        self.dispatcher = Dispatcher(self.session)

    def action(self, name, payload=None):
        """按当前状态提交一条动作命令。"""
        state = self.dispatcher.snapshot()
        return self.dispatcher.submit({
            'type': 'action',
            'request_id': name,
            'document': document_key_to_dict(state.document),
            'acknowledged_seq': state.acknowledged_seq,
            'name': name,
            'payload': dict(payload or {}),
        })

    def update(self):
        """返回最近快照中的更新状态。"""
        return self.dispatcher.snapshot().update

    def wait_phase(self, phase, timeout=5.0):
        """轮询等待更新进入指定阶段。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            update = self.update()
            if update is not None and update['phase'] == phase:
                return update
            time.sleep(0.01)
        raise AssertionError(f'等待更新阶段超时: {phase}')

    def check(self, components=('gui',)):
        """执行检查更新并返回 available 状态。"""
        self.find.result = {
            name: _candidate(name, 'v4.0.1' if name == 'gui' else 'v4.0.2')
            for name in components
        }
        reply = self.action('check_updates')
        assert reply.status == 'ok'
        return self.wait_phase('available')

    def prepare(self, update, components, restart_gui=False):
        """按给定选择生成确认计划并返回计划标识。"""
        reply = self.action('prepare_update', {
            'generation': update['generation'],
            'components': list(components),
            'restart_gui': restart_gui,
        })
        assert reply.status == 'ok'
        state = self.update()
        assert state['phase'] == 'confirming'
        return state['plan_id']

    def close(self):
        """关闭调度器并清理下载目录。"""
        directory = self.session.update_flow._temp_dir
        self.dispatcher.close()
        if directory:
            shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def updater(tmp_path):
    """提供注入替身的更新会话驱动。"""
    harness = _UpdateHarness(tmp_path)
    try:
        yield harness
    finally:
        if harness.download.block:
            harness.download.release.set()
        harness.close()


@pytest.fixture
def defer_install_handoff(monkeypatch):
    """仅在本层观察 ready，安装交接由专门用例覆盖。"""
    monkeypatch.setattr(
        Session, '_begin_update_install', lambda self: None)


def test_update_starts_idle_without_network(updater):
    state = updater.dispatcher.snapshot()

    assert state.update['phase'] == 'idle'
    assert state.update['generation'] == 0
    assert state.update['components']['gui'] == {
        'current': None, 'candidate': None}
    assert state.update['components']['cli'] == {
        'current': None, 'candidate': None}
    assert state.update['cancellable'] is False
    assert updater.fetch.calls == 0
    assert updater.find.calls == []


def test_check_updates_selects_candidates_and_bumps_generation(updater):
    update = updater.check(('gui',))

    assert update['generation'] == 1
    assert update['phase'] == 'available'
    assert update['components']['gui'] == {
        'current': 'v4.0.0', 'candidate': 'v4.0.1'}
    assert update['components']['cli'] == {
        'current': 'v4.0.0', 'candidate': None}
    assert update['plan_id'] is None
    assert update['confirmation'] is None
    call = updater.find.calls[-1]
    assert call['local_versions']['gui']['version'] == 'v4.0.0'
    assert call['allow_prerelease'] is False
    assert updater.fetch.calls == 1


def test_check_updates_failure_enters_failed(updater):
    updater.fetch.error = RuntimeError('network')

    reply = updater.action('check_updates')

    assert reply.status == 'ok'
    update = updater.wait_phase('failed')
    assert update['generation'] == 1
    assert update['error']['code'] == 'check_failed'
    assert update['error']['message']


def test_check_updates_source_mode_skips_network(updater):
    updater.local = {}

    reply = updater.action('check_updates')

    assert reply.status == 'ok'
    update = updater.update()
    assert update['phase'] == 'failed'
    assert update['error']['code'] == 'source_mode'
    assert update['generation'] == 1
    assert updater.fetch.calls == 0


def test_check_updates_rejects_payload_and_busy(updater):
    bad = updater.action('check_updates', {'extra': 1})

    assert bad.status == 'error'
    assert bad.code == 'invalid_command'

    update = updater.check(('gui',))
    updater.prepare(update, ('gui',))
    updater.download.block = True
    updater.action('confirm_update', {
        'plan_id': updater.update()['plan_id'],
        'generation': update['generation'],
    })
    assert updater.download.started.wait(5.0)

    busy = updater.action('check_updates')

    assert busy.status == 'error'
    assert busy.code == 'busy'
    updater.download.release.set()


def test_confirm_revalidation_does_not_block_dispatcher(
        updater, defer_install_handoff):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.fetch.block = True

    reply = updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})

    assert reply.status == 'ok'
    assert updater.update()['phase'] == 'revalidating'
    assert updater.fetch.started.wait(5.0)

    other = updater.action('set_preferences', {'theme': 'light'})

    assert other.status == 'ok'
    assert updater.session.preferences.theme == 'light'
    assert updater.update()['phase'] == 'revalidating'

    updater.fetch.release.set()
    state = updater.wait_phase('ready')
    assert state['plan_id'] == plan
    assert state['cancellable'] is True


def test_prepare_update_builds_confirmation(updater):
    update = updater.check(('gui', 'cli'))

    reply = updater.action('prepare_update', {
        'generation': update['generation'],
        'components': ['cli', 'gui', 'cli'],
        'restart_gui': True,
    })

    assert reply.status == 'ok'
    state = updater.update()
    assert state['phase'] == 'confirming'
    assert re.fullmatch(r'[0-9a-f]{32}', state['plan_id'])
    assert state['cancellable'] is True
    assert state['confirmation']['restart_gui'] is True
    assert [item['component']
            for item in state['confirmation']['components']] == ['gui', 'cli']
    assert state['confirmation']['components'][0] == {
        'component': 'gui', 'current': 'v4.0.0', 'candidate': 'v4.0.1'}
    assert state['error'] is None


def test_prepare_update_validates_ranges_and_restart(updater):
    update = updater.check(('gui', 'cli'))
    generation = update['generation']

    extra = updater.action('prepare_update', {
        'generation': generation, 'components': ['gui'],
        'restart_gui': False, 'extra': 1})
    missing = updater.action('prepare_update', {
        'generation': generation, 'components': ['gui']})
    stale = updater.action('prepare_update', {
        'generation': generation + 1, 'components': ['gui'],
        'restart_gui': False})
    empty = updater.action('prepare_update', {
        'generation': generation, 'components': [],
        'restart_gui': False})
    unknown = updater.action('prepare_update', {
        'generation': generation, 'components': ['web'],
        'restart_gui': False})
    restart = updater.action('prepare_update', {
        'generation': generation, 'components': ['cli'],
        'restart_gui': True})
    no_candidate = updater.action('prepare_update', {
        'generation': generation, 'components': ['gui', 'web'],
        'restart_gui': False})

    assert extra.code == 'invalid_command'
    assert missing.code == 'invalid_command'
    assert stale.code == 'stale_generation'
    assert empty.code == 'invalid_command'
    assert unknown.code == 'invalid_command'
    assert restart.code == 'invalid_command'
    assert no_candidate.code == 'invalid_command'
    assert updater.update()['phase'] == 'available'


def test_prepare_update_rejects_component_without_candidate(updater):
    update = updater.check(('gui',))

    reply = updater.action('prepare_update', {
        'generation': update['generation'],
        'components': ['cli'],
        'restart_gui': False,
    })

    assert reply.status == 'error'
    assert reply.code == 'no_candidate'
    assert updater.update()['phase'] == 'available'


def test_prepare_update_rejects_wrong_phase(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))

    reply = updater.action('prepare_update', {
        'generation': update['generation'],
        'components': ['gui'],
        'restart_gui': False,
    })

    assert reply.status == 'error'
    assert reply.code == 'invalid_command'
    assert updater.update()['plan_id'] == plan


def test_confirm_revalidates_candidates_and_rejects_change(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    generation = update['generation']

    wrong_plan = updater.action('confirm_update', {
        'plan_id': 'f' * 32, 'generation': generation})
    stale = updater.action('confirm_update', {
        'plan_id': plan, 'generation': generation - 1})
    missing = updater.action('confirm_update', {'plan_id': plan})
    extra = updater.action('confirm_update', {
        'plan_id': plan, 'generation': generation, 'extra': True})

    assert wrong_plan.code == 'no_plan'
    assert stale.code == 'stale_generation'
    assert missing.code == 'invalid_command'
    assert extra.code == 'invalid_command'

    updater.find.result = {'gui': _candidate('gui', size=20)}
    reply = updater.action('confirm_update', {
        'plan_id': plan, 'generation': generation})

    assert reply.status == 'ok'
    state = updater.wait_phase('failed')
    assert state['error']['code'] == 'candidates_changed'
    assert updater.download.calls == []
    assert updater.fetch.calls == 2


def test_revalidation_network_failure_uses_check_failed(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.fetch.error = RuntimeError('network')

    reply = updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})

    assert reply.status == 'ok'
    state = updater.wait_phase('failed')
    assert state['error']['code'] == 'check_failed'
    assert updater.download.calls == []
    assert updater.session.update_flow._temp_dir is None


def test_confirm_downloads_in_plan_directory_and_reaches_ready(
        updater, defer_install_handoff):
    update = updater.check(('gui', 'cli'))
    plan = updater.prepare(update, ('gui', 'cli'))
    expected = [updater.find.result[name] for name in ('gui', 'cli')]

    reply = updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})

    assert reply.status == 'ok'
    state = updater.wait_phase('ready')
    assert state['plan_id'] == plan
    assert state['cancellable'] is True
    assert 'installed' not in state
    assert [candidate.component for candidate, _ in updater.download.calls] == [
        'gui', 'cli']
    assert [path.name for _, path in updater.download.calls] == [
        candidate.asset_name for candidate in expected]
    directories = {path.parent for _, path in updater.download.calls}
    assert len(directories) == 1
    directory = directories.pop()
    assert directory.name.startswith('2rpm-update-')
    assert state['progress'] == {
        'component': 'cli', 'completed_bytes': 10, 'total_bytes': 10}


def test_confirm_writes_progress_before_completion(
        updater, defer_install_handoff):
    updater.download.block = True
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))

    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert updater.download.started.wait(5.0)

    state = updater.update()
    assert state['phase'] == 'downloading'
    assert state['progress'] == {
        'component': 'gui', 'completed_bytes': 3, 'total_bytes': 10}

    updater.download.release.set()
    state = updater.wait_phase('ready')
    assert state['progress'] == {
        'component': 'gui', 'completed_bytes': 10, 'total_bytes': 10}


def test_download_failure_enters_failed_and_cleanup(updater):
    updater.download.error = RuntimeError('boom')
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))

    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})

    state = updater.wait_phase('failed')
    assert state['error']['code'] == 'download_failed'
    assert state['cancellable'] is False
    assert state['progress'] is None
    assert updater.session.update_flow._temp_dir is None


def test_stale_update_events_are_dropped(updater):
    update = updater.check(('gui',))
    generation = update['generation']

    state = updater.dispatcher.post(
        UpdateChecked(generation - 1, {'gui': _candidate('gui', 'v9.9.9')}))

    assert state.update['components']['gui']['candidate'] == 'v4.0.1'

    plan = updater.prepare(update, ('gui',))
    state = updater.dispatcher.post(
        UpdateProgress(generation, 'f' * 32, 'gui', 5, 10))

    assert state.update['progress'] is None
    assert state.update['plan_id'] == plan


def test_cancel_during_confirmation(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))

    reply = updater.action('cancel_update', {'plan_id': plan})

    assert reply.status == 'ok'
    state = updater.update()
    assert state['phase'] == 'cancelled'
    assert state['plan_id'] is None
    assert state['progress'] is None
    assert state['cancellable'] is False
    again = updater.action('cancel_update', {'plan_id': plan})
    assert again.code == 'no_plan'


def test_cancel_during_download(updater):
    updater.download.block = True
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert updater.download.started.wait(5.0)

    reply = updater.action('cancel_update', {'plan_id': plan})

    assert reply.status == 'ok'
    state = updater.update()
    assert state['phase'] == 'cancelling'
    assert state['cancellable'] is False

    updater.download.release.set()
    state = updater.wait_phase('cancelled')
    assert state['progress'] is None
    assert state['plan_id'] is None
    assert updater.session.update_flow._temp_dir is None


def test_cancel_during_download_then_failure_converges_cancelled(updater):
    updater.download.block = True
    updater.download.error = RuntimeError('boom')
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert updater.download.started.wait(5.0)

    updater.action('cancel_update', {'plan_id': plan})
    updater.download.release.set()

    state = updater.wait_phase('cancelled')
    assert state['error'] is None
    assert state['progress'] is None
    assert updater.session.update_flow._temp_dir is None


def test_cancel_during_download_then_finished_converges_cancelled(updater):
    updater.download.block = True
    updater.download.error = RuntimeError('boom')
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert updater.download.started.wait(5.0)
    directory = updater.session.update_flow._temp_dir

    updater.action('cancel_update', {'plan_id': plan})
    state = updater.dispatcher.post(UpdateDownloadFinished(
        update['generation'], plan, directory))

    assert state.update['phase'] == 'cancelled'
    assert state.update['error'] is None
    assert state.update['progress'] is None
    assert updater.session.update_flow._temp_dir is None


def test_cancel_during_revalidation_converges_cancelled(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.fetch.block = True
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert updater.fetch.started.wait(5.0)

    reply = updater.action('cancel_update', {'plan_id': plan})

    assert reply.status == 'ok'
    assert updater.update()['phase'] == 'cancelled'
    updater.fetch.release.set()
    deadline = time.monotonic() + 5.0
    while not updater.find.calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert updater.update()['phase'] == 'cancelled'
    assert updater.update()['error'] is None
    assert updater.download.calls == []


def test_cancel_ready_cleans_staged_files(updater, defer_install_handoff):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    state = updater.wait_phase('ready')
    assert state['cancellable'] is True
    assert updater.session.update_flow._temp_dir is not None

    reply = updater.action('cancel_update', {'plan_id': plan})

    assert reply.status == 'ok'
    state = updater.update()
    assert state['phase'] == 'cancelled'
    assert state['plan_id'] is None
    assert state['progress'] is None
    assert state['cancellable'] is False
    assert updater.session.update_flow._temp_dir is None


def test_cancel_rejected_after_handoff(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.session.update_flow.mark_handed_off()

    reply = updater.action('cancel_update', {'plan_id': plan})

    assert reply.status == 'error'
    assert reply.code == 'not_cancellable'
    assert updater.update()['phase'] == 'confirming'


def test_repeat_confirm_and_concurrent_actions_are_rejected(updater):
    updater.download.block = True
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    payload = {'plan_id': plan, 'generation': update['generation']}
    updater.action('confirm_update', payload)
    assert updater.download.started.wait(5.0)

    repeated = updater.action('confirm_update', payload)
    check = updater.action('check_updates')

    assert repeated.code == 'no_plan'
    assert check.code == 'busy'
    updater.download.release.set()


def test_preference_change_invalidates_plan(updater):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))

    reply = updater.action('set_preferences', {'allow_prerelease': True})

    assert reply.status == 'ok'
    state = updater.update()
    assert state['phase'] == 'idle'
    assert state['generation'] == update['generation'] + 1
    assert state['plan_id'] is None
    assert state['confirmation'] is None
    assert updater.session.preferences.allow_prerelease is True
    stale = updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert stale.code == 'stale_generation'


def test_prerelease_save_failure_reverts_memory_and_keeps_plan(
        updater, monkeypatch):
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    generation = updater.update()['generation']
    path = updater.session._preferences_path

    def explode(*_args):
        raise OSError('无法写入偏好')

    monkeypatch.setattr('modules.webgui.session.save_preferences', explode)

    reply = updater.action('set_preferences', {'allow_prerelease': True})

    assert reply.status == 'ok'
    assert reply.code == 'not_persisted'
    assert updater.session.preferences.allow_prerelease is False
    assert updater.session.update_flow.allow_prerelease is False
    assert updater.session.state_view().page_data['preferences'][
        'allow_prerelease'] is False
    state = updater.update()
    assert state['generation'] == generation
    assert state['phase'] == 'confirming'
    assert state['plan_id'] == plan
    assert not path.exists()


def test_preference_change_rejected_while_downloading(updater):
    updater.download.block = True
    update = updater.check(('gui',))
    plan = updater.prepare(update, ('gui',))
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert updater.download.started.wait(5.0)

    reply = updater.action('set_preferences', {'allow_prerelease': True})

    assert reply.status == 'error'
    assert reply.code == 'busy'
    assert updater.session.preferences.allow_prerelease is False
    updater.download.release.set()


def test_allow_prerelease_reaches_find_after_change(updater):
    updater.action('set_preferences', {'allow_prerelease': True})

    updater.check(('gui',))

    assert updater.find.calls[-1]['allow_prerelease'] is True


class _InstallStub:
    """记录安装交接调用顺序，并可配置 ready 与终态等待。"""

    def __init__(self):
        self.events = []
        self.ready = True
        self.terminal_result = 'committed'
        self.terminal_gate = threading.Event()
        self.terminal_calls = []

    def prepare(self, inputs, *, restart_gui, config_path):
        """记录安装计划输入并返回固定计划替身。"""
        self.events.append(('prepare', inputs, restart_gui, config_path))
        return SimpleNamespace(install_root=Path('E:/fake-root'),
                               plan_id='f' * 32)

    def start(self, plan):
        """记录 Helper 启动并返回进程替身。"""
        self.events.append(('start', plan))
        return SimpleNamespace(pid=1, poll=lambda: None)

    def wait_for_ready(self, install_root, plan_id, *, timeout=30.0,
                       interval=0.05, process=None):
        """记录 ready 轮询并返回预设结果。"""
        self.events.append(('wait', install_root, plan_id))
        return self.ready

    def wait_terminal(self, install_root, plan_id, *, process=None,
                      timeout=300.0, interval=0.1):
        """阻塞到用例放行后返回预设终态。"""
        self.terminal_calls.append((install_root, plan_id))
        self.terminal_gate.wait(5.0)
        return self.terminal_result


@pytest.fixture
def install_stub(monkeypatch):
    """替换安装模块入口，避免测试触发真实 Helper。"""
    stub = _InstallStub()
    monkeypatch.setattr(update_install, 'prepare_install', stub.prepare)
    monkeypatch.setattr(update_install, 'start_install', stub.start)
    monkeypatch.setattr(
        update_install, 'wait_for_ready', stub.wait_for_ready)
    monkeypatch.setattr(
        update_install, 'wait_for_terminal', stub.wait_terminal)
    try:
        yield stub
    finally:
        stub.terminal_gate.set()


def _make_dirty(updater):
    """通过调度器写入一次编辑，使关闭事务需要用户确认。"""
    state = updater.dispatcher.snapshot()
    reply = updater.dispatcher.submit({
        'type': 'edit',
        'request_id': 'install-dirty',
        'document': document_key_to_dict(state.document),
        'edit_seq': state.acknowledged_seq + 1,
        'field': {'path': ['log', 'max_log_files']},
        'raw': '3',
    })
    assert reply.status == 'ok'


def _confirm_download(updater, components, *, restart_gui=False):
    """检查、准备并确认下载指定组件。"""
    update = updater.check(components)
    plan = updater.prepare(update, components, restart_gui=restart_gui)
    reply = updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})
    assert reply.status == 'ok'
    return plan


def _wait_transaction(updater, timeout=5.0):
    """等待关闭事务出现并返回其快照。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        transaction = updater.dispatcher.snapshot().transaction
        if transaction is not None:
            return transaction
        time.sleep(0.01)
    raise AssertionError('等待关闭事务超时')


def _answer_close(updater, transaction, choice):
    """按当前快照回答关闭事务。"""
    state = updater.dispatcher.snapshot()
    return updater.dispatcher.submit({
        'type': 'confirm',
        'request_id': f'close-{choice}',
        'transaction_id': transaction['id'],
        'document': document_key_to_dict(state.document),
        'revision': state.revision,
        'choice': choice,
    })


def test_gui_ready_enters_close_transaction_before_install(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    _make_dirty(updater)
    _confirm_download(updater, ('gui',), restart_gui=True)

    transaction = _wait_transaction(updater)

    assert transaction['kind'] == 'close'
    assert install_stub.events == []
    state = updater.dispatcher.snapshot()
    reply = _answer_close(updater, transaction, 'cancel')
    assert reply.status == 'ok'
    assert install_stub.events == []
    assert updater.session.exit_requested is False
    assert updater.dispatcher.snapshot().transaction is None
    flow = updater.session.update_flow
    assert flow.selected_components() == ('gui',)
    assert [candidate.component
            for candidate, _ in flow.downloaded_members()] == ['gui']
    assert flow.restart_gui is True
    assert updater.update()['phase'] == 'ready'


def test_gui_close_confirmation_starts_install_before_exit(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    _make_dirty(updater)
    _confirm_download(updater, ('gui',), restart_gui=True)
    transaction = _wait_transaction(updater)

    reply = _answer_close(updater, transaction, 'discard')

    assert reply.status == 'ok'
    assert [event[0] for event in install_stub.events] == [
        'prepare', 'start', 'wait']
    inputs = install_stub.events[0][1]
    assert [candidate.component for candidate, _, _ in inputs] == ['gui']
    assert inputs[0][1] == updater.session.program_dir / '2RPM-GUI.exe'
    assert install_stub.events[0][2] is True
    assert install_stub.events[2][1] == Path('E:/fake-root')
    assert updater.session.exit_requested is True
    final = updater.update()
    assert final['phase'] == 'installing'
    assert final['cancellable'] is False


def test_gui_install_not_ready_keeps_window(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    install_stub.ready = False
    _make_dirty(updater)
    _confirm_download(updater, ('gui',))
    transaction = _wait_transaction(updater)

    reply = _answer_close(updater, transaction, 'discard')

    assert reply.status == 'ok'
    assert [event[0] for event in install_stub.events] == [
        'prepare', 'start', 'wait']
    assert updater.session.exit_requested is False
    final = updater.update()
    assert final['phase'] == 'failed'
    assert final['error']['code'] == 'install_failed'


@pytest.mark.parametrize('dirty', [False, True])
def test_gui_gate_disabled_keeps_window_and_draft(updater, install_stub, dirty):
    """安装关闭时，下载完成不能替用户发起退出或丢弃草稿。"""
    if dirty:
        _make_dirty(updater)
    _confirm_download(updater, ('gui',))

    final = updater.wait_phase('failed')

    assert final['error']['code'] == 'install_disabled'
    assert install_stub.events == []
    assert updater.session.exit_requested is False
    assert updater.dispatcher.snapshot().transaction is None
    assert updater.dispatcher.snapshot().dirty is dirty
    assert updater.session.update_flow.downloaded_members() == ()


def test_cli_only_installs_without_exit(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    plan = _confirm_download(updater, ('cli',))

    state = updater.wait_phase('installing')

    assert [event[0] for event in install_stub.events] == [
        'prepare', 'start']
    inputs = install_stub.events[0][1]
    assert [candidate.component for candidate, _, _ in inputs] == ['cli']
    assert inputs[0][1] == updater.session.program_dir / '2RPM.exe'
    assert updater.session.exit_requested is False
    assert updater.dispatcher.snapshot().transaction is None
    assert state['cancellable'] is False
    cancel = updater.action('cancel_update', {'plan_id': plan})
    assert cancel.code == 'not_cancellable'
    flow = updater.session.update_flow
    assert flow.downloaded_members() == ()
    assert flow._temp_dir is None
    deadline = time.monotonic() + 2.0
    while not install_stub.terminal_calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert install_stub.terminal_calls == [
        (Path('E:/fake-root'), 'f' * 32)]


def test_cli_waiter_posts_terminal_event(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    _confirm_download(updater, ('cli',))
    state = updater.wait_phase('installing')
    install_stub.terminal_result = 'rolled_back'

    install_stub.terminal_gate.set()

    final = updater.wait_phase('failed')
    assert final['error']['code'] == 'install_rolled_back'
    assert final['cancellable'] is False
    assert install_stub.terminal_calls == [
        (Path('E:/fake-root'), 'f' * 32)]
    assert state['plan_id'] == final['plan_id']


def test_cli_only_gate_disabled_reports(updater, install_stub):
    _confirm_download(updater, ('cli',))

    state = updater.wait_phase('failed')

    assert state['error']['code'] == 'install_disabled'
    assert install_stub.events == []
    assert updater.session.exit_requested is False


def test_start_install_failure_removes_transaction(updater, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    target = updater.session.program_dir / '2RPM.exe'
    target.write_bytes(b'old-binary')
    real_prepare = update_install.prepare_install
    captured = {}

    def prepare(inputs, **kwargs):
        plan = real_prepare(inputs, **kwargs)
        captured['plan'] = plan
        return plan

    def fail(_plan):
        raise update_install.UpdateInstallError('boom')

    monkeypatch.setattr(update_install, 'prepare_install', prepare)
    monkeypatch.setattr(update_install, 'start_install', fail)
    monkeypatch.setattr(
        self_utils, 'read_identity_resource',
        lambda path: BuildIdentity(
            'v4.0.1', 'PyInstaller', 'AMD64', 'test', '2RPM', 'cli'),
        raising=False)
    updater.find.result = {'cli': _download_candidate('cli')}
    reply = updater.action('check_updates')
    assert reply.status == 'ok'
    update = updater.wait_phase('available')
    plan = updater.prepare(update, ('cli',))
    updater.action('confirm_update', {
        'plan_id': plan, 'generation': update['generation']})

    state = updater.wait_phase('failed')

    assert state['error']['code'] == 'install_failed'
    transaction = (
        captured['plan'].install_root / update_install.TRANSACTION_DIR_NAME /
        captured['plan'].plan_id)
    assert not transaction.exists()
    flow = updater.session.update_flow
    assert flow.downloaded_members() == ()
    assert flow._temp_dir is None
    assert updater.session.exit_requested is False


def test_wait_ready_failure_clears_members_without_discard(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    discarded = []
    monkeypatch.setattr(
        update_install, 'discard_transaction',
        lambda *args: discarded.append(args))
    install_stub.ready = False
    _make_dirty(updater)
    _confirm_download(updater, ('gui',))
    transaction = _wait_transaction(updater)

    reply = _answer_close(updater, transaction, 'discard')

    assert reply.status == 'ok'
    assert discarded == []
    assert updater.session.exit_requested is False
    final = updater.update()
    assert final['phase'] == 'failed'
    assert final['error']['code'] == 'install_failed'
    flow = updater.session.update_flow
    assert flow.downloaded_members() == ()
    assert flow._temp_dir is None


@pytest.mark.parametrize(('terminal', 'phase', 'code'), [
    ('committed', 'installed', None),
    ('rolled_back', 'failed', 'install_rolled_back'),
    ('recovery_required', 'failed', 'install_recovery_required'),
    ('cancelled', 'failed', 'install_failed'),
    (None, 'failed', 'install_failed'),
])
def test_cli_terminal_mapping(
        updater, install_stub, monkeypatch, terminal, phase, code):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    _confirm_download(updater, ('cli',))
    state = updater.wait_phase('installing')
    plan_id = state['plan_id']

    updater.dispatcher.post(UpdateInstallFinished(
        state['generation'], plan_id, terminal))

    final = updater.update()
    assert final['phase'] == phase
    assert final['cancellable'] is False
    assert final['plan_id'] == plan_id
    if code is None:
        assert final['error'] is None
    else:
        assert final['error']['code'] == code


def test_install_finished_stale_events_are_dropped(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    _confirm_download(updater, ('cli',))
    state = updater.wait_phase('installing')

    updater.dispatcher.post(UpdateInstallFinished(
        state['generation'] - 1, state['plan_id'], 'committed'))
    updater.dispatcher.post(UpdateInstallFinished(
        state['generation'], 'f' * 32, 'committed'))

    assert updater.update()['phase'] == 'installing'


def test_installed_blocks_new_check_and_cancel(
        updater, install_stub, monkeypatch):
    monkeypatch.setattr(update_install, 'PRODUCTION_INSTALL_ENABLED', True)
    _confirm_download(updater, ('cli',))
    state = updater.wait_phase('installing')
    plan_id = state['plan_id']
    updater.dispatcher.post(UpdateInstallFinished(
        state['generation'], plan_id, 'committed'))
    assert updater.update()['phase'] == 'installed'

    check = updater.action('check_updates')
    cancel = updater.action('cancel_update', {'plan_id': plan_id})

    assert check.code == 'busy'
    assert cancel.code == 'not_cancellable'


@pytest.mark.parametrize(('status', 'code'), [
    ('active', 'busy'),
    ('recoverable', 'install_recovery_required'),
    ('blocked', 'install_recovery_required'),
])
def test_check_updates_rejects_foreign_pending_install(
        updater, status, code):
    """外来未决事务阻止检查更新，且不触发网络。"""
    updater.session._update_inspect = lambda root: {
        'status': status, 'transaction_id': 'f' * 32, 'message': ''}

    reply = updater.action('check_updates')

    assert reply.status == 'error'
    assert reply.code == code
    assert updater.fetch.calls == 0
    assert updater.find.calls == []


def test_check_updates_allows_own_pending_install(updater):
    """本会话自己的安装事务不阻断检查更新。"""
    owned = 'f' * 32
    updater.session._install_transaction_id = owned
    updater.session._update_inspect = lambda root: {
        'status': 'recoverable', 'transaction_id': owned, 'message': ''}

    update = updater.check(('gui',))

    assert update['phase'] == 'available'
    assert updater.fetch.calls == 1


@pytest.mark.parametrize(('status', 'code'), [
    ('active', 'busy'),
    ('recoverable', 'install_recovery_required'),
    ('blocked', 'install_recovery_required'),
])
@pytest.mark.parametrize('owned', [False, True])
def test_launch_cli_rejects_foreign_pending_install(h, status, code, owned):
    """外来未决事务阻止启动 CLI，且不创建进程。"""
    h.session._update_inspect = lambda root: {
        'status': status, 'transaction_id': 'f' * 32, 'message': ''}
    if owned:
        h.session._install_transaction_id = 'f' * 32

    reply = h.action('launch_cli')

    assert reply.status == 'error'
    assert reply.code == code
    assert h.cli.spawned == []


def test_update_state_recovery_defaults_none(updater):
    assert updater.update()['recovery'] is None


def test_retry_recovery_accepts_recoverable_and_reports_terminal(
        updater, monkeypatch):
    """受理后先记录已启动，后台终态到达才更新为终态。"""
    transaction_id = 'c' * 32
    updater.session._update_inspect = lambda root: {
        'status': 'recoverable',
        'transaction_id': transaction_id,
        'message': '',
    }
    started = []
    process = SimpleNamespace()
    updater.session._update_recover = (
        lambda root, requested: started.append((root, requested)) or process)
    gate = threading.Event()

    def wait_terminal(root, requested, *, process=None, timeout=300.0,
                      interval=0.1):
        gate.wait(5.0)
        return 'rolled_back'

    monkeypatch.setattr(
        update_install, 'wait_for_terminal', wait_terminal)

    reply = updater.action(
        'retry_recovery', {'transaction_id': transaction_id})

    assert reply.status == 'ok'
    assert reply.code == 'recovery_started'
    assert started == [(updater.session._install_root(), transaction_id)]
    assert updater.update()['recovery'] == {
        'transaction_id': transaction_id, 'status': 'started'}

    gate.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        recovery = updater.update()['recovery']
        if recovery is not None and recovery['status'] == 'rolled_back':
            break
        time.sleep(0.01)
    assert updater.update()['recovery'] == {
        'transaction_id': transaction_id, 'status': 'rolled_back'}


def test_recovery_terminal_applies_after_generation_change(updater):
    """恢复终态按事务归属，不受更新代次递增影响；异事务仍丢弃。"""
    transaction_id = 'c' * 32
    flow = updater.session.update_flow
    flow.begin_recovery(transaction_id)
    generation = flow.state()['generation']
    flow.invalidate('preferences')

    updater.dispatcher.post(
        UpdateRecoveryFinished(generation, 'd' * 32, 'rolled_back'))
    assert updater.update()['recovery'] == {
        'transaction_id': transaction_id, 'status': 'started'}

    updater.dispatcher.post(
        UpdateRecoveryFinished(generation, transaction_id, 'rolled_back'))
    assert updater.update()['recovery'] == {
        'transaction_id': transaction_id, 'status': 'rolled_back'}


@pytest.mark.parametrize(('report', 'code'), [
    ({'status': 'active', 'transaction_id': 'c' * 32, 'message': ''}, 'busy'),
    ({'status': 'blocked', 'transaction_id': 'c' * 32, 'message': ''},
     'install_recovery_required'),
    ({'status': 'clear', 'transaction_id': None, 'message': ''}, 'no_plan'),
    ({'status': 'recoverable', 'transaction_id': 'd' * 32, 'message': ''},
     'install_recovery_required'),
])
def test_retry_recovery_rejects_non_recoverable(
        updater, report, code):
    """非目标事务的可恢复状态一律拒绝且不启动 Helper。"""
    transaction_id = 'c' * 32
    updater.session._update_inspect = lambda root: dict(report)
    called = []
    updater.session._update_recover = (
        lambda *args: called.append(args) or SimpleNamespace())

    reply = updater.action(
        'retry_recovery', {'transaction_id': transaction_id})

    assert reply.status == 'error'
    assert reply.code == code
    assert called == []
    assert updater.update()['recovery'] is None


@pytest.mark.parametrize('payload', [
    {},
    {'transaction_id': 'xyz'},
    {'transaction_id': 'c' * 32, 'extra': True},
    {'transaction_id': 1},
], ids=['missing', 'short', 'extra', 'not-string'])
def test_retry_recovery_rejects_invalid_payload(updater, payload):
    """恢复负载必须严格只含一个合法事务标识。"""
    called = []
    updater.session._update_recover = (
        lambda *args: called.append(args) or SimpleNamespace())

    reply = updater.action('retry_recovery', payload)

    assert reply.status == 'error'
    assert reply.code == 'invalid_command'
    assert called == []
