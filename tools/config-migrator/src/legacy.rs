//! v3 时间及推送通道换算，v4 早期布局归一化。
use super::{has, section};
use serde_json::{Value, json};
use std::path::Path;

/// 只转移存在的键，不为缺省值补入示例程序或密钥。
fn select(data: &Value, keys: &[(&str, &str)]) -> Value {
    Value::Object(
        keys.iter()
            .filter_map(|&(old, new)| data.get(old).map(|v| (new.to_owned(), v.clone())))
            .collect(),
    )
}

/// v3 裸数值以毫秒计，移动小数点避免浮点舍入。
fn duration(text: &str, force_ms: bool) -> Option<String> {
    let text = text.trim().to_ascii_lowercase();
    let number = text.strip_suffix("ms").map(str::trim).unwrap_or(&text);
    let unit = number.strip_suffix(['s', 'm', 'h']);
    let digits = unit.unwrap_or(number);
    let unsigned = digits.strip_prefix(['+', '-']).unwrap_or(digits);
    let (integer, fraction) = unsigned.split_once('.').unwrap_or((unsigned, ""));
    if (integer.is_empty() && fraction.is_empty())
        || !integer
            .bytes()
            .chain(fraction.bytes())
            .all(|b| b.is_ascii_digit())
    {
        return None;
    }
    if unit.is_some() {
        return (!force_ms && number == text).then_some(text);
    }
    let whole = format!("000{integer}");
    let (s, ms) = whole.split_at(whole.len() - 3);
    let s = s.trim_start_matches('0');
    let s = if s.is_empty() { "0" } else { s };
    let tail = format!("{ms}{fraction}");
    let tail = tail.trim_end_matches('0');
    let sign = if digits.starts_with('-') { "-" } else { "" };
    let dot = if tail.is_empty() { "" } else { "." };
    Some(format!("{sign}{s}{dot}{tail}s"))
}

/// 旧版存在两套时间字段时，优先采用 _ms 原始值。
fn copy_time(
    src: &Value,
    old: &str,
    dest: &mut Value,
    new: &str,
    notes: &mut Vec<String>,
) -> Result<(), String> {
    let key = format!("{old}_ms");
    let (value, key, ms) = if let Some(value) = src.get(&key) {
        if src.get(old).is_some() {
            notes.push(format!("{old} 有两套数值，按 v3 原规则采用 {key}。"));
        }
        (value, key.as_str(), true)
    } else if let Some(value) = src.get(old) {
        (value, old, false)
    } else {
        return Ok(());
    };
    let raw = match value {
        Value::String(s) => s.clone(),
        _ => value.to_string(),
    };
    dest[new] = Value::String(
        duration(&raw, ms).ok_or_else(|| format!("{key} 的时间格式无效，请核对数值和单位。"))?,
    );
    Ok(())
}

/// 保留旧通道的参数顺序，早期双通道设置只迁移启用的一项。
fn channels(settings: &Value, notes: &mut Vec<String>) -> Result<Value, String> {
    let channel = &settings["push_channel"];
    let early = has(settings, &["choose", "serverchan_key", "push_channel_key"]);
    if settings.get("channels").is_some() || (early && (channel.is_object() || channel.is_array()))
    {
        return Err("新旧推送通道写法混用，请核对 push_channel_settings。".into());
    }
    if !early {
        return Ok(match channel {
            Value::Null => json!([]),
            Value::String(s) if s.is_empty() => json!([]),
            Value::Object(map) if map.is_empty() => json!([]),
            Value::Object(_) => json!([channel]),
            _ => channel.clone(),
        });
    }
    let choice = settings
        .get("choose")
        .map_or(Some("ServerChan"), Value::as_str)
        .unwrap_or_default();
    let (provider, key) = match choice.trim().to_ascii_lowercase().as_str() {
        "serverchan" => ("serverchan".to_owned(), &settings["serverchan_key"]),
        "onepush" => (
            channel.as_str().unwrap_or("").trim().to_ascii_lowercase(),
            &settings["push_channel_key"],
        ),
        _ => return Err("请先在 push_channel_settings.choose 中确定使用哪个推送通道。".into()),
    };
    if key.is_null() || key == "" {
        notes.push("所选推送通道没有密钥，副本中推送关闭。".into());
        return Ok(json!([]));
    }
    let field = match provider.as_str() {
        "" => return Err("OnePush 缺少 push_channel 通道名。".into()),
        "serverchan" => "sckey",
        "serverchanturbo" => "sctkey",
        "pushdeer" => "pushkey",
        "dingtalk" | "pushplus" => "token",
        "lark" | "discord" => "webhook",
        "wpush" => "apikey",
        _ => "key",
    };
    Ok(json!([{"provider":provider,(field):key}]))
}

