//! 将旧配置转换成 v5 结构。写入前仍须交给正式版检查。
mod legacy;
pub mod queue;
mod scalars;
#[cfg(test)]
mod tests;

use serde_json::{Value, json};

const CHANNELS: &str = "/push/push_channel_settings/channels";
const EXAMPLES: [(&str, &str); 3] = [
    ("on_end", r"C:\path\to\your\script.bat"),
    ("on_timeout", r"C:\path\to\another_script.bat"),
    ("on_wait_timeout", r"C:\path\to\wait_timeout_script.bat"),
];

/// 错误只报告行号和类别，避免将配置值带入结果窗口。
fn parse(text: &str) -> Result<Value, String> {
    oneyaml::from_str(text).map_err(|error| {
        let line = error
            .location()
            .map(|loc| format!("第 {} 行附近", loc.line()))
            .unwrap_or_default();
        let reason = if error.code() == oneyaml::code::DUPLICATE_KEY {
            "存在重复字段"
        } else {
            "格式错误，请检查缩进、引号和字段"
        };
        format!("YAML {line}{reason}。")
    })
}

/// 缺省节按空映射读取，显式的错误类型必须由用户确认。
fn section<'a>(data: &'a Value, key: &str) -> Result<&'a Value, String> {
    match data.get(key) {
        Some(v) if v.is_object() => Ok(v),
        None => Ok(&Value::Null),
        _ => Err(format!("{key} 必须是 YAML 映射。")),
    }
}

/// 判断字段是否存在，显式空值也参与新旧布局冲突检查。
fn has(data: &Value, keys: &[&str]) -> bool {
    keys.iter().any(|key| data.get(*key).is_some())
}

/// 保持新布局的原文，仅原位修改有差异的节点。
fn patch(text: &str, edits: Vec<Value>) -> Result<String, String> {
    if edits.is_empty() {
        return Ok(text.to_owned());
    }
    let mut doc = oneyaml::Document::parse(text).map_err(|_| "YAML 文档解析失败。")?;
    let patch = oneyaml::Patch::from_json(&Value::Array(edits).to_string())
        .map_err(|_| "无法生成配置变更。")?;
    doc.apply_patch(&patch)
        .map_err(|_| "无法保留原 YAML 格式，请检查别名和合并键。")?;
    Ok(doc.to_string())
}

/// 转换当前使用的监视目标，保留推送、日志和用户自定义动作。
pub fn transform(source: &str) -> Result<(String, Vec<String>), String> {
    let result = convert(source)?;
    Ok((result.yaml, result.notes))
}

/// 解析结果只在 Rust 内使用，窗口单独挑选安全字段。
struct Conversion {
    yaml: String,
    notes: Vec<String>,
    version: &'static str,
    data: Value,
}

/// 预览和正式迁移共用同一个转换入口。
fn convert(source: &str) -> Result<Conversion, String> {
    let text = scalars::normalize(source.trim_start_matches('\u{feff}'));
    let mut data = parse(&text)?;
    let mut notes = vec![];
    if !has(&data, &["monitor", "monitor_settings"]) {
        return Err("未识别到 2RPM v3 或 v4 配置。".into());
    }
    const OLD: &[&str] = &[
        "monitor_settings",
        "push_settings",
        "log_settings",
        "wait_process_settings",
        "external_program_settings",
        "task_monitor_settings",
    ];
    if has(&data, OLD)
        && has(
            &data,
            &[
                "monitor", "push", "external", "log", "wait", "task", "launch",
            ],
        )
    {
        return Err("混用了 v3 与 v4 的配置块，请先确认要保留的设置。".into());
    }
    let v3 = data.get("monitor_settings").is_some();
    if v3 {
        if data
            .as_object()
            .unwrap()
            .keys()
            .any(|key| !OLD.contains(&key.as_str()))
        {
            notes.push("有无法识别的旧版配置块，仅保留在原文件中。".into());
        }
        data = legacy::v3(&data, &mut notes)?;
    }
    let monitor = section(&data, "monitor")?;
    let modern = monitor.get("target").is_some();
    if modern {
        if has(&data, &["task", "launch", "wait"])
            || has(
                monitor,
                &[
                    "monitor_mode",
                    "process_name",
                    "task_scheduler",
                    "psutil",
                    "loop_interval",
                    "timeout_interval",
                ],
            )
            || has(section(monitor, "launch")?, &["type", "path", "task_name"])
            || data.pointer("/external/timeout_threshold").is_some()
        {
            return Err("混用了 monitor.target 和旧监视字段，请先核对使用的目标。".into());
        }
    } else {
        legacy::monitor(&mut data, &mut notes)?;
    }
    section(&data, "external")?;
    section(section(&data, "push")?, "push_channel_settings")?;
    let mut edits = vec![];
    let mut cleared = vec![];
    for (key, path) in EXAMPLES {
        if data["external"][key] == path {
            cleared.push(key);
            data["external"][key] = json!("");
            edits.push(json!({"op":"replace","path":format!("/external/{key}"),"value":""}));
        }
    }
    if !cleared.is_empty() {
        notes.push(format!(
            "已清空旧版的外部程序示例路径，涉及 {}。",
            cleared.join("、")
        ));
    }
    if let Some(channels) = data.pointer_mut(CHANNELS) {
        if channels.as_object().is_some_and(|map| map.is_empty()) {
            *channels = json!([]);
            edits.push(json!({"op":"replace","path":CHANNELS,"value":[]}));
        } else if channels.as_array().is_some_and(|list| {
            list.iter().any(|row| {
                row.as_object()
                    .is_some_and(|fields| fields.values().any(|v| v == "xxx" || v == "SCTxxxx"))
            })
        }) {
            notes.push("推送通道中保留了旧版示例值，使用前请填写或删除这些通道。".into());
        }
    }
    let out = if modern {
        patch(&text, edits)?
    } else {
        oneyaml::to_string(&data).map_err(|_| "无法生成 YAML 配置。")?
    };
    if parse(&out)? != data {
        return Err("YAML 写回后数值发生变化，已取消另存。".into());
    }
    let version = if v3 {
        "v3"
    } else if modern {
        "v4 / v5"
    } else {
        "v4"
    };
    Ok(Conversion {
        yaml: out,
        notes,
        version,
        data,
    })
}
