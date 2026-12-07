#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""单文件构建结构、身份版本资源、staging 清单与手动 workflow 测试。"""

import ast
import hashlib
import json
import platform
import shutil
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.version import VERSION
from modules.webgui import build_identity
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import identity_from_json
from modules.webgui.build_identity import identity_to_json
from tools import build_webgui
from tools import stage_webgui

ROOT = Path(__file__).resolve().parents[2]
GUI_SPEC = ROOT / '2RPM-GUI.spec'
CLI_SPEC = ROOT / '2RPM.spec'
WORKFLOW = ROOT / '.github' / 'workflows' / 'build-webgui.yml'
FRONTEND_DIST = ROOT / 'frontend' / 'dist'
IDENTITY_VERSION_FILE = ROOT / 'build' / 'webgui' / 'identity_version.txt'
CLI_IDENTITY_VERSION_FILE = ROOT / 'build' / 'cli' / 'identity_version.txt'

_COMMIT = 'a' * 40
_VERSION = 'v4.0.0-build.abc'


@pytest.fixture(autouse=True)
def stage_git_snapshot(monkeypatch):
    """隔离临时目录的 Git 状态与源码摘要。"""
    monkeypatch.setattr(stage_webgui, 'resolve_head', lambda _root: _COMMIT)
    monkeypatch.setattr(stage_webgui, 'is_working_tree_dirty',
                        lambda _root: False)
    monkeypatch.setattr(stage_webgui, 'source_tree_digest',
                        lambda _root: 'sha256:' + '0' * 64)


def _identity(version, commit=_COMMIT, *, component='gui'):
    """构造测试用的 PyInstaller 组件构建身份。

    Args:
        version: 完整版本。
        commit: 40 位提交。
        component: 组件名，gui 或 cli。

    Returns:
        BuildIdentity: 固定工具与架构的组件身份。
    """
    return BuildIdentity(
        version, 'PyInstaller', 'AMD64', commit, '2RPM', component)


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


def _write_inputs(root, *, head=_COMMIT, dirty=False, allow_dirty=False,
                  component=None):
    """以注入的 Git 状态调用 write_inputs。

    Args:
        root: 临时仓库根。
        head: 注入的 HEAD 提交。
        dirty: 注入的工作树脏状态。
        allow_dirty: 是否显式允许试包。
        component: 只写入的组件；None 表示同时写入 GUI 与 CLI。

    Returns:
        dict: 生成的构建记录。
    """
    assets = root / 'frontend' / 'dist'
    assets.mkdir(parents=True, exist_ok=True)
    (assets / 'index.html').write_bytes(b'index')
    return build_webgui.write_inputs(
        root, _VERSION, _COMMIT, component=component,
        allow_dirty=allow_dirty,
        head_resolver=lambda _root: head,
        dirty_checker=lambda _root: dirty,
        digest_resolver=lambda _root: 'sha256:' + '1' * 64)


def test_write_inputs_rejects_commit_mismatch(tmp_path):
    with pytest.raises(build_webgui.BuildError):
        _write_inputs(tmp_path, head='b' * 40)


def test_write_inputs_rejects_dirty_without_flag(tmp_path):
    with pytest.raises(build_webgui.BuildError):
        _write_inputs(tmp_path, dirty=True)


def test_write_inputs_rejects_unknown_component(tmp_path):
    with pytest.raises(build_webgui.BuildError):
        _write_inputs(tmp_path, component='worker')


def test_write_inputs_records_identity_and_record(tmp_path):
    record = _write_inputs(tmp_path, dirty=True, allow_dirty=True)

    build = tmp_path / 'build' / 'webgui'
    identity = json.loads((build / 'identity.json').read_text(encoding='utf-8'))
    assert identity == {
        'version': _VERSION,
        'tool': 'PyInstaller',
        'architecture': platform.machine(),
        'commit': _COMMIT,
        'product': '2RPM',
        'component': 'gui',
    }
    assert (build / 'identity_version.txt').is_file()
    assert record['dirty'] is True
    assert record['product'] == '2RPM'
    assert record['component'] == 'gui'
    assert record['source_digest'] == 'sha256:' + '1' * 64
    assert build_webgui.load_record(tmp_path) == record


