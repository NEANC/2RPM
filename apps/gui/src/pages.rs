//! 将 Rust 配置和模板预览转换为 Vue 页面数据。
use rpm_core::{
    config::{CHANNELS, EVENTS, HOSTS, TARGETS},
    document::Document,
    references_capture,
};
use rpm_notification::bridge::target_names;
use serde_json::{Value, json};

const TITLES: [&str; 4] = ["目标结束", "运行超时", "等待启动超时", "外部程序执行通知"];

/// 读取列表，格式错误时仍允许在界面中显示诊断。
fn rows<'a>(data: &'a Value, path: &str) -> &'a [Value] {
    data.pointer(path)
        .and_then(Value::as_array)
        .map_or(&[], Vec::as_slice)
}

/// 与监视程序使用同样的任务、文件与裸名称分类。
pub fn target_kind(target: &str) -> &'static str {
    let name = target.replace('/', "\\");
    if name.starts_with('\\') && !name.starts_with("\\\\") {
        "task"
    } else if name.contains('\\') {
        "file"
    } else if name.is_empty() {
        "unknown"
    } else {
        "process"
    }
}

/// 首页和模板预览共用截图条件。
fn conditions(data: &Value, event: &str) -> Value {
    let tpl = &data["push"]["templates"][event];
    json!({"enabled":tpl["enable"]==true&&tpl["capture_screenshot"]==true,
        "channels":!rows(data,CHANNELS).is_empty()&&rpm_notification::bridge::validate(data).is_ok(),
        "references":references_capture(data,event),
        "targets":!rows(data,TARGETS).is_empty()&&(!rows(data,HOSTS).is_empty()||data["push"]["screenshot"]["retention"]["enabled"]==true)&&rpm_capture::validate(data).is_ok()})
}

/// 仅使用示例文本渲染占位符，预览不连接目标设备或图床。
pub fn preview(data: &Value, event: &str) -> Value {
    let mut result = json!({"template_key":event,"conditions":conditions(data,event)});
    match rpm_core::config::preview_template(data, event) {
        Ok((title, content)) => {
            result["title"] = json!(title);
            result["content"] = json!(content);
        }
        Err(message) => result["error"] = json!(message),
    }
    result
}

/// 组装按事件区分的变量目录。
fn variables(event: &str) -> Vec<Value> {
    let mut fields = vec![
        ("host_name", "主机名"),
        ("current_time", "当前时间"),
        ("short_current_time", "短当前时间"),
        ("process_name", "进程名称"),
    ];
    if event == "on_wait_timeout" {
        fields.push(("process_wait_time", "等待时长"));
    } else {
        fields.push(("process_pid", "进程 PID"));
        if event == "on_external" {
            fields.extend([
                ("external_program_name", "外部程序名称"),
                ("external_program_path", "外部程序路径"),
                ("trigger_event", "触发事件"),
            ]);
        } else {
            fields.push(("process_run_time", "运行时长"));
        }
    }
    fields
        .into_iter()
        .map(|(name, label)| json!({"name":name,"label":label}))
        .collect()
}

