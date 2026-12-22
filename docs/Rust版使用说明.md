# 2RPM 5.0.0 使用说明

## 选择安装方式

本版适用于 Windows x64。桌面界面需要 Microsoft Edge WebView2 Runtime，安装器会检查该组件。CLI 和 GUI 已内嵌 Python 通知运行库，使用推送无需另装 Python、uv 或 OnePush。

- **便携版**请完整解压到可写文件夹。双击根目录的 `2RPM-GUI.exe` 打开界面，在终端中使用同级的 `2RPM.exe`。移动时请带上整个文件夹。
- **安装版**可从开始菜单启动 GUI。通过快捷方式的属性定位 `current` 目录，其中的 `2RPM.exe` 是命令行程序。应用根目录是 `current` 的上一级。

| 位置 | 用途 |
| --- | --- |
| 便携根目录的 `2RPM.exe` 和 `2RPM-GUI.exe` | 两个独立入口，分别启动当前版本的 CLI 和 GUI |
| 应用根目录 | `config.yaml`、`2RPM-GUI.preferences.json`、默认日志和本地截图 |
| `current\` | 受更新器管理的程序、启动器副本、`python312.dll`、`python\`、`sq.version` 和使用说明 |
| `Update.exe` 和 `packages\` | Velopack 更新程序和下载缓存 |
| `.portable` | 便携版标记，移动或备份时请一并保留 |

便携版的 CLI 入口会传递参数、工作目录、标准输入输出和退出码。原有脚本仍可直接调用 `current\2RPM.exe`。单独复制任何入口都无法带走完整程序。

## 新建和打开配置

没有默认配置时，打开 GUI 会显示一份尚未保存的空白草稿。点击“新建”也会得到相同的草稿。运行方式默认为等待，保留轮询时间等运行参数。目标、通知模板内容、通道、截图目标、图床与外部程序均为空。

1. 在“监视设置”中选择等待或主动启动，输入进程名、选择程序文件，或填写完整的计划任务路径。
2. 回到主页校验并保存。首次保存会选择 YAML 路径。目标为空时会先提示补全。
3. 点击“启动 CLI”运行已绑定的配置。已编辑的有效内容会先保存。若磁盘文件发生变化，请重新载入或另存副本。
4. 关闭窗口不会停止已经启动的独立 CLI。需要结束监视时，在对应控制台按 Ctrl+C。

`Ctrl+S` 保存当前文档。“设置”中的自动保存默认关闭，只对已绑定路径的文档生效。配置支持注释，常规字段编辑会尽量保留原文。列表重排、增删与复杂 YAML 别名可能影响排版，迁移前应备份。

## 命令行

以下命令从便携版根目录执行。安装版请把程序路径改为 `.\current\2RPM.exe` 或 `.\current\2RPM-GUI.exe`。第一次无参数启动 CLI 且找不到 `config.yaml` 时，会创建带 `notepad.exe` 的示例后退出。之后无参数启动将使用默认配置。显式指定不存在的文件会报错。

```powershell
.\2RPM.exe --version
.\2RPM.exe
.\2RPM.exe --check -c .\config.yaml
.\2RPM.exe -c .\work.yaml
.\2RPM-GUI.exe -c .\work.yaml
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

省略 `monitor.mode` 时默认使用 `watch`。显式填写时只接受 `watch` 或 `launch`。等待和轮询间隔支持小数秒，例如 `0.45` 和 `0.45s`。触发外部动作的超时次数 `timeout_threshold` 必须是正整数。

计划任务使用 `'\目录\任务名'` 形式的完整路径。等待模式只绑定回溯时间内最新的有效实例，主动启动模式只考虑本次触发后出现的实例。绑定后不会切换到同一任务的其他实例。实际监视依赖 Windows 任务计划程序 Operational 日志与读取权限。程序不会自动打开系统事件日志或申请提权。

外部动作 `external.on_end`、`external.on_timeout` 和 `external.on_wait_timeout` 支持同样的程序和脚本类型，也可用 `task:` 指定计划任务。相对程序路径以配置目录为基准，程序在自身目录启动，不继承监视目标的参数。留空或填 `null` 可关闭动作。

