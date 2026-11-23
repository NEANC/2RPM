#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""构建身份、版本资源、staging 清单与构建记录的单元测试。"""

import hashlib
import json
import platform

import pytest

from modules.version import VERSION
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import identity_from_json
from modules.webgui.build_identity import identity_to_json
from tools import build_webgui
from tools import stage_webgui

_COMMIT = 'a' * 40
_VERSION = 'v4.0.0-build.abc'


def _identity(version, commit=_COMMIT):
    """构造测试用的 PyInstaller 构建身份。

    Args:
        version: 完整版本。
        commit: 40 位提交。

    Returns:
        BuildIdentity: 固定工具与架构的身份。
    """
    return BuildIdentity(version, 'PyInstaller', 'AMD64', commit)


class _Call:
    """记录版本资源表达式中的一次构造调用。"""

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs


def _parse_version_text(text):
    """用替身类型求值版本资源文本。

    Args:
        text: ``tools.build_webgui.version_resource_text`` 的输出。

    Returns:
        list[tuple[str, _Call]]: 构造调用名与参数的序列。
    """
    calls = []

    def factory(name):
        def build(*args, **kwargs):
            call = _Call(*args, **kwargs)
            calls.append((name, call))
            return call
        return build

    namespace = {
        name: factory(name)
        for name in (
            'VSVersionInfo', 'FixedFileInfo', 'StringFileInfo',
            'StringTable', 'StringStruct', 'VarFileInfo', 'VarStruct')
    }
    eval(compile(text, '<version-resource>', 'eval'), namespace)
    return calls


@pytest.mark.parametrize('version', (
    'v4.0.0', 'v4.0.0-rc.1', 'v4.0.0-build.abc', 'v4.0.0-pywebview.local'))
def test_parse_version_accepts_suffixes(version):
    assert build_webgui.parse_version(version) == version


@pytest.mark.parametrize('version', (
    '', ' ', '4.0.0', 'v4.0', 'v4.0.0 ', ' v4.0.0', 'v4.0.0/x',
    'v4.0.0\\x', 'v4.0.0-', 'v4.0.0-rc 1', 'v4.0.0.0', 'v.4.0.0',
    'v4.0.0\n', 'v4.0.0-rc/1',
))
def test_parse_version_rejects_invalid(version):
    with pytest.raises(ValueError):
        build_webgui.parse_version(version)


def test_parse_commit_normalizes_hex():
    assert build_webgui.parse_commit('A' * 40) == 'a' * 40


@pytest.mark.parametrize('commit', (
    '', 'a' * 39, 'a' * 41, 'g' * 40, 'a' * 39 + ' '))
def test_parse_commit_rejects_invalid(commit):
    with pytest.raises(ValueError):
        build_webgui.parse_commit(commit)


def _write_inputs(root, *, head=_COMMIT, dirty=False, allow_dirty=False):
    """以注入的 Git 状态调用 write_inputs。

    Args:
        root: 临时仓库根。
        head: 注入的 HEAD 提交。
        dirty: 注入的工作树脏状态。
        allow_dirty: 是否显式允许试包。

    Returns:
        dict: 生成的构建记录。
    """
    return build_webgui.write_inputs(
        root, _VERSION, _COMMIT, allow_dirty=allow_dirty,
        head_resolver=lambda _root: head,
        dirty_checker=lambda _root: dirty,
        digest_resolver=lambda _root: 'sha256:' + '1' * 64)


def test_write_inputs_rejects_commit_mismatch(tmp_path):
    with pytest.raises(build_webgui.BuildError):
        _write_inputs(tmp_path, head='b' * 40)


def test_write_inputs_rejects_dirty_without_flag(tmp_path):
    with pytest.raises(build_webgui.BuildError):
        _write_inputs(tmp_path, dirty=True)


def test_write_inputs_records_identity_and_record(tmp_path):
    record = _write_inputs(tmp_path, dirty=True, allow_dirty=True)

    build = tmp_path / 'build' / 'webgui'
    identity = json.loads((build / 'identity.json').read_text(encoding='utf-8'))
    assert identity == {
        'version': _VERSION,
        'tool': 'PyInstaller',
        'architecture': platform.machine(),
        'commit': _COMMIT,
    }
    assert (build / 'identity_version.txt').is_file()
    assert record['dirty'] is True
    assert record['source_digest'] == 'sha256:' + '1' * 64
    assert build_webgui.load_record(tmp_path) == record


