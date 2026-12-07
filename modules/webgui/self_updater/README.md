# 自更新包（self_updater）

`modules/webgui/self_updater/` 是 2RPM GUI 的自更新实现，覆盖发布候选拉取、受检下载、安装事务与 PowerShell Helper 脚本生成。更新流程由 `modules/webgui/session.py` 持有 `SelfUpdater` 并驱动，本包不包含入口、CLI 解析或调度器。

## 文件结构

```
self_updater/
├── __init__.py        # 包入口，导出 SelfUpdater 与常用工具函数
├── self_config.py     # 安装模型 InstallMember/InstallPlan 与事务常量
├── self_utils.py      # 版本比较、SHA256、候选副本校验、打包检测
├── catalog.py         # 发布候选拉取与筛选（Candidate、fetch_releases、find_updates）
├── self_updater.py    # 更新状态机 SelfUpdater 与事件类型
├── install.py         # 安装事务：准备、启动、等待、巡检与独立恢复
├── ps1_fragments.py   # PowerShell Helper 片段与整脚本生成
└── README.md
```

## 依赖

- `modules/webgui/download`：提供 `download_file`、`DownloadManager` 与 `DownloadError`，负责实际传输与进度回调。
- `modules/webgui/build_identity`：读取候选文件内嵌的构建身份，用于校验。
- `requests`：拉取 GitHub 发布目录。
- 安装阶段需要 Windows 自带的 PowerShell 5.1。

## 发布候选（catalog）

`catalog.py` 只负责拉取并筛选候选，不下载文件。

- `Candidate`：冻结数据类，字段为 `component`、`version`、`tool`、`architecture`、`release_id`、`asset_id`、`asset_name`、`url`、`size`、`sha256`（不含 `sha256:` 前缀）、`prerelease`。
- `fetch_releases(session=None)`：按每页 100 条分页拉取 `RELEASES_URL` 的全部发布；任一页请求或解析失败抛出 `UpdateCatalogError`，不回退到 latest。
- `find_updates(releases, local_versions, allow_prerelease)`：按本地版本、冻结工具与架构为每个组件选出最新的受检资产。
- 相关常量：`RELEASES_URL`、`RELEASES_PER_PAGE`、`REQUEST_TIMEOUT`、`USER_AGENT`、`COMPONENTS`、`TAG_PREFIXES`、`KNOWN_TOOLS`、`KNOWN_ARCHITECTURES`、`VERSION_PATTERN`、`DIGEST_PATTERN`。

## 更新状态机（self_updater）

`SelfUpdater` 是更新状态机。检查与下载各使用一个后台线程，线程只计算结果并通过 `post_event` 投递事件；状态只在调度器消费者线程读写，事件按 `generation` 与 `plan_id` 过滤，过期事件丢弃。

相位常量：

| 常量 | 值 |
| ---- | ---- |
| `PHASE_IDLE` | `idle` |
| `PHASE_CHECKING` | `checking` |
| `PHASE_AVAILABLE` | `available` |
| `PHASE_CONFIRMING` | `confirming` |
| `PHASE_REVALIDATING` | `revalidating` |
| `PHASE_DOWNLOADING` | `downloading` |
| `PHASE_VERIFYING` | `verifying` |
| `PHASE_READY` | `ready` |
| `PHASE_INSTALLING` | `installing` |
| `PHASE_INSTALLED` | `installed` |
| `PHASE_CANCELLING` | `cancelling` |
| `PHASE_CANCELLED` | `cancelled` |
| `PHASE_FAILED` | `failed` |

公共成员：

| 成员 | 说明 |
| ---- | ---- |
| `state()` | 返回 `generation`、`plan_id`、`phase`、`components`、`confirmation`、`cancellable`、`error`、`progress`、`recovery` 的独立副本。 |
| `check(payload)` | 开始一次检查更新；`payload` 必须为空。 |
| `prepare(payload)` | 按 `generation`、`components`、`restart_gui` 生成确认摘要与计划标识。 |
| `confirm(payload)` | 复核候选一致后开始逐组件下载。 |
| `cancel(payload)` | 在交接安装前取消当前计划。 |
| `invalidate(reason_code=None)` | 使当前检查与计划失效，旧事件因代次不符被丢弃。 |
| `mark_handed_off()` | 标记计划已交给安装阶段，此后取消一律拒绝。 |
| `mark_installing()` | 标记安装已启动，关闭取消入口并释放下载成员。 |
| `begin_recovery(transaction_id)` | 记录已受理的独立恢复事务。 |
| `fail_install(code)` | 记录安装失败并清理下载成员与临时目录。 |
| `selected_components()` | 返回本次计划选中的组件元组。 |
| `restart_gui` | 属性，返回计划是否要求重新启动界面。 |
| `downloaded_members()` | 返回下载完成的 `(Candidate, Path)` 序列，按计划顺序排列。 |
| `apply_event(event)` | 应用后台事件；代次或计划不匹配时丢弃。 |
| `allow_prerelease` | 属性，控制检查时是否接受预发布候选。 |

