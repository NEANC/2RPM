#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""前端 TypeScript 契约、桥接 JSON 夹具与 Python 契约的一致性检查。"""

import dataclasses
import json
import re
from pathlib import Path

from modules.webgui.contracts import ACTION_NAMES
from modules.webgui.contracts import ActionCommand
from modules.webgui.contracts import ConfirmCommand
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import EditCommand
from modules.webgui.contracts import FieldRef
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import Reply
from modules.webgui.contracts import StateView
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.contracts import reply_to_dict
from modules.webgui.contracts import state_to_dict

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / 'tests' / 'webgui' / 'fixtures' / 'bridge_contract.json'
CONTRACTS_TS = ROOT / 'frontend' / 'src' / 'bridge' / 'contracts.ts'

_INTERFACE_START = re.compile(r'export interface\s+(\w+)\s*\{')
_PROPERTY = re.compile(r'([A-Za-z_][\w]*)\??:\s*(.+)$')
_ALIAS_START = re.compile(r'export type\s+(\w+)\s*=\s*(.*)$')
_PAYLOAD = re.compile(
    r"^(\w+)\s*&\s*\{\s*type:\s*'([a-z_]+)'\s*\}$", re.S)

_TYPE_ALIASES = {
    'string': 'string',
    'number': 'integer',
    'boolean': 'boolean',
    'array': 'array',
    'object': 'object',
    'null': 'null',
}


def _canonical(text):
    """把夹具与 TS 类型文本统一成可比较的规范字符串。

    Args:
        text: 形如 ``string|boolean`` 或 ``Record<string, RawValue>`` 的类型文本。

    Returns:
        str: 按字母排序的规范联合类型。
    """
    tokens = []
    for raw in text.split('|'):
        token = raw.strip()
        if not token:
            continue
        if token.endswith('[]'):
            tokens.append('array')
            continue
        if token.startswith('Record<'):
            tokens.append('object')
            continue
        tokens.append(_TYPE_ALIASES.get(token, token))
    return '|'.join(sorted(tokens))


def _fixture():
    """读取桥接契约夹具。

    Returns:
        dict: 夹具 JSON 内容。
    """
    with FIXTURE_PATH.open(encoding='utf-8') as handle:
        return json.load(handle)


def _source():
    """读取前端契约 TypeScript 源文件。

    Returns:
        str: 源文件文本。
    """
    return CONTRACTS_TS.read_text(encoding='utf-8')


def _interfaces(source):
    """解析源文件中的具名接口属性。

    Args:
        source: TypeScript 源文件文本。

    Returns:
        dict: 接口名到 ``{属性名: 类型文本}`` 的映射。
    """
    interfaces = {}
    current = None
    for raw_line in source.splitlines():
        line = raw_line.strip()
        started = _INTERFACE_START.match(line)
        if started is not None:
            current = started.group(1)
            interfaces[current] = {}
            continue
        if current is None:
            continue
        if line == '}':
            current = None
            continue
        property_matched = _PROPERTY.match(line)
        if property_matched is not None:
            interfaces[current][property_matched.group(1)] = (
                property_matched.group(2).strip().rstrip(';'))
    return interfaces


def _aliases(source):
    """解析源文件中的类型别名文本。

    Args:
        source: TypeScript 源文件文本。

    Returns:
        dict: 别名到右侧类型文本的映射。
    """
    aliases = {}
    lines = source.splitlines()
    index = 0
    while index < len(lines):
        started = _ALIAS_START.match(lines[index].strip())
        if started is None:
            index += 1
            continue
        parts = [started.group(2).strip()]
        index += 1
        while (index < len(lines) and lines[index].strip()
               and not lines[index].strip().startswith('export ')):
            parts.append(lines[index].strip())
            index += 1
        aliases[started.group(1)] = ' '.join(parts).strip()
    return aliases


def _assert_shape(actual, expected, label):
    """断言 TS 接口与夹具对象的键名和类型逐项一致。

    Args:
        actual: TS 接口属性映射。
        expected: 夹具对象属性映射。
        label: 出错时用于定位的对象名。
    """
    assert set(actual) == set(expected), label
    for key, expected_type in expected.items():
        assert _canonical(actual[key]) == _canonical(expected_type), (
            label, key, actual[key], expected_type)


