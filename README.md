# 2RPM · Windows 进程监视器

2RPM 可以等待进程出现，也可以启动程序或计划任务并跟踪运行状态。当目标迟迟没有启动、运行超时或退出时，可以发送通知、保存截图或执行外部程序。

**5.0.0-test.1** 仅用于验证发布流程，日常使用请安装 [5.0.0 正式版](https://github.com/NEANC/2RPM/releases/tag/v5.0.0)。Rust 负责命令行、监视、截图和图床上传，Vue 3 与 Tauri 3 Alpha 提供桌面界面。CLI 和 GUI 都通过 PyO3 在进程内调用随包附带的 Python 通知模块。钉钉由 OnePush 直连机器人，Server酱使用独立的 Python 适配器。

运行发行包无需另装 Python、uv、Rust 或 Node.js。GUI 需要 Microsoft Edge WebView2 Runtime。安装版和便携版均由 Velopack 更新。

## 开始使用

| 发行文件 | 适用场景 | 启动方法 |
| --- | --- | --- |
| `NEANC.2RPM-win-Setup.exe` | 在当前用户下安装 | 从开始菜单打开 2RPM-GUI |
| `NEANC.2RPM-win-Portable.zip` | 解压到有写入权限的文件夹 | 在根目录运行 `2RPM.exe` 或 `2RPM-GUI.exe` |
| `SHA256SUMS.txt` | 核对下载文件 | 在 PowerShell 中使用 `Get-FileHash` |

从 [项目发布页](https://github.com/NEANC/2RPM/releases) 下载安装器或便携包，并用同一版本的 `SHA256SUMS.txt` 核对文件。使用便携版时请完整保留 `.portable`、`Update.exe` 和 `current` 目录。

1. 在“监视设置”中选择运行方式，填写监视目标。新建配置从空白草稿开始，通知模板和外部动作均未启用。
2. 回到主页校验并保存。建议将默认配置保存为应用根目录的 `config.yaml`。
3. 点击“启动 CLI”。监视在独立控制台运行，关闭界面后仍会继续。在控制台按 Ctrl+C 可停止监视。

在便携版解压根目录执行以下命令。安装版请在应用根目录使用 `.\current\2RPM.exe`。

```powershell
.\2RPM.exe --version
.\2RPM.exe --check -c config.yaml
```

直接无参数启动 CLI 且没有默认配置时，它会生成一个示例文件后退出。GUI 的“新建”始终使用空白草稿。配置可以运行外部程序或发送数据，请只运行可信文件。

## 更新与版本兼容性

打开“设置”，点击“检查更新”，下载完整包并确认安装。安装版与便携版都会同时更新 GUI、CLI 和通知运行库。旧便携包升级后，GUI 会补齐根目录的 CLI 启动器。若目录中已有无法识别的同名文件，程序会保留它，仍可使用 `current\2RPM.exe`。预览版用户可打开“预发布版本”。更新前请保存修改，并关闭同一目录下的其他窗口和监视进程。

**v5 与 v3 的配置格式不兼容，也不提供自动迁移。** 从 v3 升级时，请保留原配置并在 v5 新建配置。使用 v4 的 `monitor.mode` 和 `monitor.target` 布局时，可先打开配置副本，核对监视目标、推送通道与外部动作，再运行校验。

`v5` 是当前开发分支。`v4` 归档了 Python CLI 与 pywebview 界面，原实现和测试保留在提交 `ec6e22d`。

- [使用说明与命令示例](docs/Rust版使用说明.md)
- [开发、测试、打包与发布](docs/开发者文档.md)
- [CLI 示例配置](crates/core/src/default.yaml)
- [MIT 许可证](LICENSE)

项目源于 [MaaPiCli 运行监视脚本](https://gist.github.com/NEANC/ebd9fbec7d736dd16311047ba2cf5d9e)。本分支包含 AI 辅助开发的预览代码，投入生产前请在自己的测试环境验证监视和通知行为。
