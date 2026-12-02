import copy
import hashlib
import os
import stat
import tempfile
import time
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.comments import merge_attrib

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_rules import Change
from modules.yaml_scalar_compat import normalize_config_scalars


# 原子替换对瞬时占用的重试参数：Windows 上目标文件被并发读取时，
# os.replace 会短暂抛 PermissionError(WinError 5)，重试后通常可成功
_REPLACE_RETRIES = 3
_REPLACE_RETRY_DELAY_S = 0.02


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
    # 不可变基线：读取/保存成功时的源文本，编辑与输出副作用不得原地改写
    _source: str | None = field(default=None, repr=False, compare=False)
    # 基线解析缓存：仅由 _baseline_tree 惰性填充，只读，不参与相等性
    _baseline_cache: list = field(default_factory=list, repr=False, compare=False)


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


def _parse_text(text: str) -> dict:
    """从源文本解析出配置树。

    Args:
        text: 配置源文本。

    Returns:
        解析得到的根映射。
    """
    yaml = YAML()
    yaml.preserve_quotes = True
    tree = yaml.load(normalize_config_scalars(text))
    if not isinstance(tree, dict):
        raise ValueError('配置根节点必须是映射')
    return tree


def _normalize_newlines(text: str) -> str:
    """把源文本的行尾统一为 LF，便于基线与再输出保持一致。

    Args:
        text: 源文本。

    Returns:
        str: 行尾为 LF 的文本。
    """
    return text.replace('\r\n', '\n')


def _baseline_tree(document):
    """按需解析并缓存只读基线树。

    缓存放在文档私有槽内，仅供查询原始布局；新文档（读取、保存、新建、手工
    构造）从空缓存开始，因此基线变化时自然失效。

    Args:
        document: 配置文档。

    Returns:
        dict | None: 只读基线树；没有源文本时为 None。
    """
    if document._source is None:
        return None
    if not document._baseline_cache:
        document._baseline_cache.append(_parse_text(document._source))
    return document._baseline_cache[0]


def read_document(path: Path) -> ConfigDocument:
    try:
        path = Path(os.path.abspath(path))
        _check_path(path)
        content = path.read_bytes()
        text = _normalize_newlines(content.decode('utf-8-sig'))
        tree = _parse_text(text)
        return ConfigDocument(
            tree, path, hashlib.sha256(content).hexdigest(), _source=text)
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


def _reset_comment_output(tree):
    for node in _nodes(tree):
        comment = getattr(node, 'ca', None)
        if comment is None:
            continue
        pending = [comment.comment, comment.end, *comment.items.values()]
        while pending:
            token = pending.pop()
            if isinstance(token, list):
                pending.extend(token)
            elif hasattr(token, 'reset'):
                token.reset()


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


def _tree_index(tree):
    """一次扫描得到节点列表、现存节点集合与锚点名称。

    Args:
        tree: 配置树。

    Returns:
        tuple: (节点列表, 现存节点 id 集合, 锚点名称集合)。
    """
    nodes = list(_nodes(tree))
    retained = {id(node) for node in nodes}
    names = set()
    for node in nodes:
        getter = getattr(node, 'yaml_anchor', None)
        anchor = getter() if getter is not None else None
        if anchor is not None and anchor.value:
            names.add(anchor.value)
    return nodes, retained, names


def _shared(nodes, value):
    count = int(nodes[0] is value)
    for node in nodes:
        if isinstance(node, (dict, list)):
            children = node.values() if isinstance(node, dict) else node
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


def _field_comment(parent, key, deleted_key, original=None):
    comment = parent.ca.items.get(key)
    fields = list(parent.lc.data or {})
    if key in fields:
        position = fields.index(key)
        if position and fields[position - 1] == deleted_key:
            return (comment, _tail_comments(parent, deleted_key, original),
                    parent.lc.data[key])
        return comment, [], parent.lc.data[key]
    if comment is not None:
        return comment, [], None
    for source in getattr(parent, merge_attrib, ()):
        if key in source:
            return _field_comment(source, key, deleted_key, original)
    return None, [], None