def test_version_resource_text_keeps_identity():
    identity = _identity(_VERSION)
    text = build_webgui.version_resource_text(
        identity.version, identity_to_json(identity))

    assert text.splitlines()[0] == '# UTF-8'
    calls = _parse_version_text(text)
    strings = {
        call.args[0]: call.args[1]
        for name, call in calls if name == 'StringStruct'
    }
    assert identity_from_json(strings['2RPM_IDENTITY']) == identity
    assert strings['FileVersion'] == _VERSION
    assert strings['ProductVersion'] == _VERSION

    file_info = next(call for name, call in calls if name == 'FixedFileInfo')
    assert file_info.kwargs['filevers'] == (4, 0, 0, 0)
    assert file_info.kwargs['prodvers'] == (4, 0, 0, 0)


def _prepare_root(root, version, *, dirty=False):
    """在临时根目录伪造构建记录、身份与两份 EXE。

    Args:
        root: 临时仓库根。
        version: 完整版本。
        dirty: 构建记录是否标记为 dirty。

    Returns:
        BuildIdentity: 与构建记录一致的身份。
    """
    build = root / 'build' / 'webgui'
    build.mkdir(parents=True)
    identity = _identity(version)
    (build / 'identity.json').write_text(
        identity_to_json(identity), encoding='utf-8')
    record = {
        'version': version,
        'tool': 'PyInstaller',
        'architecture': 'AMD64',
        'commit': _COMMIT,
        'dirty': dirty,
        'source_digest': 'sha256:' + '0' * 64,
    }
    (build / 'build-record.json').write_text(
        json.dumps(record), encoding='utf-8')
    dist = root / 'dist'
    dist.mkdir()
    (dist / '2RPM-GUI.exe').write_bytes(b'gui-binary')
    (dist / '2RPM.exe').write_bytes(b'cli-binary')
    return identity


def test_pair_has_full_tag_arch_commit(tmp_path):
    identity = _prepare_root(tmp_path, _VERSION)

    manifest = stage_webgui.stage(
        tmp_path, _VERSION, resource_reader=lambda _path: identity)

    base = tmp_path / 'staging' / 'PyInstaller'
    release = base / 'release'
    gui = release / f'2RPM-GUI-PyInstaller-{_VERSION}.exe'
    cli = release / f'2RPM-PyInstaller-{_VERSION}.exe'
    assert gui.is_file() and cli.is_file()
    assert (base / 'local' / '2RPM-GUI.exe').is_file()
    assert (base / 'local' / '2RPM.exe').is_file()

    assert manifest['version'] == _VERSION
    assert manifest['version'] != VERSION
    assert manifest['architecture'] == 'AMD64'
    assert manifest['commit'] == _COMMIT
    assert manifest['tool'] == 'PyInstaller'
    assert manifest['releasable'] is True

    release_manifest = json.loads(
        (release / 'manifest.json').read_text(encoding='utf-8'))
    for key in ('version', 'tool', 'architecture', 'commit', 'dirty',
                'releasable', 'source_digest'):
        assert release_manifest[key] == manifest[key]
    assert [
        item['name'] for item in release_manifest['files']
    ] == [gui.name, cli.name]

    lines = (release / 'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines()
    for name in (gui.name, cli.name):
        digest = hashlib.sha256((release / name).read_bytes()).hexdigest()
        assert f'{digest}  {name}' in lines


def test_dirty_pair_only_stages_local(tmp_path):
    version = 'v4.0.0-pywebview.local'
    identity = _prepare_root(tmp_path, version, dirty=True)

    manifest = stage_webgui.stage(
        tmp_path, version, resource_reader=lambda _path: identity)

    base = tmp_path / 'staging' / 'PyInstaller'
    assert manifest['releasable'] is False
    assert (base / 'local' / 'manifest.json').is_file()
    assert (base / 'local' / 'SHA256SUMS.txt').is_file()
    assert not (base / 'release').exists()


def test_stage_rejects_version_mismatch(tmp_path):
    identity = _prepare_root(tmp_path, _VERSION)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, 'v4.0.0', resource_reader=lambda _path: identity)


def test_stage_rejects_identity_mismatch(tmp_path):
    _prepare_root(tmp_path, _VERSION)
    different = _identity(_VERSION, 'b' * 40)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=lambda _path: different)


@pytest.mark.parametrize('missing', ('2RPM-GUI.exe', '2RPM.exe'))
def test_stage_rejects_missing_executable(tmp_path, missing):
    identity = _prepare_root(tmp_path, _VERSION)
    (tmp_path / 'dist' / missing).unlink()

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=lambda _path: identity)


def test_dirty_stage_refuses_existing_release(tmp_path):
    version = 'v4.0.0-pywebview.local'
    identity = _prepare_root(tmp_path, version, dirty=True)
    release = tmp_path / 'staging' / 'PyInstaller' / 'release'
    release.mkdir(parents=True)
    (release / 'old.exe').touch()

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, version, resource_reader=lambda _path: identity)

