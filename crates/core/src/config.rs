//! 保留用户 YAML 原文，默认值仅在运行时合并。
use serde_json::Value;
#[path = "compat.rs"]
mod compat;
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
};

pub const EXAMPLE: &str = include_str!("default.yaml");
pub const CHANNELS: &str = "/push/push_channel_settings/channels";
pub const TARGETS: &str = "/push/screenshot/targets";
pub const HOSTS: &str = "/push/screenshot/image_host";
pub const EVENTS: [&str; 4] = ["on_end", "on_timeout", "on_wait_timeout", "on_external"];

/// 路径相对于可执行文件解析，保留拖放时传入的绝对路径。
pub fn config_path(root: &Path, name: &str) -> PathBuf {
    let mut path = root.join(name);
    if !path
        .extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("yaml") || e.eq_ignore_ascii_case("yml"))
    {
        path.as_mut_os_string().push(".yaml");
    }
    path
}

/// 显式指定的 YAML 扩展名应原样保留，只有省略时才补全。
#[test]
fn accepts_mixed_case_yaml_extensions() {
    let root = std::env::temp_dir();
    let absolute = root.join("配置.Yml");
    assert_eq!(config_path(&root, "配置.YAML"), root.join("配置.YAML"));
    assert_eq!(
        config_path(&root.join("other"), absolute.to_str().unwrap()),
        absolute
    );
    assert_eq!(config_path(&root, "配置"), root.join("配置.yaml"));
}

/// 初次启动只创建新文件，不覆盖并发写入或指向其他文档的链接。
pub fn create_example(path: &Path) -> Result<(), String> {
    write_atomic(path, EXAMPLE.as_bytes(), false)
}

/// 将同目录临时文件同步后原子替换；新文件使用禁止覆盖的提交方式。
pub fn write_atomic(path: &Path, bytes: &[u8], replace: bool) -> Result<(), String> {
    let mut tmp = tempfile::NamedTempFile::new_in(path.parent().ok_or("缺少配置目录")?)
        .map_err(|_| "无法在配置目录新建临时文件")?;
    tmp.write_all(bytes)
        .and_then(|_| tmp.as_file().sync_all())
        .map_err(|_| "写入临时文件失败")?;
    let result = if replace {
        tmp.persist(path)
    } else {
        tmp.persist_noclobber(path)
    };
    result
        .map(|_| ())
        .map_err(|_| "无法保存文件，目标已存在、被占用或无写入权限".into())
}

/// 只返回稳定诊断，不将 YAML 原文、参数或密钥复制到日志。
pub fn read(path: &Path) -> Result<String, String> {
    fs::read_to_string(path).map_err(|_| "配置不存在或无法按 UTF-8 读取".into())
}

/// 摘要覆盖整份 UTF-8 原文，用于核对 GUI 启动时选择的版本。
pub fn fingerprint(source: &str) -> String {
    use sha2::{Digest, Sha256};
    format!("{:x}", Sha256::digest(source.as_bytes()))
}

/// 解析原始映射并拒绝旧监控布局，缺失目标不可隐式回退成监视记事本。
pub fn parse(source: &str) -> Result<Value, String> {
    let raw: Value = oneyaml::from_str(source.trim_start_matches('\u{feff}'))
        .map_err(|_| "YAML 无效，请检查缩进、引号和重复字段")?;
    for path in [
        "/task",
        "/launch",
        "/wait",
        "/monitor/monitor_mode",
        "/monitor/process_name",
        "/monitor/timeout_interval",
        "/monitor/loop_interval",
        "/monitor/psutil",
        "/monitor/task_scheduler",
        "/monitor/launch/type",
        "/monitor/launch/path",
        "/monitor/launch/task_name",
        "/external/timeout_threshold",
    ] {
        if raw.pointer(path).is_some() {
            return Err(format!(
                "旧监视字段 {path} 已停用，请使用 monitor.mode 和 monitor.target"
            ));
        }
    }
    if raw["monitor"]["target"]
        .as_str()
        .is_none_or(|s| s.trim().is_empty())
    {
        return Err("monitor.target 必须为非空字符串".into());
    }
    for path in [
        "/monitor/common",
        "/monitor/launch",
        "/monitor/watch",
        "/external",
        "/log",
        "/push",
        "/push/templates",
        "/push/push_channel_settings",
        "/push/retry",
        "/push/screenshot",
    ] {
        if raw.pointer(path).is_some_and(|v| !v.is_object()) {
            return Err(format!("{path} 必须为映射"));
        }
    }
    for key in ["args", "cwd"] {
        let arg = &raw["monitor"]["launch"][key];
        if !arg.is_null() && !arg.is_string() {
            return Err(format!("monitor.launch.{key} 必须为文本或空值"));
        }
    }
    Ok(raw)
}

