//! 将正式版校验进程与配置文件所在目录隔离。
use std::{
    io::{Cursor, Read},
    os::windows::process::CommandExt,
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};
use tempfile::TempDir;
use wait_timeout::ChildExt;
use zip::ZipArchive;

const CHECK_ZIP: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/check.zip"));
const UNAVAILABLE: &str = "无法运行内置的 v5.0.0 校验程序，未生成副本。";

pub(crate) struct Validator(TempDir);

impl Validator {
    /// 同一批文件共用私有临时目录，离开作用域时清理。
    pub(crate) fn prepare() -> Result<Self, String> {
        let dir = tempfile::tempdir().map_err(|_| "无法创建校验程序临时目录。")?;
        ZipArchive::new(Cursor::new(CHECK_ZIP))
            .and_then(|mut archive| archive.extract(dir.path()))
            .map_err(|_| "无法解压内置的 v5.0.0 校验程序。")?;
        Ok(Self(dir))
    }

    /// 只允许随附的 2RPM.exe 执行 --check，路径始终以独立参数传入。
    pub(crate) fn check(&self, path: &Path) -> Result<(), String> {
        let dir = self.0.path();
        let mut child = Command::new(dir.join("2RPM.exe"))
            .args(["--check", "-c"])
            .arg(path)
            .current_dir(dir)
            .creation_flags(0x08000000) // CREATE_NO_WINDOW
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|_| UNAVAILABLE)?;
        let stderr = child.stderr.take().unwrap();
        // 及时读取诊断，避免长错误消息填满管道，内容不落盘。
        let reader = std::thread::spawn(move || std::io::read_to_string(stderr.take(8192)));
        let status = child.wait_timeout(Duration::from_secs(30));
        if !matches!(status, Ok(Some(_))) {
            let _ = child.kill();
            let _ = child.wait();
        }
        let details = reader.join().ok().and_then(Result::ok).unwrap_or_default();
        match status {
            Ok(Some(s)) if s.success() => Ok(()),
            Ok(Some(_)) => Err(format!("v5 校验未通过。{}", diagnostic(&details))),
            Ok(None) => Err("v5 校验超时，未生成副本。".into()),
            Err(_) => Err(UNAVAILABLE.into()),
        }
    }
}

/// 只输出可信字段名和序号，绝不回显校验器收到的用户原文。
fn diagnostic(error: &str) -> String {
    if let Some((index, _)) = error
        .trim()
        .strip_prefix("第 ")
        .and_then(|s| s.split_once(" 个推送通道"))
        && let Ok(index) = index.parse::<usize>()
    {
        return format!("第 {index} 个推送通道不受支持或参数不全，请核对通道和必填项。");
    }
    for event in ["on_wait_timeout", "on_timeout", "on_end", "on_external"] {
        if error.contains(event) {
            return format!("请核对 {event} 的配置、模板变量和开关。");
        }
    }
    for key in [
        "loop_interval",
        "check_interval",
        "max_wait",
        "timeout_interval",
        "timeout_threshold",
        "lookback_minutes",
        "max_log_files",
        "retention_days",
        "max_count",
        "max_days",
    ] {
        if error.contains(key) {
            return format!("请核对 {key} 的数值。");
        }
    }
    for (key, message) in [
        (
            "目标文件不存在",
            "启动目标不存在，请核对路径。相对路径以配置目录为准。",
        ),
        ("monitor.mode", "monitor.mode 只能是 watch 或 launch。"),
        ("monitor.target", "请检查 monitor.target 是否为非空文本。"),
        ("launch", "请检查启动目标、参数 args 和工作目录 cwd。"),
        ("任务路径", "请检查计划任务的完整路径。"),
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
        ("目标", "请检查监视目标的路径和扩展名。"),
    ] {
        if error.contains(key) {
            return message.into();
        }
    }
    "请检查目标、通知和截图设置是否兼容 v5。".into()
}