def test_write_inputs_defaults_to_both_components(tmp_path):
    record = _write_inputs(tmp_path)

    assert record['component'] == 'gui'
    for name in ('webgui', 'cli'):
        component_build = tmp_path / 'build' / name
        assert (component_build / 'identity.json').is_file()
        assert (component_build / 'identity_version.txt').is_file()
    assert build_webgui.load_record(tmp_path)['component'] == 'gui'
    assert build_webgui.load_record(tmp_path, 'cli')['component'] == 'cli'


def test_write_inputs_single_component_only_writes_cli(tmp_path):
    record = _write_inputs(tmp_path, component='cli')

    assert record['component'] == 'cli'
    assert (tmp_path / 'build' / 'cli' / 'build-record.json').is_file()
    assert not (tmp_path / 'build' / 'webgui').exists()


def test_write_inputs_cli_does_not_require_frontend(tmp_path):
    """只有 CLI 身份时无前端产物也应可写入构建记录。"""
    record = build_webgui.write_inputs(
        tmp_path, _VERSION, _COMMIT, component='cli',
        head_resolver=lambda _root: _COMMIT,
        dirty_checker=lambda _root: True,
        digest_resolver=lambda _root: 'sha256:' + '1' * 64,
        allow_dirty=True)

    assert record['component'] == 'cli'
    assert record['frontend_digest'] == build_webgui.NOT_APPLICABLE
    assert build_webgui.load_record(tmp_path, 'cli') == record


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


def test_identity_json_round_trip_and_legacy_four_fields():
    identity = _identity(_VERSION, component='cli')

    assert identity_from_json(identity_to_json(identity)) == identity

    legacy = identity_from_json(
        '{"version": "v4.0.0", "tool": "PyInstaller",'
        ' "architecture": "AMD64", "commit": "' + _COMMIT + '"}')
    assert legacy == BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', _COMMIT)
    assert legacy.product == ''
    assert legacy.component == ''


def test_build_lock_installs_adbutils_from_source():
    text = (ROOT / 'requirements-webgui-build.lock.txt').read_text(
        encoding='utf-8')

    lines = text.splitlines()
    assert '--no-binary=adbutils' in lines
    assert 'adbutils==2.12.0' in lines


def test_version_resource_round_trip_through_real_pe(tmp_path):
    versioninfo = pytest.importorskip(
        'PyInstaller.utils.win32.versioninfo')
    identity = _identity(_VERSION)
    text = build_webgui.version_resource_text(
        identity.version, identity_to_json(identity))
    source = tmp_path / 'version.txt'
    source.write_text(text, encoding='utf-8')
    info = versioninfo.load_version_info_from_text_file(str(source))
    target = tmp_path / 'candidate.exe'
    shutil.copyfile(sys.executable, target)
    versioninfo.write_version_info_to_executable(str(target), info)

    assert build_identity.read_identity_resource(target) == identity


@pytest.mark.parametrize('tool', ('PyInstaller', 'Nuitka'))
def test_tool_identity_round_trip_through_real_pe(tmp_path, monkeypatch, tool):
    """验证命令行工具选择及真实 RCDATA 写入和覆盖。"""
    target = tmp_path / '身份 candidate.exe'
    shutil.copyfile(sys.executable, target)
    monkeypatch.setattr(
        build_webgui, '_run_git',
        lambda _root, args: _COMMIT if args[0] == 'rev-parse' else '')
    arguments = [
        '--root', str(tmp_path), '--component', 'cli',
        '--version', _VERSION, '--commit', _COMMIT,
        '--embed-exe', str(target),
    ]
    if tool == 'Nuitka':
        arguments.extend(['--tool', tool])
    for version in (_VERSION, 'v4.0.1-rc.2'):
        arguments[arguments.index('--version') + 1] = version
        assert build_webgui.main(arguments) == 0
        expected = BuildIdentity(
            version, tool, platform.machine(), _COMMIT, '2RPM', 'cli')
        raw = build_identity._read_resource_bytes(target)
        assert identity_from_json(raw.decode('utf-8')) == expected
        assert build_identity.read_identity_resource(target) == expected
        assert build_webgui.load_record(tmp_path, 'cli')['tool'] == tool