启动失败时，控制台和日志会显示触发事件及原因，CLI 在监视结束时返回退出码 1。超时动作启动失败后仍会继续监视目标。`on_external` 表示已启动程序或已提交计划任务，程序后续的退出状态由它自身报告。

## 通知和截图

### 选择通道

在“推送设置”里添加通道，再编辑目标结束、运行超时、等待启动超时和外部程序执行通知。预览只使用示例文本。模板用 `{process_name}` 引用变量，用 `{{process_name}}` 输出字面文本。属性和下标访问会被拒绝。

**自定义请求**（`custom`）需要完整的 HTTP 或 HTTPS 地址。`method` 支持 GET、POST、PUT 和 DELETE，默认使用 POST。GET 使用查询参数，其他方法默认把标题和内容作为 JSON 发送。旧版表单配置可以继续使用。启动前可用 `--check` 检查格式。

**SMTP 邮件**（`smtp`）省略 `ssl` 或将它留空时，端口 465 默认启用隐式 TLS，其他端口默认关闭。需要覆盖默认值时，请写 `ssl: true` 或 `ssl: false`。带引号的字符串和数字无法通过校验。

**钉钉**通过 OnePush 直连机器人。可以填完整 Webhook 地址或 `access_token` 的值。旧字段 `token` 和界面字段 `webhook` 均可用。开启加签的机器人还需填写 `secret`。这条通道可以单独使用，与 Server酱转发到钉钉的设置互不影响。同时配置并指向同一个群，群里可能收到两条消息。

**Server酱**的 `serverchan` 和 `serverchanturbo` 共用一个 Python 实现。分别使用 `sckey` 和 `sctkey`，两者也接受旧字段 `key`。请原样粘贴完整 SendKey，保留大小写。实际接口由密钥前缀决定。

| SendKey 前缀 | 服务 | 常用选项 |
| --- | --- | --- |
| `scx-` | Server酱 Max | `tags` |
| `sctp` | Server酱³ | `tags` |
| 其他，如 `SCT` | Server酱 Turbo | `noip: 1`、`channel`、`openid` |

三类接口都以 UTF-8 JSON 提交 `title` 和 `desp`。默认省略 `short`，Markdown 正文和图片直接写入 `desp`。需要消息卡片摘要时再填写 `short`。转发平台仍可能截断长消息或添加“查看详情”。多个标签或通道用 `|` 分隔，多个 OpenID 可用 `,` 或 `|` 分隔。

以下片段可与上面的 `monitor` 示例组合。请把示例值换成自己的凭据，只保留要使用的通道。模板中的 `{screenshot}` 需要按下一节配置截图目标。

```yaml
push:
  push_channel_settings:
    channels:
      - provider: dingtalk
        token: '替换为机器人令牌'
        secret: '替换为加签密钥，未启用时删除这一行'
      - provider: serverchanturbo
        sctkey: '替换为完整的 SendKey'
        noip: 1
  retry:
    max_count: 3
    interval: 3s
  templates:
    on_end:
      enable: true
      title: '进程结束'
      content: |-
        {process_name} 已结束，运行时间 {process_run_time}

        {screenshot}
      capture_screenshot: true
```

### 测试和重试

- GUI 确认测试后，每个已配置的通道会收到一次固定标题和正文的发送请求。测试不会采集截图或重试，也不会使用旧配置中的自定义原始正文。取消只能停止仍在进行的操作，已经发出的消息无法撤回。
- 正常监视按通道独立发送。`max_count` 是**含首次发送在内的最大尝试次数**，填 `1` 可关闭重试。`interval` 支持秒数、`0.5s` 和 `1m30s` 等写法。明确失败的通道按间隔重试，已经成功的通道不会跟着重发。
- 请求超时、发送后断连或只收到部分响应时，通道可能显示“送达状态未知”（`unknown`）。程序停止自动重发，请先核对收件端。成功表示接口已受理请求，最终送达仍取决于服务商。

### 自动截图