/// 先映射到 v4 过渡布局，后续复用相同的目标选择逻辑。
pub(super) fn v3(data: &Value, notes: &mut Vec<String>) -> Result<Value, String> {
    let monitor = section(data, "monitor_settings")?;
    let wait = section(data, "wait_process_settings")?;
    let task = section(data, "task_monitor_settings")?;
    let actions = section(data, "external_program_settings")?;
    let push = section(data, "push_settings")?;
    let retry = section(push, "push_error_retry")?;
    let log = section(data, "log_settings")?;
    let mode = monitor
        .get("monitor_mode")
        .map_or(Some("psutil"), Value::as_str);
    if !matches!(mode, Some("psutil" | "task_scheduler")) {
        return Err("v3 monitor_mode 只能为 psutil 或 task_scheduler。".into());
    }
    let mut common = select(actions, &[("timeout_count_threshold", "timeout_threshold")]);
    for (src, old, new) in [
        (monitor, "timeout_warning_interval", "timeout_interval"),
        (monitor, "monitor_loop_interval", "loop_interval"),
        (wait, "max_wait_time", "max_wait"),
        (wait, "wait_process_check_interval", "check_interval"),
    ] {
        copy_time(src, old, &mut common, new, notes)?;
    }
    let mut retries = select(retry, &[("max_retry_count", "max_count")]);
    copy_time(retry, "retry_interval", &mut retries, "interval", notes)?;
    let templates = select(
        section(push, "push_templates")?,
        &[
            ("process_end_notification", "on_end"),
            ("process_timeout_warning", "on_timeout"),
            ("process_wait_timeout_warning", "on_wait_timeout"),
            ("external_program_execution_notification", "on_external"),
        ],
    );
    let channels = channels(section(push, "push_channel_settings")?, notes)?;
    let unsupported = ["enable_log_file", "log_level", "log_filename"]
        .into_iter()
        .filter(|k| log.get(*k).is_some())
        .collect::<Vec<_>>();
    if !unsupported.is_empty() {
        notes.push(format!(
            "v5 不支持 {}，日志按 v5 规则记录。",
            unsupported.join("、")
        ));
    }
    let external = select(
        actions,
        &[
            ("external_program_path", "on_end"),
            ("another_external_program_path", "on_timeout"),
            ("external_program_on_wait_timeout_path", "on_wait_timeout"),
        ],
    );
    let logs = select(
        log,
        &[
            ("log_directory", "log_directory"),
            ("max_log_files", "max_log_files"),
            ("log_retention_days", "retention_days"),
        ],
    );
    Ok(json!({
        "monitor":{"mode":mode,"common":common,"process_name":monitor["process_name"],"task_scheduler":select(task,&[("task_name","task_name"),("lookback_minutes","lookback_minutes")])},
        "push":{"templates":templates,"push_channel_settings":{"channels":channels},"retry":retries},
        "external":external,"log":logs
    }))
}

/// 嵌套布局覆盖同名旧键，空值不会回退到备用字段。
fn overlay(mut old: Value, new: &Value) -> Value {
    if let Some(fields) = new.as_object() {
        for (key, value) in fields {
            old[key] = value.clone();
        }
    }
    old
}

