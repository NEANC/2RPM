"""检查实际分发的 Windows 程序，避免 vpk 带回旧版 ZIP 依赖。"""

import re
import struct
import sys
from pathlib import Path
from zipfile import ZipFile

# 与固定版本 Velopack 的 src/bins/src/setup.rs 中 BUNDLE_PLACEHOLDER 一致。
BUNDLE_MARKER = bytes.fromhex("94f0b17b6893e02937eb34ef53aae7d42b54f5707ef5d6f57854983e5e94ed7d")


def check_zip(name: str, binary: bytes) -> None:
    """检查 Rust 程序中留下的 crate 路径，拒绝受已知公告影响的 ZIP 版本。"""
    versions = set(re.findall(rb"[\\/]zip-(\d+\.\d+\.\d+)[\\/]", binary))
    if not versions:
        raise SystemExit(f"无法识别 {name} 的 zip 版本，请核对构建产物。")
    for version in versions:
        if tuple(map(int, version.split(b"."))) < (9, 0, 5):
            raise SystemExit(f"{name} 仍包含 zip {version.decode()}，最低修复版本为 9.0.5。")


def check_setup(setup: bytes, package: bytes) -> None:
    """按安装器实际读取的偏移和长度核对完整包，只允许其后有 SignTool 写入的证书表。"""
    marker = setup.find(BUNDLE_MARKER)
    if marker < 16:
        raise SystemExit("安装器缺少 Velopack 包头。")
    offset, size = struct.unpack_from("<qq", setup, marker - 16)
    end = offset + size
    if offset < marker + len(BUNDLE_MARKER) or size != len(package) or setup[offset:end] != package:
        raise SystemExit("安装器内嵌的更新包与发布文件不一致。")
    check_zip("Setup.exe", setup[:offset])
    if end == len(setup):
        return

    # x64 PE32+ 的第 5 个数据目录记录的是文件偏移。签名身份和摘要另由 Windows 验证。
    pe = int.from_bytes(setup[0x3C:0x40], "little")
    optional = pe + 24
    directory = optional + 112 + 4 * 8
    if (
        setup[:2] != b"MZ" or setup[pe:pe + 4] != b"PE\0\0" or directory + 8 > offset
        or setup[optional:optional + 2] != b"\x0b\x02"
        or struct.unpack_from("<I", setup, optional + 108)[0] < 5
    ):
        raise SystemExit("安装器 PE 头无效。")
    table, length = struct.unpack_from("<II", setup, directory)
    padding = bytes(-end % 8)
    if (
        table != end + len(padding) or setup[end:table] != padding
        or length <= 8 or length % 8 or table + length != len(setup)
    ):
        raise SystemExit("安装器证书表位置或长度无效。")
    entry_size, revision, kind = struct.unpack_from("<IHH", setup, table)
    if ((entry_size + 7) & ~7) != length or revision != 0x200 or kind != 2:
        raise SystemExit("安装器证书表内容无效。")


def check_release(package: Path) -> None:
    """确认安装器嵌入本次完整包，且两种布局安装的所有程序一致。"""
    release = package.parent
    check_setup((release / "NEANC.2RPM-win-Setup.exe").read_bytes(), package.read_bytes())
    with ZipFile(package) as full, ZipFile(release / "NEANC.2RPM-win-Portable.zip") as portable:
        programs = {
            "Squirrel.exe": "Update.exe",
            "2RPM-GUI_ExecutionStub.exe": "2RPM-GUI.exe",
            "2RPM-GUI.exe": "current/2RPM-GUI.exe",
            "2RPM.exe": "current/2RPM.exe",
            "2RPM-Launcher.exe": "current/2RPM-Launcher.exe",
        }
        for archive, expected in (
            (full, ["lib/app/" + name for name in programs]),
            (portable, ["2RPM.exe", *programs.values()]),
        ):
            actual = [name for name in archive.namelist() if name.lower().endswith(".exe")]
            if sorted(actual) != sorted(expected):
                raise SystemExit(f"{archive.filename} 的程序清单不匹配。")
        for name, path in programs.items():
            binary = portable.read(path)
            if binary != full.read("lib/app/" + name):
                raise SystemExit(f"便携版和完整包的 {name} 不同。")
            if path in ("Update.exe", "current/2RPM-GUI.exe"):
                check_zip(path, binary)


if __name__ == "__main__":
    check_release(Path(sys.argv[1]))
