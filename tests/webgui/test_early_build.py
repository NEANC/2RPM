#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""最小 GUI 宿主包 spec 的 AST 与构建产物门槛检查。"""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / '2RPM-GUI.spec'
DIST = ROOT / 'frontend' / 'dist'

_FORBIDDEN_MODULES = (
    'build_identity',
    'staging',
    'build_webgui',
    '.github',
    'workflow',
)


def _spec_tree():
    """解析 spec 源文件为 AST。

    Returns:
        ast.Module: 顶层模块节点。

    Raises:
        AssertionError: spec 尚未创建。
    """
    assert SPEC.is_file(), '缺少最小 GUI 宿主包 spec：2RPM-GUI.spec'
    return ast.parse(SPEC.read_text(encoding='utf-8'), filename=str(SPEC))


def _spec_calls():
    """在受限命名空间中执行 spec，并收集构建调用的参数。

    Returns:
        dict: 构建函数名到 ``[(args, kwargs), ...]`` 的映射。
    """
    tree = _spec_tree()
    recorded = {}

    def recorder(name):
        def stub(*args, **kwargs):
            recorded.setdefault(name, []).append((args, kwargs))
            return SimpleNamespace(
                pure=None, scripts=None, binaries=None, datas=None)
        return stub

    namespace = {
        'Analysis': recorder('Analysis'),
        'PYZ': recorder('PYZ'),
        'EXE': recorder('EXE'),
        'Path': Path,
        'SPECPATH': str(ROOT),
    }
    exec(compile(tree, str(SPEC), 'exec'), namespace)
    return recorded


def _string_constants(tree):
    """返回 AST 中所有字符串字面量。

    Args:
        tree: 已解析的 spec 模块。

    Returns:
        list[str]: 字符串常量列表。
    """
    return [
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_spec_collects_only_host_entry_and_dist():
    calls = _spec_calls()

    analysis = calls['Analysis']
    assert len(analysis) == 1
    args, kwargs = analysis[0]
    assert args[0] == ['2RPM_gui.py']
    assert kwargs['datas'] == [
        (str(DIST), 'frontend/dist'),
        (str(ROOT / 'modules' / 'webgui' / 'update_helper.ps1'),
         'modules/webgui'),
    ]


def test_spec_is_windowed_onefile():
    tree = _spec_tree()
    calls = _spec_calls()

    exe = calls['EXE']
    assert len(exe) == 1
    _, kwargs = exe[0]
    assert kwargs['console'] is False
    called = {
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert 'COLLECT' not in called


def test_spec_excludes_later_stage_modules():
    tree = _spec_tree()

    for text in _string_constants(tree):
        for token in _FORBIDDEN_MODULES:
            assert token not in text, (token, text)


def test_spec_collects_worker_modules():
    calls = _spec_calls()

    _, kwargs = calls['Analysis'][0]
    assert {
        'modules.webgui.worker',
        'modules.webgui.worker_protocol',
        'modules.webgui.worker_transport',
    } <= set(kwargs['hiddenimports'])


def test_spec_collects_test_actions_business_dependencies():
    calls = _spec_calls()

    _, kwargs = calls['Analysis'][0]
    assert {
        'modules.webgui.test_actions',
        'onepush',
        'ruamel.yaml',
    } <= set(kwargs['hiddenimports'])


def test_built_dist_contains_entry_assets():
    if not DIST.is_dir():
        pytest.skip('frontend/dist 尚未构建')

    index = DIST / 'index.html'
    assert index.is_file()
    assert './assets/' in index.read_text(encoding='utf-8')
    assets = DIST / 'assets'
    assert assets.is_dir()
    assert any(assets.iterdir())
