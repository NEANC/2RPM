import builtins
import copy
import logging
import os
import socket
import subprocess
import sys
import urllib.request
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
import requests
from ruamel.yaml import YAML

from modules import config
from modules import config_rules
from modules import notification
from modules.config_document import patch_document
from modules.config_document import read_document
from modules.config_document import save_document
from modules.config_rules import Change
from modules.utils import parse_push_channels


def test_change_contract_is_immutable():
    change = Change(('monitor', 'target'), 'old.exe', 'new.exe', 'set')
    assert change.path == ('monitor', 'target')
    assert change.before == 'old.exe'
    assert change.after == 'new.exe'
    assert change.operation == 'set'
    with pytest.raises(FrozenInstanceError):
        change.operation = 'delete'


@pytest.mark.parametrize('source, expected_path', [
    ({'monitor': {'target': 'ok.exe'}}, None),
    ({}, ('monitor',)),
    ([], ()),
    ({'monitor': None}, ('monitor',)),
    ({'monitor': {'process_name': 'old.exe'}}, ('monitor', 'process_name')),
    ({'monitor': {'target': 'ok.exe'}, 'launch': {}}, ('launch',)),
    ({'monitor': {'target': 'ok.exe', 'mode': 'wrong'}}, ('monitor', 'mode')),
    ({'monitor': {'target': ''}}, ('monitor', 'target')),
    ({'monitor': {'target': 'ok.exe', 'mode': 'launch'}}, ('monitor', 'target')),
    ({'monitor': {'target': 'ok.exe', 'launch': {'args': []}}},
     ('monitor', 'launch', 'args')),
    ({'monitor': {'target': r'.\ok.exe', 'mode': 'launch',
                  'launch': {'cwd': 'C:relative'}}}, ('monitor', 'launch', 'cwd')),
    ({'monitor': {'target': 'ok.exe'}, 'push': None}, ('push',)),
    ({'monitor': {'target': 'ok.exe'}, 'push': {'retry': []}}, ('push', 'retry')),
    ({'monitor': {'target': 'ok.exe'}, 'push': {'screenshot': []}},
     ('push', 'screenshot')),
    ({'monitor': {'target': 'ok.exe'}, 'log': []}, ('log',)),
    ({'monitor': {'target': 'ok.exe'}, 'external': None}, ('external',)),
])
def test_structure_diagnostics_are_pure(tmp_path, monkeypatch, caplog,
                                        source, expected_path):
    defaults = config.get_default_config()
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    before = copy.deepcopy(source)
    defaults_before = copy.deepcopy(defaults)

    def forbidden(*args, **kwargs):
        pytest.fail('配置分析发生副作用')

    monkeypatch.setattr(builtins, 'input', forbidden)
    monkeypatch.setattr(builtins, 'open', forbidden)
    monkeypatch.setattr(sys, 'exit', forbidden)
    monkeypatch.setattr(os, 'replace', forbidden)
    monkeypatch.setattr('tempfile.mkstemp', forbidden)
    monkeypatch.setattr(Path, 'open', forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(socket, 'gethostname', forbidden)
    monkeypatch.setattr(urllib.request, 'urlopen', forbidden)
    monkeypatch.setattr(requests.sessions.Session, 'request', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(os, 'startfile', forbidden)
    candidate = config_rules.analyze_config(
        source, config_dir=tmp_path, defaults=defaults)

    assert source == before
    assert defaults == defaults_before
    assert not caplog.records
    if expected_path is None:
        assert not any(issue.severity == 'error' for issue in candidate.issues)
    else:
        assert candidate.changes == ()
        assert candidate.tree == source
        assert any(issue.path == expected_path and issue.severity == 'error'
                   for issue in candidate.issues)


@pytest.mark.parametrize('section, field, raw, expected', [
    ('monitor.common', 'max_wait', True, '1'),
    ('monitor.common', 'max_wait', False, '0'),
    ('monitor.common', 'max_wait', -5, '5'),
    ('monitor.common', 'max_wait', -2.5, '2'),
    ('monitor.common', 'max_wait', float('nan'), '30s'),
    ('monitor.common', 'max_wait', 'private-time', '30s'),
    ('monitor.common', 'max_wait', None, None),
    ('monitor.common', 'max_wait', ' -5s ', '5s'),
    ('monitor.common', 'max_wait', '-0s', '0s'),
    ('monitor.common', 'timeout_threshold', False, False),
    ('monitor.common', 'timeout_threshold', '-003', 3),
    ('monitor.common', 'timeout_threshold', 'bad', 3),
    ('monitor.common', 'timeout_threshold', None, None),
    ('monitor.common', 'timeout_threshold', 0, 0),
    ('monitor.common', 'timeout_threshold', 2.0, 2.0),
    ('monitor.watch', 'lookback_minutes', False, 10),
    ('monitor.watch', 'lookback_minutes', '-10', '10'),
    ('monitor.watch', 'lookback_minutes', ' 10 ', '10'),
    ('monitor.watch', 'lookback_minutes', 2.5, 2),
    ('monitor.watch', 'lookback_minutes', float('inf'), 10),
    ('monitor.watch', 'lookback_minutes', None, 10),
    ('push.retry', 'interval', '-3s', '3s'),
    ('push.retry', 'max_count', -3, 3),
    ('log', 'max_log_files', -15, 15),
    ('log', 'retention_days', '', 3),
])
def test_candidate_numeric_rules_preserve_v4_semantics(
        tmp_path, caplog, section, field, raw, expected):
    source = {'monitor': {'target': 'ok.exe'}}
    group = source
    for key in section.split('.'):
        group = group.setdefault(key, {})
    group[field] = raw
    defaults = config.get_default_config()
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    candidate = config_rules.analyze_config(
        source, config_dir=tmp_path, defaults=defaults)
    result = candidate.tree
    for key in section.split('.'):
        result = result[key]
    assert result[field] == expected
    assert type(result[field]) is type(expected)
    assert group[field] is raw
    assert not caplog.records
    assert 'private-time' not in repr(candidate.issues)


@pytest.mark.parametrize('section, field, raw', [
    ('monitor.common', 'max_wait', '-5s'),
    ('monitor.common', 'check_interval', -2.5),
    ('monitor.common', 'timeout_threshold', False),
    ('monitor.common', 'timeout_threshold', 2.0),
    ('monitor.watch', 'lookback_minutes', '-10'),
    ('monitor.watch', 'lookback_minutes', None),
    ('push.retry', 'interval', '-3s'),
    ('push.retry', 'max_count', '003'),
    ('log', 'max_log_files', '-15'),
    ('log', 'retention_days', ''),
])
def test_candidate_matches_unmodified_cli_normalization(tmp_path, section, field, raw):
    source = {'monitor': {'target': 'ok.exe'}}
    group = source
    for key in section.split('.'):
        group = group.setdefault(key, {})
    group[field] = raw
    path = tmp_path / 'valid.yaml'
    with path.open('w', encoding='utf-8') as stream:
        YAML().dump(source, stream)
    candidate = config_rules.analyze_config(
        read_document(path).tree, config_dir=tmp_path,
        defaults=config.get_default_config())
    loaded = config.load_config(str(path))
    assert candidate.tree == loaded
    actual = loaded
    expected = candidate.tree
    for key in section.split('.'):
        actual = actual[key]
        expected = expected[key]
    assert type(actual[field]) is type(expected[field])


def test_candidate_defaults_cleanup_and_literal_token(tmp_path):
    source = {
        'monitor': {'target': 'ok.exe', 'watch': {'lookback_minutes': -10}},
        'unknown': {'private-key': 'private-value'},
        'push': {'screenshot': {'image_host': [
            {'provider': 'catbox', 'token': '${TOKEN}', 'advanced': {'keep': True}}]}},
    }
    before = copy.deepcopy(source)
    candidate = config_rules.analyze_config(
        source, config_dir=tmp_path, defaults=config.get_default_config())

    assert source == before
    assert candidate.tree['monitor']['common']['max_wait'] == '30s'
    assert candidate.tree['monitor']['watch']['lookback_minutes'] == 10
    assert 'unknown' not in candidate.tree
    assert any(change.path == ('unknown',) and change.operation == 'delete'
               for change in candidate.changes)
    host = candidate.tree['push']['screenshot']['image_host'][0]
    assert host['token'] == '${TOKEN}'
    assert host['advanced'] == {'keep': True}
    assert '${TOKEN}' not in repr(candidate.issues)
    assert 'private-key' not in repr(candidate.issues)
    assert 'private-value' not in repr(candidate.issues)


def test_candidate_changes_are_detached_from_source_and_candidate(tmp_path):
    raw = ['invalid']
    source = {'monitor': {'target': 'ok.exe', 'common': {'max_wait': raw}}}
    candidate = config_rules.analyze_config(
        source, config_dir=tmp_path, defaults=config.get_default_config())
    change = next(change for change in candidate.changes
                  if change.path == ('monitor', 'common', 'max_wait'))
    added = next(change for change in candidate.changes
                 if change.path == ('push',))
    raw.append('later')
    candidate.tree['push']['retry']['max_count'] = 99

    assert change.before == ['invalid']
    assert change.after == '30s'
    assert added.after['retry']['max_count'] == 3
    assert candidate.tree['monitor']['common']['max_wait'] == '30s'


@pytest.mark.parametrize('field_path', [
    ('monitor', 'launch', 'args'),
    ('monitor', 'launch', 'cwd'),
    ('push', 'screenshot', 'retention', 'enabled'),
])
def test_missing_optional_none_does_not_claim_cli_write(tmp_path, field_path):
    source = config.get_default_config()
    parent = source
    for key in field_path[:-1]:
        parent = parent[key]
    del parent[field_path[-1]]
    path = tmp_path / 'optional.yaml'
    with path.open('w', encoding='utf-8') as stream:
        config._make_write_yaml().dump(source, stream)
    before = path.read_bytes()
    candidate = config_rules.analyze_config(
        source, config_dir=tmp_path, defaults=config.get_default_config())

    assert candidate.tree == config.load_config(str(path))
    assert path.read_bytes() == before
    assert not any(change.path == field_path for change in candidate.changes)


@pytest.mark.parametrize('raw', [
    ['serverchan', 'private-key', 'private-extra'],
    '[serverchan, private-key, private-extra]',
    {'provider': 'serverchan', 'private-key': None, 'private-extra': None},
    [{'provider': 'serverchan', 'private-key': None, 'private-extra': None}],
])
def test_channel_parser_routes_warnings_without_logging(caplog, raw):
    warnings = []
    caplog.set_level(logging.DEBUG)
    channels = parse_push_channels(raw, warn=warnings.append)

    assert channels == [{'provider': 'serverchan', 'sckey': 'private-key'}]
    assert len(warnings) == 1
    assert '位置参数超出' in warnings[0]
    assert 'private-' not in warnings[0]
    assert not caplog.records


def test_cli_channel_parser_keeps_default_warning(caplog):
    channels = parse_push_channels(['serverchan', 'private-key', 'private-extra'])
    assert channels == [{'provider': 'serverchan', 'sckey': 'private-key'}]
    assert any('位置参数超出' in record.message for record in caplog.records)
    assert 'private-' not in caplog.text


def test_candidate_channel_overflow_is_safe_issue_not_log(tmp_path, caplog):
    source = {'monitor': {'target': 'ok.exe'}, 'push': {
        'push_channel_settings': {'channels': [
            'serverchan', 'private-key', 'private-extra']}}}
    defaults = config.get_default_config()
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    candidate = config_rules.analyze_config(
        source, config_dir=tmp_path, defaults=defaults)

    assert any(issue.path == ('push', 'push_channel_settings', 'channels')
               and issue.code == 'channel_slots' and issue.severity == 'warning'
               for issue in candidate.issues)
    assert candidate.tree['push']['push_channel_settings']['channels'] == [
        {'provider': 'serverchan', 'sckey': 'private-key'}]
    assert not caplog.records
    assert 'private-' not in repr(candidate.issues)


@pytest.mark.parametrize('raw, needs_change', [
    ('      - sckey: example-key\n        provider: serverchan\n', True),
    ('      - {sckey: example-key, provider: serverchan}\n', True),
    ('      - {provider: serverchan, sckey: example-key}\n', False),
], ids=['block-reordered', 'flow-reordered', 'canonical'])
def test_candidate_channel_changes_match_cli_normalization(tmp_path, raw, needs_change):
    path = tmp_path / 'channel_order.yaml'
    source = 'monitor: {target: ok.exe}\npush:\n  push_channel_settings:\n    channels:\n'
    path.write_text(source + raw, encoding='utf-8')
    document = read_document(path)
    defaults = config.get_default_config()
    candidate = config_rules.analyze_config(
        document.tree, config_dir=tmp_path, defaults=defaults)
    channels = document.tree['push']['push_channel_settings']['channels']
    normalized = candidate.tree['push']['push_channel_settings']['channels']
    field_path = ('push', 'push_channel_settings', 'channels')
    changes = [change for change in candidate.changes if change.path == field_path]

    assert channels == normalized
    assert list(normalized[0]) == ['provider', 'sckey']
    assert len(changes) == int(needs_change)
    if needs_change:
        assert changes[0].operation == 'set'
        assert changes[0].before == channels
        assert changes[0].after == normalized
    assert path.read_text(encoding='utf-8') == source + raw
    patched = patch_document(document, candidate.changes)
    saved = save_document(patched, path, expected_fingerprint=document.fingerprint)
    reloaded = read_document(path).tree

    for tree in (patched.tree, saved.tree, reloaded):
        actual = tree['push']['push_channel_settings']['channels']
        assert list(actual[0]) == ['provider', 'sckey']
        assert actual[0].fa.flow_style() is True
        assert config.correct_push_channel_config(copy.deepcopy(tree)) is False
        assert config_rules.analyze_config(
            tree, config_dir=tmp_path, defaults=defaults).changes == ()
    assert list(channels[0]) == (
        ['sckey', 'provider'] if needs_change else ['provider', 'sckey'])
    assert '- {provider: serverchan, sckey: example-key}' in path.read_text(encoding='utf-8')


def test_read_and_validate_never_write_or_apply_candidate(tmp_path, monkeypatch):
    path = tmp_path / '中文 配置.yaml'
    source = 'monitor:\n  target: ok.exe\nunknown:\n  value: keep\n'
    path.write_text(source, encoding='utf-8')
    defaults = config.get_default_config()
    read_and_validate_writes = []

    def forbidden(*args, **kwargs):
        read_and_validate_writes.append((args, kwargs))
        pytest.fail('读取或校验发生写入')

    monkeypatch.setattr(os, 'replace', forbidden)
    monkeypatch.setattr(os, 'rename', forbidden)
    monkeypatch.setattr('tempfile.mkstemp', forbidden)
    document = read_document(path)
    candidate = config_rules.analyze_config(
        document.tree, config_dir=tmp_path, defaults=defaults)

    assert candidate.changes
    assert 'unknown' not in candidate.tree
    assert document.tree['unknown']['value'] == 'keep'
    assert path.read_text(encoding='utf-8') == source
    assert read_and_validate_writes == []
    assert list(tmp_path.iterdir()) == [path]


def test_ordinary_save_does_not_apply_normalization_candidate(tmp_path):
    path = tmp_path / 'draft.yaml'
    path.write_text(
        'monitor:\n  target: ok.exe\n  common:\n    max_wait: -5s\n'
        'unknown:\n  value: keep\n', encoding='utf-8')
    document = read_document(path)
    candidate = config_rules.analyze_config(
        document.tree, config_dir=tmp_path, defaults=config.get_default_config())
    saved = save_document(document, path, expected_fingerprint=document.fingerprint)

    assert candidate.tree['monitor']['common']['max_wait'] == '5s'
    assert saved.tree['monitor']['common']['max_wait'] == '-5s'
    assert saved.tree['unknown']['value'] == 'keep'
    assert 'push' not in saved.tree


def test_explicit_candidate_patch_deletes_only_confirmed_fields(tmp_path):
    path = tmp_path / 'candidate.yaml'
    path.write_text(
        'monitor:\n  target: ok.exe\n  common:\n    max_wait: -5s\n'
        'unknown:\n  value: keep\n', encoding='utf-8')
    document = read_document(path)
    candidate = config_rules.analyze_config(
        document.tree, config_dir=tmp_path, defaults=config.get_default_config())
    patched = patch_document(document, candidate.changes)

    assert 'unknown' not in patched.tree
    assert patched.tree['monitor']['common']['max_wait'] == '5s'
    assert document.tree['unknown']['value'] == 'keep'
    assert read_document(path).tree == document.tree


def test_confirmed_candidate_delete_from_merge_survives_round_trip(tmp_path):
    path = tmp_path / 'merged_candidate.yaml'
    path.write_text(
        'monitor:\n  target: ok.exe\n  common:\n'
        '    <<: {max_wait: -5s, unknown: remove}\n', encoding='utf-8')
    document = read_document(path)
    candidate = config_rules.analyze_config(
        document.tree, config_dir=tmp_path, defaults=config.get_default_config())
    assert any(change.path == ('monitor', 'common', 'unknown')
               and change.operation == 'delete' for change in candidate.changes)
    patched = patch_document(document, candidate.changes)
    saved = save_document(patched, path, expected_fingerprint=document.fingerprint)
    reloaded = read_document(path).tree

    for tree in (candidate.tree, patched.tree, saved.tree, reloaded):
        assert 'unknown' not in tree['monitor']['common']
        assert tree['monitor']['common']['max_wait'] == '5s'
    assert 'unknown' not in path.read_text(encoding='utf-8')
    assert document.tree['monitor']['common']['unknown'] == 'remove'
    assert document.tree['monitor']['common']['max_wait'] == '-5s'


@pytest.mark.parametrize('title, content, values, names, expected', [
    ('{{字面}}', '{process_name:{width}} {screenshot_9}',
     {'process_name': 'demo', 'width': 8}, set(), ()),
    ('标题', '{custom}', {}, {'custom'}, ()),
    ('标题', '{screenshot}', {}, set(), ()),
    ('标题', '{z} {a}', {}, set(),
     ('通知模板缺少变量：a', '通知模板缺少变量：z')),
    ('{', '', {}, set(), ('通知模板格式无效',)),
    ('标题', '{process_name!z}', {'process_name': 'demo'}, set(),
     ('通知模板格式无效',)),
    ('标题', '{process_name.missing}', {'process_name': 'demo'}, set(),
     ('通知模板格式无效',)),
    ('标题', '{extra[missing]}', {'extra': {}}, set(), ('通知模板格式无效',)),
    ('标题', '{custom.attr}', {}, {'custom'}, ('通知模板格式无效',)),
    ('标题', '{screenshot[99]}', {}, set(), ('通知模板格式无效',)),
])
def test_shared_template_validation_matches_sending_rules(
        caplog, title, content, values, names, expected):
    before = copy.deepcopy(values)
    diagnostics = notification.validate_template_fields(title, content, values, names)

    assert diagnostics == expected
    assert values == before
    assert not caplog.records


def test_template_validator_never_exposes_values(caplog):
    diagnostics = notification.validate_template_fields(
        'private-title {', 'private-body', {'process_name': 'private-target'}, set())
    assert diagnostics == ('通知模板格式无效',)
    assert 'private-' not in repr(diagnostics)
    assert 'private-' not in caplog.text


def test_notification_uses_shared_validation_before_screenshot(monkeypatch):
    source = config.get_default_config()
    source['push']['templates']['on_end']['title'] = '标题'
    source['push']['templates']['on_end']['content'] = '正文'
    source['push']['push_channel_settings']['channels'] = [
        {'provider': 'serverchan', 'sckey': 'private-key'}]
    calls = []

    def reject(title, content, values, names):
        calls.append((title, content, values, names))
        return ('通知模板格式无效',)

    def forbidden(*args, **kwargs):
        pytest.fail('校验失败仍触发截图或发送')

    monkeypatch.setattr(notification, 'validate_template_fields', reject, raising=False)
    monkeypatch.setattr(notification, '_prepare_screenshot_batch', forbidden)
    monkeypatch.setattr(notification, 'get_notifier', forbidden)
    monkeypatch.setattr(notification.socket, 'gethostname', lambda: 'example-host')
    assert notification.send_notification(source, 'on_end', process_name='example.exe') == []
    assert len(calls) == 1
    assert calls[0][:2] == ('标题', '正文')
