#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""同目录 CLI 组件解析、旧精确配对与独立控制台进程创建。"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from modules.webgui.build_identity import release_names
from modules.webgui.build_identity import read_identity_resource

MISSING_CLI = '未找到匹配的 CLI 程序'
MISMATCH_IDENTITY = 'GUI 与 CLI 构建身份不一致'
MISSING_IDENTITY = 'GUI 构建身份缺失'

_SOURCE_NAMES = frozenset({'python.exe', 'pythonw.exe'})
_FROZEN_TOOLS = frozenset({'PyInstaller', 'Nuitka'})
_LOCAL_GUI_NAME = '2RPM-GUI.exe'
_LOCAL_CLI_NAME = '2RPM.exe'
_PRODUCT = '2RPM'
_GUI_COMPONENT = 'gui'
_CLI_COMPONENT = 'cli'


@dataclass(frozen=True)
class LaunchResult:
    """仅表示进程是否已创建，不表示 CLI 运行状态。"""

    created: bool
    code: str
    message: str


class CliLocationError(Exception):
    """GUI 与 CLI 无法精确配对；message 只含安全文案。"""


def _source_command(executable, project_dir, identity):
    """解析源码模式下的同环境解释器与入口。

    Args:
        executable: 当前解释器路径。
        project_dir: 项目目录。
        identity: GUI 构建身份。

    Returns:
        tuple[str, ...]: 解释器与 2RPM.py 的绝对路径。

    Raises:
        CliLocationError: 身份、解释器或入口不符合源码模式规则。
    """
    if identity.tool != 'source':
        raise CliLocationError(MISMATCH_IDENTITY)
    if executable.name.lower() not in _SOURCE_NAMES:
        raise CliLocationError(MISSING_CLI)
    if executable.name.lower() == 'pythonw.exe':
        python = executable.with_name('python.exe')
    else:
        python = executable
    entry = Path(project_dir).resolve() / '2RPM.py'
    if not python.is_file() or not entry.is_file():
        raise CliLocationError(MISSING_CLI)
    return str(python), str(entry)


def _component_command(executable, identity, resource_reader):
    """按新组件身份解析同目录稳定名 CLI。

    Args:
        executable: 当前冻结 GUI 入口。
        identity: GUI 组件构建身份。
        resource_reader: 读取候选 CLI 身份的函数。

    Returns:
        tuple[str, ...]: 唯一 CLI 的绝对路径。

    Raises:
        CliLocationError: 身份、稳定名、目标存在性或目标身份不符合规则。
    """
    if identity.tool not in _FROZEN_TOOLS:
        raise CliLocationError(MISMATCH_IDENTITY)
    if identity.product != _PRODUCT or identity.component != _GUI_COMPONENT:
        raise CliLocationError(MISMATCH_IDENTITY)
    if executable.name != _LOCAL_GUI_NAME:
        raise CliLocationError(MISSING_CLI)
    cli = executable.parent / _LOCAL_CLI_NAME
    if not cli.is_file():
        raise CliLocationError(MISSING_CLI)
    target = resource_reader(cli)
    if target is None:
        raise CliLocationError(MISSING_IDENTITY)
    if (target.product != identity.product
            or target.component != _CLI_COMPONENT
            or target.architecture != identity.architecture
            or target.tool not in _FROZEN_TOOLS):
        raise CliLocationError(MISMATCH_IDENTITY)
    return (str(cli),)


def _frozen_command(executable, identity, resource_reader):
    """按发布名与内嵌身份解析同目录 CLI。

    Args:
        executable: 当前冻结入口。
        identity: GUI 构建身份。
        resource_reader: 读取候选 CLI 身份的函数。

    Returns:
        tuple[str, ...]: 唯一 CLI 的绝对路径。

    Raises:
        CliLocationError: 名称、存在性或四字段身份不匹配。
    """
    if identity.product:
        return _component_command(executable, identity, resource_reader)
    if identity.tool not in _FROZEN_TOOLS:
        raise CliLocationError(MISMATCH_IDENTITY)
    gui_name, cli_name = release_names(identity.tool, identity.version)
    if executable.name == _LOCAL_GUI_NAME:
        expected = _LOCAL_CLI_NAME
    elif executable.name == gui_name:
        expected = cli_name
    else:
        raise CliLocationError(MISSING_CLI)
    cli = executable.parent / expected
    if not cli.is_file():
        raise CliLocationError(MISSING_CLI)
    if resource_reader(cli) != identity:
        raise CliLocationError(MISMATCH_IDENTITY)
    return (str(cli),)


def resolve_cli_command(executable, frozen, project_dir, identity, *,
                        resource_reader=None):
    """按源码解释器或冻结文件名及身份选择唯一 CLI 命令。

    Args:
        executable: 当前解释器或冻结入口路径。
        frozen: 是否处于冻结模式。
        project_dir: 源码模式的项目目录。
        identity: GUI 构建身份；缺失时拒绝。
        resource_reader: 读取 CLI 内嵌身份的注入点；默认读取 PE 资源。

    Returns:
        tuple[str, ...]: 唯一 CLI 命令。

    Raises:
        CliLocationError: 无法精确配对；不搜索 PATH，也不执行候选文件。
    """
    if identity is None:
        raise CliLocationError(MISSING_IDENTITY)
    executable = Path(executable).resolve()
    if not frozen:
        return _source_command(executable, project_dir, identity)
    reader = (
        read_identity_resource
        if resource_reader is None else resource_reader)
    return _frozen_command(executable, identity, reader)


def launch_cli(command, config_path, *, popen=None,
               environment=None):
    """只创建拥有独立控制台的 CLI，不跟踪其退出或接管标准流。

    Args:
        command: 已解析的 CLI 命令。
        config_path: 传给 CLI 的配置路径。
        popen: 进程创建入口；测试可注入替身。
        environment: 传给进程的环境变量；None 表示沿用当前环境。

    Returns:
        LaunchResult: 安全的中文创建结果。
    """
    launch = subprocess.Popen if popen is None else popen
    options = {
        'shell': False,
        'cwd': str(Path(command[0]).resolve().parent),
        'creationflags': subprocess.CREATE_NEW_CONSOLE,
        'close_fds': True,
        'stdin': None,
        'stdout': None,
        'stderr': None,
    }
    if environment is not None:
        options['env'] = environment
    try:
        launch([*command, '-c', str(Path(config_path).resolve())], **options)
    except OSError:
        return LaunchResult(False, 'launch_failed', '无法创建 CLI 进程')
    return LaunchResult(True, 'launched', '已创建 CLI 进程')
