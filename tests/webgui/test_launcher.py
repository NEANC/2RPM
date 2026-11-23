#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""构建身份、精确 CLI 配对与独立控制台创建测试。"""

import dataclasses
import platform
import subprocess
from pathlib import Path

import pytest

from modules.version import VERSION
from modules.webgui import build_identity
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import current_identity
from modules.webgui.build_identity import identity_from_json
from modules.webgui.build_identity import identity_to_json
from modules.webgui.build_identity import read_identity_resource
from modules.webgui.build_identity import release_names
from modules.webgui.launcher import CliLocationError
from modules.webgui.launcher import LaunchResult
from modules.webgui.launcher import launch_cli
from modules.webgui.launcher import resolve_cli_command


def _source_identity():
    """返回源码模式构建身份。

    Returns:
        BuildIdentity: 版本取现有版本模块的源码身份。
    """
    return BuildIdentity(VERSION, 'source', platform.machine(), 'source')


class _Process:
    """记录被访问的进程管理方法，任何访问都视为错误。"""

    def __init__(self):
        self.touched = []

    def __getattr__(self, name):
        self.touched.append(name)
        raise AssertionError(name)


@pytest.mark.parametrize('tool', ('PyInstaller', 'Nuitka'))
@pytest.mark.parametrize('tag', ('v4.0.0', 'v4.0.0-rc.1', 'v4.0.0-build.abc'))
def test_frozen_release_pair_is_exact(tmp_path, tool, tag):
    folder = tmp_path / '发布 中文 & ! % ^'
    folder.mkdir()
    gui = folder / f'2RPM-GUI-{tool}-{tag}.exe'
    gui.touch()
    cli = folder / f'2RPM-{tool}-{tag}.exe'
    cli.touch()
    (folder / '2RPM.exe').touch()
    identity = BuildIdentity(tag, tool, 'AMD64', 'a' * 40)

    command = resolve_cli_command(
        gui, True, folder, identity, resource_reader=lambda _path: identity)

    assert command == (str(cli.resolve()),)


@pytest.mark.parametrize('tool', ('PyInstaller', 'Nuitka'))
def test_frozen_local_pair_uses_only_sibling(tmp_path, tool):
    cli = tmp_path / '2RPM.exe'
    cli.touch()
    identity = BuildIdentity('v4.0.0', tool, 'AMD64', 'a' * 40)

    command = resolve_cli_command(
        tmp_path / '2RPM-GUI.exe', True, tmp_path, identity,
        resource_reader=lambda _path: identity)

    assert command == (str(cli.resolve()),)


def test_frozen_rejects_renamed_executable(tmp_path):
    (tmp_path / '2RPM.exe').touch()
    identity = BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', 'a' * 40)

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            tmp_path / 'renamed.exe', True, tmp_path, identity,
            resource_reader=lambda _path: identity)


def test_frozen_rejects_missing_cli(tmp_path):
    gui = tmp_path / '2RPM-GUI-PyInstaller-v4.0.0.exe'
    gui.touch()
    identity = BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', 'a' * 40)

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            gui, True, tmp_path, identity,
            resource_reader=lambda _path: identity)


@pytest.mark.parametrize(
    'field', ('version', 'tool', 'architecture', 'commit'))
def test_frozen_rejects_any_identity_difference(tmp_path, field):
    tool = 'PyInstaller'
    tag = 'v4.0.0'
    gui = tmp_path / f'2RPM-GUI-{tool}-{tag}.exe'
    gui.touch()
    (tmp_path / f'2RPM-{tool}-{tag}.exe').touch()
    identity = BuildIdentity(tag, tool, 'AMD64', 'a' * 40)
    different = dataclasses.replace(identity, **{field: 'different'})

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            gui, True, tmp_path, identity,
            resource_reader=lambda _path: different)


def test_frozen_rejects_missing_cli_identity(tmp_path):
    tool = 'PyInstaller'
    tag = 'v4.0.0'
    gui = tmp_path / f'2RPM-GUI-{tool}-{tag}.exe'
    gui.touch()
    (tmp_path / f'2RPM-{tool}-{tag}.exe').touch()
    identity = BuildIdentity(tag, tool, 'AMD64', 'a' * 40)

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            gui, True, tmp_path, identity, resource_reader=lambda _path: None)


def test_frozen_does_not_search_path(tmp_path, monkeypatch):
    other = tmp_path / 'other'
    other.mkdir()
    (other / '2RPM-PyInstaller-v4.0.0.exe').touch()
    monkeypatch.setenv('PATH', str(other))
    gui = tmp_path / '2RPM-GUI-PyInstaller-v4.0.0.exe'
    gui.touch()
    identity = BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', 'a' * 40)

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            gui, True, tmp_path, identity,
            resource_reader=lambda _path: identity)


def test_source_pythonw_resolves_sibling_python(tmp_path):
    scripts = tmp_path / 'venv 中文' / 'Scripts'
    scripts.mkdir(parents=True)
    python = scripts / 'python.exe'
    python.touch()
    project = tmp_path / '项目 & ! % ^'
    project.mkdir()
    entry = project / '2RPM.py'
    entry.touch()

    command = resolve_cli_command(
        scripts / 'pythonw.exe', False, project, _source_identity())

    assert command == (str(python.resolve()), str(entry.resolve()))


def test_source_python_is_used_directly(tmp_path):
    python = tmp_path / 'python.exe'
    python.touch()
    entry = tmp_path / '2RPM.py'
    entry.touch()

    command = resolve_cli_command(
        python, False, tmp_path, _source_identity())

    assert command == (str(python.resolve()), str(entry.resolve()))


