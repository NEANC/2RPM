#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""GUI 自更新流程状态机：检查、确认、下载，不负责安装与退出交接。"""

import copy
import secrets
import shutil
import sys
import tempfile
import threading

from pathlib import Path

from modules.webgui import runtime
from modules.webgui.build_identity import current_identity
from modules.webgui.build_identity import read_identity_resource
from modules.webgui.download import download_file
from modules.webgui.self_updater.catalog import KNOWN_TOOLS
from modules.webgui.self_updater.catalog import fetch_releases as default_fetch_releases
from modules.webgui.self_updater.catalog import find_updates as default_find_updates
from modules.webgui.self_updater.self_utils import validate_candidate_file


COMPONENTS = ('gui', 'cli')
CLI_EXECUTABLE_NAME = '2RPM.exe'
PLAN_PREFIX = '2rpm-update-'

PHASE_IDLE = 'idle'
PHASE_CHECKING = 'checking'
PHASE_AVAILABLE = 'available'
PHASE_CONFIRMING = 'confirming'
PHASE_REVALIDATING = 'revalidating'
PHASE_DOWNLOADING = 'downloading'
PHASE_VERIFYING = 'verifying'
PHASE_READY = 'ready'
PHASE_INSTALLING = 'installing'
PHASE_INSTALLED = 'installed'
PHASE_CANCELLING = 'cancelling'
PHASE_CANCELLED = 'cancelled'
PHASE_FAILED = 'failed'

_BUSY_PHASES = frozenset({
    PHASE_CHECKING, PHASE_REVALIDATING, PHASE_DOWNLOADING, PHASE_VERIFYING,
    PHASE_INSTALLING, PHASE_INSTALLED, PHASE_CANCELLING})
_CANCELLABLE_PHASES = frozenset({
    PHASE_CONFIRMING, PHASE_REVALIDATING, PHASE_DOWNLOADING, PHASE_VERIFYING,
    PHASE_READY})
_DOWNLOAD_PHASES = frozenset({PHASE_DOWNLOADING, PHASE_VERIFYING})
_IMMEDIATE_CANCEL_PHASES = frozenset({
    PHASE_CONFIRMING, PHASE_REVALIDATING, PHASE_READY})

ERROR_MESSAGES = {
    'source_mode': '当前运行的是源码版本，无法使用自动更新。',
    'check_failed': '检查更新失败，请检查网络后重试。',
    'candidates_changed': '候选版本已变化，请重新检查更新。',
    'download_failed': '下载或校验失败，请重试。',
    'install_failed': '安装未能完成，请稍后重试。',
    'install_disabled': '自动安装尚未启用，请稍后手动更新。',
    'install_rolled_back': '安装未能完成，已恢复旧版本。',
    'install_recovery_required': '安装恢复未完成，请稍后重试或联系支持。',
}


def _noop(_event):
    """默认事件投递：没有调度器时静默丢弃。

    Args:
        _event: 后台事件。

    Returns:
        None
    """
    return None


def _download_candidate(candidate, destination, *, on_progress=None):
    """下载候选产物并复核大小、摘要与内嵌身份。

    Args:
        candidate: 发布候选。
        destination: 下载保存路径。
        on_progress: 可选进度回调，签名为
            ``(completed_bytes: int, total_bytes: int | None) -> None``。

    Returns:
        Path: 校验通过的下载路径。

    Raises:
        DownloadError: 下载失败。
        ValueError: 大小、摘要或内嵌身份不符。
    """
    target = download_file(
        candidate.url,
        destination,
        on_progress=on_progress,
    )
    return validate_candidate_file(candidate, target)


