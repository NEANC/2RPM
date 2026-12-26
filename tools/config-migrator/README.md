# 2RPM 旧版配置迁移器

双击 EXE 选取一个或多个 v3、v4 配置，或将 YAML 文件拖到程序图标上。校验通过后，在原目录生成 `原名.v5.yaml`。如已有同名副本，程序会跳过该文件。副本可能包含通知密钥，请和原件一样妥善保管。

转换、文件操作及 Windows 原生界面均由 Rust 实现。迁移器只调用随附的正式版 `2RPM.exe --check`，不会运行监视目标、执行外部动作或发送通知。正式版的通知校验仍使用它自带的 Python 运行库，无需安装 Python。

## 本地构建

使用 Windows x64、Rust MSVC 工具链、MSVC 链接器和 Windows SDK。在本目录中构建独立的 Cargo 工作区，不参与主程序的发布流程。

将 v5.0.0 的原始便携包放在 `validator/NEANC.2RPM-win-Portable.zip`，无需解压。构建脚本会核对 SHA-256，只嵌入只读校验所需的文件。若要更新校验器，请先核对新版本的依赖、版本标识和校验行为。

```powershell
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked --release
cargo build --locked --release
```

默认产物为 `target/release/rpm-config-migrator.exe`，可单独复制使用。窗口测试需要交互式 Windows 桌面，使用临时文件验证多选、继续选择、取消、同名副本保护和错误脱敏。