def test_embed_identity_rejects_non_pe(tmp_path):
    """非 PE 写入必须报错而不是假成功。"""
    target = tmp_path / 'invalid.exe'
    target.write_bytes(b'not a PE')
    with pytest.raises(build_webgui.BuildError):
        build_webgui.embed_identity_resource(target, _identity(_VERSION))
    assert target.read_bytes() == b'not a PE'


def test_write_inputs_rejects_unknown_tool(tmp_path):
    """未知工具不得写入误导性构建记录。"""
    with pytest.raises(build_webgui.BuildError):
        build_webgui.write_inputs(tmp_path, _VERSION, _COMMIT, tool='other')


def test_read_identity_resource_ignores_non_bytes(monkeypatch, tmp_path):
    monkeypatch.setattr(
        build_identity, '_read_resource_bytes', lambda _path: 'invalid')
    monkeypatch.setattr(
        build_identity, '_read_version_string', lambda _path: None)

    assert build_identity.read_identity_resource(tmp_path / '2RPM.exe') is None


def test_read_identity_resource_reads_version_string(monkeypatch, tmp_path):
    identity = _identity(_VERSION)
    monkeypatch.setattr(build_identity, '_read_resource_bytes', lambda _path: None)
    monkeypatch.setattr(
        build_identity, '_read_version_string',
        lambda _path: identity_to_json(identity).encode('utf-8'))

    assert build_identity.read_identity_resource(
        tmp_path / '2RPM.exe') == identity


def _write_component_inputs(root, component, version, *, dirty):
    """写入单个组件的身份与构建记录。

    Args:
        root: 临时仓库根。
        component: 组件名，gui 或 cli。
        version: 完整版本。
        dirty: 构建记录是否标记为 dirty。

    Returns:
        BuildIdentity: 与构建记录一致的身份。
    """
    build = root / 'build' / ('webgui' if component == 'gui' else 'cli')
    build.mkdir(parents=True, exist_ok=True)
    identity = _identity(version, component=component)
    (build / 'identity.json').write_text(
        identity_to_json(identity), encoding='utf-8')
    record = {
        'version': version,
        'tool': 'PyInstaller',
        'architecture': 'AMD64',
        'commit': _COMMIT,
        'product': '2RPM',
        'component': component,
        'dirty': dirty,
        'source_digest': 'sha256:' + '0' * 64,
        'frontend_digest': build_webgui.frontend_dist_digest(root),
    }
    (build / 'build-record.json').write_text(
        json.dumps(record), encoding='utf-8')
    return identity


def _prepare_root(root, version, *, dirty=False, cli_version=None):
    """在临时根目录伪造两个组件的构建记录、身份与两份 EXE。

    Args:
        root: 临时仓库根。
        version: GUI 组件的完整版本，也是 CLI 的默认版本。
        dirty: 构建记录是否标记为 dirty。
        cli_version: CLI 组件的独立版本；None 时与 GUI 相同。

    Returns:
        dict: gui 与 cli 对应的构建身份。
    """
    assets = root / 'frontend' / 'dist'
    assets.mkdir(parents=True, exist_ok=True)
    (assets / 'index.html').write_bytes(b'index')
    identities = {
        'gui': _write_component_inputs(root, 'gui', version, dirty=dirty),
        'cli': _write_component_inputs(
            root, 'cli', cli_version or version, dirty=dirty),
    }
    dist = root / 'dist'
    dist.mkdir(exist_ok=True)
    (dist / '2RPM-GUI.exe').write_bytes(b'gui-binary')
    (dist / '2RPM.exe').write_bytes(b'cli-binary')
    return identities


