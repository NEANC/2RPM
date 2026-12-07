#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""安装计划：把已下载候选暂存到安装卷，并交给受信 PowerShell Helper 执行。"""

import ctypes
import hashlib
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from modules.webgui.self_updater.self_utils import calculate_sha256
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

_READY_PHASES = frozenset({'ready', 'replacing', 'validating', 'committed'})
_FAILED_PHASES = frozenset({'cancelled', 'rolled_back', 'recovery_required'})
_TERMINAL_PHASES = frozenset({
    'committed', 'rolled_back', 'recovery_required', 'cancelled'})
_RECOVERY_PHASES = frozenset({
    'prepared', 'ready', 'replacing', 'validating', 'rolling_back',
    'recovery_required'})
_CLEAR_PHASES = frozenset({'committed', 'rolled_back', 'cancelled'})
_PLAN_ID_LENGTH = 32
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_FILETIME_EPOCH_OFFSET = 116444736000000000
_LOCK_NAME = 'install.lock'
_HELPER_ALIVE_TOLERANCE = 2
_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_ERROR_FILE_NOT_FOUND = 2
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_STATUS_MESSAGES = {
    'clear': '没有待处理的安装。',
    'active': '安装仍在进行，请稍后重试。',
    'blocked': '检测到未完成的安装证据，已保留 .2rpm-update，请人工处理。',
}


class UpdateInstallError(RuntimeError):
    """安装计划准备、校验或启动失败。"""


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

    candidate: Candidate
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


def helper_source_path():
    """返回可信 Helper 模板位置，兼容源码与冻结布局。

    Returns:
        Path: 仓库内或 ``sys._MEIPASS`` 下的 Helper 脚本路径。
    """
    if getattr(sys, 'frozen', False):
        base = Path(sys._MEIPASS)
    else:
        base = Path(__file__).resolve().parents[2]
    return base / 'modules' / 'webgui' / HELPER_NAME


def _process_creation_epoch(pid):
    """读取指定进程的创建时间（epoch 秒）。

    Args:
        pid: 进程标识。

    Returns:
        int: 创建时间对应的 epoch 秒。

    Raises:
        UpdateInstallError: 进程不存在或无法读取创建时间。
    """
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.argtypes = (
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME))
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        raise UpdateInstallError('无法读取发起进程创建时间')
    try:
        creation = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user)):
            raise UpdateInstallError('无法读取发起进程创建时间')
        ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        return (ticks - _FILETIME_EPOCH_OFFSET) // 10_000_000
    finally:
        kernel32.CloseHandle(handle)


def _initiator_identity():
    """返回当前进程 PID 与创建时间（epoch 秒字符串）。

    Returns:
        tuple[int, str]: 发起进程身份。
    """
    pid = os.getpid()
    return pid, str(_process_creation_epoch(pid))


def _is_reparse_point(path):
    """判断路径本身是否为符号链接、junction 或其他重解析点。

    Args:
        path: 待检查路径。

    Returns:
        bool: 带重解析属性时为 True。
    """
    try:
        attributes = path.lstat().st_file_attributes
    except OSError:
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _assert_install_root(install_root):
    """拒绝安装根及其祖先链上的重解析点。

    Args:
        install_root: 未解析的绝对安装目录。

    Raises:
        UpdateInstallError: 任一祖先包含重解析点。
    """
    current = install_root
    while True:
        if _is_reparse_point(current):
            raise UpdateInstallError('安装目录包含重解析点')
        parent = current.parent
        if parent == current:
            return
        current = parent


