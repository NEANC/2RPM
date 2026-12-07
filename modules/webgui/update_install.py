#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""安装事务兼容再导出：实现已迁移到 self_updater.install。

本模块仅转发新包的 API 与常量，并暂留 ``helper_source_path`` 供入口
校验打包资源；不保留任何事务逻辑。
"""

from modules.webgui import runtime
from modules.webgui.self_updater.install import (
    COMPONENT_ORDER,
    GUI_WAIT_SECONDS,
    HELPER_NAME,
    PLAN_DIGEST_NAME,
    PLAN_NAME,
    PRODUCTION_INSTALL_ENABLED,
    SCHEMA,
    STABLE_NAMES,
    STATE_NAME,
    TRANSACTION_DIR_NAME,
    UpdateInstallError,
    discard_transaction,
    inspect_installation,
    prepare_install,
    request_recovery,
    start_install,
    wait_for_ready,
    wait_for_terminal,
)
from modules.webgui.self_updater.self_config import InstallMember, InstallPlan

__all__ = [
    'COMPONENT_ORDER',
    'GUI_WAIT_SECONDS',
    'HELPER_NAME',
    'InstallMember',
    'InstallPlan',
    'PLAN_DIGEST_NAME',
    'PLAN_NAME',
    'PRODUCTION_INSTALL_ENABLED',
    'SCHEMA',
    'STABLE_NAMES',
    'STATE_NAME',
    'TRANSACTION_DIR_NAME',
    'UpdateInstallError',
    'discard_transaction',
    'helper_source_path',
    'inspect_installation',
    'prepare_install',
    'request_recovery',
    'start_install',
    'wait_for_ready',
    'wait_for_terminal',
]


def helper_source_path():
    """返回可信 Helper 模板位置，兼容源码与打包布局。

    Returns:
        Path: 仓库内或打包数据根下的 Helper 脚本路径。
    """
    return runtime.bundle_root() / 'modules' / 'webgui' / HELPER_NAME
