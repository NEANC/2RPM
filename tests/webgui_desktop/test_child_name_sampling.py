#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""子进程名称采样的确定性退出竞态回归。"""

from unittest.mock import Mock

import psutil
import pytest

import desktop_support
import test_frozen_worker


@pytest.mark.parametrize(('sample', 'expected'), [
    (desktop_support.child_names, [
        'MsEdgeWebView2.exe', 'python.exe', 'conhost.exe',
        'node.exe', 'vite.exe', 'helper.exe', 'msedgewebview2.exe']),
    (desktop_support.webview_children, [
        'MsEdgeWebView2.exe', 'msedgewebview2.exe']),
    (test_frozen_worker._webview_children, [
        'MsEdgeWebView2.exe', 'msedgewebview2.exe']),
    (desktop_support.unexpected_runtime_children, [
        'python.exe', 'node.exe', 'vite.exe']),
    (desktop_support.conhost_children, ['conhost.exe']),
])
@pytest.mark.parametrize('exiting', [False, True])
def test_child_name_sampling_preserves_survivors(monkeypatch, sample,
                                                expected, exiting):
    """读取时退出的项不能中断采样，存活项名称只读取一次。"""
    children = []
    for name in (
            'MsEdgeWebView2.exe', 'python.exe', 'conhost.exe',
            'node.exe', 'vite.exe', 'helper.exe', 'msedgewebview2.exe'):
        child = Mock(spec=psutil.Process)
        child.name.side_effect = [name, psutil.NoSuchProcess(123)]
        children.append(child)
    if exiting:
        for index in (0, 3, len(children) + 2):
            child = Mock(spec=psutil.Process)
            child.name.side_effect = psutil.NoSuchProcess(456)
            children.insert(index, child)
    parent = Mock(spec=psutil.Process)
    parent.children.return_value = children
    monkeypatch.setattr(psutil, 'Process', lambda pid: parent)

    assert sample(100) == expected


@pytest.mark.parametrize('sample', [
    desktop_support.child_names,
    test_frozen_worker._webview_children,
])
def test_child_name_sampling_preserves_enumeration_exit(monkeypatch, sample):
    """父进程在枚举时退出仍返回空列表。"""
    parent = Mock(spec=psutil.Process)
    parent.children.side_effect = psutil.NoSuchProcess(100)
    monkeypatch.setattr(psutil, 'Process', lambda pid: parent)

    assert sample(100) == []