def _atomic_write(path, data):
    """把字节写入同目录临时文件后原子替换，避免半写计划或状态。

    Args:
        path: 最终文件路径。
        data: 需要写入的完整字节。
    """
    temporary = path.with_name(path.name + '.tmp')
    with open(temporary, 'wb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _plan_payload(plan_id, install_root, members, initiator_pid,
                  initiator_created_at, restart_gui, config_path,
                  helper_sha256, initiator_wait_seconds):
    """组装确定性计划字典。

    Args:
        plan_id: 事务标识。
        install_root: 安装根目录。
        members: 安装成员。
        initiator_pid: 发起进程 PID。
        initiator_created_at: 发起进程创建时间。
        restart_gui: 是否重启界面。
        config_path: 配置文件路径或 None。
        helper_sha256: 事务内 Helper 摘要。
        initiator_wait_seconds: GUI 退出等待秒数。

    Returns:
        dict: 固定字段计划。
    """
    return {
        'schema': SCHEMA,
        'plan_id': plan_id,
        'install_root': str(install_root),
        'initiator_pid': initiator_pid,
        'initiator_created_at': initiator_created_at,
        'initiator_wait_seconds': initiator_wait_seconds,
        'restart_gui': bool(restart_gui),
        'config_path': None if config_path is None else str(config_path),
        'helper_sha256': helper_sha256,
        'members': [
            {
                'component': member.candidate.component,
                'target': str(member.target),
                'staged': str(member.staged),
                'backup': str(member.backup),
                'old_sha256': member.old_sha256,
                'old_size': member.old_size,
                'new_sha256': member.candidate.sha256,
                'new_size': member.candidate.size,
                'version': member.candidate.version,
                'tool': member.candidate.tool,
                'architecture': member.candidate.architecture,
            }
            for member in members
        ],
    }


def _validate_input(candidate, target, downloaded):
    """校验单个安装输入并返回规范化的目标、下载与组件名。

    Args:
        candidate: 候选。
        target: 目标路径。
        downloaded: 已下载文件路径。

    Returns:
        tuple[str, Path, Path]: 组件名、目标与下载路径。

    Raises:
        UpdateInstallError: 组件、稳定名或文件不符合规则。
    """
    component = getattr(candidate, 'component', None)
    if component not in STABLE_NAMES:
        raise UpdateInstallError('安装组件不受支持')
    target = Path(target)
    downloaded = Path(downloaded)
    if target.name != STABLE_NAMES[component]:
        raise UpdateInstallError('目标文件名与稳定名不符')
    if target.is_symlink() or not target.is_file():
        raise UpdateInstallError('目标文件不存在或不是普通文件')
    if downloaded.is_symlink() or not downloaded.is_file():
        raise UpdateInstallError('下载文件不存在或不是普通文件')
    return component, target, downloaded