def _following_comment(token, *, column=None, line=None):
    text = token.value.partition('\n')[2]
    if column is not None and line is not None:
        lines = token.value.splitlines(keepends=True)
        text = ''
        for index, part in enumerate(lines):
            indentation = (token.start_mark.column if index == 0
                           else len(part) - len(part.lstrip(' ')))
            if (part.lstrip().startswith('#') and indentation <= column
                    and token.start_mark.line + index > line):
                text = ''.join(lines[index:])
                break
    if not text.strip():
        return None
    comment = copy.deepcopy(token)
    comment.value = text
    comment.start_mark.column = 0
    comment.reset()
    return comment


def _block_layout(value):
    """判断值在源布局中是否按块式结构占多行。

    Args:
        value: 原始值或当前值。

    Returns:
        bool: 块标量或非 flow 容器返回 True。
    """
    if getattr(value, 'style', None) in ('|', '>'):
        return True
    if isinstance(value, (dict, list)):
        return not hasattr(value, 'fa') or not value.fa.flow_style()
    return False


def _lookup(node, key):
    """按路径段取值，缺失时返回 None。

    Args:
        node: 当前节点。
        key: 路径段（映射键或序列下标）。

    Returns:
        object | None: 找到的值，缺失时为 None。
    """
    if isinstance(node, dict):
        return node.get(key)
    if isinstance(node, list) and isinstance(key, int) and -len(node) <= key < len(node):
        return node[key]
    return None


def _tail_comments(parent, key, original=None):
    if key not in parent:
        return []
    position = (parent.lc.data or {}).get(key)
    column, line = (position[1], position[0]) if position else (None, None)
    item_comment = parent.ca.items.get(key)
    field_token = item_comment[2] if item_comment is not None else None
    tokens = [field_token]
    value = parent[key]
    # 说明归属由源布局决定：形状沿基线节点下钻，token 优先取草稿树对应节点
    shape = value if original is None else original
    block_value = _block_layout(shape)
    while isinstance(shape, (dict, list)) and shape:
        token_node = value if isinstance(value, (dict, list)) else shape
        if hasattr(token_node, 'ca'):
            tokens.extend(token_node.ca.end)
        if isinstance(shape, CommentedMap):
            positions = [(tuple(field_position[:2]), shape, field)
                         for field, field_position in (shape.lc.data or {}).items()
                         if field in shape]
            positions.extend(((source.lc.line, source.lc.col), source, None)
                             for source in getattr(shape, merge_attrib, ())
                             if (source.lc.line, source.lc.col)
                             > (shape.lc.line, shape.lc.col))
            if positions:
                _, owner, field = max(positions, key=lambda item: item[0])
                if owner is not shape:
                    shape = owner
                    value = None
                    continue
            elif getattr(shape, merge_attrib, ()):
                break
            else:
                field = next(reversed(shape))
        else:
            field = next(reversed(shape)) if isinstance(shape, dict) else len(shape) - 1
        token_node = value if isinstance(value, (dict, list)) else shape
        if hasattr(token_node, 'ca'):
            item_comment = token_node.ca.items.get(field)
            if item_comment is not None:
                tokens.append(item_comment[2 if isinstance(token_node, dict) else 0])
        shape = _lookup(shape, field)
        value = _lookup(value, field)
    comments = []
    for token in tokens:
        if token is not None:
            following = (_following_comment(token)
                         if token is field_token and not block_value
                         else _following_comment(token, column=column, line=line))
            if following is not None and following not in comments:
                comments.append(following)
    return comments


def _merge_comments(merged, retained, names, deleted_key):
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
            if fields and fields[-1] == deleted_key:
                for following in _tail_comments(node, deleted_key):
                    comments.setdefault(id(following), following)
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
            format_info = getattr(node, 'fa', None)
            if format_info is not None and format_info.flow_style():
                for token in node.ca.end:
                    if token is not None:
                        comments.setdefault(id(token), token)
            pending.extend(reversed(node))
    return copy.deepcopy(list(comments.values()))


def _mapping_flow(node):
    """判断映射或序列是否使用 flow 风格。

    Args:
        node: 待判断的容器。

    Returns:
        bool: flow 风格时返回 True。
    """
    format_info = getattr(node, 'fa', None)
    return format_info is not None and format_info.flow_style()


