"""将本机 2RPM v3、v4 的 YAML 配置另存为经过 v5.0.0 检查的副本。"""
from decimal import Decimal
from io import StringIO
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile

from ruamel.yaml import YAML
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import walk_tree

# 直接复用 2RPM v4 (6aecb46) 的截图目标、图床令牌兼容语法。
from yaml_scalar_compat import ScalarSyntaxError, normalize_config_scalars

CHECKER = Path(__file__).resolve().parent / "validator" / "2RPM.exe"
EXAMPLES = {
    "on_end": r"C:\path\to\your\script.bat",
    "on_timeout": r"C:\path\to\another_script.bat",
    "on_wait_timeout": r"C:\path\to\wait_timeout_script.bat",
}


class MigrationError(Exception):
    """仅携带可以公开展示的诊断，不回显 YAML 值。"""


def section(data, key):
    """缺失的小节沿用缺省配置，格式错误不当作空配置处理。"""
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise MigrationError(f"{key} 必须是 YAML 映射。")
    return value


def rename(data, fields):
    """只转移实际填写的值，保留 false、0、空字符串和 null。"""
    return {new: data[old] for old, new in fields.items() if old in data}


def legacy_time(source, old, dest, new, notes):
    """v3 裸时间和旧 _ms 字段为毫秒，换算为十进制秒。"""
    key = old + "_ms" if old + "_ms" in source else old
    if key != old and old in source:
        notes.append(f"{old} 有两套数值，按 v3 原规则采用 {key}。")
    if key not in source:
        return
    text = str(source[key]).strip().lower()
    number = text.removesuffix("ms").strip()
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", number):
        seconds = format(Decimal(number) / 1000, "f")
        text = (seconds.rstrip("0").rstrip(".") if "." in seconds else seconds) + "s"
    elif key.endswith("_ms") or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)[hms]", text):
        raise MigrationError(f"{key} 的时间格式无效，请核对数值和单位。")
    dest[new] = text


def v3_channels(settings, notes):
    """早期 v3 仅选择一个通道，后期的简写和多通道由 v5 原生解析。"""
    channel = settings.get("push_channel")
    early = settings.keys() & {"choose", "serverchan_key", "push_channel_key"}
    if "channels" in settings or (early and isinstance(channel, (dict, list))):
        raise MigrationError("新旧推送通道写法混用，请先确认 push_channel_settings 下的有效通道。")
    if not early:
        if channel in (None, "", {}):
            return []
        if isinstance(channel, dict):
            return [channel]
        return channel
    choice = str(settings.get("choose", "ServerChan")).strip().lower()
    if choice == "serverchan":
        provider, key = "serverchan", settings.get("serverchan_key")
    elif choice == "onepush":
        provider, key = str(channel or "").strip().lower(), settings.get("push_channel_key")
    else:
        raise MigrationError("请先在 push_channel_settings.choose 中确定使用哪个推送通道。")
    if not key:
        notes.append("所选推送通道没有密钥，副本中推送关闭。")
        return []
    if not provider:
        raise MigrationError("OnePush 缺少 push_channel 通道名。")
    field = {"serverchan": "sckey", "serverchanturbo": "sctkey", "pushdeer": "pushkey",
             "dingtalk": "token", "pushplus": "token", "lark": "webhook",
             "discord": "webhook", "wpush": "apikey"}.get(provider, "key")
    return [{"provider": provider, field: key}]


def v3_layout(data, notes):
    """将 v3 映射到 v4 监视结构，共用同一套目标选择规则。"""
    monitor = section(data, "monitor_settings")
    wait = section(data, "wait_process_settings")
    task = section(data, "task_monitor_settings")
    actions = section(data, "external_program_settings")
    push = section(data, "push_settings")
    retry = section(push, "push_error_retry")
    log = section(data, "log_settings")
    mode = monitor.get("monitor_mode", "psutil")
    if mode not in ("psutil", "task_scheduler"):
        raise MigrationError("v3 monitor_mode 只能为 psutil 或 task_scheduler。")
    common = rename(actions, {"timeout_count_threshold": "timeout_threshold"})
    legacy_time(monitor, "timeout_warning_interval", common, "timeout_interval", notes)
    legacy_time(monitor, "monitor_loop_interval", common, "loop_interval", notes)
    legacy_time(wait, "max_wait_time", common, "max_wait", notes)
    legacy_time(wait, "wait_process_check_interval", common, "check_interval", notes)
    retries = rename(retry, {"max_retry_count": "max_count"})
    legacy_time(retry, "retry_interval", retries, "interval", notes)
    templates = rename(section(push, "push_templates"), {
        "process_end_notification": "on_end",
        "process_timeout_warning": "on_timeout",
        "process_wait_timeout_warning": "on_wait_timeout",
        "external_program_execution_notification": "on_external",
    })
    channels = v3_channels(section(push, "push_channel_settings"), notes)
    unsupported = [k for k in ("enable_log_file", "log_level", "log_filename") if k in log]
    if unsupported:
        notes.append("v5 不支持 " + "、".join(unsupported) + "，日志按 v5 规则记录。")
    return {
        "monitor": {"mode": mode, "common": common, "process_name": monitor.get("process_name")},
        "task": task,
        "push": {"templates": templates, "push_channel_settings": {"channels": channels},
                 "retry": retries},
        "external": rename(actions, {"external_program_path": "on_end",
                                    "another_external_program_path": "on_timeout",
                                    "external_program_on_wait_timeout_path": "on_wait_timeout"}),
        "log": rename(log, {"log_directory": "log_directory", "max_log_files": "max_log_files",
                            "log_retention_days": "retention_days"}),
    }


