"""检查实际分发的 Windows 程序，避免 vpk 带回旧版 ZIP 依赖。"""

import re
import sys
from pathlib import Path
from zipfile import ZipFile


def check_zip(name: str, binary: bytes) -> None:
    """检查 Rust 程序中留下的 crate 路径，拒绝受已知公告影响的 ZIP 版本。"""
    versions = set(re.findall(rb"[\\/]zip-(\d+\.\d+\.\d+)[\\/]", binary))
    if not versions:
        raise SystemExit(f"无法识别 {name} 的 zip 版本，请核对构建产物。")
    for version in versions:
        if tuple(map(int, version.split(b"."))) < (9, 0, 5):
            raise SystemExit(f"{name} 仍包含 zip {version.decode()}，最低修复版本为 9.0.5。")


def check_release(package: Path) -> None:
    """确认安装器嵌入本次完整包，且便携版与完整包的更新器和 GUI 一致。"""
    release = package.parent
    setup = (release / "NEANC.2RPM-win-Setup.exe").read_bytes()
    if not setup.endswith(package.read_bytes()):
        raise SystemExit("安装器内嵌的更新包与发布文件不一致。")
    check_zip("Setup.exe", setup[: -package.stat().st_size])
    with ZipFile(package) as full, ZipFile(release / "NEANC.2RPM-win-Portable.zip") as portable:
        updater = portable.read("Update.exe")
        if updater != full.read("lib/app/Squirrel.exe"):
            raise SystemExit("便携版和完整包的更新器不同。")
        check_zip("Update.exe", updater)
        gui = portable.read("current/2RPM-GUI.exe")
        if gui != full.read("lib/app/2RPM-GUI.exe"):
            raise SystemExit("便携版和完整包的 GUI 不同。")
        check_zip("2RPM-GUI.exe", gui)


if __name__ == "__main__":
    check_release(Path(sys.argv[1]))
