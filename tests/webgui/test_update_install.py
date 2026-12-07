#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""安装计划、原子持久化与 PowerShell 5.1 Helper 的真实沙盒测试。"""

import ctypes
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import pytest

from modules.webgui import update_install as legacy_install
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.self_updater import install
from modules.webgui.self_updater import ps1_fragments
from modules.webgui.self_updater import self_utils
from modules.webgui.update_catalog import Candidate
from tests.webgui.legacy_helper_fixture import LEGACY_HELPER_TEXT


SYSTEM_ROOT = Path(os.environ.get('SystemRoot', r'C:\Windows'))
POWERSHELL = (
    SYSTEM_ROOT / 'System32' / 'WindowsPowerShell' / 'v1.0' /
    'powershell.exe')
CSC = (
    SYSTEM_ROOT / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' /
    'csc.exe')
DEAD_PID = 999999


def _legacy_helper_bytes():
    """返回固化旧 Helper 的 UTF-8 BOM 与 CRLF 字节。

    Returns:
        bytes: 可直接写入临时事务的旧 Helper 字节。
    """
    text = LEGACY_HELPER_TEXT.replace('\r\n', '\n').replace('\r', '\n')
    if not text.endswith('\n'):
        text += '\n'
    return b'\xef\xbb\xbf' + text.replace('\n', '\r\n').encode('utf-8')


_FAKE_SOURCE = r'''
using System;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

class FakeExe
{
    static readonly string Version = "@VERSION@";
    static readonly bool ForceFail = @FORCE@;
    static readonly bool PoisonBackups = @POISON@;

    static int Main(string[] args)
    {
        string echoOut = Environment.GetEnvironmentVariable("FAKE_ECHO_OUT");
        if (!string.IsNullOrEmpty(echoOut))
        {
            File.WriteAllText(echoOut, string.Join("\n", args),
                              new UTF8Encoding(false));
            return 0;
        }
        if (args.Length > 0 && args[0] == "--self-update-verify")
        {
            string expectedSha = null;
            string expectedVersion = null;
            for (int i = 1; i < args.Length; i++)
            {
                if (args[i] == "--expected-sha256" && i + 1 < args.Length)
                {
                    expectedSha = args[++i];
                }
                else if (args[i] == "--expected-version" && i + 1 < args.Length)
                {
                    expectedVersion = args[++i];
                }
            }
            if (PoisonBackups)
            {
                CorruptBackups();
                return 3;
            }
            if (ForceFail)
            {
                return 3;
            }
            string self = Assembly.GetExecutingAssembly().Location;
            if (expectedSha == null
                || !string.Equals(ComputeSha256(self), expectedSha,
                                  StringComparison.OrdinalIgnoreCase))
            {
                return 2;
            }
            if (expectedVersion == null || expectedVersion != Version)
            {
                return 3;
            }
            return 0;
        }
        string raw = Environment.GetEnvironmentVariable("FAKE_SLEEP_MS");
        if (args.Length >= 2 && args[0] == "-c")
        {
            string lockState = "lock-held";
            try
            {
                string installRoot = Path.GetDirectoryName(
                    Assembly.GetExecutingAssembly().Location);
                string lockPath = Path.Combine(
                    installRoot, ".2rpm-update", "install.lock");
                using (FileStream probe = new FileStream(
                    lockPath, FileMode.OpenOrCreate, FileAccess.ReadWrite,
                    FileShare.None))
                {
                }
                lockState = "lock-free";
            }
            catch
            {
                lockState = "lock-held";
            }
            File.WriteAllText(args[1], lockState);
            return 0;
        }
        int sleep;
        if (!int.TryParse(raw, out sleep))
        {
            sleep = 60000;
        }
        Thread.Sleep(sleep);
        return 0;
    }

    static void CorruptBackups()
    {
        string root = Path.Combine(
            Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location),
            ".2rpm-update");
        if (!Directory.Exists(root))
        {
            return;
        }
        foreach (string directory in Directory.GetDirectories(root))
        {
            foreach (string file in Directory.GetFiles(directory, "backup-*.exe"))
            {
                File.WriteAllBytes(file, new byte[] { 0, 1, 2, 3, 4 });
            }
        }
    }

    static string ComputeSha256(string path)
    {
        using (SHA256 sha = SHA256.Create())
        using (FileStream stream = File.OpenRead(path))
        {
            byte[] hash = sha.ComputeHash(stream);
            StringBuilder builder = new StringBuilder();
            foreach (byte item in hash)
            {
                builder.Append(item.ToString("x2"));
            }
            return builder.ToString();
        }
    }
}
'''


def _sha256(path):
    """计算文件 SHA256 小写十六进制摘要。

    Args:
        path: 目标文件路径。

    Returns:
        str: 小写摘要。
    """
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(65536), b''):
            digest.update(block)
    return digest.hexdigest()


@pytest.fixture(scope='session')
def fake_exe(tmp_path_factory):
    """用系统 csc 编译测试用假 EXE，并按参数缓存结果。"""
    if not CSC.is_file():
        pytest.skip('缺少 csc.exe，无法编译假 EXE')
    source_dir = tmp_path_factory.mktemp('fake-exe')
    cache = {}

    def build(version, *, force_fail=False, poison=False):
        """编译指定版本与故障注入模式的假 EXE。

        Args:
            version: 编译期内嵌版本。
            force_fail: 验证时固定返回 3。
            poison: 验证时先破坏事务目录内备份再返回 3。

        Returns:
            Path: 编译后的可执行文件。
        """
        key = (version, force_fail, poison)
        if key in cache:
            return cache[key]
        tag = re.sub(r'[^0-9A-Za-z._-]', '_', version)
        stem = f'{tag}-{int(force_fail)}-{int(poison)}'
        source = source_dir / f'{stem}.cs'
        output = source_dir / f'{stem}.exe'
        text = (
            _FAKE_SOURCE
            .replace('@VERSION@', version)
            .replace('@FORCE@', 'true' if force_fail else 'false')
            .replace('@POISON@', 'true' if poison else 'false'))
        source.write_text(text, encoding='utf-8')
        result = subprocess.run(
            [str(CSC), '/nologo', '/target:exe', f'/out:{output}',
             str(source)],
            capture_output=True)
        assert result.returncode == 0, result.stderr.decode('mbcs', 'replace')
        cache[key] = output
        return output

    return build


