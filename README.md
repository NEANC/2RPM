> [!CAUTION]
> 本项目使用 TRAE IDE 生成与迭代

> [!WARNING]
> 请注意：由 AI 生成的代码可能有：不可预知的风险和错误！  
> 如您需要直接使用本项目，请**审查并测试后再使用**；  
> 如您要将本项目引用到其他项目，请**重构后再使用**。

# Running-Runtime Process Monitoring

> [!NOTE]
> 本分支提供 **2RPM 5.0.0-alpha.1 Windows x64 预览版**。CLI 和桌面宿主使用 Rust，界面沿用 Vue 3，桌面运行时为 Tauri 3 Alpha。请先阅读 [Rust 版使用说明](docs/Rust版使用说明.md)，其中列出了构建命令、配置差异和验证方式。下文保留 Python 版的说明，便于迁移时对照。

> [!TIP]
> 本项目是基于 [MaaPiCli 运行监视脚本](https://gist.github.com/NEANC/ebd9fbec7d736dd16311047ba2cf5d9e) 的进一步扩写

2RPM 用于监控 Windows 下指定进程的运行状态，并在关键事件发生时发送通知。

支持场景：

- 指定等待窗口内未检测到目标进程启动
- 进程运行时长超过阈值（超时告警）
- 监视进程结束时上报（可选择是否执行外部程序）

通知使用 [`OnePush`](https://github.com/y1ndan/onepush) 推送。

---

## 主要功能

- 支持配置文件运行，默认配置文件为 `config.yaml`
- 支持 CLI 与配置文件双入口：`-c/--config` 或直接传入配置文件路径
- 通知模板化（支持多种消息类型）
- 异步主循环，减少阻塞影响
- 外部程序联动：进程结束/超时场景可自动执行脚本
- 自动配置修正：
  - 程序会在加载配置时自动纠正部分渠道参数别名
  - 例如 `provider: serverchan` 的历史写法 `key` 会自动改写为 `sckey`

---

## 快速开始

### 1.安装

1. 从 [Releases](https://github.com/NEANC/2RPM/releases/latest)，下载 `2RPM-Nuitka-*.exe` 或 `2RPM-PyInstaller-*.exe`
2. 首次运行会生成 `config.yaml` 配置文件
3. 编辑 `config.yaml` 文件
4. 再次运行程序，开始监控目标进程

### 2.首次运行

仅在未指定配置文件、且程序目录下不存在 `config.yaml` 时，首次运行才会生成默认配置，并提示「配置文件已生成」，此时按任意键退出：

```powershell
python .\2RPM.py
```

### 3.指定配置文件

默认读取程序目录下的 `config.yaml`。需要换用其他配置时，可用 `-c/--config` 指定，或直接把配置文件路径作为位置参数传入（文件关联与拖拽打开也走位置参数）。

源码运行：

```powershell
python .\2RPM.py -c baah
python .\2RPM.py --config "D:\监控配置\工作配置.yml"
python .\2RPM.py "D:\监控配置\工作配置.yml"
```

EXE 运行：

```powershell
.\2RPM.exe -c baah
.\2RPM.exe --config "D:\监控配置\工作配置.yml"
```

- 选项别名为 `-c`、`-C`、`-config`、`-Config`、`--config`、`--Config`；重复给出同一选项时以最后一次为准。`--config-path` 不是有效选项，会被当作未知参数并退出。
- 相对路径基于**程序目录**（`2RPM.py` 或 EXE 所在目录），不是终端当前工作目录；绝对路径原样使用。路径含空格时用引号包住，否则会被拆成多个参数。
- 位置参数优先于 `-c/--config`。两者同时给出时只加载位置参数，不会合并。
- 后缀规则：仅以小写 `.yaml` / `.yml` 结尾时保留原后缀，其余一律直接追加 `.yaml`。例如 `-c work` 读取 `work.yaml`，`-c work.json` 读取 `work.json.yaml`，`-c work.YAML` 读取 `work.YAML.yaml`。
- 显式指定（选项或位置参数）的配置文件不存在时，程序报错并以退出码 1 结束，不会生成默认配置，也不会回退到 `config.yaml`。
- 正常加载配置时可能自动迁移旧版 layout 并写回配置文件，但**旧监视配置不在迁移范围**，会直接报错退出（见 [监控模式](#5监控模式)）；其他迁移范围见 [开发者文档](docs/开发者文档.md)。
- `-c/--config` 只属于监控入口，不能与 `screenshot` 子命令混用；裸写 `2RPM.py screenshot` 仍按监控配置解析。截图 CLI 的 `--output` 相对路径基于当前工作目录，与配置路径基准不同。

### 4.最少需要修改的字段

打开 `config.yaml`，把 `monitor.mode` 与 `monitor.target` 改成自己的目标即可，其余字段保持默认：

```yaml
monitor:
  mode: watch
  target: notepad.exe
  common:
    timeout_interval: 15m
    loop_interval: 1s
    timeout_threshold: 3
    max_wait: 30s
    check_interval: 1s
  launch:
    args:
    cwd:
  watch:
    lookback_minutes: 10

push:
  push_channel_settings:
    channels:
      - { provider: serverchan, sckey: SCTxxxx }
```

- `monitor.mode`：`watch`（等待目标出现）或 `launch`（主动启动目标），缺省为 `watch`。
- `monitor.target`：唯一的监视目标，必填。写法决定目标类型，见 [监控模式](#5监控模式) 中的写法规则表。
- `push.push_channel_settings.channels`：至少留一个有效通道，否则不会收到通知。参数填写参考 [推送通道](#推送通道)。

> [!WARNING]
> 旧监视配置不再兼容。`mode: psutil`、`mode: task_scheduler`、`monitor.psutil`、`monitor.task_scheduler`、`monitor.launch.type` 等旧字段不会迁移，加载时直接报错退出，也不会自动改写文件。请按新结构手动改写。

---

## 5.监控模式

`monitor.mode` 只有 `watch` 与 `launch` 两种取值，`monitor.target` 是唯一的目标字段且必填。程序先按 target 的写法判定目标类型，再按 mode 进入对应流程；目标缺失、为空或写法非法时，加载配置即报错退出。

### 目标写法规则

| `monitor.target` 写法                        | 判定结果     | 说明                                                       |
| -------------------------------------------- | ------------ | ---------------------------------------------------------- |
| `C:\Apps\a.exe`、`C:/Apps/a.exe`             | 文件目标     | 盘符绝对路径，正反斜杠均可                                 |
| `\\server\share\a.exe`                       | 文件目标     | UNC 路径，先于计划任务判断                                 |
| `.\a.exe`、`..\a.exe`（含 `/` 写法）         | 文件目标     | 显式相对路径，基于**配置文件所在目录**解析为绝对路径       |
| `\Task`、`\Folder\Task`                      | 计划任务目标 | 单个反斜杠开头，填写完整任务路径，支持根目录任务           |
| `notepad.exe`                                | 进程名       | 仅 `watch` 可用；`launch` 直接拒绝裸名称                   |
| `C:a.exe`、`dir/a.exe`                       | 拒绝         | 盘符相对路径，或未带显式相对前缀的目录路径，不作为可猜测输入接受 |

补充规则：

- 文件目标还按模式校验扩展名：`watch` 仅接受 `.exe`；`launch` 接受 `.exe`、`.bat`、`.cmd`、`.ps1`、`.py`，扩展名大小写等价。
- 裸 `worker.py` 在 `watch` 下按进程名处理，不是脚本路径。
- 计划任务路径必须包含任务名，单独的 `\` 或以 `\` 结尾的写法都会报错；匹配按完整路径、不区分大小写精确比较，不使用子串匹配。
- 支持的是 Windows 常规路径与上述相对写法；设备路径（`\\?\`、`\\.\`）不支持，环境变量不展开。目标分类不依赖文件是否存在，也不因查询失败而切换类型。

### `watch`：等待目标出现

不主动启动任何程序。

- 裸进程名与 EXE 路径：走进程集合监视。首次非空扫描确定监视集合，之后新启动的同名进程不会加入；通知与外部动作按 PID 处理。
- 计划任务路径：走单实例监视。在 `watch.lookback_minutes` 回溯窗口内，按启动事件从新到旧查找仍运行且通过身份校验的实例，选中最新有效实例后固定监视，不切换到其他并行实例；无候选则继续等待，受 `max_wait` 限制。
- 接管已有计划任务实例时，运行时长按进程实际创建时间计算；首次超时警告须从绑定时刻起等待完整的 `timeout_interval`，并在达到间隔后的监视轮询中触发。不会追补绑定前的历史警告，后续警告仍按上次警告时刻计算间隔。
- `watch` 的文件目标仅支持 EXE，不支持根据脚本路径识别解释器中的脚本。

### `launch`：主动启动后监视

- 文件目标：按扩展名构建启动命令，支持 EXE / BAT / CMD / PS1 / PY。
- 计划任务目标：先读取事件日志边界，再执行 `schtasks /run`，只接受触发之后出现、任务路径精确匹配且通过身份校验的新实例。`max_wait` 内没有有效实例即失败，不接管旧实例。

### 脚本启动

- BAT / CMD 通过 Windows 系统目录中的 `cmd.exe /d /v:off /c` 执行，不从 PATH、COMSPEC 或 SystemRoot 选取解释器；`/d` 仅禁止本次子进程执行 cmd AutoRun，不修改注册表。
- BAT / CMD 目标路径中的 `%NAME%` 按字面文件名传入子进程，不展开为同名环境变量；目标路径通过该子进程专用环境变量传递。`!NAME!` 在关闭延迟展开后按字面保留。`launch.args` 仍由 `cmd.exe` 按自身规则解释（包括百分号），不保证参数字面保真。
- PS1 优先使用 PATH 中的 `pwsh.exe`，缺失时回退系统 Windows PowerShell。
- PS1 目标路径作为 PowerShell 单引号表达式传递，文件名中的 `$`、反引号与单引号不再当作表达式解释；`launch.args` 仍按 PowerShell 语法解释。
- PY 优先使用 PATH 中的 `python.exe`，缺失时回退 `py.exe -3`。
- 找不到解释器时直接报错，不自动安装、不提权、不自动绕过 PowerShell 执行策略；候选存在但启动失败时不会换解释器重试。
- 只监视启动所得的进程，不追踪其分离出的子进程；启动成功也不等于业务执行成功。
- UNC 文件目标可被分类和校验，但不等于可保证启动；UNC 文件启动（包括工作目录）尚未完成实际运行验收。

### `launch.args` 与 `cwd`

`monitor.launch.args` 是**一段 Windows 参数文本**，程序原样拼接到命令行，不拆分、不补引号，也不做跨类型统一转义。不同文件类型由各自的解析器处理（例如 PowerShell 不按 Windows 反斜杠规则解析），同一段文本在不同目标上可能有不同结果。

- 参数中含空格的路径、特殊字符请自行加引号，并按目标类型确认引号与反斜杠写法。
- `monitor.launch.cwd` 为空时使用目标文件所在目录；显式相对 cwd 基于配置文件所在目录解析。
- `launch.args` / `launch.cwd` 只对 `launch` 的文件目标生效；计划任务目标与 `watch` 模式不使用它们，也不会透传给 `schtasks`。

### 旧配置不再兼容

旧监视配置（`mode: psutil`、`mode: task_scheduler`、`monitor.psutil`、`monitor.task_scheduler`、`monitor.launch.type/path/task_name`、顶层 `task`/`launch`/`wait`、`monitor.monitor_mode`/`process_name`/`timeout_interval`/`loop_interval`、`external.timeout_threshold`）只做识别，不做迁移，加载时直接报错并以退出码 1 结束，文件字节不会被自动改写。请手动改写为 `mode` + `target` 结构。

### 计划任务监视的限制

以下限制是当前实现的真实能力边界，无法通过配置规避：

- Windows 事件日志（Event 129）只提供 `TaskName`、`Path`、`ProcessID` 与时间，**没有实例标识**。程序使用“PID 存活 + 可执行路径与事件 `Path` 一致 + 进程创建时间与事件时间相差 ±1 秒”做弱身份校验。1 秒是工程容差，不是实例级严格关联。
- 因此**无法证明**某个实例一定来自本次触发；并发触发同一任务时，可能绑定到同一时刻的另一实例。
- `schtasks /run` 返回成功不代表任务真的启动（任务已有实例运行时也可能返回成功，但没有新进程）。程序以“是否出现通过身份校验的新事件”为准，不以返回码为准。
- 需要任务计划程序 Operational 日志可用。程序不会自动启用该日志、不会提权；日志不可用时会在触发前取消操作。
- 同一任务存在多个并行实例时，绑定后只监视选中的那一个。

### 运行期权限风险

已绑定进程在运行期间若无法读取进程信息（如权限被拒绝），程序会按“进程已结束”处理，可能触发结束通知与 `on_end` 外部动作。这是**已知且保留的现有行为**，尚未修复。

---

## 配置参考

配置文件是注释型 YAML，生成时已带完整注释，可直接按注释修改。核心结构如下：

- `monitor.mode`：监控模式（`watch` 或 `launch`）
- `monitor.target`：唯一的监视目标，必填
- `monitor.common`：共用的超时、轮询、等待与外部动作触发阈值
- `monitor.launch`：`launch` 文件目标的参数与工作目录
- `monitor.watch`：计划任务的事件回溯窗口
- `push`：推送模板与通道参数
- `external`：`on_end`、`on_timeout`、`on_wait_timeout` 三个外部动作
- `log`：日志输出与清理策略

格式说明：时间类字段支持 `h` / `m` / `s` 单单位字符串（如 `1h`、`15m`、`30s`），也可直接填秒数；填写非法值或负值时程序会告警并回退默认值。

### `monitor.common`

| 字段                | 默认值 | 说明                             |
| ------------------- | ------ | -------------------------------- |
| `timeout_interval`  | `15m`  | 超时告警间隔                     |
| `loop_interval`     | `1s`   | 监视循环间隔                     |
| `timeout_threshold` | `3`    | 进程超时触发外部程序前的次数阈值 |
| `max_wait`          | `30s`  | 等待进程启动的最长时间           |
| `check_interval`    | `1s`   | 等待进程时的检查间隔             |

### `monitor.launch`

| 字段   | 默认值 | 说明                                                       |
| ------ | ------ | ---------------------------------------------------------- |
| `args` | `null` | 一段 Windows 参数文本，原样拼接；空值表示无参数            |
| `cwd`  | `null` | 工作目录（选填）；空值或留空时使用目标文件所在目录         |

### `monitor.watch`

| 字段               | 默认值 | 说明                                     |
| ------------------ | ------ | ---------------------------------------- |
| `lookback_minutes` | `10`   | 事件回溯时间（分钟），仅 `watch` 任务目标生效 |

### `push`

| 字段                                  | 默认值                  | 说明                                     |
| ------------------------------------- | ----------------------- | ---------------------------------------- |
| `push_channel_settings.channels`      | 见示例                  | OnePush 推送通道，可配置多个             |
| `retry.interval`                      | `3s`                    | 单个通道失败后的等待间隔                 |
| `retry.max_count`                     | `3`                     | 每个通道的总尝试次数（含首次发送）       |
| `templates.<事件>.enable`             | 见[通知模板](#通知模板) | 是否启用该事件的通知                     |
| `templates.<事件>.capture_screenshot` | `true`                  | 该事件是否允许截图，模板还须真实引用截图变量 |
| `templates.<事件>.title`              | 见示例                  | 通知标题                                 |
| `templates.<事件>.content`            | 见示例                  | 通知内容                                 |
| `screenshot.targets`                  | `[]`                    | 截图目标列表，默认空，不自动匹配监控目标 |
| `screenshot.image_host`               | `catbox`                | 图床列表，按顺序尝试，成功后停止         |
| `screenshot.retention`                | 见[本地保留](#本地保留) | 自动截图的本地保留策略                   |

### `external`

| 字段              | 触发时机           |
| ----------------- | ------------------ |
| `on_end`          | 进程结束时         |
| `on_timeout`      | 进程运行超时后     |
| `on_wait_timeout` | 等待进程启动超时后 |

三项均填写外部程序/BAT 脚本的完整路径，留空 (`null`) 表示不执行。

### `log`

| 字段             | 默认值 | 说明             |
| ---------------- | ------ | ---------------- |
| `log_directory`  | `logs` | 日志输出目录     |
| `max_log_files`  | `15`   | 日志最大保存数量 |
| `retention_days` | `3`    | 日志保存天数     |

---

## 通知与推送

### 推送通道

推送支持多通道顺序发送，每个通道会按照配置顺序发送并重试，支持的推送通道请查阅 [`OnePush`](https://github.com/y1ndan/onepush) 。

#### 单通道配置示例

```yaml
push:
  push_channel_settings:
    channels:
      - { provider: serverchan, sckey: SCTxxxx }
```

#### 多通道配置示例

```yaml
push:
  push_channel_settings:
    channels:
      - { provider: serverchan, sckey: SCTxxxx }
      - { provider: bark, key: xxxxxxx }
      - { provider: line, token: xxxxxxx }
  retry:
    interval: 3s
    max_count: 3
```

- `push.retry.max_count` 是每个通道的总尝试次数，包含首次发送（默认 3 次）
- `push.retry.interval` 是失败后的等待间隔。

### 通知模板

入口为 `push.templates`

|      模板键       |       事件       | 默认值  |
| :---------------: | :--------------: | :-----: |
|     `on_end`      |     进程结束     | `true`  |
|   `on_timeout`    |     运行超时     | `true`  |
| `on_wait_timeout` |   等待启动超时   | `true`  |
|   `on_external`   | 外部程序执行通知 | `false` |

每个模板使用 `enable`、`capture_screenshot`、`title`、`content`

- `capture_screenshot` 默认 `true`，允许该事件截取全部独立截图目标；设为 `false` 时不截图、不上传，截图变量替换为空字符串。
- 即使开关为 `true`，`title` 与 `content` 都没有真实引用截图变量时同样不截图、不上传，也不会向正文追加任何提示。

```yaml
push:
  templates:
    on_end:
      enable: true
      capture_screenshot: true
      title: "进程结束：{process_name}"
      content: |
        主机：{host_name}
        当前时间：{current_time}
        运行时间：{process_run_time}
        {screenshot}
```

### 模板变量

通用变量在所有模板中均可用：

| 变量                   | 说明                                      |
| ---------------------- | ----------------------------------------- |
| `{host_name}`          | 当前主机名                                |
| `{current_time}`       | 当前时间，格式 `YYYY/MM/DD HH:MM:SS`      |
| `{short_current_time}` | 当前时间，格式 `HH:MM:SS`                 |
| `{screenshot}`         | 截图功能占位符，详见[截图变量](#截图变量) |

事件变量仅在对应模板中可用：

| 变量                      | 说明                              | 可用模板                                                 |
| ------------------------- | --------------------------------- | -------------------------------------------------------- |
| `{process_name}`          | 当前进程名                        | `on_end`、`on_timeout`、`on_wait_timeout`、`on_external` |
| `{process_pid}`           | 当前进程 PID                      | `on_end`、`on_timeout`、`on_external`                    |
| `{process_run_time}`      | 当前进程运行时间，格式 `HH:MM:SS` | `on_end`、`on_timeout`                                   |
| `{process_wait_time}`     | 当前进程等待时间，格式 `HH:MM:SS` | `on_wait_timeout`                                        |
| `{external_program_name}` | 外部程序名                        | `on_external`                                            |
| `{external_program_path}` | 外部程序路径                      | `on_external`                                            |

- 在不提供该变量的事件模板中引用对应变量，会导致该条通知被整体跳过，日志提示「通知模板缺少变量」。
- `on_external` 由等待超时触发时，`{process_name}` 为计划任务名，`{process_pid}` 为 `None`。

---

## 截图功能

### 截图目标

截图目标位于 `push.screenshot.targets`，独立于监控目标；默认空列表，不会按监控 PID 或进程名自动匹配窗口。

```yaml
push:
  screenshot:
    targets:
      - { provider: window, target: "AppName@{version}", out: screenshot_1 }
      - { provider: adb, target: "127.0.0.1:16384" }
    image_host:
      - { provider: beeimg_cn, token: "${BEEIMG_CN_TOKEN}", expiration: 7d }
      - {
          provider: boltp,
          token: "${BOLTP_TOKEN}",
          expiration: 1d12h,
          options: { permission: 1 },
        }
    retention:
      enabled: null
      max_days: 14
```

- 自动截图使用 JPEG；图床按列表顺序失败回退，首个成功即停止。图床 `token` 支持 `${ENV_NAME}`，配置加载时保留原文，上传时由通知渠道解析。可选图床见 [图床服务](#图床服务)。

### 截图变量

截图目标的结果通过变量注入通知模板；`capture_screenshot` 允许截图，但模板还必须真实引用截图变量才会执行。

`targets` 列表项的字段

| 字段       | 说明                                                        |
| ---------- | ----------------------------------------------------------- |
| `provider` | 截图方式，可选值 `window`、`adb`                            |
| `target`   | 截图目标，根据 `provider` 不同而选择，窗口标题、ADB 设备 IP |
| `out`      | 配置了 `out` 的目标，变量名即 `out` 的值                    |

- `target` 相关说明
  - 窗口标题支持 `@{version}` 版本标记
    - 可使用 `@{version}`、`@{VERSION}`、`@{Version}` 标记别名
    - 可匹配 `AppName v1.2.3`、`appname version 1.2`、`AppName gabc1234`、`AppName 1.2 Launcher`、`AppName 1.2 Settings`
    - 若存在多个匹配窗口时会拒绝截图，不自动选取窗口
  - 无标记时按完整窗口标题精确匹配，区分大小写
  - `adb` 填设备地址/序列号，不支持版本标记
  - 示例 `{target: "AppName@{version}"}`、`{target: "127.0.0.1:16384"}`

- `out` 相关说明
  - 必须符合 `[A-Za-z_][A-Za-z0-9_]*`（字母或下划线开头，仅含字母、数字、下划线）
  - 无效、重复或与保留名冲突时，会改用下一个未被占用的 `screenshot_N` 并记录告警；无效目标保留原位置与输出名，不挤占后续编号
  - 示例 `{out: screenshot_1 }`

覆盖`{screenshot}` 变量的取值：

| 情况                   | 取值                                                            |
| ---------------------- | --------------------------------------------------------------- |
| 截图并上传成功         | Markdown 图片 `![输出名](直链)`，是否展示图片由通知渠道能力决定 |
| 目标配置无效           | `截图配置失败：<原因>`                                          |
| 截图失败               | `截图失败：<原因>`                                              |
| 上传失败               | `截图上传失败：<原因>`                                          |
| 未启用截图             | 空字符串                                                        |
| 引用了未配置的截图编号 | `截图失败：未配置该截图目标`                                    |

- 完全未配置有效目标时，`{screenshot}` 取 `截图配置失败：未配置有效截图目标`；目标列表存在但全部配置无效时取 `截图配置失败：截图目标配置无效`。
- 模板不会自动附带截图变量，需要自行写入 `title` 或 `content`；`title` 与 `content` 的引用同等有效。`capture_screenshot: false` 时全部截图变量替换为空字符串。
- 只有真实引用 `{screenshot}`、`{screenshot_N}` 或本次实际 `out` 变量才会截图；转义写法 `{{screenshot}}`、普通变量值里的占位文字、以及被普通变量覆盖的同名变量都不触发。
- 截图变量取值恒为字符串，不能对它做属性或下标访问，否则视为无效模板。
- 每个目标在每次事件中只截取一次，结果供全部通道及其重试复用；单个目标失败不阻断其他目标和通知。
- 模板禁用、无有效通道、缺少普通变量、模板校验失败或没有真实截图引用时，不执行截图，也不保存、不上传。
- 存在批次提示时，提示写入被引用的截图变量内部：结果之后依次输出 `---` 分隔线与「截图配置提示: 」，多条提示按单换行排列；HTML 通道中该分隔线渲染为 `<hr>`。系统不会在截图变量之外追加或补附内容；通道自身仍会按格式渲染模板字面文本（例如 HTML 会转义字面符号并把换行转为 `<br>`）。
- 「截图配置提示」是兼容容器名，其中也可能包含保存失败、缓存警告与 `storage_id` 替代等运行期提示，不表示全部属于配置错误。
- 提示块只描述本次运行时动作，不改变运行中的配置对象；`options.storage_id` 被替代时会显示本次实际使用的编号，并注明未修改配置文件。该「不修改配置文件」保证仅限本次截图运行链，不覆盖配置加载时的既有格式化、启动清理或截图 CLI。
- `title` 引用带多行提示的截图变量时，SMTP 通道会按邮件头规则拒绝该标题，不会清洗换行。

### 本地保留

本地保留策略位于 `push.screenshot.retention`：

| 字段       | 默认值 | 说明                                                            |
| ---------- | ------ | --------------------------------------------------------------- |
| `enabled`  | `null` | `null` 或 `false` 时不保存自动截图、不清理；`true` 时保存并清理 |
| `max_days` | `14`   | 保留天数，必须为正整数                                          |

- `enabled: true` 时保存到程序根目录的 `screenshot/YYYY_MM_DD/配置名/事件名_01.jpg`。
- 每次监控启动在日志初始化后清理一次：目录日期距今天数大于等于 `max_days` 时删除整个日期目录（包含各配置子目录，而非只删除图片）。
- 本地保存失败不阻断上传；保存路径拒绝符号链接、junction 等重解析点。
- 该策略不是图床保存期限，截图 CLI 不执行此清理。

---

## 截图 CLI

用于在不启动监控的情况下手动截图或上传的测试工具。

### 参数

| 参数                  | 是否必填               | 说明                                                                                                              |
| --------------------- | ---------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `--source`            | 是                     | 截图来源，仅能出现一次；接受 `window:标题`、`adb:serial`、裸窗口标题，或 `window`/`adb` 配合位置目标或 `--target` |
| 位置目标 / `--target` | 视写法                 | 配合 `--source window` 或 `--source adb` 使用；这些目标写法不可重复混用                                           |
| `--output`            | 与 `--upload` 至少一项 | 保存路径；不带值时保存到程序根目录的 `screenshot`；与 `--upload` 各限一次，可同时使用                             |
| `--upload`            | 与 `--output` 至少一项 | 分号分隔的内联 YAML 映射，支持嵌套 `options` 和引号内分隔字符，**不是文件路径**                                   |

### 示例

从项目目录运行以下 PowerShell 示例；打包版本可将 `python .\2RPM.py` 替换为实际可执行文件。

```powershell
python .\2RPM.py screenshot --source window --target 'AppName@{Version}' --output
python .\2RPM.py screenshot --source 'window:完整窗口标题' --output '.\captures\shot.png'
python .\2RPM.py screenshot --source adb '127.0.0.1:16384' --output '.\captures\'
python .\2RPM.py screenshot --source '完整窗口标题' --upload '{provider: catbox}'
python .\2RPM.py screenshot --source 'window:完整窗口标题' --output --upload '{provider: beeimg_cn, token: "${BEEIMG_CN_TOKEN}", expiration: 7d}; {provider: boltp, token: "${BOLTP_TOKEN}"}'
```

### 保存与上传规则

- `--output` 不带值时保存到程序根目录的 `screenshot`；显式相对路径基于当前工作目录。现存目录、尾随斜杠路径按目录处理；其他路径仅在后缀为 `.jpg/.jpeg/.png/.webp/.raw` 时按文件处理，否则按目录处理。
- 目录输出默认 JPEG，自动命名 `screenshot_YYYYMMDD_0000.jpg`，遇重名递增，至少四位编号；显式文件不覆盖已有文件。文件后缀选择格式，WebP 编码器不可用时直接报编码失败，不降级；ADB 原始采集失败走 PNG 回退时，按实际格式调整后缀。`.raw` 不能与上传组合。CLI 禁止写入自动截图受管日期目录。
- CLI 与自动回退不同：只截图一次，依次上传全部图床，单项失败仍继续，全部成功才算上传成功。保存失败不阻断上传；同时保存与上传时退出码以全部上传结果为准。
- 重复选项、静态校验发现任一内联项非法都会拒绝整条命令；图床专属选项还可能在上传阶段被拒绝。
- CLI 匿名写法省略 `token`（仅 `catbox`、`beeimg` 可通过无 token 的静态校验）；显式 token 必须是非空字符串，纯数字凭证需加引号。环境变量不存在或为空时，需要认证的项失败并继续其他项；匿名图床可降级匿名，但 `beeimg` 设置 `albumid` 时不能降级。PowerShell 中用单引号包住整个参数以保留 `${ENV_NAME}`。

### 退出码

| 退出码 | 含义                                     |
| ------ | ---------------------------------------- |
| `0`    | 保存成功（无上传时）或全部上传成功       |
| `1`    | 截图失败、仅保存失败，或至少一个上传失败 |
| `2`    | 参数错误，发生在截图前                   |

---

## 图床服务

已验证支持的图床供应商如下

- [无铭图床](https://wmimg.com)
- [蜜蜂图床](https://www.beeimg.cn/)
- [闪电图床](https://www.boltp.com/)
- [Superbed（聚合图床）](https://www.superbed.cn/)
- [BeeIMG.com](https://beeimg.com)
  - 支持匿名上传，匿名上传有效期未知，登陆后未找到 API Key 配置

已准备，但是未验证支持的图床供应商如下

- [catbox](https://catbox.moe)
  - 测试上传超时，使用代理也超时，无法继续测试
  - 理论上支持匿名上传，匿名上传有效期 2 年

### 图床能力

|                    图床供应商                    |    缩写     | 是否支持时效性设置 | 是否支持匿名上传 |
| :----------------------------------------------: | :---------: | :----------------: | :--------------: |
|          [无铭图床](https://wmimg.com)           |   `wmimg`   |         ✅         |        ❌        |
|        [蜜蜂图床](https://www.beeimg.cn/)        | `beeimg_cn` |         ✅         |        ❌        |
|        [闪电图床](https://www.boltp.com/)        |   `boltp`   |         ✅         |        ❌        |
| [Superbed（聚合图床）](https://www.superbed.cn/) | `superbed`  |         ❌         |        ❌        |
|         [BeeIMG.com](https://beeimg.com)         |  `beeimg`   |         ❌         |        ✅        |

若站点「不支持匿名上传」表示必须提供有效 `token`。时效性设置、存储选择与期限计算的详细规则见 [开发者文档](docs/开发者文档.md)。

`beeimg_cn` 与 `boltp` 使用同一套存储选择规则：

- **合法手填零查询**：合法手填为内置正整数且大于 0（布尔值不合法），首次上传直接使用手填存储，零 `GET /api/v2/group`、不请求账号资料、不读写存储缓存。
- **未填或非法手填自动选择**：`None`、`0`、负数、字符串、布尔和容器走 group 自动选择，只查询一次 `GET /api/v2/group`（有效磁盘缓存命中时为零请求），按组列表顺序选择首个未被本图本槽拒绝的编号；不使用账号默认编号、不请求资料、不猜测固定编号。底层适配器仍严格拒绝非法编号。
- **group 保序去重**：组内编号按返回顺序使用，不排序；任一非法条目使整次查询失败，空列表视为无可用存储。
- **精确拒绝仅恢复一次**：上传后得到精确存储拒绝（HTTP `200`、`status=error`、`message` 精确为「不存在的储存驱动」）时，同事件已有更新的网络结果时直接复用；否则以本图发送代次为判定基准，失效（按凭证共享的）存储元数据并重新查询一次——当前仍为该代次时失效该代次，若仅有更新的磁盘命中结果则失效该磁盘代次——再排除被拒绝编号后重传一次。每张图片每个配置位置最多恢复一次、最多两次 POST；第二次精确拒绝只按实际发送版本失效，不再查询或上传。手填被自动替代不消耗该预算。
- **期限**：首次合法手填不预查组期限，按组上限 `None` 计算；自动选择或恢复取得组上限后允许缩短期限。组 `file_expire_seconds` 为 `None` / `0` 只表示不做本地裁剪，不构成永久保存保证，也不表示服务端会按该值删除；自动选择可命中有效磁盘缓存并据此取组期限；恢复只复用更新的网络结果或重新查询，不把磁盘命中当作已刷新。
- **身份隔离**：事件元数据、失败快照与磁盘缓存均按站点和已解析凭证的 HMAC 身份隔离；同一 token 在不同站点不视为同一身份。
- 顶层 `expiration` 需写成字符串时长（如 `7d`），写成数字 `0` 会被拒绝。

---

## 常见问题

**首次运行后程序停住不动？**
未指定配置文件且程序目录下不存在 `config.yaml` 时，首次运行会生成 `config.yaml` 并提示「配置文件已生成」，此时按任意键退出，这是正常行为。显式指定的配置文件不存在时不会生成，而是报错退出。编辑配置后再次运行即可。

**改了配置需要重启吗？**
需要。程序在启动时读取一次配置，修改后请重新运行。

**没收到通知？**
依次检查：`push.push_channel_settings.channels` 是否至少有一个有效通道；对应 `push.templates.<事件>.enable` 是否为 `true`；通道凭证是否正确。推送结果会逐条输出到控制台，失败原因也会写入日志。

**`monitor.target` 该填什么？**
`watch` 模式可填裸进程名（如 `notepad.exe`，可在任务管理器「详细信息」查看）、EXE 绝对路径或计划任务完整路径；`launch` 模式可填可执行文件路径或计划任务完整路径。具体写法与限制见 [监控模式](#5监控模式)。

**日志在哪里？**
程序目录下的 `logs` 文件夹，文件名形如 `2RPM_2026-10-12_10-20-30.123.log`；可用 `log.log_directory` 改成其他目录。

**如何停止监控？**
在控制台按 `Ctrl+C`。

**配置文件可以用别的名字或路径吗？**
可以。用 `-c` 指定，例如 `python .\2RPM.py -c D:\configs\rpm.yaml`；也支持把配置文件拖到程序上或通过文件关联打开。

---

## 配置图形界面（WebGUI）

在 Windows 上打开 `2RPM-GUI.exe` 即可新建草稿。已有配置可以在主页选择「打开配置」，也可以运行 `.\2RPM-GUI.exe -c "D:\configs\rpm.yaml"`。`--config` 与 `-c` 等效。启动时未指定文件不会自动写入 YAML。

- **运行环境**需要 Microsoft Edge WebView2 Runtime。缺少运行库时，窗口会提示并提供官方下载入口。首次启动读取 Windows 应用主题，无法读取时使用深色。在「设置」手动切换后沿用所选主题。
- **编辑和校验**可从主页的监视目标、通知通道、截图目标等摘要进入对应页面。点击「校验配置」可查看问题并跳到相关字段。已有的裸进程名只读，若要更换目标，请在「监视设置」选择程序文件或计划任务。
- **保存**默认开启自动保存。新草稿请先选择保存位置。可在任意编辑页按 `Ctrl+S`，也可用主页的「保存」或「另存为」。底部状态栏显示当前路径和保存状态。主题、自动保存和预发布偏好单独存放在 `%LOCALAPPDATA%\2RPM\gui.ini`。
- **文件冲突**时，「稍后处理」保留当前草稿并返回编辑页。通过「处理冲突」或再次保存可重新选择。要保留两份内容，请另存为其他文件。「重新加载磁盘版本」会放弃当前修改。
- **测试和运行**时，发送通知或上传前会再次确认。外部程序联动由 CLI 在监视时执行。点击「启动 CLI」会打开独立控制台，关闭 GUI 后监视仍会继续。在控制台按 `Ctrl+C` 可停止监视。

### 下载与更新

从发布页下载所需组件。要从 GUI 启动 CLI，请将带工具名和版本号的文件分别改名为 `2RPM-GUI.exe` 和 `2RPM.exe`，放在同一目录。使用新版组件标识的两份程序须属于 2RPM、组件类型正确且架构相同，允许构建工具、版本和提交不同。旧版四字段标识仍要求完全匹配。

「设置」可检查更新并打开发布页。当前发行配置关闭了自动安装，需手动下载更新。

### 从源码启动 GUI

在仓库根目录激活 Python 虚拟环境，安装 Node.js 后执行以下命令。

```powershell
python -m pip install -r requirements-webgui.txt
npm --prefix frontend ci
npm --prefix frontend run build
python .\2RPM_gui.py
```

修改前端后需重新构建静态资源并重启窗口。

### 构建与验证

`.github/workflows/build.yml` 调用 `build-webgui.yml`。自动构建以上一次发布为基线，检测 `modules/webgui/`、`frontend/` 和 `2RPM_gui.py`。没有基线或手动运行时会直接构建。若仅修改共享模块、依赖或打包脚本，请手动触发 GUI 构建。

PyInstaller 和 Nuitka 分别构建 GUI。单独手动运行 GUI 工作流时需提供完整版本号，只上传构建产物。正式发布由版本标签触发。`unit_test.yml` 独立执行 Python 测试、前端类型检查和单元测试。桌面验收需要交互式 Windows 桌面，并向 `tests/webgui_desktop` 显式提供新旧 EXE 和管道探针。

---

## 从源码运行

```powershell
git clone https://github.com/NEANC/2RPM.git
cd 2RPM
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

---

## License

[WTFPL](./LICENSE)