/// 生成首页、推送目录和测试参数使用的摘要。
pub fn view(doc: &Document, prefs: &Value, preview: &Value, windows: &[String]) -> Value {
    let data = &doc.data;
    let mut events = Vec::new();
    let mut external = Vec::new();
    let mut event_variables = json!({});
    let (mut enabled, mut ready, mut actions) = (0, 0, 0);
    for (i, event) in EVENTS.iter().copied().enumerate() {
        let on = data["push"]["templates"][event]["enable"] == true;
        if on {
            enabled += 1;
        }
        let checks = conditions(data, event);
        let reasons: Vec<_> = [
            ("enabled", "事件或事件截图未启用"),
            ("channels", "未配置有效推送通道"),
            ("targets", "请配置截图目标和图床"),
            ("references", "消息缺少截图变量"),
        ]
        .into_iter()
        .filter_map(|(k, v)| (checks[k] != true).then_some(v))
        .collect();
        if reasons.is_empty() {
            ready += 1;
        }
        events.push(
            json!({"key":event,"title":TITLES[i],"state":if on{"启用"}else{"关闭"},
            "capture":if reasons.is_empty(){"条件满足"}else{"条件未满足"},"reasons":reasons}),
        );
        if i < 3 {
            let active = data["external"][event]
                .as_str()
                .is_some_and(|v| !v.trim().is_empty());
            if active {
                actions += 1;
            }
            external.push(
                json!({"key":event,"title":TITLES[i],"state":if active{"已配置"}else{"未配置"}}),
            );
        }
        event_variables[event] = json!(variables(event));
    }
    let channels = rows(data, CHANNELS).len();
    let targets = rows(data, TARGETS);
    let mut screenshots = vec![json!({"name":"screenshot","label":"全部截图"})];
    for (i, name) in target_names(data).into_iter().enumerate() {
        screenshots.push(json!({"name":name,"label":format!("截图 {}",i+1)}));
    }
    let monitor = &data["monitor"];
    let target = monitor["target"].as_str().unwrap_or("");
    let path = doc.path().map(|p| p.to_string_lossy()).unwrap_or_default();
    json!({
        "summary":{
            "path":{"text":path,"full":path,"saved":doc.path().is_some()&&!doc.dirty()},
            "monitor":{"mode":if monitor["mode"]=="launch"{"主动启动目标"}else{"等待目标运行"},"kind":target_kind(target),
                "target":if target.is_empty(){"未配置"}else{"已配置"},"max_wait":monitor["common"]["max_wait"].as_str().map(str::to_owned).unwrap_or_else(||monitor["common"]["max_wait"].to_string())},
            "channels":{"count":channels,"invalid":rpm_notification::bridge::validate(data).is_err()},
            "targets":{"count":targets.len(),"invalid":rpm_capture::validate(data).is_err()},
            "events":events,"external":external,"counts":{"channels":channels,"targets":targets.len(),"capture_satisfied":ready,"enabled_events":enabled,"external_configured":actions}
        },
        "preferences":prefs,"channel_catalog":rpm_notification::bridge::providers(),"image_host_providers":rpm_capture::providers(),
        "event_variables":event_variables,"screenshot_variables":screenshots,"windows":windows,"preview":preview
    })
}

/// 预览和配置校验都应拒绝当前事件不会提供的变量。
#[test]
fn template_checks_use_only_the_selected_events_variables() {
    for (event, missing) in [
        ("on_end", "process_wait_time"),
        ("on_timeout", "trigger_event"),
        ("on_wait_timeout", "process_pid"),
        ("on_external", "process_run_time"),
    ] {
        let mut data = rpm_core::config::effective(&json!({}));
        data["push"]["templates"][event]["enable"] = json!(true);
        data["push"]["templates"][event]["title"] = json!(format!("{{{missing}}}"));
        let rendered = preview(&data, event);
        assert!(
            rendered["error"]
                .as_str()
                .is_some_and(|e| e.contains(missing)),
            "{rendered}"
        );
        let error = rpm_core::config::validate(&data, std::path::Path::new(".")).unwrap_err();
        assert!(error.contains(event) && error.contains(missing), "{error}");

        let fields = variables(event)
            .iter()
            .map(|v| format!("{{{}}}", v["name"].as_str().unwrap()))
            .collect::<String>();
        data["push"]["templates"][event]["title"] =
            json!(format!("{fields} {{screenshot}} {{{{{missing}}}}}"));
        rpm_core::config::validate(&data, std::path::Path::new(".")).unwrap();
        assert!(preview(&data, event)["title"].is_string());
    }
}

/// 预览与运行时使用相同的截图名称，避免掩盖同名的事件变量。
#[test]
fn capture_preview_uses_unique_names() {
    let data = rpm_core::config::effective(&json!({"monitor":{"target":"app.exe"},
        "push":{"screenshot":{"targets":[{"out":"process_name"},{"out":"screenshot_1"}]},
            "templates":{"on_end":{"content":"{process_name} {screenshot_2} {screenshot_1}"}}}}));
    let rendered = preview(&data, "on_end");
    assert_eq!(rendered["content"], "app.exe [截图 1] [截图 2]");
}
