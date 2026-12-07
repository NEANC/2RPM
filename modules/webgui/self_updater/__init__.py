#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""自更新模块：GUI 更新状态机、发布候选与安装事务。"""

from .self_updater import SelfUpdater
from .self_utils import (
    calculate_sha256,
    detect_package_type,
    get_exe_path,
    is_build_tag,
    is_prerelease,
    version_newer_than,
    version_to_tuple,
)

__all__ = [
    "SelfUpdater",
    "calculate_sha256",
    "detect_package_type",
    "get_exe_path",
    "is_build_tag",
    "is_prerelease",
    "version_newer_than",
    "version_to_tuple",
]
