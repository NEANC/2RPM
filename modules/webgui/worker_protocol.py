#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""worker 专用协议：4 字节大端长度前缀加 UTF-8 JSON 消息。"""

import json

from modules.webgui.contracts import PROTOCOL_VERSION

HEADER_BYTES = 4
MAX_MESSAGE_BYTES = 64 * 1024 * 1024

INTERNAL_WORKER_ARG = '--internal-worker'
REQUEST_HANDLE_ARG = '--request-handle'
RESULT_HANDLE_ARG = '--result-handle'

KINDS = ('capture', 'upload', 'notify')
RESULT_STATUSES = ('success', 'failure', 'partial', 'cancelled')

_REQUEST_KEYS = frozenset({
    'protocol_version', 'request_id', 'document', 'revision', 'config',
    'config_dir', 'session_dir', 'kind', 'parameters',
})
_RESULT_KEYS = frozenset({
    'protocol_version', 'request_id', 'document', 'revision', 'status',
    'problem', 'solution', 'preview_id', 'upload_url', 'channels',
})
_DOCUMENT_KEYS = frozenset({'document_id', 'generation'})


class ProtocolError(ValueError):
    """表示消息帧或载荷不符合版本 1 协议；消息只含稳定原因。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def encode_message(payload):
    """把字典编码为长度前缀帧。

    Args:
        payload: JSON 可序列化的消息字典。

    Returns:
        bytes: 4 字节大端长度加 UTF-8 JSON 正文。

    Raises:
        ProtocolError: 正文为空、超限或无法序列化。
    """
    try:
        body = json.dumps(
            payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError) as error:
        raise ProtocolError('unserializable') from error
    if not body or len(body) > MAX_MESSAGE_BYTES:
        raise ProtocolError('invalid_length')
    return len(body).to_bytes(HEADER_BYTES, 'big') + body


def _read_exact(read, size):
    """从读取函数取得固定字节数；帧边界处返回 None。

    Args:
        read: 接受字节数并返回 bytes 的读取函数。
        size: 需要的字节数。

    Returns:
        bytes | None: 读取到的字节；在帧边界遇到 EOF 时为 None。

    Raises:
        ProtocolError: 帧内提前结束。
    """
    chunks = []
    remaining = size
    while remaining > 0:
        chunk = read(remaining)
        if not chunk:
            if remaining == size and size == HEADER_BYTES:
                return None
            raise ProtocolError('truncated')
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


def read_message(read):
    """读取一条完整消息。

    Args:
        read: 接受字节数并返回 bytes 的读取函数。

    Returns:
        dict | None: 消息字典；流在帧边界结束时为 None。

    Raises:
        ProtocolError: 长度非法、正文截断、JSON 非法或顶层不是对象。
    """
    header = _read_exact(read, HEADER_BYTES)
    if header is None:
        return None
    length = int.from_bytes(header, 'big')
    if length <= 0 or length > MAX_MESSAGE_BYTES:
        raise ProtocolError('invalid_length')
    body = _read_exact(read, length)
    if body is None:
        raise ProtocolError('truncated')
    try:
        payload = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as error:
        raise ProtocolError('invalid_json') from error
    if type(payload) is not dict:
        raise ProtocolError('invalid_message')
    return payload


def write_message(write, payload):
    """写出唯一消息帧。

    Args:
        write: 接受 bytes 的写入函数。
        payload: 消息字典。
    """
    write(encode_message(payload))


def build_request(request):
    """把固定请求快照转为协议载荷，不额外附加凭证或路径。

    Args:
        request: 测试服务固定的 TestRequest。

    Returns:
        dict: 仅含协议字段的请求。
    """
    document = request.document
    return {
        'protocol_version': PROTOCOL_VERSION,
        'request_id': request.request_id,
        'document': {
            'document_id': document.document_id,
            'generation': document.generation,
        },
        'revision': request.revision,
        'config': request.config,
        'config_dir': request.config_dir,
        'session_dir': request.session_dir,
        'kind': request.kind,
        'parameters': request.parameters,
    }


def _require(condition, reason):
    if not condition:
        raise ProtocolError(reason)


def _mapping(value, keys, reason):
    _require(type(value) is dict, reason)
    _require(set(value) == set(keys), reason)
    return value


def _document_payload(value):
    data = _mapping(value, _DOCUMENT_KEYS, 'invalid_document')
    document_id = data['document_id']
    generation = data['generation']
    _require(type(document_id) is str and bool(document_id), 'invalid_document')
    _require(type(generation) is int and generation >= 0, 'invalid_document')
    return {'document_id': document_id, 'generation': generation}


def parse_request(payload):
    """校验版本 1 请求载荷并返回规范化副本。

    Args:
        payload: read_message 返回的字典。

    Returns:
        dict: 只含协议字段的请求。

    Raises:
        ProtocolError: 版本、键集合、身份、类型或取值不合法。
    """
    data = _mapping(payload, _REQUEST_KEYS, 'invalid_request')
    _require(data['protocol_version'] == PROTOCOL_VERSION, 'invalid_version')
    request_id = data['request_id']
    _require(type(request_id) is str and bool(request_id), 'invalid_request_id')
    revision = data['revision']
    _require(type(revision) is int and revision >= 0, 'invalid_revision')
    _require(type(data['config']) is dict, 'invalid_config')
    _require(type(data['config_dir']) is str and bool(data['config_dir']),
             'invalid_config_dir')
    _require(type(data['session_dir']) is str and bool(data['session_dir']),
             'invalid_session_dir')
    _require(data['kind'] in KINDS, 'invalid_kind')
    parameters = data['parameters']
    _require(type(parameters) is dict, 'invalid_parameters')
    _require(all(type(key) is str for key in parameters), 'invalid_parameters')
    return {
        'protocol_version': PROTOCOL_VERSION,
        'request_id': request_id,
        'document': _document_payload(data['document']),
        'revision': revision,
        'config': data['config'],
        'config_dir': data['config_dir'],
        'session_dir': data['session_dir'],
        'kind': data['kind'],
        'parameters': dict(parameters),
    }


def build_result(request, status, *, problem='', solution='',
                 preview_id=None, upload_url=None, channels=None):
    """按请求身份构造唯一结果载荷。

    Args:
        request: parse_request 返回的请求。
        status: success/failure/partial/cancelled。
        problem: 已脱敏的问题描述。
        solution: 已脱敏的处理建议。
        preview_id: 已登记预览标识。
        upload_url: 上传结果地址。
        channels: 通道结果列表。

    Returns:
        dict: 与请求三元身份一致的结果载荷。

    Raises:
        ProtocolError: 状态或字段类型不合法。
    """
    _require(status in RESULT_STATUSES, 'invalid_status')
    payload = {
        'protocol_version': PROTOCOL_VERSION,
        'request_id': request['request_id'],
        'document': dict(request['document']),
        'revision': request['revision'],
        'status': status,
        'problem': problem,
        'solution': solution,
        'preview_id': preview_id,
        'upload_url': upload_url,
        'channels': list(channels) if channels is not None else [],
    }
    return _normalize_result(payload)


def _normalize_result(payload):
    """校验结果字段并返回规范化副本。

    Args:
        payload: 结果载荷。

    Returns:
        dict: 含三元身份与终态字段的规范化结果。

    Raises:
        ProtocolError: 键集合或字段类型不合法。
    """
    data = _mapping(payload, _RESULT_KEYS, 'invalid_result')
    _require(type(data['request_id']) is str, 'invalid_request_id')
    _require(type(data['revision']) is int, 'invalid_revision')
    _require(data['status'] in RESULT_STATUSES, 'invalid_status')
    _require(type(data['problem']) is str, 'invalid_problem')
    _require(type(data['solution']) is str, 'invalid_solution')
    for name in ('preview_id', 'upload_url'):
        value = data[name]
        _require(value is None or type(value) is str, 'invalid_' + name)
    channels = data['channels']
    _require(type(channels) is list, 'invalid_channels')
    _require(all(type(item) is dict for item in channels), 'invalid_channels')
    return {
        'protocol_version': PROTOCOL_VERSION,
        'request_id': data['request_id'],
        'document': _document_payload(data['document']),
        'revision': data['revision'],
        'status': data['status'],
        'problem': data['problem'],
        'solution': data['solution'],
        'preview_id': data['preview_id'],
        'upload_url': data['upload_url'],
        'channels': [dict(item) for item in channels],
    }


def parse_result(payload, request):
    """校验结果载荷的版本与三元身份。

    Args:
        payload: 结果载荷。
        request: 已固定身份的 TestRequest。

    Returns:
        dict | None: 合法结果的终态字段；任何不匹配都返回 None。
    """
    try:
        data = _mapping(payload, _RESULT_KEYS, 'invalid_result')
        _require(data['protocol_version'] == PROTOCOL_VERSION,
                 'invalid_version')
        _require(type(data['request_id']) is str, 'invalid_request_id')
        _require(data['request_id'] == request.request_id,
                 'stale_request')
        document = _document_payload(data['document'])
        expected = request.document
        _require(document['document_id'] == expected.document_id,
                 'stale_request')
        _require(document['generation'] == expected.generation,
                 'stale_request')
        _require(data['revision'] == request.revision, 'stale_request')
        _require(type(data['revision']) is int, 'invalid_revision')
        return _normalize_result(data)
    except ProtocolError:
        return None