def active_target(mode, process, task, launch):
    """只取旧版正在使用的目标，防止把示例进程、任务或程序误设为活动目标。"""
    if mode == "psutil":
        key, value = "process_name", process
    elif mode == "task_scheduler":
        key, value = "task_name", task.get("task_name")
    elif mode == "launch":
        kind = launch.get("type", "program")
        if kind not in ("program", "task"):
            raise MigrationError("launch.type 必须是 program 或 task。")
        key = "path" if kind == "program" else "task_name"
        value = launch.get(key)
    else:
        raise MigrationError("无法识别监视 mode，请核对旧版的监视模式。")
    if not isinstance(value, str) or not value.strip():
        raise MigrationError(f"当前模式缺少有效的 {key}，请先填写监视目标。")
    value = value.strip().replace("/", "\\")
    if key == "task_name":
        if not value.startswith("\\") or value.startswith("\\\\"):
            raise MigrationError(r"请将 task_name 写为完整任务路径，例如 \分组\任务 或 \任务。")
    elif value.startswith("\\") and not value.startswith("\\\\"):
        raise MigrationError(f"{key} 只有根目录，没有盘符，请填写正确的程序路径。")
    elif (key == "path" or "\\" in value) and not Path(value).anchor and not value.startswith((".\\", "..\\")):
        value = ".\\" + value
    return value


def old_monitor(data, notes):
    """合并 v4 早期平铺键和测试版嵌套键，沿用旧版嵌套键优先规则。"""
    monitor = section(data, "monitor")
    common = rename(monitor, {"timeout_interval": "timeout_interval", "loop_interval": "loop_interval"})
    common.update(rename(section(data, "wait"), {"max_wait": "max_wait", "check_interval": "check_interval"}))
    external = section(data, "external")
    if "timeout_threshold" in external:
        common["timeout_threshold"] = external.pop("timeout_threshold")
    common.update(section(monitor, "common"))
    task = section(data, "task") | section(monitor, "task_scheduler")
    launch = section(data, "launch") | section(monitor, "launch")
    mode = monitor.get("mode", monitor.get("monitor_mode", "psutil"))
    process = section(monitor, "psutil").get("process_name", monitor.get("process_name"))
    target = active_target(mode, process, task, launch)
    result = {"mode": "launch" if mode == "launch" else "watch", "target": target, "common": common}
    if "lookback_minutes" in task:
        result["watch"] = {"lookback_minutes": task["lookback_minutes"]}
    if mode == "launch" and launch.get("type", "program") == "program":
        result["launch"] = rename(launch, {"args": "args", "cwd": "cwd"})
    if any(x and x not in (target, "notepad.exe", r"\Custom\MyTask", r"C:\path\to\target.exe")
           for x in [process, task.get("task_name"), launch.get("path"), launch.get("task_name")]):
        notes.append("v5 每份配置只使用一个目标，其余模式的备用目标保留在原文件中。")
    for key in ("task", "launch", "wait"):
        data.pop(key, None)
    data["monitor"] = result


def transform(text, notes):
    """识别历史布局，兼容 v5 的文档尽量保持原文。"""
    normalized = normalize_config_scalars(text)
    data = YAML(typ="safe", pure=True).load(normalized)
    if not isinstance(data, dict) or not data.keys() & {"monitor", "monitor_settings"}:
        raise MigrationError("未识别到 2RPM v3 或 v4 配置。")
    old_keys = {"monitor_settings", "push_settings", "log_settings", "wait_process_settings",
                "external_program_settings", "task_monitor_settings"}
    if data.keys() & old_keys and data.keys() & {"monitor", "push", "external", "log", "wait", "task", "launch"}:
        raise MigrationError("混用了 v3 与 v4 的配置块，请先确认要保留的设置。")
    if "monitor_settings" in data:
        if data.keys() - old_keys:
            notes.append("有无法识别的旧版配置块，仅保留在原文件中。")
        data = v3_layout(data, notes)
    monitor = section(data, "monitor")
    modern = "target" in monitor
    if modern:
        if (data.keys() & {"task", "wait", "launch"}
                or monitor.keys() & {"monitor_mode", "psutil", "process_name", "task_scheduler",
                                     "timeout_interval", "loop_interval"}
                or section(monitor, "launch").keys() & {"path", "task_name", "type"}
                or "timeout_threshold" in section(data, "external")):
            raise MigrationError("混用了 monitor.target 和旧监视字段，请先核对使用的目标。")
    else:
        old_monitor(data, notes)

    external = section(data, "external")
    examples = [k for k, path in EXAMPLES.items() if external.get(k) == path]
    if examples:
        notes.append("已清空旧版自带的外部程序示例路径，涉及 " + "、".join(examples) + "。")
    channels = section(section(data, "push"), "push_channel_settings").get("channels")
    if isinstance(channels, list) and any(isinstance(row, dict) and
            any(value in ("xxx", "SCTxxxx") for value in row.values()) for row in channels):
        notes.append("推送通道中保留了旧版示例值，使用前请填写或删除这些通道。")
    if modern and not examples and channels != {}:
        return normalized
    out = StringIO()
    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 110
    if modern:
        # 通过安全解析后，尽量保留现有注释和引号。
        yaml.preserve_quotes = True
        data = yaml.load(normalized)
    else:
        walk_tree(data)
    if channels == {}:
        data["push"]["push_channel_settings"]["channels"] = []
    for key in examples:
        data["external"][key] = ""
    yaml.dump(data, out)
    return out.getvalue()