def _identity_reader(identities):
    """按产物文件名返回对应组件的构建身份。

    Args:
        identities: gui 与 cli 对应的构建身份。

    Returns:
        callable: 供 ``stage`` 注入的身份读取函数。
    """
    return lambda path: (
        identities['gui'] if path.name == '2RPM-GUI.exe' else identities['cli'])


@pytest.fixture
def staged_archive(monkeypatch):
    """让伪 EXE 只提供与临时 dist 对应的归档条目。"""
    monkeypatch.setattr(stage_webgui, 'verify_embedded_frontend',
                        lambda _executable, _root: None)


def test_pair_has_full_tag_arch_commit(tmp_path, staged_archive):
    identities = _prepare_root(tmp_path, _VERSION)

    manifest = stage_webgui.stage(
        tmp_path, _VERSION, resource_reader=_identity_reader(identities))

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
    assert manifest['components'] == {
        'gui': {
            'product': '2RPM',
            'version': _VERSION,
            'tool': 'PyInstaller',
            'architecture': 'AMD64',
            'commit': _COMMIT,
        },
        'cli': {
            'product': '2RPM',
            'version': _VERSION,
            'tool': 'PyInstaller',
            'architecture': 'AMD64',
            'commit': _COMMIT,
        },
    }

    release_manifest = json.loads(
        (release / 'manifest.json').read_text(encoding='utf-8'))
    for key in ('version', 'tool', 'architecture', 'commit', 'dirty',
                'releasable', 'source_digest', 'frontend_digest'):
        assert release_manifest[key] == manifest[key]
    assert release_manifest['components'] == manifest['components']
    assert [
        item['name'] for item in release_manifest['files']
    ] == [gui.name, cli.name]

    lines = (release / 'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines()
    for name in (gui.name, cli.name):
        digest = hashlib.sha256((release / name).read_bytes()).hexdigest()
        assert f'{digest}  {name}' in lines


def test_gui_only_stage_does_not_require_cli(tmp_path, staged_archive):
    identities = _prepare_root(tmp_path, _VERSION)
    (tmp_path / 'dist' / '2RPM.exe').unlink()

    manifest = stage_webgui.stage(
        tmp_path, _VERSION, components=('gui',),
        resource_reader=_identity_reader(identities))

    base = tmp_path / 'staging' / 'PyInstaller'
    assert (base / 'local' / '2RPM-GUI.exe').is_file()
    assert not (base / 'local' / '2RPM.exe').exists()
    assert sorted(path.name for path in (base / 'release').glob('*.exe')) == [
        f'2RPM-GUI-PyInstaller-{_VERSION}.exe',
    ]
    assert set(manifest['components']) == {'gui'}
    assert [item['name'] for item in manifest['files']] == ['2RPM-GUI.exe']


def test_cli_only_stage_does_not_require_gui(tmp_path, staged_archive):
    identities = _prepare_root(tmp_path, 'v4.0.0', cli_version='v4.0.1')
    (tmp_path / 'dist' / '2RPM-GUI.exe').unlink()

    manifest = stage_webgui.stage(
        tmp_path, 'v4.0.1', components=('cli',),
        resource_reader=_identity_reader(identities))

    base = tmp_path / 'staging' / 'PyInstaller'
    assert (base / 'local' / '2RPM.exe').is_file()
    assert not (base / 'local' / '2RPM-GUI.exe').exists()
    assert sorted(path.name for path in (base / 'release').glob('*.exe')) == [
        '2RPM-PyInstaller-v4.0.1.exe',
    ]
    assert manifest['version'] == 'v4.0.1'
    assert set(manifest['components']) == {'cli'}
    assert manifest['components']['cli']['version'] == 'v4.0.1'


def test_gui_and_cli_versions_named_independently(tmp_path, staged_archive):
    identities = _prepare_root(tmp_path, 'v4.0.1', cli_version='v4.0.2')

    manifest = stage_webgui.stage(
        tmp_path, 'v4.0.1', components=('cli', 'gui'),
        resource_reader=_identity_reader(identities))

    release = tmp_path / 'staging' / 'PyInstaller' / 'release'
    assert sorted(path.name for path in release.glob('*.exe')) == [
        '2RPM-GUI-PyInstaller-v4.0.1.exe',
        '2RPM-PyInstaller-v4.0.2.exe',
    ]
    assert manifest['version'] == 'v4.0.1'
    assert manifest['components'] == {
        'gui': {
            'product': '2RPM', 'version': 'v4.0.1', 'tool': 'PyInstaller',
            'architecture': 'AMD64', 'commit': _COMMIT},
        'cli': {
            'product': '2RPM', 'version': 'v4.0.2', 'tool': 'PyInstaller',
            'architecture': 'AMD64', 'commit': _COMMIT},
    }


def test_stage_rejects_empty_components(tmp_path, staged_archive):
    identities = _prepare_root(tmp_path, _VERSION)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, components=(),
            resource_reader=_identity_reader(identities))


