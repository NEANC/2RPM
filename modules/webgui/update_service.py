#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""按受检候选复用本地下载器下载产物并复核大小、摘要与身份。"""

import logging

from pathlib import Path

from .build_identity import read_identity_resource
from .download import DownloadManager
from .self_updater.self_utils import calculate_sha256


class UpdateDownloadError(RuntimeError):
    """下载、摘要或身份复核失败。"""


def _create_manager(destination):
    """惰性构造下载管理器，便于测试替换。

    Args:
        destination: 目标文件路径；其父目录作为下载临时目录。

    Returns:
        DownloadManager: 代理为空、日志接当前模块的下载管理器。
    """
    return DownloadManager(
        proxy='',
        temp_folder=str(Path(destination).parent),
        logger=logging.getLogger(__name__),
    )


def download_candidate(candidate, destination, *, on_progress=None):
    """下载候选产物并复核大小、摘要与内嵌身份。

    Args:
        candidate: 发布候选。
        destination: 下载保存路径。
        on_progress: 可选进度回调，签名为
            ``(completed_bytes: int, total_bytes: int | None) -> None``。

    Returns:
        Path: 校验通过的下载路径。

    Raises:
        UpdateDownloadError: 下载失败或大小、摘要、身份不符。
    """
    target = Path(destination)
    manager = _create_manager(target)
    success = manager.download_file_with_progress(
        candidate.url,
        str(target),
        on_progress=on_progress,
        console_progress=False,
    )
    if not success:
        # 下载失败保留文件，允许下次按 Range 续传
        raise UpdateDownloadError(f'下载失败: {candidate.asset_name}')
    if not target.is_file():
        raise UpdateDownloadError(f'下载文件缺失: {candidate.asset_name}')
    actual_size = target.stat().st_size
    if actual_size != candidate.size:
        target.unlink(missing_ok=True)
        raise UpdateDownloadError(
            f'文件大小不符: 期望 {candidate.size}，实际 {actual_size}')
    if calculate_sha256(target).lower() != candidate.sha256.lower():
        target.unlink(missing_ok=True)
        raise UpdateDownloadError('文件摘要不符')
    identity = read_identity_resource(target)
    if identity is None:
        target.unlink(missing_ok=True)
        raise UpdateDownloadError('无法读取内嵌构建身份')
    if (identity.version != candidate.version
            or identity.product != '2RPM'
            or identity.component != candidate.component
            or identity.tool != candidate.tool
            or identity.architecture != candidate.architecture):
        target.unlink(missing_ok=True)
        raise UpdateDownloadError('内嵌构建身份与候选不符')
    return target
