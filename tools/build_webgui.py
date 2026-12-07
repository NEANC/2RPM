#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""生成组件构建身份与 PyInstaller 版本资源输入。

脚本校验完整版本、提交与工作树清洁度，并把组件身份写入
``build/webgui`` 与 ``build/cli``；可向已构建 PE 嵌入身份，不执行打包。
"""

import argparse
import ctypes
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pefile

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import IDENTITY_RESOURCE_NAME
from modules.webgui.build_identity import RT_RCDATA
from modules.webgui.build_identity import identity_to_json
from modules.webgui.build_identity import read_identity_resource

TOOL = 'PyInstaller'
PRODUCT = '2RPM'
IDENTITY_KEY = '2RPM_IDENTITY'
IDENTITY_TABLE = '040904B0'
NOT_APPLICABLE = 'not-applicable'
COMPONENT_PARTS = {
    'gui': ('build', 'webgui'),
    'cli': ('build', 'cli'),
}
RECORD_FIELDS = frozenset({
    'version', 'tool', 'architecture', 'commit', 'product', 'component',
    'dirty', 'source_digest', 'frontend_digest',
})

_VERSION_PATTERN = re.compile(
    r'v\d+\.\d+\.\d+(?:[-+][0-9A-Za-z][0-9A-Za-z.\-+]*)?')
_COMMIT_PATTERN = re.compile(r'[0-9a-fA-F]{40}')

_SOURCE_PATHS = (
    '2RPM.py',
    '2RPM_gui.py',
    '2RPM.spec',
    '2RPM-GUI.spec',
    'modules',
    'tools',
    'frontend/src',
    'frontend/index.html',
    'frontend/package.json',
    'frontend/package-lock.json',
    'frontend/tsconfig.json',
    'frontend/vite.config.ts',
    'frontend/vitest.config.ts',
    'requirements.txt',
    'requirements-webgui-build.lock.txt',
    '.github/workflows/build-webgui.yml',
)


class BuildError(Exception):
    """构建输入校验失败；消息只含安全文案。"""


def parse_version(text):
    """校验完整版本，保留预发布与 build 后缀。

    Args:
        text: 用户提供的完整版本。

    Returns:
        str: 原样返回的完整版本。

    Raises:
        ValueError: 不是 ``v<主>.<次>.<修订>`` 及其合法后缀。
    """
    if not isinstance(text, str) or not _VERSION_PATTERN.fullmatch(text):
        raise ValueError('版本必须是 v<主>.<次>.<修订> 形式的完整版本')
    return text


def parse_commit(text):
    """校验 40 位十六进制提交并统一为小写。

    Args:
        text: 用户提供的提交。

    Returns:
        str: 小写提交。

    Raises:
        ValueError: 提交不是 40 位十六进制。
    """
    if not isinstance(text, str) or not _COMMIT_PATTERN.fullmatch(text):
        raise ValueError('提交必须是 40 位十六进制')
    return text.lower()


def _run_git(root, arguments):
    """在仓库根执行只读 Git 命令并返回标准输出。

    Args:
        root: 仓库根目录。
        arguments: git 子命令与参数。

    Returns:
        str: 标准输出文本。

    Raises:
        BuildError: Git 不可用或命令失败。
    """
    try:
        completed = subprocess.run(
            ['git', *arguments], cwd=str(root), capture_output=True,
            encoding='utf-8', errors='surrogateescape', check=True)
    except (OSError, subprocess.CalledProcessError):
        raise BuildError('无法读取 Git 仓库状态') from None
    return completed.stdout


def resolve_head(root):
    """读取仓库当前提交。

    Args:
        root: 仓库根目录。

    Returns:
        str: 小写 40 位提交。

    Raises:
        BuildError: 无法读取当前提交。
    """
    return _run_git(Path(root), ['rev-parse', 'HEAD']).strip().lower()


def is_working_tree_dirty(root):
    """判断工作树是否存在未提交变更。

    Args:
        root: 仓库根目录。

    Returns:
        bool: ``git status --porcelain`` 非空时为 True。

    Raises:
        BuildError: 无法读取工作树状态。
    """
    return _run_git(Path(root), ['status', '--porcelain']).strip() != ''


def source_tree_digest(root):
    """计算产品源码树摘要。

    Args:
        root: 仓库根目录。

    Returns:
        str: ``sha256:<hex>`` 形式的摘要。

    Raises:
        BuildError: 无法枚举或读取源码文件。
    """
    root = Path(root).resolve()
    output = _run_git(
        root,
        ['ls-files', '-z', '--cached', '--others', '--exclude-standard',
         '--', *_SOURCE_PATHS])
    digest = hashlib.sha256()
    for relative in sorted(name for name in output.split('\0') if name):
        digest.update(relative.encode('utf-8', 'surrogateescape'))
        digest.update(b'\0')
        candidate = root / relative
        if candidate.is_file():
            digest.update(candidate.read_bytes())
    return 'sha256:' + digest.hexdigest()


def frontend_dist_digest(root):
    """计算实际嵌入 GUI 的前端构建资源摘要。

    Args:
        root: 仓库根目录。

    Returns:
        str: 带 sha256 前缀的目录内容摘要。

    Raises:
        BuildError: 前端资源不存在或无法读取。
    """
    directory = Path(root).resolve() / 'frontend' / 'dist'
    if not (directory / 'index.html').is_file():
        raise BuildError('前端构建资源缺失')
    files = sorted(path for path in directory.rglob('*') if path.is_file())
    if not files:
        raise BuildError('前端构建资源缺失')
    digest = hashlib.sha256()
    try:
        for path in files:
            digest.update(path.relative_to(directory).as_posix().encode('utf-8'))
            digest.update(b'\0')
            content = path.read_bytes()
            digest.update(len(content).to_bytes(8, 'big'))
            digest.update(content)
    except OSError:
        raise BuildError('无法读取前端构建资源') from None
    return 'sha256:' + digest.hexdigest()


def _file_version(version):
    """从完整版本解析 Windows 文件版本四段数字。

    Args:
        version: 完整版本。

    Returns:
        tuple[int, int, int, int]: 缺失段补 0，非数字段忽略。
    """
    core = re.split(r'[-+]', version[1:], maxsplit=1)[0]
    numbers = []
    for part in core.split('.'):
        if part.isdigit():
            numbers.append(int(part))
        if len(numbers) == 4:
            break
    numbers.extend([0] * (4 - len(numbers)))
    return tuple(numbers)


def version_resource_text(version, identity_json):
    """生成 PyInstaller 可求值的版本资源表达式。

    Args:
        version: 完整版本。
        identity_json: 四字段身份 JSON 文本。

    Returns:
        str: 以 ``# UTF-8`` 开头的版本资源表达式。
    """
    numbers = _file_version(version)
    numbers_text = ', '.join(str(number) for number in numbers)
    entries = (
        (IDENTITY_KEY, identity_json),
        ('FileVersion', version),
        ('ProductVersion', version),
        ('ProductName', '2RPM'),
    )
    strings = ',\n            '.join(
        f'StringStruct({name!r}, {value!r})' for name, value in entries)
    return (
        '# UTF-8\n'
        'VSVersionInfo(\n'
        '  ffi=FixedFileInfo('
        f'filevers=({numbers_text}), prodvers=({numbers_text}), '
        'mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, '
        'date=(0,0)),\n'
        '  kids=[\n'
        f'    StringFileInfo([StringTable({IDENTITY_TABLE!r}, [\n'
        f'            {strings}\n'
        '        ])]),\n'
        '    VarFileInfo([VarStruct(\'Translation\', [1033, 1200])])\n'
        '  ]\n'
        ')'
    )


def _write_text(path, text):
    """以 UTF-8 无 BOM、LF 换行写入文本。

    Args:
        path: 目标文件。
        text: 文本内容。
    """
    path.write_text(text, encoding='utf-8', newline='\n')


def _write_component(root, component, version, commit, *, dirty, tool,
                     source_digest, frontend_digest):
    """写入单个组件的身份、版本资源与构建记录。

    Args:
        root: 仓库根目录。
        component: 组件名，gui 或 cli。
        version: 完整版本。
        commit: 40 位提交。
        dirty: 工作树是否带未提交变更。
        tool: 构建工具名称。
        source_digest: 产品源码树摘要。
        frontend_digest: 前端构建资源摘要。

    Returns:
        dict: 写入的构建记录。

    Raises:
        OSError: 目录或文件无法写入。
    """
    identity = BuildIdentity(
        version, tool, platform.machine(), commit, PRODUCT, component)
    record = {
        'version': version,
        'tool': tool,
        'architecture': identity.architecture,
        'commit': commit,
        'product': PRODUCT,
        'component': component,
        'dirty': dirty,
        'source_digest': source_digest,
        'frontend_digest': frontend_digest,
    }
    output = root.joinpath(*COMPONENT_PARTS[component])
    identity_json = identity_to_json(identity)
    output.mkdir(parents=True, exist_ok=True)
    _write_text(output / 'identity.json', identity_json)
    _write_text(
        output / 'identity_version.txt',
        version_resource_text(version, identity_json))
    _write_text(
        output / 'build-record.json',
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True))
    return record


def write_inputs(root, version, commit, *, component=None, allow_dirty=False,
                 tool=TOOL,
                 head_resolver=resolve_head,
                 dirty_checker=is_working_tree_dirty,
                 digest_resolver=source_tree_digest):
    """校验构建输入并写入所选组件的身份、版本资源与构建记录。

    Args:
        root: 仓库根目录。
        version: 完整版本。
        commit: 期望的 40 位提交。
        component: None 表示同时写入 GUI 与 CLI；gui 或 cli 只写该组件。
        allow_dirty: 是否允许带未提交变更生成试包身份。
        tool: 构建工具名称，默认 PyInstaller。
        head_resolver: 读取当前提交的注入点。
        dirty_checker: 读取工作树脏状态的注入点。
        digest_resolver: 计算源码树摘要的注入点。

    Returns:
        dict: component 为 None 时返回 GUI 记录，否则返回该组件记录。

    Raises:
        BuildError: 版本、提交、组件或清洁度不符合要求。
    """
    root = Path(root).resolve()
    try:
        clean_version = parse_version(version)
        clean_commit = parse_commit(commit)
    except ValueError as error:
        raise BuildError(str(error)) from None
    if component is not None and component not in COMPONENT_PARTS:
        raise BuildError('组件名必须是 gui 或 cli')
    if tool not in ('PyInstaller', 'Nuitka'):
        raise BuildError('构建工具必须是 PyInstaller 或 Nuitka')
    if head_resolver(root) != clean_commit:
        raise BuildError('参数提交与当前 Git HEAD 不一致')
    dirty = bool(dirty_checker(root))
    if dirty and not allow_dirty:
        raise BuildError('工作树存在未提交变更，请先提交或为试包显式允许')
    source_digest = digest_resolver(root)
    names = tuple(COMPONENT_PARTS) if component is None else (component,)
    # CLI 不打包前端资源；只有涉及 GUI 时才要求可读取的构建产物。
    frontend_digest = (
        frontend_dist_digest(root)
        if 'gui' in names else NOT_APPLICABLE)
    try:
        records = {
            name: _write_component(
                root, name, clean_version, clean_commit, dirty=dirty, tool=tool,
                source_digest=source_digest,
                frontend_digest=frontend_digest)
            for name in names
        }
    except OSError:
        raise BuildError('无法写入构建身份输入') from None
    return records['gui'] if component is None else records[component]


def load_record(root, component='gui'):
    """读取并校验指定组件已生成的构建记录。

    Args:
        root: 仓库根目录。
        component: 组件名，gui 或 cli。

    Returns:
        dict: 构建记录。

    Raises:
        BuildError: 组件名、记录缺失或字段不合法。
    """
    parts = COMPONENT_PARTS.get(component)
    if parts is None:
        raise BuildError('缺少可用的构建记录')
    path = Path(root).resolve().joinpath(*parts) / 'build-record.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise BuildError('缺少可用的构建记录') from None
    if not isinstance(data, dict) or set(data) != RECORD_FIELDS:
        raise BuildError('缺少可用的构建记录')
    if type(data['dirty']) is not bool:
        raise BuildError('缺少可用的构建记录')
    for name in RECORD_FIELDS - {'dirty'}:
        if type(data[name]) is not str or not data[name]:
            raise BuildError('缺少可用的构建记录')
    return data


def embed_identity_resource(path, identity):
    """在同卷副本写入身份，恢复附加归档并验证后原子替换。"""
    path = Path(path).resolve()
    try:
        with pefile.PE(str(path), fast_load=True) as pe:
            overlay_offset = pe.get_overlay_data_start_offset()
            overlay = pe.get_overlay() or b''
        with tempfile.TemporaryDirectory(
                prefix='.identity-', dir=path.parent) as directory:
            candidate = Path(directory) / path.name
            shutil.copy2(path, candidate)
            if overlay_offset is not None:
                with candidate.open('r+b') as stream:
                    stream.truncate(overlay_offset)
            _write_identity_resource(candidate, identity)
            with candidate.open('ab') as stream:
                stream.write(overlay)
            with pefile.PE(str(candidate), fast_load=True) as pe:
                if (pe.get_overlay() or b'') != overlay:
                    raise BuildError('PE 附加归档校验失败')
            if read_identity_resource(candidate) != identity:
                raise BuildError('PE 构建身份资源读回校验失败')
            candidate.replace(path)
    except (OSError, pefile.PEFormatError) as error:
        raise BuildError('无法安全更新 PE 构建身份资源') from error


def _write_identity_resource(path, identity):
    """只在临时 PE 上执行 Windows 资源更新。"""
    payload = identity_to_json(identity).encode('utf-8')
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    begin = kernel32.BeginUpdateResourceW
    begin.argtypes = (ctypes.c_wchar_p, ctypes.c_int)
    begin.restype = ctypes.c_void_p
    update = kernel32.UpdateResourceW
    update.argtypes = (
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p,
        ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint32)
    update.restype = ctypes.c_int
    end = kernel32.EndUpdateResourceW
    end.argtypes = (ctypes.c_void_p, ctypes.c_int)
    end.restype = ctypes.c_int
    handle = begin(str(path), False)
    if not handle:
        raise BuildError('无法打开 PE 资源进行更新')
    try:
        buffer = ctypes.create_string_buffer(payload)
        if not update(
                handle, RT_RCDATA, IDENTITY_RESOURCE_NAME, 0,
                buffer, len(payload)):
            raise BuildError('无法写入 PE 构建身份资源')
    except BaseException:
        end(handle, True)
        raise
    if not end(handle, False):
        raise BuildError('无法保存 PE 构建身份资源')


def main(argv=None):
    """命令行入口：校验输入并写入构建身份。

    Args:
        argv: 不含程序名的参数列表；None 时读取 sys.argv。

    Returns:
        int: 成功为 0，输入不合法为 2。
    """
    parser = argparse.ArgumentParser(
        description='生成 2RPM GUI 构建身份与 PyInstaller 版本资源输入')
    parser.add_argument('--version', required=True, help='完整版本')
    parser.add_argument('--commit', required=True, help='40 位提交')
    parser.add_argument('--tool', choices=('PyInstaller', 'Nuitka'), default=TOOL)
    parser.add_argument('--embed-exe', help='将身份嵌入指定的已构建 PE 文件')
    parser.add_argument(
        '--component', choices=('gui', 'cli'), default=None,
        help='只写入指定组件；默认同时写入 GUI 与 CLI')
    parser.add_argument(
        '--allow-dirty', action='store_true', help='允许带未提交变更的试包')
    parser.add_argument('--root', default=None, help='仓库根目录')
    args = parser.parse_args(argv)
    if args.embed_exe and args.component is None:
        parser.error('--embed-exe 必须指定 --component')
    root = Path(args.root).resolve() if args.root else _ROOT
    try:
        record = write_inputs(
            root, args.version, args.commit, component=args.component,
            allow_dirty=args.allow_dirty, tool=args.tool)
        if args.embed_exe:
            identity = BuildIdentity(**{
                name: record[name] for name in (
                    'version', 'tool', 'architecture', 'commit',
                    'product', 'component')})
            embed_identity_resource(args.embed_exe, identity)
    except BuildError as error:
        print(f'构建身份生成失败：{error}', file=sys.stderr)
        return 2
    if args.component is None:
        location = 'build/webgui 与 build/cli'
    else:
        location = '/'.join(COMPONENT_PARTS[args.component])
    print(
        f'构建身份已写入 {location}：{record["version"]}'
        f'（dirty={str(record["dirty"]).lower()}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