def test_dirty_pair_only_stages_local(tmp_path, staged_archive):
    version = 'v4.0.0-pywebview.local'
    identities = _prepare_root(tmp_path, version, dirty=True)

    manifest = stage_webgui.stage(
        tmp_path, version, resource_reader=_identity_reader(identities))

    base = tmp_path / 'staging' / 'PyInstaller'
    assert manifest['releasable'] is False
    assert (base / 'local' / 'manifest.json').is_file()
    assert (base / 'local' / 'SHA256SUMS.txt').is_file()
    assert not (base / 'release').exists()


def test_clean_stage_replaces_previous_release(tmp_path, staged_archive):
    first = _prepare_root(tmp_path, 'v4.0.0')
    stage_webgui.stage(
        tmp_path, 'v4.0.0', resource_reader=_identity_reader(first))
    second = _prepare_root(tmp_path, 'v4.0.1')

    stage_webgui.stage(
        tmp_path, 'v4.0.1', resource_reader=_identity_reader(second))

    release = tmp_path / 'staging' / 'PyInstaller' / 'release'
    assert sorted(path.name for path in release.glob('*.exe')) == [
        '2RPM-GUI-PyInstaller-v4.0.1.exe',
        '2RPM-PyInstaller-v4.0.1.exe',
    ]


def test_clean_stage_rejects_source_changed_after_identity(tmp_path, monkeypatch):
    """身份生成后源码变化不能进入正式 release。"""
    identities = _prepare_root(tmp_path, _VERSION)
    monkeypatch.setattr(
        stage_webgui, 'resolve_head', lambda _root: _COMMIT, raising=False)
    monkeypatch.setattr(
        stage_webgui, 'is_working_tree_dirty', lambda _root: False,
        raising=False)
    monkeypatch.setattr(
        stage_webgui, 'source_tree_digest',
        lambda _root: 'sha256:' + 'f' * 64, raising=False)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=_identity_reader(identities))

    assert not (tmp_path / 'staging' / 'PyInstaller' / 'release').exists()


def test_clean_stage_rejects_frontend_dist_changed_after_identity(
        tmp_path, monkeypatch):
    """身份生成后替换实际打包的前端资源不能进入 release。"""
    identities = _prepare_root(tmp_path, _VERSION)
    assets = tmp_path / 'frontend' / 'dist'
    expected = build_webgui.frontend_dist_digest(tmp_path)
    (assets / 'index.html').write_bytes(b'replaced')
    assert build_webgui.load_record(tmp_path)['frontend_digest'] == expected

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=_identity_reader(identities))

    assert not (tmp_path / 'staging' / 'PyInstaller' / 'release').exists()


