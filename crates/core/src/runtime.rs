use crate::config::CHANNELS;
use chrono::Local;
use rpm_notification::bridge as notification;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
};

/// 在任何配置读取或日志初始化前验证当前程序，退出码兼容 V4 更新器。
pub fn verify(exe: &Path, args: &[String], component: &str) -> i32 {
    let mut digest = None;
    let mut version = None;
    let mut requested = false;
    let mut it = args.iter().map(String::as_str);
    while let Some(arg) = it.next() {
        match arg {
            "--self-update-verify" if !requested => requested = true,
            "--expected-sha256" if digest.is_none() => digest = it.next(),
            "--expected-version" if version.is_none() => version = it.next(),
            _ => return 1,
        }
    }
    let (Some(expected), Some(version)) = (digest, version) else {
        return 1;
    };
    if !requested
        || expected.len() != 64
        || !expected.bytes().all(|b| b.is_ascii_hexdigit())
        || version.trim().is_empty()
        || version.starts_with('-')
    {
        return 1;
    }
    let Ok(mut file) = File::open(exe) else {
        return 1;
    };
    let mut hash = Sha256::new();
    if io::copy(&mut file, &mut hash).is_err() {
        return 1;
    }
    if !format!("{:x}", hash.finalize()).eq_ignore_ascii_case(expected) {
        return 2;
    }
    if version.strip_prefix('v').unwrap_or(version) != env!("CARGO_PKG_VERSION") {
        return 3;
    }
    #[cfg(windows)]
    if crate::identity::version(exe, component)
        .is_none_or(|v| v.to_string() != env!("CARGO_PKG_VERSION"))
    {
        return 4;
    }
    0
}

/// 日志位置以程序目录为基准，配置可以指定绝对目录。
pub fn log_directory(config: &Value, root: &Path) -> PathBuf {
    let dir = config["log"]["log_directory"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or("logs");
    root.join(dir)
}

/// 创建不会与并发实例重名的日志，绝不记录完整配置、命令行或消息正文。
fn open_log(config: &Value, root: &Path) -> io::Result<File> {
    let dir = log_directory(config, root);
    fs::create_dir_all(&dir)?;
    let name = format!(
        "2RPM_{}_{}.log",
        Local::now().format("%Y-%m-%d_%H-%M-%S%.3f"),
        std::process::id()
    );
    let file = File::create_new(dir.join(name))?;
    crate::retention::logs(&dir, &config["log"]);
    crate::retention::screenshots(root, config);
    Ok(file)
}

/// 判定通知中直接使用的截图变量，忽略双写花括号的文本。
pub fn references_capture(config: &Value, event: &str) -> bool {
    !capture_refs(config, event, &Value::Null).is_empty()
}

/// 只采集尚未被事件变量占用的输出，聚合引用允许没有配置目标。
fn capture_refs(config: &Value, event: &str, variables: &Value) -> Vec<String> {
    let template = &config["push"]["templates"][event];
    let names = notification::target_names(config);
    notification::references(template)
        .unwrap_or_default()
        .into_iter()
        .filter(|key| (key == "screenshot" || names.contains(key)) && variables.get(key).is_none())
        .collect()
}

/// 监视事件只在模板已启用且有渠道时转发；单次通知失败不应结束监视。
pub fn run(config: &Value, dir: &Path, root: &Path) -> Result<(), String> {
    let mut log = open_log(config, root).map_err(|_| "无法建立日志文件")?;
    let mut record = |message: &str| {
        let line = format!("{} {message}", Local::now().format("%Y-%m-%d %H:%M:%S"));
        println!("{line}");
        if writeln!(log, "{line}").is_err() {
            eprintln!("日志写入失败");
        }
    };
    record("开始监视");
    let mut actions = Ok(());
    let result = rpm_monitor::run(config, dir, |event, variables| {
        if event == "external_error" {
            record(variables.as_str().unwrap());
            actions = Err("外部动作启动失败，请检查日志".to_owned());
            return;
        }
        record(event);
        let template = &config["push"]["templates"][event];
        if template["enable"] != true
            || config
                .pointer(CHANNELS)
                .and_then(Value::as_array)
                .is_none_or(Vec::is_empty)
        {
            return;
        }
        if notification::preview(config, event, &variables).is_err() {
            record("通知模板无效或缺少事件变量，已跳过截图和发送");
            return;
        }
        let refs = capture_refs(config, event, &variables);
        let screenshots = if template["capture_screenshot"] == true && !refs.is_empty() {
            rpm_capture::prepare(
                config,
                root,
                event,
                notification::target_names(config),
                &refs,
            )
        } else {
            serde_json::json!({})
        };
        if let Err(reason) = notification::send(config, event, &variables, &screenshots) {
            record(&format!("通知发送未全部成功，{reason}"));
        } else {
            record("通知发送成功");
        }
    });
    let result = result.and(actions);
    record(if result.is_ok() {
        "监视结束"
    } else {
        "监视未正常完成"
    });
    result
}

/// 转义文本不触发采集，混合花括号仍能找到真正的变量。
#[test]
fn capture_references_follow_template_syntax() {
    let mut data = crate::config::effective(&serde_json::json!({}));
    for (text, expected) in [
        ("{{screenshot}}", false),
        ("{{{screenshot}}}", true),
        ("{screenshot} {", false),
    ] {
        data["push"]["templates"]["on_end"]["content"] = Value::from(text);
        assert_eq!(references_capture(&data, "on_end"), expected);
        assert!(
            capture_refs(
                &data,
                "on_end",
                &serde_json::json!({"screenshot":"外部文字"})
            )
            .is_empty()
        );
    }
}

/// 截图输出名和模板变量冲突时不能触发采集，也不能吞掉普通正文。
#[test]
fn capture_preserves_reserved_variables() {
    let mut data = crate::config::effective(&serde_json::json!({"push":{"screenshot":{
        "targets":[{"out":"host_name"},{"out":"process_name"},{"out":"screenshot"},{"out":"shot"},{"out":"shot"},{"out":"screenshot_1"}]
    }}}));
    data["push"]["templates"]["on_end"]["content"] = Value::from("{host_name} {process_name}");
    assert!(capture_refs(&data, "on_end", &serde_json::json!({"process_name":"demo"})).is_empty());
    assert_eq!(
        notification::target_names(&data),
        [
            "screenshot_2",
            "screenshot_3",
            "screenshot_4",
            "shot",
            "screenshot_5",
            "screenshot_1"
        ]
    );
    data["push"]["templates"]["on_end"]["capture_screenshot"] = Value::Bool(false);
    let vars = serde_json::json!({"host_name":"local","process_name":"demo"});
    assert_eq!(
        notification::preview(&data, "on_end", &vars).unwrap().1,
        "local demo"
    );
}
