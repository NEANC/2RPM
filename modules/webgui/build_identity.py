#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""GUI 构建身份：四字段标识、发布名与 PE 资源读取。"""

import ctypes
import json
import platform
import sys
from dataclasses import dataclass
from pathlib import Path

from modules.version import VERSION

IDENTITY_RESOURCE_NAME = '2RPM_IDENTITY'
RT_RCDATA = 10

_LOAD_LIBRARY_AS_DATAFILE = 0x00000002
_LOAD_LIBRARY_AS_IMAGE_RESOURCE = 0x00000020

_FIELDS = ('version', 'tool', 'architecture', 'commit')


@dataclass(frozen=True)
class BuildIdentity:
    """构建身份；四字段任一不同都视为不同的构建。"""

    version: str
    tool: str
    architecture: str
    commit: str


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
        str: 仅含四个身份字段的 JSON 文本。
    """
    return json.dumps(
        {name: getattr(identity, name) for name in _FIELDS},
        ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def identity_from_json(text):
    """严格解析四字段构建身份；任何不合法内容返回 None。

    Args:
        text: UTF-8 JSON 文本。

    Returns:
        BuildIdentity | None: 严格匹配时的身份；否则为 None。
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != set(_FIELDS):
        return None
    values = {}
    for name in _FIELDS:
        value = data[name]
        if type(value) is not str or not value:
            return None
        values[name] = value
    return BuildIdentity(**values)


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


def read_identity_resource(path):
    """读取候选程序内嵌的构建身份；失败一律返回 None。

    Args:
        path: 候选程序路径。

    Returns:
        BuildIdentity | None: 严格匹配时的身份；否则为 None。
    """
    try:
        raw = _read_resource_bytes(path)
    except Exception:
        return None
    if raw is None:
        return None
    try:
        return identity_from_json(raw.decode('utf-8'))
    except UnicodeDecodeError:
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
        return BuildIdentity(VERSION, 'source', platform.machine(), 'source')
    target = Path(sys.executable) if executable is None else Path(executable)
    return read_identity_resource(target)