def _merge_sequence_comments(merged, retained):
    """收集来源序列容器上会被输出跳过的尾说明。

    flow 序列容器的尾说明不会被输出写出；块式序列若仍留在树中由输出正常
    写出，只有在合并展开后已离开树时，才需要搬移其尾说明以免丢失。

    Args:
        merged: 映射上的 MergeValue。
        retained: 当前草稿树中仍存在节点的 id 集合。

    Returns:
        list: 需要重新安置的说明 token 副本。
    """
    sequence = getattr(merged, 'sequence', None)
    if sequence is None:
        return []
    comment = getattr(sequence, 'ca', None)
    if comment is None:
        return []
    if not _mapping_flow(sequence) and id(sequence) in retained:
        return []
    tokens = [token for token in comment.end
              if token is not None and hasattr(token, 'value')]
    if not tokens:
        return []
    comment.end.clear()
    return copy.deepcopy(tokens)


def _delete_key(parent, key, tree, original=None):
    if not isinstance(parent, CommentedMap):
        del parent[key]
        return
    merged = getattr(parent, merge_attrib, ())
    comments = (_tail_comments(parent, key, original)
                if key in (parent.lc.data or {}) else [])
    if any(key in source for source in merged):
        positions = {}
        for field, value in list(parent.items()):
            comment, previous, position = _field_comment(parent, field, key, original)
            if comment is not None:
                parent.ca.items[field] = copy.deepcopy(comment)
            if position is not None:
                positions[field] = copy.deepcopy(position)
            for following in previous:
                if following not in comments:
                    comments.append(following)
            parent[field] = value
        for field, position in positions.items():
            parent.lc.add_kv_line_col(field, position)
        delattr(parent, merge_attrib)
    del parent[key]
    parent.ca.items.pop(key, None)
    if parent.lc.data:
        parent.lc.data.pop(key, None)
    if not parent:
        parent.fa.set_flow_style()
    # 存活字段说明从同组位置重新安置；合并来源分组说明仍沿既有外层路径
    nodes, retained, names = _tree_index(tree)
    inner_comments = comments + _merge_sequence_comments(merged, retained)
    outer_comments = _merge_comments(merged, retained, names, key)
    if parent is tree:
        if inner_comments or outer_comments:
            if parent.ca.comment is None:
                parent.ca.comment = [None, []]
            parent.ca.comment[1] = ((parent.ca.comment[1] or [])
                                    + inner_comments + outer_comments)
        return
    if inner_comments and not _mapping_flow(parent):
        if parent.ca.comment is None:
            parent.ca.comment = [None, []]
        parent.ca.comment[1] = (parent.ca.comment[1] or []) + inner_comments
    else:
        outer_comments = inner_comments + outer_comments
    if not outer_comments:
        return
    for node in nodes:
        if not isinstance(node, (dict, list)):
            continue
        fields = node.items() if isinstance(node, dict) else enumerate(node)
        for field, value in fields:
            if value is parent:
                if not hasattr(node, 'ca'):
                    if parent.ca.comment is None:
                        parent.ca.comment = [None, []]
                    pre = parent.ca.comment[1] or []
                    pre.extend(token for token in outer_comments if token not in pre)
                    parent.ca.comment[1] = pre
                    return
                comment = node.ca.items.setdefault(field, [None, None, None, None])
                if isinstance(node, list) and parent.ca.comment:
                    pre = parent.ca.comment[1] or []
                    for token in (comment[1] or []) + outer_comments:
                        if token not in pre:
                            pre.append(token)
                    parent.ca.comment[1] = pre
                    comment[1] = None
                else:
                    comment[1] = (comment[1] or []) + outer_comments
                return


