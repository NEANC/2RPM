#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""自更新模块工具函数：版本比较与 SHA256 计算。"""

import hashlib
import re

from pathlib import Path
from typing import Tuple

from ..build_identity import read_identity_resource


def calculate_sha256(file_path: Path) -> str:
    """计算文件的 SHA256 哈希值"""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(65536), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


def validate_candidate_file(candidate, path: Path) -> Path:
    """校验暂存副本的大小、摘要与内嵌构建身份。

    调用方负责只传入本次下载或暂存副本；任一校验失败会删除该文件，
    不会删除安装目标或备份。候选与身份字段按鸭子类型读取，不依赖
    发布目录模块。

    Args:
        candidate: 发布候选，提供 size、sha256、version、component、
            tool、architecture 属性。
        path: 待校验的暂存副本路径，必须是普通文件。

    Returns:
        Path: 校验通过的同一路径。

    Raises:
        ValueError: 路径非普通文件、大小/摘要不符或身份不匹配。
    """
    target = Path(path)
    if target.is_symlink():
        target.unlink(missing_ok=True)
        raise ValueError(f'暂存副本不是普通文件: {target}')
    if not target.is_file():
        raise ValueError(f'暂存副本不存在或不是普通文件: {target}')
    actual_size = target.stat().st_size
    expected_size = getattr(candidate, 'size', None)
    if actual_size != expected_size:
        target.unlink(missing_ok=True)
        raise ValueError(
            f'文件大小不符: 期望 {expected_size}，实际 {actual_size}')
    expected_sha256 = str(getattr(candidate, 'sha256', '')).lower()
    if calculate_sha256(target).lower() != expected_sha256:
        target.unlink(missing_ok=True)
        raise ValueError('文件摘要不符')
    identity = read_identity_resource(target)
    if identity is None:
        target.unlink(missing_ok=True)
        raise ValueError('无法读取内嵌构建身份')
    expected_identity = (
        ('version', getattr(candidate, 'version', None)),
        ('product', '2RPM'),
        ('component', getattr(candidate, 'component', None)),
        ('tool', getattr(candidate, 'tool', None)),
        ('architecture', getattr(candidate, 'architecture', None)),
    )
    if any(getattr(identity, name, None) != value
           for name, value in expected_identity):
        target.unlink(missing_ok=True)
        raise ValueError('内嵌构建身份与候选不符')
    return target


def version_to_tuple(v: str) -> Tuple[int, ...]:
    """将版本号字符串转换为元组用于比较，兼容 vX.Y.Z 和 vX.Y.Z-prerelease.N"""
    try:
        v = v.lstrip('v').split('-')[0]
        return tuple(map(int, v.split('.')))
    except Exception:
        return ()


def is_prerelease(v: str) -> bool:
    """检查版本号是否为预发布版本"""
    return bool(re.search(r'-(alpha|beta|rc)', v, re.IGNORECASE))


def prerelease_weight(v: str) -> Tuple[int, int]:
    """返回预发布权重：alpha=(1, N), beta=(2, N), rc=(3, N)，缺数字时 N=0"""
    WEIGHT_MAP = {'alpha': 1, 'beta': 2, 'rc': 3}
    match = re.search(r'-(alpha|beta|rc)(?:[-.]?(\d+))?', v, re.IGNORECASE)
    if not match:
        return (0, 0)
    kind = match.group(1).lower()
    num = int(match.group(2)) if match.group(2) else 0
    return (WEIGHT_MAP.get(kind, 0), num)


def version_newer_than(current: str, latest: str) -> bool:
    """
    比较版本号，latest 是否比 current 新

    预发布 → 正式版始终视为升级
    alpha < beta < rc < stable
    """
    cur_tuple = version_to_tuple(current)
    lat_tuple = version_to_tuple(latest)
    if not cur_tuple or not lat_tuple:
        return False

    if cur_tuple < lat_tuple:
        return True
    if cur_tuple > lat_tuple:
        return False

    cur_pre = is_prerelease(current)
    lat_pre = is_prerelease(latest)

    if not cur_pre and lat_pre:
        return False
    if cur_pre and not lat_pre:
        return True
    if cur_pre and lat_pre:
        return prerelease_weight(latest) > prerelease_weight(current)
    return False
