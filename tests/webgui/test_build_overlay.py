"""验证真实 PE 的资源更新不损坏附加数据与原文件。"""

import shutil
from pathlib import Path

import pefile
import PyInstaller
import pytest

from modules.webgui.build_identity import BuildIdentity
from tools import build_webgui


@pytest.fixture
def executable(tmp_path):
    """复制真实 Windows 引导程序并附加模拟归档。"""
    source = next((Path(PyInstaller.__file__).parent / 'bootloader').glob(
        'Windows-64bit*/run.exe'))
    target = tmp_path / 'sample.exe'
    shutil.copy2(source, target)
    with target.open('ab') as stream:
        stream.write(b'OVERLAY-PAYLOAD' * 1000)
    return target


def test_embed_preserves_overlay(executable):
    """资源更新前后的附加归档必须逐字节一致。"""
    with pefile.PE(str(executable)) as pe:
        before = pe.get_overlay()
    identity = BuildIdentity('v4.9.3', 'PyInstaller', 'AMD64', 'a' * 40,
                             '2RPM', 'cli')
    build_webgui.embed_identity_resource(executable, identity)
    with pefile.PE(str(executable)) as pe:
        assert pe.get_overlay() == before
    assert build_webgui.read_identity_resource(executable) == identity
    assert list(executable.parent.iterdir()) == [executable]


def test_embed_verification_failure_keeps_original(executable, monkeypatch):
    """读回失败时原文件及其归档不得发生变化。"""
    before = executable.read_bytes()
    monkeypatch.setattr(build_webgui, 'read_identity_resource', lambda _: None)
    identity = BuildIdentity('v4.9.3', 'PyInstaller', 'AMD64', 'a' * 40,
                             '2RPM', 'cli')
    with pytest.raises(build_webgui.BuildError):
        build_webgui.embed_identity_resource(executable, identity)
    assert executable.read_bytes() == before
    assert list(executable.parent.iterdir()) == [executable]
