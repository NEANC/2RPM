#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""按受检候选复用本地下载器下载产物并复核大小、摘要与身份。"""

from .download import DownloadError
from .download import download_file
from .self_updater.self_utils import validate_candidate_file


class UpdateDownloadError(RuntimeError):
    """下载、摘要或身份复核失败。"""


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
    try:
        target = download_file(
            candidate.url,
            destination,
            on_progress=on_progress,
        )
        return validate_candidate_file(candidate, target)
    except (DownloadError, ValueError) as error:
        raise UpdateDownloadError(str(error)) from error
