#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""核对单个或两个组件 EXE 的构建身份并建立 staging 目录与 SHA256 清单。

dirty 试包只写入 ``staging/PyInstaller/local``；清洁构建额外写入
``staging/PyInstaller/release``，release 文件名带各组件的完整版本。
"""

import argparse
import hashlib
import json
import shutil
import sys
import zlib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import identity_from_json
from modules.webgui.build_identity import read_identity_resource
from modules.webgui.build_identity import release_names
from tools.build_webgui import BuildError
from tools.build_webgui import COMPONENT_PARTS
from tools.build_webgui import frontend_dist_digest
from tools.build_webgui import load_record
from tools.build_webgui import parse_version
from tools.build_webgui import resolve_head
from tools.build_webgui import is_working_tree_dirty
from tools.build_webgui import source_tree_digest

TOOL = 'PyInstaller'
COMPONENT_NAMES = ('gui', 'cli')
STABLE_NAMES = {'gui': '2RPM-GUI.exe', 'cli': '2RPM.exe'}
STAGING_PARTS = ('staging', 'PyInstaller')


class StageError(Exception):
    """staging 无法完成；消息只含安全文案。"""


def _write_text(path, text):
    """以 UTF-8 无 BOM、LF 换行写入文本。

    Args:
        path: 目标文件。
        text: 文本内容。
    """
    path.write_text(text, encoding='utf-8', newline='\n')


def _write_json(path, data):
    """以 UTF-8 无 BOM 写入缩进 JSON。

    Args:
        path: 目标文件。
        data: 待写入的映射。
    """
    _write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n')


def _sha256(path):
    """计算文件的 SHA256 十六进制摘要。

    Args:
        path: 目标文件。

    Returns:
        str: 十六进制摘要。
    """
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_for(record, files, components=None):
    """按构建记录生成 staging 清单。

    Args:
        record: 顶层构建记录；GUI 选中时取 GUI，否则取 CLI。
        files: 已复制产物的清单条目。
        components: 组件名到身份摘要的映射。

    Returns:
        dict: 含发布判定、组件映射与文件摘要的清单。
    """
    return {
        'version': record['version'],
        'tool': record['tool'],
        'architecture': record['architecture'],
        'commit': record['commit'],
        'dirty': record['dirty'],
        'releasable': not record['dirty'],
        'source_digest': record['source_digest'],
        'frontend_digest': record['frontend_digest'],
        'components': dict(components or {}),
        'files': list(files),
    }


def verify_component(source, identity, *, resource_reader=None):
    """核对单个 EXE 存在且内嵌身份与记录一致。

    Args:
        source: 待归档的 EXE。
        identity: 构建记录对应的身份。
        resource_reader: 读取 EXE 身份的注入点。

    Raises:
        StageError: 文件缺失或身份不一致。
    """
    if not source.is_file():
        raise StageError(f'缺少构建产物：{source.name}')
    reader = read_identity_resource if resource_reader is None else resource_reader
    if reader(source) != identity:
        raise StageError(f'构建产物身份不一致：{source.name}')


def verify_embedded_frontend(executable, root):
    """逐文件比对 GUI 单文件包中的前端资源与构建输入。

    Args:
        executable: 待归档的冻结 GUI 文件。
        root: 仓库根目录。

    Raises:
        StageError: 缺少依赖、归档不可读或资源内容不一致。
    """
    try:
        from PyInstaller.archive.readers import CArchiveReader
        from PyInstaller.loader.pyimod01_archive import ArchiveReadError
    except ImportError:
        raise StageError('缺少 PyInstaller 构建依赖') from None

    directory = Path(root) / 'frontend' / 'dist'
    try:
        archive = CArchiveReader(str(executable))
        for source in directory.rglob('*'):
            if not source.is_file():
                continue
            name = 'frontend\\dist\\' + str(source.relative_to(directory))
            if archive.extract(name) != source.read_bytes():
                raise StageError('GUI 内嵌前端资源与构建输入不一致')
        expected = {
            'frontend\\dist\\' + str(source.relative_to(directory))
            for source in directory.rglob('*') if source.is_file()
        }
        actual = {name for name in archive.toc
                  if name.startswith('frontend\\dist\\')}
        if actual != expected:
            raise StageError('GUI 内嵌前端资源与构建输入不一致')
    except (ArchiveReadError, KeyError, OSError, ValueError, EOFError, zlib.error,
            TypeError):
        raise StageError('无法核验 GUI 内嵌前端资源') from None


def _load_identity(root, component):
    """读取指定组件目录下的 ``identity.json`` 并严格解析。

    Args:
        root: 仓库根目录。
        component: 组件名，gui 或 cli。

    Returns:
        BuildIdentity: 已解析的身份。

    Raises:
        StageError: 身份文件缺失或不合法。
    """
    path = (
        Path(root).joinpath(*COMPONENT_PARTS[component]) / 'identity.json')
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        raise StageError('身份文件缺失或不可读') from None
    identity = identity_from_json(text)
    if identity is None:
        raise StageError('身份文件缺失或不可读')
    return identity


def _validate_component(root, component, record, resource_reader):
    """校验单个组件的记录、身份、清洁度与产物。

    Args:
        root: 仓库根目录。
        component: 组件名，gui 或 cli。
        record: 该组件的构建记录。
        resource_reader: 读取 EXE 身份的注入点。

    Returns:
        tuple[Path, BuildIdentity]: 产物路径与其身份。

    Raises:
        StageError: 工具、身份、前端资源、源码或产物不符合要求。
    """
    if record['tool'] != TOOL:
        raise StageError('构建工具不受支持')
    identity = _load_identity(root, component)
    expected = BuildIdentity(
        record['version'], record['tool'], record['architecture'],
        record['commit'], record['product'], record['component'])
    if identity != expected:
        raise StageError('身份文件与构建记录不一致')
    if component == 'gui':
        try:
            resources_match = (
                frontend_dist_digest(root) == record['frontend_digest'])
        except (BuildError, OSError):
            resources_match = False
        if not resources_match:
            raise StageError('构建身份生成后前端资源已变化')
    if not record['dirty']:
        try:
            unchanged = (
                resolve_head(root) == record['commit']
                and not is_working_tree_dirty(root)
                and source_tree_digest(root) == record['source_digest'])
        except (BuildError, OSError):
            unchanged = False
        if not unchanged:
            raise StageError('构建身份生成后源码已变化')
    source = root / 'dist' / STABLE_NAMES[component]
    verify_component(source, identity, resource_reader=resource_reader)
    if component == 'gui':
        verify_embedded_frontend(source, root)
    return source, identity


def _copy(source, target):
    """复制产物并返回复核过摘要的清单条目。

    Args:
        source: 源 EXE。
        target: staging 目标文件。

    Returns:
        dict: 含名称、摘要与字节数的条目。

    Raises:
        StageError: 复制后摘要与源文件不一致。
    """
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        digest = _sha256(target)
        if digest != _sha256(source):
            raise StageError(f'复制后校验失败：{target.name}')
    except OSError:
        raise StageError(f'无法复制构建产物：{target.name}') from None
    return {
        'name': target.name,
        'sha256': digest,
        'bytes': target.stat().st_size,
    }


def _clear_release(directory):
    """清理 release 中可能残留的旧版本产物与清单。

    Args:
        directory: release 目录。
    """
    if not directory.is_dir():
        return
    patterns = (
        '2RPM-GUI-PyInstaller-*.exe',
        '2RPM-PyInstaller-*.exe',
        'manifest.json',
        'SHA256SUMS.txt',
    )
    for pattern in patterns:
        for path in directory.glob(pattern):
            if path.is_file():
                path.unlink(missing_ok=True)


def _stage_directory(directory, sources, targets, record, components, *,
                     clear=False):
    """把所选组件产物复制到目录并写入清单与摘要表。

    Args:
        directory: staging 目标目录。
        sources: 与 ``targets`` 对应的源文件。
        targets: 与 ``sources`` 对应的目标文件名。
        record: 顶层构建记录。
        components: 组件名到身份摘要的映射。
        clear: 写入前是否清理旧版本产物。

    Returns:
        dict: 写入的清单。
    """
    try:
        if clear:
            _clear_release(directory)
        files = [
            _copy(source, directory / name)
            for source, name in zip(sources, targets)
        ]
        manifest = manifest_for(record, files, components)
        _write_json(directory / 'manifest.json', manifest)
        _write_text(
            directory / 'SHA256SUMS.txt',
            ''.join(f'{item["sha256"]}  {item["name"]}\n' for item in files))
    except OSError:
        raise StageError(f'无法写入 staging 目录：{directory.name}') from None
    return manifest


def _select_components(components):
    """按 gui→cli 归一化组件集合并拒绝非法集合。

    Args:
        components: 请求的组件名序列。

    Returns:
        tuple[str, ...]: 归一化后的组件名。

    Raises:
        StageError: 集合为空或含未知组件。
    """
    requested = tuple(components)
    if not requested or any(name not in COMPONENT_NAMES for name in requested):
        raise StageError('组件集合不合法')
    return tuple(name for name in COMPONENT_NAMES if name in requested)


def _component_summaries(records):
    """把构建记录裁剪为清单中的组件身份摘要。

    Args:
        records: 组件名到构建记录的映射。

    Returns:
        dict: 组件名到身份字段的映射。
    """
    return {
        name: {
            'product': record['product'],
            'version': record['version'],
            'tool': record['tool'],
            'architecture': record['architecture'],
            'commit': record['commit'],
        }
        for name, record in records.items()
    }


def stage(root, version, *, components=('gui', 'cli'), resource_reader=None):
    """核对所选组件的身份与版本，按清洁度写入 local 与可选的 release。

    Args:
        root: 仓库根目录。
        version: 包含 GUI 时必须等于 GUI 记录版本；仅 CLI 时等于 CLI 记录版本。
        components: 参与 staging 的组件集合，默认同时处理 gui 与 cli。
        resource_reader: 读取 EXE 身份的注入点。

    Returns:
        dict: local 目录的清单。

    Raises:
        StageError: 记录、版本、身份、产物或 release 清洁度不符合要求。
    """
    root = Path(root).resolve()
    selected = _select_components(components)
    records = {}
    for name in selected:
        try:
            records[name] = load_record(root, name)
        except BuildError:
            raise StageError('构建记录缺失或不可读') from None
    try:
        requested = parse_version(version)
    except ValueError:
        raise StageError('版本参数不合法') from None
    reference = records['gui'] if 'gui' in records else records['cli']
    if requested != reference['version']:
        raise StageError('版本参数与构建记录不一致')

    sources = {}
    for name in selected:
        sources[name], _identity = _validate_component(
            root, name, records[name], resource_reader)

    base = root.joinpath(*STAGING_PARTS)
    release = base / 'release'
    dirty = any(record['dirty'] for record in records.values())
    if dirty and release.exists() and any(release.iterdir()):
        raise StageError('release 目录已有内容，请先清理后再试包')

    top_record = records['gui'] if 'gui' in records else records['cli']
    summaries = _component_summaries(records)
    local = base / 'local'
    manifest = _stage_directory(
        local,
        [sources[name] for name in selected],
        [STABLE_NAMES[name] for name in selected],
        top_record, summaries)
    if dirty:
        return manifest
    _stage_directory(
        release,
        [sources[name] for name in selected],
        [release_names(
            records[name]['tool'], records[name]['version'])[
                0 if name == 'gui' else 1]
         for name in selected],
        top_record, summaries, clear=True)
    return manifest


def main(argv=None):
    """命令行入口：核对并建立 staging 目录。

    Args:
        argv: 不含程序名的参数列表；None 时读取 sys.argv。

    Returns:
        int: 成功为 0，校验失败为 2。
    """
    parser = argparse.ArgumentParser(
        description='核对 2RPM GUI 与 CLI 身份并建立 PyInstaller staging')
    parser.add_argument('--version', required=True, help='完整版本')
    parser.add_argument(
        '--components', default='gui,cli',
        help='参与 staging 的组件，逗号分隔，默认 gui,cli')
    parser.add_argument('--root', default=None, help='仓库根目录')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else _ROOT
    components = tuple(
        name.strip() for name in args.components.split(',') if name.strip())
    try:
        manifest = stage(
            root, args.version, components=components)
    except StageError as error:
        print(f'staging 失败：{error}', file=sys.stderr)
        return 2
    print(
        f'staging 完成：{manifest["version"]}'
        f'（可发布={str(manifest["releasable"]).lower()}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