def prepare_install(inputs, *, restart_gui, config_path):
    """校验输入并在安装卷事务目录生成冻结计划，不修改目标文件。

    Args:
        inputs: ``(candidate, target, downloaded_path)`` 序列。
        restart_gui: 是否在安装前重新启动界面。
        config_path: 当前配置文件路径；新建草稿为 None。

    Returns:
        InstallPlan: 已写入并复核的安装计划。

    Raises:
        UpdateInstallError: 任一输入、摘要或路径不符合规则；失败时
            删除事务目录且不改目标。
    """
    pairs = list(inputs or ())
    if not pairs:
        raise UpdateInstallError('没有可安装的组件')
    validated = []
    components = set()
    for candidate, target, downloaded in pairs:
        component, target, downloaded = _validate_input(
            candidate, target, downloaded)
        if component in components:
            raise UpdateInstallError('安装组件重复')
        components.add(component)
        validated.append((component, candidate, target, downloaded))
    parents = {str(target.parent.resolve()) for _, _, target, _ in validated}
    if len(parents) != 1:
        raise UpdateInstallError('目标不在同一安装目录')
    install_root = Path(os.path.abspath(str(validated[0][2].parent)))
    _assert_install_root(install_root)
    validated.sort(key=lambda item: COMPONENT_ORDER.index(item[0]))
    plan_id = secrets.token_hex(16)
    transaction = install_root / TRANSACTION_DIR_NAME / plan_id
    try:
        transaction.mkdir(parents=True)
        helper_copy = transaction / HELPER_NAME
        helper_source = helper_source_path()
        if not helper_source.is_file():
            raise UpdateInstallError('缺少安装 Helper')
        shutil.copyfile(helper_source, helper_copy)
        helper_sha256 = calculate_sha256(helper_copy)
        members = []
        for component, candidate, target, downloaded in validated:
            staged = transaction / f'staged-{STABLE_NAMES[component]}'
            shutil.copyfile(downloaded, staged)
            if staged.stat().st_size != candidate.size:
                raise UpdateInstallError('暂存文件大小不符')
            if calculate_sha256(staged) != candidate.sha256.lower():
                raise UpdateInstallError('暂存文件摘要不符')
            old_size = target.stat().st_size
            old_sha256 = calculate_sha256(target)
            members.append(InstallMember(
                candidate=candidate,
                target=target,
                staged=staged,
                backup=transaction / f'backup-{STABLE_NAMES[component]}',
                old_sha256=old_sha256,
                old_size=old_size,
            ))
        initiator_pid, initiator_created_at = _initiator_identity()
        options_path = (
            None if config_path is None else Path(config_path))
        payload = _plan_payload(
            plan_id, install_root, members, initiator_pid,
            initiator_created_at, restart_gui, options_path, helper_sha256,
            GUI_WAIT_SECONDS)
        plan_bytes = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')
        _atomic_write(transaction / PLAN_NAME, plan_bytes)
        _atomic_write(
            transaction / PLAN_DIGEST_NAME,
            hashlib.sha256(plan_bytes).hexdigest().encode('ascii'))
    except Exception as error:
        shutil.rmtree(transaction, ignore_errors=True)
        if isinstance(error, UpdateInstallError):
            raise
        raise UpdateInstallError('安装计划准备失败') from error
    return InstallPlan(
        plan_id=plan_id,
        install_root=install_root,
        members=tuple(members),
        initiator_pid=initiator_pid,
        initiator_created_at=initiator_created_at,
        restart_gui=bool(restart_gui),
        config_path=options_path,
    )


def _valid_plan_id(plan_id):
    """判断取值是否为 32 位小写十六进制事务标识。

    Args:
        plan_id: 待检查取值。

    Returns:
        bool: 格式合法时为 True。
    """
    return (isinstance(plan_id, str)
            and len(plan_id) == _PLAN_ID_LENGTH
            and all(character in '0123456789abcdef'
                    for character in plan_id))


def _transaction_dir(install_root, plan_id):
    """按安装根与计划标识构造事务目录。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。

    Returns:
        Path: 事务目录。

    Raises:
        UpdateInstallError: 计划标识格式非法。
    """
    if not _valid_plan_id(plan_id):
        raise UpdateInstallError('安装计划标识非法')
    return Path(install_root) / TRANSACTION_DIR_NAME / plan_id


def _verify_transaction(plan):
    """重读事务目录并校验计划摘要与 Helper 摘要。

    Args:
        plan: 待启动的安装计划。

    Returns:
        Path: 已校验的事务目录。

    Raises:
        UpdateInstallError: 计划缺失、摘要不符或 Helper 被替换。
    """
    return _verify_transaction_dir(plan.install_root, plan.plan_id)


