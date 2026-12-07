#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""更新状态机的临时再导出：实现已迁移到 self_updater.self_updater。

本模块仅转发新包的公开 API，不保留任何状态机逻辑。
"""

from modules.webgui.self_updater.self_updater import CLI_EXECUTABLE_NAME
from modules.webgui.self_updater.self_updater import COMPONENTS
from modules.webgui.self_updater.self_updater import ERROR_MESSAGES
from modules.webgui.self_updater.self_updater import PHASE_AVAILABLE
from modules.webgui.self_updater.self_updater import PHASE_CANCELLED
from modules.webgui.self_updater.self_updater import PHASE_CANCELLING
from modules.webgui.self_updater.self_updater import PHASE_CHECKING
from modules.webgui.self_updater.self_updater import PHASE_CONFIRMING
from modules.webgui.self_updater.self_updater import PHASE_DOWNLOADING
from modules.webgui.self_updater.self_updater import PHASE_FAILED
from modules.webgui.self_updater.self_updater import PHASE_IDLE
from modules.webgui.self_updater.self_updater import PHASE_INSTALLED
from modules.webgui.self_updater.self_updater import PHASE_INSTALLING
from modules.webgui.self_updater.self_updater import PHASE_READY
from modules.webgui.self_updater.self_updater import PHASE_REVALIDATING
from modules.webgui.self_updater.self_updater import PHASE_VERIFYING
from modules.webgui.self_updater.self_updater import PLAN_PREFIX
from modules.webgui.self_updater.self_updater import SelfUpdater
from modules.webgui.self_updater.self_updater import UpdateCheckFailed
from modules.webgui.self_updater.self_updater import UpdateChecked
from modules.webgui.self_updater.self_updater import UpdateDownloadCancelled
from modules.webgui.self_updater.self_updater import UpdateDownloadFailed
from modules.webgui.self_updater.self_updater import UpdateDownloadFinished
from modules.webgui.self_updater.self_updater import UpdateEvent
from modules.webgui.self_updater.self_updater import UpdateInstallFinished
from modules.webgui.self_updater.self_updater import UpdateProgress
from modules.webgui.self_updater.self_updater import UpdateRecoveryFinished
from modules.webgui.self_updater.self_updater import UpdateRevalidated
from modules.webgui.self_updater.self_updater import UpdateRevalidationFailed

UpdateFlow = SelfUpdater

__all__ = [
    'CLI_EXECUTABLE_NAME',
    'COMPONENTS',
    'ERROR_MESSAGES',
    'PHASE_AVAILABLE',
    'PHASE_CANCELLED',
    'PHASE_CANCELLING',
    'PHASE_CHECKING',
    'PHASE_CONFIRMING',
    'PHASE_DOWNLOADING',
    'PHASE_FAILED',
    'PHASE_IDLE',
    'PHASE_INSTALLED',
    'PHASE_INSTALLING',
    'PHASE_READY',
    'PHASE_REVALIDATING',
    'PHASE_VERIFYING',
    'PLAN_PREFIX',
    'SelfUpdater',
    'UpdateCheckFailed',
    'UpdateChecked',
    'UpdateDownloadCancelled',
    'UpdateDownloadFailed',
    'UpdateDownloadFinished',
    'UpdateEvent',
    'UpdateFlow',
    'UpdateInstallFinished',
    'UpdateProgress',
    'UpdateRecoveryFinished',
    'UpdateRevalidated',
    'UpdateRevalidationFailed',
]
