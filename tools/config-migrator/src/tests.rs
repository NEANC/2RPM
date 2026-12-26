use super::transform;
use serde_json::{Value, json};

/// 将转换结果按 v5 相同的 YAML 语义重新解析。
fn converted(input: &str) -> Value {
    oneyaml::from_str(&transform(input).unwrap().0).unwrap()
}

/// v3 的裸时间是毫秒，已写单位的数值保留原意。
#[test]
fn v3_all_sections() {
    let text = r#"
monitor_settings:
  process_name: MyApp.EXE
  timeout_warning_interval: '1500'
  monitor_loop_interval_ms: 450
wait_process_settings:
  max_wait_time: 1.25m
  wait_process_check_interval: 12.5
push_settings:
  push_templates:
    process_end_notification:
      enable: true
      title: 中文
      content: |
        结束 {process_name}
        主机 {host_name}
    process_timeout_warning: {enable: false}
    process_wait_timeout_warning: {content: '{process_wait_time}'}
    external_program_execution_notification: {enable: true}
  push_channel_settings:
    push_channel:
      - {provider: serverchan, sckey: SCT-x}
      - {provider: qmsg, key: '01234'}
  push_error_retry: {retry_interval: '125', max_retry_count: 4}
external_program_settings:
  timeout_count_threshold: 9
  external_program_path: .\end.bat
  another_external_program_path: D:\timeout.cmd
  external_program_on_wait_timeout_path: .\wait.py
log_settings: {log_directory: my logs, max_log_files: 11, log_retention_days: 20, enable_log_file: false, log_level: DEBUG, log_filename: custom}
"#;
    let data = converted(text);
    assert_eq!(
        data["monitor"],
        json!({"mode":"watch","target":"MyApp.EXE","common":{
        "timeout_interval":"1.5s","loop_interval":"0.45s","max_wait":"1.25m",
        "check_interval":"0.0125s","timeout_threshold":9}})
    );
    assert_eq!(
        data["external"],
        json!({"on_end":r".\end.bat","on_timeout":r"D:\timeout.cmd","on_wait_timeout":r".\wait.py"})
    );
    assert_eq!(
        data["log"],
        json!({"log_directory":"my logs","max_log_files":11,"retention_days":20})
    );
    let push = &data["push"];
    assert_eq!(push["retry"], json!({"interval":"0.125s","max_count":4}));
    assert_eq!(
        push["templates"]["on_end"]["content"],
        "结束 {process_name}\n主机 {host_name}\n"
    );
    assert_eq!(push["templates"]["on_timeout"]["enable"], false);
    assert_eq!(push["templates"]["on_external"]["enable"], true);
    assert_eq!(
        push["templates"]["on_wait_timeout"]["content"],
        "{process_wait_time}"
    );
    assert_eq!(push["push_channel_settings"]["channels"][1]["key"], "01234");
    let notes = transform(text).unwrap().1.join("");
    for key in ["enable_log_file", "log_level", "log_filename"] {
        assert!(notes.contains(key));
    }
}

/// 旧版自动补写单位字段后，仍优先采用原始毫秒值。
#[test]
fn milliseconds_take_precedence() {
    for (ms, seconds) in [
        ("225", "0.225s"),
        ("0", "0s"),
        ("1000", "1s"),
        ("002.0040", "0.002004s"),
        ("123456789.0123", "123456.7890123s"),
    ] {
        let text = format!(
            "monitor_settings: {{process_name: demo.exe, monitor_loop_interval: 1s, monitor_loop_interval_ms: '{ms}'}}\npush_settings:\n  push_error_retry: {{retry_interval_ms: 700, retry_interval: 3s}}"
        );
        let data = converted(&text);
        assert_eq!(data["monitor"]["common"]["loop_interval"], seconds);
        assert_eq!(data["push"]["retry"]["interval"], "0.7s");
        assert!(
            transform(&text)
                .unwrap()
                .1
                .join("")
                .contains("retry_interval_ms")
        );
    }
}