def _verify_transaction_dir(install_root, plan_id):
    """按安装根与计划标识重读事务并校验计划与 Helper 摘要。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。

    Returns:
        Path: 已校验的事务目录。

    Raises:
        UpdateInstallError: 计划缺失、摘要不符或 Helper 被替换。
    """
    transaction = _transaction_dir(install_root, plan_id)
    plan_path = transaction / PLAN_NAME
    digest_path = transaction / PLAN_DIGEST_NAME
    try:
        plan_bytes = plan_path.read_bytes()
        stored = digest_path.read_text(encoding='utf-8').strip().lower()
    except OSError as error:
        raise UpdateInstallError('安装计划缺失') from error
    if hashlib.sha256(plan_bytes).hexdigest() != stored:
        raise UpdateInstallError('安装计划摘要不符')
    try:
        payload = json.loads(plan_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as error:
        raise UpdateInstallError('安装计划无法解析') from error
    if not isinstance(payload, dict) or payload.get('plan_id') != plan_id:
        raise UpdateInstallError('安装计划标识不符')
    helper_digest = payload.get('helper_sha256')
    if not isinstance(helper_digest, str):
        raise UpdateInstallError('安装计划缺少 Helper 摘要')
    helper_copy = transaction / HELPER_NAME
    try:
        actual = calculate_sha256(helper_copy)
    except OSError as error:
        raise UpdateInstallError('安装 Helper 缺失') from error
    if actual != helper_digest.lower():
        raise UpdateInstallError('安装 Helper 摘要不符')
    return transaction


def _powershell_path():
    """返回系统 Windows PowerShell 5.1 路径。

    Returns:
        Path: powershell.exe 路径。
    """
    system_root = os.environ.get('SystemRoot', r'C:\Windows')
    return (Path(system_root) / 'System32' / 'WindowsPowerShell' / 'v1.0' /
            'powershell.exe')


def start_install(plan):
    """重读并校验事务，然后以 PowerShell 5.1 启动 Install 模式 Helper。

    Args:
        plan: 已准备的安装计划。

    Returns:
        subprocess.Popen: 未等待的 Helper 进程。

    Raises:
        UpdateInstallError: 事务或 Helper 摘要不符，或进程无法创建。
    """
    transaction = _verify_transaction(plan)
    helper = transaction / HELPER_NAME
    arguments = [
        str(_powershell_path()),
        '-NoProfile',
        '-NonInteractive',
        '-ExecutionPolicy',
        'Bypass',
        '-File',
        str(helper),
        '-Mode',
        'Install',
        '-TransactionId',
        plan.plan_id,
    ]
    try:
        return subprocess.Popen(
            arguments,
            cwd=str(transaction),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=(
                getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)),
        )
    except OSError as error:
        raise UpdateInstallError('无法启动安装 Helper') from error


def _read_state(state_path, expected_transaction_id=None):
    """只读解析 state.ini 的键值。

    Args:
        state_path: 状态文件路径。
        expected_transaction_id: 需要匹配的事务标识。

    Returns:
        dict[str, str] | None: 键值映射；缺失、不可读、无法解析或
        事务标识不符时为 None。
    """
    try:
        text = Path(state_path).read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return None
    values = {}
    for line in text.splitlines():
        key, separator, value = line.partition('=')
        if not separator:
            continue
        name = key.strip().lower()
        if name:
            if name in values:
                return None
            values[name] = value.strip()
    if expected_transaction_id is not None:
        if values.get('transaction_id') != expected_transaction_id:
            return None
    return values


def _read_state_phase(state_path, expected_transaction_id=None):
    """只读解析 state.ini 的 phase 字段。

    Args:
        state_path: 状态文件路径。
        expected_transaction_id: 需要匹配的事务标识。

    Returns:
        str | None: 阶段名；缺失、不可读、无法解析或标识不符时为 None。
    """
    values = _read_state(state_path, expected_transaction_id)
    if values is None:
        return None
    phase = values.get('phase')
    return phase or None


