#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结更新验收：真实旧/新 EXE 在临时沙盒内被更新与整体回滚。

本模块只使用被复制到临时沙盒的真实冻结产物和产品 ``update_install``
API，不 mock Helper、不伪造字节、不访问网络。缺少旧/新可执行文件或
内嵌组件身份时直接失败，不静默跳过。
"""

import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path

import psutil

from desktop_support import GUI_TITLE
from desktop_support import CREATE_NO_WINDOW
from desktop_support import post_close
from desktop_support import record_metric
from desktop_support import restricted_env
from desktop_support import terminate
from desktop_support import wait_exit
from desktop_support import wait_for_window
from desktop_support import visible_windows
from desktop_support import window_owner
from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.webgui.self_updater import install as update_install
from modules.webgui.build_identity import read_identity_resource
from modules.webgui.self_updater.catalog import Candidate

GUI_STABLE = update_install.STABLE_NAMES['gui']
CLI_STABLE = update_install.STABLE_NAMES['cli']
BUSINESS_YAML = '业务 配置.yaml'
INSTALL_DIR = '安装 目录'
HELPER_TIMEOUT = 240.0
VERIFY_TIMEOUT = 120.0
DEAD_PID = 999999


def _sha256(path):
    """计算文件 SHA256 小写十六进制摘要。

    Args:
        path: 目标文件路径。

    Returns:
        str: 小写摘要。
    """
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _write_business_yaml(path):
    """写入一份普通业务 YAML，作为更新期间不得改动的旁观文件。

    Args:
        path: 目标配置文件路径。
    """
    stream = io.StringIO()
    _make_write_yaml().dump(
        get_default_config(for_file_creation=True), stream)
    path.write_text(stream.getvalue(), encoding='utf-8')


def _candidate(component, executable):
    """按真实新产物构造受检候选。

    Args:
        component: 组件名，gui 或 cli。
        executable: 真实冻结产物路径。

    Returns:
        Candidate: 摘要与大小与真实文件一致的候选。
    """
    data = Path(executable).read_bytes()
    identity = read_identity_resource(executable)
    assert identity is not None, f'新产物缺少内嵌身份：{executable}'
    return Candidate(
        component=component,
        version=identity.version,
        tool=identity.tool,
        architecture=identity.architecture,
        release_id=1,
        asset_id=1 if component == 'gui' else 2,
        asset_name=f'{component}-{identity.version}.exe',
        url=f'https://example.invalid/{component}.exe',
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        prerelease=False)


def _install_root(tmp_path):
    """创建沙盒安装目录；目录名包含中文与空格。

    Args:
        tmp_path: 用例临时目录。

    Returns:
        Path: 安装根目录。
    """
    root = tmp_path / INSTALL_DIR
    root.mkdir(parents=True)
    return root


def _copy_in(executable, install_root, stable_name):
    """把真实冻结产物复制为安装目录内的稳定目标名。

    Args:
        executable: 源可执行文件。
        install_root: 安装根目录。
        stable_name: 稳定文件名。

    Returns:
        Path: 复制后的目标路径。
    """
    target = install_root / stable_name
    shutil.copy2(executable, target)
    assert _sha256(target) == _sha256(executable)
    return target


def _phase(plan):
    """只读读取本事务的 phase 字段。

    Args:
        plan: 已准备的安装计划。

    Returns:
        str | None: 当前阶段。
    """
    state_path = (
        plan.install_root / update_install.TRANSACTION_DIR_NAME /
        plan.plan_id / update_install.STATE_NAME)
    return update_install._read_state_phase(state_path, plan.plan_id)


def _launch_old_gui(target, cwd):
    """启动沙盒内旧 GUI 并等待真实窗口与 WebView2。

    Args:
        target: 旧 GUI 稳定目标路径。
        cwd: 无关工作目录。

    Returns:
        tuple[subprocess.Popen, int]: GUI 进程与窗口句柄。
    """
    process = subprocess.Popen(
        [str(target)], cwd=str(cwd), env=restricted_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    hwnd, _ = wait_for_window(
        process.pid, GUI_TITLE, timeout=30.0, require_webview2=True)
    if hwnd is None:
        terminate(process)
        raise AssertionError('沙盒旧 GUI 未在 30s 内显示真实窗口')
    return process, hwnd


def _initiator_of(process):
    """返回进程 PID 与产品口径的创建时间（epoch 秒字符串）。

    Args:
        process: 已启动的 GUI 进程。

    Returns:
        tuple[int, str]: 发起进程身份。
    """
    epoch = update_install._process_creation_epoch(process.pid)
    return process.pid, str(int(epoch))


def _make_plan(monkeypatch, install_root, inputs, initiator):
    """注入真实发起者身份并生成安装计划。

    Args:
        monkeypatch: pytest 补丁对象。
        install_root: 安装根目录。
        inputs: ``(candidate, target, downloaded)`` 序列。
        initiator: 发起进程 (pid, 创建时间)。

    Returns:
        InstallPlan: 已准备的计划。
    """
    monkeypatch.setattr(
        update_install, '_initiator_identity', lambda: initiator)
    plan = update_install.prepare_install(
        tuple(inputs), restart_gui=False, config_path=None)
    assert plan.install_root == install_root
    return plan


def _force_expected_version(plan, component, version):
    """改写计划成员的期望版本并同步计划摘要，供自验证失败演练。

    Args:
        plan: 已准备的安装计划。
        component: 需要改写版本期望的组件名。
        version: 写入计划的错误期望版本。
    """
    transaction = (
        plan.install_root / update_install.TRANSACTION_DIR_NAME /
        plan.plan_id)
    plan_path = transaction / update_install.PLAN_NAME
    payload = json.loads(plan_path.read_text(encoding='utf-8'))
    for member in payload['members']:
        if member['component'] == component:
            member['version'] = version
            break
    else:
        raise AssertionError(f'计划缺少组件: {component}')
    data = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')
    plan_path.write_bytes(data)
    (transaction / update_install.PLAN_DIGEST_NAME).write_text(
        hashlib.sha256(data).hexdigest(), encoding='ascii')


def _run_verify(executable, sha256, version):
    """运行产物内置的只读验证入口并返回退出码。

    Args:
        executable: 已替换的目标路径。
        sha256: 期望摘要。
        version: 期望内嵌版本。

    Returns:
        int: 产物自身验证退出码。
    """
    completed = subprocess.run(
        [str(executable), '--self-update-verify',
         '--expected-sha256', sha256, '--expected-version', version],
        cwd=str(Path(executable).parent), env=restricted_env(),
        stdin=subprocess.DEVNULL, capture_output=True,
        timeout=VERIFY_TIMEOUT, creationflags=CREATE_NO_WINDOW)
    return completed.returncode


def _download(tmp_path, component, executable):
    """把真实新产物复制到沙盒下载目录。

    Args:
        tmp_path: 用例临时目录。
        component: 组件名。
        executable: 真实新产物。

    Returns:
        Path: 沙盒内下载路径。
    """
    downloads = tmp_path / '下载 目录'
    downloads.mkdir(exist_ok=True)
    destination = downloads / f'{component}-new.exe'
    shutil.copy2(executable, destination)
    return destination


def _no_gui_process(target):
    """判断是否不存在以稳定 GUI 目标为镜像的存活进程。

    Args:
        target: 安装目录内的 GUI 目标路径。

    Returns:
        bool: 没有对应进程时为 True。
    """
    expected = Path(target).resolve()
    for process in psutil.process_iter(['exe']):
        try:
            exe = process.info.get('exe')
            if exe and Path(exe).resolve() == expected:
                return False
        except (psutil.Error, OSError):
            continue
    return True


def test_frozen_gui_only_update_replaces_target(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch):
    """旧 GUI 起窗后由真实 Helper 替换，GUI 未参与 CLI 保持不变。"""
    root = _install_root(tmp_path)
    old_gui = _copy_in(old_gui_exe, root, GUI_STABLE)
    old_cli = _copy_in(old_cli_exe, root, CLI_STABLE)
    business = root / BUSINESS_YAML
    _write_business_yaml(business)
    business_digest = _sha256(business)
    old_gui_sha = _sha256(old_gui)
    old_cli_sha = _sha256(old_cli)

    gui_process = None
    helper = None
    try:
        gui_process, hwnd = _launch_old_gui(old_gui, tmp_path)
        initiator = _initiator_of(gui_process)
        downloaded = _download(tmp_path, 'gui', gui_exe)
        candidate = _candidate('gui', gui_exe)
        plan = _make_plan(
            monkeypatch, root,
            ((candidate, old_gui, downloaded),), initiator)

        helper = update_install.start_install(plan)
        assert update_install.wait_for_ready(
            plan.install_root, plan.plan_id, process=helper, timeout=60.0)
        assert _phase(plan) == 'ready'
        assert gui_process.poll() is None, 'ready 阶段旧 GUI 已提前退出'
        record_metric('frozen_update_gui_alive_at_ready', True)

        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(gui_process, 20.0), '旧 GUI 未在 20s 内退出'
        assert update_install.wait_for_terminal(
            plan.install_root, plan.plan_id, process=helper,
            timeout=HELPER_TIMEOUT) == 'committed'
        code = helper.wait(timeout=60)

        assert code == 0, f'Helper 退出码={code}'
        assert _phase(plan) == 'committed'
        assert _sha256(old_gui) == candidate.sha256
        assert read_identity_resource(old_gui) == read_identity_resource(gui_exe)
        member = next(item for item in plan.members
                      if item.candidate.component == 'gui')
        assert _sha256(member.backup) == old_gui_sha
        assert read_identity_resource(member.backup) is not None
        assert _sha256(old_cli) == old_cli_sha, 'GUI 单独更新改动了 CLI'
        assert _sha256(business) == business_digest, '业务 YAML 被改动'
        assert _run_verify(old_gui, candidate.sha256, candidate.version) == 0
    finally:
        if helper is not None and helper.poll() is None:
            helper.kill()
            helper.wait(timeout=10)
        if gui_process is not None:
            terminate(gui_process)


def test_frozen_cli_only_update_replaces_target(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch):
    """旧 CLI 不运行时由 Helper 独立替换，GUI 不参与也不被关闭。"""
    root = _install_root(tmp_path)
    old_gui = _copy_in(old_gui_exe, root, GUI_STABLE)
    old_cli = _copy_in(old_cli_exe, root, CLI_STABLE)
    business = root / BUSINESS_YAML
    _write_business_yaml(business)
    business_digest = _sha256(business)
    old_gui_sha = _sha256(old_gui)
    old_cli_sha = _sha256(old_cli)

    gui_process = None
    helper = None
    try:
        gui_process, hwnd = _launch_old_gui(old_gui, tmp_path)
        owner = psutil.Process(window_owner(hwnd))
        created_at = owner.create_time()
        initiator = _initiator_of(owner)
        downloaded = _download(tmp_path, 'cli', cli_exe)
        candidate = _candidate('cli', cli_exe)
        plan = _make_plan(
            monkeypatch, root,
            ((candidate, old_cli, downloaded),), initiator)

        helper = update_install.start_install(plan)
        assert update_install.wait_for_terminal(
            plan.install_root, plan.plan_id, process=helper,
            timeout=HELPER_TIMEOUT) == 'committed'
        code = helper.wait(timeout=60)

        assert code == 0, f'Helper 退出码={code}'
        assert _phase(plan) == 'committed'
        assert _sha256(old_cli) == candidate.sha256
        assert read_identity_resource(old_cli) == read_identity_resource(cli_exe)
        member = next(item for item in plan.members
                      if item.candidate.component == 'cli')
        assert _sha256(member.backup) == old_cli_sha
        assert _sha256(old_gui) == old_gui_sha, 'CLI 单独更新改动了 GUI'
        assert gui_process.poll() is None, 'CLI 单独更新关闭了 GUI'
        assert owner.is_running() and owner.create_time() == created_at
        assert window_owner(hwnd) == initiator[0], 'GUI 窗口所属 PID 改变'
        assert any(handle == hwnd for handle, _ in visible_windows(owner.pid))
        record_metric('frozen_cli_only_gui_survived', {
            'pid': owner.pid, 'created_at': created_at, 'hwnd': hwnd})
        assert _sha256(business) == business_digest, '业务 YAML 被改动'
        assert _run_verify(old_cli, candidate.sha256, candidate.version) == 0
    finally:
        if helper is not None and helper.poll() is None:
            helper.kill()
            helper.wait(timeout=10)
        if gui_process is not None:
            terminate(gui_process)


def test_frozen_joint_update_replaces_both_targets(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch):
    """联合更新在旧 GUI 退出后替换两份目标并分别通过只读验证。"""
    root = _install_root(tmp_path)
    old_gui = _copy_in(old_gui_exe, root, GUI_STABLE)
    old_cli = _copy_in(old_cli_exe, root, CLI_STABLE)
    business = root / BUSINESS_YAML
    _write_business_yaml(business)
    business_digest = _sha256(business)
    old_gui_sha = _sha256(old_gui)
    old_cli_sha = _sha256(old_cli)

    gui_process = None
    helper = None
    try:
        gui_process, hwnd = _launch_old_gui(old_gui, tmp_path)
        initiator = _initiator_of(gui_process)
        gui_download = _download(tmp_path, 'gui', gui_exe)
        cli_download = _download(tmp_path, 'cli', cli_exe)
        gui_candidate = _candidate('gui', gui_exe)
        cli_candidate = _candidate('cli', cli_exe)
        plan = _make_plan(
            monkeypatch, root,
            ((gui_candidate, old_gui, gui_download),
             (cli_candidate, old_cli, cli_download)),
            initiator)

        helper = update_install.start_install(plan)
        assert update_install.wait_for_ready(
            plan.install_root, plan.plan_id, process=helper, timeout=60.0)
        assert gui_process.poll() is None, 'ready 阶段旧 GUI 已提前退出'
        record_metric('frozen_joint_gui_alive_at_ready', True)

        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(gui_process, 20.0), '旧 GUI 未在 20s 内退出'
        assert update_install.wait_for_terminal(
            plan.install_root, plan.plan_id, process=helper,
            timeout=HELPER_TIMEOUT) == 'committed'
        code = helper.wait(timeout=60)

        assert code == 0, f'Helper 退出码={code}'
        assert _phase(plan) == 'committed'
        assert _sha256(old_gui) == gui_candidate.sha256
        assert _sha256(old_cli) == cli_candidate.sha256
        assert read_identity_resource(old_gui) == read_identity_resource(gui_exe)
        assert read_identity_resource(old_cli) == read_identity_resource(cli_exe)
        members = {item.candidate.component: item for item in plan.members}
        assert _sha256(members['gui'].backup) == old_gui_sha
        assert _sha256(members['cli'].backup) == old_cli_sha
        assert _sha256(business) == business_digest, '业务 YAML 被改动'
        assert _run_verify(
            old_gui, gui_candidate.sha256, gui_candidate.version) == 0
        assert _run_verify(
            old_cli, cli_candidate.sha256, cli_candidate.version) == 0
    finally:
        if helper is not None and helper.poll() is None:
            helper.kill()
            helper.wait(timeout=10)
        if gui_process is not None:
            terminate(gui_process)


def test_frozen_joint_verify_failure_rolls_back_both(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch):
    """联合更新中一个成员版本不符时，两份真实目标整体回滚并保留备份。"""
    root = _install_root(tmp_path)
    old_gui = _copy_in(old_gui_exe, root, GUI_STABLE)
    old_cli = _copy_in(old_cli_exe, root, CLI_STABLE)
    business = root / BUSINESS_YAML
    _write_business_yaml(business)
    business_digest = _sha256(business)
    old_gui_sha = _sha256(old_gui)
    old_cli_sha = _sha256(old_cli)

    gui_process = None
    helper = None
    try:
        gui_process, hwnd = _launch_old_gui(old_gui, tmp_path)
        initiator = _initiator_of(gui_process)
        gui_download = _download(tmp_path, 'gui', gui_exe)
        cli_download = _download(tmp_path, 'cli', cli_exe)
        gui_candidate = _candidate('gui', gui_exe)
        cli_candidate = _candidate('cli', cli_exe)
        plan = _make_plan(
            monkeypatch, root,
            ((gui_candidate, old_gui, gui_download),
             (cli_candidate, old_cli, cli_download)),
            initiator)
        # 暂存摘要保持真实，仅把计划期望版本改错，使 Helper 自验证返回 3。
        _force_expected_version(plan, 'cli', 'v9.9.99')

        helper = update_install.start_install(plan)
        assert update_install.wait_for_ready(
            plan.install_root, plan.plan_id, process=helper, timeout=60.0)
        assert post_close(hwnd), 'WM_CLOSE 投递失败'
        assert wait_exit(gui_process, 20.0), '旧 GUI 未在 20s 内退出'
        assert update_install.wait_for_terminal(
            plan.install_root, plan.plan_id, process=helper,
            timeout=HELPER_TIMEOUT) == 'rolled_back'
        code = helper.wait(timeout=60)

        assert code == 3, f'Helper 退出码={code}'
        assert _phase(plan) == 'rolled_back'
        log_path = (
            plan.install_root / update_install.TRANSACTION_DIR_NAME /
            plan.plan_id / 'helper.log')
        assert 'verify failed: cli' in log_path.read_text(
            encoding='utf-8', errors='replace'), '未证明回滚来自真实自验证失败'
        assert _sha256(old_gui) == old_gui_sha
        assert _sha256(old_cli) == old_cli_sha
        assert read_identity_resource(old_gui) == read_identity_resource(
            old_gui_exe)
        assert read_identity_resource(old_cli) == read_identity_resource(
            old_cli_exe)
        members = {item.candidate.component: item for item in plan.members}
        assert _sha256(members['gui'].backup) == old_gui_sha
        assert _sha256(members['cli'].backup) == old_cli_sha
        assert members['gui'].backup.is_file()
        assert members['cli'].backup.is_file()
        assert _sha256(business) == business_digest, '业务 YAML 被改动'
    finally:
        if helper is not None and helper.poll() is None:
            helper.kill()
            helper.wait(timeout=10)
        if gui_process is not None:
            terminate(gui_process)
