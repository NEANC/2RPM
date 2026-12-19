# 2RPM · Windows 进程监视器

2RPM 可以等待进程出现，也可以启动程序或计划任务并跟踪运行状态。当目标迟迟没有启动、运行超时或退出时，可以发送通知、保存截图或执行外部程序。

**5.0.0-alpha.2** 面向 Windows x64。命令行和桌面宿主以 Rust 实现，共享配置、监视、通知和截图逻辑。桌面界面使用 Vue 3 与 Tauri 3 Alpha，安装与自更新使用 Velopack。运行发行包无需安装 Rust、Python 或 Node.js。

## 开始使用

| 发行文件 | 适用场景 | 启动方法 |
| --- | --- | --- |
| `NEANC.2RPM-win-Setup.exe` | 在当前用户下安装 | 从开始菜单打开 2RPM-GUI |
| `NEANC.2RPM-win-Portable.zip` | 解压到有写入权限的文件夹 | 打开解压根目录的 `2RPM-GUI.exe` |
| `SHA256SUMS.txt` | 核对下载文件 | 在 PowerShell 中使用 `Get-FileHash` |

发行包由[项目发布页](https://github.com/NEANC/2RPM/releases)分发。预览版可能尚未公开发布。桌面界面需要 Microsoft Edge WebView2 Runtime。完整保留便携包中的 `.portable`、`Update.exe` 和 `current` 目录。

1. 在“监视设置”中选择运行方式，填写监视目标。新建配置从空白草稿开始，通知模板和外部动作均未启用。
2. 回到主页校验并保存。建议将默认配置保存为应用根目录的 `config.yaml`。
3. 点击“启动 CLI”。监视在独立控制台运行，关闭界面后仍会继续。在控制台按 Ctrl+C 可停止监视。

命令行入口位于应用根目录下的 `current\2RPM.exe`。在根目录执行以下命令即可检查版本和现有配置。

```powershell
.\current\2RPM.exe --version
.\current\2RPM.exe --check -c config.yaml
```

直接无参数启动 CLI 且没有默认配置时，它会生成一个示例文件后退出。GUI 的“新建”始终使用空白草稿。配置可以运行外部程序或发送数据，请只运行可信文件。

## 更新与迁移

打开“设置”，点击“检查更新”，下载完整包并确认安装。安装版与便携版都会同时更新 GUI 和 CLI。预览版用户可打开“预发布版本”。更新前请保存修改，并关闭同一目录下的其他窗口和监视进程。

旧版用户请先备份 YAML，再用新版本打开副本并校验。旧实现与原 Python 测试可从 Git 提交 `ec6e22d` 查阅。

- [使用说明与命令示例](docs/Rust版使用说明.md)
- [开发、测试、打包与发布](docs/开发者文档.md)
- [CLI 示例配置](crates/core/src/default.yaml)
- [许可证](LICENSE)

项目源于 [MaaPiCli 运行监视脚本](https://gist.github.com/NEANC/ebd9fbec7d736dd16311047ba2cf5d9e)。本分支包含 AI 辅助开发的预览代码，投入生产前请在自己的测试环境验证监视和通知行为。
