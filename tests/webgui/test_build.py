#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""构建身份、版本资源与构建记录的单元测试。"""

import json
import platform

import pytest

from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import identity_from_json
from modules.webgui.build_identity import identity_to_json
from tools import build_webgui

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