def _apply_change(tree, change, baseline, names):
    """在草稿树上应用一条明确编辑，删除归属由基线源布局解析。

    Args:
        tree: 草稿树（会被原地修改）。
        change: 编辑意图。
        baseline: 只读基线树，用于查询被删字段的原始布局。
        names: 已占用的锚点名称集合。
    """
    if not change.path or change.operation not in ('set', 'delete'):
        raise ValueError('配置补丁无效')
    nodes = list(_nodes(tree))
    parent = tree
    base = baseline
    for key in change.path[:-1]:
        if isinstance(parent, dict) and key not in parent:
            parent[key] = CommentedMap()
        child = parent[key]
        if _shared(nodes, child):
            child = _copy_branch(child, names)
            parent[key] = child
            # 私有化分支后新节点未进入旧列表，后续路径段需按当前树重新扫描
            nodes = list(_nodes(tree))
        parent = child
        base = _lookup(base, key)
    key = change.path[-1]
    if change.operation == 'delete':
        _delete_key(parent, key, tree, _lookup(base, key))
    else:
        previous = parent.get(key) if isinstance(parent, dict) else parent[key]
        parent[key] = _patch_value(previous, change.after, names)


def patch_document(document, changes: tuple[Change, ...]) -> ConfigDocument:
    try:
        tree = copy.deepcopy(document.tree)
        baseline = _baseline_tree(document)
        names = _anchor_names(tree)
        for change in changes:
            _apply_change(tree, change, baseline, names)
        return ConfigDocument(
            tree, document.path, document.fingerprint,
            _source=document._source,
            _baseline_cache=document._baseline_cache)
    except Exception:
        raise ConfigSaveError('无法更新配置文档') from None


def _read_fingerprint(path):
    """读取目标文件当前指纹，容忍 Windows 上的瞬时占用。

    目标文件被并发原子替换（os.replace）瞬间，读取方与替换方一样
    可能短暂抛 PermissionError（WinError 5）；短暂重试后通常可成功，
    避免把瞬时占用误判为指纹变化或保存失败。

    Args:
        path: 目标配置路径。

    Returns:
        str | None: 文件 SHA-256；文件尚不存在时为 None。
    """
    for attempt in range(_REPLACE_RETRIES):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            return None
        except PermissionError as error:
            if (attempt == _REPLACE_RETRIES - 1
                    or (error.winerror is not None and error.winerror != 5)):
                raise
            time.sleep(_REPLACE_RETRY_DELAY_S)
    return None


def _check_fingerprint(path, expected):
    _check_path(path)
    current = _read_fingerprint(path)
    if current != expected:
        raise ConfigConflictError('配置文件已变化，请重新载入或另存为')


def _commit_atomic(source, destination, expected_fingerprint):
    """原子落盘：先复查指纹再替换，容忍 Windows 上目标被瞬时占用。

    目标文件被并发打开读取时，os.replace 会短暂抛拒绝访问
    （WinError 5）；重试前重新核对指纹，保持乐观并发控制语义，
    避免在外部已改写目标时仍覆盖。

    Args:
        source: 已写好的临时文件路径。
        destination: 目标配置路径。
        expected_fingerprint: 保存开始时的基线指纹；None 表示新建。

    Raises:
        ConfigConflictError: 替换前指纹已变化，或新建时目标已存在。
        PermissionError: 重试耗尽仍被占用，由调用方统一转为保存失败。
    """
    for attempt in range(_REPLACE_RETRIES):
        _check_fingerprint(destination, expected_fingerprint)
        try:
            if expected_fingerprint is None:
                os.rename(source, destination)
            else:
                os.replace(source, destination)
            return
        except FileExistsError:
            raise ConfigConflictError(
                '配置文件已变化，请重新载入或另存为') from None
        except PermissionError as error:
            if (attempt == _REPLACE_RETRIES - 1
                    or (error.winerror is not None and error.winerror != 5)):
                raise
            time.sleep(_REPLACE_RETRY_DELAY_S)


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
        _reset_comment_output(tree)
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
        content = Path(temporary).read_bytes()
        text = _normalize_newlines(content.decode('utf-8'))
        fingerprint = hashlib.sha256(content).hexdigest()
        _check_fingerprint(destination, expected_fingerprint)
        _commit_atomic(temporary, destination, expected_fingerprint)
        temporary = None
        # 新基线对应实际输出内容：后续编辑从该源布局解析说明归属
        return ConfigDocument(tree, destination, fingerprint, _source=text)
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
