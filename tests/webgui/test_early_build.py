#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""最小 GUI 宿主包 spec 的门槛检查。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / '2RPM-GUI.spec'


def _spec_text():
    """读取最小宿主包 spec 文本。

    Returns:
        str: spec 文件内容。

    Raises:
        AssertionError: spec 尚未创建。
    """
    assert SPEC.is_file(), '缺少最小 GUI 宿主包 spec：2RPM-GUI.spec'
    return SPEC.read_text(encoding='utf-8')


def test_minimal_spec_is_windowed_onefile():
    text = _spec_text()

    assert 'console=False' in text
    assert 'COLLECT' not in text


def test_minimal_spec_collects_host_entry_and_dist():
    text = _spec_text()

    assert '2RPM_gui.py' in text
    assert "'frontend'" in text and "'dist'" in text
    assert 'datas' in text


def test_minimal_spec_excludes_later_stage_modules():
    text = _spec_text()

    for token in (
            'worker',
            'test_actions',
            'build_identity',
            'staging',
            'build_webgui',
            '.github',
            'workflow'):
        assert token not in text, token
