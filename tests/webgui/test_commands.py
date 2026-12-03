import copy
import json
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import get_args
from typing import get_origin

import pytest

from modules.webgui import contracts
from modules.webgui import fields
from modules.webgui.fields import item_key


CONTRACT_PATH = Path(__file__).parent / 'fixtures' / 'bridge_contract.json'

CHANNELS_PATH = 'push.push_channel_settings.channels'


def _document(h):
    key = h.state.document
    return {'document_id': key.document_id, 'generation': key.generation}


def _edit_command(h, seq, raw='1', path=('log', 'max_log_files')):
    return {
        'type': 'edit',
        'request_id': f'raw-{seq}',
        'document': _document(h),
        'edit_seq': seq,
        'field': {'path': list(path), 'item_id': None},
        'raw': raw,
    }


def test_unknown_command_and_action_are_rejected(h):
    before = h.state
    draft_before = copy.deepcopy(h.draft_tree)
    file_before = h.path.read_bytes()

    reply = h.dispatch({'type': 'inspect', 'request_id': 'r1'})
    assert reply['status'] == 'error'
    assert reply['code'] == 'unknown_command'
    assert set(reply) == {'request_id', 'status', 'code', 'state'}
    assert reply['request_id'] == 'r1'
    assert reply['state']['state_version'] == before.state_version

    unknown = h.action('explode')
    assert unknown.status == 'error'
    assert unknown.code == 'unknown_action'
    assert h.state.state_version == before.state_version
    assert h.draft_tree == draft_before
    assert h.path.read_bytes() == file_before
    assert h.writes == 0


def test_object_and_extra_key_injection_rejected(h):
    before = h.state
    draft_before = copy.deepcopy(h.draft_tree)
    file_before = h.path.read_bytes()

    extra = _edit_command(h, 1)
    extra['__dict__'] = {}
    assert h.submit(extra).code == 'invalid_command'
    assert h.submit(object()).code == 'invalid_command'
    assert h.submit([('type', 'edit')]).code == 'invalid_command'

    nested = _edit_command(h, 1)
    nested['document']['extra'] = True
    assert h.submit(nested).code == 'invalid_command'

    bad_field = _edit_command(h, 1)
    bad_field['field']['index'] = 0
    assert h.submit(bad_field).code == 'invalid_command'

    bool_seq = _edit_command(h, True)
    assert h.submit(bool_seq).code == 'invalid_command'

    bad_raw = _edit_command(h, 1, raw={'value': 1})
    assert h.submit(bad_raw).code == 'invalid_command'

    assert h.state.state_version == before.state_version
    assert h.state.revision == 0
    assert h.draft_tree == draft_before
    assert h.path.read_bytes() == file_before
    assert h.writes == 0


def test_invalid_item_and_hidden_field_rejected(h):
    original = h.path.read_bytes()
    draft_before = copy.deepcopy(h.draft_tree)
    channels = h.state.rows[CHANNELS_PATH]
    assert channels

    invalid = h.edit(
        'push.push_channel_settings.channels.token', 'secret',
        item_id='missing')
    assert invalid.status == 'error'
    assert invalid.code == 'unknown_item'

    hidden = h.edit('push.templates.on_end.capture_screenshot', False)
    assert hidden.code == 'unknown_field'
    hidden_cwd = h.edit('monitor.launch.cwd', r'C:\tmp')
    assert hidden_cwd.code == 'unknown_field'
    unknown = h.edit('push.templates.on_end.nonsense', 'x')
    assert unknown.code == 'unknown_field'
    scalar_with_item = h.edit('log.max_log_files', '3', item_id=channels[0])
    assert scalar_with_item.code == 'unknown_field'

    assert 'push.templates.on_end.capture_screenshot' not in h.state.raw
    assert 'monitor.launch.cwd' not in h.state.raw
    assert h.state.revision == 0
    assert h.draft_tree == draft_before
    assert h.writes == 0
    assert h.path.read_bytes() == original


