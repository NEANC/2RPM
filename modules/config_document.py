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


def _field_comment(parent, key, deleted_key):
    comment = parent.ca.items.get(key)
    fields = list(parent.lc.data or {})
    if key in fields:
        position = fields.index(key)
        if position and fields[position - 1] == deleted_key:
            previous = parent.ca.items.get(deleted_key)
            if previous is not None:
                return comment, previous[2]
        return comment, None
    if comment is not None:
        return comment, None
    for source in getattr(parent, merge_attrib, ()):
        if key in source:
            return _field_comment(source, key, deleted_key)
    return None, None


def _following_comment(token):
    text = token.value.partition('\n')[2]
    if not text.strip():
        return None
    comment = copy.deepcopy(token)
    comment.value = text
    comment.start_mark.column = 0
    comment.reset()
    return comment


def _merge_comments(merged, tree, deleted_key):
    retained = {id(node) for node in _nodes(tree)}
    names = _anchor_names(tree)
    sequence = getattr(merged, 'sequence', None)
    pending = [sequence] if sequence is not None else list(reversed(merged))
    seen = set()
    comments = {}
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        anchor = node.yaml_anchor()
        if id(node) in retained or (anchor is not None and anchor.value in names):
            continue
        if node.ca.comment:
            post, pre = node.ca.comment[:2]
            for token in ([post] if post is not None else []) + (pre or []):
                comments.setdefault(id(token), token)
        if isinstance(node, dict):
            fields = list(node.lc.data or {})
            item_comment = node.ca.items.get(deleted_key)
            if fields and fields[-1] == deleted_key and item_comment is not None:
                token = item_comment[2]
                if token is not None:
                    following = _following_comment(token)
                    if following is not None:
                        comments.setdefault(id(token), following)
            nested = getattr(node, merge_attrib, ())
            sequence = getattr(nested, 'sequence', None)
            if sequence is not None:
                pending.append(sequence)
            else:
                pending.extend(reversed(nested))
        elif isinstance(node, list):
            for item_comment in node.ca.items.values():
                for slot in item_comment:
                    tokens = slot if isinstance(slot, list) else [slot]
                    for token in tokens:
                        if token is not None:
                            comments.setdefault(id(token), token)
            pending.extend(reversed(node))
    return copy.deepcopy(list(comments.values()))


def _delete_key(parent, key, tree):
    if not isinstance(parent, CommentedMap):
        del parent[key]
        return
    merged = getattr(parent, merge_attrib, ())
    comments = []
    item_comment = parent.ca.items.get(key)
    if item_comment is not None and item_comment[2] is not None:
        following = _following_comment(item_comment[2])
        if following is not None:
            comments.append(following)
    if any(key in source for source in merged):
        for field, value in list(parent.items()):
            comment, previous = _field_comment(parent, field, key)
            if comment is not None:
                parent.ca.items[field] = copy.deepcopy(comment)
            if previous is not None:
                following = _following_comment(previous)
                if following is not None and following not in comments:
                    comments.append(following)
            parent[field] = value
        delattr(parent, merge_attrib)
    del parent[key]
    parent.ca.items.pop(key, None)
    if not parent:
        parent.fa.set_flow_style()
    comments.extend(_merge_comments(merged, tree, key))
    if not comments:
        return
    if parent is tree:
        if parent.ca.comment is None:
            parent.ca.comment = [None, []]
        parent.ca.comment[1] = (parent.ca.comment[1] or []) + comments
        return
    for node in _nodes(tree):
        if not isinstance(node, (dict, list)):
            continue
        fields = node.items() if isinstance(node, dict) else enumerate(node)
        for field, value in fields:
            if value is parent:
                if not hasattr(node, 'ca'):
                    if parent.ca.comment is None:
                        parent.ca.comment = [None, []]
                    pre = parent.ca.comment[1] or []
                    pre.extend(token for token in comments if token not in pre)
                    parent.ca.comment[1] = pre
                    return
                comment = node.ca.items.setdefault(field, [None, None, None, None])
                if isinstance(node, list) and parent.ca.comment:
                    pre = parent.ca.comment[1] or []
                    for token in (comment[1] or []) + comments:
                        if token not in pre:
                            pre.append(token)
                    parent.ca.comment[1] = pre
                    comment[1] = None
                else:
                    comment[1] = (comment[1] or []) + comments
                return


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
                _delete_key(parent, key, tree)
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
            _delete_key(tree, '_runtime', tree)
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
