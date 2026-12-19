//! 只清理符合本版本命名规则的普通文件，保留手工文件和其他程序目录。
use chrono::{Local, NaiveDate, NaiveDateTime};
use serde_json::Value;
use std::{fs, os::windows::fs::MetadataExt, path::Path};

/// 跳过目录联接和符号链接。
fn regular_folder(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|m| m.is_dir() && m.file_attributes() & 0x400 == 0)
}

/// 从本程序日志文件名提取日期和进程标识。
fn log_time(name: &str) -> Option<NaiveDateTime> {
    let (date, pid) = name
        .strip_prefix("2RPM_")?
        .strip_suffix(".log")?
        .rsplit_once('_')?;
    pid.parse::<u32>().ok()?;
    NaiveDateTime::parse_from_str(date, "%Y-%m-%d_%H-%M-%S%.3f").ok()
}

/// 按日期和数量限制日志，不删除无关文件。
pub fn logs(dir: &Path, settings: &Value) {
    if !regular_folder(dir) {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut files = entries
        .flatten()
        .filter_map(|entry| {
            if !entry.file_type().ok()?.is_file() {
                return None;
            }
            Some((log_time(entry.file_name().to_str()?)?, entry.path()))
        })
        .collect::<Vec<_>>();
    files.sort_unstable_by(|a, b| b.cmp(a));
    let today = Local::now().date_naive();
    let max = settings["max_log_files"].as_u64().unwrap_or(15);
    let days = settings["retention_days"].as_u64().unwrap_or(3);
    for (i, (time, path)) in files.into_iter().enumerate() {
        if i as u64 >= max || (today - time.date()).num_days().max(0) as u64 >= days {
            let _ = fs::remove_file(path);
        }
    }
}

/// 核对完整自动截图名称，避免把用户手工输出认作运行期文件。
fn managed_shot(name: &str) -> bool {
    let Some(stem) = name
        .strip_prefix("2RPM_")
        .and_then(|n| n.strip_suffix(".jpg"))
    else {
        return false;
    };
    let mut parts = stem.rsplitn(4, '_');
    parts
        .next()
        .is_some_and(|s| s.len() >= 2 && s.parse::<usize>().is_ok())
        && parts.next().is_some_and(|s| s.parse::<u32>().is_ok())
        && parts
            .next()
            .is_some_and(|s| s.len() == 9 && s.bytes().all(|b| b.is_ascii_digit()))
        && parts
            .next()
            .is_some_and(|event| crate::config::EVENTS.contains(&event))
}

/// 自动截图仅在显式开启保留时清理，日期目录只有为空时才移除。
pub fn screenshots(root: &Path, config: &Value) {
    let policy = &config["push"]["screenshot"]["retention"];
    let dir = root.join("screenshot");
    if policy["enabled"] != true || !regular_folder(&dir) || !regular_folder(&dir.join("v5")) {
        return;
    }
    let Ok(days) = fs::read_dir(dir.join("v5")) else {
        return;
    };
    let today = Local::now().date_naive();
    let max = policy["max_days"].as_u64().unwrap_or(14);
    for day in days.flatten() {
        let Ok(date) = NaiveDate::parse_from_str(&day.file_name().to_string_lossy(), "%Y_%m_%d")
        else {
            continue;
        };
        if ((today - date).num_days().max(0) as u64) < max || !regular_folder(&day.path()) {
            continue;
        }
        let Ok(entries) = fs::read_dir(day.path()) else {
            continue;
        };
        for item in entries.flatten() {
            if item.file_type().is_ok_and(|t| t.is_file())
                && managed_shot(&item.file_name().to_string_lossy())
            {
                let _ = fs::remove_file(item.path());
            }
        }
        let _ = fs::remove_dir(day.path());
    }
}