def _candidate(component, version, path):
    """按下载产物构造受检候选。

    Args:
        component: 组件名。
        version: 新版本。
        path: 下载文件路径。

    Returns:
        Candidate: 摘要与大小与文件一致的候选。
    """
    data = Path(path).read_bytes()
    return Candidate(
        component=component,
        version=version,
        tool='PyInstaller',
        architecture='AMD64',
        release_id=1,
        asset_id=1 if component == 'gui' else 2,
        asset_name=f'{component}.exe',
        url=f'https://example.invalid/{component}.exe',
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        prerelease=False)


class Sandbox:
    """一次安装计划对应的临时安装目录与输入。"""

    def __init__(self, plan, targets, downloads):
        self.plan = plan
        self.targets = targets
        self.downloads = downloads

    @property
    def transaction(self):
        """返回本计划的事务目录。"""
        return (
            self.plan.install_root / install.TRANSACTION_DIR_NAME /
            self.plan.plan_id)

    def member(self, component):
        """按组件取回安装成员。"""
        for member in self.plan.members:
            if member.candidate.component == component:
                return member
        raise AssertionError(f'缺少组件: {component}')

    def phase(self):
        """读取 state.ini 中的 phase 字段。"""
        text = (self.transaction / 'state.ini').read_text(
            encoding='utf-8-sig')
        for line in text.splitlines():
            key, sep, value = line.partition('=')
            if sep and key.strip() == 'phase':
                return value.strip()
        return None


def _make_sandbox(fake_exe, tmp_path, monkeypatch, components, *,
                  install_dir='install', versions=None, force_fail=None,
                  poison=None, initiator=(DEAD_PID, '0'), wait_seconds=120,
                  restart_gui=False, config_path=None):
    """在临时目录构造旧目标与下载产物并生成安装计划。

    Args:
        fake_exe: 假 EXE 编译工厂。
        tmp_path: 用例临时目录。
        monkeypatch: pytest 补丁对象。
        components: 需要安装的组件序列。
        install_dir: 安装目录相对名，可含中文。
        versions: 组件新版本映射。
        force_fail: 验证固定失败的组件集合。
        poison: 验证时破坏备份的组件集合。
        initiator: 发起进程 (pid, 创建时间) 替身。
        wait_seconds: 写入计划的 GUI 等待秒数。
        restart_gui: 计划的重启界面标志。
        config_path: 计划记录的配置路径；None 时使用临时目录默认值。

    Returns:
        Sandbox: 已生成计划的沙盒。
    """
    install_root = tmp_path / install_dir
    install_root.mkdir(parents=True, exist_ok=True)
    downloads = tmp_path / 'downloads'
    downloads.mkdir(exist_ok=True)
    versions = versions or {}
    force_fail = force_fail or set()
    poison = poison or set()
    targets = {}
    inputs = []
    for component in components:
        target = install_root / install.STABLE_NAMES[component]
        target.write_bytes(fake_exe('v4.0.0').read_bytes())
        new_version = versions.get(component, 'v4.0.1')
        downloaded = downloads / f'{component}.exe'
        downloaded.write_bytes(fake_exe(
            new_version,
            force_fail=component in force_fail,
            poison=component in poison).read_bytes())
        targets[component] = target
        inputs.append((_candidate(component, new_version, downloaded),
                       target, downloaded))
    identities = {
        component: BuildIdentity(
            version=versions.get(component, 'v4.0.1'),
            tool='PyInstaller',
            architecture='AMD64',
            commit='test',
            product='2RPM',
            component=component)
        for component in components
    }

    def read_identity(path):
        name = Path(path).name
        key = 'gui' if name.endswith('2RPM-GUI.exe') else 'cli'
        return identities.get(key)

    monkeypatch.setattr(
        self_utils, 'read_identity_resource', read_identity, raising=False)
    monkeypatch.setattr(
        install, '_initiator_identity', lambda: initiator)
    monkeypatch.setattr(install, 'GUI_WAIT_SECONDS', wait_seconds)
    plan = install.prepare_install(
        tuple(inputs), restart_gui=restart_gui,
        config_path=config_path or (tmp_path / 'config.yaml'))
    return Sandbox(plan, targets, downloads)


def _install_legacy_helper(sandbox):
    """把静态旧 Helper 放回事务并同步计划摘要，模拟旧事务。

    Args:
        sandbox: 已生成计划的沙盒。

    Returns:
        tuple[Path, bytes]: 事务内旧 Helper 路径与原始字节。
    """
    data = _legacy_helper_bytes()
    helper = sandbox.transaction / 'update_helper.ps1'
    helper.write_bytes(data)
    plan_path = sandbox.transaction / 'plan.json'
    payload = json.loads(plan_path.read_text(encoding='utf-8'))
    payload['helper_sha256'] = hashlib.sha256(data).hexdigest()
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')
    plan_path.write_bytes(raw)
    (sandbox.transaction / 'plan.sha256').write_text(
        hashlib.sha256(raw).hexdigest(), encoding='ascii')
    return helper, data


def _run_helper(sandbox):
    """通过生产启动入口运行 Helper 并等待退出。

    Args:
        sandbox: 已生成计划的沙盒。

    Returns:
        int: Helper 退出码。
    """
    process = install.start_install(sandbox.plan)
    return process.wait(timeout=90)


def _invoke_helper(sandbox, *arguments):
    """用 PowerShell 5.1 直接调用事务内 Helper。

    Args:
        sandbox: 已生成计划的沙盒。
        *arguments: 传给 Helper 的参数。

    Returns:
        subprocess.CompletedProcess: 退出结果。
    """
    transaction = sandbox.transaction
    return subprocess.run(
        [str(POWERSHELL), '-NoProfile', '-NonInteractive',
         '-ExecutionPolicy', 'Bypass', '-File',
         str(transaction / 'update_helper.ps1'), *arguments],
        cwd=str(transaction), capture_output=True, timeout=60)


def _wait_phase(sandbox, phase, timeout=30.0, process=None):
    """轮询等待 Helper 写入指定状态阶段。

    Args:
        sandbox: 已生成计划的沙盒。
        phase: 期望阶段。
        timeout: 最长等待秒数。
        process: 可选 Helper 进程；提前退出时立即报错。
    """
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = sandbox.phase()
        except OSError:
            last = None
        if last == phase:
            return
        if process is not None and process.poll() is not None:
            raise AssertionError(f'Helper 提前退出，最后阶段={last}')
        time.sleep(0.02)
    raise AssertionError(f'等待 Helper 阶段超时: {phase}，最后阶段={last}')


