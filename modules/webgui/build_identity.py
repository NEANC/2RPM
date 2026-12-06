#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""GUI 组件构建身份：字段标识、发布名与 PE 资源读取。"""

import ctypes
import json
import platform
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

from modules.version import VERSION

IDENTITY_RESOURCE_NAME = '2RPM_IDENTITY'
RT_RCDATA = 10
IDENTITY_VERSION_TABLE = '040904B0'

_LOAD_LIBRARY_AS_DATAFILE = 0x00000002
_LOAD_LIBRARY_AS_IMAGE_RESOURCE = 0x00000020

_FIELDS = ('version', 'tool', 'architecture', 'commit')
_COMPONENT_FIELDS = ('version', 'tool', 'architecture', 'commit',
                     'product', 'component')


@dataclass(frozen=True)
class BuildIdentity:
    """组件构建身份；旧构建只含前四字段，product 与 component 为空。"""

    version: str
    tool: str
    architecture: str
    commit: str
    product: str = ''
    component: str = ''


def release_names(tool, version):
    """返回同工具、同完整版本的 GUI 与 CLI 发布文件名。

    Args:
        tool: 冻结工具名称，取值为 PyInstaller 或 Nuitka。
        version: 完整版本，可含预发布与构建后缀。

    Returns:
        tuple[str, str]: 依次为 GUI 与 CLI 发布文件名。
    """
    return (f'2RPM-GUI-{tool}-{version}.exe',
            f'2RPM-{tool}-{version}.exe')