def _default_local_versions():
    """收集当前可更新的 GUI 与 CLI 本地版本。

    源码模式下 GUI 构建工具不是受支持冻结工具，同目录也不存在 CLI
    可执行文件，因此两个组件都不会出现。

    Returns:
        dict[str, dict]: 组件到 version/tool/architecture 的映射。
    """
    local = {}
    frozen = runtime.is_frozen()
    identity = current_identity(frozen=frozen)
    if identity is not None and identity.tool in KNOWN_TOOLS:
        local['gui'] = {
            'version': identity.version,
            'tool': identity.tool,
            'architecture': identity.architecture,
        }
    cli_identity = read_identity_resource(
        Path(sys.executable).parent / CLI_EXECUTABLE_NAME)
    if (cli_identity is not None
            and cli_identity.product == '2RPM'
            and cli_identity.component == 'cli'
            and cli_identity.tool in KNOWN_TOOLS):
        local['cli'] = {
            'version': cli_identity.version,
            'tool': cli_identity.tool,
            'architecture': cli_identity.architecture,
        }
    return local


class UpdateEvent:
    """后台事件基类，携带绑定的检查代次与可选计划标识。"""

    __slots__ = ('generation', 'plan_id')

    def __init__(self, generation, plan_id=None):
        self.generation = generation
        self.plan_id = plan_id


class UpdateChecked(UpdateEvent):
    """检查成功事件，携带按组件筛选出的候选。"""

    __slots__ = ('candidates',)

    def __init__(self, generation, candidates):
        super().__init__(generation)
        self.candidates = dict(candidates)


class UpdateCheckFailed(UpdateEvent):
    """检查失败事件。"""

    __slots__ = ()


class UpdateProgress(UpdateEvent):
    """单组件下载进度事件。"""

    __slots__ = ('component', 'completed_bytes', 'total_bytes')

    def __init__(self, generation, plan_id, component, completed_bytes,
                 total_bytes):
        super().__init__(generation, plan_id)
        self.component = component
        self.completed_bytes = completed_bytes
        self.total_bytes = total_bytes


class UpdateRevalidated(UpdateEvent):
    """复核成功事件，携带重新筛选后的候选。"""

    __slots__ = ('candidates',)

    def __init__(self, generation, plan_id, candidates):
        super().__init__(generation, plan_id)
        self.candidates = dict(candidates)


class UpdateRevalidationFailed(UpdateEvent):
    """复核失败事件，code 为稳定错误码。"""

    __slots__ = ('code',)

    def __init__(self, generation, plan_id, code):
        super().__init__(generation, plan_id)
        self.code = code


class UpdateDownloadFinished(UpdateEvent):
    """全部组件下载完成事件。"""

    __slots__ = ('directory',)

    def __init__(self, generation, plan_id, directory):
        super().__init__(generation, plan_id)
        self.directory = directory


class UpdateDownloadFailed(UpdateEvent):
    """下载或校验失败事件。"""

    __slots__ = ('directory',)

    def __init__(self, generation, plan_id, directory):
        super().__init__(generation, plan_id)
        self.directory = directory


class UpdateDownloadCancelled(UpdateEvent):
    """取消完成事件。"""

    __slots__ = ('directory',)

    def __init__(self, generation, plan_id, directory):
        super().__init__(generation, plan_id)
        self.directory = directory


class UpdateInstallFinished(UpdateEvent):
    """CLI 安装等待线程投递的终态事件。"""

    __slots__ = ('terminal_phase',)

    def __init__(self, generation, plan_id, terminal_phase):
        super().__init__(generation, plan_id)
        self.terminal_phase = terminal_phase


class UpdateRecoveryFinished(UpdateEvent):
    """独立恢复 Helper 等待线程投递的事务终态事件。"""

    __slots__ = ('terminal_phase',)

    def __init__(self, generation, transaction_id, terminal_phase):
        super().__init__(generation, transaction_id)
        self.terminal_phase = terminal_phase