def test_protocol_version_matches():
    fixture = _fixture()
    matched = re.search(
        r'export const PROTOCOL_VERSION = (\d+)', _source())

    assert PROTOCOL_VERSION == fixture['protocol_version']
    assert matched is not None
    assert int(matched.group(1)) == PROTOCOL_VERSION


def test_action_names_match_python_and_fixture():
    fixture = _fixture()
    source = _source()
    declared = set(re.findall(r"'([a-z_]+)'", _aliases(source)['ActionName']))
    listed = re.search(
        r'export const ACTION_NAMES[^=]*=\s*\[(.*?)\]', source, re.S)

    assert declared == set(fixture['actions']) == set(ACTION_NAMES)
    assert listed is not None
    assert re.findall(r"'([a-z_]+)'", listed.group(1)) == sorted(
        fixture['actions'])


def test_objects_match_fixture():
    fixture = _fixture()
    interfaces = _interfaces(_source())

    for name, expected in fixture['objects'].items():
        _assert_shape(interfaces[name], expected, name)


def test_commands_match_fixture_and_payload_aliases():
    fixture = _fixture()
    source = _source()
    interfaces = _interfaces(source)
    aliases = _aliases(source)

    for name, expected in fixture['commands'].items():
        base = f'{name.capitalize()}Command'
        payload = f'{name.capitalize()}Payload'
        matched = _PAYLOAD.match(aliases[payload])

        assert matched is not None
        assert matched.group(1) == base
        assert matched.group(2) == expected['type']
        _assert_shape(
            interfaces[base],
            {key: value for key, value in expected.items() if key != 'type'},
            base)


def test_reply_and_poll_match_fixture():
    fixture = _fixture()
    interfaces = _interfaces(_source())

    assert fixture['reply'] == fixture['objects']['Reply']
    _assert_shape(interfaces['Reply'], fixture['objects']['Reply'], 'Reply')
    _assert_shape(interfaces['PollResult'], fixture['poll'], 'PollResult')


def test_state_value_types_match_fixture():
    fixture = _fixture()
    source = _source()
    interfaces = _interfaces(source)
    aliases = _aliases(source)

    for dotted, expected in fixture['value_types'].items():
        interface, field = dotted.split('.')
        ts_type = interfaces[interface][field]
        assert 'RawValue' in ts_type, dotted
        assert _canonical(aliases['RawValue']) == _canonical(expected), dotted


def test_python_dataclasses_match_fixture_objects():
    fixture = _fixture()
    objects = fixture['objects']

    for name, cls in (
            ('DocumentKey', DocumentKey),
            ('FieldRef', FieldRef),
            ('EditCommand', EditCommand),
            ('ActionCommand', ActionCommand),
            ('ConfirmCommand', ConfirmCommand)):
        names = tuple(field.name for field in dataclasses.fields(cls))
        assert names == tuple(objects[name]), name


def test_state_view_path_reflects_current_document(h):
    assert h.session.state_view().path == str(h.path)


def test_python_state_and_reply_keys_match_fixture():
    fixture = _fixture()
    state = StateView(
        DocumentKey('doc', 1), 0, 0, 0, {}, {}, {}, (), False, 'saved',
        None, (), None, None, None, {}, None)

    assert tuple(state_to_dict(state)) == tuple(fixture['objects']['StateView'])
    assert tuple(reply_to_dict(Reply('r', 'ok', 'completed', state))) == tuple(
        fixture['reply'])


def test_update_actions_and_state_field(h):
    assert {'check_updates', 'prepare_update', 'confirm_update',
            'cancel_update'} <= ACTION_NAMES

    state = state_to_dict(h.state)

    assert set(state['update']) == {
        'generation', 'plan_id', 'phase', 'components', 'confirmation',
        'cancellable', 'error', 'progress', 'recovery', 'install_enabled'}
    assert state['update']['install_enabled'] is False
    assert state['update']['phase'] == 'idle'
    assert state['update']['generation'] == 0


def test_test_result_exposes_request_identity(h):
    h.start_test('capture')

    state = h.reap('success')
    result = state.test['result']

    assert result['document'] == document_key_to_dict(state.document)
    assert result['revision'] == state.revision
