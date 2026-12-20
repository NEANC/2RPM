//! 只把本次事件所需的通知参数交给内嵌模块，监视及截图始终由 Rust 负责。

use crate::embedded::invoke;
use serde_json::{Value, json};
use std::sync::OnceLock;

const CHANNELS: &str = "/push/push_channel_settings/channels";

/// 在宿主进程内缓存静态表单描述，不缓存用户配置或密钥。
pub fn providers() -> &'static Value {
    static CATALOG: OnceLock<Value> = OnceLock::new();
    CATALOG.get_or_init(|| invoke("catalog", &Value::Null).unwrap_or_else(|_| json!([])))
}

/// 读取运行配置中的通道列表，不把其他配置发送给 Python。
fn channels(config: &Value) -> Result<&Value, String> {
    config
        .pointer(CHANNELS)
        .ok_or_else(|| "缺少推送通道配置".into())
}

/// 仅校验本地参数，保留 Python 生成的可展示诊断。
pub fn validate(config: &Value) -> Result<(), String> {
    if let Some(value) = config.pointer("/push/retry/interval") {
        invoke("interval", value)?;
    }
    invoke("validate", channels(config)?).map(|_| ())
}

/// 按旧版顺序分配唯一截图变量，避免保留名触发采集或覆盖普通正文。
pub fn target_names(config: &Value) -> Vec<String> {
    use std::collections::HashSet;
    const RESERVED: &[&str] = &[
        "screenshot",
        "host_name",
        "current_time",
        "short_current_time",
        "process_name",
        "process_pid",
        "process_run_time",
        "process_wait_time",
        "external_program_name",
        "external_program_path",
        "trigger_event",
    ];
    let mut names: Vec<_> = config
        .pointer("/push/screenshot/targets")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .enumerate()
        .map(|(i, item)| match item.get("out") {
            None => format!("screenshot_{}", i + 1),
            Some(value) => value.as_str().unwrap_or_default().to_owned(),
        })
        .collect();
    let declared: HashSet<_> = names.iter().cloned().collect();
    let mut assigned = HashSet::new();
    for (i, name) in names.iter_mut().enumerate() {
        let valid = !name.is_empty()
            && !name.as_bytes()[0].is_ascii_digit()
            && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_');
        if valid && !RESERVED.contains(&name.as_str()) && assigned.insert(name.clone()) {
            continue;
        }
        let start = name
            .strip_prefix("screenshot_")
            .and_then(|digits| digits.parse::<usize>().ok())
            .and_then(|n| n.checked_add(1))
            .unwrap_or(i + 1);
        *name = (start..=usize::MAX)
            .chain(1..)
            .map(|n| format!("screenshot_{n}"))
            .find(|candidate| !declared.contains(candidate) && assigned.insert(candidate.clone()))
            .unwrap();
    }
    names
}

/// 只读预览和正式通知使用相同的变量与模板结构。
fn event_request(config: &Value, event: &str, variables: &Value) -> Result<Value, String> {
    let template = config["push"]["templates"]
        .get(event)
        .ok_or("未配置通知模板")?;
    Ok(json!({"template":template,"variables":variables,"targets":target_names(config)}))
}

/// 在动态采集之前解析引用，识别双花括号及嵌套格式。
pub fn references(template: &Value) -> Result<Vec<String>, String> {
    serde_json::from_value(invoke("references", template)?).map_err(|_| "通知变量列表无效".into())
}

/// 预览不会触发网络或截图。
pub fn preview(config: &Value, event: &str, variables: &Value) -> Result<(String, String), String> {
    let request = event_request(config, event, variables)?;
    serde_json::from_value(invoke("preview", &request)?).map_err(|_| "通知预览结果无效".into())
}

/// GUI 确认后只向内嵌模块提交一次通道列表。
pub fn send_test(channels: &Value) -> Result<Value, String> {
    invoke("send_test", channels)
}

/// 普通变量与采集结果分开传入，防止外部文本被当作可嵌入的图片。
pub fn send(
    config: &Value,
    event: &str,
    variables: &Value,
    screenshots: &Value,
) -> Result<(), String> {
    let mut request = event_request(config, event, variables)?;
    request["screenshots"] = screenshots.clone();
    request["channels"] = channels(config)?.clone();
    request["retry"] = config["push"]["retry"].clone();
    let report = invoke("send", &request)?;
    if report["status"] == "success" {
        return Ok(());
    }
    let failures = report["channels"]
        .as_array()
        .ok_or("通知回执无效")?
        .iter()
        .filter(|row| row["status"] != "success")
        .map(|row| {
            format!(
                "{}：{}",
                row["provider"].as_str().unwrap_or("未知通道"),
                row["reason"].as_str().unwrap_or("无有效回执")
            )
        })
        .collect::<Vec<_>>();
    Err(failures.join("；"))
}