自动截图需要启用对应事件及截图开关，模板引用截图变量，已配置有效的推送通道和截图目标，且配置了图床或启用了本地保留。使用 `{screenshot}` 引用所有截图，使用 `{screenshot_1}` 或目标的 `out` 引用单张。重名、无效或与普通变量冲突的输出名会分配空闲编号，可在 GUI 的模板变量列表中确认。每次事件只采集一次，各通道和重试共用结果。自动上传按图床顺序尝试，首次成功后结束。启用保留后，图片写入 `screenshot\v5\YYYY_MM_DD\`。默认日志在 `logs\`。自动清理只处理本版本对应命名规则的文件。

如果截图只允许留在本机，请将 `image_host` 保持为空列表，启用本地保留，并避免执行手动上传。配置图床后，链接可能公开可见。

### 手动截图

手动截图会读取指定窗口或已连接的 ADB 设备。以下命令仅供用户在确认目标后自行执行。

```powershell
.\2RPM.exe screenshot --source window --target '窗口完整标题' --output .\shot.png
.\2RPM.exe screenshot --source 'adb:设备序列号' --output .\images
.\2RPM.exe screenshot --source 'adb:设备序列号' --output .\shot.raw
```

窗口需要唯一匹配，标题末尾支持 `@{version}`。若目标已最小化，程序会临时还原窗口，等待重绘，取帧后再最小化。此过程不会主动切换焦点，但窗口可能短暂闪现。部分硬件加速窗口仍可能返回黑屏或旧画面，建议先用本地预览确认。

ADB 使用已运行的本机服务，默认端口为 5037。常规格式包括 PNG、JPEG 和 WebP。目录模式使用 JPEG 并自动编号。`.raw` 输出使用 2RAW 格式，不能同时上传。

`--upload` 支持单个内联 YAML 图床映射，多个映射用分号分隔。手动指定多个图床时，每个站点都会收到图片。支持 catbox、wmimg、beeimg、beeimg_cn、boltp 和 superbed。可将图床令牌写成 `'${IMAGE_HOST_TOKEN}'` 并在启动前设置对应环境变量。beeimg_cn 与 boltp 可自动查询存储编号，已选存储被明确拒绝时会刷新列表，排除原编号后最多重试一次。

## 检查和应用更新

1. 打开“设置”。需要继续接收 Alpha 等预发布版本时，启用“预发布版本”。
2. 点击“检查更新”。确认版本后选择是否自动重启界面，再点击“下载更新”。
3. 校验完成后，保存草稿并结束当前测试，关闭同一应用目录下的 CLI 和其他配置窗口。点击“确认安装”，当前窗口会退出，Velopack 接管更新。

GUI、CLI 和内嵌运行库使用同一完整包。安装版保留安装布局，便携版原地更新。下载过程中取消会撤销安装计划，已经开始的网络传输可能继续完成。重新启动不会自动安装已取消的包。

从旧的 Velopack 便携包升级时，更新回调会补上根目录的 CLI 启动器。如果文件被占用或回调中断，下次打开 GUI 时会重试。程序只替换可识别的旧版启动器，同名用户文件会保留。此时可直接使用 `current\2RPM.exe`。

请把配置、日志和自建文件保存在 `current` 之外，升级会替换该目录。不要将个人文件存进 `packages`。从未打包的构建目录直接运行时，只提供发布页入口。旧版 Python 应用需先另行安装或解压 v5 发行包。

## 旧配置与验证边界

- **v3 配置与 v5 不兼容。** 请在 v5 新建配置。程序不会自动迁移旧字段，仅补上监视目标并通过校验也不能保证旧推送设置生效。
- 使用 v4 统一监视布局时，请打开 YAML 副本并确认各项设置。v5 要求非空的 `monitor.target`，省略 `monitor.mode` 时默认等待。历史的 `task`、`launch`、`wait` 顶层布局等会收到字段停用提示。读取和校验不会重写 YAML。
- 兼容旧通道别名及位置参数。建议将配置逐步改成有名称的字段列表。外部动作、脚本参数和 Webhook 地址都可能产生实际副作用，运行前请核对。
- 下载后请对照可信来源提供的 `SHA256SUMS.txt` 检查文件。部分测试包使用自签名证书，Windows 仍可能显示未知发布者或 SmartScreen 警告。请通过独立可信渠道核对证书指纹，勿为消除提示而将测试证书导入受信任的根证书库。
- 不同 Windows 权限、计划任务历史、实际窗口、ADB 设备、图床和推送服务需在各自环境验证。请先用测试目标和本地预览检查配置。