def test_source_rejects_non_python_interpreter(tmp_path):
    (tmp_path / 'renamed.exe').touch()
    (tmp_path / '2RPM.py').touch()

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            tmp_path / 'renamed.exe', False, tmp_path, _source_identity())


@pytest.mark.parametrize('missing', ('python', 'entry'))
def test_source_rejects_missing_files(tmp_path, missing):
    python = tmp_path / 'python.exe'
    entry = tmp_path / '2RPM.py'
    python.touch()
    entry.touch()
    (python if missing == 'python' else entry).unlink()

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            tmp_path / 'pythonw.exe', False, tmp_path, _source_identity())


def test_source_does_not_search_path(tmp_path, monkeypatch):
    other = tmp_path / 'bin'
    other.mkdir()
    (other / 'python.exe').touch()
    monkeypatch.setenv('PATH', str(other))
    (tmp_path / '2RPM.py').touch()

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            tmp_path / 'pythonw.exe', False, tmp_path, _source_identity())


def test_source_rejects_frozen_identity(tmp_path):
    (tmp_path / 'python.exe').touch()
    (tmp_path / '2RPM.py').touch()
    identity = BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', 'a' * 40)

    with pytest.raises(CliLocationError):
        resolve_cli_command(
            tmp_path / 'pythonw.exe', False, tmp_path, identity)


def test_missing_identity_is_rejected(tmp_path):
    with pytest.raises(CliLocationError):
        resolve_cli_command(tmp_path / 'python.exe', False, tmp_path, None)


def test_release_names_use_tool_and_version():
    assert release_names('PyInstaller', 'v4.0.0-rc.1') == (
        '2RPM-GUI-PyInstaller-v4.0.0-rc.1.exe',
        '2RPM-PyInstaller-v4.0.0-rc.1.exe')


def test_identity_json_round_trip():
    identity = BuildIdentity('v4.0.0-rc.1', 'Nuitka', 'AMD64', 'b' * 40)

    assert identity_from_json(identity_to_json(identity)) == identity


@pytest.mark.parametrize('text', (
    '',
    '{',
    'null',
    '[]',
    '"text"',
    '{"version": "v4.0.0"}',
    '{"version": "v4.0.0", "tool": "source", "architecture": "AMD64"}',
    '{"version": "v4.0.0", "tool": "source", "architecture": "AMD64",'
    ' "commit": 1}',
    '{"version": "", "tool": "source", "architecture": "AMD64",'
    ' "commit": "abc"}',
    '{"version": "v4.0.0", "tool": "source", "architecture": "AMD64",'
    ' "commit": "abc", "extra": "x"}',
))
def test_identity_json_rejects_invalid_text(text):
    assert identity_from_json(text) is None


def test_current_identity_source_mode():
    assert current_identity(frozen=False) == BuildIdentity(
        VERSION, 'source', platform.machine(), 'source')


def test_current_identity_frozen_reads_resource(monkeypatch, tmp_path):
    identity = BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', 'c' * 40)
    monkeypatch.setattr(build_identity, 'read_identity_resource',
                        lambda _path: identity)

    assert current_identity(
        frozen=True, executable=tmp_path / '2RPM-GUI.exe') == identity

    monkeypatch.setattr(build_identity, 'read_identity_resource',
                        lambda _path: None)
    assert current_identity(
        frozen=True, executable=tmp_path / '2RPM-GUI.exe') is None


def test_read_identity_resource_missing_or_invalid_returns_none(tmp_path):
    assert read_identity_resource(tmp_path / 'missing.exe') is None
    invalid = tmp_path / 'invalid.exe'
    invalid.write_bytes(b'MZ-not-a-portable-executable')
    assert read_identity_resource(invalid) is None


def test_launch_cli_builds_exact_command(tmp_path):
    command = (str(tmp_path / '目录 中文 & ! % ^' / '2RPM.exe'),)
    config_path = tmp_path / '配置 中文 & ! % ^.yaml'
    calls = []
    processes = []

    def popen(args, **kwargs):
        calls.append((args, kwargs))
        process = _Process()
        processes.append(process)
        return process

    result = launch_cli(command, config_path, popen=popen)

    assert result == LaunchResult(True, 'launched', '已创建 CLI 进程')
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == [*command, '-c', str(config_path.resolve())]
    assert kwargs['shell'] is False
    assert kwargs['cwd'] == str(Path(command[0]).resolve().parent)
    assert kwargs['creationflags'] == subprocess.CREATE_NEW_CONSOLE
    assert kwargs['close_fds'] is True
    assert kwargs['stdin'] is None
    assert kwargs['stdout'] is None
    assert kwargs['stderr'] is None
    assert 'env' not in kwargs
    assert processes[0].touched == []


def test_launch_cli_passes_environment(tmp_path):
    environment = {'PYINSTALLER_RESET_ENVIRONMENT': '1'}
    calls = []

    def popen(args, **kwargs):
        calls.append(kwargs)
        return _Process()

    launch_cli((str(tmp_path / '2RPM.exe'),), tmp_path / 'config.yaml',
               popen=popen, environment=environment)

    assert calls[0]['env'] is environment


def test_launch_cli_failure_is_safe(tmp_path):
    def popen(_args, **_kwargs):
        raise OSError('TOKEN=private-value')

    result = launch_cli(
        (str(tmp_path / '2RPM.exe'),), Path('config.yaml'), popen=popen)

    assert result == LaunchResult(False, 'launch_failed', '无法创建 CLI 进程')
    assert 'TOKEN' not in result.message
    assert 'private-value' not in result.message
