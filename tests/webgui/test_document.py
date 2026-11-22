import copy
import hashlib
import os
import stat
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest
from ruamel.yaml.error import ReusedAnchorWarning

from modules.config import get_default_config
from modules.config_document import (
    ConfigConflictError,
    ConfigDocument,
    ConfigReadError,
    ConfigSaveError,
    new_document,
    normalize_config_path,
    patch_document,
    read_document,
    save_document,
)
from modules.config_rules import Change
from modules.config_rules import analyze_config


SOURCE = (
    '# 保留说明\nmonitor:\n  target: "程序.exe" # 目标说明\n'
    '  launch:\n    args: \'--name "中文 参数"\'\n'
    'push:\n  screenshot:\n    image_host:\n'
    '      - {provider: catbox, token: "${TOKEN}", options: {custom: keep}}\n'
    'unknown:\n  value: 原样\n'
)


@pytest.fixture
def source_path(tmp_path):
    path = tmp_path / '中文 配置.yaml'
    path.write_text(SOURCE, encoding='utf-8')
    return path


def test_read_document_never_writes(source_path, monkeypatch):
    original = source_path.read_bytes()
    writes = []

    def forbidden(*args, **kwargs):
        writes.append((args, kwargs))
        pytest.fail('读取发生写入')

    monkeypatch.setattr(os, 'replace', forbidden)
    monkeypatch.setattr('tempfile.mkstemp', forbidden)
    document = read_document(source_path)

    assert isinstance(document, ConfigDocument)
    assert document.path == source_path
    assert document.fingerprint == hashlib.sha256(original).hexdigest()
    assert source_path.read_bytes() == original
    assert list(source_path.parent.iterdir()) == [source_path]
    assert writes == []


def test_new_document_uses_v4_defaults_without_creating_files(tmp_path):
    document = new_document()

    assert document.tree == get_default_config()
    assert document.path is None
    assert document.fingerprint is None
    assert list(tmp_path.iterdir()) == []


def test_comments_advanced_fields_and_quotes_survive(source_path):
    original = read_document(source_path)
    patched = patch_document(original, (
        Change(('monitor', 'target'), '程序.exe', '新程序.exe', 'set'),
    ))
    saved = save_document(
        patched, source_path, expected_fingerprint=original.fingerprint)
    text = source_path.read_text(encoding='utf-8')

    assert original.tree['monitor']['target'] == '程序.exe'
    assert saved.tree['unknown']['value'] == original.tree['unknown']['value']
    assert saved.tree['monitor']['launch'] == original.tree['monitor']['launch']
    assert saved.tree['push'] == original.tree['push']
    assert '# 保留说明' in text
    assert '# 目标说明' in text
    assert 'target: "新程序.exe"' in text
    assert 'token: "${TOKEN}"' in text
    assert '${TOKEN}' in text
    assert read_document(source_path).tree == saved.tree
    assert saved.fingerprint == hashlib.sha256(source_path.read_bytes()).hexdigest()


def test_patch_only_explicit_changes(source_path):
    document = read_document(source_path)
    patched = patch_document(document, (
        Change(('push', 'screenshot', 'image_host', 0, 'token'),
               '${TOKEN}', '${NEW_TOKEN}', 'set'),
        Change(('monitor', 'launch', 'cwd'), None, '工作 目录', 'set'),
        Change(('unknown', 'value'), '原样', None, 'delete'),
    ))

    assert patched.tree['push']['screenshot']['image_host'][0]['token'] == '${NEW_TOKEN}'
    assert patched.tree['monitor']['launch']['cwd'] == '工作 目录'
    assert 'value' not in patched.tree['unknown']
    assert document.tree['unknown']['value'] == '原样'
    assert document.tree['push']['screenshot']['image_host'][0]['token'] == '${TOKEN}'
    assert patched.path == document.path
    assert patched.fingerprint == document.fingerprint
    assert source_path.read_text(encoding='utf-8') == SOURCE


def test_mapping_patch_keeps_unmanaged_fields(source_path):
    document = read_document(source_path)
    patched = patch_document(document, (
        Change(('monitor',), document.tree['monitor'], {'target': 'changed.exe'}, 'set'),
    ))

    assert patched.tree['monitor']['target'] == 'changed.exe'
    assert patched.tree['monitor']['launch'] == document.tree['monitor']['launch']


@pytest.mark.parametrize('field_path, replacement', [
    (('monitor', 'common', 'known'), 'new'),
    (('monitor', 'common'), {'known': 'new'}),
])
def test_patch_alias_branch_preserves_anchor(tmp_path, field_path, replacement):
    path = tmp_path / 'alias.yaml'
    path.write_text(
        '# 顶部说明\nshared: &base\n  known: old # 锚点说明\n'
        '  custom: retained\nmonitor:\n  common: *base\nother: *base\n',
        encoding='utf-8')
    original = read_document(path)
    patched = patch_document(original, (
        Change(field_path, 'old', replacement, 'set'),
    ))
    save_document(patched, path, expected_fingerprint=original.fingerprint)
    reloaded = read_document(path).tree

    assert reloaded['shared']['known'] == 'old'
    assert reloaded['other'] is reloaded['shared']
    assert reloaded['monitor']['common']['known'] == 'new'
    assert reloaded['monitor']['common']['custom'] == 'retained'
    assert original.tree['monitor']['common']['known'] == 'old'
    assert '# 锚点说明' in path.read_text(encoding='utf-8')


@pytest.mark.parametrize('value', ['old', '42', 'true', '3.5'])
def test_nested_alias_anchors_remain_unique(tmp_path, value):
    path = tmp_path / 'nested.yaml'
    path.write_text(
        f'shared: &base\n  label: &inside {value}\n  again: *inside\n'
        '  edited: old\nmonitor:\n  common: *base\nother: *inside\n',
        encoding='utf-8')
    original = read_document(path)
    patched = patch_document(original, (
        Change(('monitor', 'common', 'edited'), 'old', 'new', 'set'),
    ))
    save_document(patched, path, expected_fingerprint=original.fingerprint)
    reloaded = read_document(path).tree

    assert reloaded['other'] is reloaded['shared']['label']
    assert reloaded['monitor']['common']['again'] is reloaded['monitor']['common']['label']
    assert reloaded['monitor']['common']['edited'] == 'new'
    assert reloaded['shared']['edited'] == 'old'


def test_whole_mapping_patch_preserves_replacement_alias_identity(tmp_path):
    path = tmp_path / 'mapping_alias.yaml'
    path.write_text(
        'shared: &base\n  nested: &child\n    value: old\n    custom: keep\n'
        '  other: *child\nmonitor:\n  launch: *base\nexternal_ref: *child\n',
        encoding='utf-8')
    original = read_document(path)
    before = original.tree['monitor']['launch']
    after = copy.deepcopy(before)
    after['nested']['value'] = 'new'
    patched = patch_document(original, (
        Change(('monitor', 'launch'), before, after, 'set'),
    ))
    saved = save_document(patched, path, expected_fingerprint=original.fingerprint)
    reloaded = read_document(path).tree

    assert saved.tree['monitor']['launch']['other'] is saved.tree['monitor']['launch']['nested']
    assert reloaded['monitor']['launch']['other'] is reloaded['monitor']['launch']['nested']
    assert reloaded['external_ref'] is reloaded['shared']['nested']
    assert reloaded['shared']['nested']['value'] == 'old'
    assert reloaded['monitor']['launch']['nested']['value'] == 'new'
    assert reloaded['monitor']['launch']['nested']['custom'] == 'keep'


@pytest.mark.parametrize('whole_mapping', [False, True])
def test_whole_list_patch_keeps_external_alias_after_round_trip(tmp_path, whole_mapping):
    path = tmp_path / 'list_alias.yaml'
    path.write_text(
        'shared: &item\n  provider: window\n  target: old # 目标说明\n'
        '  custom: keep\nmonitor: {target: ok.exe}\npush:\n  screenshot:\n'
        '    targets: &targets [*item, *item]\n    mirror: *targets\n'
        'external_ref: *item\nexternal_targets: *targets\n', encoding='utf-8')
    original = read_document(path)
    before = original.tree['push']['screenshot']
    field_path = ('push', 'screenshot')
    if not whole_mapping:
        before = before['targets']
        field_path += ('targets',)
    after = copy.deepcopy(before)
    targets = after['targets'] if whole_mapping else after
    targets[0]['target'] = 'new'
    replacement = copy.deepcopy(after)
    patched = patch_document(original, (Change(field_path, before, after, 'set'),))
    saved = save_document(patched, path, expected_fingerprint=original.fingerprint)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(path).tree

    for tree in (patched.tree, saved.tree, reloaded):
        screenshot = tree['push']['screenshot']
        assert tree['external_ref'] is tree['shared']
        assert tree['external_ref']['target'] == 'old'
        assert tree['external_targets'][0] is tree['shared']
        assert screenshot['targets'][0] is screenshot['targets'][1]
        assert screenshot['targets'][0]['target'] == 'new'
        assert screenshot['targets'][0]['custom'] == 'keep'
        if whole_mapping:
            assert screenshot['mirror'] is screenshot['targets']
        else:
            assert screenshot['mirror'] is tree['external_targets']
    assert original.tree['shared']['target'] == 'old'
    assert after == replacement
    assert '# 目标说明' in path.read_text(encoding='utf-8')
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('whole_mapping', [False, True])
@pytest.mark.parametrize('merged', [
    '      <<: {target: &label new, provider: window, custom: keep}\n',
    '      <<: [{provider: window}, {target: &label new, custom: keep}]\n',
    '      <<:\n        <<: {target: &label new, provider: window}\n'
    '        custom: keep\n',
    '      <<: &label [{target: new, provider: window}, {custom: keep}]\n'
    '      source_ref: *label\n',
], ids=['single-source', 'multi-source', 'nested-source', 'merge-sequence'])
def test_whole_list_merge_anchors_keep_external_values_after_round_trip(
        tmp_path, whole_mapping, merged):
    path = tmp_path / 'merge_alias.yaml'
    source = (
        'shared: &label old\nreserved:\n'
        '  <<: {hidden: &label_1 keep}\n  hidden: visible\n'
        'monitor: {target: ok.exe}\npush:\n  screenshot:\n'
        '    targets: []\n    advanced: "unchanged" # 保留高级说明\n'
        'external_ref: *label\n')
    path.write_text(source, encoding='utf-8')
    replacement_path = tmp_path / 'replacement.yaml'
    replacement_source = (
        'targets: &targets\n    - &row\n' + merged
        + '    - *row\nmirror: *targets\n')
    replacement_path.write_text(replacement_source, encoding='utf-8')
    original = read_document(path)
    replacement = read_document(replacement_path)
    before = original.tree['push']['screenshot']
    after = replacement.tree
    field_path = ('push', 'screenshot')
    if not whole_mapping:
        before = before['targets']
        after = after['targets']
        field_path += ('targets',)
    patched = patch_document(original, (Change(field_path, before, after, 'set'),))
    assert path.read_text(encoding='utf-8') == source
    saved = save_document(patched, path, expected_fingerprint=original.fingerprint)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(path).tree

    for tree in (patched.tree, saved.tree, reloaded):
        screenshot = tree['push']['screenshot']
        assert tree['external_ref'] is tree['shared']
        assert tree['external_ref'] == 'old'
        assert tree['reserved']['hidden'] == 'visible'
        assert tree['reserved'].merge
        assert screenshot['advanced'] == 'unchanged'
        assert screenshot['targets'][0] is screenshot['targets'][1]
        assert screenshot['targets'][0]['target'] == 'new'
        assert screenshot['targets'][0]['provider'] == 'window'
        assert screenshot['targets'][0]['custom'] == 'keep'
        assert screenshot['targets'][0].merge
        if whole_mapping:
            assert screenshot['mirror'] is screenshot['targets']
    assert original.tree['shared'] == 'old'
    assert original.tree['push']['screenshot']['targets'] == []
    assert replacement.tree['targets'][0] is replacement.tree['targets'][1]
    assert replacement.tree['targets'][0].merge
    assert replacement_path.read_text(encoding='utf-8') == replacement_source
    assert '# 保留高级说明' in path.read_text(encoding='utf-8')
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


