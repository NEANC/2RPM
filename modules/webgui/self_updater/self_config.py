#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""自更新状态文件管理器，使用 INI 格式持久化状态机状态。"""

import configparser
import logging
import sys

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from modules.webgui.update_catalog import Candidate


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


class UpdateState:
    """自更新状态文件管理器，使用 INI 格式持久化状态机状态"""

    STATE_FILE_NAME = "update_state.ini"

    VALID_STATES = frozenset({
        "idle",
        "downloaded_verified",
        "helper_started",
        "replacing",
        "pending_new_verify",
        "verified",
        "rollback",
        "rollback_done",
        "failed_disabled",
    })

    _DEFAULTS = {
        "State": {
            "state": "idle", "last_error": "",
            "current_step": "", "message": "", "progress": "", "level": "",
            "updated_at": "",
        },
        "Files": {
            "target": "", "new_file": "", "backup_file": "",
            "runtime_dir": "", "helper_ps1": "", "update_ps1": "", "lock_file": "",
        },
        "Version": {"old_version": "", "new_version": "", "old_sha256": "", "new_sha256": ""},
        "Retry": {"retry_count": "0", "max_retry": "3"},
        "LaunchArgs": {
            "post_update_action": "start",
            "passthrough_args_json": "[]",
        },
        # 协议节不提供默认键，schema_version 仅由新版本主动写入，
        # 避免旧状态文件加载/保存后被补写默认版本而无法区分旧协议
        "Protocol": {},
    }

    def __init__(self, base_dir: Optional[str | Path] = None,
                 file_path: Optional[str | Path] = None):
        """初始化状态对象，设置默认值。

        Args:
            base_dir: 状态文件所在目录，未传时使用当前入口文件所在目录。
            file_path: 状态文件完整路径，优先级高于 base_dir。
        """
        # interpolation=None 关闭 % 占位符插值，透传参数 JSON 中可含 %APPDATA% 等
        self._config = configparser.ConfigParser(interpolation=None, strict=False)
        self._ensure_defaults()
        self._file_path = self._resolve_file_path(base_dir, file_path)

    @classmethod
    def _resolve_file_path(cls, base_dir: Optional[str | Path] = None,
                           file_path: Optional[str | Path] = None) -> Path:
        """解析状态文件路径。"""
        if file_path:
            return Path(file_path).resolve()
        if base_dir:
            return Path(base_dir).resolve() / cls.STATE_FILE_NAME
        return Path(sys.argv[0]).resolve().with_name(cls.STATE_FILE_NAME)

    def _ensure_defaults(self) -> None:
        """确保所有节和键存在"""
        for section, keys in self._DEFAULTS.items():
            if not self._config.has_section(section):
                self._config.add_section(section)
            for key, val in keys.items():
                if not self._config.has_option(section, key):
                    self._config.set(section, key, val)

    @classmethod
    def load(cls, base_dir: Optional[str | Path] = None,
             file_path: Optional[str | Path] = None) -> Optional["UpdateState"]:
        """
        从 update_state.ini 加载状态

        Args:
            base_dir: 状态文件所在目录，未传时使用当前入口文件所在目录。
            file_path: 状态文件完整路径，优先级高于 base_dir。

        Returns:
            UpdateState 实例，若文件不存在或损坏则返回 None
        """
        resolved_path = cls._resolve_file_path(base_dir, file_path)
        if not resolved_path.exists():
            return None

        state = cls(file_path=resolved_path)
        try:
            content = resolved_path.read_text(encoding='utf-8')
            # PowerShell 5.1 的 Set-Content -Encoding UTF8 会写入 BOM，须剔除
            if content.startswith('\ufeff'):
                content = content[1:]
            state._config.read_string(content)
        except (configparser.Error, OSError) as e:
            logging.getLogger("SelfUpdater").warning(f"读取状态文件失败: {e}")
            return None

        state._ensure_defaults()
        current_state = state._config.get("State", "state", fallback="idle")
        if current_state not in cls.VALID_STATES:
            logging.getLogger("SelfUpdater").warning(f"未知状态: {current_state}")
            return None
        return state

    def save(self) -> None:
        """写入更新状态文件（原子写入：先写临时文件再替换）"""
        tmp_path = self._file_path.with_suffix('.ini.tmp')
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                self._config.write(f)
            tmp_path.replace(self._file_path)
        except OSError as e:
            logging.getLogger("SelfUpdater").error(f"写入状态文件失败: {e}")
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def get(self, section: str, key: str, fallback: str = "") -> str:
        """读取状态值"""
        return self._config.get(section, key, fallback=fallback)

    def set(self, section: str, key: str, value: str) -> None:
        """设置状态值"""
        self._config.set(section, key, value)

    def transition(self, new_state: str) -> None:
        """
        执行状态转换并自动保存

        Args:
            new_state: 目标状态
        """
        if new_state not in self.VALID_STATES:
            raise ValueError(f"无效的状态转换: {new_state}")
        self._config.set("State", "state", new_state)
        self.save()

    def delete(self) -> None:
        """删除状态文件"""
        self._file_path.unlink(missing_ok=True)

    def __getitem__(self, key: str) -> str:
        """通过键名自动路由到正确的节，如 state['target'] → Files.target"""
        for section, keys in self._DEFAULTS.items():
            if key in keys:
                return self._config.get(section, key, fallback="")
        raise KeyError(key)

    def __setitem__(self, key: str, value: str) -> None:
        """通过键名自动路由到正确的节"""
        for section, keys in self._DEFAULTS.items():
            if key in keys:
                self._config.set(section, key, value)
                return
        raise KeyError(key)
