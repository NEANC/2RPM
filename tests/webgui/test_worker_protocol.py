#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""worker 协议测试：版本、帧格式、请求三元身份与结果严格性。"""

import io
import json

import pytest

from modules.webgui import worker_protocol as protocol
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import DocumentKey
from modules.webgui.test_service import RESULT_STATUSES
from modules.webgui.test_service import TestRequest as Request

REQUEST_ID = 'test-' + 'a' * 16
DOCUMENT = DocumentKey('b' * 32, 3)


def _request(**overrides):
    """构造固定身份的测试请求。

    Args:
        **overrides: 需要覆盖的字段。

    Returns:
        TestRequest: 深层内容为普通 JSON 结构的请求。
    """
    values = {
        'protocol_version': PROTOCOL_VERSION,
        'request_id': REQUEST_ID,
        'document': DOCUMENT,
        'revision': 5,
        'config': {'push': {'channels': []}},
        'config_dir': r'C:\configs',
        'session_dir': r'C:\previews',
        'kind': 'capture',
        'parameters': {'target_item_id': 'item-1'},
    }
    values.update(overrides)
    return Request(**values)


def _payload(**overrides):
    """构造请求消息载荷。

    Args:
        **overrides: 需要覆盖的字段。

    Returns:
        dict: JSON 可序列化的请求。
    """
    values = protocol.build_request(_request())
    values.update(overrides)
    return values


def test_protocol_version_is_fixed_at_one():
    assert protocol.PROTOCOL_VERSION == 1
    assert protocol.PROTOCOL_VERSION == PROTOCOL_VERSION


def test_result_statuses_match_service_contract():
    assert tuple(protocol.RESULT_STATUSES) == tuple(RESULT_STATUSES)


def test_frame_is_big_endian_length_prefixed_utf8():
    frame = protocol.encode_message({'text': '测试'})

    assert int.from_bytes(frame[:4], 'big') == len(frame) - 4
    assert json.loads(frame[4:].decode('utf-8')) == {'text': '测试'}


def test_read_message_roundtrip_then_eof():
    stream = io.BytesIO(protocol.encode_message({'a': 1}))

    assert protocol.read_message(stream.read) == {'a': 1}
    assert protocol.read_message(stream.read) is None


def test_read_message_rejects_invalid_json():
    stream = io.BytesIO((6).to_bytes(4, 'big') + b'{oops}')

    with pytest.raises(protocol.ProtocolError):
        protocol.read_message(stream.read)


def test_read_message_rejects_zero_length_frame():
    stream = io.BytesIO((0).to_bytes(4, 'big'))

    with pytest.raises(protocol.ProtocolError):
        protocol.read_message(stream.read)


def test_read_message_rejects_oversized_frame():
    stream = io.BytesIO(
        (protocol.MAX_MESSAGE_BYTES + 1).to_bytes(4, 'big'))

    with pytest.raises(protocol.ProtocolError):
        protocol.read_message(stream.read)


def test_read_message_rejects_truncated_body():
    stream = io.BytesIO((10).to_bytes(4, 'big') + b'abc')

    with pytest.raises(protocol.ProtocolError):
        protocol.read_message(stream.read)


def test_read_message_rejects_non_object_body():
    body = b'[1, 2]'
    stream = io.BytesIO(len(body).to_bytes(4, 'big') + body)

    with pytest.raises(protocol.ProtocolError):
        protocol.read_message(stream.read)


def test_build_request_carries_fixed_snapshot_without_credentials():
    payload = protocol.build_request(_request())

    assert set(payload) == {
        'protocol_version', 'request_id', 'document', 'revision', 'config',
        'config_dir', 'session_dir', 'kind', 'parameters',
    }
    assert payload['document'] == {
        'document_id': DOCUMENT.document_id, 'generation': DOCUMENT.generation}
    assert payload['config'] == {'push': {'channels': []}}
    assert payload['kind'] == 'capture'


def test_parse_request_accepts_valid_payload():
    payload = _payload()

    assert protocol.parse_request(payload) == payload


