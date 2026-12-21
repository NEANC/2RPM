"""用项目锁定的 ZIP 依赖重建 vpk 随包分发的 Windows 程序。"""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
UPSTREAM = "https://github.com/velopack/velopack.git"
REVISION = "8d2844f324a69bd848719ef465b1ae12c5060524"


def locked_version(root: Path, name: str) -> str:
    """从 Cargo 锁文件读取唯一版本，避免漏掉同名包的旧副本。"""
    with (root / "Cargo.lock").open("rb") as lock:
        (version,) = (p["version"] for p in tomllib.load(lock)["package"] if p["name"] == name)
    return version


def prepare_source(source: Path, tool_version: str) -> None:
    """核对 SDK、工具和源码身份，只在本次打包目录内修改上游依赖。"""
    sdk = locked_version(REPO, "velopack")
    version, commit = sdk.split("-g")
    if tool_version != f"{version}+{commit}" or not REVISION.startswith(commit):
        raise SystemExit("vpk 与 Velopack SDK 或源码版本不一致。")

    subprocess.run(
        ["git", "clone", "--quiet", "-c", "core.autocrlf=false", "--no-checkout", "--filter=blob:none", "--depth=1",
         "--no-tags", "--branch", sdk, UPSTREAM, source],
        check=True,
    )
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip() != REVISION:
        raise SystemExit("Velopack 官方标签与固定提交不一致。")
    # 一次取回 Rust 工作区与本地化资源，跳过仓库内各平台的预编译文件。
    subprocess.run(
        ["git", "sparse-checkout", "set", "--cone", "locales", "src/bins", "src/l18n",
         "src/lib-rust", "src/win7-shims", "src/lib-cpp", "src/lib-nodejs/velopack_nodeffi",
         "src/lib-python", "src/wix-dll"],
        cwd=source, check=True,
    )
    subprocess.run(["git", "checkout", "--quiet", "--detach", "HEAD"], cwd=source, check=True)
    # 仅应用已验证的锁文件差异，打包期间不动态重新解析依赖。
    patch = REPO / "tools" / "velopack-zip.patch"
    subprocess.run(["git", "apply", patch], cwd=source, check=True)
    for manifest in (source / "Cargo.toml", source / "Cargo.lock"):
        manifest.write_bytes(manifest.read_bytes().replace(b"0.0.0-local", sdk.encode()))
    if locked_version(source, "zip") != locked_version(REPO, "zip"):
        raise SystemExit("Velopack 辅助程序和 GUI 的 ZIP 版本不一致，请同步更新锁文件补丁。")


def build_helpers(source: Path) -> None:
    """沿用上游 Windows 发行构建的静态运行库和 DLL 加载限制。"""
    subprocess.run(
        ["cargo", "build", "--release", "--locked", "--target", "x86_64-pc-windows-msvc",
         "--target-dir", REPO / "target" / "velopack-build", "--features", "windows",
         "-p", "velopack_bins", "--bin", "setup", "--bin", "update", "--bin", "stub"],
        cwd=source, check=True, env={**os.environ, "RUSTFLAGS": "-C target-feature=+crt-static"},
    )


if __name__ == "__main__":
    directory = Path(sys.argv[1]) / "velopack"
    prepare_source(directory, sys.argv[2])
    build_helpers(directory)