def wait_for_ready(install_root, plan_id, *, timeout=30.0, interval=0.05,
                   process=None):
    """只读轮询事务状态，等待 Helper 完成备份并写入 ready。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。
        timeout: 最长等待秒数。
        interval: 轮询间隔秒数。
        process: 可选 Helper 进程；已退出且未 ready 时立即返回 False。

    Returns:
        bool: 已进入 ready 或更后续阶段时为 True；超时、取消、进程提前
        退出或状态损坏时为 False；不清理任何证据。
    """
    state_path = (
        Path(install_root) / TRANSACTION_DIR_NAME / plan_id / STATE_NAME)
    deadline = time.monotonic() + timeout
    while True:
        phase = _read_state_phase(state_path, plan_id)
        if phase in _READY_PHASES:
            return True
        if phase in _FAILED_PHASES:
            return False
        if process is not None and process.poll() is not None:
            phase = _read_state_phase(state_path, plan_id)
            return phase in _READY_PHASES
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def wait_for_terminal(install_root, plan_id, *, process=None, timeout=300.0,
                      interval=0.1):
    """只读轮询事务终态，供 CLI 安装结果回传。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。
        process: 可选 Helper 进程；已退出且无终态时立即返回 None。
        timeout: 最长等待秒数。
        interval: 轮询间隔秒数。

    Returns:
        str | None: committed、rolled_back、recovery_required、cancelled
        之一；进程提前退出、超时或状态损坏时为 None。
    """
    state_path = (
        Path(install_root) / TRANSACTION_DIR_NAME / plan_id / STATE_NAME)
    deadline = time.monotonic() + timeout
    while True:
        if process is None:
            phase = _read_state_phase(state_path, plan_id)
            if phase in _TERMINAL_PHASES:
                return phase
        else:
            exit_code = process.poll()
            if exit_code is not None:
                values = _read_state(state_path, plan_id)
                if values is None or values.get('helper_pid') != str(process.pid):
                    return None
                phase = values.get('phase')
                expected_codes = {
                    'committed': (0,), 'rolled_back': (0, 3),
                    'recovery_required': (4,), 'cancelled': (2, 5),
                }
                if exit_code in expected_codes.get(phase, ()):
                    return phase
                return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def discard_transaction(install_root, plan_id):
    """删除指定事务目录及其暂存与备份。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。
    """
    shutil.rmtree(_transaction_dir(install_root, plan_id), ignore_errors=True)


def _path_key(path):
    """把路径规范化为可比较键；None 返回空串。

    Args:
        path: 路径或 None。

    Returns:
        str: 规范化后的绝对路径键。
    """
    if path is None:
        return ''
    return os.path.normcase(os.path.abspath(str(path)))


def _digest_or_none(path):
    """只读计算文件摘要，缺失或不可读时返回 None。

    Args:
        path: 文件路径。

    Returns:
        str | None: 小写十六进制摘要。
    """
    try:
        return calculate_sha256(Path(path))
    except OSError:
        return None


def _probe_lock(transaction_root):
    """只读探测安装锁是否被占用，不创建锁文件。

    Args:
        transaction_root: 事务根目录。

    Returns:
        bool: 锁文件存在且无法独占打开时为 True。
    """
    lock_path = Path(transaction_root) / _LOCK_NAME
    try:
        if not lock_path.is_file():
            return False
    except OSError:
        return True
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateFileW(
        str(lock_path), _GENERIC_READ, 0, None, _OPEN_EXISTING, 0, None)
    if handle == _INVALID_HANDLE_VALUE:
        error = ctypes.get_last_error()
        if error == _ERROR_FILE_NOT_FOUND:
            return False
        if error in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
            return True
        return True
    kernel32.CloseHandle(handle)
    return False


def _helper_alive(values):
    """判断状态记录的 Helper PID 与创建时间是否仍对应存活进程。

    Args:
        values: state.ini 键值映射。

    Returns:
        bool: 记录身份与现状一致时为 True。
    """
    pid_text = values.get('helper_pid')
    created_text = values.get('helper_created_at')
    if not pid_text or not created_text:
        return False
    try:
        pid = int(pid_text)
        expected = int(str(created_text).strip())
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        actual = _process_creation_epoch(pid)
    except (UpdateInstallError, OSError):
        return False
    return abs(actual - expected) <= _HELPER_ALIVE_TOLERANCE