def test_whole_list_reorder_preserves_item_comments_and_advanced_values(tmp_path):
    path = tmp_path / 'reordered.yaml'
    path.write_text(
        'shared: &targets\n  - name: alpha # 第一项\n    custom: first\n'
        '  - name: beta # 第二项\n    custom: second\n'
        'monitor:\n  targets: *targets\nother: *targets\n', encoding='utf-8')
    original = read_document(path)
    before = original.tree['monitor']['targets']
    after = copy.deepcopy(before)
    after.reverse()
    patched = patch_document(original, (
        Change(('monitor', 'targets'), before, after, 'set'),
    ))
    save_document(patched, path, expected_fingerprint=original.fingerprint)
    reloaded = read_document(path).tree
    text = path.read_text(encoding='utf-8')

    assert reloaded['other'] is reloaded['shared']
    assert [item['name'] for item in reloaded['shared']] == ['alpha', 'beta']
    assert [(item['name'], item['custom']) for item in reloaded['monitor']['targets']] == [
        ('beta', 'second'), ('alpha', 'first')]
    assert text.count('# 第一项') == 2
    assert text.count('# 第二项') == 2


def test_absent_target_created_before_replace_is_conflict(tmp_path, monkeypatch):
    import modules.config_document as module

    path = tmp_path / '新建.yaml'
    document = new_document()
    draft = copy.deepcopy(document.tree)
    real_dump = module.YAML.dump

    def changing_dump(yaml, tree, stream, *args, **kwargs):
        result = real_dump(yaml, tree, stream, *args, **kwargs)
        path.write_bytes(b'external: true\n')
        return result

    monkeypatch.setattr(module.YAML, 'dump', changing_dump)
    with pytest.raises(ConfigConflictError):
        save_document(document, path, expected_fingerprint=None)

    assert path.read_bytes() == b'external: true\n'
    assert document.tree == draft
    assert document.path is None
    assert document.fingerprint is None
    assert list(tmp_path.iterdir()) == [path]


def test_absent_target_race_at_atomic_install_is_conflict(tmp_path, monkeypatch):
    import modules.config_document as module

    path = tmp_path / 'new.yaml'
    document = new_document()
    real_rename = module.os.rename

    def changing_rename(source, destination):
        Path(destination).write_bytes(b'external: true\n')
        return real_rename(source, destination)

    monkeypatch.setattr(module.os, 'rename', changing_rename)
    with pytest.raises(ConfigConflictError):
        save_document(document, path, expected_fingerprint=None)

    assert path.read_bytes() == b'external: true\n'
    assert document.path is None
    assert list(tmp_path.iterdir()) == [path]


def test_changed_target_after_confirmation_is_conflict(source_path, tmp_path):
    document = read_document(source_path)
    destination = tmp_path / '另存.yaml'
    destination.write_bytes(b'old: true\n')
    expected = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.write_bytes(b'external: true\n')

    with pytest.raises(ConfigConflictError):
        save_document(document, destination, expected_fingerprint=expected)

    assert destination.read_bytes() == b'external: true\n'
    assert source_path.read_text(encoding='utf-8') == SOURCE
    assert document.path == source_path


@pytest.mark.parametrize('external', [b'external: true\n', None])
def test_target_changed_during_serialization_is_conflict(
        source_path, monkeypatch, external):
    import modules.config_document as module

    document = read_document(source_path)
    draft = copy.deepcopy(document.tree)
    real_dump = module.YAML.dump

    def changing_dump(yaml, tree, stream, *args, **kwargs):
        result = real_dump(yaml, tree, stream, *args, **kwargs)
        if external is None:
            source_path.unlink()
        else:
            source_path.write_bytes(external)
        return result

    monkeypatch.setattr(module.YAML, 'dump', changing_dump)
    with pytest.raises(ConfigConflictError):
        save_document(document, source_path, expected_fingerprint=document.fingerprint)

    assert (source_path.read_bytes() if source_path.exists() else None) == external
    assert document.tree == draft
    assert list(source_path.parent.iterdir()) == ([source_path] if external else [])


def test_existing_target_cannot_be_overwritten_with_none(source_path):
    document = new_document()
    with pytest.raises(ConfigConflictError):
        save_document(document, source_path, expected_fingerprint=None)
    assert source_path.read_text(encoding='utf-8') == SOURCE


@pytest.mark.parametrize('stage', ['serialize', 'fdopen', 'close', 'replace'])
def test_failed_replace_keeps_original_and_draft(source_path, monkeypatch, stage):
    import modules.config_document as module

    original = source_path.read_bytes()
    document = read_document(source_path)
    draft = patch_document(document, (
        Change(('monitor', 'target'), '程序.exe', 'changed.exe', 'set'),
    ))
    before = copy.deepcopy(draft.tree)

    def fail(*args, **kwargs):
        raise OSError('private-secret')

    if stage == 'serialize':
        monkeypatch.setattr(module.YAML, 'dump', fail)
    elif stage == 'fdopen':
        monkeypatch.setattr(module.os, 'fdopen', fail)
    elif stage == 'close':
        real_fdopen = module.os.fdopen

        class FailingClose:
            def __init__(self, stream):
                self.stream = stream

            def __getattr__(self, name):
                return getattr(self.stream, name)

            def close(self):
                self.stream.close()
                raise OSError('private-secret')

        monkeypatch.setattr(module.os, 'fdopen',
                            lambda *a, **kw: FailingClose(real_fdopen(*a, **kw)))
    else:
        monkeypatch.setattr(module.os, 'replace', fail)

    with pytest.raises(ConfigSaveError) as error:
        save_document(draft, source_path, expected_fingerprint=draft.fingerprint)

    assert 'private-secret' not in str(error.value)
    assert source_path.read_bytes() == original
    assert draft.tree == before
    assert draft.fingerprint == hashlib.sha256(original).hexdigest()
    assert list(source_path.parent.iterdir()) == [source_path]


def test_close_failure_releases_raw_stream_and_temp_file(source_path, monkeypatch):
    import modules.config_document as module

    document = read_document(source_path)
    opened = []
    real_fdopen = module.os.fdopen

    class FailingClose:
        def __init__(self, stream):
            self.stream = stream

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def close(self):
            raise OSError('private-close')

    def capture_stream(*args, **kwargs):
        stream = real_fdopen(*args, **kwargs)
        opened.append(stream)
        return FailingClose(stream)

    monkeypatch.setattr(module.os, 'fdopen', capture_stream)
    try:
        with pytest.raises(ConfigSaveError) as error:
            save_document(document, source_path,
                          expected_fingerprint=document.fingerprint)
        assert 'private-close' not in str(error.value)
        assert opened[0].buffer.raw.closed
        assert list(source_path.parent.iterdir()) == [source_path]
        assert source_path.read_text(encoding='utf-8') == SOURCE
    finally:
        for stream in opened:
            stream.close()


def test_invalid_patch_does_not_mutate_document(source_path):
    document = read_document(source_path)
    before = copy.deepcopy(document.tree)
    with pytest.raises(ConfigSaveError):
        patch_document(document, (
            Change(('monitor', 'target'), '程序.exe', 'first.exe', 'set'),
            Change(('push', 'screenshot', 'image_host', 9, 'token'),
                   None, 'private-token', 'set'),
        ))
    assert document.tree == before
    assert source_path.read_text(encoding='utf-8') == SOURCE


def test_runtime_not_serialized(source_path):
    document = read_document(source_path)
    document.tree['_runtime'] = {'secret': 'hidden'}
    saved = save_document(
        document, source_path, expected_fingerprint=document.fingerprint)

    assert '_runtime' not in saved.tree
    assert '_runtime' not in source_path.read_text(encoding='utf-8')
    assert document.tree['_runtime'] == {'secret': 'hidden'}


