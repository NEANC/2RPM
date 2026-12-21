"""用真实的 ZIP 容器验证发行包中的依赖检查。"""

from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tools/check-velopack.py"
check_release = run_path(str(SCRIPT))["check_release"]
FIXED = rb"registry\zip-9.0.5\src\read.rs"
OLD = b"registry/zip-9.0.4/src/read.rs"


@pytest.fixture
def release_dir():
    """各测试独立创建临时发行目录，避免依赖全局 pytest 目录链接。"""
    with TemporaryDirectory() as root:
        yield Path(root)


def make_release(root: Path, *, setup=FIXED, updater=FIXED, gui=FIXED, full_gui=None) -> Path:
    """创建安装器、完整包和便携包，允许每个入口单独模拟版本变化。"""
    package = root / "test-full.nupkg"
    with ZipFile(package, "w") as full:
        full.writestr("lib/app/Squirrel.exe", updater)
        full.writestr("lib/app/2RPM-GUI.exe", gui if full_gui is None else full_gui)
    with ZipFile(root / "NEANC.2RPM-win-Portable.zip", "w") as portable:
        portable.writestr("Update.exe", updater)
        portable.writestr("current/2RPM-GUI.exe", gui)
    (root / "NEANC.2RPM-win-Setup.exe").write_bytes(setup + package.read_bytes())
    return package


def test_accepts_patched_release(release_dir):
    """允许最低已修复版本和新版的不同路径分隔符。"""
    check_release(make_release(release_dir, setup=b"registry/zip-9.10.0/src/read.rs"))


@pytest.mark.parametrize("entry", ["setup", "updater", "gui"])
def test_rejects_unidentified_zip_version(release_dir, entry):
    """内嵌完整包的版本信息不能掩盖程序本身缺少版本信息。"""
    with pytest.raises(SystemExit, match="zip"):
        check_release(make_release(release_dir, **{entry: b"no version"}))


def test_rejects_mixed_zip_versions(release_dir):
    """发现已修复版本后仍需检查更新器中是否混入旧版。"""
    with pytest.raises(SystemExit, match=r"9\.0\.4"):
        check_release(make_release(release_dir, updater=FIXED + OLD))


def test_rejects_stale_gui_in_full_package(release_dir):
    """防止便携版通过检查，但安装和更新使用了另一份旧 GUI。"""
    with pytest.raises(SystemExit, match="GUI"):
        check_release(make_release(release_dir, full_gui=OLD))