class SelfUpdater:
    """自更新流程状态机，只在调度器消费者线程读写状态。

    检查与下载各使用一个后台线程；线程只计算并通过 ``post_event``
    投递事件，不直接修改状态。事件按 generation 与 plan_id 过滤，
    过期事件一律丢弃。
    """

    def __init__(self, *, post_event=None, local_versions=None,
                 fetch_releases=None, find_updates=None, download=None,
                 now=None):
        self.post_event = _noop if post_event is None else post_event
        self._local_versions = (
            _default_local_versions if local_versions is None
            else local_versions)
        self._fetch_releases = (
            default_fetch_releases if fetch_releases is None
            else fetch_releases)
        self._find_updates = (
            default_find_updates if find_updates is None else find_updates)
        self._download = _download_candidate if download is None else download
        self._now = now
        self.allow_prerelease = False
        self._generation = 0
        self._phase = PHASE_IDLE
        self._plan_id = None
        self._components = {
            name: {'current': None, 'candidate': None}
            for name in COMPONENTS
        }
        self._confirmation = None
        self._cancellable = False
        self._error = None
        self._progress = None
        self._selected = ()
        self._candidates = {}
        self._plan_candidates = {}
        self._downloaded = {}
        self._restart_gui = False
        self._cancel_event = threading.Event()
        self._temp_dir = None
        self._handed_off = False
        self._recovery = None

    def state(self):
        """返回更新状态的独立副本。

        Returns:
            dict: generation、plan_id、phase、components、confirmation、
            cancellable、error、progress 与 recovery。
        """
        return {
            'generation': self._generation,
            'plan_id': self._plan_id,
            'phase': self._phase,
            'components': {
                name: dict(values) for name, values in self._components.items()
            },
            'confirmation': copy.deepcopy(self._confirmation),
            'cancellable': self._cancellable,
            'error': copy.deepcopy(self._error),
            'progress': copy.deepcopy(self._progress),
            'recovery': copy.deepcopy(self._recovery),
        }

    def check(self, payload):
        """开始一次检查更新；payload 必须为空。

        Args:
            payload: 动作负载，必须为空字典。

        Returns:
            str | None: 拒绝时的稳定错误码；接受时为 None。
        """
        if payload:
            return 'invalid_command'
        if self._phase in _BUSY_PHASES:
            return 'busy'
        local = self._local_versions()
        self._cleanup()
        self._handed_off = False
        self._generation += 1
        self._reset_plan()
        self._phase = PHASE_CHECKING
        self._candidates = {}
        self._components = {
            name: {'current': _local_version(local, name), 'candidate': None}
            for name in COMPONENTS
        }
        if not isinstance(local, dict) or not local:
            self._phase = PHASE_FAILED
            self._set_error('source_mode')
            return None
        allow_prerelease = self.allow_prerelease
        thread = threading.Thread(
            target=self._check_worker,
            args=(self._generation, local, allow_prerelease),
            name='webgui-update-check', daemon=True)
        thread.start()
        return None

    def prepare(self, payload):
        """按用户选择生成确认摘要与计划标识。

        Args:
            payload: 含 generation、components 与 restart_gui 的负载。

        Returns:
            str | None: 拒绝时的稳定错误码；接受时为 None。
        """
        if not isinstance(payload, dict):
            return 'invalid_command'
        if set(payload) != {'generation', 'components', 'restart_gui'}:
            return 'invalid_command'
        generation = payload['generation']
        components = payload['components']
        restart_gui = payload['restart_gui']
        if type(generation) is not int or type(restart_gui) is not bool:
            return 'invalid_command'
        if generation != self._generation:
            return 'stale_generation'
        if not isinstance(components, (list, tuple)) or not components:
            return 'invalid_command'
        ordered = []
        for name in components:
            if type(name) is not str or name not in COMPONENTS:
                return 'invalid_command'
            if name not in ordered:
                ordered.append(name)
        ordered.sort(key=COMPONENTS.index)
        if self._phase != PHASE_AVAILABLE:
            return 'invalid_command'
        if any(self._components[name]['candidate'] is None
               for name in ordered):
            return 'no_candidate'
        if restart_gui and 'gui' not in ordered:
            return 'invalid_command'
        self._plan_id = secrets.token_hex(16)
        self._selected = tuple(ordered)
        self._restart_gui = restart_gui
        self._plan_candidates = {
            name: self._candidates[name] for name in ordered
        }
        self._confirmation = {
            'components': [
                {
                    'component': name,
                    'current': self._components[name]['current'],
                    'candidate': self._components[name]['candidate'],
                }
                for name in ordered
            ],
            'restart_gui': restart_gui,
        }
        self._phase = PHASE_CONFIRMING
        self._cancellable = True
        self._progress = None
        self._error = None
        return None

    def confirm(self, payload):
        """复核候选一致后开始逐组件下载。

        Args:
            payload: 含 plan_id 与 generation 的负载。

        Returns:
            str | None: 拒绝时的稳定错误码；接受时为 None。
        """
        if not isinstance(payload, dict):
            return 'invalid_command'
        if set(payload) != {'plan_id', 'generation'}:
            return 'invalid_command'
        plan_id = payload['plan_id']
        generation = payload['generation']
        if type(plan_id) is not str or not plan_id or type(generation) is not int:
            return 'invalid_command'
        if generation != self._generation:
            return 'stale_generation'
        if self._phase != PHASE_CONFIRMING or plan_id != self._plan_id:
            return 'no_plan'
        selected = tuple(self._selected)
        self._phase = PHASE_REVALIDATING
        self._cancellable = True
        self._progress = None
        self._error = None
        thread = threading.Thread(
            target=self._revalidate_worker,
            args=(generation, plan_id, selected),
            name='webgui-update-revalidate', daemon=True)
        thread.start()
        return None

    def cancel(self, payload):
        """在交接安装前取消当前计划。

        Args:
            payload: 含 plan_id 的负载。

        Returns:
            str | None: 拒绝时的稳定错误码；接受时为 None。
        """
        if not isinstance(payload, dict):
            return 'invalid_command'
        if set(payload) != {'plan_id'}:
            return 'invalid_command'
        plan_id = payload['plan_id']
        if type(plan_id) is not str or not plan_id:
            return 'invalid_command'
        if self._handed_off:
            return 'not_cancellable'
        if plan_id != self._plan_id:
            return 'no_plan'
        if (self._phase not in _CANCELLABLE_PHASES
                or not self._cancellable):
            return 'not_cancellable'
        if self._phase in _IMMEDIATE_CANCEL_PHASES:
            self._cleanup()
            self._reset_plan()
            self._phase = PHASE_CANCELLED
            return None
        self._cancel_event.set()
        self._phase = PHASE_CANCELLING
        self._cancellable = False
        return None

    def invalidate(self, reason_code=None):
        """使当前检查与计划失效，旧事件因代次不符被丢弃。

        Args:
            reason_code: 失效原因码，保留给调用方记录，不写入状态。

        Returns:
            None
        """
        self._cancel_event.set()
        self._cleanup()
        self._generation += 1
        self._reset_plan()
        self._components = {
            name: {'current': values['current'], 'candidate': None}
            for name, values in self._components.items()
        }
        self._phase = PHASE_IDLE
        self._handed_off = False

    def mark_handed_off(self):
        """标记计划已交给安装阶段，此后取消一律拒绝。

        Returns:
            None
        """
        self._handed_off = True
        self._cancellable = False

    def mark_installing(self):
        """标记安装已启动，取消入口关闭且下载成员不再复用。

        Returns:
            None
        """
        self._phase = PHASE_INSTALLING
        self._cancellable = False
        self._downloaded = {}
        self._cleanup()

    def begin_recovery(self, transaction_id):
        """记录已受理的独立恢复事务，不等同于恢复完成。

        Args:
            transaction_id: 已启动恢复的事务标识。

        Returns:
            None
        """
        self._recovery = {
            'transaction_id': transaction_id,
            'status': 'started',
        }

    def fail_install(self, code):
        """记录安装失败并清理下载成员与临时目录。

        Args:
            code: 稳定错误码。
        """
        self._phase = PHASE_FAILED
        self._cancellable = False
        self._downloaded = {}
        self._cleanup()
        self._set_error(code)

    def selected_components(self):
        """返回本次计划选中的组件元组。

        Returns:
            tuple[str, ...]: 按计划顺序排列的组件名。
        """
        return tuple(self._selected)

    @property
    def restart_gui(self):
        """返回计划是否要求重新启动界面。"""
        return self._restart_gui

    def downloaded_members(self):
        """返回下载完成的候选与本地路径，按计划顺序排列。

        Returns:
            tuple[tuple[Candidate, Path], ...]: 仅含已记录下载结果的
            成员；尚未进入 ready 或已重置计划时为空。
        """
        return tuple(
            self._downloaded[name]
            for name in self._selected if name in self._downloaded)

    def apply_event(self, event):
        """应用后台事件；代次或计划不匹配时丢弃。

        恢复终态按事务标识归属，不参与更新代次门禁。

        Args:
            event: 检查或下载线程投递的事件。

        Returns:
            bool: 事件已应用时为 True。
        """
        if isinstance(event, UpdateRecoveryFinished):
            return self._apply_recovery_finished(event)
        if getattr(event, 'generation', None) != self._generation:
            return False
        if isinstance(event, UpdateChecked):
            return self._apply_checked(event)
        if isinstance(event, UpdateCheckFailed):
            return self._apply_check_failed()
        if isinstance(event, UpdateRevalidated):
            return self._apply_revalidated(event)
        if isinstance(event, UpdateRevalidationFailed):
            return self._apply_revalidation_failed(event)
        if isinstance(event, UpdateProgress):
            return self._apply_progress(event)
        if isinstance(event, UpdateDownloadFinished):
            return self._apply_download_finished(event)
        if isinstance(event, UpdateDownloadFailed):
            return self._apply_download_failed(event)
        if isinstance(event, UpdateDownloadCancelled):
            return self._apply_download_cancelled(event)
        if isinstance(event, UpdateInstallFinished):
            return self._apply_install_finished(event)
        return False

    def _check_worker(self, generation, local_versions, allow_prerelease):
        """后台拉取发布并选择候选，只投递事件。

        Args:
            generation: 发起检查时的代次。
            local_versions: 本次检查使用的本地版本映射。
            allow_prerelease: 是否允许预发布候选。
        """
        try:
            releases = self._fetch_releases()
            candidates = self._find_updates(
                releases, local_versions, allow_prerelease)
        except Exception:
            self.post_event(UpdateCheckFailed(generation))
            return
        self.post_event(UpdateChecked(generation, candidates))

    def _revalidate_worker(self, generation, plan_id, selected):
        """后台重新拉取发布并复核计划候选，只投递事件。

        Args:
            generation: 计划代次。
            plan_id: 计划标识。
            selected: 计划选中的组件元组。
        """
        try:
            releases = self._fetch_releases()
            fresh = self._find_updates(
                releases, self._local_versions(), self.allow_prerelease)
        except Exception:
            self.post_event(UpdateRevalidationFailed(
                generation, plan_id, 'check_failed'))
            return
        self.post_event(UpdateRevalidated(generation, plan_id, fresh))

    def _download_worker(self, generation, plan_id, candidates, directory,
                         cancel_event):
        """后台按序下载全部候选，只投递事件。

        Args:
            generation: 计划代次。
            plan_id: 计划标识。
            candidates: 按 gui→cli 顺序排列的候选。
            directory: 本计划独立临时目录。
            cancel_event: 本次下载的取消标志。
        """
        try:
            for candidate in candidates:
                if cancel_event.is_set():
                    self.post_event(UpdateDownloadCancelled(
                        generation, plan_id, directory))
                    return
                destination = Path(directory) / candidate.asset_name
                self._download(
                    candidate, destination,
                    on_progress=self._progress_reporter(
                        generation, plan_id, candidate.component))
                if cancel_event.is_set():
                    self.post_event(UpdateDownloadCancelled(
                        generation, plan_id, directory))
                    return
        except Exception:
            self.post_event(UpdateDownloadFailed(
                generation, plan_id, directory))
            return
        self.post_event(UpdateDownloadFinished(
            generation, plan_id, directory))

    def _progress_reporter(self, generation, plan_id, component):
        """构造绑定当前计划与组件的只投递进度回调。

        Args:
            generation: 计划代次。
            plan_id: 计划标识。
            component: 当前组件名。

        Returns:
            callable: 签名与下载器进度回调一致。
        """
        def report(completed_bytes, total_bytes):
            self.post_event(UpdateProgress(
                generation, plan_id, component, completed_bytes, total_bytes))
        return report

    def _apply_checked(self, event):
        """应用检查成功事件。"""
        if self._phase != PHASE_CHECKING:
            return False
        self._candidates = dict(event.candidates)
        for name in COMPONENTS:
            candidate = self._candidates.get(name)
            version = getattr(candidate, 'version', None)
            self._components[name]['candidate'] = (
                version if isinstance(version, str) and version else None)
        self._phase = PHASE_AVAILABLE
        self._error = None
        return True

    def _apply_check_failed(self):
        """应用检查失败事件。"""
        if self._phase != PHASE_CHECKING:
            return False
        self._phase = PHASE_FAILED
        self._set_error('check_failed')
        return True

    def _apply_progress(self, event):
        """应用单组件进度事件，达到总量时转入校验。"""
        if event.plan_id != self._plan_id:
            return False
        if self._phase not in _DOWNLOAD_PHASES:
            return False
        total = event.total_bytes
        self._progress = {
            'component': event.component,
            'completed_bytes': event.completed_bytes,
            'total_bytes': total,
        }
        if total is not None and event.completed_bytes >= total:
            self._phase = PHASE_VERIFYING
        elif self._phase == PHASE_VERIFYING:
            self._phase = PHASE_DOWNLOADING
        return True

    def _apply_revalidated(self, event):
        """应用复核成功事件，一致时启动下载。"""
        if self._phase != PHASE_REVALIDATING:
            return False
        if event.plan_id != self._plan_id:
            return False
        selected = tuple(self._selected)
        if not self._candidates_match(selected, event.candidates):
            self._cleanup()
            self._reset_plan()
            self._phase = PHASE_FAILED
            self._set_error('candidates_changed')
            return True
        self._plan_candidates = {
            name: event.candidates[name] for name in selected
        }
        self._start_download(selected)
        return True

    def _apply_revalidation_failed(self, event):
        """应用复核失败事件并按错误码收敛。"""
        if self._phase != PHASE_REVALIDATING:
            return False
        if event.plan_id != self._plan_id:
            return False
        self._cleanup()
        self._reset_plan()
        self._phase = PHASE_FAILED
        self._set_error(event.code)
        return True

    def _start_download(self, selected):
        """复核通过后创建计划目录并启动下载线程。

        Args:
            selected: 需要下载的组件元组。
        """
        self._phase = PHASE_DOWNLOADING
        self._cancellable = True
        self._error = None
        self._downloaded = {}
        self._cancel_event = threading.Event()
        directory = tempfile.mkdtemp(prefix=PLAN_PREFIX)
        self._temp_dir = directory
        candidates = [self._plan_candidates[name] for name in selected]
        thread = threading.Thread(
            target=self._download_worker,
            args=(self._generation, self._plan_id, candidates, directory,
                  self._cancel_event),
            name='webgui-update-download', daemon=True)
        thread.start()

    def _apply_download_finished(self, event):
        """应用全部下载完成事件；取消中到达时收敛为已取消。"""
        if event.plan_id != self._plan_id:
            return False
        if self._phase == PHASE_CANCELLING:
            self._cleanup(event.directory)
            self._reset_plan()
            self._phase = PHASE_CANCELLED
            return True
        if self._phase not in _DOWNLOAD_PHASES:
            return False
        directory = Path(event.directory)
        self._downloaded = {
            name: (self._plan_candidates[name],
                   directory / self._plan_candidates[name].asset_name)
            for name in self._selected
            if name in self._plan_candidates
        }
        self._phase = PHASE_READY
        self._cancellable = True
        self._error = None
        return True

    def _apply_download_failed(self, event):
        """应用下载失败事件；取消中到达时收敛为已取消。"""
        if event.plan_id != self._plan_id:
            return False
        if self._phase == PHASE_CANCELLING:
            self._cleanup(event.directory)
            self._reset_plan()
            self._phase = PHASE_CANCELLED
            return True
        if self._phase not in _DOWNLOAD_PHASES:
            return False
        self._cleanup(event.directory)
        self._reset_plan()
        self._phase = PHASE_FAILED
        self._set_error('download_failed')
        return True

    def _apply_download_cancelled(self, event):
        """应用取消完成事件并清理临时文件。"""
        if event.plan_id != self._plan_id:
            return False
        if self._phase not in (PHASE_DOWNLOADING, PHASE_VERIFYING,
                               PHASE_CANCELLING):
            return False
        self._cleanup(event.directory)
        self._reset_plan()
        self._phase = PHASE_CANCELLED
        return True

    def _apply_install_finished(self, event):
        """应用 CLI 安装终态，映射为 installed 或稳定安装错误码。

        Args:
            event: 安装等待线程投递的终态事件。

        Returns:
            bool: 代次、计划与阶段均匹配时为 True。
        """
        if self._phase != PHASE_INSTALLING:
            return False
        if event.plan_id != self._plan_id:
            return False
        terminal = event.terminal_phase
        if terminal == 'committed':
            self._phase = PHASE_INSTALLED
            self._cancellable = False
            self._error = None
            return True
        self._phase = PHASE_FAILED
        self._cancellable = False
        if terminal == 'rolled_back':
            code = 'install_rolled_back'
        elif terminal == 'recovery_required':
            code = 'install_recovery_required'
        else:
            code = 'install_failed'
        self._set_error(code)
        return True

    def _apply_recovery_finished(self, event):
        """应用恢复事务终态；旧事务或已收敛事件一律丢弃。

        恢复事件只按事务标识与实际状态判定，不受更新代次影响。

        Args:
            event: 恢复等待线程投递的终态事件。

        Returns:
            bool: 事件属于当前已启动恢复时更新状态并返回 True。
        """
        recovery = self._recovery
        if recovery is None:
            return False
        if event.plan_id != recovery.get('transaction_id'):
            return False
        if recovery.get('status') != 'started':
            return False
        terminal = event.terminal_phase
        if terminal not in ('committed', 'rolled_back', 'cancelled',
                            'recovery_required'):
            terminal = 'recovery_required'
        recovery['status'] = terminal
        return True

    def _candidates_match(self, selected, fresh):
        """判断本次选择组件的候选是否与计划快照完全一致。

        Args:
            selected: 计划选中的组件元组。
            fresh: 重新筛选出的候选映射。

        Returns:
            bool: release_id、asset_id、size、sha256 与 version 全部一致。
        """
        for name in selected:
            old = self._plan_candidates.get(name)
            new = fresh.get(name) if isinstance(fresh, dict) else None
            if old is None or new is None:
                return False
            fields = ('release_id', 'asset_id', 'size', 'sha256', 'version')
            if any(getattr(old, field) != getattr(new, field)
                   for field in fields):
                return False
        return True

    def _reset_plan(self):
        """清除计划标识、选择、摘要与进度。"""
        self._plan_id = None
        self._confirmation = None
        self._progress = None
        self._selected = ()
        self._plan_candidates = {}
        self._downloaded = {}
        self._restart_gui = False
        self._cancellable = False

    def _set_error(self, code):
        """写入安全中文错误码与文案。

        Args:
            code: 稳定错误码。
        """
        self._error = {
            'code': code,
            'message': ERROR_MESSAGES.get(code, '操作未完成，请稍后重试。'),
        }

    def _cleanup(self, directory=None):
        """删除本计划临时目录。

        Args:
            directory: 明确的事件目录；None 时删除当前计划目录。
        """
        target = self._temp_dir if directory is None else directory
        if directory is None or directory == self._temp_dir:
            self._temp_dir = None
        if target:
            shutil.rmtree(target, ignore_errors=True)


def _local_version(local, component):
    """从本地版本映射提取可展示的组件版本。

    Args:
        local: 本地版本映射。
        component: 组件名。

    Returns:
        str | None: 合法版本字符串；组件不可用时为 None。
    """
    if not isinstance(local, dict):
        return None
    entry = local.get(component)
    if not isinstance(entry, dict):
        return None
    version = entry.get('version')
    if type(version) is not str or not version:
        return None
    return version