事件类型以 `UpdateEvent` 为基类：`UpdateChecked`、`UpdateCheckFailed`、`UpdateProgress`、`UpdateRevalidated`、`UpdateRevalidationFailed`、`UpdateDownloadFinished`、`UpdateDownloadFailed`、`UpdateDownloadCancelled`、`UpdateInstallFinished`、`UpdateRecoveryFinished`。

`ERROR_MESSAGES` 提供稳定错误码到中文提示的映射，例如 `source_mode`、`check_failed`、`candidates_changed`、`download_failed`、`install_failed`、`install_disabled`。

## 安装事务（install）

`install.py` 负责生成并校验 Helper、在安装卷事务目录暂存候选并驱动安装。`PRODUCTION_INSTALL_ENABLED` 默认为 `False`，生产安装保持关闭。

事务目录布局为 `<install_root>/.2rpm-update/<plan_id>/`，包含 `plan.json`、`plan.sha256`、`state.ini`、`update_helper.ps1`、`install.lock` 以及按组件命名的备份与暂存文件。

公共 API：

| 成员 | 说明 |
| ---- | ---- |
| `prepare_install(inputs, *, restart_gui, config_path)` | 校验输入并在安装卷事务目录生成冻结计划，不修改目标文件。 |
| `start_install(plan)` | 重读并校验事务后以 PowerShell 5.1 启动 Install 模式 Helper，返回未等待的进程。 |
| `wait_for_ready(install_root, plan_id, *, timeout=30.0, interval=0.05, process=None)` | 等待事务进入可替换阶段。 |
| `wait_for_terminal(install_root, plan_id, *, process=None, timeout=300.0, interval=0.05)` | 等待事务终态。 |
| `discard_transaction(install_root, plan_id)` | 丢弃未提交的事务目录。 |
| `inspect_installation(root)` | 只读扫描遗留事务，返回 `clear`、`active`、`recoverable` 或 `blocked`。 |
| `request_recovery(root, transaction_id)` | 确认可恢复后启动独立 Recover Helper。 |

相关常量：`PRODUCTION_INSTALL_ENABLED`、`GUI_WAIT_SECONDS`、`TRANSACTION_DIR_NAME`、`HELPER_NAME`、`PLAN_NAME`、`PLAN_DIGEST_NAME`、`STATE_NAME`、`SCHEMA`、`STABLE_NAMES`、`COMPONENT_ORDER`。数据模型 `InstallMember`、`InstallPlan` 定义在 `self_config.py`，失败统一抛出 `UpdateInstallError`。

## Helper 生成（ps1_fragments）

`ps1_fragments.py` 是本包唯一的 PowerShell 脚本源码生成机制。Helper 在内存中生成，`render_install_helper()` 返回 UTF-8 BOM 开头、仅含 CRLF 换行的字节；生成结果写入事务目录后随计划摘要一并复核。仓库不再提供静态 Helper 脚本，代码也不读取任何静态模板路径。

片段函数：

| 函数 | 说明 |
| ---- | ---- |
| `generate_common_base_functions_ps1()` | 通用基础函数。 |
| `generate_common_state_functions_ps1()` | 事务状态读写函数。 |
| `generate_move_with_retry_ps1()` | 带重试的文件移动。 |
| `generate_helper_argument_functions_ps1()` | 命令行参数编码。 |
| `generate_sha256_function_ps1()` | SHA256 计算及多路径回退。 |
| `generate_install_helper_prelude_ps1()` | Helper 前导段。 |
| `generate_install_state_functions_ps1()` | 安装状态持久化。 |
| `generate_install_transaction_functions_ps1()` | 安装事务操作。 |
| `generate_install_flow_functions_ps1()` | 安装主流程。 |
| `generate_recovery_flow_functions_ps1()` | 恢复主流程。 |
| `generate_install_helper_entry_ps1()` | Helper 入口与参数解析。 |
| `generate_install_helper_ps1()` | 拼接完整 Helper 文本。 |
| `render_install_helper()` | 输出带 BOM 与 CRLF 的 Helper 字节。 |

## 工具函数（self_utils）

| 函数 | 说明 |
| ---- | ---- |
| `calculate_sha256(file_path)` | 计算文件 SHA256。 |
| `validate_candidate_file(candidate, path)` | 校验暂存副本的大小、摘要与内嵌构建身份；候选信任校验的唯一实现，失败时删除该暂存副本。 |
| `detect_package_type()` | 检测运行环境（Nuitka / PyInstaller / 源码）。 |
| `version_to_tuple(v)` | `"v1.2.3"` → `(1, 2, 3)`。 |
| `prerelease_weight(v)` | 返回预发布权重：alpha < beta < rc。 |
| `is_prerelease(v)` | 是否为 alpha / beta / rc 版本。 |
| `is_build_tag(v)` | 是否为构建版本。 |
| `version_newer_than(current, latest)` | `latest` 是否比 `current` 新。 |
| `get_exe_path()` | 获取当前 exe 或脚本路径。 |

## 注意事项

1. 仅支持 Windows，安装阶段依赖 PowerShell 5.1。
2. 安装与恢复只在 `.2rpm-update` 事务目录内暂存与切换，不直接写入真实安装目录之外的路径。
3. 候选下载统一走 `modules/webgui/download`，本包只通过 `download_file` 与 `validate_candidate_file` 组合完成传输与校验。
