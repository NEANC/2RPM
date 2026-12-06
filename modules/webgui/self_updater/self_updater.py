#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""
自更新器核心模块。

负责：
  - 从 GitHub Release 获取最新版本信息
  - 版本比较（支持 pre-release 语义）
  - 下载新版本 exe 并校验 SHA256
  - 生成 PowerShell 脚本完成热替换
  - 新版健康检查验证
  - 失败回滚

可移植到其他项目，通过构造函数注入参数即可。
"""

import configparser
import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import requests

from pathlib import Path
from typing import Callable, Dict, List, Literal, Mapping, Optional, Tuple

from ..download import DownloadManager

from .ps1_fragments import generate_common_base_functions_ps1
from .ps1_fragments import generate_common_state_functions_ps1
from .ps1_fragments import generate_helper_argument_functions_ps1
from .ps1_fragments import generate_helper_file_cleanup_functions_ps1
from .ps1_fragments import generate_helper_launch_args_functions_ps1
from .ps1_fragments import generate_helper_lifecycle_functions_ps1
from .ps1_fragments import generate_helper_main_flow_ps1
from .ps1_fragments import generate_helper_retry_functions_ps1
from .ps1_fragments import generate_move_with_retry_ps1
from .ps1_fragments import generate_sha256_function_ps1
from .self_config import UpdateState
from .self_utils import (
    calculate_sha256,
    detect_package_type,
    get_exe_path,
    is_build_tag,
    version_newer_than,
    version_to_tuple,
)


def _get_existing_retry_count(base_dir: Optional[Path] = None) -> str:
    """读取已存在的 update_state.ini 中的 retry_count，若无则返回 '0'"""
    existing = UpdateState.load(base_dir=base_dir)
    if existing:
        return existing.get("Retry", "retry_count", fallback="0")
    return "0"


class SelfUpdater:
    """自更新器，负责自我更新检查、下载、替换、回滚"""

    _APP_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")
    _WINDOWS_RESERVED_NAMES = {
        "CON", "NUL", "AUX", "PRN",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    }
    _UPDATE_CACHE_MARKER_FILE = ".self_updater_cache"
    _UPDATE_CACHE_MARKER_CONTENT = "self_updater_update_cache_v1\n"
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
    # 自更新流程内部占用的命令行参数，不允许被透传白名单授权给主程序
    _INTERNAL_ARG_SPECS = {
        "--update": "flag",
        "--update-force": "flag",
        "--self-update-verify": "flag",
        "--self-update-cleanup": "flag",
        "--self-update-cleanup-parent-pid": "value",
        "--expected-sha256": "value",
        "--expected-version": "value",
        "--retry-update": "flag",
        "--update-failed": "flag",
    }

    def __init__(self, github_repo: str, asset_pattern: str, app_name: str,
                 current_version: str, proxy: str,
                 logger: logging.Logger,
                 temp_folder: Optional[str] = None,
                 download_func: Optional[Callable[[str, str], bool]] = None,
                 self_update_channel: str = 'preview',
                 is_bundled: Optional[bool] = None,
                 package_type: Optional[str] = None,
                 post_update_action: Literal["start", "exit"] = "start",
                 passthrough_args_whitelist: Optional[
                     Mapping[str, Literal["flag", "value"]]
                 ] = None):
        """
        初始化自更新器

        Args:
            github_repo: GitHub 仓库（格式 "owner/repo"）
            asset_pattern: exe asset 文件名正则模式
            app_name: 应用名称（用于 PS1 脚本和缓存目录命名）
            current_version: 当前版本号（如 v1.0.0）
            proxy: 代理地址（空字符串表示无代理）
            temp_folder: 基础运行时目录；不传则默认使用 LOCALAPPDATA，失败时回退程序目录
            logger: 日志记录器
            download_func: 下载回调 (url, save_path) -> bool，不传则使用内置下载后端
            self_update_channel: 更新通道 ('preview', 'stable')
            is_bundled: 外部预检测的是否为打包程序（可选）
            package_type: 外部预检测的打包方式（可选）
            post_update_action: 更新完成后的启动动作（'start' 启动新版本，'exit' 直接退出）
            passthrough_args_whitelist: 允许透传给主程序的命令行参数白名单，
                形如 {"--config": "value", "--portable": "flag"}，不传则为空
        """
        self._validate_app_name(app_name)
        self._validate_post_update_action(post_update_action)
        self._validate_passthrough_args_whitelist(passthrough_args_whitelist)
        self.github_repo = github_repo
        self.asset_regex = re.compile(asset_pattern)
        self.app_name = app_name
        self.current_version = current_version
        self.proxy = proxy
        self.logger = logger
        self.temp_folder = self._resolve_temp_folder(temp_folder)
        self._download_func = download_func or self._default_download
        self.self_update_channel = self_update_channel
        self._is_bundled = is_bundled
        self._package_type = package_type
        self.post_update_action = post_update_action
        self.passthrough_args_whitelist = dict(passthrough_args_whitelist or {})

    @classmethod
    def _validate_app_name(cls, app_name: str) -> None:
        """校验应用名称只能包含安全的文件名字符。"""
        app_name_base = app_name.split(".", 1)[0].upper() if app_name else ""
        invalid_name = (
            not app_name
            or not cls._APP_NAME_PATTERN.fullmatch(app_name)
            or app_name.strip(".") == ""
            or app_name.startswith(".")
            or app_name.endswith(".")
            or app_name_base in cls._WINDOWS_RESERVED_NAMES
        )
        if invalid_name:
            raise ValueError(
                "app_name 只能包含英文字母、数字、下划线、点和连字符，"
                "且不能为纯点号、首尾点号或 Windows 保留设备名"
            )

    @classmethod
    def _validate_post_update_action(cls, post_update_action: str) -> None:
        """校验更新后启动动作只能是 start 或 exit。"""
        if post_update_action not in ("start", "exit"):
            raise ValueError(
                f"post_update_action 只能是 'start' 或 'exit'，"
                f"当前为 {post_update_action!r}"
            )

    @classmethod
    def _validate_passthrough_args_whitelist(cls, whitelist) -> None:
        """校验透传参数白名单：Mapping、参数名与规格值格式。"""
        if whitelist is None:
            return
        if not isinstance(whitelist, Mapping):
            raise ValueError("passthrough_args_whitelist 必须是 Mapping 类型")
        for arg_name, spec in whitelist.items():
            if not cls._is_valid_arg_name(arg_name):
                raise ValueError(f"非法透传参数名: {arg_name!r}")
            if spec not in ("flag", "value"):
                raise ValueError(
                    f"非法透传参数规格: {arg_name!r}={spec!r}，"
                    f"只能是 'flag' 或 'value'"
                )

    @staticmethod
    def _is_valid_arg_name(arg_name: str) -> bool:
        """校验透传参数名以 -- 开头且不含 =、空白或控制字符。"""
        return (
            isinstance(arg_name, str)
            and arg_name.startswith("--")
            and len(arg_name) > 2
            and "=" not in arg_name
            and not any(c.isspace() or ord(c) < 32 or c == "\x7f" for c in arg_name)
        )

    def _resolve_temp_folder(self, temp_folder: Optional[str]) -> str:
        """解析自更新临时目录，优先使用 LOCALAPPDATA，失败时回退程序目录。"""
        if temp_folder:
            return temp_folder

        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            local_dir = Path(local_appdata) / self.app_name / "SelfUpdate"
            try:
                local_dir.mkdir(parents=True, exist_ok=True)
                return str(local_dir)
            except OSError as e:
                self.logger.warning(f"创建 LOCALAPPDATA 自更新目录失败，将回退程序目录: {e}")

        program_dir = Path(sys.argv[0]).resolve().parent
        return str(program_dir / "SelfUpdate")

    def _resolve_runtime_dir(self, new_version: str) -> Path:
        """解析本次更新运行时目录。"""
        return Path(self.temp_folder) / new_version

    def _build_update_runtime_paths(self, current_exe: Path,
                                    new_version: str) -> Dict[str, Path]:
        """构建本次更新涉及的运行时路径。"""
        program_dir = current_exe.parent
        temp_folder = Path(self.temp_folder)
        runtime_dir = self._resolve_runtime_dir(new_version)
        return {
            "program_dir": program_dir,
            "state_file": program_dir / UpdateState.STATE_FILE_NAME,
            "log_file": program_dir / "update.log",
            "temp_folder": temp_folder,
            "runtime_dir": runtime_dir,
            "helper_ps1": runtime_dir / f"{self.app_name}_Update_Helper.ps1",
            "update_ps1": runtime_dir / f"{self.app_name}_Update.ps1",
            "lock_file": runtime_dir / "update_started.lock",
            "new_file": runtime_dir / f"{current_exe.stem}.new.exe",
            "backup_file": runtime_dir / f"{current_exe.stem}.backup.exe",
        }

    def _default_download(self, url: str, save_path: str) -> bool:
        """使用独立下载模块执行默认下载。"""
        manager = DownloadManager(
            proxy=self.proxy,
            temp_folder=self.temp_folder,
            logger=self.logger,
        )
        return manager.download_file_with_progress(url, save_path)

    def _resolve_channel(self) -> str:
        """解析通道配置，兼容旧值"""
        if self.self_update_channel in ('preview', 'release'):
            return 'preview'
        if self.self_update_channel in ('stable', 'latest'):
            return 'stable'
        return 'preview'

    def _make_headers(self) -> Dict[str, str]:
        """构建请求头"""
        return {'User-Agent': self.app_name}

    def _make_proxies(self) -> Optional[Dict[str, str]]:
        """构建代理配置"""
        return {'http': self.proxy, 'https': self.proxy} if self.proxy else None

    def _fetch_latest_release(self) -> Optional[Dict]:
        """从 GitHub API 获取最新 release 信息"""
        try:
            headers = self._make_headers()
            proxies = self._make_proxies()
            channel = self._resolve_channel()

            if channel == 'preview':
                api_url = f"https://api.github.com/repos/{self.github_repo}/releases"
                response = requests.get(api_url, headers=headers, proxies=proxies, timeout=30)
                response.raise_for_status()
                release_info = self._select_preview_release(response.json())
                if not release_info:
                    self.logger.error("未找到任何有效的 release")
                    return None
            else:
                api_url = f"https://api.github.com/repos/{self.github_repo}/releases/latest"
                response = requests.get(api_url, headers=headers, proxies=proxies, timeout=30)
                response.raise_for_status()
                release_info = response.json()

            self.logger.debug(f"GitHub 版本: {release_info.get('tag_name', 'Unknown')}")
            return release_info
        except requests.RequestException as e:
            self.logger.critical(f"获取 GitHub release 信息失败: {e}")
            return None
        except Exception as e:
            self.logger.critical(f"获取 GitHub release 时出错: {e}")
            return None

    def _select_preview_release(self, releases: List[Dict]) -> Optional[Dict]:
        """从 preview release 列表中选择语义版本最高的可用版本。"""
        selected = None
        for release in releases:
            tag_name = release.get('tag_name', '')
            if release.get('draft') or is_build_tag(tag_name) or not version_to_tuple(tag_name):
                continue
            if selected is None or version_newer_than(selected.get('tag_name', ''), tag_name):
                selected = release
        return selected

    def _get_asset_sha256(self, release_info: Dict, asset_name: str) -> str:
        """从 release 的 assets 和 body 中提取指定文件的 SHA256"""
        assets = release_info.get('assets', [])
        for asset in assets:
            if asset.get('name') == asset_name:
                digest = asset.get('digest', '')
                if digest.startswith('sha256:'):
                    return digest[7:]
        body = release_info.get('body', '')
        for line in body.split('\n'):
            if asset_name in line and 'sha256' in line.lower():
                match = re.search(r'[0-9a-f]{64}', line.lower())
                if match:
                    return match.group(0)
        return ""

    def _match_asset(self, release_info: Dict,
                     package_type: str) -> Tuple[str, str]:
        """从 release assets 中匹配对应打包方式的 exe 文件"""
        primary_keyword = package_type
        secondary_keyword = "PyInstaller" if package_type == "Nuitka" else "Nuitka"
        assets = release_info.get('assets', [])

        for asset in assets:
            asset_name = asset.get('name', '')
            if self.asset_regex.match(asset_name) and primary_keyword in asset_name:
                self.logger.info(f"找到 {primary_keyword} 版本: {asset_name}")
                return asset.get('browser_download_url', ''), asset_name

        for asset in assets:
            asset_name = asset.get('name', '')
            if self.asset_regex.match(asset_name) and secondary_keyword in asset_name:
                self.logger.info(
                    f"未找到 {primary_keyword} 版本，降级使用 {secondary_keyword} 版本: {asset_name}"
                )
                return asset.get('browser_download_url', ''), asset_name

        self.logger.critical("未找到符合命名规范的 exe 文件")
        return '', ''

    def _match_asset_exact(self, release_info: Dict,
                           package_type: str) -> Tuple[str, str]:
        """从 release assets 中精确匹配指定打包方式的 exe 文件。"""
        assets = release_info.get('assets', [])
        for asset in assets:
            asset_name = asset.get('name', '')
            if self.asset_regex.match(asset_name) and package_type in asset_name:
                self.logger.info(f"找到 {package_type} 版本: {asset_name}")
                return asset.get('browser_download_url', ''), asset_name

        self.logger.warning(f"未找到 {package_type} 版本的当前 release exe 文件")
        return '', ''

    def _fetch_current_release_sha256(self, package_type: str) -> str:
        """从 GitHub API 获取当前版本的 exe asset 的 SHA256"""
        try:
            api_url = (
                f"https://api.github.com/repos/{self.github_repo}"
                f"/releases/tags/{self.current_version}"
            )
            headers = self._make_headers()
            proxies = self._make_proxies()

            response = requests.get(api_url, headers=headers, proxies=proxies, timeout=30)
            if response.status_code == 404:
                self.logger.debug("tag 名称精确匹配未找到，遍历查找...")
                release_info = self._match_release_by_tag(headers, proxies)
            else:
                response.raise_for_status()
                release_info = response.json()

            if not release_info:
                self.logger.warning(
                    f"GitHub 上未找到当前版本 {self.current_version} 的 release"
                )
                return ""

            _, exe_name = self._match_asset_exact(release_info, package_type)
            if not exe_name:
                return ""

            return self._get_asset_sha256(release_info, exe_name)
        except requests.RequestException as e:
            self.logger.warning(f"获取当前版本 SHA256 失败: {e}")
            return ""

    def _match_release_by_tag(self, headers: dict,
                               proxies: dict) -> Optional[Dict]:
        """遍历 releases 列表，按 tag_name 大小写不敏感匹配当前版本"""
        try:
            api_url = f"https://api.github.com/repos/{self.github_repo}/releases"
            params = {'per_page': 50}
            response = requests.get(api_url, headers=headers, proxies=proxies,
                                    params=params, timeout=30)
            response.raise_for_status()
            for release in response.json():
                if release.get('draft'):
                    continue
                if release.get('tag_name', '').lower() == self.current_version.lower():
                    return release
        except requests.RequestException as e:
            self.logger.debug(f"遍历 releases 匹配失败: {e}")
        return None

    # ── 公共方法 ──

    def _check_system_environment(self) -> bool:
        """
        检查当前系统是否支持自我更新：
          - Windows 操作系统
          - PowerShell 5.1 或更高版本
        """
        if sys.platform != 'win32':
            self.logger.critical("自我更新仅支持 Windows 操作系统")
            return False

        try:
            result = subprocess.run(
                ['powershell.exe', '-NoProfile', '-Command', '$PSVersionTable.PSVersion.Major'],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode != 0:
                self.logger.critical("无法获取 PowerShell 版本信息")
                return False
            major_ver = int(result.stdout.strip())
            if major_ver < 5:
                self.logger.critical(
                    f"PowerShell 版本过低: {major_ver}.x，需要 5.1 或更高版本"
                )
                return False
            self.logger.debug(f"PowerShell 版本: {major_ver}.x，环境检查通过")
        except (ValueError, subprocess.TimeoutExpired) as e:
            self.logger.critical(f"检测 PowerShell 版本失败: {e}")
            return False

        return True

    @staticmethod
    def _is_missing_separated_value(argv: List[str], index: int) -> bool:
        """判断 value 参数的分离值是否缺失。"""
        if index + 1 >= len(argv):
            return True
        next_token = argv[index + 1]
        return next_token == "--" or bool(re.fullmatch(r"--[^=]+(?:=.*)?", next_token))

    def _collect_passthrough_args(self, argv: List[str]) -> List[str]:
        """按白名单采集允许传给新版正常入口的参数。"""
        collected = []
        index = 0
        while index < len(argv):
            token = argv[index]
            if token == "--":
                break
            name, separator, inline_value = token.partition("=")
            internal_spec = self._INTERNAL_ARG_SPECS.get(name)
            allowed_spec = self.passthrough_args_whitelist.get(name)
            spec = internal_spec or allowed_spec
            if spec == "flag":
                if not separator and internal_spec is None:
                    collected.append(token)
                index += 1
                continue
            if spec == "value":
                if separator:
                    if internal_spec is None:
                        if any(char in inline_value for char in "\r\n\0"):
                            self.logger.warning(f"参数值含控制字符，已跳过: {token}")
                        else:
                            collected.append(token)
                    index += 1
                    continue
                if self._is_missing_separated_value(argv, index):
                    self.logger.warning(f"参数缺少值，已跳过: {token}")
                    index += 1
                    continue
                value = argv[index + 1]
                if internal_spec is None:
                    if any(char in value for char in "\r\n\0"):
                        self.logger.warning(f"参数值含控制字符，已跳过: {token} {value}")
                    else:
                        collected.extend((token, value))
                index += 2
                continue
            index += 1
        return collected

    @staticmethod
    def _is_string_list_json(value: str) -> bool:
        """判断 JSON 字符串是否为字符串数组。"""
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return False
        return isinstance(parsed, list) and all(
            isinstance(item, str) for item in parsed
        )

    def _resolve_launch_args_snapshot(
            self,
            paths: Dict[str, Path],
            new_version: str,
            retry: bool,
    ) -> Tuple[List[str], str]:
        """解析本次更新应写入的启动参数快照与更新后动作。

        仅当 retry=True 且已有状态文件满足全部条件时才整体沿用原快照：
          状态为 verified 或回滚后状态（rollback_done/failed_disabled）、
          目标版本与本次更新版本一致、协议为 2、更新后动作合法、
          透传参数 JSON 为字符串数组。
        否则从 sys.argv[1:] 重新采集，动作使用实例配置。

        Args:
            paths: 本次更新运行时路径
            new_version: 本次更新目标版本
            retry: 是否为回滚后的重试更新

        Returns:
            (透传参数列表, 更新后动作) 元组
        """
        if retry:
            try:
                existing = UpdateState.load(file_path=paths["state_file"])
            except (configparser.Error, OSError, UnicodeDecodeError) as e:
                self.logger.warning(f"读取状态文件失败，重新采集启动参数: {e}")
                existing = None
            if existing:
                retryable_state = existing.get("State", "state", fallback="") in (
                    "verified", "rollback_done", "failed_disabled",
                )
                version_matches = (
                    existing.get("Version", "new_version", fallback="") == new_version
                )
                protocol_matches = (
                    existing.get("Protocol", "schema_version", fallback="") == "2"
                )
                action = existing.get("LaunchArgs", "post_update_action", fallback="")
                action_valid = action in ("start", "exit")
                args_json = existing.get("LaunchArgs", "passthrough_args_json", fallback="")
                if (
                        retryable_state
                        and version_matches
                        and protocol_matches
                        and action_valid
                        and self._is_string_list_json(args_json)
                ):
                    self.logger.info("沿用上次更新准备的启动参数快照")
                    return json.loads(args_json), action
                self.logger.warning("状态文件不满足沿用快照条件，重新采集启动参数")
        return self._collect_passthrough_args(sys.argv[1:]), self.post_update_action

    def check_self_update(self, force: bool = False, retry: bool = False) -> bool:
        """
        检查并准备自身更新

        Args:
            force: 是否强制更新
            retry: 是否为回滚后的重试更新，沿用上次更新准备的启动参数快照

        Returns:
            bool: 是否需要退出以完成更新
        """
        self.logger.info("开始检查软件版本...")

        # ── 系统环境检查 ──
        if not self._check_system_environment():
            return False

        if self._is_bundled is None:
            self._is_bundled, self._package_type = detect_package_type()
        if not self._is_bundled:
            self.logger.warning("当前为调试模式，跳过更新检查")
            return False

        try:
            release_info = self._fetch_latest_release()
            if not release_info:
                return False

            latest_version = release_info.get('tag_name', '')
            if not latest_version:
                self.logger.error("未能获取版本号")
                return False

            self.logger.debug(f"远程版本: {latest_version}")

            if not force and is_build_tag(self.current_version):
                self.logger.info("当前为 Build 版本，跳过更新")
                return False

            if not force:
                if version_newer_than(self.current_version, latest_version):
                    self.logger.info(f"检测到新版本: {latest_version}")
                else:
                    cur_tuple = version_to_tuple(self.current_version)
                    lat_tuple = version_to_tuple(latest_version)
                    if cur_tuple and lat_tuple:
                        self.logger.info("当前版本已最新")
                    else:
                        self.logger.error("版本号校验错误，跳过更新")
                    return False
            else:
                self.logger.info(f"强制更新模式，目标版本: {latest_version}")

            existing_state = UpdateState.load()
            if existing_state and existing_state.get("State", "state", fallback="") == "failed_disabled":
                failed_ver = existing_state["new_version"]
                if failed_ver == latest_version:
                    self.logger.info(f"版本 {latest_version} 存在更新失败记录，跳过更新")
                    return False
                self.logger.debug("新版本与失败记录不同，清除失败状态继续")
                existing_state.delete()

            package_type = self._package_type or "Nuitka"
            exe_url, exe_name = self._match_asset(release_info, package_type)
            if not exe_url:
                return False

            cache_dir = Path(self.temp_folder) / "UpdateCache" / "installs" / latest_version
            self._create_update_cache_marker(cache_dir, self.temp_folder)
            tmp_path = cache_dir / f"{self.app_name}-{latest_version}.exe"
            sha_path = cache_dir / f"{self.app_name}-{latest_version}.sha256"

            new_sha256 = self._get_asset_sha256(release_info, exe_name)
            if not new_sha256:
                self.logger.critical("Github API 中未找到 SHA256 校验值，跳过更新")
                return False

            old_sha256 = self._fetch_current_release_sha256(package_type)
            if old_sha256:
                current_exe = get_exe_path()
                actual_current = calculate_sha256(current_exe)
                if actual_current != old_sha256:
                    self.logger.critical("当前程序 SHA256 与 GitHub 记录不一致，放弃更新")
                    self.logger.warning(f"GitHub: {old_sha256}")
                    self.logger.warning(f"本地:   {actual_current}")
                    return False
                self.logger.info("当前版本 SHA256 校验通过")
            else:
                self.logger.warning("未能获取当前版本 SHA256，跳过自身完整性校验")

            sha_path.write_text(new_sha256, encoding='ascii')

            if not self._download_and_verify(tmp_path, sha_path, exe_url,
                                              new_sha256, latest_version):
                return False

            self._replace_executable(tmp_path, sha_path, latest_version,
                                      old_sha256, new_sha256, retry=retry)
            return True
        except requests.RequestException as e:
            self.logger.critical(f"获取 GitHub release 信息失败: {e}")
            return False
        except Exception as e:
            self.logger.critical(f"检查软件更新时出错: {e}")
            return False

    def _download_and_verify(self, tmp_path: Path, sha_path: Path,
                              exe_url: str, new_sha256: str,
                              latest_version: str) -> bool:
        """下载新版本 exe 并校验 SHA256"""
        if tmp_path.exists():
            actual = calculate_sha256(tmp_path)
            if actual == new_sha256:
                self.logger.info(f"缓存文件校验通过，跳过下载: {tmp_path}")
                return True
            self.logger.warning("缓存文件 SHA256 校验失败，将重新下载")
            tmp_path.unlink(missing_ok=True)
            sha_path.unlink(missing_ok=True)

        max_retries = 3
        for attempt in range(max_retries):
            file_name = Path(exe_url).name
            if attempt > 0:
                self.logger.info(f"重试下载更新文件（{attempt + 1}/{max_retries}）: {file_name}")
            else:
                self.logger.info(f"开始下载更新文件: {file_name}")

            if not self._download_func(exe_url, str(tmp_path)):
                self.logger.error("下载失败")
                continue

            actual = calculate_sha256(tmp_path)
            if actual == new_sha256:
                self.logger.info("新版本已下载并校验通过")
                return True
            self.logger.error("SHA256 校验失败，准备重试")
        else:
            self.logger.critical("软件更新下载校验失败，已达到最大重试次数，跳过更新")
            tmp_path.unlink(missing_ok=True)
            sha_path.unlink(missing_ok=True)
            return False

    def _replace_executable(self, tmp_path: Path, sha_path: Path,
                             new_version: str, old_sha256: str,
                             new_sha256: str, retry: bool = False) -> None:
        """
        准备替换：生成 helper.ps1 / update.ps1 → 写 INI → 启动 PowerShell

        Args:
            tmp_path: 新版本 exe 文件路径
            sha_path: 新版本 SHA256 文件路径
            new_version: 新版本号
            old_sha256: 当前版本 SHA256
            new_sha256: 新版本 SHA256
            retry: 是否为回滚后的重试更新，沿用已有启动参数快照

        Raises:
            RuntimeError: helper.ps1 启动失败
        """
        current_exe = get_exe_path()
        paths = self._build_update_runtime_paths(current_exe, new_version)
        paths["runtime_dir"].mkdir(parents=True, exist_ok=True)

        shutil.copy2(tmp_path, paths["new_file"])
        self.logger.info(f"新版本已暂存: {paths['new_file']}")

        passthrough_args, launch_post_update_action = self._resolve_launch_args_snapshot(
            paths, new_version, retry,
        )

        state = UpdateState(file_path=paths["state_file"])
        state["state"] = "downloaded_verified"
        state["target"] = str(current_exe)
        state["new_file"] = str(paths["new_file"])
        state["backup_file"] = str(paths["backup_file"])
        state["runtime_dir"] = str(paths["runtime_dir"])
        state["helper_ps1"] = str(paths["helper_ps1"])
        state["update_ps1"] = str(paths["update_ps1"])
        state["lock_file"] = str(paths["lock_file"])
        state["old_version"] = self.current_version
        state["new_version"] = new_version
        state["old_sha256"] = old_sha256
        state["new_sha256"] = new_sha256
        state.set("Retry", "retry_count", _get_existing_retry_count(paths["program_dir"]))
        state.set("Retry", "max_retry", "3")
        state.set("Protocol", "schema_version", "2")
        state.set("LaunchArgs", "post_update_action", launch_post_update_action)
        state.set(
            "LaunchArgs",
            "passthrough_args_json",
            json.dumps(passthrough_args, ensure_ascii=False, separators=(",", ":")),
        )
        state.save()

        self._generate_helper_ps1(paths)
        self._generate_update_ps1(paths)
        self.logger.info(f"已生成更新脚本到目录: {paths['runtime_dir']}")

        state.transition("helper_started")

        self.logger.info("启动更新进程...")
        lock_file = paths["lock_file"]
        if lock_file.exists():
            lock_file.unlink()

        proc = subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(paths["helper_ps1"]),
                "-ParentPid", str(os.getpid()),
            ],
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW,
        )

        deadline = time.time() + 15
        while time.time() < deadline:
            if lock_file.exists():
                return
            if proc.poll() is not None:
                message = f"启动更新脚本失败：helper.ps1 异常退出，退出码 {proc.returncode}"
                state["last_error"] = message
                state.save()
                raise RuntimeError(message)
            time.sleep(0.1)

        try:
            proc.kill()
        except Exception:
            pass
        message = "启动更新脚本失败：helper.ps1 未在 15 秒内就绪"
        state["last_error"] = message
        state.save()
        raise RuntimeError(message)

    # ── PS1 脚本生成（从 modules/self_updater.py 完整复用） ──

    def _generate_helper_ps1(self, paths: Dict[str, Path]) -> None:
        """
        生成 {app}_Update_Helper.ps1
        """.format(app=self.app_name)
        script_path = paths["helper_ps1"]
        runtime_dir = self._ps1_double_quoted_path(paths["runtime_dir"])
        state_file = self._ps1_double_quoted_path(paths["state_file"])
        log_file = self._ps1_double_quoted_path(paths["log_file"])
        lock_file = self._ps1_double_quoted_path(paths["lock_file"])
        update_ps1 = self._ps1_double_quoted_path(paths["update_ps1"])
        ps1_content = textwrap.dedent(r"""
            <#
            .SYNOPSIS
                __APP___Update_Helper
            .DESCRIPTION
                等待主进程退出 → 调用 update.ps1 替换 → 验证新版 → 提交或回滚
            #>
            param([int]$ParentPid)

            $runtimeDir = "__RUNTIME_DIR__"
            $scriptDir  = $runtimeDir
            $scriptName = Split-Path -Leaf $MyInvocation.MyCommand.Path
            $scriptTag  = ($scriptName -split '_')[-1]
            $lockFile   = "__LOCK_FILE__"

            try { New-Item -Path $lockFile -ItemType File -Force | Out-Null } catch {}

            $stateFile  = "__STATE_FILE__"
            $logFile    = "__LOG_FILE__"
            $updatePs1  = "__UPDATE_PS1__"
        """).replace("__APP__", self.app_name)
        ps1_content = ps1_content.replace("__RUNTIME_DIR__", runtime_dir)
        ps1_content = ps1_content.replace("__LOCK_FILE__", lock_file)
        ps1_content = ps1_content.replace("__STATE_FILE__", state_file)
        ps1_content = ps1_content.replace("__LOG_FILE__", log_file)
        ps1_content = ps1_content.replace("__UPDATE_PS1__", update_ps1)
        ps1_content += generate_common_base_functions_ps1()
        ps1_content += generate_helper_argument_functions_ps1()
        ps1_content += generate_sha256_function_ps1()
        ps1_content += generate_common_state_functions_ps1()
        ps1_content += generate_helper_retry_functions_ps1()
        ps1_content += generate_helper_file_cleanup_functions_ps1()
        ps1_content += generate_move_with_retry_ps1()
        ps1_content += generate_helper_launch_args_functions_ps1()
        ps1_content += generate_helper_lifecycle_functions_ps1()
        ps1_content += generate_helper_main_flow_ps1()

        script_path.write_text(ps1_content, encoding='utf-8-sig')

    def _generate_update_ps1(self, paths: Dict[str, Path]) -> None:
        """
        生成 {app}_Update.ps1
        """.format(app=self.app_name)
        script_path = paths["update_ps1"]
        runtime_dir = self._ps1_double_quoted_path(paths["runtime_dir"])
        state_file = self._ps1_double_quoted_path(paths["state_file"])
        log_file = self._ps1_double_quoted_path(paths["log_file"])
        ps1_content = textwrap.dedent(r"""
            <#
            .SYNOPSIS
                __APP___Update
            .DESCRIPTION
                替换 app.exe 为新版本：app.exe - app.backup.exe, app.new.exe - app.exe
            #>

            $runtimeDir = "__RUNTIME_DIR__"
            $scriptDir  = $runtimeDir
            $scriptName = Split-Path -Leaf $MyInvocation.MyCommand.Path
            $scriptTag  = ($scriptName -split '_')[-1]
            $stateFile  = "__STATE_FILE__"
            $logFile    = "__LOG_FILE__"
        """).replace("__APP__", self.app_name)
        ps1_content = ps1_content.replace("__RUNTIME_DIR__", runtime_dir)
        ps1_content = ps1_content.replace("__STATE_FILE__", state_file)
        ps1_content = ps1_content.replace("__LOG_FILE__", log_file)
        ps1_content += generate_common_base_functions_ps1() + generate_sha256_function_ps1()
        ps1_content += generate_common_state_functions_ps1() + generate_move_with_retry_ps1() + textwrap.dedent(r"""

            try {
                Set-UpdateStatus "replacing" "read_state" "读取更新状态文件" 35 "INFO"

                $target    = Read-IniValue "Files" "target"
                $newFile   = Read-IniValue "Files" "new_file"
                $backup    = Read-IniValue "Files" "backup_file"
                $newSha256 = Read-IniValue "Version" "new_sha256"

                Assert-NotEmpty "Files.target" $target
                Assert-NotEmpty "Files.new_file" $newFile
                Assert-NotEmpty "Files.backup_file" $backup
                if ($target -eq $newFile -or $target -eq $backup -or $newFile -eq $backup) {
                    throw "invalid file paths: target/new_file/backup_file must be different"
                }

                Set-UpdateStatus "replacing" "check_new_file" "检查新版本文件是否存在: $newFile" 40 "INFO"
                if (!(Test-Path -LiteralPath $newFile)) {
                    throw "new file not found: $newFile"
                }

                if ($newSha256) {
                    Set-UpdateStatus "replacing" "verify_new_file_hash" "校验新版本文件 SHA256" 45 "INFO"
                    $actual = Get-SHA256 $newFile
                    if ($actual -ne $newSha256.ToLowerInvariant()) {
                        throw "new file SHA256 mismatch: expected $newSha256, got $actual"
                    }
                }

                if (Test-Path -LiteralPath $backup) {
                    Set-UpdateStatus "replacing" "remove_old_backup" "删除旧备份文件: $backup" 50 "INFO"
                    Remove-Item -LiteralPath $backup -Force -ErrorAction Stop
                }

                if (Test-Path -LiteralPath $target) {
                    Set-UpdateStatus "replacing" "move_target_to_backup" "备份当前程序: $target -> $backup" 55 "INFO"
                    Move-WithRetry $target $backup 60
                }

                Set-UpdateStatus "replacing" "move_new_to_target" "替换为新版本: $newFile -> $target" 60 "INFO"
                Move-WithRetry $newFile $target 60

                Set-UpdateStatus "replacing" "replace_done" "文件替换完成" 65 "INFO"
                exit 0
            } catch {
                Set-UpdateStatus "failed_disabled" "replace_failed" "文件替换失败: $($_.Exception.Message)" 100 "ERROR"
                Write-Error $_.Exception.Message
                exit 1
            }
        """).lstrip("\n")

        script_path.write_text(ps1_content, encoding='utf-8-sig')

    # ── 静态工具方法 ──

    @staticmethod
    def _ps1_double_quoted_path(path: Path) -> str:
        """将路径转换为 PowerShell 双引号字符串内容。"""
        return str(path).replace('`', '``').replace('"', '`"').replace('$', '`$')

    @staticmethod
    def self_update_verify(expected_sha256: str = "",
                           expected_version: str = "",
                           sha256_calc: Optional[Callable[[Path], str]] = None,
                           version_func: Optional[Callable[[], str]] = None) -> int:
        """
        新版程序健康检查

        Args:
            expected_sha256: 期望的 SHA256（不传则从状态文件读取）
            expected_version: 期望的版本号（不传则从状态文件读取）
            sha256_calc: SHA256 计算函数（不传则使用内建）
            version_func: 获取当前版本号的函数（不传则从状态文件读取）

        Returns:
            0 表示验证通过，非 0 表示失败
        """
        logger = logging.getLogger("SelfUpdater")

        if not expected_sha256:
            state = UpdateState.load()
            if state:
                expected_sha256 = state["new_sha256"]
                expected_version = expected_version or state["new_version"]

        if not expected_sha256:
            logger.critical("未找到 SHA256，无法验证")
            return 1

        calc = sha256_calc or calculate_sha256
        current_exe = get_exe_path()
        actual_sha256 = calc(current_exe)

        if actual_sha256 != expected_sha256:
            logger.critical(
                f"SHA256 不匹配:\n"
                f"GitHub: {expected_sha256}\n"
                f"本地:   {actual_sha256}"
            )
            return 2

        if expected_version and version_func:
            actual_version = version_func()
            if actual_version and actual_version != expected_version:
                logger.critical(
                    f"版本号不匹配:\n"
                    f"GitHub: {expected_version}\n"
                    f"本地:   {actual_version}"
                )
                return 3

        logger.info("新版验证全部通过")
        return 0

    @classmethod
    def _is_unsafe_path(cls, path: Path) -> bool:
        """判断路径（文件或目录）是否为符号链接或 Windows reparse point。"""
        try:
            attributes = getattr(path.lstat(), "st_file_attributes", 0)
        except OSError:
            return True
        return path.is_symlink() or bool(
            attributes & cls._FILE_ATTRIBUTE_REPARSE_POINT
        )

    @classmethod
    def _validate_safe_path_ancestors(cls, path: Path, root_dir: Path) -> Path:
        """验证路径及其从受控根目录开始的所有祖先均非链接或重解析点。"""
        normalized_root = Path(os.path.abspath(root_dir))
        normalized_path = Path(os.path.abspath(path))
        try:
            relative_path = normalized_path.relative_to(normalized_root)
        except ValueError as error:
            raise OSError(f"路径不在受控根目录内: {path}") from error

        current_path = normalized_root
        if cls._is_unsafe_path(current_path):
            raise OSError(f"路径祖先为链接或重解析点: {current_path}")
        for part in relative_path.parts:
            current_path = current_path / part
            if cls._is_unsafe_path(current_path):
                raise OSError(f"路径祖先为链接或重解析点: {current_path}")
        return normalized_path

    @classmethod
    def _validate_cache_ancestors(cls, cache_dir: Path, temp_folder: Path) -> Path:
        """验证缓存祖先路径均为普通目录，返回受控的 UpdateCache 根目录。

        从调用方提供的 temp_folder 逐级检查 UpdateCache、installs 与版本缓存目录；
        任一路径为符号链接或 reparse point 时抛出 OSError，避免越界写入。
        """
        normalized_temp = Path(os.path.abspath(temp_folder))
        normalized_cache = Path(os.path.abspath(cache_dir))
        cache_root = normalized_temp / "UpdateCache"
        installs_dir = cache_root / "installs"
        if normalized_cache.parent != installs_dir or not normalized_cache.name:
            raise OSError(f"缓存目录结构不受控: {cache_dir}")

        normalized_temp.mkdir(parents=True, exist_ok=True)
        if cls._is_unsafe_path(normalized_temp):
            raise OSError(f"临时目录为链接或重解析点: {normalized_temp}")

        for ancestor in (installs_dir, normalized_cache):
            ancestor.mkdir(exist_ok=True)
            if cls._is_unsafe_path(ancestor):
                raise OSError(f"缓存祖先路径为链接或重解析点: {ancestor}")

        for ancestor in (normalized_temp, cache_root, installs_dir, normalized_cache):
            if cls._is_unsafe_path(ancestor):
                raise OSError(f"缓存路径复核失败: {ancestor}")
        return cache_root

    @classmethod
    def _validate_existing_cache_marker(cls, cache_root: Path) -> Path:
        """验证既有缓存根目录及其标记，返回有效标记路径。"""
        if not cache_root.is_dir() or cls._is_unsafe_path(cache_root):
            raise OSError(f"缓存根目录不安全: {cache_root}")
        marker_path = cache_root / cls._UPDATE_CACHE_MARKER_FILE
        if cls._is_unsafe_path(marker_path):
            raise OSError(f"缓存标记路径为链接或重解析点: {marker_path}")
        try:
            marker_content = marker_path.read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError) as error:
            raise OSError(f"缓存标记无效: {marker_path}") from error
        if marker_content != cls._UPDATE_CACHE_MARKER_CONTENT:
            raise OSError(f"缓存标记无效: {marker_path}")
        return marker_path

    @classmethod
    def _publish_new_cache_marker(cls, cache_root: Path) -> Path:
        """以同目录临时文件和原子不覆盖链接发布新的缓存标记。"""
        marker_path = cache_root / cls._UPDATE_CACHE_MARKER_FILE
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="x",
                    encoding="ascii",
                    dir=cache_root,
                    prefix=f"{cls._UPDATE_CACHE_MARKER_FILE}.tmp-",
                    delete=False,
            ) as marker_file:
                temporary_path = Path(marker_file.name)
                marker_file.write(cls._UPDATE_CACHE_MARKER_CONTENT)
                marker_file.flush()
                os.fsync(marker_file.fileno())
            if cls._is_unsafe_path(temporary_path):
                raise OSError(f"缓存标记临时路径不安全: {temporary_path}")
            try:
                os.link(temporary_path, marker_path)
            except FileExistsError:
                return cls._validate_existing_cache_marker(cache_root)
            return marker_path
        finally:
            if temporary_path is not None:
                try:
                    if not cls._is_unsafe_path(temporary_path):
                        temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass

    @classmethod
    def _create_update_cache_marker(
            cls,
            cache_dir: Path,
            temp_folder: str,
    ) -> Path:
        """创建缓存标记文件，返回标记路径。

        标记路径若已存在且是链接或 reparse point，直接拒绝，避免跟随外部目标；
        悬空链接使用 lstat 检测节点存在性，不依赖目标路径是否存在。
        祖先路径（UpdateCache、installs、版本目录）为链接或 reparse point 时拒绝。
        """
        normalized_temp = Path(os.path.abspath(temp_folder))
        cache_root = normalized_temp / "UpdateCache"
        try:
            cache_root.lstat()
            cache_root_existed = True
        except FileNotFoundError:
            cache_root_existed = False

        if cache_root_existed:
            marker_path = cls._validate_existing_cache_marker(cache_root)
        else:
            normalized_temp.mkdir(parents=True, exist_ok=True)
            if cls._is_unsafe_path(normalized_temp):
                raise OSError(f"临时目录为链接或重解析点: {normalized_temp}")
            try:
                cache_root.mkdir()
            except FileExistsError:
                marker_path = cls._validate_existing_cache_marker(cache_root)
            else:
                if cls._is_unsafe_path(cache_root):
                    raise OSError(f"缓存根目录不安全: {cache_root}")
                marker_path = cls._publish_new_cache_marker(cache_root)
        cache_root = cls._validate_cache_ancestors(cache_dir, normalized_temp)
        return marker_path

    @classmethod
    def _remove_marked_cache_contents(
            cls,
            cache_dir: Path,
            logger: logging.Logger,
    ) -> bool:
        """删除缓存中的普通文件和目录，保留链接与 reparse point。

        Returns:
            全部清理成功返回 True；危险路径、枚举或删除失败返回 False
        """
        if cls._is_unsafe_path(cache_dir):
            logger.warning(f"跳过不安全缓存目录: {cache_dir}")
            return False

        try:
            children = list(cache_dir.iterdir())
        except OSError as error:
            logger.warning(f"枚举缓存目录失败，已跳过: {cache_dir}, {error}")
            return False

        all_succeeded = True
        for child_path in children:
            if cls._is_unsafe_path(child_path):
                logger.warning(f"保留不安全缓存链接: {child_path}")
                continue
            if child_path.is_dir():
                if not cls._remove_marked_cache_contents(child_path, logger):
                    all_succeeded = False
                continue
            try:
                child_path.unlink()
            except OSError as error:
                logger.warning(f"清理缓存文件失败，已跳过: {child_path}, {error}")
                all_succeeded = False

        try:
            if not cls._is_unsafe_path(cache_dir):
                cache_dir.rmdir()
                logger.info("已清理自更新缓存目录")
        except OSError as error:
            logger.warning(f"删除缓存目录失败，已跳过: {cache_dir}, {error}")
            all_succeeded = False
        return all_succeeded

    @staticmethod
    def _remove_empty_directories(root_dir: Path, logger: logging.Logger) -> bool:
        """删除指定目录树中的空目录，不跟随符号链接或 reparse point。

        Returns:
            全部空目录删除成功返回 True；危险路径、枚举或删除失败返回 False
        """
        if not root_dir.exists():
            return True
        if SelfUpdater._is_unsafe_path(root_dir):
            logger.warning(f"跳过不安全目录: {root_dir}")
            return False

        try:
            children = list(root_dir.iterdir())
        except OSError as error:
            logger.warning(f"枚举目录失败，已跳过: {root_dir}, {error}")
            return False

        all_succeeded = True
        for child_path in children:
            if not child_path.is_dir():
                continue
            if SelfUpdater._is_unsafe_path(child_path):
                continue
            if not SelfUpdater._remove_empty_directories(child_path, logger):
                all_succeeded = False

        try:
            if not SelfUpdater._is_unsafe_path(root_dir):
                root_dir.rmdir()
                logger.debug(f"已删除空目录: {root_dir}")
        except OSError as error:
            logger.warning(f"删除空目录失败，已跳过: {root_dir}, {error}")
            all_succeeded = False
        return all_succeeded

    def cleanup_update_residue(
            self,
            logger: Optional[logging.Logger] = None,
    ) -> bool:
        """按受控运行时目录中的精确路径清理上次成功更新残留。

        Returns:
            全部残留清理成功返回 True；任一路径安全校验拒绝、删除失败
            或空目录处理失败时返回 False，并保留 verified 状态供重试
        """
        logger = logger or self.logger
        state = UpdateState.load()
        if not state:
            return True
        if state.get("State", "state", fallback="") != "verified":
            return True

        runtime_dir = Path(state["runtime_dir"]) if state["runtime_dir"] else None
        try:
            if not runtime_dir:
                raise ValueError("状态文件未记录运行时目录")
            normalized_temp_folder = Path(os.path.abspath(self.temp_folder))
            normalized_runtime_dir = self._validate_safe_path_ancestors(
                runtime_dir,
                normalized_temp_folder,
            )
            if normalized_runtime_dir == normalized_temp_folder:
                raise ValueError("运行时目录不能等于临时目录")
            resolved_temp_folder = normalized_temp_folder.resolve()
            resolved_runtime_dir = normalized_runtime_dir.resolve()
            resolved_runtime_dir.relative_to(resolved_temp_folder)
        except (OSError, ValueError) as error:
            logger.warning(f"跳过不受控运行时目录的残留清理: {error}")
            return False

        logger.info("清理上次更新残留文件...")
        all_succeeded = True
        cleanup_files = [
            Path(file_path)
            for file_path in (
                state["backup_file"],
                state["new_file"],
                state["helper_ps1"],
                state["update_ps1"],
                state["lock_file"],
            )
            if file_path
        ]

        for file_path in cleanup_files:
            if not os.path.lexists(file_path):
                continue
            try:
                try:
                    self._validate_safe_path_ancestors(file_path, runtime_dir)
                except OSError as error:
                    logger.warning(f"跳过链接或重解析残留文件: {file_path}, {error}")
                    all_succeeded = False
                    continue
                resolved_file_path = file_path.resolve()
                try:
                    resolved_file_path.relative_to(resolved_runtime_dir)
                except ValueError:
                    logger.warning(f"跳过运行时目录外的残留文件: {file_path}")
                    all_succeeded = False
                    continue
                if not resolved_file_path.exists():
                    continue
                if self._is_unsafe_path(resolved_file_path):
                    logger.warning(f"跳过解析后为链接或重解析的残留文件: {file_path}")
                    all_succeeded = False
                    continue
                resolved_file_path.unlink()
                logger.debug(f"已删除残留文件: {resolved_file_path}")
            except OSError as error:
                logger.warning(f"清理残留文件失败，已跳过: {file_path}, {error}")
                all_succeeded = False

        if resolved_runtime_dir and runtime_dir.exists():
            if not SelfUpdater._remove_empty_directories(runtime_dir, logger):
                all_succeeded = False

        if not all_succeeded:
            return False

        # 全部残留成功后才删除状态文件自身
        try:
            state.delete()
        except OSError as error:
            logger.warning(f"删除更新状态文件失败: {error}")
            return False
        return True

    def _cleanup_update_residue(
            self,
            logger: Optional[logging.Logger] = None,
    ) -> bool:
        """兼容旧私有调用的包装，内部转发给公开的 cleanup_update_residue。"""
        return self.cleanup_update_residue(logger)

    @staticmethod
    def clean_update_cache(
            temp_folder: str,
            logger: Optional[logging.Logger] = None,
    ) -> bool:
        """
        清理带有效标记的自更新缓存目录 UpdateCache

        Args:
            temp_folder: 临时文件夹路径
            logger: 日志记录器，不传时使用模块默认日志记录器

        Returns:
            无需清理或全部清理成功返回 True；不安全路径、无效标记、
            枚举或删除失败返回 False
        """
        logger = logger or logging.getLogger("SelfUpdater")
        temp_path = Path(temp_folder)
        if not temp_path.exists():
            return True
        if not temp_path.is_dir() or SelfUpdater._is_unsafe_path(temp_path):
            logger.warning(f"跳过不安全的临时目录: {temp_path}")
            return False

        cache_dir = temp_path / "UpdateCache"
        if not cache_dir.exists():
            return True
        if not cache_dir.is_dir() or SelfUpdater._is_unsafe_path(cache_dir):
            logger.warning(f"跳过不安全的缓存目录: {cache_dir}")
            return False

        marker_path = cache_dir / SelfUpdater._UPDATE_CACHE_MARKER_FILE
        if SelfUpdater._is_unsafe_path(marker_path):
            logger.warning(f"跳过链接或重解析的缓存标记: {marker_path}")
            return False
        try:
            marker_content = marker_path.read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            marker_content = ""
        if marker_content != SelfUpdater._UPDATE_CACHE_MARKER_CONTENT:
            logger.warning(f"缓存目录缺少有效标记，跳过清理: {cache_dir}")
            return False

        installs_dir = cache_dir / "installs"
        if installs_dir.exists():
            if not installs_dir.is_dir() or SelfUpdater._is_unsafe_path(installs_dir):
                logger.warning(f"跳过不安全的缓存安装目录: {installs_dir}")
                return False
            if not SelfUpdater._remove_marked_cache_contents(installs_dir, logger):
                return False

        try:
            if not SelfUpdater._is_unsafe_path(marker_path):
                marker_path.unlink()
        except OSError as error:
            logger.warning(f"删除缓存标记失败，已跳过: {marker_path}, {error}")
            return False

        try:
            if not SelfUpdater._is_unsafe_path(cache_dir):
                cache_dir.rmdir()
                logger.info("已清理自更新缓存目录")
        except OSError as error:
            logger.warning(f"删除缓存目录失败，已保留根级未知内容: {cache_dir}, {error}")
            return False
        return True

    def _get_kernel32(self) -> "ctypes.WinDLL":
        """获取 kernel32 动态库并配置进程等待相关函数签名，便于测试注入。"""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            ctypes.c_uint32,
            ctypes.c_bool,
            ctypes.c_uint32,
        ]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        return kernel32

    def _wait_for_process_exit(
            self,
            helper_pid: int,
            timeout_seconds: float,
            logger: logging.Logger,
    ) -> bool:
        """等待 helper 进程退出（Windows 专用），返回是否已正常退出。

        Args:
            helper_pid: helper 进程 PID
            timeout_seconds: 等待超时秒数
            logger: 日志记录器
        """
        kernel32 = self._get_kernel32()
        process_handle = kernel32.OpenProcess(
            0x00100000,  # SYNCHRONIZE
            False,
            helper_pid,
        )
        if not process_handle:
            error_code = ctypes.get_last_error()
            logger.warning(f"打开 helper 进程失败 (pid={helper_pid}, error={error_code})")
            return False
        try:
            wait_result = kernel32.WaitForSingleObject(
                process_handle,
                int(timeout_seconds * 1000),
            )
        except Exception as error:
            logger.warning(f"等待 helper 进程退出异常 (pid={helper_pid}, {error})")
            return False
        finally:
            if process_handle:
                kernel32.CloseHandle(process_handle)
        if wait_result == 0:  # WAIT_OBJECT_0
            return True
        if wait_result == 0xFFFFFFFF:  # WAIT_FAILED
            error_code = ctypes.get_last_error()
            logger.warning(f"等待 helper 进程失败 (pid={helper_pid}, error={error_code})")
            return False
        logger.warning(f"等待 helper 进程退出超时 (pid={helper_pid})")
        return False

    def self_update_cleanup(
            self,
            helper_pid: Optional[int] = None,
            logger: Optional[logging.Logger] = None,
    ) -> int:
        """等待 helper 进程退出并清理更新残留与下载缓存。

        Args:
            helper_pid: helper 进程 PID；None 或 0 表示无需等待
            logger: 日志记录器

        Returns:
            全部清理成功返回 0；任一失败返回 1（仅用于诊断，不触发更新重试）

        Raises:
            ValueError: helper_pid 为负数时
        """
        logger = logger or self.logger
        helper_pid = helper_pid or 0
        if helper_pid < 0:
            raise ValueError(f"非法的 helper 进程 PID: {helper_pid}")

        all_succeeded = True
        should_cleanup_residue = True
        if helper_pid > 0:
            if not self._wait_for_process_exit(helper_pid, 60.0, logger):
                logger.warning("等待 helper 进程退出失败，跳过残留清理")
                should_cleanup_residue = False
                all_succeeded = False
        if should_cleanup_residue:
            try:
                if not self.cleanup_update_residue(logger):
                    all_succeeded = False
            except Exception as error:
                logger.warning(f"清理更新残留异常: {error}")
                all_succeeded = False
        try:
            if not self.clean_update_cache(self.temp_folder, logger):
                all_succeeded = False
        except Exception as error:
            logger.warning(f"清理更新缓存异常: {error}")
            all_succeeded = False
        return 0 if all_succeeded else 1

    @staticmethod
    def rollback(logger: Optional[logging.Logger] = None) -> bool:
        """
        从 INI 状态文件读取 backup_file 路径，恢复旧版

        Returns:
            恢复是否成功
        """
        logger = logger or logging.getLogger("SelfUpdater")
        state = UpdateState.load()
        if not state:
            logger.critical("未找到更新状态文件，无法回滚")
            return False

        backup_file = Path(state["backup_file"])
        target = Path(state["target"])

        if not backup_file.exists():
            logger.critical(f"备份文件不存在: {backup_file}")
            return False

        try:
            if target.exists():
                target.unlink()
            backup_file.rename(target)
            logger.info(f"已回滚: {target}")
            state.transition("rollback_done")
            return True
        except OSError as e:
            logger.critical(f"回滚失败: {e}")
            return False
