# 2RPM 5.0.0-alpha.2 使用说明

## 选择安装方式

桌面界面需要 Windows x64 和 Microsoft Edge WebView2 Runtime。安装器会检查 WebView2。便携版请完整解压到可写目录，再双击根目录的 `2RPM-GUI.exe`。

| 位置 | 内容 |
| --- | --- |
| 应用根目录 | `config.yaml`、`2RPM-GUI.preferences.json`、默认日志、保留的截图 |
| `current\` | `2RPM.exe`、`2RPM-GUI.exe`、`sq.version`、使用说明及运行库 |
| `Update.exe` 和 `packages\` | Velopack 更新程序和下载缓存 |
| `.portable` | 便携版标记，请保留 |

安装版可以通过开始菜单快捷方式的属性定位 `current` 下的程序。上一级是应用根目录。便携版根目录提供 GUI 启动器。两个版本都可以直接使用 `current` 下的程序。

## 新建和打开配置

没有默认配置时，打开 GUI 会显示一份尚未保存的空白草稿。点击“新建”也会得到相同的草稿。运行方式默认为等待，保留轮询时间等运行参数。目标、通知模板内容、通道、截图目标、图床与外部程序均为空。

1. 在“监视设置”中选择等待或主动启动，输入进程名、选择程序文件，或填写完整的计划任务路径。
2. 回到主页校验并保存。首次保存会选择 YAML 路径。目标为空时会先提示补全。
3. 点击“启动 CLI”运行已绑定的配置。已编辑的有效内容会先保存。若磁盘文件发生变化，请重新载入或另存副本。
4. 关闭窗口不会停止已经启动的独立 CLI。需要结束监视时，在对应控制台按 Ctrl+C。

`Ctrl+S` 保存当前文档。“设置”中的自动保存默认关闭，只对已绑定路径的文档生效。配置支持注释，常规字段编辑会尽量保留原文。列表重排、增删与复杂 YAML 别名可能影响排版，迁移前应备份。

## 命令行

在应用根目录执行。第一次无参数启动 CLI 且找不到 `config.yaml` 时，会创建带 `notepad.exe` 的示例后退出。之后无参数启动将使用默认配置。显式指定不存在的文件会报错。

```powershell
.\current\2RPM.exe --version
.\current\2RPM.exe
.\current\2RPM.exe --check -c .\config.yaml
.\current\2RPM.exe -c .\work.yaml
.\current\2RPM-GUI.exe -c .\work.yaml
```

`--check` 只校验本地配置，不运行目标、触发计划任务、写日志、截图或发送消息。它无法确认第三方服务凭证或权限。配置路径相对于应用根目录解析，也可拖放文件或使用绝对路径。省略扩展名时默认补 `.yaml`。退出码 0 表示成功，1 表示校验或执行失败，2 表示参数错误。

以下最小配置只等待指定进程，不发送通知。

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

主动启动可使用 `mode: launch` 和 `target: '.\worker.exe'`。显式相对目标以配置所在目录为基准，必须带 `.\` 或 `..\` 前缀。主动启动支持 EXE、BAT、CMD、PowerShell 和 Python 脚本。脚本需要本机具备相应解释器。

计划任务使用 `'\目录\任务名'` 形式的完整路径。实际监视依赖 Windows 任务计划程序 Operational 日志与读取权限。程序不会自动打开系统事件日志或申请提权。

## 通知和截图

可在“推送设置”添加通道，编辑目标结束、运行超时、等待超时和外部动作通知。变量写作 `{process_name}`，双写花括号表示字面文本。预览不会联系服务。测试发送和上传会在确认后发出真实请求，请使用测试凭证与无敏感信息的图片。

自动截图需要启用对应事件及截图开关，模板引用截图变量，有有效的推送通道、截图目标，且配置了图床或启用了本地保留。自动上传按配置顺序尝试，首次成功后结束。启用保留后，图片写入 `screenshot\v5\YYYY_MM_DD\`。默认日志在 `logs\`。自动清理只处理本版本对应命名规则的文件。

手动截图会读取指定窗口或已连接的 ADB 设备。以下命令仅供用户在确认目标后自行执行。

```powershell
.\current\2RPM.exe screenshot --source window --target '窗口完整标题' --output .\shot.png
.\current\2RPM.exe screenshot --source 'adb:设备序列号' --output .\images
.\current\2RPM.exe screenshot --source 'adb:设备序列号' --output .\shot.raw
```

窗口需要唯一匹配，标题末尾支持 `@{version}`。ADB 使用已运行的本机服务，默认端口为 5037。常规格式包括 PNG、JPEG 和 WebP。目录模式使用 JPEG 并自动编号。`.raw` 输出使用 2RAW 格式，不能同时上传。

`--upload` 支持单个内联 YAML 图床映射，多个映射用分号分隔。手动指定多个图床时，每个站点都会收到图片。支持 catbox、wmimg、beeimg、beeimg_cn、boltp 和 superbed。可将图床令牌写成 `'${IMAGE_HOST_TOKEN}'` 并在启动前设置对应环境变量。beeimg_cn 与 boltp 可自动查询存储编号，已选存储被明确拒绝时会刷新列表，排除原编号后最多重试一次。

## 检查和应用更新

1. 打开“设置”。需要继续接收 Alpha 等预发布版本时，启用“预发布版本”。
2. 点击“检查更新”。确认版本后选择是否自动重启界面，再点击“下载更新”。
3. 校验完成后，保存草稿并结束当前测试，关闭同一应用目录下的 CLI 和其他配置窗口。点击“确认安装”，当前窗口会退出，Velopack 接管更新。

GUI 和 CLI 使用同一完整包。安装版保留安装布局，便携版原地更新。下载过程中取消会撤销安装计划，已经开始的网络传输可能继续完成。重新启动不会自动安装已取消的包。

请把配置、日志和自建文件保存在 `current` 之外，升级会替换该目录。不要将个人文件存进 `packages`。从未打包的构建目录直接运行时，只提供发布页入口。旧版 Python 应用需先安装或解压新的发行包，再打开配置副本。

## 旧配置与验证边界

- 新版要求 `monitor.mode` 和非空的 `monitor.target`。历史的 `task`、`launch`、`wait` 顶层布局等会收到迁移提示。读取和校验不会重写 YAML。
- 兼容旧通道别名及位置参数。建议将配置逐步改成有名称的字段列表。外部动作、脚本参数和 Webhook 地址都可能产生实际副作用，运行前请核对。
- 预览包未做 Windows 代码签名。可对照可信来源提供的 `SHA256SUMS.txt` 检查文件。摘要不能代替发布者签名。
- 不同 Windows 权限、计划任务历史、实际窗口、ADB 设备、图床和推送服务需在各自环境验证。请先用测试目标和本地预览检查配置。
