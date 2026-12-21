"""用真实的 ZIP 容器验证发行包中的依赖检查。"""

import struct
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tools/check-velopack.py"
check_release = run_path(str(SCRIPT))["check_release"]
FIXED = rb"registry\zip-9.0.5\src\read.rs"
OLD = b"registry/zip-9.0.4/src/read.rs"
MARKER = bytes.fromhex("94f0b17b6893e02937eb34ef53aae7d42b54f5707ef5d6f57854983e5e94ed7d")
SETUP = "NEANC.2RPM-win-Setup.exe"


def make_setup(code: bytes, package: bytes, signed: bool) -> bytes:
    """模拟 Velopack x64 包头以及 SignTool 追加的对齐和证书表，签名内容由 Windows 测试。"""
    image = bytearray(512)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3C, 64)
    image[64:68] = b"PE\0\0"
    struct.pack_into("<H", image, 64 + 20, 240)
    optional = 64 + 24
    struct.pack_into("<H", image, optional, 0x20B)
    struct.pack_into("<I", image, optional + 108, 16)
    image += code
    image += struct.pack("<qq", len(image) + 48, len(package)) + MARKER + package
    if signed:
        image += bytes(-len(image) % 8)
        struct.pack_into("<II", image, optional + 112 + 4 * 8, len(image), 16)
        image += struct.pack("<IHH", 16, 0x200, 2) + b"testdata"
    return bytes(image)


@pytest.fixture
def release_dir():
    """各测试独立创建临时发行目录，避免依赖全局 pytest 目录链接。"""
    with TemporaryDirectory() as root:
        yield Path(root)


def make_release(
    root: Path, *, setup=FIXED, updater=FIXED, gui=FIXED, full_gui=None, signed=False, stale=None,
    unexpected=None,
) -> Path:
    """创建安装器、完整包和便携包，允许每个入口单独模拟版本变化。"""
    package = root / "test-full.nupkg"
    other = {
        "2RPM-GUI_ExecutionStub.exe": "2RPM-GUI.exe",
        "2RPM.exe": "current/2RPM.exe",
        "2RPM-Launcher.exe": "current/2RPM-Launcher.exe",
    }
    with ZipFile(package, "w") as full:
        full.writestr("lib/app/Squirrel.exe", updater)
        full.writestr("lib/app/2RPM-GUI.exe", gui if full_gui is None else full_gui)
        for name in other:
            full.writestr("lib/app/" + name, b"stale" if name == stale else name.encode())
        if unexpected == "full":
            full.writestr("lib/app/other.exe", b"extra")
    with ZipFile(root / "NEANC.2RPM-win-Portable.zip", "w") as portable:
        portable.writestr("Update.exe", updater)
        portable.writestr("current/2RPM-GUI.exe", gui)
        portable.writestr("2RPM.exe", b"2RPM-Launcher.exe")
        for name, path in other.items():
            portable.writestr(path, name.encode())
        if unexpected == "portable":
            portable.writestr("other.exe", b"extra")
    (root / SETUP).write_bytes(make_setup(setup, package.read_bytes(), signed))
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


@pytest.mark.parametrize("extra", range(8))
def test_accepts_signed_setup_alignment(release_dir, extra):
    """包末尾到证书表之间只允许零到七字节对齐填充。"""
    check_release(make_release(release_dir, setup=FIXED + bytes(extra), signed=True))


@pytest.mark.parametrize("damage", ["package", "length", "offset", "extra", "certificate", "padding"])
def test_rejects_damaged_setup(release_dir, damage):
    """伪造包位置、替换内容或附加任意数据均不能通过检查。"""
    package = make_release(release_dir, signed=True)
    path = release_dir / SETUP
    image = bytearray(path.read_bytes())
    marker = image.index(MARKER)
    if damage == "package":
        image[marker + len(MARKER)] ^= 1
    elif damage == "length":
        image[marker - 8] ^= 1
    elif damage == "offset":
        image[marker - 16] ^= 1
    elif damage == "extra":
        image += package.read_bytes()
    elif damage == "certificate":
        image[-16] ^= 1
    else:
        end = marker + len(MARKER) + package.stat().st_size
        assert end < len(image) - 16
        image[end] = 1
    path.write_bytes(image)
    with pytest.raises(SystemExit, match="安装器"):
        check_release(package)


@pytest.mark.parametrize("entry", ["2RPM-GUI_ExecutionStub.exe", "2RPM.exe", "2RPM-Launcher.exe"])
def test_rejects_mismatched_application_in_full_package(release_dir, entry):
    """完整包中的应用程序与通过验签的便携版必须逐个一致。"""
    with pytest.raises(SystemExit, match="2RPM"):
        check_release(make_release(release_dir, stale=entry))


@pytest.mark.parametrize("archive", ["full", "portable"])
def test_rejects_unverified_executable(release_dir, archive):
    """两个压缩包均不能混入未纳入验签的程序。"""
    with pytest.raises(SystemExit, match="程序清单"):
        check_release(make_release(release_dir, unexpected=archive))
