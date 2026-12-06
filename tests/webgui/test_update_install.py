#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""安装计划、原子持久化与 PowerShell 5.1 Helper 的真实沙盒测试。"""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from modules.webgui import update_install
from modules.webgui.update_catalog import Candidate


ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'modules' / 'webgui' / 'update_helper.ps1'
SYSTEM_ROOT = Path(os.environ.get('SystemRoot', r'C:\Windows'))
POWERSHELL = (
    SYSTEM_ROOT / 'System32' / 'WindowsPowerShell' / 'v1.0' /
    'powershell.exe')
CSC = (
    SYSTEM_ROOT / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' /
    'csc.exe')
DEAD_PID = 999999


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
            self.plan.install_root / update_install.TRANSACTION_DIR_NAME /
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
        target = install_root / update_install.STABLE_NAMES[component]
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
    monkeypatch.setattr(
        update_install, '_initiator_identity', lambda: initiator)
    monkeypatch.setattr(update_install, 'GUI_WAIT_SECONDS', wait_seconds)
    plan = update_install.prepare_install(
        tuple(inputs), restart_gui=restart_gui,
        config_path=config_path or (tmp_path / 'config.yaml'))
    return Sandbox(plan, targets, downloads)


def _run_helper(sandbox):
    """通过生产启动入口运行 Helper 并等待退出。

    Args:
        sandbox: 已生成计划的沙盒。

    Returns:
        int: Helper 退出码。
    """
    process = update_install.start_install(sandbox.plan)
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
        str(update_install._process_creation_epoch(os.getpid())))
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


def test_unknown_mode_writes_nothing(fake_exe, tmp_path, monkeypatch):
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

    with pytest.raises(update_install.UpdateInstallError):
        update_install.start_install(sandbox.plan)


def test_start_install_rejects_tampered_plan(fake_exe, tmp_path, monkeypatch):
    sandbox = _make_sandbox(fake_exe, tmp_path, monkeypatch, ('cli',))
    plan_path = sandbox.transaction / 'plan.json'
    plan_path.write_bytes(plan_path.read_bytes().replace(
        b'"schema":1', b'"schema":2'))

    with pytest.raises(update_install.UpdateInstallError):
        update_install.start_install(sandbox.plan)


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
    target = install_root / (target_name or update_install.STABLE_NAMES[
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
    monkeypatch.setattr(update_install, '_initiator_identity',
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
        with pytest.raises(update_install.UpdateInstallError):
            update_install.prepare_install(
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
    monkeypatch.setattr(update_install, '_initiator_identity',
                        lambda: (DEAD_PID, '0'))
    try:
        inputs = _raw_inputs(
            fake_exe, tmp_path, 'cli', target_dir=link)
    except OSError as exc:
        pytest.skip(f'junction 目标不可写：{exc}')
    try:
        with pytest.raises(update_install.UpdateInstallError):
            update_install.prepare_install(
                (inputs,), restart_gui=False, config_path=None)
    finally:
        try:
            os.rmdir(link)
        except OSError:
            pass


def test_wait_for_ready_reads_only_state(tmp_path):
    plan_id = 'a' * 32
    state = tmp_path / update_install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')
    assert update_install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2, interval=0.05) is False

    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = ready\n',
        encoding='utf-8')
    assert update_install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2) is True

    state.write_bytes(b'\xff\xfe\x00broken')
    assert update_install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2) is False


def test_production_install_is_disabled():
    assert update_install.PRODUCTION_INSTALL_ENABLED is False


def test_helper_script_is_utf8_bom_crlf():
    data = HELPER.read_bytes()

    assert data.startswith(b'\xef\xbb\xbf')
    assert b'\r\n' in data
    assert b'\n' not in data.replace(b'\r\n', b'')
    assert 'function ' in data[3:].decode('utf-8')


def test_replace_digest_mismatch_restores_intent(
        fake_exe, tmp_path, monkeypatch):
    initiator = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(120)'])
    try:
        epoch = update_install._process_creation_epoch(initiator.pid)
        sandbox = _make_sandbox(
            fake_exe, tmp_path, monkeypatch, ('gui', 'cli'),
            initiator=(initiator.pid, str(epoch)), wait_seconds=30)
        old = {name: _sha256(path) for name, path in sandbox.targets.items()}
        process = update_install.start_install(sandbox.plan)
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

    monkeypatch.setattr(update_install.subprocess, 'Popen', fake_popen)

    process = update_install.start_install(sandbox.plan)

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
    state = tmp_path / update_install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')
    started = time.monotonic()

    assert update_install.wait_for_ready(
        tmp_path, plan_id, timeout=5.0,
        process=_ExitedProcess()) is False
    assert time.monotonic() - started < 2.0

    state.write_text(
        '[State]\ntransaction_id = ' + 'c' * 32 + '\nphase = ready\n',
        encoding='utf-8')
    assert update_install.wait_for_ready(
        tmp_path, plan_id, timeout=0.2) is False


def test_wait_for_terminal_reads_terminal_and_exit(tmp_path):
    plan_id = 'd' * 32
    state = tmp_path / update_install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = committed\n',
        encoding='utf-8')
    assert update_install.wait_for_terminal(
        tmp_path, plan_id, timeout=0.2) == 'committed'

    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')
    started = time.monotonic()
    assert update_install.wait_for_terminal(
        tmp_path, plan_id, timeout=5.0,
        process=_ExitedProcess()) is None
    assert time.monotonic() - started < 2.0

    state.write_text(
        '[State]\ntransaction_id = ' + 'e' * 32 + '\nphase = committed\n',
        encoding='utf-8')
    assert update_install.wait_for_terminal(
        tmp_path, plan_id, timeout=0.2) is None


class _StateWritingProcess:
    """退出时写入新状态，模拟进程结束前后的状态落盘顺序。"""

    def __init__(self, callback):
        self._callback = callback
        self._done = False

    def poll(self):
        """首次轮询时执行回调并返回已退出。"""
        if not self._done:
            self._done = True
            self._callback()
        return 1


def test_wait_after_process_exit_rereads_state(tmp_path):
    plan_id = 'f' * 32
    state = tmp_path / update_install.TRANSACTION_DIR_NAME / plan_id / (
        'state.ini')
    state.parent.mkdir(parents=True)
    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')

    def mark_ready():
        state.write_text(
            f'[State]\ntransaction_id = {plan_id}\nphase = ready\n',
            encoding='utf-8')

    assert update_install.wait_for_ready(
        tmp_path, plan_id, timeout=0.5, interval=0.01,
        process=_StateWritingProcess(mark_ready)) is True

    state.write_text(
        f'[State]\ntransaction_id = {plan_id}\nphase = prepared\n',
        encoding='utf-8')

    def mark_committed():
        state.write_text(
            f'[State]\ntransaction_id = {plan_id}\nphase = committed\n',
            encoding='utf-8')

    assert update_install.wait_for_terminal(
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