/// 不将备用密钥或未选中的通道复制进新配置。
#[test]
fn v3_selected_channel() {
    for (choice, expected) in [
        (
            "ServerChan",
            json!([{"provider":"serverchan","sckey":"SCT-x"}]),
        ),
        ("OnePush", json!([{"provider":"qmsg","key":"other"}])),
    ] {
        let text = format!(
            "monitor_settings: {{process_name: demo.exe}}\npush_settings:\n  push_channel_settings: {{choose: {choice}, serverchan_key: SCT-x, push_channel: qmsg, push_channel_key: other}}"
        );
        assert_eq!(
            converted(&text)["push"]["push_channel_settings"]["channels"],
            expected
        );
    }
}

/// 任务路径、分号分隔字符串和旧式位置参数不能被重新排序。
#[test]
fn v3_task_and_positions() {
    let input = "monitor_settings: {monitor_mode: task_scheduler, process_name: ignored.exe}\ntask_monitor_settings: {task_name: '\\分组\\任务', lookback_minutes: 43}\npush_settings:\n  push_channel_settings:\n    push_channel: ";
    let mut s = input.to_string();
    s.push_str("'{serverchan, SCT-a}; {qmsg, test}'");
    let data = converted(&s);
    assert_eq!(data["monitor"]["target"], r"\分组\任务");
    assert_eq!(data["monitor"]["watch"]["lookback_minutes"], 43);
    assert_eq!(
        data["push"]["push_channel_settings"]["channels"],
        "{serverchan, SCT-a}; {qmsg, test}"
    );
    let data = converted(&format!(
        "{input}[{{telegram, zzz, aaa}}, {{provider: qmsg, key: second}}]"
    ));
    let rows = &data["push"]["push_channel_settings"]["channels"];
    assert_eq!(
        rows[0].as_object().unwrap().keys().collect::<Vec<_>>(),
        ["telegram", "zzz", "aaa"]
    );
    assert_eq!(rows[1]["key"], "second");
}

/// v4 的秒数、启动参数与相对路径应沿用旧设置。
#[test]
fn v4_flat_launch() {
    let data = converted(
        r#"
monitor: {monitor_mode: launch, process_name: ignored.exe, timeout_interval: 1.5, loop_interval: '0.2s'}
launch: {type: program, path: '我的任务.cmd', args: '--one two', cwd: '.'}
task: {task_name: '\忽略', lookback_minutes: 8}
wait: {max_wait: 50, check_interval: -0.25}
external: {timeout_threshold: 8, on_timeout: '.\after.py'}
push: {retry: {interval: 1.5, max_count: 3}}
"#,
    );
    assert_eq!(data["monitor"]["target"], r".\我的任务.cmd");
    assert_eq!(
        data["monitor"]["launch"],
        json!({"args":"--one two","cwd":"."})
    );
    assert_eq!(
        data["monitor"]["common"],
        json!({"timeout_interval":1.5,"loop_interval":"0.2s","max_wait":50,"check_interval":-0.25,"timeout_threshold":8})
    );
    assert_eq!(data["external"], json!({"on_timeout":r".\after.py"}));
    assert_eq!(data["push"]["retry"]["interval"], 1.5);
    for k in ["task", "launch", "wait"] {
        assert!(data.get(k).is_none());
    }
}

/// 三种启用模式中仅选择一个目标。
#[test]
fn v4_nested_modes() {
    let input = r#"
monitor:
  mode: MODE
  common: {timeout_threshold: 5}
  psutil: {process_name: app.exe}
  task_scheduler: {task_name: '\Watch', lookback_minutes: 15}
  launch: {type: task, task_name: '\Run', path: C:\missing.exe}
"#;
    for (mode, target) in [
        ("psutil", "app.exe"),
        ("task_scheduler", r"\Watch"),
        ("launch", r"\Run"),
    ] {
        let data = converted(&input.replace("MODE", mode));
        assert_eq!(data["monitor"]["target"], target);
        assert_eq!(
            data["monitor"]["mode"],
            if mode == "launch" { "launch" } else { "watch" }
        );
        assert_eq!(data["monitor"]["common"]["timeout_threshold"], 5);
    }
}

