# 2RPM 5.0.0-alpha.1 使用说明

本版本面向 Windows x64。命令行与桌面界面共享配置校验和监视逻辑，运行时无需安装 Python 或 Node.js。监视目标本身如果是 Python 脚本，仍需要相应解释器。

## 第一次使用

1. 把压缩包完整解压到有写入权限的目录。保留 `2RPM.exe`、`2RPM-GUI.exe` 和随包提供的 `WebView2Loader.dll`。桌面端还需要 Microsoft Edge WebView2 Runtime。
2. 打开 `2RPM-GUI.exe`。未找到默认配置时会建立内存草稿。可以打开现有文件，或在“监视设置”中选择程序文件或计划任务。旧版配置建议先另存副本。
3. 在主页点击“校验配置”，然后保存。点击“启动 CLI”会打开独立控制台。退出界面后监视仍会继续，可在控制台按 Ctrl+C 停止。
4. 新配置默认等待 `notepad.exe`，未设置推送、上传或外部动作。测试通知与图片上传会再次要求确认，确认后会向所选服务发送真实请求。

配置可指定启动命令和外部程序，请只运行来源可信的文件。

## 在 PowerShell 中运行

在解压目录执行以下命令。第一次无参数启动 CLI 时，如果没有 `config.yaml`，会创建示例并退出。之后无参数启动将按默认配置运行。

```powershell
.\2RPM.exe --version
.\2RPM.exe
.\2RPM.exe --check -c .\config.yaml
.\2RPM-GUI.exe -c .\config.yaml
```

`--check` 只读取配置。它不会创建日志、启动目标、触发任务、截图或通知。配置路径相对于程序目录解析。显式指定不存在的文件会返回错误。命令行也接受拖放路径和 `--config`。退出码 0 表示成功，1 表示配置或执行失败，2 表示参数错误。

监视现有进程可以使用以下最小配置。

```yaml
monitor:
  mode: watch
  target: notepad.exe
  common:
    max_wait: 30s
    check_interval: 1s
    loop_interval: 1s
    timeout_interval: 15m
```

主动启动程序时，把 `mode` 改为 `launch`，例如将 `target` 设为 `'C:\Apps\worker.exe'`。显式相对目标如 `'.\worker.exe'` 以配置所在目录为准。完整计划任务路径以单个反斜杠开头，需要 Windows 任务计划程序 Operational 日志可用。程序不会自动开启日志或提权。

以下手动截图命令会读取你指定的窗口或 ADB 设备。窗口需要唯一、完整的标题。ADB 使用已运行的本机服务，默认端口为 5037。

```powershell
.\2RPM.exe screenshot --source window --target '窗口完整标题' --output .\shot.png
.\2RPM.exe screenshot --source 'adb:设备序列号' --output .\images
```

输出支持 PNG、JPEG 和 WebP。目录模式会自动编号，已有文件不会被覆盖。手动上传使用 `--upload` 加内联图床映射，多个映射用分号分隔。每个显式指定的图床都会收到图片。监视期间的自动上传按配置顺序回退，首次成功即停止。

## 从 Python 版迁移

- Rust 版按 `monitor.mode` 和 `monitor.target` 读取配置。更早的监视字段会报错。缺省值在内存中合并，读取和校验不会重写 YAML。编辑保存会核对磁盘原文，发生冲突时可重新加载或另存。增删列表时列表内部的注释和排版可能变化。
- GUI 的主题和自动保存偏好写入程序目录的 `2RPM-GUI.preferences.json`。自动保存默认关闭。配置、日志和临时锁需要目录写入权限。已保存配置启动 CLI 时会再次核对文件摘要。
- 通知适配器涵盖 18 个提供方，包括 SMTP、企业微信、钉钉和飞书。部分旧库的自定义字段、模板格式化与返回值处理存在差异。占位符使用 `{变量名}`，双写花括号表示字面文本。生产使用前请用自己的测试通道核对消息。
- 模板真实引用截图变量、启用事件及截图、存在有效通道并配置图床或本地保留时，才会执行自动截图。启用本地保留后，JPEG 文件保存在 `screenshot\v5\YYYY_MM_DD\`。清理仅处理符合本版命名规则的文件。
- 图床支持 catbox、wmimg、beeimg、beeimg_cn、boltp 和 superbed。其中 beeimg_cn 和 boltp 需要在 YAML 的 `options.storage_id` 中手填正整数。此版暂不支持存储自动发现、图床期限 `expiration`、窗口版本标记和 ADB 原始数据输出。
- 桌面端保留手动打开发布页的入口，尚未接入应用内更新。请使用同一压缩包中的 GUI 和 CLI，旧版的发布身份检查流程尚未完全迁移。
- Windows 计划任务依赖事件记录、进程创建时间、路径和 PID 关联。并发实例、UNC 路径、真实第三方通道与图床需要在目标环境验收。

## 从源码构建

仓库包含 `apps/cli`、`apps/gui` 和共享的 `crates/core`、`crates/monitor`、`crates/notification`、`crates/capture`。桌面端复用 `frontend` 的 Vue 3 生产资源，使用锁定的 Tauri `3.0.0-alpha.7`。保留 Python 版入口用于回归对照。

建议在 Windows 上使用 Rust 1.95 或更高版本、MSVC C++ 生成工具和 Windows SDK。完整构建还需要 Node.js 22 及 npm。只构建 CLI 时执行 `cargo build --locked --release -p rpm-cli`，无需前端构建和 Tauri。

```powershell
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
cargo build --workspace --release --locked
```

产物在 `target\release`。GNU 构建需要可用的 MinGW 链接工具与资源编译器，分发时一并携带构建目录内的 WebView2 加载库。

可执行 `2RPM-GUI.exe --smoke-test` 验证实际 WebView2 通信。界面收到初始状态并带版本号再次轮询后自行退出。另有 `npm --prefix frontend run test:e2e` 用 Playwright 和模拟桥接验证界面，需要预先安装对应版本的 Chromium。