/// 将明确的程序相对路径补齐前缀，任务名缺少完整路径时拒绝猜测。
fn target(key: &str, value: &Value) -> Result<String, String> {
    let Some(text) = value.as_str().map(str::trim).filter(|s| !s.is_empty()) else {
        return Err(format!("当前模式缺少有效的 {key}，请先填写监视目标。"));
    };
    let value = text.replace('/', "\\");
    let rooted = value.starts_with('\\') && !value.starts_with("\\\\");
    if key == "task_name" {
        if !rooted {
            return Err(r"请将 task_name 写为完整任务路径，例如 \分组\任务 或 \任务。".into());
        }
    } else if rooted {
        return Err(format!(
            "{key} 只有根目录，没有盘符，请填写正确的程序路径。"
        ));
    } else if (key == "path" || value.contains('\\'))
        && !Path::new(&value).is_absolute()
        && !value.starts_with(".\\")
        && !value.starts_with("..\\")
        && value.as_bytes().get(1) != Some(&b':')
    {
        return Ok(format!(".\\{value}"));
    }
    Ok(value)
}

/// 合并早期平铺和嵌套监视字段，仅启用当前模式的目标及启动参数。
pub(super) fn monitor(data: &mut Value, notes: &mut Vec<String>) -> Result<(), String> {
    let m = section(data, "monitor")?;
    let wait = section(data, "wait")?;
    let mut common = select(
        m,
        &[
            ("timeout_interval", "timeout_interval"),
            ("loop_interval", "loop_interval"),
        ],
    );
    common = overlay(
        common,
        &select(
            wait,
            &[
                ("max_wait", "max_wait"),
                ("check_interval", "check_interval"),
            ],
        ),
    );
    if let Some(threshold) = section(data, "external")?.get("timeout_threshold") {
        common["timeout_threshold"] = threshold.clone();
    }
    common = overlay(common, section(m, "common")?);
    let task = overlay(
        section(data, "task")?.clone(),
        section(m, "task_scheduler")?,
    );
    let launch = overlay(section(data, "launch")?.clone(), section(m, "launch")?);
    let process = section(m, "psutil")?
        .get("process_name")
        .unwrap_or(&m["process_name"]);
    let mode = m
        .get("mode")
        .or_else(|| m.get("monitor_mode"))
        .map_or(Some("psutil"), Value::as_str);
    let (key, raw) = match mode {
        Some("psutil") => ("process_name", process),
        Some("task_scheduler") => ("task_name", &task["task_name"]),
        Some("launch") => match launch.get("type").map_or(Some("program"), Value::as_str) {
            Some("program") => ("path", &launch["path"]),
            Some("task") => ("task_name", &launch["task_name"]),
            _ => return Err("launch.type 必须是 program 或 task。".into()),
        },
        _ => return Err("无法识别监视 mode，请核对旧版的监视模式。".into()),
    };
    let value = target(key, raw)?;
    let mut result = json!({"mode":if mode==Some("launch"){"launch"}else{"watch"},"target":value,"common":common});
    if let Some(minutes) = task.get("lookback_minutes") {
        result["watch"] = json!({"lookback_minutes":minutes});
    }
    if key == "path" {
        result["launch"] = select(&launch, &[("args", "args"), ("cwd", "cwd")]);
    }
    if [
        process,
        &task["task_name"],
        &launch["path"],
        &launch["task_name"],
    ]
    .iter()
    .any(|v| {
        *v != raw
            && v.as_str().is_some_and(|s| {
                !matches!(
                    s,
                    "" | "notepad.exe" | r"\Custom\MyTask" | r"C:\path\to\target.exe"
                )
            })
    }) {
        notes.push("v5 每份配置只使用一个目标，其余模式的备用目标保留在原文件中。".into());
    }
    for key in ["task", "launch", "wait"] {
        data.as_object_mut().unwrap().shift_remove(key);
    }
    if let Some(ext) = data.get_mut("external").and_then(Value::as_object_mut) {
        ext.shift_remove("timeout_threshold");
    }
    data["monitor"] = result;
    Ok(())
}