def test_rows_are_session_identities_not_written_to_yaml(h):
    rows = h.state.rows
    assert rows['push.screenshot.targets'] == ()
    assert len(rows['push.screenshot.image_host']) == 1
    assert len(rows[CHANNELS_PATH]) == 5

    text = h.path.read_text(encoding='utf-8')
    for item_ids in rows.values():
        for item_id in item_ids:
            assert item_id not in text

    assert h.state.rows == rows


def _channel_with_provider(h, provider):
    channels = h.state.items[CHANNELS_PATH]
    return next(item_id for item_id, values in channels.items()
                if values['provider'] == provider)


def test_credentials_marked_sensitive_and_not_echoed(h):
    sensitive = h.state.sensitive
    assert 'push.push_channel_settings.channels.token' in sensitive
    assert 'push.push_channel_settings.channels.password' in sensitive
    assert 'push.screenshot.image_host.token' in sensitive

    channel = _channel_with_provider(h, 'dingtalk')
    key = item_key(('push', 'push_channel_settings', 'channels'),
                   channel, 'token')
    file_before = h.path.read_bytes()
    accepted = h.edit(
        'push.push_channel_settings.channels.token', 'plain-secret',
        seq=1, item_id=channel)
    assert accepted.status == 'ok'
    assert h.state.raw[key] == 'plain-secret'
    assert h.state.items[CHANNELS_PATH][channel]['token'] == 'plain-secret'
    assert h.path.read_bytes() == file_before
    assert h.writes == 0

    rejected = h.edit(
        'push.push_channel_settings.channels.token', 'plain-secret',
        seq=2, item_id='missing')
    assert rejected.status == 'error'
    assert rejected.code == 'unknown_item'
    assert 'plain-secret' not in rejected.code
    assert {field.name for field in dataclass_fields(type(rejected))} == {
        'request_id', 'status', 'code', 'state'}


@pytest.mark.parametrize(('provider', 'name', 'allowed'), [
    ('pushdeer', 'pushkey', True),
    ('pushdeer', 'key', True),
    ('pushdeer', 'token', False),
    ('serverchanturbo', 'sctkey', True),
    ('serverchanturbo', 'key', True),
    ('serverchanturbo', 'sckey', False),
    ('serverchan', 'sckey', True),
    ('qmsg', 'userid', False),
    ('dingtalk', 'agentid', False),
])
def test_channel_whitelist_follows_onepush_metadata(provider, name, allowed):
    resolved = fields.resolve(
        ('push', 'push_channel_settings', 'channels', name), 'item', provider)
    assert (resolved is not None) is allowed


def test_channel_edit_follows_current_provider(h):
    item_id = h.state.rows[CHANNELS_PATH][0]

    provider_reply = h.edit(
        f'{CHANNELS_PATH}.provider', 'pushdeer', seq=1, item_id=item_id)
    assert provider_reply.status == 'ok'

    accepted = h.edit(
        f'{CHANNELS_PATH}.pushkey', 'PUSHKEY', seq=2, item_id=item_id)
    assert accepted.status == 'ok'
    key = item_key(('push', 'push_channel_settings', 'channels'),
                   item_id, 'pushkey')
    assert h.state.raw[key] == 'PUSHKEY'
    assert h.state.items[CHANNELS_PATH][item_id]['pushkey'] == 'PUSHKEY'

    rejected = h.edit(
        f'{CHANNELS_PATH}.token', 'TOKEN', seq=3, item_id=item_id)
    assert rejected.status == 'error'
    assert rejected.code == 'unknown_field'