def _load_transaction_plan(install_root, plan_id):
    """重读并校验事务计划，返回计划字典。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。

    Returns:
        tuple[Path, dict]: 事务目录与计划字典。

    Raises:
        UpdateInstallError: 计划摘要、结构或成员路径不符合规则。
    """
    transaction = _verify_transaction_dir(install_root, plan_id)
    try:
        payload = json.loads(
            (transaction / PLAN_NAME).read_bytes().decode('utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise UpdateInstallError('安装计划无法解析') from error
    if not isinstance(payload, dict) or payload.get('schema') != SCHEMA:
        raise UpdateInstallError('安装计划结构不符')
    if _path_key(payload.get('install_root')) != _path_key(install_root):
        raise UpdateInstallError('安装计划根目录不符')
    members = payload.get('members')
    if not isinstance(members, list) or not members:
        raise UpdateInstallError('安装计划缺少成员')
    seen = set()
    for member in members:
        if not isinstance(member, dict):
            raise UpdateInstallError('安装计划成员不合法')
        component = member.get('component')
        if component not in STABLE_NAMES or component in seen:
            raise UpdateInstallError('安装计划成员不合法')
        seen.add(component)
        try:
            target = Path(member['target'])
            staged = Path(member['staged'])
            backup = Path(member['backup'])
            old_digest = member['old_sha256']
        except (KeyError, TypeError) as error:
            raise UpdateInstallError('安装计划成员不合法') from error
        if (target.name != STABLE_NAMES[component]
                or _path_key(target.parent) != _path_key(install_root)):
            raise UpdateInstallError('安装计划目标路径不符')
        if (_path_key(staged.parent) != _path_key(transaction)
                or _path_key(backup.parent) != _path_key(transaction)):
            raise UpdateInstallError('安装计划事务路径不符')
        if not isinstance(old_digest, str) or not old_digest:
            raise UpdateInstallError('安装计划缺少旧摘要')
    return transaction, payload


def _members_recoverable(payload, values):
    """按实际目标摘要判断全部成员是否具备恢复路径。

    Args:
        payload: 已校验的计划字典。
        values: state.ini 键值映射。

    Returns:
        bool: 所有成员都无需写目标或可用完好备份恢复时为 True。
    """
    for member in payload['members']:
        component = member['component']
        old_digest = member['old_sha256'].lower()
        if _is_reparse_point(Path(member['target'])):
            return False
        if _is_reparse_point(Path(member['backup'])):
            return False
        current = _digest_or_none(member['target'])
        if current == old_digest:
            continue
        if values.get(f'{component}.replace_intent') != 'true':
            return False
        if _digest_or_none(member['backup']) != old_digest:
            return False
    return True


def _inspect_transaction(install_root, plan_id):
    """评估单个事务的状态；无法解析时抛异常由上层归为 blocked。

    Args:
        install_root: 安装根目录。
        plan_id: 计划标识。

    Returns:
        str: terminal、active、recoverable 或 blocked。

    Raises:
        UpdateInstallError: 计划、状态或结构不合法。
    """
    transaction, payload = _load_transaction_plan(install_root, plan_id)
    values = _read_state(transaction / STATE_NAME, plan_id)
    if values is None:
        return 'blocked'
    if values.get('schema') != str(SCHEMA):
        return 'blocked'
    try:
        plan_digest = (
            transaction / PLAN_DIGEST_NAME).read_text(
                encoding='utf-8').strip().lower()
    except OSError:
        return 'blocked'
    if values.get('plan_digest', '').strip().lower() != plan_digest:
        return 'blocked'
    phase = values.get('phase')
    if phase in _CLEAR_PHASES:
        return 'terminal'
    if phase not in _RECOVERY_PHASES:
        return 'blocked'
    if _helper_alive(values):
        return 'active'
    if not _members_recoverable(payload, values):
        return 'blocked'
    return 'recoverable'


def _report(status, transaction_id):
    """构造只读探测结果与中文安全文案。

    Args:
        status: 状态名。
        transaction_id: 被判定的计划标识或 None。

    Returns:
        dict: status、transaction_id 与 message。
    """
    if status == 'recoverable':
        message = (
            '检测到未完成的安装事务，请使用 --recover-transaction '
            f'{transaction_id} 恢复。')
    else:
        message = _STATUS_MESSAGES[status]
    return {
        'status': status,
        'transaction_id': transaction_id,
        'message': message,
    }


def inspect_installation(root):
    """只读扫描安装目录下的遗留事务，不创建、修改或删除任何文件。

    Args:
        root: 安装根目录。

    Returns:
        dict: status 为 clear、active、recoverable 或 blocked，
        以及被判定的 transaction_id 与中文安全文案。
    """
    install_root = Path(os.path.abspath(str(root)))
    transaction_root = install_root / TRANSACTION_DIR_NAME
    # 先确认不存在事务根：没有 .2rpm-update 时不得因安装根重解析祖先而拦截启动。
    try:
        info = os.stat(transaction_root)
        if not stat.S_ISDIR(info.st_mode):
            return _report('blocked', None)
    except FileNotFoundError:
        return _report('clear', None)
    except OSError:
        return _report('blocked', None)
    try:
        _assert_install_root(install_root)
    except UpdateInstallError:
        return _report('blocked', None)
    if _is_reparse_point(transaction_root):
        return _report('blocked', None)
    try:
        entries = list(transaction_root.iterdir())
    except OSError:
        return _report('blocked', None)
    lock_held = _probe_lock(transaction_root)
    results = []
    for entry in entries:
        name = entry.name
        try:
            if name == _LOCK_NAME:
                if not entry.is_file():
                    return _report('blocked', None)
                continue
            if not entry.is_dir() or not _valid_plan_id(name):
                return _report('blocked', None)
            try:
                status = _inspect_transaction(install_root, name)
            except (UpdateInstallError, OSError, ValueError):
                status = 'blocked'
            results.append((name, status))
        except OSError:
            return _report('blocked', None)
    if not results:
        if lock_held:
            return _report('blocked', None)
        return _report('clear', None)
    blocked = sorted(name for name, status in results if status == 'blocked')
    nonterminal = sorted(
        name for name, status in results
        if status in ('active', 'recoverable'))
    active = sorted(name for name, status in results if status == 'active')
    recoverable = sorted(
        name for name, status in results if status == 'recoverable')
    if blocked:
        return _report('blocked', blocked[0])
    if lock_held:
        if nonterminal:
            return _report('active', nonterminal[0])
        names = sorted(name for name, _status in results)
        if names:
            return _report('active', names[0])
        return _report('blocked', None)
    if active:
        return _report('active', active[0])
    if recoverable:
        return _report('recoverable', recoverable[0])
    return _report('clear', None)


def request_recovery(root, transaction_id):
    """确认事务可恢复后，以 PowerShell 5.1 启动独立 Recover Helper。

    Args:
        root: 安装根目录。
        transaction_id: 需要恢复的事务标识。

    Returns:
        subprocess.Popen: 未等待的 Helper 进程。

    Raises:
        UpdateInstallError: 标识非法、事务当前不可恢复或进程无法创建。
    """
    if not _valid_plan_id(transaction_id):
        raise UpdateInstallError('安装计划标识非法')
    install_root = Path(os.path.abspath(str(root)))
    _assert_install_root(install_root)
    report = inspect_installation(install_root)
    if (report.get('status') != 'recoverable'
            or report.get('transaction_id') != transaction_id):
        raise UpdateInstallError('安装事务当前不可恢复')
    transaction = _verify_transaction_dir(install_root, transaction_id)
    helper = transaction / HELPER_NAME
    arguments = [
        str(_powershell_path()),
        '-NoProfile',
        '-NonInteractive',
        '-ExecutionPolicy',
        'Bypass',
        '-File',
        str(helper),
        '-Mode',
        'Recover',
        '-TransactionId',
        transaction_id,
    ]
    try:
        return subprocess.Popen(
            arguments,
            cwd=str(transaction),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=(
                getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)),
        )
    except OSError as error:
        raise UpdateInstallError('无法启动恢复 Helper') from error
