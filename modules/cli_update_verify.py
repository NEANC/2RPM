#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""CLI 自更新只读验证：校验当前可执行文件的摘要与内嵌版本。

本模块只做只读校验，不导入 SelfUpdater 整包、不联网、不写配置。
"""

import hashlib
import sys

from pathlib import Path

from modules.webgui.build_identity import read_identity_resource

# 只读验证参数标记
VERIFY_FLAG = '--self-update-verify'
SHA256_FLAG = '--expected-sha256'
VERSION_FLAG = '--expected-version'

# 退出码：0 通过、1 缺失或非法参数或读取失败、2 摘要不符、
# 3 版本不符、4 预留为 GUI 资源不可读
EXIT_OK = 0
EXIT_INVALID = 1
EXIT_DIGEST_MISMATCH = 2
EXIT_VERSION_MISMATCH = 3
EXIT_RESOURCE_UNREADABLE = 4

# 摘要长度与允许的十六进制字符
_SHA256_LENGTH = 64
_HEX_DIGITS = frozenset('0123456789abcdef')

# 摘要读取分块大小
_READ_BLOCK_SIZE = 65536


def calculate_sha256(file_path):
    """计算文件的 SHA256 十六进制摘要。

    本实现直接使用 hashlib，避免为了复用工具函数而导入 SelfUpdater 整包。

    Args:
        file_path: 目标文件路径。

    Returns:
        str: 小写十六进制摘要。

    Raises:
        OSError: 文件无法读取时抛出。
    """
    digest = hashlib.sha256()
    with Path(file_path).open('rb') as handle:
        for block in iter(lambda: handle.read(_READ_BLOCK_SIZE), b''):
            digest.update(block)
    return digest.hexdigest()


def _is_hex_digest(value):
    """判断字符串是否为 64 位十六进制摘要。

    Args:
        value: 待校验的字符串。

    Returns:
        bool: 长度与字符集均符合时返回 True。
    """
    return (
        isinstance(value, str)
        and len(value) == _SHA256_LENGTH
        and set(value.lower()) <= _HEX_DIGITS
    )


def parse_verify_args(argv):
    """解析只读验证参数，参数顺序不限。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        tuple[str, str]: 小写摘要与期望版本。

    Raises:
        ValueError: 缺失、重复、未知参数、非法摘要或空版本。
    """
    tokens = list(argv)
    values = {SHA256_FLAG: None, VERSION_FLAG: None}
    verify_requested = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == VERIFY_FLAG:
            if verify_requested:
                raise ValueError('重复参数：' + VERIFY_FLAG)
            verify_requested = True
            index += 1
            continue
        if token in values:
            if values[token] is not None:
                raise ValueError('重复参数：' + token)
            if index + 1 >= len(tokens):
                raise ValueError('缺少取值：' + token)
            value = tokens[index + 1]
            if value.startswith('-'):
                raise ValueError('取值不能以 - 开头：' + token)
            values[token] = value
            index += 2
            continue
        raise ValueError('未知参数：' + token)

    if not verify_requested:
        raise ValueError('缺少参数：' + VERIFY_FLAG)
    expected_sha256 = values[SHA256_FLAG]
    if expected_sha256 is None:
        raise ValueError('缺少参数：' + SHA256_FLAG)
    if not _is_hex_digest(expected_sha256):
        raise ValueError('摘要格式无效')
    expected_version = values[VERSION_FLAG]
    if expected_version is None:
        raise ValueError('缺少参数：' + VERSION_FLAG)
    if not expected_version.strip():
        raise ValueError('版本不能为空')
    return expected_sha256.lower(), expected_version


def verify_artifact(executable, expected_sha256, expected_version, *,
                    identity_reader=read_identity_resource,
                    sha256_func=calculate_sha256):
    """只读校验可执行文件的摘要与内嵌版本。

    Args:
        executable: 待校验的可执行文件路径。
        expected_sha256: 期望的 64 位十六进制摘要。
        expected_version: 期望的构建版本。
        identity_reader: 构建身份读取器。
        sha256_func: 摘要计算函数。

    Returns:
        int: 0 通过、1 读取失败、2 摘要不符、3 版本不符。
    """
    try:
        actual_sha256 = sha256_func(executable)
    except OSError:
        return EXIT_INVALID
    if actual_sha256.lower() != expected_sha256.lower():
        return EXIT_DIGEST_MISMATCH
    identity = identity_reader(executable)
    if identity is None:
        return EXIT_VERSION_MISMATCH
    if identity.version != expected_version:
        return EXIT_VERSION_MISMATCH
    return EXIT_OK


def handle_early(argv):
    """在普通启动前处理只读验证参数。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        int | None: 验证退出码；未请求验证时为 None。
    """
    arguments = list(argv)
    if VERIFY_FLAG not in arguments:
        return None
    try:
        expected_sha256, expected_version = parse_verify_args(arguments)
    except ValueError:
        return EXIT_INVALID
    return verify_artifact(
        sys.executable, expected_sha256, expected_version)