/// 用用户显式值覆盖缺省值，数组整体保留，空通道列表不会重新填入示例。
fn overlay(dest: &mut Value, src: &Value) {
    if let (Some(map), Some(user)) = (dest.as_object_mut(), src.as_object()) {
        for (k, v) in user {
            overlay(map.entry(k).or_insert(Value::Null), v);
        }
    } else {
        *dest = src.clone();
    }
}

/// 生成与文档分离的运行配置，通道别名由通知模块解析。
pub fn effective(raw: &Value) -> Value {
    let mut config: Value = oneyaml::from_str(EXAMPLE).expect("内置配置应可解析");
    overlay(&mut config, raw);
    compat::normalize_effective(&mut config);
    config
}

/// 只使用所选事件的示例变量和截图占位符，预览不会触发采集或发送。
pub fn preview_template(config: &Value, event: &str) -> Result<(String, String), String> {
    let name = config["monitor"]["target"].as_str().unwrap_or_default();
    let mut vars = rpm_monitor::sample_variables(event, name);
    vars["screenshot"] = Value::from("[截图预览]");
    for (i, name) in rpm_notification::bridge::target_names(config)
        .into_iter()
        .enumerate()
    {
        vars[name] = Value::from(format!("[截图 {}]", i + 1));
    }
    rpm_notification::bridge::preview(config, event, &vars)
}

/// 启用时检查实际渲染类型，关闭时允许保留不适用的模板草稿。
#[test]
fn validates_enabled_template_rendering() {
    let mut data = effective(&serde_json::json!({}));
    for content in [
        "{process_wait_time}",
        "{process_name:d}",
        "{process_pid:{process_wait_time}}",
    ] {
        data["push"]["templates"]["on_end"]["content"] = Value::from(content);
        data["push"]["templates"]["on_end"]["enable"] = Value::Bool(true);
        let error = validate(&data, Path::new(".")).unwrap_err();
        assert!(error.contains("on_end"), "{error}");
        data["push"]["templates"]["on_end"]["enable"] = Value::Bool(false);
        validate(&data, Path::new(".")).unwrap();
    }
}

/// 两个宿主在执行前走同一套校验，避免 UI 显示成功而 CLI 拒绝。
pub fn validate(config: &Value, dir: &Path) -> Result<(), String> {
    compat::validate_numeric_values(config)?;
    rpm_monitor::validate(config, dir)?;
    rpm_notification::bridge::validate(config)?;
    rpm_capture::validate(config)?;
    for path in [
        "/log/max_log_files",
        "/log/retention_days",
        "/push/screenshot/retention/max_days",
        "/push/retry/max_count",
    ] {
        if config
            .pointer(path)
            .and_then(Value::as_u64)
            .is_none_or(|n| n == 0)
        {
            return Err(format!("{path} 必须为正整数"));
        }
    }
    let enabled = &config["push"]["screenshot"]["retention"]["enabled"];
    if !enabled.is_boolean() && !enabled.is_null() {
        return Err("截图保留开关必须为布尔值或空值".into());
    }
    for event in EVENTS {
        let template = &config["push"]["templates"][event];
        if !template["enable"].is_boolean()
            || !template["capture_screenshot"].is_boolean()
            || !template["title"].is_string()
            || !template["content"].is_string()
        {
            return Err(format!("推送模板 {event} 的开关或文本类型无效"));
        }
        if template["enable"] == true {
            preview_template(config, event).map(|_| ())
        } else {
            rpm_notification::bridge::references(template).map(|_| ())
        }
        .map_err(|error| format!("推送模板 {event} 校验失败，{error}"))?;
    }
    Ok(())
}