@pytest.mark.parametrize('version', [0, 2, '1', None])
def test_parse_request_rejects_other_versions(version):
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(_payload(protocol_version=version))


@pytest.mark.parametrize('key', [
    'request_id', 'document', 'revision', 'config', 'config_dir',
    'session_dir', 'kind', 'parameters',
])
def test_parse_request_rejects_missing_key(key):
    payload = _payload()
    del payload[key]

    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(payload)


def test_parse_request_rejects_extra_key():
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(_payload(secret='sk-live-1234'))


@pytest.mark.parametrize('document', [
    {}, {'document_id': '', 'generation': 1},
    {'document_id': 'b' * 32, 'generation': '1'},
    {'document_id': 'b' * 32},
    {'document_id': 'b' * 32, 'generation': 1, 'extra': True},
    'document',
])
def test_parse_request_rejects_bad_document(document):
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(_payload(document=document))


@pytest.mark.parametrize('kind', ['screenshot', '', None, 3])
def test_parse_request_rejects_unknown_kind(kind):
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(_payload(kind=kind))


@pytest.mark.parametrize('field', ['config', 'parameters'])
def test_parse_request_rejects_non_mapping_bodies(field):
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(_payload(**{field: []}))


@pytest.mark.parametrize('revision', [-1, '5', None])
def test_parse_request_rejects_bad_revision(revision):
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_request(_payload(revision=revision))


def test_build_result_echoes_request_identity():
    payload = protocol.build_result(_payload(), 'success')

    assert payload['protocol_version'] == PROTOCOL_VERSION
    assert payload['request_id'] == REQUEST_ID
    assert payload['document'] == _payload()['document']
    assert payload['revision'] == 5
    assert payload['status'] == 'success'
    assert payload['channels'] == []


def test_parse_result_accepts_matching_identity():
    request = _payload()
    outcome = protocol.parse_result(
        protocol.build_result(request, 'partial', problem='部分成功'),
        _request())

    assert outcome['status'] == 'partial'
    assert outcome['problem'] == '部分成功'
    assert outcome['preview_id'] is None
    assert outcome['channels'] == []


@pytest.mark.parametrize('overrides', [
    {'request_id': 'test-other'},
    {'request_id': ''},
    {'document': {'document_id': 'c' * 32, 'generation': 3}},
    {'document': {'document_id': DOCUMENT.document_id, 'generation': 4}},
    {'revision': 6},
])
def test_parse_result_requires_matching_three_way_identity(overrides):
    request = _payload()
    result = protocol.build_result(request, 'success')
    result.update(overrides)

    assert protocol.parse_result(result, _request()) is None


@pytest.mark.parametrize('version', [0, 2, '1', None])
def test_parse_result_rejects_other_versions(version):
    result = protocol.build_result(_payload(), 'success')
    result['protocol_version'] = version

    assert protocol.parse_result(result, _request()) is None


@pytest.mark.parametrize('status', ['ok', '', None, 'SUCCESS'])
def test_parse_result_rejects_unknown_status(status):
    result = protocol.build_result(_payload(), 'success')
    result['status'] = status

    assert protocol.parse_result(result, _request()) is None


@pytest.mark.parametrize('overrides', [
    {'problem': None},
    {'solution': 3},
    {'preview_id': 4},
    {'upload_url': []},
    {'channels': {}},
    {'channels': [1]},
])
def test_parse_result_rejects_bad_optional_fields(overrides):
    result = protocol.build_result(_payload(), 'success')
    result.update(overrides)

    assert protocol.parse_result(result, _request()) is None


def test_parse_result_rejects_extra_key_without_leaking_text():
    result = protocol.build_result(_payload(), 'failure')
    result['detail'] = 'sk-live-1234'

    assert protocol.parse_result(result, _request()) is None


@pytest.mark.parametrize('payload', [[], 'result', None, 3])
def test_parse_result_rejects_non_mapping(payload):
    assert protocol.parse_result(payload, _request()) is None