def test_concurrent_submits_preserve_order_and_state(h):
    total = 16

    def submit(seq):
        return seq, h.edit('log.max_log_files', f'v{seq}', seq=seq)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(1, total + 1)))

    request_ids = {reply.request_id for _, reply in results}
    assert len(request_ids) == total
    accepted = [seq for seq, reply in results if reply.status == 'ok']
    assert accepted == list(range(1, len(accepted) + 1))
    assert accepted

    state = h.state
    assert state.acknowledged_seq == len(accepted)
    assert state.revision == len(accepted)
    assert state.raw['log.max_log_files'] == f'v{len(accepted)}'
    assert state.dirty is True
    assert h.writes == 0


def test_dispatcher_keeps_running_after_session_failure(h, monkeypatch):
    command = _edit_command(h, 1)
    original_edit = h.session.apply_edit
    original_view = h.session.state_view

    def explode_edit(_command):
        raise RuntimeError('编辑失败')

    def explode_view():
        raise RuntimeError('快照失败')

    monkeypatch.setattr(h.session, 'apply_edit', explode_edit)
    monkeypatch.setattr(h.session, 'state_view', explode_view)

    results = []
    worker = threading.Thread(
        target=lambda: results.append(h.dispatcher.submit(command)),
        daemon=True)
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive(), '会话异常后调度器不再响应'
    assert results
    assert results[0].status == 'error'
    assert results[0].code == 'internal_error'
    assert results[0].state.revision == 0

    monkeypatch.setattr(h.session, 'apply_edit', original_edit)
    monkeypatch.setattr(h.session, 'state_view', original_view)
    follow_up = dict(_edit_command(h, 1))
    follow_up['request_id'] = 'after-failure'
    reply = h.dispatcher.submit(follow_up)
    assert reply.status == 'ok'
    assert reply.code == 'applied'


def test_closed_dispatcher_answers_immediately(h):
    h.dispatcher.close()
    outcomes = {}

    def exercise():
        outcomes['submit'] = h.dispatcher.submit(_edit_command(h, 1))
        outcomes['snapshot'] = h.dispatcher.snapshot()
        outcomes['poll'] = h.dispatcher.poll(0)

    worker = threading.Thread(target=exercise, daemon=True)
    worker.start()
    worker.join(timeout=3)

    assert not worker.is_alive(), '关闭后调度器仍在等待'
    assert outcomes['submit'].status == 'error'
    assert outcomes['submit'].code == 'closed'
    assert outcomes['snapshot'].revision == 0
    assert outcomes['poll']['state']['revision'] == 0


