import copy
import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.comments import merge_attrib

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_rules import Change
from modules.yaml_scalar_compat import normalize_config_scalars


class ConfigReadError(ValueError):
    pass


class ConfigSaveError(OSError):
    pass


class ConfigConflictError(ConfigSaveError):
    pass


@dataclass(frozen=True)
class ConfigDocument:
    tree: dict
    path: Path | None
    fingerprint: str | None


def normalize_config_path(path: Path, *, program_dir: Path) -> Path:
    path = Path(path)
    if not str(path).endswith(('.yaml', '.yml')):
        path = Path(str(path) + '.yaml')
    if not path.is_absolute():
        path = program_dir / path
    return Path(os.path.abspath(path))


def _check_path(path):
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if (getattr(info, 'st_file_attributes', 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or stat.S_ISLNK(info.st_mode)):
            raise OSError('配置路径不允许重解析点')


def read_document(path: Path) -> ConfigDocument:
    try:
        path = Path(os.path.abspath(path))
        _check_path(path)
        content = path.read_bytes()
        yaml = YAML()
        yaml.preserve_quotes = True
        tree = yaml.load(normalize_config_scalars(content.decode('utf-8-sig')))
        if not isinstance(tree, dict):
            raise ValueError('配置根节点必须是映射')
        return ConfigDocument(tree, path, hashlib.sha256(content).hexdigest())
    except Exception:
        raise ConfigReadError('无法读取配置文档') from None


def new_document() -> ConfigDocument:
    return ConfigDocument(get_default_config(for_file_creation=True), None, None)


def _nodes(tree):
    pending = [tree]
    seen = set()
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        if isinstance(node, dict):
            pending.extend(node.values())
            merged = getattr(node, merge_attrib, ())
            pending.extend(merged)
            sequence = getattr(merged, 'sequence', None)
            if sequence is not None:
                pending.append(sequence)
        elif isinstance(node, list):
            pending.extend(node)


def _anchor_names(tree):
    names = set()
    for node in _nodes(tree):
        getter = getattr(node, 'yaml_anchor', None)
        anchor = getter() if getter is not None else None
        if anchor is not None and anchor.value:
            names.add(anchor.value)
    return names


def _copy_branch(value, used_names, memo=None):
    branch = copy.deepcopy(value, memo)
    for node in _nodes(branch):
        getter = getattr(node, 'yaml_anchor', None)
        anchor = getter() if getter is not None else None
        if anchor is None or not anchor.value:
            continue
        original = anchor.value
        number = 1
        name = f'{original}_{number}'
        while name in used_names:
            number += 1
            name = f'{original}_{number}'
        used_names.add(name)
        node.yaml_set_anchor(name, always_dump=anchor.always_dump)
    return branch


def _shared(tree, value):
    count = int(tree is value)
    for node in _nodes(tree):
        children = node.values() if isinstance(node, dict) else node
        if isinstance(node, (dict, list)):
            count += sum(child is value for child in children)
    return count > 1


def _patch_value(previous, replacement, used_names, memo=None):
    if memo is None:
        memo = {}
    if id(replacement) in memo:
        return memo[id(replacement)]
    if isinstance(previous, dict) and isinstance(replacement, dict):
        result = _copy_branch(previous, used_names)
        memo[id(replacement)] = result
        for key, value in replacement.items():
            result[key] = _patch_value(result.get(key), value, used_names, memo)
        return result
    return _copy_branch(replacement, used_names, memo)


def _delete_key(parent, key):
    merged = getattr(parent, merge_attrib, ())
    if any(key in source for source in merged):
        for field, value in list(parent.items()):
            parent[field] = value
            if field in parent.ca.items:
                continue
            for source in merged:
                if field not in source:
                    continue
                if field in source.ca.items:
                    parent.ca.items[field] = copy.deepcopy(source.ca.items[field])
                break
        delattr(parent, merge_attrib)
    del parent[key]


def patch_document(document, changes: tuple[Change, ...]) -> ConfigDocument:
    try:
        tree = copy.deepcopy(document.tree)
        names = _anchor_names(tree)
        for change in changes:
            if not change.path or change.operation not in ('set', 'delete'):
                raise ValueError('配置补丁无效')
            parent = tree
            for key in change.path[:-1]:
                if isinstance(parent, dict) and key not in parent:
                    parent[key] = CommentedMap()
                child = parent[key]
                if _shared(tree, child):
                    child = _copy_branch(child, names)
                    parent[key] = child
                parent = child
            key = change.path[-1]
            if change.operation == 'delete':
                _delete_key(parent, key)
            else:
                previous = parent.get(key) if isinstance(parent, dict) else parent[key]
                parent[key] = _patch_value(previous, change.after, names)
        return ConfigDocument(tree, document.path, document.fingerprint)
    except Exception:
        raise ConfigSaveError('无法更新配置文档') from None


def _check_fingerprint(path, expected):
    _check_path(path)
    try:
        current = hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        current = None
    if current != expected:
        raise ConfigConflictError('配置文件已变化，请重新载入或另存为')


def save_document(document, destination: Path, *,
                  expected_fingerprint: str | None) -> ConfigDocument:
    descriptor = None
    temporary = None
    try:
        destination = Path(os.path.abspath(destination))
        _check_fingerprint(destination, expected_fingerprint)
        tree = copy.deepcopy(document.tree)
        if '_runtime' in tree:
            _delete_key(tree, '_runtime')
        descriptor, temporary = tempfile.mkstemp(
            dir=destination.parent, prefix=f'.{destination.name}.', suffix='.tmp')
        stream = os.fdopen(descriptor, 'w', encoding='utf-8')
        descriptor = None
        raw_stream = stream.buffer.raw
        try:
            _make_write_yaml().dump(tree, stream)
            stream.flush()
            os.fsync(stream.fileno())
        finally:
            try:
                stream.close()
            finally:
                if not raw_stream.closed:
                    raw_stream.close()
        fingerprint = hashlib.sha256(Path(temporary).read_bytes()).hexdigest()
        _check_fingerprint(destination, expected_fingerprint)
        if expected_fingerprint is None:
            try:
                os.rename(temporary, destination)
            except FileExistsError:
                raise ConfigConflictError('配置文件已变化，请重新载入或另存为') from None
        else:
            os.replace(temporary, destination)
        temporary = None
        return ConfigDocument(tree, destination, fingerprint)
    except ConfigConflictError:
        raise
    except Exception:
        raise ConfigSaveError('无法保存配置文档') from None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
