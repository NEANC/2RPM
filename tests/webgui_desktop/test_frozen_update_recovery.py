#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""当前冻结 GUI 的部分替换恢复演练。"""

import shutil
import subprocess

import test_frozen_update_install as updates
from desktop_support import post_close
from desktop_support import restricted_env
from desktop_support import terminate
from desktop_support import wait_for_window
from modules.webgui.self_updater import install as update_install


def test_frozen_gui_recovers_partial_joint_update(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch):
    """布置断点状态，由真实冻结恢复入口恢复两目标并重新起窗。"""
    root = updates._install_root(tmp_path)
    gui = updates._copy_in(old_gui_exe, root, updates.GUI_STABLE)
    cli = updates._copy_in(old_cli_exe, root, updates.CLI_STABLE)
    runner = updates._copy_in(gui_exe, root, 'recovery.exe')
    business = root / updates.BUSINESS_YAML
    updates._write_business_yaml(business)
    before = {path: updates._sha256(path) for path in (gui, cli, business)}
    inputs = tuple(
        (updates._candidate(component, source), target,
         updates._download(tmp_path, component, source))
        for component, source, target in (
            ('gui', gui_exe, gui), ('cli', cli_exe, cli)))
    plan = updates._make_plan(
        monkeypatch, root, inputs, (updates.DEAD_PID, '0'))
    transaction = root / update_install.TRANSACTION_DIR_NAME / plan.plan_id
    lines = [
        '[State]', 'schema = 1', f'transaction_id = {plan.plan_id}',
        f'plan_digest = {updates._sha256(transaction / "plan.json")}',
        'helper_pid = 999999', 'helper_created_at = 0',
        'initiator_pid = 999999', 'initiator_created_at = 0',
        'phase = replacing', '', '[Members]']
    for member in plan.members:
        shutil.copy2(member.target, member.backup)
        component = member.candidate.component
        changed = component == 'cli'
        if changed:
            shutil.copy2(member.staged, member.target)
        for flag, value in (
                ('backup_verified', True), ('replace_intent', changed),
                ('replace_done', changed), ('restore_done', False)):
            lines.append(f'{component}.{flag} = {str(value).lower()}')
    (transaction / 'state.ini').write_text(
        '\n'.join(lines) + '\n', encoding='utf-8')
    assert updates._sha256(cli) != before[cli]
    assert update_install.inspect_installation(root)['status'] == 'recoverable'
    process = subprocess.Popen(
        [str(runner), '--recover-transaction', plan.plan_id],
        cwd=str(tmp_path), env=restricted_env())
    try:
        hwnd, _ = wait_for_window(process.pid, '2RPM 更新', timeout=90)
        assert hwnd is not None, '冻结恢复入口未显示结果'
        assert updates._phase(plan) == 'rolled_back'
        assert post_close(hwnd)
        assert process.wait(timeout=20) == 0
        assert update_install.inspect_installation(root)['status'] == 'clear'
        for path, digest in before.items():
            assert updates._sha256(path) == digest
        for member in plan.members:
            assert updates._sha256(member.backup) == before[member.target]
    finally:
        terminate(process)
    restarted, hwnd = updates._launch_old_gui(gui, tmp_path)
    try:
        assert post_close(hwnd)
        assert restarted.wait(timeout=20) == 0
    finally:
        terminate(restarted)