def test_frontend_digest_distinguishes_adjacent_file_contents(tmp_path):
    """不同文件之间不能通过移动字节边界得到同一摘要。"""
    assets = tmp_path / 'frontend' / 'dist'
    assets.mkdir(parents=True)
    (assets / 'index.html').write_bytes(b'index')
    (assets / 'a').write_bytes(b'x')
    (assets / 'b').write_bytes(b'b\0yz')
    before = build_webgui.frontend_dist_digest(tmp_path)
    (assets / 'a').write_bytes(b'xb\0')
    (assets / 'b').write_bytes(b'yz')

    assert build_webgui.frontend_dist_digest(tmp_path) != before


def test_frontend_digest_requires_entry_file(tmp_path):
    """只有分块而没有页面入口的资源目录不能生成构建身份。"""
    assets = tmp_path / 'frontend' / 'dist'
    assets.mkdir(parents=True)
    (assets / 'asset.js').write_bytes(b'valid-js')

    with pytest.raises(build_webgui.BuildError):
        build_webgui.frontend_dist_digest(tmp_path)


def test_embedded_frontend_rejects_old_executable(tmp_path, monkeypatch):
    """磁盘 dist 已更新但 GUI 内仍是旧分块时不能完成配对归档。"""
    pytest.importorskip('PyInstaller')
    from PyInstaller.archive.readers import CArchiveReader
    assets = tmp_path / 'frontend' / 'dist'
    assets.mkdir(parents=True)
    (assets / 'index.html').write_bytes(b'current')
    executable = tmp_path / '2RPM-GUI.exe'
    executable.write_bytes(b'fake')
    monkeypatch.setattr(CArchiveReader, '__init__', lambda self, _path: None)
    monkeypatch.setattr(CArchiveReader, 'extract',
                        lambda self, _name: b'old')
    monkeypatch.setattr(CArchiveReader, 'toc',
                        {'frontend\\dist\\index.html': None}, raising=False)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.verify_embedded_frontend(executable, tmp_path)


def test_embedded_frontend_reports_invalid_archive(tmp_path):
    """损坏的单文件包按归档验证失败返回稳定错误。"""
    pytest.importorskip('PyInstaller')
    assets = tmp_path / 'frontend' / 'dist'
    assets.mkdir(parents=True)
    (assets / 'index.html').write_bytes(b'index')
    executable = tmp_path / '2RPM-GUI.exe'
    executable.write_bytes(b'not-a-pyinstaller-archive')

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.verify_embedded_frontend(executable, tmp_path)


def test_embedded_frontend_reports_corrupt_compressed_entry(
        tmp_path, monkeypatch):
    """可读归档内压缩条目损坏时返回稳定归档错误。"""
    pytest.importorskip('PyInstaller')
    from PyInstaller.archive.readers import CArchiveReader

    assets = tmp_path / 'frontend' / 'dist'
    assets.mkdir(parents=True)
    (assets / 'index.html').write_bytes(b'index')
    executable = tmp_path / '2RPM-GUI.exe'
    executable.write_bytes(b'fake')
    monkeypatch.setattr(CArchiveReader, '__init__', lambda self, _path: None)

    def corrupted(_archive, _name):
        """模拟前端压缩条目的解压异常。"""
        raise zlib.error('corrupt')

    monkeypatch.setattr(CArchiveReader, 'extract', corrupted)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.verify_embedded_frontend(executable, tmp_path)


def test_stage_rejects_damaged_identity_file(tmp_path):
    _prepare_root(tmp_path, _VERSION)
    (tmp_path / 'build' / 'webgui' / 'identity.json').write_bytes(b'\xff')

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(tmp_path, _VERSION)


def test_stage_reports_release_write_failure(tmp_path, monkeypatch,
                                             staged_archive):
    identities = _prepare_root(tmp_path, _VERSION)

    def fail(_directory):
        raise OSError('locked')

    monkeypatch.setattr(stage_webgui, '_clear_release', fail)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=_identity_reader(identities))


def test_stage_rejects_version_mismatch(tmp_path):
    identities = _prepare_root(tmp_path, _VERSION)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, 'v4.0.0', resource_reader=_identity_reader(identities))