class _ExitedProcess:
    """模拟已退出的 Helper 进程。"""

    pid = 1234

    def poll(self):
        """返回非 None 表示进程已退出。"""
        return 1


@pytest.mark.parametrize('components', [
    ('cli',),
    ('gui',),
    ('gui', 'cli'),
])
def test_helper_commits_selected_members(
        fake_exe, tmp_path, monkeypatch, components):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, components)
    old = {name: _sha256(path) for name, path in sandbox.targets.items()}

    code = _run_helper(sandbox)

    assert code == 0
    assert sandbox.phase() == 'committed'
    for name, target in sandbox.targets.items():
        member = sandbox.member(name)
        assert _sha256(target) == member.candidate.sha256
        assert _sha256(member.backup) == old[name]
        assert not member.staged.exists()
    text = (sandbox.transaction / 'state.ini').read_text(
        encoding='utf-8-sig')
    assert 'schema = 1' in text
    assert f'transaction_id = {sandbox.plan.plan_id}' in text
    assert 'backup_verified = true' in text
    assert 'replace_done = true' in text
    assert not list(sandbox.transaction.glob('*.tmp'))


def test_helper_commits_chinese_install_path(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(
        fake_exe, tmp_path, monkeypatch, ('cli',),
        install_dir='中文 安装 目录')

    code = _run_helper(sandbox)

    assert code == 0
    assert sandbox.phase() == 'committed'
    assert _sha256(sandbox.targets['cli']) == sandbox.member(
        'cli').candidate.sha256


def test_backup_failure_keeps_targets(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    member = sandbox.member('cli')
    old = _sha256(sandbox.targets['cli'])
    member.backup.mkdir(parents=True)

    code = _run_helper(sandbox)

    assert code != 0
    assert _sha256(sandbox.targets['cli']) == old
    assert sandbox.phase() == 'cancelled'


def test_second_member_failure_restores_first(
        fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('gui', 'cli'))
    gui = sandbox.targets['gui']
    old_gui = _sha256(gui)
    old_cli = _sha256(sandbox.targets['cli'])
    os.chmod(gui, stat.S_IREAD)
    try:
        code = _run_helper(sandbox)
    finally:
        os.chmod(gui, stat.S_IWRITE | stat.S_IREAD)

    assert code == 3
    assert sandbox.phase() == 'rolled_back'
    assert _sha256(gui) == old_gui
    assert _sha256(sandbox.targets['cli']) == old_cli


def test_external_process_is_not_killed(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = _sha256(sandbox.targets['cli'])
    process = subprocess.Popen([str(sandbox.targets['cli'])])
    try:
        time.sleep(0.5)
        code = _run_helper(sandbox)
        assert process.poll() is None
    finally:
        process.kill()
        process.wait(timeout=10)

    assert code == 3
    assert sandbox.phase() == 'rolled_back'
    assert _sha256(sandbox.targets['cli']) == old


def test_gui_wait_timeout_cancels(fake_exe, tmp_path, monkeypatch):
    initiator = (
        os.getpid(),
        str(install._process_creation_epoch(os.getpid())))
    sandbox = _make_sandbox(
        fake_exe, tmp_path, monkeypatch, ('gui',),
        initiator=initiator, wait_seconds=1)
    old = _sha256(sandbox.targets['gui'])

    code = _run_helper(sandbox)

    assert code == 2
    assert sandbox.phase() == 'cancelled'
    assert _sha256(sandbox.targets['gui']) == old


def test_verify_failure_rolls_back(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(
        fake_exe, tmp_path, monkeypatch, ('cli',), force_fail={'cli'})
    old = _sha256(sandbox.targets['cli'])

    code = _run_helper(sandbox)

    assert code == 3
    assert sandbox.phase() == 'rolled_back'
    assert _sha256(sandbox.targets['cli']) == old


def test_restore_failure_requires_recovery(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(
        fake_exe, tmp_path, monkeypatch, ('cli',), poison={'cli'})

    code = _run_helper(sandbox)

    assert code == 4
    assert sandbox.phase() == 'recovery_required'
    assert _sha256(sandbox.member('cli').backup) != sandbox.member(
        'cli').old_sha256


def test_recover_without_state_is_refused(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = _sha256(sandbox.targets['cli'])

    result = _invoke_helper(
        sandbox, '-Mode', 'Recover', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode != 0
    assert not (sandbox.transaction / 'state.ini').exists()
    assert _sha256(sandbox.targets['cli']) == old


def test_tampered_plan_is_rejected(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = _sha256(sandbox.targets['cli'])
    plan_path = sandbox.transaction / 'plan.json'
    plan_path.write_bytes(plan_path.read_bytes() + b' ')

    result = _invoke_helper(
        sandbox, '-Mode', 'Install', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode != 0
    assert not (sandbox.transaction / 'state.ini').exists()
    assert _sha256(sandbox.targets['cli']) == old


def test_plan_is_deterministic_and_atomic(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(
        fake_exe, tmp_path, monkeypatch, ('gui', 'cli'),
        initiator=(4321, '1700000000'), restart_gui=True)
    plan = sandbox.plan
    transaction = sandbox.transaction
    payload = json.loads((transaction / 'plan.json').read_text(
        encoding='utf-8'))

    assert re.fullmatch(r'[0-9a-f]{32}', plan.plan_id)
    assert [member.candidate.component for member in plan.members] == [
        'cli', 'gui']
    assert payload['schema'] == 1
    assert payload['plan_id'] == plan.plan_id
    assert payload['install_root'] == str(plan.install_root)
    assert payload['initiator_pid'] == 4321
    assert payload['initiator_created_at'] == '1700000000'
    assert payload['initiator_wait_seconds'] == 120
    assert payload['restart_gui'] is True
    assert payload['config_path'] == str(tmp_path / 'config.yaml')
    assert (transaction / 'plan.sha256').read_text(
        encoding='utf-8').strip() == _sha256(transaction / 'plan.json')
    for item, member in zip(payload['members'], plan.members):
        assert item['component'] == member.candidate.component
        assert item['target'] == str(member.target)
        assert item['staged'] == str(member.staged)
        assert item['backup'] == str(member.backup)
        assert item['old_sha256'] == _sha256(member.target)
        assert item['old_size'] == member.target.stat().st_size
        assert item['new_sha256'] == member.candidate.sha256
        assert item['new_size'] == member.candidate.size
        assert item['version'] == member.candidate.version
        assert _sha256(member.staged) == member.candidate.sha256
        assert member.target.read_bytes() == fake_exe('v4.0.0').read_bytes()
    assert not list(transaction.glob('*.tmp'))


def test_start_install_rejects_tampered_helper(
        fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    (sandbox.transaction / 'update_helper.ps1').write_bytes(b'# tampered\r\n')

    with pytest.raises(install.UpdateInstallError):
        install.start_install(sandbox.plan)


def test_start_install_rejects_tampered_plan(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    plan_path = sandbox.transaction / 'plan.json'
    plan_path.write_bytes(plan_path.read_bytes().replace(
        b'"schema":1', b'"schema":2'))

    with pytest.raises(install.UpdateInstallError):
        install.start_install(sandbox.plan)


def test_start_install_runs_legacy_helper_without_overwrite(
        fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    helper, legacy = _install_legacy_helper(sandbox)
    old = _sha256(sandbox.targets['cli'])

    code = _run_helper(sandbox)

    assert code == 0
    assert sandbox.phase() == 'committed'
    assert helper.read_bytes() == legacy
    assert _sha256(sandbox.targets['cli']) == sandbox.member(
        'cli').candidate.sha256
    assert _sha256(sandbox.member('cli').backup) == old


def test_request_recovery_runs_legacy_helper_without_overwrite(
        fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    helper, legacy = _install_legacy_helper(sandbox)
    old, _new = _seed_recovery_boundary(sandbox, 'partial')
    root = sandbox.plan.install_root

    assert install.inspect_installation(root)['status'] == 'recoverable'
    process = install.request_recovery(root, sandbox.plan.plan_id)
    assert process.wait(timeout=60) == 0

    assert sandbox.phase() == 'rolled_back'
    assert helper.read_bytes() == legacy
    assert sandbox.targets['cli'].read_bytes() == old['cli']
    assert sandbox.member('cli').backup.read_bytes() == old['cli']


def _raw_inputs(fake_exe, tmp_path, component, *, target_name=None,
                target_dir=None, missing_download=False):
    """构造一组未经过校验的安装输入。

    Args:
        fake_exe: 假 EXE 编译工厂。
        tmp_path: 用例临时目录。
        component: 组件名。
        target_name: 覆盖目标稳定名。
        target_dir: 覆盖目标目录。
        missing_download: 下载文件不创建。

    Returns:
        tuple: (candidate, target, downloaded)。
    """
    install_root = target_dir or (tmp_path / 'install')
    if not install_root.exists():
        install_root.mkdir(parents=True, exist_ok=True)
    target = install_root / (target_name or install.STABLE_NAMES[
        component])
    target.write_bytes(fake_exe('v4.0.0').read_bytes())
    downloads = tmp_path / 'downloads'
    downloads.mkdir(exist_ok=True)
    downloaded = downloads / f'{component}.exe'
    if missing_download:
        return (
            Candidate(
                component=component, version='v4.0.1', tool='PyInstaller',
                architecture='AMD64', release_id=1, asset_id=1,
                asset_name=f'{component}.exe', url='https://example.invalid',
                size=10, sha256='a' * 64, prerelease=False),
            target,
            downloaded)
    downloaded.write_bytes(fake_exe('v4.0.1').read_bytes())
    return _candidate(component, 'v4.0.1', downloaded), target, downloaded


def test_prepare_install_rejects_invalid_inputs(
        fake_exe, tmp_path, monkeypatch):
    monkeypatch.setattr(install, '_initiator_identity',
                        lambda: (DEAD_PID, '0'))
    good = _raw_inputs(fake_exe, tmp_path, 'cli')
    other = _raw_inputs(
        fake_exe, tmp_path, 'gui', target_dir=tmp_path / 'other')
    wrong_name = _raw_inputs(
        fake_exe, tmp_path, 'gui', target_name='2RPM.exe')
    missing = _raw_inputs(
        fake_exe, tmp_path, 'cli', missing_download=True)

    cases = (
        (),
        (good, good),
        (good, other),
        (wrong_name,),
        (missing,),
    )
    for inputs in cases:
        with pytest.raises(install.UpdateInstallError):
            install.prepare_install(
                inputs, restart_gui=False, config_path=None)


def test_prepare_install_rejects_reparse_ancestor(
        fake_exe, tmp_path, monkeypatch):
    from tests.test_screenshot_winfs import make_junction
    actual = tmp_path / 'actual'
    actual.mkdir()
    link = tmp_path / 'junction'
    try:
        make_junction(link, actual)
    except Exception as exc:
        pytest.skip(f'无法创建 junction：{exc}')
    monkeypatch.setattr(install, '_initiator_identity',
                        lambda: (DEAD_PID, '0'))
    try:
        inputs = _raw_inputs(
            fake_exe, tmp_path, 'cli', target_dir=link)
    except OSError as exc:
        pytest.skip(f'junction 目标不可写：{exc}')
    try:
        with pytest.raises(install.UpdateInstallError):
            install.prepare_install(
                (inputs,), restart_gui=False, config_path=None)
    finally:
        try:
            os.rmdir(link)
        except OSError:
            pass


def test_wait_for_ready_reads_only_state(tmp_path):
    plan_id = 'a' * 32
    state = tmp_path / install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')
    assert install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2, interval=0.05) is False

    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = ready\n',
        encoding='utf-8')
    assert install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2) is True

    state.write_bytes(b'\xff\xfe\x00broken')
    assert install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2) is False


def test_production_install_is_disabled():
    assert install.PRODUCTION_INSTALL_ENABLED is False


def test_generated_helper_is_deterministic_bom_crlf():
    first = ps1_fragments.render_install_helper()
    second = ps1_fragments.render_install_helper()

    assert first == second
    assert first.startswith(b'\xef\xbb\xbf')
    assert b'\r\n' in first
    assert b'\n' not in first.replace(b'\r\n', b'')
    assert 'function ' in first[3:].decode('utf-8')
    assert first != _legacy_helper_bytes()


def test_install_helper_state_replace_uses_bounded_retry():
    text = ps1_fragments.generate_install_helper_ps1()

    assert 'function Move-WithRetry' in text
    assert 'Move-WithRetry $temporary $script:StatePath 2' in text


def test_prepare_install_ignores_legacy_helper_path(
        fake_exe, tmp_path, monkeypatch):
    def explode():
        raise AssertionError('新事务不得读取静态 Helper')

    monkeypatch.setattr(legacy_install, 'helper_source_path', explode)

    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))

    helper = sandbox.transaction / 'update_helper.ps1'
    assert helper.read_bytes() == ps1_fragments.render_install_helper()
    assert not hasattr(install, 'helper_source_path')


def test_prepare_install_writes_generated_helper(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))

    helper = sandbox.transaction / 'update_helper.ps1'

    assert helper.read_bytes() == ps1_fragments.render_install_helper()
    text = (sandbox.transaction / 'plan.json').read_text(encoding='utf-8')
    assert _sha256(helper) == json.loads(text)['helper_sha256']


def test_windows_argument_encoding_roundtrip(fake_exe, tmp_path):
    values = [
        '中文 参数', 'plain', 'quo"te', 'tail\\',
        'C:\\dir with space\\', '',
    ]
    exe = fake_exe('v4.0.0')
    values_path = tmp_path / 'values.json'
    values_path.write_text(
        json.dumps(values, ensure_ascii=False), encoding='utf-8')
    out_path = tmp_path / 'echo.txt'
    script_path = tmp_path / 'encode_args.ps1'
    script_path.write_text(
        "param(\n"
        "    [string]$ExePath,\n"
        "    [string]$OutPath,\n"
        "    [string]$ValuesPath\n"
        ")\n"
        + ps1_fragments.generate_helper_argument_functions_ps1() + "\n"
        "$raw = Get-Content -LiteralPath $ValuesPath -Raw -Encoding UTF8\n"
        "$values = ConvertFrom-Json -InputObject $raw\n"
        "$encoded = @($values | ForEach-Object { "
        "ConvertTo-WindowsCommandLineArg ([string]$_) })\n"
        "$psi = New-Object System.Diagnostics.ProcessStartInfo\n"
        "$psi.FileName = $ExePath\n"
        "$psi.UseShellExecute = $false\n"
        "$psi.CreateNoWindow = $true\n"
        "$psi.Arguments = ($encoded -join ' ')\n"
        "$psi.EnvironmentVariables['FAKE_ECHO_OUT'] = $OutPath\n"
        "$process = [System.Diagnostics.Process]::Start($psi)\n"
        "if ($null -eq $process) { exit 3 }\n"
        "$process.WaitForExit()\n"
        "exit $process.ExitCode\n",
        encoding='utf-8')

    result = subprocess.run(
        [str(POWERSHELL), '-NoProfile', '-NonInteractive',
         '-ExecutionPolicy', 'Bypass', '-File', str(script_path),
         '-ExePath', str(exe), '-OutPath', str(out_path),
         '-ValuesPath', str(values_path)],
        capture_output=True, timeout=60)

    assert result.returncode == 0, result.stderr.decode('utf-8', 'replace')
    assert out_path.read_text(encoding='utf-8').split('\n') == values


def test_replace_digest_mismatch_restores_intent(
        fake_exe, tmp_path, monkeypatch):
    initiator = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(120)'])
    try:
        epoch = install._process_creation_epoch(initiator.pid)
        sandbox = _make_sandbox(
            fake_exe, tmp_path, monkeypatch, ('gui', 'cli'),
            initiator=(initiator.pid, str(epoch)), wait_seconds=30)
        old = {name: _sha256(path) for name, path in sandbox.targets.items()}
        process = install.start_install(sandbox.plan)
        _wait_phase(sandbox, 'ready', timeout=60, process=process)
        sandbox.member('cli').staged.write_bytes(b'corrupted-after-ready')
        initiator.terminate()
        initiator.wait(timeout=10)
        code = process.wait(timeout=60)
    finally:
        if initiator.poll() is None:
            initiator.kill()
            initiator.wait(timeout=10)

    assert code == 3
    assert sandbox.phase() == 'rolled_back'
    assert _sha256(sandbox.targets['cli']) == old['cli']
    assert _sha256(sandbox.targets['gui']) == old['gui']


def test_start_install_uses_fixed_arguments(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    captured = {}

    class _DummyProcess:
        pass

    def fake_popen(arguments, **kwargs):
        captured['arguments'] = arguments
        captured['kwargs'] = kwargs
        return _DummyProcess()

    monkeypatch.setattr(install.subprocess, 'Popen', fake_popen)

    process = install.start_install(sandbox.plan)

    assert isinstance(process, _DummyProcess)
    arguments = captured['arguments']
    assert arguments[1:5] == [
        '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass']
    assert arguments[5] == '-File'
    assert arguments[-4:] == [
        '-Mode', 'Install', '-TransactionId', sandbox.plan.plan_id]
    assert captured['kwargs']['cwd'] == str(sandbox.transaction)
    assert captured['kwargs']['stdin'] == subprocess.DEVNULL
    assert captured['kwargs']['stdout'] == subprocess.DEVNULL
    assert captured['kwargs']['stderr'] == subprocess.DEVNULL
    flags = captured['kwargs']['creationflags']
    assert flags & subprocess.CREATE_NO_WINDOW
    assert flags & subprocess.CREATE_NEW_PROCESS_GROUP


def test_wait_for_ready_stops_when_process_exited(tmp_path):
    plan_id = 'b' * 32
    state = tmp_path / install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')
    started = time.monotonic()

    assert install.wait_for_ready(
        tmp_path, plan_id, timeout=5.0,
        process=_ExitedProcess()) is False
    assert time.monotonic() - started < 2.0

    state.write_text(
        '[State]\ntransaction_id = ' + 'c' * 32 + '\nphase = ready\n',
        encoding='utf-8')
    assert install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2) is False


def test_wait_for_terminal_reads_terminal_and_exit(tmp_path):
    plan_id = 'd' * 32
    state = tmp_path / install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = committed\n',
        encoding='utf-8')
    assert install.wait_for_terminal(
        tmp_path, plan_id, timeout=0.2) == 'committed'

    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')
    started = time.monotonic()
    assert install.wait_for_terminal(
        tmp_path, plan_id, timeout=5.0,
        process=_ExitedProcess()) is None
    assert time.monotonic() - started < 2.0

    state.write_text(
        '[State]\ntransaction_id = ' + 'e' * 32 + '\nphase = committed\n',
        encoding='utf-8')
    assert install.wait_for_terminal(
        tmp_path, plan_id, timeout=0.2) is None


class _StateWritingProcess:
    """退出时写入新状态，模拟进程结束前后的状态落盘顺序。"""

    pid = 1234

    def __init__(self, callback):
        self._callback = callback
        self._done = False

    def poll(self):
        """首次轮询时执行回调并返回已退出。"""
        if not self._done:
            self._done = True
            self._callback()
        return 0


def test_wait_after_process_exit_rereads_state(tmp_path):
    plan_id = 'f' * 32
    state = tmp_path / install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')

    def mark_ready():
        state.write_text(
            f'[State]\ntransaction_id = {plan_id}\nphase = ready\n',
            encoding='utf-8')

    assert install.wait_for_ready(
        tmp_path, plan_id, timeout=0.5, interval=0.01,
        process=_StateWritingProcess(mark_ready)) is True

    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')

    def mark_committed():
        state.write_text(
            f'[State]\ntransaction_id = {plan_id}\nphase = committed\n'
            'helper_pid = 1234\n',
            encoding='utf-8')

    assert install.wait_for_terminal(
        tmp_path, plan_id, timeout=0.5, interval=0.01,
        process=_StateWritingProcess(mark_committed)) == 'committed'


@pytest.mark.parametrize('tamper', ('escape', 'duplicate'))
def test_tampered_plan_paths_are_rejected(
        fake_exe, tmp_path, monkeypatch, tamper):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    target = sandbox.targets['cli']
    old = _sha256(target)
    escape = tmp_path / 'escape.exe'
    escape.write_bytes(b'escape')
    plan_path = sandbox.transaction / 'plan.json'
    payload = json.loads(plan_path.read_text(encoding='utf-8'))
    if tamper == 'escape':
        payload['members'][0]['target'] = str(escape)
    else:
        payload['members'].append(dict(payload['members'][0]))
    data = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')
    plan_path.write_bytes(data)
    (sandbox.transaction / 'plan.sha256').write_text(
        hashlib.sha256(data).hexdigest(), encoding='ascii')

    result = _invoke_helper(
        sandbox, '-Mode', 'Install', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode != 0
    assert not (sandbox.transaction / 'state.ini').exists()
    assert _sha256(target) == old
    assert escape.read_bytes() == b'escape'


@pytest.mark.parametrize('name', ('restart.marker', '带 空格 marker.yaml'))
def test_restart_gui_after_commit(fake_exe, tmp_path, monkeypatch, name):
    marker = tmp_path / name
    sandbox = _make_sandbox(
        fake_exe, tmp_path, monkeypatch, ('gui', 'cli'),
        restart_gui=True, config_path=marker)

    code = _run_helper(sandbox)

    assert code == 0
    assert sandbox.phase() == 'committed'
    deadline = time.monotonic() + 10.0
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.read_text(encoding='utf-8') == 'lock-free'


_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


def _write_recovery_state(sandbox, phase, flags, *, schema='1',
                          transaction_id=None, plan_digest=None,
                          helper_pid=DEAD_PID, helper_created_at='0'):
    """按恢复场景手工写入 state.ini。

    Args:
        sandbox: 已生成计划的沙盒。
        phase: 期望阶段。
        flags: 组件到成员标志的映射。
        schema: schema 字段值。
        transaction_id: 覆盖事务标识；None 时使用计划标识。
        plan_digest: 覆盖计划摘要；None 时使用 plan.json 实际摘要。
        helper_pid: 记录的历史 Helper PID。
        helper_created_at: 记录的历史 Helper 创建时间。
    """
    tid = transaction_id or sandbox.plan.plan_id
    digest = plan_digest or _sha256(sandbox.transaction / 'plan.json')
    lines = [
        '[State]',
        f'schema = {schema}',
        f'transaction_id = {tid}',
        f'plan_digest = {digest}',
        f'helper_pid = {helper_pid}',
        f'helper_created_at = {helper_created_at}',
        'initiator_pid = 999999',
        'initiator_created_at = 0',
        f'phase = {phase}',
        '',
        '[Members]',
    ]
    for member in sandbox.plan.members:
        component = member.candidate.component
        values = flags.get(component, {})
        for name in ('backup_verified', 'replace_intent', 'replace_done',
                     'restore_done'):
            lines.append(
                f'{component}.{name} = '
                + ('true' if values.get(name) else 'false'))
    (sandbox.transaction / 'state.ini').write_text(
        '\n'.join(lines) + '\n', encoding='utf-8')


def _seed_recovery_boundary(sandbox, boundary):
    """按持久状态边界布置目标、备份与 state.ini。

    Args:
        sandbox: 已生成计划的沙盒。
        boundary: prepared、partial、committed 或 rolling_back。

    Returns:
        tuple[dict, dict]: 组件到旧字节与新字节的映射。
    """
    old = {}
    new = {}
    for name, target in sandbox.targets.items():
        old[name] = target.read_bytes()
        new[name] = sandbox.member(name).staged.read_bytes()
        sandbox.member(name).backup.write_bytes(old[name])
    flags = {
        name: {'backup_verified': True} for name in sandbox.targets}
    phase = 'prepared'
    if boundary == 'partial':
        sandbox.targets['cli'].write_bytes(new['cli'])
        flags['cli']['replace_intent'] = True
        flags['cli']['replace_done'] = True
        phase = 'replacing'
    elif boundary == 'rolling_back':
        sandbox.targets['gui'].write_bytes(new['gui'])
        flags['gui']['replace_intent'] = True
        flags['gui']['replace_done'] = True
        flags['cli']['restore_done'] = True
        phase = 'rolling_back'
    elif boundary == 'committed':
        for name, target in sandbox.targets.items():
            target.write_bytes(new[name])
            flags[name]['replace_intent'] = True
            flags[name]['replace_done'] = True
        phase = 'committed'
    _write_recovery_state(sandbox, phase, flags)
    return old, new


def _hold_install_lock(install_root):
    """以共享模式 0 打开安装锁，模拟仍存活的写者。

    Args:
        install_root: 安装根目录。

    Returns:
        int: 需要随后关闭的文件句柄。
    """
    lock_path = Path(install_root) / install.TRANSACTION_DIR_NAME / (
        'install.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch(exist_ok=True)
    handle = _kernel32.CreateFileW(
        str(lock_path), _GENERIC_READ | _GENERIC_WRITE, 0, None,
        _OPEN_EXISTING, 0, None)
    assert handle != _INVALID_HANDLE_VALUE, ctypes.get_last_error()
    return handle


def _release_install_lock(handle):
    """关闭测试持有的安装锁句柄。

    Args:
        handle: ``_hold_install_lock`` 返回的句柄。
    """
    _kernel32.CloseHandle(handle)


def _install_lock_is_free(install_root):
    """尝试独占打开安装锁，判断恢复后锁是否已释放。

    Args:
        install_root: 安装根目录。

    Returns:
        bool: 可独占打开时为 True；锁被占用或不存在时为 False。
    """
    lock_path = Path(install_root) / install.TRANSACTION_DIR_NAME / (
        'install.lock')
    if not lock_path.is_file():
        return True
    handle = _kernel32.CreateFileW(
        str(lock_path), _GENERIC_READ | _GENERIC_WRITE, 0, None,
        _OPEN_EXISTING, 0, None)
    if handle == _INVALID_HANDLE_VALUE:
        return False
    _kernel32.CloseHandle(handle)
    return True


@pytest.mark.parametrize('duplicate', ['phase = replacing', 'PHASE = replacing',
                                       'schema = 1'])
def test_duplicate_state_blocks_python_and_helper(
        fake_exe, tmp_path, monkeypatch, duplicate):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    _seed_recovery_boundary(sandbox, 'committed')
    state = sandbox.transaction / 'state.ini'
    state.write_text(state.read_text(encoding='utf-8') + duplicate + '\n',
                     encoding='utf-8')
    before = sandbox.targets['cli'].read_bytes()
    report = install.inspect_installation(sandbox.plan.install_root)
    result = _invoke_helper(
        sandbox, '-Mode', 'Recover', '-TransactionId', sandbox.plan.plan_id)
    assert (report['status'], result.returncode) == ('blocked', 16)
    assert sandbox.targets['cli'].read_bytes() == before


@pytest.mark.parametrize(('exit_code', 'new_pid', 'expected'), [
    (0, 1234, 'rolled_back'), (16, 1234, None), (0, 9999, None),
])
def test_terminal_wait_ignores_previous_recovery_result(
        tmp_path, monkeypatch, exit_code, new_pid, expected):
    plan_id = 'a' * 32
    state = tmp_path / install.TRANSACTION_DIR_NAME / plan_id / 'state.ini'
    state.parent.mkdir(parents=True)
    state.write_text(
        f'transaction_id={plan_id}\nhelper_pid=9999\nphase=recovery_required\n',
        encoding='utf-8')

    class Process:
        pid = 1234

        def poll(self):
            return exit_code if finished else None

    finished = False

    def finish(_interval):
        nonlocal finished
        state.write_text(
            f'transaction_id={plan_id}\nhelper_pid={new_pid}\nphase=rolled_back\n',
            encoding='utf-8')
        finished = True

    monkeypatch.setattr(install.time, 'sleep', finish)
    result = install.wait_for_terminal(
        tmp_path, plan_id, process=Process(), timeout=1)
    assert finished
    assert result == expected


def test_inspect_installation_clear_without_transactions(tmp_path):
    report = install.inspect_installation(tmp_path)

    assert report['status'] == 'clear'
    assert report['transaction_id'] is None
    assert isinstance(report['message'], str) and report['message']


def test_inspect_installation_blocks_illegal_entries(tmp_path):
    transaction_root = tmp_path / install.TRANSACTION_DIR_NAME
    transaction_root.mkdir()
    (transaction_root / 'misc.txt').write_text('x', encoding='utf-8')
    (transaction_root / 'not-a-transaction').mkdir()

    report = install.inspect_installation(tmp_path)

    assert report['status'] == 'blocked'


def test_inspect_installation_blocks_corrupt_plan(
        fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    plan_path = sandbox.transaction / 'plan.json'
    plan_path.write_bytes(plan_path.read_bytes() + b' ')

    report = install.inspect_installation(sandbox.plan.install_root)

    assert report['status'] == 'blocked'
    assert report['transaction_id'] == sandbox.plan.plan_id


def test_inspect_installation_clear_keeps_empty_transaction_root(tmp_path):
    """空事务根视为 clear，且只读探测不留下锁文件。"""
    transaction_root = tmp_path / install.TRANSACTION_DIR_NAME
    transaction_root.mkdir()

    report = install.inspect_installation(tmp_path)

    assert report['status'] == 'clear'
    assert list(transaction_root.iterdir()) == []


def test_inspect_installation_blocks_transaction_root_file(tmp_path):
    """事务根不是目录时不得当作 clear。"""
    (tmp_path / install.TRANSACTION_DIR_NAME).write_text(
        'x', encoding='utf-8')

    assert install.inspect_installation(tmp_path)['status'] == 'blocked'


def test_inspect_installation_blocks_transaction_without_state(
        fake_exe, tmp_path, monkeypatch):
    """缺少 state.ini 的事务无法解析，归为 blocked。"""
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))

    report = install.inspect_installation(sandbox.plan.install_root)

    assert report['status'] == 'blocked'
    assert report['transaction_id'] == sandbox.plan.plan_id


def test_inspect_installation_blocks_reparse_target(
        fake_exe, tmp_path, monkeypatch):
    """目标为重解析点时即使摘要匹配也不可恢复。"""
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = sandbox.targets['cli'].read_bytes()
    sandbox.member('cli').backup.write_bytes(old)
    _write_recovery_state(sandbox, 'prepared', {
        'cli': {'backup_verified': True},
    })
    target = sandbox.targets['cli']
    target.unlink()
    try:
        os.symlink(str(sandbox.member('cli').backup), str(target))
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'无法创建符号链接：{exc}')

    report = install.inspect_installation(sandbox.plan.install_root)

    assert report['status'] == 'blocked'


def test_inspect_installation_allows_clean_junction_ancestor(tmp_path):
    """junction 祖先下没有事务根时 clear；事务根本身为 junction 时 blocked。"""
    from tests.test_screenshot_winfs import make_junction
    actual = tmp_path / 'actual'
    actual.mkdir()
    link = tmp_path / 'link'
    install_root = link / 'install'
    try:
        make_junction(link, actual)
        install_root.mkdir()
        os.stat(link)
    except OSError as exc:
        pytest.skip(f'junction 不可用：{exc}')
    try:
        assert install.inspect_installation(
            install_root)['status'] == 'clear'

        real_root = tmp_path / 'real-install'
        real_root.mkdir()
        target_dir = tmp_path / 'transaction-target'
        target_dir.mkdir()
        transaction_root = real_root / install.TRANSACTION_DIR_NAME
        make_junction(transaction_root, target_dir)
        try:
            assert install.inspect_installation(
                real_root)['status'] == 'blocked'
        finally:
            os.rmdir(transaction_root)
    finally:
        for path in (link / 'install', link):
            try:
                os.rmdir(path)
            except OSError:
                pass


def test_inspect_installation_active_when_lock_held_for_terminal_transaction(
        fake_exe, tmp_path, monkeypatch):
    """锁仍被占用时，即使只剩终态事务也报告 active。"""
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    _seed_recovery_boundary(sandbox, 'committed')
    root = sandbox.plan.install_root
    handle = _hold_install_lock(root)
    try:
        report = install.inspect_installation(root)
        assert report['status'] == 'active'
        assert report['transaction_id'] == sandbox.plan.plan_id
    finally:
        _release_install_lock(handle)

    assert install.inspect_installation(root)['status'] == 'clear'


@pytest.mark.parametrize(
    'boundary', ('prepared', 'partial', 'committed', 'rolling_back'))
def test_recovery_persistent_state_boundaries(
        fake_exe, tmp_path, monkeypatch, boundary):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('gui', 'cli'))
    old, new = _seed_recovery_boundary(sandbox, boundary)
    root = sandbox.plan.install_root

    report = install.inspect_installation(root)

    if boundary == 'committed':
        assert report['status'] == 'clear'
        result = _invoke_helper(
            sandbox, '-Mode', 'Recover', '-TransactionId',
            sandbox.plan.plan_id)
        assert result.returncode == 0
        for name, target in sandbox.targets.items():
            assert target.read_bytes() == new[name]
    else:
        assert report['status'] == 'recoverable'
        assert report['transaction_id'] == sandbox.plan.plan_id
        assert '--recover-transaction' in report['message']
        process = install.request_recovery(root, sandbox.plan.plan_id)
        assert process.wait(timeout=60) == 0
        assert sandbox.phase() == 'rolled_back'
        for name, target in sandbox.targets.items():
            assert target.read_bytes() == old[name]

    for name in sandbox.targets:
        backup = sandbox.member(name).backup
        assert backup.read_bytes() == old[name]
    assert _install_lock_is_free(root)
    assert not list(sandbox.transaction.glob('*.tmp'))


def test_recovery_blocked_by_corrupted_backup(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = sandbox.targets['cli'].read_bytes()
    new = sandbox.member('cli').staged.read_bytes()
    sandbox.targets['cli'].write_bytes(new)
    sandbox.member('cli').backup.write_bytes(b'corrupt-backup')
    _write_recovery_state(sandbox, 'replacing', {
        'cli': {'backup_verified': True, 'replace_intent': True,
                'replace_done': True},
    })
    root = sandbox.plan.install_root

    report = install.inspect_installation(root)
    assert report['status'] == 'blocked'
    with pytest.raises(install.UpdateInstallError):
        install.request_recovery(root, sandbox.plan.plan_id)

    result = _invoke_helper(
        sandbox, '-Mode', 'Recover', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode == 16
    assert sandbox.targets['cli'].read_bytes() == new
    assert sandbox.member('cli').backup.read_bytes() == b'corrupt-backup'
    assert sandbox.phase() == 'recovery_required'
    assert old != new


def test_recovery_blocked_by_corrupted_state(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = sandbox.targets['cli'].read_bytes()
    state_path = sandbox.transaction / 'state.ini'
    state_path.write_bytes(b'\xff\xfe\x00broken')

    report = install.inspect_installation(sandbox.plan.install_root)
    assert report['status'] == 'blocked'
    assert report['status'] != 'clear'

    result = _invoke_helper(
        sandbox, '-Mode', 'Recover', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode == 16
    assert sandbox.targets['cli'].read_bytes() == old
    assert state_path.read_bytes() == b'\xff\xfe\x00broken'


def test_recovery_refused_while_writer_holds_lock(
        fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = sandbox.targets['cli'].read_bytes()
    _write_recovery_state(sandbox, 'prepared', {
        'cli': {'backup_verified': True},
    })
    root = sandbox.plan.install_root
    handle = _hold_install_lock(root)
    try:
        report = install.inspect_installation(root)
        assert report['status'] == 'active'

        with pytest.raises(install.UpdateInstallError):
            install.request_recovery(root, sandbox.plan.plan_id)

        result = _invoke_helper(
            sandbox, '-Mode', 'Recover', '-TransactionId',
            sandbox.plan.plan_id)
        assert result.returncode == 11
        assert sandbox.targets['cli'].read_bytes() == old
    finally:
        _release_install_lock(handle)


@pytest.mark.parametrize('kind', ('link', 'dangling'))
def test_recovery_refuses_replaced_target_link(
        fake_exe, tmp_path, monkeypatch, kind):
    """目标被替换为符号链接或悬空符号链接时 Recover 拒写并保留备份。"""
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = sandbox.targets['cli'].read_bytes()
    sandbox.member('cli').backup.write_bytes(old)
    _write_recovery_state(sandbox, 'replacing', {
        'cli': {'backup_verified': True, 'replace_intent': True,
                'replace_done': True},
    })
    target = sandbox.targets['cli']
    redirect = tmp_path / 'redirect.bin'
    redirect.write_bytes(b'do-not-write')
    missing = tmp_path / 'missing.bin'
    target.unlink()
    destination = redirect if kind == 'link' else missing
    if kind == 'dangling':
        missing.write_bytes(b'temporary')
    try:
        os.symlink(str(destination), str(target))
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'无法创建符号链接：{exc}')
    if kind == 'dangling':
        missing.unlink()

    result = _invoke_helper(
        sandbox, '-Mode', 'Recover', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode == 16
    assert target.is_symlink()
    assert redirect.read_bytes() == b'do-not-write'
    assert not missing.exists()
    assert sandbox.member('cli').backup.read_bytes() == old


def test_unknown_mode_exits_with_usage_error(fake_exe, tmp_path, monkeypatch):
    """未知 -Mode 退出 10，且不改目标、不写状态。"""
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    old = _sha256(sandbox.targets['cli'])

    result = _invoke_helper(
        sandbox, '-Mode', 'Bogus', '-TransactionId', sandbox.plan.plan_id)

    assert result.returncode == 10
    assert _sha256(sandbox.targets['cli']) == old
    assert not (sandbox.transaction / 'state.ini').exists()