/// 保留注释、换行与自定义外部动作，仅清空示例和转换空通道。
#[test]
fn v4_minimal_edits() {
    let text = "# 自定义\r\nmonitor: {mode: watch, target: app.exe}\r\npush:\r\n  screenshot: {retention: {enabled: null, max_days: 5}}\r\n";
    assert_eq!(transform(text).unwrap().0, text);
    let raw = r#"# 我的备注
monitor: {target: demo.exe}
external:
  on_end: C:\path\to\your\script.bat
  on_timeout: D:\apps\after.py  # 只在超时执行
push: {push_channel_settings: {channels: {}}}
"#;
    let (out, notes) = transform(raw).unwrap();
    assert!(out.contains("# 我的备注") && out.contains("# 只在超时执行"));
    assert!(notes.join("").contains("示例"));
    let data = converted(raw);
    assert_eq!(
        data["external"],
        json!({"on_end":"","on_timeout":r"D:\apps\after.py"})
    );
    assert_eq!(data["push"]["push_channel_settings"]["channels"], json!([]));
}

/// v4 特有的截图标记、反引号、外壳和环境引用仅在原字段生效。
#[test]
fn v4_screenshot_literals() {
    let text = r#"monitor: {target: sample.exe}
push:
  templates:
    on_end:
      content: |
        token: `这段模板必须保持原样`
  screenshot:
    targets:
      - {provider: window, target: App@{version}, out: shot}
      - {provider: adb, target: `127.0.0.1:5555`}
    image_host:
      - {provider: catbox, token: `a;b,#{}\x`}
      - {provider: catbox, token: ${IMAGE_TOKEN}}
      - {provider: catbox, token: [ab{c}d]}
      - provider: catbox
        token: {abc}
"#;
    let data = converted(text);
    let screen = &data["push"]["screenshot"];
    assert_eq!(screen["targets"][0]["target"], "App@{version}");
    assert_eq!(screen["targets"][1]["target"], "127.0.0.1:5555");
    for (i, token) in [r"a;b,#{}\x", "${IMAGE_TOKEN}", "ab{c}d", "abc"]
        .iter()
        .enumerate()
    {
        assert_eq!(screen["image_host"][i]["token"], *token);
    }
    assert_eq!(
        data["push"]["templates"]["on_end"]["content"],
        "token: `这段模板必须保持原样`\n"
    );
}

/// 识别失败、重复键、混合布局和不安全标签均不得回显输入。
#[test]
fn reject_bad_sources() {
    for (text, reason) in [
        ("monitor_settings: {monitor_mode: psutil}", "process_name"),
        ("monitor: {target: A.exe, target: other.exe}", "重复"),
        (
            "monitor: {target: A.exe}\nmonitor_settings: {process_name: b.exe}",
            "混",
        ),
        (
            "monitor: {monitor_mode: psutil, process_name: A.exe, target: other.exe}",
            "混",
        ),
        (
            "monitor_settings: {monitor_mode: task_scheduler}\ntask_monitor_settings: {task_name: 无目录}",
            "完整",
        ),
        ("monitor: {target: !!python/object:PRIVATE {}}", "YAML"),
        ("monitor: {target: A.exe}\nprivate: [PRIVATE", "YAML"),
        ("log: {}", "识别"),
    ] {
        let message = transform(text).unwrap_err();
        assert!(
            message.contains(reason) && !message.contains("PRIVATE"),
            "{message}"
        );
    }
    for settings in [
        "channels: [{provider: qmsg, key: PRIVATE}]",
        "choose: ServerChan, push_channel: {provider: qmsg, key: PRIVATE}",
        "choose: OnePush, push_channel: [qmsg, PRIVATE], push_channel_key: PRIVATE",
    ] {
        let text = format!(
            "monitor_settings: {{process_name: demo.exe}}\npush_settings:\n  push_channel_settings: {{{settings}}}"
        );
        let message = transform(&text).unwrap_err();
        assert!(message.contains("通道") && !message.contains("PRIVATE"));
    }
}
