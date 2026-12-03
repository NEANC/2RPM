import copy

from modules.webgui.contracts import DocumentKey
from modules.webgui.fields import item_key
from modules.webgui.fields import list_key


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
