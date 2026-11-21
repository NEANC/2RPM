import copy
import math
from collections.abc import Mapping
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Literal

from ruamel.yaml.comments import CommentedMap

from modules.config import _format_screenshot_node
from modules.config import _LEGACY_LAUNCH_KEYS
from modules.config import _LEGACY_MONITOR_KEYS
from modules.config import _LEGACY_TOP_LEVEL_KEYS
from modules.config import _make_write_yaml
from modules.config import merge_configs
from modules.monitor_target import resolve_monitor_target
from modules.utils import build_push_channel_node
from modules.utils import parse_push_channels
from modules.utils import push_channel_signature


NUMERIC_FIELDS = (
    (('monitor', 'common', 'timeout_interval'), 'time'),
    (('monitor', 'common', 'loop_interval'), 'time'),
    (('monitor', 'common', 'max_wait'), 'time'),
    (('monitor', 'common', 'check_interval'), 'time'),
    (('monitor', 'common', 'timeout_threshold'), 'integer'),
    (('monitor', 'watch', 'lookback_minutes'), 'lookback'),
    (('push', 'retry', 'interval'), 'time'),
    (('push', 'retry', 'max_count'), 'integer'),
    (('log', 'max_log_files'), 'integer'),
    (('log', 'retention_days'), 'integer'),
)


@dataclass(frozen=True)
class Issue:
    path: tuple[str | int, ...]
    code: str
    severity: Literal['error', 'warning']
    message: str


@dataclass(frozen=True)
class Change:
    path: tuple[str | int, ...]
    before: object
    after: object
    operation: Literal['set', 'delete']


@dataclass(frozen=True)
class Candidate:
    tree: object
    issues: tuple[Issue, ...]
    changes: tuple[Change, ...]


def _layout_issues(tree, config_dir):
    issues = []

    def error(path, code, message):
        issues.append(Issue(path, code, 'error', message))

    if not isinstance(tree, Mapping):
        error((), 'root_type', '配置根节点必须是映射结构')
        return issues
    for key in ('monitor', 'push', 'external', 'log'):
        if key in tree and not isinstance(tree[key], Mapping):
            error((key,), 'mapping', '必须是映射结构')
    for key in _LEGACY_TOP_LEVEL_KEYS:
        if key in tree:
            error((key,), 'legacy', '旧监视布局字段已不再支持')
    monitor = tree.get('monitor')
    if 'monitor' not in tree:
        error(('monitor',), 'required', '缺少监视配置节')
    if isinstance(monitor, Mapping):
        for key in _LEGACY_MONITOR_KEYS:
            if key in monitor:
                error(('monitor', key), 'legacy', '旧监视布局字段已不再支持')
        for key in ('common', 'launch', 'watch'):
            if key in monitor and not isinstance(monitor[key], Mapping):
                error(('monitor', key), 'mapping', '必须是映射结构')
        target = monitor.get('target')
        target_valid = isinstance(target, str) and bool(target.strip())
        if not target_valid:
            error(('monitor', 'target'), 'required', '目标必须是非空字符串')
        mode = monitor.get('mode', 'watch')
        if not isinstance(mode, str) or mode not in ('watch', 'launch'):
            error(('monitor', 'mode'), 'mode', '监视模式必须是 watch 或 launch')
        launch = monitor.get('launch', {})
        if isinstance(launch, Mapping):
            for key in _LEGACY_LAUNCH_KEYS:
                if key in launch:
                    error(('monitor', 'launch', key), 'legacy', '旧监视布局字段已不再支持')
            for key in ('args', 'cwd'):
                value = launch.get(key)
                if value is not None and not isinstance(value, str):
                    error(('monitor', 'launch', key), 'string', '必须是字符串或空值')
            if target_valid and mode in ('watch', 'launch') and not issues:
                try:
                    resolve_monitor_target(mode, target, str(config_dir))
                except ValueError:
                    error(('monitor', 'target'), 'target', '目标语法无效')
                else:
                    try:
                        resolve_monitor_target(mode, target, str(config_dir), launch.get('cwd'))
                    except ValueError:
                        error(('monitor', 'launch', 'cwd'), 'cwd', '工作目录语法无效')
    external = tree.get('external')
    if isinstance(external, Mapping) and 'timeout_threshold' in external:
        error(('external', 'timeout_threshold'), 'legacy', '旧监视布局字段已不再支持')
    push = tree.get('push')
    if isinstance(push, Mapping):
        for key in ('retry', 'screenshot', 'push_channel_settings', 'templates'):
            if key in push and not isinstance(push[key], Mapping):
                error(('push', key), 'mapping', '必须是映射结构')
    return issues


