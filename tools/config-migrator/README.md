# 2RPM 旧版配置迁移器

双击 EXE 进入主窗口。支持 2RPM v3、v4 的 UTF-8 YAML 配置，迁移器在本机生成通过 v5.0.0 校验的副本。

1. 点击“添加配置文件”或按 `Ctrl + O` 多选 `.yaml`、`.yml` 文件。也可以将文件拖入窗口或拖到程序图标上。添加只会生成预览。
2. 在左侧切换文件，核对右侧的监视目标、运行模式、推送通道和副本名称。文件名前的黄点表示有迁移提示。“v4 / v5”表示这两版共用的配置格式。移出和清空只改变列表。
3. 点击“开始迁移”或按 `Ctrl + Enter` 处理所有待迁移项。校验通过后，`任务.yml` 会在原目录另存为 `任务.v5.yaml`。选中已另存的文件，点击“打开文件夹”即可查看副本。

同名副本会被跳过。原件在预览后发生变化时，该项暂停保存。解决冲突或修改原配置后，选中该项点击“重新检查”，核对新预览后再迁移。停止或关闭窗口时，程序会先处理完当前文件。停止后可以继续迁移其余文件。

## 运行环境与数据

适用于 Windows x64，需安装 Microsoft Edge WebView2 运行时。Rust 负责转换、校验和文件操作，主窗口使用内嵌 HTML、CSS 和 JavaScript。界面只读取展示所需的摘要，不接收 YAML 原文、启动参数或通知凭据。

迁移器调用内置的正式版 `2RPM.exe --check` 校验副本，不启动监视目标、不执行外部动作，也不发送通知。通知校验使用正式版自带的 Python 运行库，无需另装 Python。副本可能含有通知密钥，请和原件一样妥善保管。

## 本地构建

使用 Rust MSVC 工具链、MSVC 链接器和 Windows SDK。在本目录中构建独立的 Cargo 工作区，不参与主程序的发布流程。

将 v5.0.0 的原始便携包放在 `validator/NEANC.2RPM-win-Portable.zip`，无需解压。构建脚本会核对 SHA-256，只嵌入只读校验所需的文件。若要更新校验器，请先核对新版本的依赖、版本标识和校验行为。

```powershell
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked --release
cargo build --locked --release
```

默认产物为 `target/release/rpm-config-migrator.exe`，可单独复制使用。窗口测试需要交互式 Windows 桌面，用临时文件检查无参数启动、带文件启动、拖放注册及确认前不写入。
