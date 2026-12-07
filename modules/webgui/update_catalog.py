#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""发布候选的临时再导出：实现已迁移到 self_updater.catalog。

本模块仅转发新包的公开 API，不保留任何发布筛选逻辑。
"""

from modules.webgui.self_updater.catalog import COMPONENTS
from modules.webgui.self_updater.catalog import Candidate
from modules.webgui.self_updater.catalog import DIGEST_PATTERN
from modules.webgui.self_updater.catalog import KNOWN_ARCHITECTURES
from modules.webgui.self_updater.catalog import KNOWN_TOOLS
from modules.webgui.self_updater.catalog import RELEASES_PER_PAGE
from modules.webgui.self_updater.catalog import RELEASES_URL
from modules.webgui.self_updater.catalog import REQUEST_TIMEOUT
from modules.webgui.self_updater.catalog import TAG_PREFIXES
from modules.webgui.self_updater.catalog import USER_AGENT
from modules.webgui.self_updater.catalog import VERSION_PATTERN
from modules.webgui.self_updater.catalog import UpdateCatalogError
from modules.webgui.self_updater.catalog import fetch_releases
from modules.webgui.self_updater.catalog import find_updates

__all__ = [
    'COMPONENTS',
    'Candidate',
    'DIGEST_PATTERN',
    'KNOWN_ARCHITECTURES',
    'KNOWN_TOOLS',
    'RELEASES_PER_PAGE',
    'RELEASES_URL',
    'REQUEST_TIMEOUT',
    'TAG_PREFIXES',
    'USER_AGENT',
    'VERSION_PATTERN',
    'UpdateCatalogError',
    'fetch_releases',
    'find_updates',
]
