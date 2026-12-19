//! Windows process and scheduled task monitoring primitives.

use serde_json::Value;
#[cfg(test)]
use serde_json::json;
use std::path::{Path, PathBuf};

use std::time::Duration;

#[derive(Clone, Debug)]
struct Settings {
    mode: String,
    target: String,
    timeout: Duration,
    poll: Duration,
    max_wait: Duration,
    threshold: u64,
    args: String,
    cwd: Option<PathBuf>,
    on_end: String,
    on_timeout: String,
    on_wait_timeout: String,
}

/// 校验监视配置，并检查目标路径和扩展名。
pub fn validate(config: &Value, config_dir: &Path) -> Result<(), String> {
    let parsed = settings(config, config_dir)?;
    resolve_target(&parsed, config_dir).map(|_| ())
}

/// 合并缺省值并读取 JSON 配置中的监视字段。
fn settings(config: &Value, config_dir: &Path) -> Result<Settings, String> {
    let monitor = config
        .get("monitor")
        .and_then(Value::as_object)
        .ok_or("缺少 monitor 配置")?;
    let common = monitor.get("common").and_then(Value::as_object);
    let launch = monitor.get("launch").and_then(Value::as_object);
    let external = config.get("external").and_then(Value::as_object);
    let mode = monitor
        .get("mode")
        .and_then(Value::as_str)
        .unwrap_or("watch")
        .to_owned();
    if !["watch", "launch"].contains(&mode.as_str()) {
        return Err(format!("不支持的监视模式: {mode}"));
    }
    let target = monitor
        .get("target")
        .and_then(Value::as_str)
        .ok_or("monitor.target 必须是字符串")?
        .trim()
        .to_owned();
    if target.is_empty() {
        return Err("monitor.target 不能为空".into());
    }
    let timeout = duration(common.and_then(|m| m.get("timeout_interval")), 900.0)?;
    let poll =
        duration(common.and_then(|m| m.get("loop_interval")), 1.0)?.max(Duration::from_millis(20));
    let max_wait = duration(common.and_then(|m| m.get("max_wait")), 30.0)?;
    let threshold = common
        .and_then(|m| m.get("timeout_threshold"))
        .and_then(Value::as_u64)
        .filter(|n| *n > 0)
        .unwrap_or(3);
    let cwd = launch
        .and_then(|m| m.get("cwd"))
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .map(|v| {
            let p = PathBuf::from(v);
            if p.is_absolute() {
                p
            } else {
                config_dir.join(p)
            }
        });
    Ok(Settings {
        mode,
        target,
        timeout,
        poll,
        max_wait,
        threshold,
        args: launch
            .and_then(|m| m.get("args"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned(),
        cwd,
        on_end: ext(external, "on_end"),
        on_timeout: ext(external, "on_timeout"),
        on_wait_timeout: ext(external, "on_wait_timeout"),
    })
}

/// 解析秒数或带 h、m、s 后缀的时间值。
fn duration(value: Option<&Value>, default: f64) -> Result<Duration, String> {
    let Some(value) = value else {
        return Ok(Duration::from_secs_f64(default));
    };
    let seconds = if let Some(n) = value.as_f64() {
        n
    } else if let Some(s) = value.as_str() {
        let trimmed = s.trim();
        let suffix = trimmed.chars().last().map(|c| c.to_ascii_lowercase());
        let factor = match suffix {
            Some('s') => Some(1.0),
            Some('m') => Some(60.0),
            Some('h') => Some(3600.0),
            _ => None,
        };
        if let Some(factor) = factor {
            trimmed[..trimmed.len() - 1]
                .parse::<f64>()
                .map_err(|_| format!("无效时间值: {s}"))?
                * factor
        } else {
            trimmed
                .parse::<f64>()
                .map_err(|_| format!("无效时间值: {s}"))?
        }
    } else {
        return Err("时间值必须为数字或时间字符串".into());
    };
    if !seconds.is_finite() || seconds < 0.0 {
        return Err("时间值必须为有限非负数".into());
    }
    Duration::try_from_secs_f64(seconds).map_err(|_| "时间值超出可表示范围".into())
}

/// 读取可选的外部动作配置。
fn ext(external: Option<&serde_json::Map<String, Value>>, key: &str) -> String {
    external
        .and_then(|m| m.get(key))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned()
}

/// 将显式相对文件路径解析为基于配置目录的路径。
fn resolve_target(settings: &Settings, config_dir: &Path) -> Result<String, String> {
    let target = settings.target.trim().replace('/', "\\");
    if is_device_path(&target) {
        return Err("不支持设备路径".into());
    }
    let drive_path =
        target.as_bytes().get(1) == Some(&b':') && target.as_bytes()[0].is_ascii_alphabetic();
    if drive_path && !target.as_bytes().get(2).is_some_and(|byte| *byte == b'\\') {
        return Err(format!("不支持盘符相对路径: {target}"));
    }
    let task_target = target.starts_with('\\') && !target.starts_with("\\\\");
    let absolute_file = drive_path || target.starts_with("\\\\");
    let relative_file = target.starts_with(".\\") || target.starts_with("..\\");
    if task_target {
        let normalized = normalize_rooted_path(&target)?;
        if normalized == "\\" || target.ends_with('\\') {
            return Err(format!("计划任务路径必须包含任务名: {target}"));
        }
        return Ok(normalized);
    }
    if absolute_file || relative_file {
        let resolved = if relative_file {
            let base = normalize_windows_absolute(&config_dir.to_string_lossy())?;
            normalize_windows_absolute(&format!("{base}\\{target}"))?
        } else {
            normalize_windows_absolute(&target)?
        };
        let ext = windows_extension(&resolved);
        let allowed = if settings.mode == "watch" {
            ["exe"].as_slice()
        } else {
            ["exe", "bat", "cmd", "ps1", "py"].as_slice()
        };
        if !allowed.contains(&ext.as_str()) {
            return Err(format!("目标扩展名不支持: .{ext}"));
        }
        if settings.mode == "launch" && !Path::new(&resolved).is_file() {
            return Err(format!("目标文件不存在: {resolved}"));
        }
        return Ok(resolved);
    }
    if target.contains('\\') {
        return Err(format!("相对文件路径必须带 .\\ 或 ..\\ 前缀: {target}"));
    }
    if settings.mode == "launch" {
        return Err("launch 模式不接受裸名称".into());
    }
    Ok(target.to_owned())
}

/// 判断斜杠写法归一化后的 Windows 设备路径。
fn is_device_path(path: &str) -> bool {
    let normalized = path.replace('/', "\\");
    normalized.starts_with("\\\\?\\") || normalized.starts_with("\\\\.\\")
}

/// 从 Windows 路径中读取不区分大小写的扩展名。
fn windows_extension(path: &str) -> String {
    path.rsplit(['\\', '/'])
        .next()
        .unwrap_or(path)
        .rsplit_once('.')
        .map(|(_, extension)| extension.to_ascii_lowercase())
        .unwrap_or_default()
}

/// 规范化盘符或 UNC 绝对路径中的点路径段。
fn normalize_windows_absolute(path: &str) -> Result<String, String> {
    let path = path.replace('/', "\\");
    if is_device_path(&path) {
        return Err(format!("不支持设备路径: {path}"));
    }
    let (root, rest) = if path.starts_with("\\\\") {
        let mut parts = path[2..].split('\\').filter(|part| !part.is_empty());
        let server = parts
            .next()
            .ok_or_else(|| format!("UNC 路径缺少服务器名: {path}"))?;
        let share = parts
            .next()
            .ok_or_else(|| format!("UNC 路径缺少共享名: {path}"))?;
        (
            format!("\\\\{server}\\{share}"),
            parts.collect::<Vec<_>>().join("\\"),
        )
    } else if path.as_bytes().get(1) == Some(&b':')
        && path.as_bytes()[0].is_ascii_alphabetic()
        && path.as_bytes().get(2) == Some(&b'\\')
    {
        (format!("{}:\\", &path[..1]), path[3..].to_owned())
    } else {
        return Err(format!("目标路径必须是绝对盘符或 UNC 路径: {path}"));
    };
    let mut stack = Vec::new();
    for part in rest.split('\\') {
        match part {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            _ => stack.push(part),
        }
    }
    if root.ends_with('\\') {
        Ok(format!("{root}{}", stack.join("\\")))
    } else if stack.is_empty() {
        Ok(root)
    } else {
        Ok(format!("{root}\\{}", stack.join("\\")))
    }
}

/// 规范化以根反斜杠开头的计划任务路径。
fn normalize_rooted_path(path: &str) -> Result<String, String> {
    let mut stack = Vec::new();
    for part in path[1..].split('\\') {
        match part {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            _ => stack.push(part),
        }
    }
    if stack.is_empty() {
        return Err(format!("计划任务路径必须包含任务名: {path}"));
    }
    Ok(format!("\\{}", stack.join("\\")))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 验证缺省值处理和 watch 目标模式。
    #[test]
    fn validates_watch_process_target_with_defaults() {
        let config = json!({"monitor":{"target":"worker.exe"}});
        assert!(validate(&config, Path::new(r"C:\app")).is_ok());
    }

    /// 拒绝不支持的模式和设备路径。
    #[test]
    fn rejects_invalid_modes_and_device_paths() {
        assert!(
            validate(
                &json!({"monitor":{"mode":"other","target":"x.exe"}}),
                Path::new(r"C:\app")
            )
            .is_err()
        );
        assert!(
            validate(
                &json!({"monitor":{"mode":"watch","target":r"\\?\C:\x.exe"}}),
                Path::new(r"C:\app")
            )
            .is_err()
        );
        assert!(validate(&json!({"monitor":{"target":"\\"}}), Path::new(r"C:\app")).is_err());
    }

    /// 拒绝 drive-relative、隐式目录相对和斜杠设备路径。
    #[test]
    fn rejects_ambiguous_windows_target_syntax() {
        for target in ["C:foo.exe", "dir/a.exe", "//?/C:/x.exe", "//./C:/x.exe"] {
            let config = json!({"monitor":{"mode":"watch","target":target}});
            assert!(validate(&config, Path::new(r"C:\app")).is_err(), "{target}");
        }
    }

    /// 词法规范化显式相对路径和 UNC 路径，不要求 watch 文件存在。
    #[test]
    fn normalizes_relative_and_unc_targets_without_filesystem_lookup() {
        let settings = settings(
            &json!({"monitor":{"mode":"watch","target":r".\folder\..\worker.exe"}}),
            Path::new(r"C:\app"),
        )
        .unwrap();
        assert_eq!(
            resolve_target(&settings, Path::new(r"C:\app")).unwrap(),
            r"C:\app\worker.exe"
        );
        assert_eq!(
            normalize_windows_absolute(r"\\server\share\folder\..\worker.exe").unwrap(),
            r"\\server\share\worker.exe"
        );
    }

    /// 解析时间后缀并拒绝非法值。
    #[test]
    fn parses_duration_values() {
        assert_eq!(
            duration(Some(&json!("2m")), 0.0).unwrap(),
            Duration::from_secs(120)
        );
        assert!(duration(Some(&json!("bad")), 0.0).is_err());
        assert!(duration(Some(&json!("中文")), 0.0).is_err());
        assert!(duration(Some(&json!("1e9999s")), 0.0).is_err());
    }
}
