#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""pywebview 桥接层的数据契约、命令解析与 JSON 转换。"""

import copy
from dataclasses import dataclass
from typing import Literal
from typing import get_args


ActionName = Literal[
    'save',
    'save_as',
    'new',
    'open',
    'close',
    'validate',
    'preview',
    'set_preferences',
    'list_add',
    'list_delete',
    'list_move',
    'monitor_target_kind',
    'select_path',
    'list_windows',
    'prepare_test',
    'select_test',
    'confirm',
    'cancel_transaction',
    'cancel_test',
    'show_result',
    'hide_result',
    'retry_test',
    'retry_recovery',
    'launch_cli',
    'open_log_dir',
    'open_external',
    'check_updates',
    'prepare_update',
    'confirm_update',
    'cancel_update',
]

ACTION_NAMES = frozenset(get_args(ActionName))

PROTOCOL_VERSION = 1

STATUS_OK = 'ok'
STATUS_ERROR = 'error'


class CommandError(ValueError):
    """表示桥接命令不合法；code 为稳定错误码。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class DocumentKey:
    """会话分配的文档身份：随机 ID 与单调代次。"""

    document_id: str
    generation: int


@dataclass(frozen=True)
class FieldRef:
    """白名单字段引用；列表项必须携带会话内稳定 item_id。"""

    path: tuple[str, ...]
    item_id: str | None = None


@dataclass(frozen=True)
class StateView:
    """会话状态的只读快照；深层容器均为独立副本。"""

    document: DocumentKey
    revision: int
    acknowledged_seq: int
    state_version: int
    raw: dict[str, str | bool | None]
    rows: dict[str, tuple[str, ...]]
    items: dict[str, dict[str, dict[str, str | bool | None]]]
    sensitive: tuple[str, ...]
    dirty: bool
    save_status: str
    conflict: dict[str, object] | None
    diagnostics: tuple[dict[str, object], ...]
    transaction: dict[str, object] | None
    test: dict[str, object] | None
    path: str | None
    page_data: dict[str, object]
    launch: dict[str, object] | None
    update: dict[str, object] | None = None


@dataclass(frozen=True)
class EditCommand:
    """单字段编辑命令，序号必须连续。"""

    request_id: str
    document: DocumentKey
    edit_seq: int
    field: FieldRef
    raw: str | bool


@dataclass(frozen=True)
class ActionCommand:
    """动作命令，须与后端已确认的编辑序号一致。"""

    request_id: str
    document: DocumentKey
    acknowledged_seq: int
    name: ActionName
    payload: dict[str, object]


@dataclass(frozen=True)
class ConfirmCommand:
    """事务确认命令。"""

    request_id: str
    transaction_id: str
    document: DocumentKey
    revision: int
    choice: str


@dataclass(frozen=True)
class Reply:
    """命令回复：状态、稳定错误码与当时的状态快照。"""

    request_id: str
    status: str
    code: str
    state: StateView


def document_key_to_dict(key):
    """把文档身份转为桥接 JSON 结构。

    Args:
        key: 文档身份。

    Returns:
        dict: 含 document_id 与 generation 的字典。
    """
    return {'document_id': key.document_id, 'generation': key.generation}


def state_to_dict(state):
    """把状态快照转为桥接 JSON 结构。

    Args:
        state: 状态快照。

    Returns:
        dict: 仅含契约字段的 JSON 可序列化结构。
    """
    return {
        'document': document_key_to_dict(state.document),
        'revision': state.revision,
        'acknowledged_seq': state.acknowledged_seq,
        'state_version': state.state_version,
        'raw': dict(state.raw),
        'rows': {key: list(ids) for key, ids in state.rows.items()},
        'items': {
            key: {item_id: dict(values) for item_id, values in items.items()}
            for key, items in state.items.items()
        },
        'sensitive': list(state.sensitive),
        'dirty': state.dirty,
        'save_status': state.save_status,
        'conflict': copy.deepcopy(state.conflict),
        'diagnostics': copy.deepcopy(list(state.diagnostics)),
        'transaction': copy.deepcopy(state.transaction),
        'test': copy.deepcopy(state.test),
        'path': state.path,
        'page_data': copy.deepcopy(state.page_data),
        'launch': copy.deepcopy(state.launch),
        'update': copy.deepcopy(state.update),
    }


def reply_to_dict(reply):
    """把回复转为桥接 JSON 结构。

    Args:
        reply: 命令回复。

    Returns:
        dict: request_id、status、code 与 state 的字典。
    """
    return {
        'request_id': reply.request_id,
        'status': reply.status,
        'code': reply.code,
        'state': state_to_dict(reply.state),
    }


def _mapping(value):
    if not isinstance(value, dict):
        raise CommandError('invalid_command')
    return value


def _check_keys(mapping, allowed):
    if set(mapping) - set(allowed):
        raise CommandError('invalid_command')


def _string(mapping, name):
    value = mapping.get(name)
    if type(value) is not str or not value:
        raise CommandError('invalid_command')
    return value


def _integer(mapping, name):
    value = mapping.get(name)
    if type(value) is not int:
        raise CommandError('invalid_command')
    return value


def _parse_document(value):
    data = _mapping(value)
    _check_keys(data, ('document_id', 'generation'))
    return DocumentKey(_string(data, 'document_id'), _integer(data, 'generation'))


def _parse_field(value):
    data = _mapping(value)
    _check_keys(data, ('path', 'item_id'))
    path = data.get('path')
    if (not isinstance(path, (list, tuple)) or not path
            or any(type(segment) is not str or not segment for segment in path)):
        raise CommandError('invalid_command')
    item_id = data.get('item_id')
    if item_id is not None and (type(item_id) is not str or not item_id):
        raise CommandError('invalid_command')
    return FieldRef(tuple(path), item_id)


def _parse_edit(payload):
    _check_keys(
        payload, ('type', 'request_id', 'document', 'edit_seq', 'field', 'raw'))
    raw = payload.get('raw')
    if type(raw) is not str and type(raw) is not bool:
        raise CommandError('invalid_command')
    return EditCommand(
        _string(payload, 'request_id'),
        _parse_document(payload.get('document')),
        _integer(payload, 'edit_seq'),
        _parse_field(payload.get('field')),
        raw,
    )


def _parse_action(payload):
    _check_keys(
        payload,
        ('type', 'request_id', 'document', 'acknowledged_seq', 'name',
         'payload'))
    name = _string(payload, 'name')
    if name not in ACTION_NAMES:
        raise CommandError('unknown_action')
    body = _mapping(payload.get('payload'))
    if any(type(key) is not str for key in body):
        raise CommandError('invalid_command')
    return ActionCommand(
        _string(payload, 'request_id'),
        _parse_document(payload.get('document')),
        _integer(payload, 'acknowledged_seq'),
        name,
        dict(body),
    )


def _parse_confirm(payload):
    _check_keys(
        payload,
        ('type', 'request_id', 'transaction_id', 'document', 'revision',
         'choice'))
    return ConfirmCommand(
        _string(payload, 'request_id'),
        _string(payload, 'transaction_id'),
        _parse_document(payload.get('document')),
        _integer(payload, 'revision'),
        _string(payload, 'choice'),
    )


def parse_command(payload):
    """解析桥接命令字典，拒绝未知类型与多余字段。

    Args:
        payload: 桥接传入的命令字典。

    Returns:
        EditCommand | ActionCommand | ConfirmCommand: 解析后的命令。

    Raises:
        CommandError: 命令不合法或类型未知。
    """
    data = _mapping(payload)
    command_type = data.get('type')
    if command_type == 'edit':
        return _parse_edit(data)
    if command_type == 'action':
        return _parse_action(data)
    if command_type == 'confirm':
        return _parse_confirm(data)
    raise CommandError('unknown_command')