def test_close_drains_pending_commands(h, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    original_edit = h.session.apply_edit

    def slow_edit(command):
        started.set()
        release.wait(timeout=2)
        return original_edit(command)

    monkeypatch.setattr(h.session, 'apply_edit', slow_edit)
    first = _edit_command(h, 1)
    second = dict(_edit_command(h, 2))
    second['request_id'] = 'pending-2'
    outcomes = {}

    first_thread = threading.Thread(
        target=lambda: outcomes.__setitem__(
            'first', h.dispatcher.submit(first)), daemon=True)
    first_thread.start()
    assert started.wait(3)
    second_thread = threading.Thread(
        target=lambda: outcomes.__setitem__(
            'second', h.dispatcher.submit(second)), daemon=True)
    second_thread.start()

    h.dispatcher.close()
    second_thread.join(timeout=3)
    assert not second_thread.is_alive(), '关闭时未置位排队任务'
    assert outcomes['second'].status == 'error'
    assert outcomes['second'].code == 'closed'

    release.set()
    first_thread.join(timeout=5)
    assert not first_thread.is_alive()


def test_timed_out_pending_edit_does_not_apply_later(h, monkeypatch):
    """等待超时的排队编辑在消费者恢复后仍不得写入草稿。"""
    from modules.webgui import dispatcher

    monkeypatch.setattr(dispatcher, '_WAIT_SECONDS', 0.2)
    started = threading.Event()
    release = threading.Event()
    original_edit = h.session.apply_edit

    def slow_edit(command):
        if command.edit_seq == 1:
            started.set()
            release.wait(timeout=3)
        return original_edit(command)

    monkeypatch.setattr(h.session, 'apply_edit', slow_edit)
    first_result = []
    first = threading.Thread(
        target=lambda: first_result.append(
            h.dispatcher.submit(_edit_command(h, 1))), daemon=True)
    first.start()
    assert started.wait(2)

    try:
        second = h.dispatcher.submit(_edit_command(h, 2, raw='99'))
        assert second.code == 'timeout'
    finally:
        release.set()
        first.join(timeout=3)

    assert not first.is_alive()
    assert h.dispatcher.snapshot().revision == 1
    assert h.dispatcher.snapshot().raw['log.max_log_files'] != '99'


def test_running_edit_waits_for_actual_result_after_deadline(h, monkeypatch):
    """开始执行的命令超过等待时限仍返回其真实结果。"""
    from modules.webgui import dispatcher

    monkeypatch.setattr(dispatcher, '_WAIT_SECONDS', 0.05)
    started = threading.Event()
    release = threading.Event()
    original_edit = h.session.apply_edit

    def slow_edit(command):
        started.set()
        release.wait(timeout=3)
        return original_edit(command)

    monkeypatch.setattr(h.session, 'apply_edit', slow_edit)
    replies = []
    worker = threading.Thread(
        target=lambda: replies.append(
            h.dispatcher.submit(_edit_command(h, 1))), daemon=True)
    worker.start()
    assert started.wait(2)
    worker.join(timeout=0.2)
    assert worker.is_alive()
    release.set()
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert replies[0].code == 'applied'
    assert h.dispatcher.snapshot().revision == 1


def test_poll_does_not_wait_for_running_command(h, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    original_edit = h.session.apply_edit

    def slow_edit(command):
        started.set()
        release.wait(timeout=2)
        return original_edit(command)

    monkeypatch.setattr(h.session, 'apply_edit', slow_edit)
    result = []
    worker = threading.Thread(
        target=lambda: result.append(h.dispatcher.submit(_edit_command(h, 1))),
        daemon=True)
    worker.start()
    assert started.wait(3)

    begin = time.monotonic()
    polled = h.dispatcher.poll(0)
    elapsed = time.monotonic() - begin

    release.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert elapsed < 1.0, '长命令执行期间 poll 发生阻塞'
    assert polled['state_version'] == 1
    assert polled['state']['revision'] == 0

    final = h.dispatcher.poll(0)
    assert final['state']['revision'] == 1
    assert final['state_version'] == 2


def test_channel_whitelist_accepts_quoted_provider():
    resolved = fields.resolve(
        ('push', 'push_channel_settings', 'channels', 'pushkey'),
        'item', "'pushdeer'")
    assert resolved is not None
    assert resolved.kind == 'text'


def test_unrepresentable_edit_rejected_without_side_effects(h):
    draft_before = copy.deepcopy(h.draft_tree)
    file_before = h.path.read_bytes()

    reply = h.edit('log.max_log_files', True, seq=1)

    assert reply.status == 'error'
    assert reply.code == 'unrepresentable'
    assert h.state.revision == 0
    assert h.state.acknowledged_seq == 0
    assert h.draft_tree == draft_before
    assert h.path.read_bytes() == file_before
    assert h.writes == 0


def test_confirm_reports_stale_revision_and_missing_transaction(h):
    document = _document(h)

    stale = h.submit({
        'type': 'confirm',
        'request_id': 'confirm-stale',
        'transaction_id': 'transaction-1',
        'document': document,
        'revision': 1,
        'choice': 'yes',
    })
    assert stale.status == 'error'
    assert stale.code == 'stale_revision'

    missing = h.submit({
        'type': 'confirm',
        'request_id': 'confirm-missing',
        'transaction_id': 'transaction-1',
        'document': document,
        'revision': 0,
        'choice': 'yes',
    })
    assert missing.status == 'error'
    assert missing.code == 'no_transaction'

    assert h.state.revision == 0
    assert h.state.acknowledged_seq == 0
    assert h.writes == 0


def _tags(annotation):
    if annotation is contracts.ActionName:
        return {'ActionName'}
    origin = get_origin(annotation)
    if origin is types.UnionType:
        merged = set()
        for argument in get_args(annotation):
            merged |= _tags(argument)
        return merged
    if origin in (tuple, list):
        return {'array'}
    if origin is dict:
        return {'object'}
    if annotation is str:
        return {'string'}
    if annotation is bool:
        return {'boolean'}
    if annotation is int:
        return {'integer'}
    if annotation is type(None):
        return {'null'}
    if isinstance(annotation, type):
        return {annotation.__name__}
    raise AssertionError(f'未识别注解: {annotation!r}')


def _leaf_tags(annotation):
    origin = get_origin(annotation)
    if origin is dict:
        return _leaf_tags(get_args(annotation)[1])
    return _tags(annotation)


def test_bridge_contract_matches_contracts_module():
    contract = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
    assert contract['protocol_version'] == contracts.PROTOCOL_VERSION
    assert sorted(contract['actions']) == sorted(contracts.ACTION_NAMES)
    assert set(contract['commands']) == {'edit', 'action', 'confirm'}

    classes = {
        'DocumentKey': contracts.DocumentKey,
        'FieldRef': contracts.FieldRef,
        'EditCommand': contracts.EditCommand,
        'ActionCommand': contracts.ActionCommand,
        'ConfirmCommand': contracts.ConfirmCommand,
        'Reply': contracts.Reply,
        'StateView': contracts.StateView,
    }
    assert set(contract['objects']) == set(classes)
    for name, cls in classes.items():
        declared = contract['objects'][name]
        declared_fields = {field.name: field.type
                           for field in dataclass_fields(cls)}
        assert set(declared) == set(declared_fields)
        for field_name, annotation in declared_fields.items():
            assert (_tags(annotation)
                    == set(declared[field_name].split('|'))), (name, field_name)

    wire_types = {
        'edit': contracts.EditCommand,
        'action': contracts.ActionCommand,
        'confirm': contracts.ConfirmCommand,
    }
    for command_type, cls in wire_types.items():
        wire = contract['commands'][command_type]
        assert set(wire) == {field.name for field in dataclass_fields(cls)} | {
            'type'}
        assert wire['type'] == command_type
        for field in dataclass_fields(cls):
            assert wire[field.name] == contract['objects'][cls.__name__][
                field.name]

    assert set(contract['reply']) == {'request_id', 'status', 'code', 'state'}
    assert contract['poll'] == {
        'state_version': 'integer', 'state': 'StateView|null'}
    assert contract['value_types'] == {
        'StateView.raw': 'string|boolean|null',
        'StateView.items': 'string|boolean|null',
    }

    state_fields = {field.name: field.type
                    for field in dataclass_fields(contracts.StateView)}
    for name, declared in contract['value_types'].items():
        field_name = name.partition('.')[2]
        assert _leaf_tags(state_fields[field_name]) == set(declared.split('|'))


def test_dispatch_reply_shape_matches_contract(h):
    contract = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
    command = {
        'type': 'action',
        'request_id': 'shape-1',
        'document': _document(h),
        'acknowledged_seq': 0,
        'name': 'validate',
        'payload': {},
    }
    reply = h.dispatch(command)

    assert set(reply) == set(contract['reply'])
    assert set(reply['state']) == set(contract['objects']['StateView'])
    assert isinstance(reply['state']['raw'], dict)
    assert isinstance(reply['state']['rows'], dict)
    assert isinstance(reply['state']['items'], dict)
    assert isinstance(reply['state']['sensitive'], list)

    polled = h.dispatcher.poll(0)
    assert set(polled) == set(contract['poll'])
    assert set(polled['state']) == set(contract['objects']['StateView'])
    assert h.dispatcher.poll(polled['state_version'])['state'] is None