def _numeric_value(value, default, kind):
    if value is None and kind != 'lookback':
        return value
    try:
        if kind == 'lookback' and (isinstance(value, bool) or value is None):
            return copy.deepcopy(default)
        if isinstance(value, str):
            normalized = value.strip()
            if normalized.startswith('-'):
                normalized = normalized.lstrip('-').strip()
            if not normalized:
                return copy.deepcopy(default)
            if kind != 'time':
                result = int(normalized)
                return str(abs(result)) if kind == 'lookback' else result
        elif isinstance(value, (int, float)):
            if kind == 'lookback' and not math.isfinite(value):
                return copy.deepcopy(default)
            number = int(abs(value))
            if kind == 'integer':
                return value if value == number else number
            if kind == 'lookback':
                return number
            normalized = str(number)
        else:
            return copy.deepcopy(default)
        parsed = normalized.lower()
        if parsed[-1] in ('h', 'm', 's'):
            float(parsed[:-1])
        else:
            int(parsed)
        return normalized
    except (ValueError, TypeError, OverflowError):
        return copy.deepcopy(default)


def _normalize_values(tree, defaults):
    for path, kind in NUMERIC_FIELDS:
        section = tree
        default = defaults
        for key in path[:-1]:
            section = section.get(key, {})
            default = default[key]
        key = path[-1]
        if key in section or kind == 'lookback':
            section[key] = _numeric_value(section.get(key), default[key], kind)


def _complete_and_clean(tree, defaults, issues, path=()):
    for key in list(tree):
        if key not in defaults:
            del tree[key]
            issues.append(Issue(path, 'unknown', 'warning', 'CLI 会移除未知配置字段，请确认候选'))
    for key, default in defaults.items():
        if key not in tree:
            if default is not None:
                tree[key] = copy.deepcopy(default)
        elif isinstance(tree[key], dict) and isinstance(default, dict) and default:
            _complete_and_clean(tree[key], default, issues, path + (key,))


def _yaml_text(tree):
    stream = StringIO()
    _make_write_yaml().dump(tree, stream)
    return stream.getvalue()


def _differences(before, after, path=()):
    if path in (('push', 'screenshot', 'targets'),
                ('push', 'screenshot', 'image_host'),
                ('push', 'push_channel_settings', 'channels')):
        if isinstance(before, list) and isinstance(after, list):
            return ([] if _yaml_text(before) == _yaml_text(after) else [
                Change(path, copy.deepcopy(before), copy.deepcopy(after), 'set')])
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return ([] if before == after and type(before) is type(after) else [
            Change(path, copy.deepcopy(before), copy.deepcopy(after), 'set')])
    changes = []
    for key in before:
        current = path + (key,)
        if key not in after:
            changes.append(Change(current, copy.deepcopy(before[key]), None, 'delete'))
        else:
            changes.extend(_differences(before[key], after[key], current))
    for key in after:
        if key not in before and after[key] is not None:
            changes.append(Change(path + (key,), None, copy.deepcopy(after[key]), 'set'))
    return changes


def analyze_config(tree, *, config_dir: Path, defaults) -> Candidate:
    original = copy.deepcopy(tree)
    issues = _layout_issues(original, config_dir)
    if any(issue.severity == 'error' for issue in issues):
        return Candidate(original, tuple(issues), ())
    result = copy.deepcopy(original)
    for key in ('common', 'launch', 'watch'):
        result['monitor'].setdefault(key, CommentedMap())
    result.setdefault('external', CommentedMap())
    for key in defaults:
        result.setdefault(key, CommentedMap())
    _normalize_values(result, defaults)
    _complete_and_clean(result, defaults, issues)
    result = merge_configs(result, copy.deepcopy(defaults))
    settings = result['push']['push_channel_settings']
    raw = settings.get('channels')

    def warn(_message):
        issues.append(Issue(('push', 'push_channel_settings', 'channels'),
                            'channel_slots', 'warning', '推送通道位置参数超出可用槽位'))

    if raw is not None:
        channels = parse_push_channels(raw, warn=warn)
        if channels:
            normalized = build_push_channel_node(channels)
            if push_channel_signature(raw) != push_channel_signature(normalized):
                settings['channels'] = normalized
    screenshot = result['push']['screenshot']
    for key in ('targets', 'image_host'):
        if isinstance(screenshot.get(key), list):
            screenshot[key], _ = _format_screenshot_node(screenshot[key], block_sequence=True)
    return Candidate(result, tuple(issues), tuple(_differences(original, result)))