def test_stage_rejects_identity_mismatch(tmp_path):
    _prepare_root(tmp_path, _VERSION)
    different = _identity(_VERSION, 'b' * 40)

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=lambda _path: different)


@pytest.mark.parametrize('missing', ('2RPM-GUI.exe', '2RPM.exe'))
def test_stage_rejects_missing_executable(tmp_path, missing):
    identities = _prepare_root(tmp_path, _VERSION)
    (tmp_path / 'dist' / missing).unlink()

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, _VERSION, resource_reader=_identity_reader(identities))


def test_dirty_stage_refuses_existing_release(tmp_path, staged_archive):
    version = 'v4.0.0-pywebview.local'
    identities = _prepare_root(tmp_path, version, dirty=True)
    release = tmp_path / 'staging' / 'PyInstaller' / 'release'
    release.mkdir(parents=True)
    (release / 'old.exe').touch()

    with pytest.raises(stage_webgui.StageError):
        stage_webgui.stage(
            tmp_path, version, resource_reader=_identity_reader(identities))


def _parse(path):
    """把文件解析为 Python AST。

    Args:
        path: 待解析的 Python 源文件。

    Returns:
        ast.Module: 顶层模块节点。
    """
    return ast.parse(path.read_text(encoding='utf-8'), filename=str(path))


def _execute_spec(path):
    """在受限命名空间中执行 spec 并记录构建调用参数。

    Args:
        path: spec 文件路径。

    Returns:
        dict: 构建函数名到 ``[(args, kwargs), ...]`` 的映射。
    """
    recorded = {}

    def recorder(name):
        def stub(*args, **kwargs):
            recorded.setdefault(name, []).append((args, kwargs))
            return SimpleNamespace(
                pure=[], zipped_data=[], scripts=[], binaries=[], datas=[],
                zipfiles=[])
        return stub

    namespace = {
        'Analysis': recorder('Analysis'),
        'PYZ': recorder('PYZ'),
        'EXE': recorder('EXE'),
        'Path': Path,
        'SPECPATH': str(ROOT),
        'SPEC': str(path),
    }
    exec(compile(_parse(path), str(path), 'exec'), namespace)
    return recorded