def diagnostic(error):
    """按固定规则展示 v5 错误，避免透出模板变量、目标路径或密钥。"""
    match = re.search(r"第 (\d+) 个推送通道", error)
    if match:
        return f"第 {match[1]} 个推送通道不受支持或参数不全，请核对通道和必填项。"
    for event in ("on_wait_timeout", "on_timeout", "on_end", "on_external"):
        if event in error:
            return f"请核对 {event} 的配置、模板变量和开关。"
    for keyword, message in [
        ("目标文件不存在", "启动目标不存在，请核对路径。相对路径以配置目录为准。"),
        ("monitor.mode", "monitor.mode 只能是 watch 或 launch。"),
        ("launch", "请检查启动目标、参数 args 和工作目录 cwd。"),
        ("目标", "请检查监视目标的路径和扩展名。"),
        ("任务路径", "请检查计划任务的完整路径。"),
        ("monitor.target", "请检查 monitor.target 是否为非空文本。"),
        ("YAML", "请检查 YAML 语法、缩进和引号。"),
        ("通道", "请检查推送通道的格式、类型和参数。"),
        ("密钥", "请检查推送通道的密钥格式。"),
        ("SMTP", "请检查 SMTP 通道的端口及 SSL 设置。"),
        ("重试", "请检查 push.retry 的重试间隔与次数。"),
        ("模板", "请检查通知模板及变量。"),
        ("图床", "请检查截图图床配置和令牌格式。"),
        ("截图", "请检查截图目标、图床和保留设置。"),
        ("screenshot", "请检查 push.screenshot 的截图设置。"),
        ("时间", "请检查时间值和单位。"),
    ]:
        if keyword in error:
            return message
    for key in ("loop_interval", "check_interval", "max_wait", "timeout_interval", "timeout_threshold",
                "lookback_minutes", "max_log_files", "retention_days", "max_count", "max_days"):
        if key in error:
            return f"请核对 {key} 的数值。"
    return "请检查目标、通知和截图设置是否兼容 v5。"


def check(path):
    """调用随附正式版的只读入口，绝不启动监视或发送通知。"""
    try:
        result = subprocess.run([str(CHECKER), "--check", "-c", str(path)], cwd=CHECKER.parent,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=30,
                                stdin=subprocess.DEVNULL, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        raise MigrationError("无法运行内置的 v5.0.0 校验程序，未生成副本。") from None
    if result.returncode:
        raise MigrationError("v5 校验未通过。" + diagnostic(result.stderr.decode("utf-8", "replace")))


def migrate(source):
    """在原目录校验临时副本，Windows 重命名拒绝覆盖并发创建的目标。"""
    source = Path(source).absolute()
    if source.suffix.lower() not in (".yaml", ".yml"):
        raise MigrationError("请选取 .yaml 或 .yml 配置文件。")
    dest = source.with_suffix(".v5.yaml")
    notes = []
    try:
        if dest.exists():
            raise FileExistsError
        text = source.read_bytes().decode("utf-8-sig")
        output = transform(text, notes)
        with NamedTemporaryFile(dir=source.parent, prefix=".2rpm-", suffix=".yaml",
                                delete_on_close=False) as tmp:
            path = Path(tmp.name)
            tmp.write(output.encode("utf-8"))
            tmp.close()
            check(path)
            path.rename(dest)
        return dest, notes
    except FileExistsError:
        raise MigrationError("同名 .v5.yaml 已存在，未覆盖。请先移走已有副本。") from None
    except UnicodeError:
        raise MigrationError("配置文件需使用 UTF-8 编码。") from None
    except (YAMLError, ScalarSyntaxError) as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark else getattr(exc, "line", None)
        location = f"第 {line} 行附近" if line else ""
        reason = "存在重复字段" if isinstance(exc, DuplicateKeyError) else "格式错误，请检查缩进、引号和字段"
        raise MigrationError("YAML " + location + reason + "。") from None
    except OSError:
        raise MigrationError("读写失败，请检查文件、目录写入权限和磁盘空间。") from None
