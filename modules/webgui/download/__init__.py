#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""独立下载模块。"""

from .manager import DownloadError
from .manager import DownloadManager
from .manager import download_file

__all__ = ["DownloadManager", "DownloadError", "download_file"]