def identity_to_json(identity):
    """把构建身份序列化为固定字段顺序的 UTF-8 JSON 文本。

    Args:
        identity: 构建身份。

    Returns:
        str: 含六个身份字段的 JSON 文本。
    """
    return json.dumps(
        {name: getattr(identity, name) for name in _COMPONENT_FIELDS},
        ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def identity_from_json(text):
    """严格解析四字段旧身份或六字段组件身份；其他内容返回 None。

    Args:
        text: UTF-8 JSON 文本。

    Returns:
        BuildIdentity | None: 严格匹配时的身份；否则为 None。
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    keys = set(data)
    if keys == set(_FIELDS):
        names = _FIELDS
    elif keys == set(_COMPONENT_FIELDS):
        names = _COMPONENT_FIELDS
    else:
        return None
    for name in names:
        value = data[name]
        if type(value) is not str or not value:
            return None
    return BuildIdentity(**{name: data[name] for name in names})


def _load_library(kernel32, path):
    """以数据文件方式加载候选程序，不执行其代码。

    Args:
        kernel32: kernel32 动态库对象。
        path: 候选程序路径。

    Returns:
        int | None: 模块句柄；加载失败时为 None。
    """
    load = kernel32.LoadLibraryExW
    load.argtypes = (ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32)
    load.restype = ctypes.c_void_p
    handle = load(
        str(path), None,
        _LOAD_LIBRARY_AS_DATAFILE | _LOAD_LIBRARY_AS_IMAGE_RESOURCE)
    return handle or None


def _read_resource_bytes(path):
    """读取 PE 自定义资源 RT_RCDATA/2RPM_IDENTITY 的原始字节。

    Args:
        path: 候选程序路径。

    Returns:
        bytes | None: 资源内容；缺失、不可读或非 PE 时为 None。
    """
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    find = kernel32.FindResourceW
    find.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p)
    find.restype = ctypes.c_void_p
    size_of = kernel32.SizeofResource
    size_of.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    size_of.restype = ctypes.c_uint32
    load_resource = kernel32.LoadResource
    load_resource.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    load_resource.restype = ctypes.c_void_p
    lock = kernel32.LockResource
    lock.argtypes = (ctypes.c_void_p,)
    lock.restype = ctypes.c_void_p
    free = kernel32.FreeLibrary
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_int

    module = _load_library(kernel32, path)
    if module is None:
        return None
    try:
        resource = find(module, IDENTITY_RESOURCE_NAME, RT_RCDATA)
        if not resource:
            return None
        size = size_of(module, resource)
        if not size:
            return None
        handle = load_resource(module, resource)
        if not handle:
            return None
        pointer = lock(handle)
        if not pointer:
            return None
        return ctypes.string_at(pointer, size)
    finally:
        free(module)


def _read_version_string(path):
    """读取 PE 版本资源 StringFileInfo 中的身份串。

    Args:
        path: 候选程序路径。

    Returns:
        bytes | None: 身份串 UTF-8 字节；缺失、不可读或非 PE 时为 None。
    """
    try:
        version = ctypes.WinDLL('version', use_last_error=True)
    except OSError:
        return None
    get_size = version.GetFileVersionInfoSizeW
    get_size.argtypes = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32))
    get_size.restype = ctypes.c_uint32
    get_info = version.GetFileVersionInfoW
    get_info.argtypes = (
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    get_info.restype = ctypes.c_int
    query = version.VerQueryValueW
    query.argtypes = (
        ctypes.c_void_p, ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint))
    query.restype = ctypes.c_int

    size = get_size(str(path), None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not get_info(str(path), 0, size, buffer):
        return None

    def query_bytes(sub_block):
        """查询版本资源子块的原始字节。"""
        pointer = ctypes.c_void_p()
        length = ctypes.c_uint(0)
        if not query(
                buffer, sub_block, ctypes.byref(pointer), ctypes.byref(length)):
            return None
        if not pointer.value or not length.value:
            return None
        return ctypes.string_at(pointer.value, length.value)

    def query_text(sub_block):
        """查询版本资源子块的宽字符串。"""
        pointer = ctypes.c_void_p()
        length = ctypes.c_uint(0)
        if not query(
                buffer, sub_block, ctypes.byref(pointer), ctypes.byref(length)):
            return None
        if not pointer.value or not length.value:
            return None
        return ctypes.wstring_at(pointer.value, length.value).rstrip('\x00')

    tables = [IDENTITY_VERSION_TABLE]
    translation = query_bytes('\\VarFileInfo\\Translation') or b''
    for offset in range(0, len(translation) - 3, 4):
        language, codepage = struct.unpack('<HH', translation[offset:offset + 4])
        tables.append(f'{language:04X}{codepage:04X}')
    tables.append('000004B0')
    for table in dict.fromkeys(tables):
        value = query_text(
            f'\\StringFileInfo\\{table}\\{IDENTITY_RESOURCE_NAME}')
        if value:
            return value.encode('utf-8')
    return None


def read_identity_resource(path):
    """读取候选程序内嵌的构建身份；失败一律返回 None。

    先读取任务 12 约定的 RT_RCDATA 资源，再读取版本资源中的身份串，
    两条路径都要求严格四字段旧身份或六字段组件身份 JSON。

    Args:
        path: 候选程序路径。

    Returns:
        BuildIdentity | None: 严格匹配时的身份；否则为 None。
    """
    for reader in (_read_resource_bytes, _read_version_string):
        try:
            raw = reader(path)
        except Exception:
            continue
        if raw is None:
            continue
        try:
            text = raw.decode('utf-8')
        except (UnicodeDecodeError, AttributeError):
            continue
        identity = identity_from_json(text)
        if identity is not None:
            return identity
    return None


def current_identity(*, frozen, executable=None):
    """返回当前进程的构建身份。

    Args:
        frozen: 是否处于冻结模式。
        executable: 冻结模式读取身份的入口；None 时使用 sys.executable。

    Returns:
        BuildIdentity | None: 源码身份或内嵌身份；缺失时为 None。
    """
    if not frozen:
        return BuildIdentity(
            VERSION, 'source', platform.machine(), 'source', '2RPM', 'gui')
    target = Path(sys.executable) if executable is None else Path(executable)
    return read_identity_resource(target)
