#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""冻结 CLI 更新必须以真实窗口进程作为发起者。"""

import test_frozen_update_install as updates
from desktop_support import visible_windows
from desktop_support import window_owner


def test_cli_only_uses_live_window_initiator(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch):
    """拒绝用不存在的 PID 或仅存活的引导进程冒充 GUI。"""
    original = updates._make_plan

    def require_window(monkeypatch, root, inputs, initiator):
        """在真实计划准备前核对窗口归属。"""
        assert any(window_owner(hwnd) == initiator[0]
                   for hwnd, title in visible_windows(initiator[0])
                   if updates.GUI_TITLE in title), 'CLI-only 发起者没有真实窗口'
        return original(monkeypatch, root, inputs, initiator)

    monkeypatch.setattr(updates, '_make_plan', require_window)
    updates.test_frozen_cli_only_update_replaces_target(
        gui_exe, cli_exe, old_gui_exe, old_cli_exe, tmp_path, monkeypatch)