def _strings(tree):
    """返回 AST 中全部字符串常量的小写形式。

    Args:
        tree: 已解析的模块。

    Returns:
        list[str]: 小写字符串常量列表。
    """
    return [
        node.value.lower() for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _called_names(tree):
    """返回模块中出现的构建调用名集合。

    Args:
        tree: 已解析的模块。

    Returns:
        set[str]: 被调用函数的名称集合。
    """
    return {
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


def _module_level_imports(tree):
    """收集模块顶层导入的完整名称。

    Args:
        tree: 已解析的模块。

    Returns:
        set[str]: 顶层导入的模块与成员名称。
    """
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            names.add(module)
            names.update(f'{module}.{alias.name}' for alias in node.names)
    return names


def test_gui_windowed_onefile_and_dist_only():
    tree = _parse(GUI_SPEC)
    calls = _execute_spec(GUI_SPEC)

    args, analysis = calls['Analysis'][0]
    assert args == (['2RPM_gui.py'],)
    assert analysis['datas'] == [
        (str(FRONTEND_DIST), 'frontend/dist'),
        (str(ROOT / 'modules' / 'webgui' / 'update_helper.ps1'),
         'modules/webgui'),
    ]
    assert analysis['binaries'] == []

    exe_kwargs = calls['EXE'][0][1]
    assert exe_kwargs['console'] is False
    assert 'COLLECT' not in _called_names(tree)
    version = exe_kwargs['version']
    assert version is None or Path(str(version)).resolve() == IDENTITY_VERSION_FILE

    excludes = set(analysis['excludes'])
    assert {
        'tkinter', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6',
        'webview.platforms.mshtml',
    } <= excludes

    for text in _strings(tree):
        for token in ('node_modules', 'vite', 'localhost',
                      'http://', 'https://'):
            assert token not in text, (token, text)


def test_worker_dispatch_precedes_webview():
    entry = ROOT / 'modules' / 'webgui' / 'entry.py'
    tree = _parse(entry)

    top_level = _module_level_imports(tree)
    assert not any(
        name == 'webview' or name.startswith('webview.')
        for name in top_level)
    assert 'modules.webgui.host' not in top_level

    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    ordered = {
        call.func.id: call.lineno
        for call in ast.walk(functions['_main'])
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
    }
    assert (ordered['_worker_mode'] < ordered['_worker_entry']
            < ordered['_run_gui'])

    run_gui_imports = {
        node.module for node in ast.walk(functions['_run_gui'])
        if isinstance(node, ast.ImportFrom)
    }
    assert 'modules.webgui.host' in run_gui_imports

    launcher = _parse(ROOT / '2RPM_gui.py')
    assert not any(
        name == 'webview' or name.startswith('webview.')
        for name in _module_level_imports(launcher))


def test_nuitka_installs_locked_pefile_before_identity():
    """Nuitka 显式安装锁定的 PE 构建依赖，不污染 CLI 运行依赖。"""
    from ruamel.yaml import YAML

    workflow = YAML(typ='safe').load(
        (ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8'))
    steps = workflow['jobs']['build-nuitka']['steps']
    identity_index = next(
        index for index, step in enumerate(steps)
        if 'tools/build_webgui.py' in step.get('run', ''))
    locked = next(
        line for line in (ROOT / 'requirements-webgui-build.lock.txt')
        .read_text(encoding='utf-8').splitlines()
        if line.startswith('pefile=='))
    assert any(
        f'python -m pip install {locked}' in step.get('run', '')
        for step in steps[:identity_index])
    assert 'pefile' not in (ROOT / 'requirements.txt').read_text(
        encoding='utf-8').lower()


def test_manual_workflow_read_only_artifact():
    text = WORKFLOW.read_text(encoding='utf-8')

    assert 'workflow_dispatch' in text
    assert 'required: true' in text
    assert 'contents: read' in text
    assert 'upload-artifact' in text
    assert 'if-no-files-found: error' in text
    assert 'pytest tests' in text

    for token in ('push:', 'pull_request:', 'contents: write',
                  'action-gh-release', 'download-artifact',
                  'workflow_run', 'gh release'):
        assert token not in text, token

    markers = (
        'run typecheck',
        'frontend test',
        'run build',
        '2RPM.spec',
        '2RPM-GUI.spec',
        'tools/stage_webgui.py',
    )
    positions = [text.index(marker) for marker in markers]
    assert positions == sorted(positions)
    assert text.index('tools/build_webgui.py') < positions[3]


def test_specs_read_component_identity_paths():
    gui_strings = _strings(_parse(GUI_SPEC))
    cli_strings = _strings(_parse(CLI_SPEC))

    assert 'webgui' in gui_strings
    assert 'cli' in cli_strings
    assert 'identity_version.txt' in gui_strings
    assert 'identity_version.txt' in cli_strings


def test_cli_console_and_no_gui_dependency():
    tree = _parse(CLI_SPEC)
    calls = _execute_spec(CLI_SPEC)

    args, analysis = calls['Analysis'][0]
    assert args == (['2RPM.py'],)
    assert {
        'psutil', 'ruamel.yaml', 'onepush', 'colorama',
        'pywin32', 'win32evtlog',
    } <= set(analysis['hiddenimports'])

    exe_kwargs = calls['EXE'][0][1]
    assert exe_kwargs['console'] is True
    assert 'COLLECT' not in _called_names(tree)
    version = exe_kwargs['version']
    assert (version is None
            or Path(str(version)).resolve() == CLI_IDENTITY_VERSION_FILE)

    for text in _strings(tree):
        for token in ('webview', '2rpm_gui', 'frontend'):
            assert token not in text, (token, text)
