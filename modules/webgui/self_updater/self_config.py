#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""自更新安装模型与常量。"""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.webgui.self_updater.catalog import Candidate


PRODUCTION_INSTALL_ENABLED = False
GUI_WAIT_SECONDS = 120
TRANSACTION_DIR_NAME = '.2rpm-update'
HELPER_NAME = 'update_helper.ps1'
PLAN_NAME = 'plan.json'
PLAN_DIGEST_NAME = 'plan.sha256'
STATE_NAME = 'state.ini'
SCHEMA = 1
STABLE_NAMES = {'gui': '2RPM-GUI.exe', 'cli': '2RPM.exe'}
COMPONENT_ORDER = ('cli', 'gui')


@dataclass(frozen=True)
class InstallMember:
    """单个组件的安装成员：受检候选、稳定目标与事务内暂存/备份。

    Attributes:
        candidate: 已下载并复核的发布候选。
        target: 安装目录内按稳定名解析的目标文件。
        staged: 事务目录内复验后的新版本副本。
        backup: 事务目录内旧目标独立备份路径。
        old_sha256: 目标现有文件的 SHA256。
        old_size: 目标现有文件字节数。
    """

    candidate: 'Candidate'
    target: Path
    staged: Path
    backup: Path
    old_sha256: str
    old_size: int


@dataclass(frozen=True)
class InstallPlan:
    """冻结的安装计划，由 Helper 从事务目录重读并独立复核。

    Attributes:
        plan_id: 32 位十六进制事务标识。
        install_root: 规范化安装根目录。
        members: 固定 cli→gui 顺序的安装成员。
        initiator_pid: 发起安装的 GUI 进程 PID。
        initiator_created_at: 发起进程创建时间（epoch 秒字符串）。
        restart_gui: 是否重新启动界面。
        config_path: 当前配置文件路径；新建草稿为 None。
    """

    plan_id: str
    install_root: Path
    members: tuple[InstallMember, ...]
    initiator_pid: int
    initiator_created_at: str
    restart_gui: bool
    config_path: Path | None