@pytest.mark.parametrize('merged', [
    '<<: {_runtime: {secret: hidden}, retained: "keep"}\n',
    '<<:\n  _runtime: {secret: hidden}\n  retained: "keep" # 继承说明\n',
    '<<: [{_runtime: {secret: hidden}, retained: "keep"}, {retained: wrong}]\n'
    '_runtime: {secret: override-hidden}\n',
])
def test_runtime_from_merge_not_serialized(tmp_path, merged):
    path = tmp_path / 'merged_runtime.yaml'
    source = merged + 'monitor: {target: ok.exe}\n'
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    runtime = copy.deepcopy(document.tree['_runtime'])
    saved = save_document(document, path, expected_fingerprint=document.fingerprint)
    reloaded = read_document(path).tree
    text = path.read_text(encoding='utf-8')

    assert '_runtime' not in saved.tree
    assert '_runtime' not in reloaded
    assert '_runtime' not in text
    assert 'hidden' not in text
    assert saved.tree['retained'] == reloaded['retained'] == 'keep'
    assert '"keep"' in text
    if '# 继承说明' in source:
        assert '# 继承说明' in text
    assert document.tree['_runtime'] == runtime
    assert document.fingerprint != saved.fingerprint


@pytest.mark.parametrize('override', ['', '    unknown: overridden\n'])
def test_delete_merged_key_keeps_shared_sources_after_round_trip(tmp_path, override):
    path = tmp_path / 'merged_delete.yaml'
    source = (
        'shared: &base\n  max_wait: "-5s" # 继承说明\n'
        '  unknown: remove\n  advanced: {custom: keep}\n'
        'monitor:\n  target: ok.exe\n  common:\n    <<: *base\n'
        + override + '    local: "keep" # 本地说明\nother: *base\n'
        'untouched:\n  <<: {value: unchanged}\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'),
               document.tree['monitor']['common']['unknown'], None, 'delete'),
    ))
    saved = save_document(patched, path, expected_fingerprint=document.fingerprint)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(path).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '-5s'
        assert common['advanced'] == {'custom': 'keep'}
        assert common['local'] == 'keep'
        assert tree['other'] is tree['shared']
        assert tree['shared']['unknown'] == 'remove'
        assert tree['untouched'].merge
    text = path.read_text(encoding='utf-8')
    assert text.count('# 继承说明') == 2
    assert '# 本地说明' in text
    assert 'local: "keep"' in text
    assert path.read_text(encoding='utf-8') != source
    assert 'unknown' in document.tree['monitor']['common']
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('merged, markers', [
    ('    <<:\n      <<:\n        max_wait: "5s" # 保留时限说明\n'
     '        unknown: remove\n', ('# 保留时限说明',)),
    ('    <<: # 保留合并组说明\n      max_wait: "5s" # 保留时限说明\n'
     '      unknown: remove\n', ('# 保留合并组说明', '# 保留时限说明')),
    ('    <<:\n      # 保留来源开头说明\n'
     '      max_wait: "5s" # 保留时限说明\n      unknown: remove\n',
     ('# 保留来源开头说明', '# 保留时限说明')),
    ('    <<: # 外层合并组说明\n      <<: # 内层合并组说明\n'
     '        # 保留来源开头说明\n        max_wait: "5s" # 保留时限说明\n'
     '        unknown: remove\n',
     ('# 外层合并组说明', '# 内层合并组说明', '# 保留来源开头说明', '# 保留时限说明')),
    ('    <<: # 多来源合并组说明\n      - <<:\n'
     '          # 第一来源开头说明\n          max_wait: "5s" # 保留时限说明\n'
     '          unknown: remove\n      - additional: "keep" # 第二来源字段说明\n',
     ('# 多来源合并组说明', '# 第一来源开头说明', '# 保留时限说明', '# 第二来源字段说明')),
], ids=['nested-field', 'inline-group', 'source-start', 'nested-groups', 'multi-source'])
def test_delete_merged_key_preserves_nested_and_group_comments(tmp_path, merged, markers):
    path = tmp_path / 'nested_comments.yaml'
    source = (
        'monitor:\n  target: ok.exe\n  common: # 本地映射说明\n'
        + merged + '    local: "keep" # 本地字段说明\n'
        'untouched:\n  <<: {value: unchanged}\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '5s'
        assert common['local'] == 'keep'
        assert tree['untouched'].merge
        if 'additional:' in merged:
            assert common['additional'] == 'keep'
    text = destination.read_text(encoding='utf-8')
    for marker in (*markers, '# 本地映射说明', '# 本地字段说明'):
        assert text.count(marker) == 1
    assert 'max_wait: "5s"' in text
    assert 'local: "keep"' in text
    assert document.tree == original
    assert document.tree['monitor']['common']['unknown'] == 'remove'
    assert path.read_text(encoding='utf-8') == source
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('merged, markers', [
    ('<<:\n  <<:\n    _runtime: {secret: hidden}\n'
     '    retained: "keep" # 保留设置说明\n', ('# 保留设置说明',)),
    ('<<: # 根层合并组说明\n  <<:\n    # 根层来源开头说明\n'
     '    _runtime: {secret: hidden}\n    retained: "keep" # 保留设置说明\n',
     ('# 根层合并组说明', '# 根层来源开头说明', '# 保留设置说明')),
    ('<<: # 多来源组说明\n  - <<:\n      # 嵌套来源开头说明\n'
     '      _runtime: {secret: hidden}\n      retained: "keep" # 保留设置说明\n'
     '  - additional: "keep" # 第二来源说明\n',
     ('# 多来源组说明', '# 嵌套来源开头说明', '# 保留设置说明', '# 第二来源说明')),
], ids=['nested-field', 'nested-groups', 'multi-source'])
def test_runtime_from_nested_merge_preserves_retained_comments(tmp_path, merged, markers):
    path = tmp_path / 'runtime_comments.yaml'
    source = merged + 'monitor: {target: ok.exe}\nlocal: "keep" # 本地设置说明\n'
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(document, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (saved.tree, reloaded):
        assert '_runtime' not in tree
        assert tree['retained'] == 'keep'
        assert tree['local'] == 'keep'
        assert tree['monitor']['target'] == 'ok.exe'
        if 'additional:' in merged:
            assert tree['additional'] == 'keep'
    text = destination.read_text(encoding='utf-8')
    for marker in (*markers, '# 本地设置说明'):
        assert text.count(marker) == 1
    assert 'retained: "keep"' in text
    assert '_runtime' not in text
    assert 'hidden' not in text
    assert document.tree == original
    assert document.tree['_runtime'] == {'secret': 'hidden'}
    assert path.read_text(encoding='utf-8') == source
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('override, expected, marker', [
    ('', '5s', '# 第一来源时限说明'),
    ('    max_wait: "7s" # 本地优先说明\n', '7s', '# 本地优先说明'),
])
def test_delete_merge_comments_follow_precedence_and_preserve_public_source(
        tmp_path, override, expected, marker):
    path = tmp_path / 'precedence_comments.yaml'
    source = (
        'shared: &base # 公共来源组说明\n  <<: # 深层合并组说明\n'
        '    # 深层来源开头说明\n    max_wait: "5s" # 第一来源时限说明\n'
        '    unknown: remove\nother: *base\nmonitor:\n  target: ok.exe\n'
        '  common: # 本地映射说明\n    <<:\n      - *base\n'
        '      - max_wait: "9s" # 第二来源时限说明\n'
        '        additional: "keep" # 第二来源字段说明\n'
        + override + '    local: "keep" # 本地字段说明\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == expected
        assert common['additional'] == 'keep'
        assert common['local'] == 'keep'
        assert tree['other'] is tree['shared']
        assert tree['shared']['unknown'] == 'remove'
        assert tree['shared']['max_wait'] == '5s'
        assert tree['shared'].merge
    assert marker in reloaded['monitor']['common'].ca.items['max_wait'][2].value
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 第一来源时限说明') == (1 if override else 2)
    for retained in ('# 公共来源组说明', '# 深层合并组说明', '# 深层来源开头说明',
                     '# 本地映射说明', '# 本地字段说明', '# 第二来源字段说明', marker):
        assert retained in text
    assert '# 第二来源时限说明' not in text
    assert document.tree['monitor']['common']['unknown'] == 'remove'
    assert path.read_text(encoding='utf-8') == source
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('merged, marker', [
    ('    <<: # 保留空映射组说明\n      unknown: remove\n', '# 保留空映射组说明'),
    ('    <<:\n      # 保留空映射开头说明\n      unknown: remove\n', '# 保留空映射开头说明'),
])
def test_delete_last_merged_field_keeps_group_comments(tmp_path, merged, marker):
    path = tmp_path / 'empty_comments.yaml'
    source = 'monitor:\n  common: # 本地映射说明\n' + merged
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    assert patched.tree['monitor']['common'] == {}
    assert saved.tree['monitor']['common'] == {}
    assert reloaded['monitor']['common'] == {}
    text = destination.read_text(encoding='utf-8')
    assert text.count(marker) == 1
    assert text.count('# 本地映射说明') == 1
    assert document.tree['monitor']['common']['unknown'] == 'remove'
    assert path.read_text(encoding='utf-8') == source


def test_delete_merged_key_preserves_source_sequence_item_comments(tmp_path):
    path = tmp_path / 'sequence_comments.yaml'
    source = (
        'monitor:\n  common:\n    <<:\n      - # 第一来源组说明\n'
        '        max_wait: "5s" # 保留时限说明\n        unknown: remove\n'
        '      - # 第二来源组说明\n        retained: "keep"\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        assert 'unknown' not in tree['monitor']['common']
        assert tree['monitor']['common']['max_wait'] == '5s'
        assert tree['monitor']['common']['retained'] == 'keep'
    text = destination.read_text(encoding='utf-8')
    for marker in ('# 第一来源组说明', '# 第二来源组说明', '# 保留时限说明'):
        assert text.count(marker) == 1
    assert document.tree['monitor']['common']['unknown'] == 'remove'
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('merged', [
    '    provider: window\n    target: "keep.exe" # 保留目标行尾说明\n'
    '    out: preview\n    advanced: {custom: keep}\n',
    '    - provider: window\n      target: "keep.exe" # 保留目标行尾说明\n'
    '      out: preview\n    - advanced: {custom: keep}\n',
], ids=['single-source', 'multi-source'])
@pytest.mark.parametrize('row_eol', ['', ' # 保留公共行尾说明'])
def test_delete_shared_target_merge_keeps_row_comments_after_round_trip(
        tmp_path, merged, row_eol):
    path = tmp_path / 'shared_target_comments.yaml'
    source = (
        'shared: &row' + row_eol + '\n  # 保留行起始说明\n'
        '  <<: # 保留合并组说明\n' + merged
        + 'monitor: {target: ok.exe}\npush:\n  screenshot:\n'
        '    targets:\n      - *row\nexternal_ref: *row\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    patched = patch_document(document, (
        Change(('push', 'screenshot', 'targets', 0, 'out'), 'preview', None, 'delete'),
    ))
    draft = copy.deepcopy(patched.tree)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        row = tree['push']['screenshot']['targets'][0]
        assert 'out' not in row
        assert row['provider'] == 'window'
        assert row['target'] == 'keep.exe'
        assert type(row['target']) is type(document.tree['shared']['target'])
        assert row['advanced'] == {'custom': 'keep'}
        assert row is not tree['shared']
        assert tree['shared']['out'] == 'preview'
        assert tree['shared'].merge
        assert tree['external_ref'] is tree['shared']
    text = destination.read_text(encoding='utf-8')
    for marker in ('# 保留行起始说明', '# 保留合并组说明', '# 保留目标行尾说明'):
        assert text.count(marker) == 2
    if row_eol:
        assert text.count('# 保留公共行尾说明') == 2
    assert text.count('target: "keep.exe"') == 3
    assert document.tree == original
    assert patched.tree == draft
    assert document.tree['push']['screenshot']['targets'][0] is document.tree['shared']
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)
    again = save_document(
        read_document(destination), destination, expected_fingerprint=saved.fingerprint)
    assert read_document(destination).tree == again.tree
    assert destination.read_text(encoding='utf-8') == text


@pytest.mark.parametrize('value', [
    '\n  # 删除块起始说明\n  nested:\n    child: remove # 删除块内说明\n'
    '    # 删除块尾说明\n',
    '\n  # 删除块起始说明\n  - child: remove # 删除块内说明\n'
    '    # 删除块尾说明\n',
    ' | # 删除块内说明\n  remove\n',
    ' > # 删除块内说明\n  remove\n',
], ids=['mapping', 'sequence', 'literal', 'folded'])
@pytest.mark.parametrize('layout', ['plain', 'merge', 'nested', 'multi-source'])
@pytest.mark.parametrize('confirmed_candidate', [False, True], ids=['delete', 'candidate'])
def test_delete_block_value_keeps_following_field_comments(
        tmp_path, value, layout, confirmed_candidate):
    path = tmp_path / 'block_following_comments.yaml'
    fields = 'unknown:' + value + '# 保留时限说明\nmax_wait: "5s"\n'
    if layout == 'plain':
        common = ''.join('    ' + line for line in fields.splitlines(keepends=True))
    elif layout == 'merge':
        common = '    <<:\n' + ''.join(
            '      ' + line for line in fields.splitlines(keepends=True))
    elif layout == 'nested':
        common = '    <<:\n      <<:\n' + ''.join(
            '        ' + line for line in fields.splitlines(keepends=True))
    else:
        common = '    <<:\n      -\n' + ''.join(
            '        ' + line for line in fields.splitlines(keepends=True))
        common += '      - max_wait: "9s" # 非首来源说明\n        check_interval: "1s"\n'
    source = 'monitor:\n  target: ok.exe\n  common:\n' + common
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    changes = (Change(('monitor', 'common', 'unknown'), before, None, 'delete'),)
    if confirmed_candidate:
        candidate = analyze_config(
            document.tree, config_dir=tmp_path, defaults=get_default_config())
        assert any(change.path == ('monitor', 'common', 'unknown')
                   and change.operation == 'delete' for change in candidate.changes)
        assert not any(change.path == ('monitor', 'common', 'max_wait')
                       for change in candidate.changes)
        changes = candidate.changes
    patched = patch_document(document, changes)
    assert path.read_text(encoding='utf-8') == source
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '5s'
        assert type(common['max_wait']) is type(document.tree['monitor']['common']['max_wait'])
        if layout == 'multi-source':
            assert common['check_interval'] == '1s'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留时限说明') == 1
    for marker in ('# 删除块起始说明', '# 删除块内说明', '# 删除块尾说明', '# 非首来源说明'):
        assert marker not in text
    assert 'max_wait: "5s"' in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('value', [
    '\n  child: hidden # 运行专属说明\n  # 运行块内说明\n',
    '\n  - hidden # 运行专属说明\n  # 运行块内说明\n',
    ' | # 运行专属说明\n  hidden\n',
    ' > # 运行专属说明\n  hidden\n',
], ids=['mapping', 'sequence', 'literal', 'folded'])
@pytest.mark.parametrize('layout', ['plain', 'merge', 'nested'])
def test_runtime_block_keeps_following_settings_comments(tmp_path, value, layout):
    path = tmp_path / 'block_runtime_comments.yaml'
    fields = '_runtime:' + value + '# 保留设置说明\nmonitor:\n  target: "ok.exe"\n'
    if layout == 'plain':
        source = fields
    elif layout == 'merge':
        source = '<<:\n' + ''.join(
            '  ' + line for line in fields.splitlines(keepends=True))
    else:
        source = '<<:\n  <<:\n' + ''.join(
            '    ' + line for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(document, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (saved.tree, reloaded):
        assert '_runtime' not in tree
        assert tree['monitor']['target'] == 'ok.exe'
        assert type(tree['monitor']['target']) is type(document.tree['monitor']['target'])
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留设置说明') == 1
    for removed in ('_runtime', 'hidden', '# 运行专属说明', '# 运行块内说明'):
        assert removed not in text
    assert 'target: "ok.exe"' in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('value', [
    '\n  child: remove # 公共删除专属说明\n',
    '\n  - remove # 公共删除专属说明\n',
    ' | # 公共删除专属说明\n  remove\n',
    ' > # 公共删除专属说明\n  remove\n',
], ids=['mapping', 'sequence', 'literal', 'folded'])
@pytest.mark.parametrize('override', ['', '    max_wait: "7s" # 本地时限说明\n'])
def test_block_following_comment_respects_local_and_public_source(tmp_path, value, override):
    path = tmp_path / 'block_public_comments.yaml'
    fields = 'unknown:' + value + '# 公共时限前置说明\nmax_wait: "5s"\n'
    source = (
        'shared: &base\n' + ''.join(
            '  ' + line for line in fields.splitlines(keepends=True))
        + 'other: *base\nmonitor:\n  target: ok.exe\n  common:\n    <<: *base\n'
        + override + 'untouched:\n  <<: {value: "keep"}\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    before = document.tree['monitor']['common']['unknown']
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), before, None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        assert 'unknown' not in tree['monitor']['common']
        assert tree['monitor']['common']['max_wait'] == ('7s' if override else '5s')
        assert tree['shared']['unknown'] == before
        assert tree['shared']['max_wait'] == '5s'
        assert tree['other'] is tree['shared']
        assert tree['untouched'].merge
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 公共时限前置说明') == (1 if override else 2)
    assert text.count('# 公共删除专属说明') == 1
    if override:
        assert text.count('# 本地时限说明') == 1
    assert document.tree['monitor']['common']['unknown'] == before
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('value', [
    '\n  child: remove # 删除块内说明\n',
    '\n  - remove # 删除块内说明\n',
    ' | # 删除块内说明\n  remove\n',
    ' > # 删除块内说明\n  remove\n',
], ids=['mapping', 'sequence', 'literal', 'folded'])
def test_deleted_block_keeps_inline_source_tail_comment(tmp_path, value):
    path = tmp_path / 'block_source_tail.yaml'
    fields = 'max_wait: "5s"\nunknown:' + value + '# 保留来源末尾说明\n'
    source = 'monitor:\n  target: ok.exe\n  common:\n    <<:\n' + ''.join(
        '      ' + line for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'),
               document.tree['monitor']['common']['unknown'], None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    assert saved.tree['monitor']['common'] == {'max_wait': '5s'}
    assert read_document(destination).tree == saved.tree
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留来源末尾说明') == 1
    assert '# 删除块内说明' not in text
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('merged, marker', [
    ('    <<:\n      unknown: remove\n      # 保留时限前置说明\n'
     '      max_wait: "5s"\n', '# 保留时限前置说明'),
    ('    <<:\n      unknown: remove # 删除专属说明\n'
     '      # 保留时限前置说明\n      max_wait: "5s"\n', '# 保留时限前置说明'),
    ('    <<:\n      <<:\n        unknown: remove # 删除专属说明\n'
     '        # 保留时限前置说明\n        max_wait: "5s"\n', '# 保留时限前置说明'),
    ('    <<:\n      - unknown: remove # 删除专属说明\n'
     '        # 保留时限前置说明\n        max_wait: "5s"\n'
     '      - max_wait: "9s" # 非首来源说明\n        check_interval: "1s"\n',
     '# 保留时限前置说明'),
    ('    <<:\n      max_wait: "5s"\n      unknown: remove # 删除专属说明\n'
     '      # 保留来源末尾说明\n', '# 保留来源末尾说明'),
], ids=['standalone', 'after-eol', 'nested', 'multi-source', 'source-tail'])
@pytest.mark.parametrize('confirmed_candidate', [False, True], ids=['delete', 'candidate'])
def test_delete_merge_keeps_following_standalone_comments_after_round_trip(
        tmp_path, merged, marker, confirmed_candidate):
    path = tmp_path / 'following_comments.yaml'
    source = 'monitor:\n  target: ok.exe\n  common:\n' + merged
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    changes = (Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete'),)
    if confirmed_candidate:
        candidate = analyze_config(
            document.tree, config_dir=tmp_path, defaults=get_default_config())
        assert any(change.path == ('monitor', 'common', 'unknown')
                   and change.operation == 'delete' for change in candidate.changes)
        assert not any(change.path == ('monitor', 'common', 'max_wait')
                       for change in candidate.changes)
        changes = candidate.changes
    patched = patch_document(document, changes)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '5s'
        assert type(common['max_wait']) is type(document.tree['monitor']['common']['max_wait'])
        if 'check_interval:' in merged:
            assert common['check_interval'] == '1s'
    text = destination.read_text(encoding='utf-8')
    assert text.count(marker) == 1
    assert '# 删除专属说明' not in text
    assert '# 非首来源说明' not in text
    assert 'max_wait: "5s"' in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('override', ['', '    max_wait: "7s" # 本地时限说明\n'])
def test_delete_merge_following_comment_respects_local_and_public_source(tmp_path, override):
    path = tmp_path / 'following_public_comments.yaml'
    source = (
        'shared: &base\n  unknown: remove # 公共删除专属说明\n'
        '  # 公共时限前置说明\n  max_wait: "5s"\nother: *base\n'
        'monitor:\n  target: ok.exe\n  common:\n    <<: *base\n' + override)
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    assert 'unknown' not in reloaded['monitor']['common']
    assert reloaded['monitor']['common']['max_wait'] == ('7s' if override else '5s')
    assert reloaded['shared']['unknown'] == 'remove'
    assert reloaded['shared']['max_wait'] == '5s'
    assert reloaded['other'] is reloaded['shared']
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 公共时限前置说明') == (1 if override else 2)
    assert text.count('# 公共删除专属说明') == 1
    if override:
        assert text.count('# 本地时限说明') == 1
    assert document.tree['monitor']['common']['unknown'] == 'remove'
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('merged', [
    '<<:\n  _runtime: {secret: hidden} # 运行专属说明\n'
    '  # 保留设置前置说明\n  retained: "keep"\n',
    '<<:\n  <<:\n    _runtime: {secret: hidden} # 运行专属说明\n'
    '    # 保留设置前置说明\n    retained: "keep"\n',
], ids=['single-source', 'nested'])
def test_runtime_merge_keeps_following_standalone_comment_after_round_trip(tmp_path, merged):
    path = tmp_path / 'following_runtime_comments.yaml'
    source = merged + 'monitor: {target: ok.exe}\n'
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(document, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    assert '_runtime' not in saved.tree
    assert '_runtime' not in reloaded
    assert saved.tree['retained'] == reloaded['retained'] == 'keep'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留设置前置说明') == 1
    assert '# 运行专属说明' not in text
    assert 'hidden' not in text
    assert 'retained: "keep"' in text
    assert document.tree['_runtime'] == {'secret': 'hidden'}
    assert path.read_text(encoding='utf-8') == source


def test_delete_shared_target_keeps_following_field_and_row_comments(tmp_path):
    path = tmp_path / 'following_shared_target.yaml'
    source = (
        'shared: &row\n  # 保留共享行起始说明\n  <<: # 保留共享合并组说明\n'
        '    provider: window\n    out: preview # 输出专属说明\n'
        '    # 保留目标前置说明\n    target: "keep.exe"\n'
        'push:\n  screenshot:\n    targets: [*row]\nexternal_ref: *row\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    patched = patch_document(document, (
        Change(('push', 'screenshot', 'targets', 0, 'out'), 'preview', None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        assert 'out' not in tree['push']['screenshot']['targets'][0]
        assert tree['push']['screenshot']['targets'][0]['target'] == 'keep.exe'
        assert tree['shared']['out'] == 'preview'
        assert tree['external_ref'] is tree['shared']
    text = destination.read_text(encoding='utf-8')
    for marker in ('# 保留共享行起始说明', '# 保留共享合并组说明', '# 保留目标前置说明'):
        assert text.count(marker) == 2
    assert text.count('# 输出专属说明') == 1
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('merged, marker', [
    ('    <<: {unknown: remove, max_wait: "5s"}\n'
     '    unknown: local # 删除专属说明\n    # 本地末尾说明\n', '# 本地末尾说明'),
    ('    <<:\n      unknown: remove\n      obsolete: remove # 删除专属说明\n'
     '      # 保留连续删除后的时限说明\n      max_wait: "5s"\n',
     '# 保留连续删除后的时限说明'),
], ids=['local-tail', 'consecutive-deletes'])
def test_confirmed_merge_deletes_keep_local_tail_and_following_comments(
        tmp_path, merged, marker):
    path = tmp_path / 'local_sequential_comments.yaml'
    source = 'monitor:\n  target: ok.exe\n  common:\n' + merged
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    candidate = analyze_config(
        document.tree, config_dir=tmp_path, defaults=get_default_config())
    patched = patch_document(document, candidate.changes)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        assert 'unknown' not in tree['monitor']['common']
        assert 'obsolete' not in tree['monitor']['common']
        assert tree['monitor']['common']['max_wait'] == '5s'
    text = destination.read_text(encoding='utf-8')
    assert text.count(marker) == 1
    assert '# 删除专属说明' not in text
    assert document.tree['monitor']['common']['unknown'] in ('remove', 'local')
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('replacement', [False, True], ids=['plain-document', 'plain-patch'])
def test_delete_plain_mapping_keeps_existing_save_behavior(tmp_path, replacement):
    path = tmp_path / 'plain_delete.yaml'
    path.write_text('monitor: {target: ok.exe}\n', encoding='utf-8')
    document = read_document(path)
    common = {'unknown': 'remove', 'max_wait': '5s'}
    delete = Change(('monitor', 'common', 'unknown'), 'remove', None, 'delete')
    if replacement:
        changes = (Change(('monitor', 'common'), None, common, 'set'), delete)
    else:
        document = ConfigDocument(
            {'monitor': {'target': 'ok.exe', 'common': common}}, path, document.fingerprint)
        changes = (delete,)
    patched = patch_document(document, changes)
    destination = tmp_path / 'saved.yaml'
    save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    assert reloaded['monitor']['common'] == {'max_wait': '5s'}
    assert common == {'unknown': 'remove', 'max_wait': '5s'}
    assert path.read_text(encoding='utf-8') == 'monitor: {target: ok.exe}\n'


def test_save_as_and_continuous_save_refresh_fingerprint(source_path, tmp_path):
    document = read_document(source_path)
    destination = tmp_path / '另存 中文.yaml'
    destination.write_bytes(b'old: true\n')
    expected = hashlib.sha256(destination.read_bytes()).hexdigest()
    saved = save_document(document, destination, expected_fingerprint=expected)
    patched = patch_document(saved, (
        Change(('monitor', 'target'), '程序.exe', 'again.exe', 'set'),
    ))
    again = save_document(patched, destination, expected_fingerprint=saved.fingerprint)

    assert saved.fingerprint != again.fingerprint
    assert again.path == destination
    assert again.fingerprint == hashlib.sha256(destination.read_bytes()).hexdigest()
    assert source_path.read_text(encoding='utf-8') == SOURCE
    with pytest.raises(ConfigConflictError):
        save_document(patched, destination, expected_fingerprint=saved.fingerprint)


def test_low_level_save_does_not_normalize_destination(tmp_path):
    path = tmp_path / 'a.YAML'
    saved = save_document(new_document(), path, expected_fingerprint=None)
    assert saved.path == path
    assert path.exists()
    assert not (tmp_path / 'a.YAML.yaml').exists()


@pytest.mark.parametrize('name, final', [
    ('a', 'a.yaml'), ('a.txt', 'a.txt.yaml'), ('a.yaml', 'a.yaml'),
    ('a.yml', 'a.yml'), ('a.YAML', 'a.YAML.yaml'), ('a.YmL', 'a.YmL.yaml'),
    ('中文 配置', '中文 配置.yaml'),
])
def test_normalize_config_path_keeps_cli_case_sensitive_suffix(tmp_path, name, final):
    normalized = normalize_config_path(Path(name), program_dir=tmp_path)
    assert normalized == tmp_path / final
    assert normalize_config_path(normalized, program_dir=tmp_path) == normalized


@pytest.mark.parametrize('source', [
    '', '# 只有注释\n', 'null\n', '[]\n', 'private-secret: [\n',
    'monitor: one\nmonitor: two\n',
])
def test_invalid_yaml_or_empty_root_returns_safe_read_error(tmp_path, source):
    path = tmp_path / 'invalid.yaml'
    path.write_text(source, encoding='utf-8')
    original = path.read_bytes()
    with pytest.raises(ConfigReadError) as error:
        read_document(path)
    assert 'private-secret' not in str(error.value)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_missing_read_never_creates_document(tmp_path):
    path = tmp_path / 'missing.yaml'
    with pytest.raises(ConfigReadError):
        read_document(path)
    assert list(tmp_path.iterdir()) == []


def test_v4_compatible_scalars_are_read_without_write(tmp_path):
    path = tmp_path / 'scalars.yaml'
    source = (
        'monitor:\n  target: ok.exe\npush:\n  screenshot:\n'
        '    targets:\n      - {provider: window, target: App@{version}}\n'
        '    image_host:\n      - {provider: catbox, token: ${TOKEN}}\n'
    )
    path.write_text(source, encoding='utf-8')
    tree = read_document(path).tree
    assert tree['push']['screenshot']['targets'][0]['target'] == 'App@{version}'
    assert tree['push']['screenshot']['image_host'][0]['token'] == '${TOKEN}'
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('location', ['file', 'parent'])
def test_reparse_point_rejected(source_path, monkeypatch, location):
    checked = source_path if location == 'file' else source_path.parent
    original_lstat = Path.lstat

    def tagged_lstat(path):
        if path == checked:
            return SimpleNamespace(
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
                st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT,
                st_mode=stat.S_IFDIR if location == 'parent' else stat.S_IFREG)
        return original_lstat(path)

    monkeypatch.setattr(Path, 'lstat', tagged_lstat)
    with pytest.raises(ConfigReadError):
        read_document(source_path)
    with pytest.raises(ConfigSaveError):
        save_document(new_document(), source_path, expected_fingerprint=None)
    assert source_path.read_text(encoding='utf-8') == SOURCE


def test_real_junction_parent_rejected(tmp_path):
    from tests.test_screenshot_winfs import make_junction

    actual = tmp_path / 'actual'
    actual.mkdir()
    source = actual / 'original.yaml'
    source.write_text(SOURCE, encoding='utf-8')
    link = tmp_path / 'junction'
    make_junction(link, actual)
    try:
        assert link.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        assert link.is_dir()
        with pytest.raises(ConfigReadError):
            read_document(link / source.name)
        with pytest.raises(ConfigSaveError):
            save_document(new_document(), link / 'new.yaml', expected_fingerprint=None)
        assert list(actual.iterdir()) == [source]
        assert source.read_text(encoding='utf-8') == SOURCE
    finally:
        os.rmdir(link)


@pytest.mark.parametrize('reorder', [False, True], ids=['one-row', 'reordered-shared'])
@pytest.mark.parametrize('row_start', ['', '  # 保留行起始说明\n'])
def test_plain_list_replacement_delete_keeps_commented_rows(tmp_path, reorder, row_start):
    path = tmp_path / 'plain_owner_list.yaml'
    source = (
        'shared: &row\n' + row_start
        + '  provider: window\n  out: preview # 删除输出说明\n'
        '  # 保留目标说明\n  target: "keep.exe"\n'
        '  advanced: {custom: keep}\n'
        'other: &other {provider: window, target: "other.exe"}\n'
        'monitor: {target: ok.exe}\npush:\n  screenshot:\n'
        '    targets: &targets ' + ('[*other, *other, *row]' if reorder else '[*row]')
        + '\nexternal_targets: *targets\nexternal_ref: *row\nexternal_other: *other\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    before = document.tree['push']['screenshot']['targets']
    after = list(reversed(before)) if reorder else [copy.deepcopy(before[0])]
    rebuilt = patch_document(document, (
        Change(('push', 'screenshot', 'targets'), before, after, 'set'),
    ))
    assert type(rebuilt.tree['push']['screenshot']['targets']) is list
    patched = patch_document(rebuilt, (
        Change(('push', 'screenshot', 'targets', 0, 'out'), 'preview', None, 'delete'),
    ))
    assert path.read_text(encoding='utf-8') == source
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        rows = tree['push']['screenshot']['targets']
        assert 'out' not in rows[0]
        assert rows[0]['target'] == 'keep.exe'
        assert rows[0]['advanced'] == {'custom': 'keep'}
        assert rows[0] is not tree['shared']
        assert tree['shared']['out'] == 'preview'
        assert tree['external_ref'] is tree['shared']
        assert tree['external_targets'][-1] is tree['shared']
        assert tree['external_other'] is tree['other']
        if reorder:
            assert rows[1] is rows[2]
            assert rows[1]['target'] == 'other.exe'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留目标说明') == 2
    assert text.count('# 删除输出说明') == 1
    assert text.count('target: "keep.exe"') == 2
    if row_start:
        assert text.count('# 保留行起始说明') == 2
    assert before[-1]['out'] == after[0]['out'] == 'preview'
    assert rebuilt.tree['push']['screenshot']['targets'][0]['out'] == 'preview'
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('root_owner', [False, True], ids=['replacement', 'plain-root'])
@pytest.mark.parametrize('row_start', ['', '  # 保留行起始说明\n'])
def test_plain_dict_owner_delete_keeps_commented_mapping(tmp_path, root_owner, row_start):
    path = tmp_path / 'plain_owner_dict.yaml'
    source = (
        'shared: &row\n' + row_start
        + '  out: preview # 删除输出说明\n  # 保留目标说明\n'
        '  target: "keep.exe"\n  advanced: {custom: keep}\nmonitor: {target: ok.exe}\n')
    path.write_text(source, encoding='utf-8')
    original = read_document(path)
    row = copy.deepcopy(original.tree['shared'])
    owner = {'row': row, 'mirror': row}
    if root_owner:
        document = ConfigDocument(owner, path, original.fingerprint)
        field_path = ('row', 'out')
    else:
        document = patch_document(original, (Change(('wrapper',), None, owner, 'set'),))
        assert type(document.tree['wrapper']) is dict
        field_path = ('wrapper', 'row', 'out')
    patched = patch_document(document, (Change(field_path, 'preview', None, 'delete'),))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        container = tree if root_owner else tree['wrapper']
        assert 'out' not in container['row']
        assert container['row']['target'] == 'keep.exe'
        assert container['row']['advanced'] == {'custom': 'keep'}
        assert container['mirror']['out'] == 'preview'
        assert container['row'] is not container['mirror']
    text = destination.read_text(encoding='utf-8')
    copies = 2 if root_owner else 3
    assert text.count('# 保留目标说明') == copies
    assert text.count('# 删除输出说明') == copies - 1
    assert text.count('target: "keep.exe"') == copies
    if row_start:
        assert text.count('# 保留行起始说明') == copies
    assert owner['row'] is owner['mirror']
    assert owner['row']['out'] == 'preview'
    assert original.tree['shared']['out'] == 'preview'
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))
    assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('value', [
    '\n  child: remove # 删除块内说明\n',
    '\n  - remove # 删除块内说明\n',
    ' | # 删除块内说明\n  remove\n',
    ' > # 删除块内说明\n  remove\n',
], ids=['mapping', 'sequence', 'literal', 'folded'])
def test_consecutive_candidate_deletes_keep_block_following_comment(tmp_path, value):
    path = tmp_path / 'consecutive_block_comments.yaml'
    fields = (
        'unknown: remove\nobsolete:' + value
        + '# 保留连续块式说明\nmax_wait: "5s"\n')
    source = 'monitor:\n  target: ok.exe\n  common:\n    <<:\n' + ''.join(
        '      ' + line for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    candidate = analyze_config(
        document.tree, config_dir=tmp_path, defaults=get_default_config())
    for field in ('unknown', 'obsolete'):
        assert any(change.path == ('monitor', 'common', field)
                   and change.operation == 'delete' for change in candidate.changes)
    patched = patch_document(document, candidate.changes)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert 'obsolete' not in common
        assert common['max_wait'] == '5s'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留连续块式说明') == 1
    assert '# 删除块内说明' not in text
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('multi_source', [False, True])
@pytest.mark.parametrize('row_eol', ['', ' # 保留公共行尾说明'])
@pytest.mark.parametrize('deleted', [False, True])
def test_saved_return_tree_keeps_comments_across_repeated_edits(
        tmp_path, monkeypatch, multi_source, row_eol, deleted):
    path = tmp_path / 'shared_source.yaml'
    fields = 'provider: window\ntarget: "keep.exe" # 保留目标说明\nout: preview\n'
    merged = ''.join('    ' + line for line in fields.splitlines(keepends=True))
    if multi_source:
        merged = '    -\n' + ''.join(
            '      ' + line for line in fields.splitlines(keepends=True))
        merged += '    - advanced: {custom: keep}\n'
    source = (
        'shared: &row' + row_eol + '\n  # 保留行起始说明\n'
        '  <<: # 保留合并组说明\n' + merged
        + 'monitor: {target: "ok.exe"}\npush:\n  screenshot:\n'
        '    targets: &targets [*row, *row]\n'
        'external_ref: *row\nexternal_targets: *targets\n')
    path.write_text(source, encoding='utf-8')
    original = read_document(path)
    draft = original
    if deleted:
        draft = patch_document(draft, (
            Change(('push', 'screenshot', 'targets', 0, 'out'), 'preview', None, 'delete'),
        ))
    destination = tmp_path / '连续 保存.yaml'
    saved = save_document(draft, destination, expected_fingerprint=None)

    def forbidden_read(*args, **kwargs):
        pytest.fail('保存返回树消费链不得重新读取配置文档')

    monkeypatch.setattr('modules.config_document.read_document', forbidden_read)
    baseline = destination.read_text(encoding='utf-8')
    for marker in ('# 保留行起始说明', '# 保留合并组说明', '# 保留目标说明', row_eol.strip()):
        if marker:
            assert baseline.count(marker) == (3 if deleted else 1)
    for number in range(5):
        previous = saved
        target = f'again-{number}.exe'
        edited = patch_document(saved, (
            Change(('monitor', 'target'), saved.tree['monitor']['target'], target, 'set'),
        ))
        saved = save_document(edited, destination, expected_fingerprint=previous.fingerprint)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            reloaded = read_document(destination)
        for tree in (saved.tree, reloaded.tree):
            rows = tree['push']['screenshot']['targets']
            assert tree['monitor']['target'] == target
            assert type(tree['monitor']['target']) is type(original.tree['monitor']['target'])
            assert tree['external_ref'] is tree['shared']
            assert tree['external_targets'][0] is tree['external_targets'][1] is tree['shared']
            assert tree['shared']['out'] == 'preview'
            assert ('out' not in rows[0]) == deleted
            assert (rows[0] is tree['shared']) == (not deleted)
            assert rows[0]['target'] == 'keep.exe'
            assert type(rows[0]['target']) is type(original.tree['shared']['target'])
            assert rows[1]['out'] == 'preview'
            assert (rows[1] is tree['shared']) == (not deleted)
            if multi_source:
                assert rows[0]['advanced'] == rows[1]['advanced'] == {'custom': 'keep'}
        text = destination.read_text(encoding='utf-8')
        for marker in ('# 保留行起始说明', '# 保留合并组说明', '# 保留目标说明', row_eol.strip()):
            if marker:
                assert text.count(marker) == (3 if deleted else 1), (number, marker)
        assert f'target: "{target}"' in text
        assert 'target: "keep.exe"' in text
        assert saved.path == destination
        assert saved.fingerprint == reloaded.fingerprint
        assert saved.fingerprint == hashlib.sha256(destination.read_bytes()).hexdigest()
        assert saved.fingerprint != previous.fingerprint
        assert previous.tree['monitor']['target'] != target
        assert path.read_text(encoding='utf-8') == source
        assert not list(tmp_path.glob('*.tmp'))
        assert not any(isinstance(item.message, ReusedAnchorWarning) for item in caught)


@pytest.mark.parametrize('value, layout, confirmed_candidate', [
    ('\n  <<: {inherited: hidden}\n  child: remove # 删除块内说明\n'
     '  # 删除块尾说明\n', 'plain', False),
    ('\n  <<: {inherited: hidden}\n  child: remove # 删除块内说明\n'
     '  # 删除块尾说明\n', 'merge', True),
    ('\n  - <<: {inherited: hidden}\n    child: remove # 删除块内说明\n'
     '    # 删除块尾说明\n', 'plain', True),
    ('\n  - <<: {inherited: hidden}\n    child: remove # 删除块内说明\n'
     '    # 删除块尾说明\n', 'public', False),
    ('\n  <<: {inherited: hidden}\n  child: remove # 删除块内说明\n'
     '  # 删除块尾说明\n', 'public-override', False),
    ('\n  <<:\n    <<: {inherited: hidden}\n'
     '    child: remove # 删除块内说明\n', 'merge', False),
    ('\n  child: remove # 删除块内说明\n'
     '  <<:\n    inherited: hidden # 删除块尾说明\n', 'plain', False),
], ids=['mapping-delete', 'mapping-merge-candidate', 'sequence-candidate',
        'sequence-public', 'mapping-public-override', 'merge-only', 'merge-last'])
def test_delete_merged_block_keeps_physical_tail_comments(
        tmp_path, value, layout, confirmed_candidate):
    path = tmp_path / 'merged_block_tail.yaml'
    fields = 'unknown:' + value + '# max_wait 的等待时限说明\nmax_wait: "5s"\n'
    public = layout.startswith('public')
    override = layout == 'public-override'
    if public:
        source = 'shared: &base\n' + ''.join(
            '  ' + line for line in fields.splitlines(keepends=True))
        source += 'other: *base\nmonitor:\n  target: ok.exe\n  common:\n    <<: *base\n'
        if override:
            source += '    max_wait: "7s" # 本地时限说明\n'
    else:
        source = 'monitor:\n  target: ok.exe\n  common:\n'
        if layout == 'merge':
            source += '    <<:\n'
        source += ''.join(('      ' if layout == 'merge' else '    ') + line
                          for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    changes = (Change(('monitor', 'common', 'unknown'), before, None, 'delete'),)
    if confirmed_candidate:
        candidate = analyze_config(
            document.tree, config_dir=tmp_path, defaults=get_default_config())
        assert any(change.path == ('monitor', 'common', 'unknown')
                   and change.operation == 'delete' for change in candidate.changes)
        assert not any(change.path == ('monitor', 'common', 'max_wait')
                       for change in candidate.changes)
        changes = candidate.changes
    patched = patch_document(document, changes)
    draft = copy.deepcopy(patched.tree)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination)

    for tree in (patched.tree, saved.tree, reloaded.tree):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert 'inherited' not in common
        assert common['max_wait'] == ('7s' if override else '5s')
        assert type(common['max_wait']) is type(document.tree['monitor']['common']['max_wait'])
        if public:
            assert tree['shared']['unknown'] == before
            assert tree['shared']['max_wait'] == '5s'
            assert tree['other'] is tree['shared']
    text = destination.read_text(encoding='utf-8')
    assert text.count('# max_wait 的等待时限说明') == (2 if public and not override else 1)
    for marker in ('# 删除块内说明', '# 删除块尾说明'):
        assert text.count(marker) == int(public and marker in source)
    assert 'max_wait: "7s"' in text if override else 'max_wait: "5s"' in text
    if override:
        assert text.count('# 本地时限说明') == 1
    assert document.tree == original
    assert patched.tree == draft
    assert path.read_text(encoding='utf-8') == source
    assert saved.fingerprint == reloaded.fingerprint
    again = save_document(saved, destination, expected_fingerprint=saved.fingerprint)
    assert read_document(destination).tree == again.tree
    assert destination.read_text(encoding='utf-8') == text
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('value, merged', [
    ('\n  <<: {inherited: hidden}\n  child: remove # 删除块内说明\n', False),
    ('\n  - <<: {inherited: hidden}\n    child: remove # 删除块内说明\n', True),
    ('\n  <<:\n    <<: {inherited: hidden}\n'
     '    child: remove # 删除块内说明\n', False),
], ids=['mapping', 'sequence-outer-merge', 'merge-only'])
def test_runtime_merged_block_keeps_physical_tail_comments(tmp_path, value, merged):
    path = tmp_path / 'runtime_merged_tail.yaml'
    fields = '_runtime:' + value + '# monitor 的设置说明\nmonitor:\n  target: "ok.exe"\n'
    source = fields
    if merged:
        source = '<<:\n' + ''.join(
            '  ' + line for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(document, destination, expected_fingerprint=None)
    reloaded = read_document(destination)

    for tree in (saved.tree, reloaded.tree):
        assert '_runtime' not in tree
        assert tree['monitor']['target'] == 'ok.exe'
        assert type(tree['monitor']['target']) is type(document.tree['monitor']['target'])
    text = destination.read_text(encoding='utf-8')
    assert text.count('# monitor 的设置说明') == 1
    for removed in ('_runtime', 'inherited', 'hidden', 'remove', '# 删除块内说明'):
        assert removed not in text
    assert 'target: "ok.exe"' in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert saved.fingerprint == reloaded.fingerprint
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('value, layout, confirmed_candidate, saved_input', [
    (' remove # 删除专属说明\n', 'plain', False, False),
    (' remove\n', 'merge', True, True),
    (' {child: remove} # 删除专属说明\n', 'plain', True, False),
    (' [remove] # 删除专属说明\n', 'merge', False, True),
    (' {child:\n      remove} # 删除专属说明\n', 'plain', False, False),
    (' [\n    remove] # 删除专属说明\n', 'public', False, True),
    (' remove # 删除专属说明\n', 'public-override', False, False),
], ids=['scalar-delete', 'standalone-merge-saved-candidate', 'flow-map-candidate',
        'flow-list-merge-saved', 'multiline-flow-map', 'multiline-flow-public-saved',
        'scalar-public-override'])
def test_delete_finished_value_keeps_deeper_following_comments(
        tmp_path, monkeypatch, value, layout, confirmed_candidate, saved_input):
    path = tmp_path / 'deeper_following_comments.yaml'
    fields = 'unknown:' + value + '  # max_wait 的等待时限说明\nmax_wait: "5s"\n'
    public = layout.startswith('public')
    override = layout == 'public-override'
    if public:
        source = 'shared: &base\n' + ''.join(
            '  ' + line for line in fields.splitlines(keepends=True))
        source += 'other: *base\nmonitor:\n  target: "ok.exe"\n  common:\n    <<: *base\n'
        if override:
            source += '    max_wait: "7s" # 本地时限说明\n'
    else:
        source = 'monitor:\n  target: "ok.exe"\n  common:\n'
        if layout == 'merge':
            source += '    <<:\n'
        source += ''.join(('      ' if layout == 'merge' else '    ') + line
                          for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    original = read_document(path)
    original_tree = copy.deepcopy(original.tree)
    document = original
    if saved_input:
        document = save_document(original, tmp_path / 'prepared.yaml', expected_fingerprint=None)

    def forbidden_read(*args, **kwargs):
        pytest.fail('保存返回树消费链不得重新读取配置文档')

    monkeypatch.setattr('modules.config_document.read_document', forbidden_read)
    before = document.tree['monitor']['common']['unknown']
    changes = (Change(('monitor', 'common', 'unknown'), before, None, 'delete'),)
    if confirmed_candidate:
        candidate = analyze_config(
            document.tree, config_dir=tmp_path, defaults=get_default_config())
        assert any(change.path == ('monitor', 'common', 'unknown')
                   and change.operation == 'delete' for change in candidate.changes)
        assert not any(change.path == ('monitor', 'common', 'max_wait')
                       for change in candidate.changes)
        changes = candidate.changes
    patched = patch_document(document, changes)
    draft = copy.deepcopy(patched.tree)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)

    for number in range(4):
        reloaded = read_document(destination)
        for tree in (saved.tree, reloaded.tree):
            common = tree['monitor']['common']
            assert 'unknown' not in common
            assert common['max_wait'] == ('7s' if override else '5s')
            assert type(common['max_wait']) is type(original.tree['monitor']['common']['max_wait'])
            assert type(tree['monitor']['target']) is type(original.tree['monitor']['target'])
            if public:
                assert tree['shared']['unknown'] == before
                assert tree['shared']['max_wait'] == '5s'
                assert tree['other'] is tree['shared']
        text = destination.read_text(encoding='utf-8')
        assert text.count('# max_wait 的等待时限说明') == (2 if public and not override else 1)
        assert text.count('# 删除专属说明') == int(public and '# 删除专属说明' in source)
        assert 'max_wait: "7s"' in text if override else 'max_wait: "5s"' in text
        if override:
            assert text.count('# 本地时限说明') == 1
        assert saved.fingerprint == reloaded.fingerprint
        assert saved.fingerprint == hashlib.sha256(destination.read_bytes()).hexdigest()
        previous = saved
        target = f'again-{number}.exe'
        edited = patch_document(saved, (
            Change(('monitor', 'target'), saved.tree['monitor']['target'], target, 'set'),
        ))
        saved = save_document(edited, destination, expected_fingerprint=previous.fingerprint)
        assert saved.tree['monitor']['target'] == target
        assert previous.tree['monitor']['target'] != target
        assert saved.fingerprint != previous.fingerprint
    final_text = destination.read_text(encoding='utf-8')
    assert final_text.count('# max_wait 的等待时限说明') == (2 if public and not override else 1)
    assert final_text.count('# 删除专属说明') == int(public and '# 删除专属说明' in source)
    assert read_document(destination).tree == saved.tree
    assert original.tree == original_tree
    assert patched.tree == draft
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('value, merged', [
    (' hidden # 运行专属说明\n', False),
    (' {child: hidden} # 运行专属说明\n', False),
    (' [hidden] # 运行专属说明\n', True),
], ids=['scalar', 'flow-map', 'flow-list-outer-merge'])
def test_runtime_finished_value_keeps_deeper_following_comments(
        tmp_path, monkeypatch, value, merged):
    path = tmp_path / 'deeper_runtime_comments.yaml'
    fields = '_runtime:' + value + '  # monitor 的设置说明\nmonitor:\n  target: "ok.exe"\n'
    source = fields
    if merged:
        source = '<<:\n' + ''.join(
            '  ' + line for line in fields.splitlines(keepends=True))
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)

    def forbidden_read(*args, **kwargs):
        pytest.fail('保存返回树消费链不得重新读取配置文档')

    monkeypatch.setattr('modules.config_document.read_document', forbidden_read)
    destination = tmp_path / 'saved.yaml'
    saved = save_document(document, destination, expected_fingerprint=None)

    for number in range(4):
        reloaded = read_document(destination)
        for tree in (saved.tree, reloaded.tree):
            assert '_runtime' not in tree
            assert type(tree['monitor']['target']) is type(document.tree['monitor']['target'])
        text = destination.read_text(encoding='utf-8')
        assert text.count('# monitor 的设置说明') == 1
        for removed in ('_runtime', 'hidden', '# 运行专属说明'):
            assert removed not in text
        assert saved.fingerprint == reloaded.fingerprint
        previous = saved
        target = f'again-{number}.exe'
        edited = patch_document(saved, (
            Change(('monitor', 'target'), saved.tree['monitor']['target'], target, 'set'),
        ))
        saved = save_document(edited, destination, expected_fingerprint=previous.fingerprint)
        assert saved.tree['monitor']['target'] == target
        assert previous.tree['monitor']['target'] != target
        assert saved.fingerprint != previous.fingerprint
    final_text = destination.read_text(encoding='utf-8')
    assert final_text.count('# monitor 的设置说明') == 1
    assert '# 运行专属说明' not in final_text
    assert '_runtime' not in saved.tree
    assert read_document(destination).tree == saved.tree
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert not list(tmp_path.glob('*.tmp'))


def _marker_line(text, marker, start=0):
    lines = text.splitlines()
    for index in range(start, len(lines)):
        if marker in lines[index]:
            return index
    raise AssertionError(f'缺少标记 {marker!r}')


def _assert_comment_in_group(text, comment, group, field):
    comment_line = _marker_line(text, comment)
    assert _marker_line(text, group) < comment_line, text
    assert _marker_line(text, field, start=comment_line + 1) > comment_line, text


@pytest.mark.parametrize('merged', [
    '    <<: [{max_wait: "5s"} # 保留说明\n    ]\n'
    '    unknown: remove # 删除说明\n',
    '    <<: [{max_wait: "5s"}\n      # 保留说明\n    ]\n'
    '    unknown: remove # 删除说明\n',
    '    <<: [{unknown: remove, max_wait: "5s"}\n      # 保留说明\n    ]\n',
], ids=['item-eol', 'sequence-tail', 'inherited-tail'])
def test_delete_merge_flow_source_sequence_keeps_surviving_comments(tmp_path, merged):
    path = tmp_path / 'flow_source_sequence.yaml'
    source = 'monitor:\n  target: ok.exe\n  common:\n' + merged
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), before, None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '5s'
        assert type(common['max_wait']) is type(document.tree['monitor']['common']['max_wait'])
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留说明') == 1
    _assert_comment_in_group(text, '# 保留说明', '  common:', 'max_wait: "5s"')
    assert '# 删除说明' not in text
    assert 'remove' not in text
    assert 'max_wait: "5s"' in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert saved.fingerprint == hashlib.sha256(destination.read_bytes()).hexdigest()


@pytest.mark.parametrize('style', ['|', '>'], ids=['literal', 'folded'])
@pytest.mark.parametrize('replacement', [5, True, None], ids=['int', 'bool', 'null'])
def test_block_scalar_edited_then_deleted_keeps_following_comment(
        tmp_path, style, replacement):
    path = tmp_path / 'edited_block_scalar.yaml'
    source = (
        'monitor:\n  target: ok.exe\n  common:\n'
        f'    unknown: {style} # 删除说明\n      remove\n'
        '    # 保留说明\n    check_interval: "1s"\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), before, replacement, 'set'),
        Change(('monitor', 'common', 'unknown'), replacement, None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['check_interval'] == '1s'
        assert type(common['check_interval']) is type(
            document.tree['monitor']['common']['check_interval'])
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留说明') == 1
    _assert_comment_in_group(text, '# 保留说明', '  common:', 'check_interval: "1s"')
    assert '# 删除说明' not in text
    assert 'remove' not in text
    assert 'check_interval: "1s"' in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source


def test_edited_block_scalar_from_saved_document_then_delete_keeps_comment(tmp_path):
    path = tmp_path / 'saved_block_scalar.yaml'
    source = (
        'monitor:\n  target: ok.exe\n  common:\n'
        '    unknown: | # 删除说明\n      remove\n'
        '    # 保留说明\n    check_interval: "1s"\n')
    path.write_text(source, encoding='utf-8')
    destination = tmp_path / 'saved.yaml'
    saved = save_document(read_document(path), destination, expected_fingerprint=None)
    edited = patch_document(saved, (
        Change(('monitor', 'common', 'unknown'),
               saved.tree['monitor']['common']['unknown'], 7, 'set'),
    ))
    removed = patch_document(edited, (
        Change(('monitor', 'common', 'unknown'), 7, None, 'delete'),
    ))
    result = save_document(removed, destination, expected_fingerprint=saved.fingerprint)
    reloaded = read_document(destination).tree

    for tree in (removed.tree, result.tree, reloaded):
        assert 'unknown' not in tree['monitor']['common']
        assert tree['monitor']['common']['check_interval'] == '1s'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留说明') == 1
    _assert_comment_in_group(text, '# 保留说明', '  common:', 'check_interval: "1s"')
    assert '# 删除说明' not in text
    assert 'remove' not in text
    assert result.fingerprint == hashlib.sha256(destination.read_bytes()).hexdigest()


@pytest.mark.parametrize('value', [
    '\n      child: remove # 删除块内说明\n      # 删除块尾说明\n',
    '\n      - remove # 删除块内说明\n      # 删除块尾说明\n',
], ids=['mapping', 'sequence'])
@pytest.mark.parametrize('replacement', [5, True, None], ids=['int', 'bool', 'null'])
def test_container_edited_then_deleted_keeps_following_comment(
        tmp_path, value, replacement):
    path = tmp_path / 'edited_container.yaml'
    source = (
        'monitor:\n  target: ok.exe\n  common:\n'
        '    unknown:' + value
        + '    # 保留说明\n    check_interval: "1s"\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), before, replacement, 'set'),
        Change(('monitor', 'common', 'unknown'), replacement, None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['check_interval'] == '1s'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留说明') == 1
    _assert_comment_in_group(text, '# 保留说明', '  common:', 'check_interval: "1s"')
    for removed in ('# 删除块内说明', '# 删除块尾说明', 'remove'):
        assert removed not in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source


@pytest.mark.parametrize('body', [
    '    <<:\n      - {max_wait: "5s"}\n        # 保留说明\n'
    '    unknown: remove # 删除说明\n    local: "keep"\n',
    '    <<:\n      - unknown: remove\n      - {max_wait: "5s"}\n'
    '        # 保留说明\n    local: "keep"\n',
], ids=['retained', 'expanded'])
def test_block_merge_source_sequence_tail_comment_is_unique(tmp_path, body):
    path = tmp_path / 'block_source_sequence.yaml'
    source = 'monitor:\n  target: ok.exe\n  common:\n' + body
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), before, None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '5s'
        assert common['local'] == 'keep'
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留说明') == 1
    assert text.count('# 删除说明') == 0
    assert 'remove' not in text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source


def test_block_merge_source_sequence_retained_tail_comment_stays_in_sequence(tmp_path):
    path = tmp_path / 'block_source_sequence_retained.yaml'
    source = (
        'monitor:\n  target: ok.exe\n  common:\n'
        '    <<:\n      - {max_wait: "5s"}\n        # 保留说明\n'
        '    unknown: remove # 删除说明\n    local: "keep"\n')
    path.write_text(source, encoding='utf-8')
    document = read_document(path)
    original = copy.deepcopy(document.tree)
    before = document.tree['monitor']['common']['unknown']
    patched = patch_document(document, (
        Change(('monitor', 'common', 'unknown'), before, None, 'delete'),
    ))
    destination = tmp_path / 'saved.yaml'
    saved = save_document(patched, destination, expected_fingerprint=None)
    reloaded = read_document(destination).tree

    for tree in (patched.tree, saved.tree, reloaded):
        common = tree['monitor']['common']
        assert 'unknown' not in common
        assert common['max_wait'] == '5s'
        assert common['local'] == 'keep'
        assert common.merge
    text = destination.read_text(encoding='utf-8')
    assert text.count('# 保留说明') == 1
    assert '# 删除说明' not in text
    assert 'remove' not in text
    comment_line = _marker_line(text, '# 保留说明')
    assert _marker_line(text, '    <<:') < comment_line, text
    assert _marker_line(text, '- {max_wait: "5s"}') < comment_line, text
    assert comment_line < _marker_line(text, 'local: "keep"'), text
    assert document.tree == original
    assert path.read_text(encoding='utf-8') == source
    assert saved.fingerprint == hashlib.sha256(destination.read_bytes()).hexdigest()
