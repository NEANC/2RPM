#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""受限桥接测试：拒绝零副作用、异常隔离与只读轮询。"""

import pytest

from modules.webgui.bridge import Bridge
from modules.webgui.bridge import MAX_COMMAND_STRING_LENGTH

DOCUMENT = {'document_id': 'a' * 32, 'generation': 1}


def _command(name='save', **extra):
    command = {
        'type': 'action',
        'request_id': 'request-1',
        'document': dict(DOCUMENT),
        'acknowledged_seq': 0,
        'name': name,
        'payload': {},
    }
    command.update(extra)
    return command


class FakeDispatcher:
    """记录调用并按预设行为返回的调度器替身。"""

    def __init__(self, *, failure=None):
        self.failure = failure
        self.submitted = []
        self.polled = []
        self.state = {
            'document': dict(DOCUMENT),
            'acknowledged_seq': 0,
            'transaction': None,
        }

    def dispatch(self, command):
        self.submitted.append(command)
        if self.failure is not None:
            raise self.failure
        return {
            'request_id': command['request_id'],
            'status': 'ok',
            'code': 'accepted',
            'state': dict(self.state),
        }

    def poll(self, after_version):
        self.polled.append(after_version)
        state = dict(self.state) if after_version < 1 else None
        return {'state_version': 1, 'state': state}


class FakeResources:
    """记录文档切换通知与已登记预览的资源替身。"""

    def __init__(self):
        self.documents = []
        self.previews = {}

    def observe_document(self, document):
        self.documents.append(document)

    def preview(self, preview_id):
        return self.previews.get(preview_id)


class ExplodingResources:
    """资源层所有调用都抛错，用于验证桥接不泄露异常。"""

    def observe_document(self, document):
        raise RuntimeError('resource state failed')

    def preview(self, preview_id):
        raise RuntimeError('resource preview failed')


def test_non_mapping_is_rejected_without_side_effect():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)

    for payload in (None, [], 'text', 3):
        reply = bridge.dispatch(payload)
        assert reply['status'] == 'error'
        assert reply['code'] == 'invalid_command'
        assert reply['request_id'] == ''
    assert dispatcher.submitted == []
    assert dispatcher.polled == [-1, -1, -1, -1]


def test_unknown_key_is_rejected_without_side_effect():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)

    reply = bridge.dispatch(_command(extra='value'))

    assert reply['code'] == 'invalid_command'
    assert dispatcher.submitted == []


def test_unknown_action_is_rejected_without_side_effect():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)

    reply = bridge.dispatch(_command('delete_everything'))

    assert reply['code'] == 'unknown_action'
    assert dispatcher.submitted == []


def test_wrong_field_type_is_rejected_without_side_effect():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)
    command = _command()
    command['acknowledged_seq'] = '0'

    reply = bridge.dispatch(command)

    assert reply['code'] == 'invalid_command'
    assert dispatcher.submitted == []


def test_dispatch_never_leaks_exceptions():
    dispatcher = FakeDispatcher(failure=RuntimeError('secret stack detail'))
    bridge = Bridge(dispatcher)

    reply = bridge.dispatch(_command())

    assert reply['status'] == 'error'
    assert reply['code'] == 'internal_error'
    assert 'secret stack detail' not in str(reply)
    assert dispatcher.submitted == [_command()]


def test_valid_command_reaches_dispatcher():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)

    reply = bridge.dispatch(_command())

    assert reply['status'] == 'ok'
    assert dispatcher.submitted == [_command()]


def test_poll_is_read_only_and_version_semantic():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)

    first = bridge.poll(0)
    second = bridge.poll(1)

    assert first['state_version'] == 1
    assert first['state'] == dispatcher.state
    assert second['state_version'] == 1
    assert second['state'] is None
    assert dispatcher.polled == [0, 1]
    assert dispatcher.submitted == []


def test_poll_treats_invalid_version_as_zero():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)

    assert bridge.poll('1')['state'] is not None
    assert dispatcher.polled == [0]


def test_bridge_only_exposes_control_surface():
    bridge = Bridge(FakeDispatcher())

    public = {
        name for name in dir(bridge)
        if not name.startswith('_') and callable(getattr(bridge, name))
    }

    assert public == {'dispatch', 'poll', 'preview'}


def test_preview_returns_only_registered_ids():
    resources = FakeResources()
    resources.previews['a' * 16] = 'data:image/png;base64,AA=='
    bridge = Bridge(FakeDispatcher(), resources)

    assert bridge.preview('a' * 16).startswith('data:image/png;base64,')
    assert bridge.preview('0' * 16) is None
    assert bridge.preview('../shot.png') is None
    assert bridge.preview('..\\shot.png') is None
    assert bridge.preview(None) is None


def test_preview_contains_resource_failure():
    bridge = Bridge(FakeDispatcher(), ExplodingResources())

    assert bridge.preview('a' * 16) is None


def test_dispatch_contains_resource_failure():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher, ExplodingResources())

    reply = bridge.dispatch(_command())

    assert reply['status'] == 'error'
    assert reply['code'] == 'internal_error'
    assert dispatcher.submitted == [_command()]


def test_invalid_dispatch_contains_resource_failure():
    bridge = Bridge(FakeDispatcher(), ExplodingResources())

    reply = bridge.dispatch({'type': 'action'})

    assert reply['status'] == 'error'
    assert reply['code'] == 'invalid_command'


def test_poll_contains_resource_failure():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher, ExplodingResources())

    result = bridge.poll(0)

    assert result == {'state_version': 0, 'state': None}
    assert dispatcher.polled == [0]
    assert dispatcher.submitted == []


def test_oversized_string_is_rejected_without_dispatch():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)
    command = _command()
    command['request_id'] = 'r' * (MAX_COMMAND_STRING_LENGTH + 1)

    reply = bridge.dispatch(command)

    assert reply['status'] == 'error'
    assert reply['code'] == 'command_too_large'
    assert reply['request_id'] == ''
    assert dispatcher.submitted == []


def test_oversized_nested_string_is_rejected_without_dispatch():
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)
    command = _command()
    command['payload'] = {
        'text': 'x' * (MAX_COMMAND_STRING_LENGTH + 1),
    }

    reply = bridge.dispatch(command)

    assert reply['status'] == 'error'
    assert reply['code'] == 'command_too_large'
    assert dispatcher.submitted == []


def test_document_switch_notifies_resources():
    dispatcher = FakeDispatcher()
    resources = FakeResources()
    bridge = Bridge(dispatcher, resources)
    bridge.dispatch(_command())
    bridge.poll(0)
    dispatcher.state = {
        'document': {'document_id': 'b' * 32, 'generation': 2},
        'acknowledged_seq': 0,
        'transaction': None,
    }
    bridge.poll(0)

    assert resources.documents == [DOCUMENT, DOCUMENT,
                                   {'document_id': 'b' * 32, 'generation': 2}]
