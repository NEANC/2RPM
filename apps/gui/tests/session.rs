use rpm_core::config;
use rpm_gui::session::Session;
use serde_json::{Value, json};
use std::{fs, path::Path};

/// 构建与真实 Vue 桥接相同的动作。
fn act(s: &mut Session, name: &str, payload: Value) -> Value {
    let view = s.poll(0)["state"].clone();
    s.dispatch(json!({"type":"action","document":view["document"],"acknowledged_seq":view["acknowledged_seq"],"request_id":"a","name":name,"payload":payload}))
}

/// 用当前文档身份和下一编辑序号提交单个字段。
fn edit(s: &mut Session, path: &str, item: Value, raw: Value) -> Value {
    let v = s.poll(0)["state"].clone();
    s.dispatch(json!({"type":"edit","request_id":"e","document":v["document"],"edit_seq":v["acknowledged_seq"].as_u64().unwrap()+1,"field":{"path":path.split('.').collect::<Vec<_>>(),"item_id":item},"raw":raw}))
}

/// 生成隔离的配置文档，所有测试禁止原生选择器。
fn open(dir: &Path) -> Session {
    let file = dir.join("config.yaml");
    config::create_example(&file).unwrap();
    Session::new(dir.to_owned(), Some(file), |_| None)
}

/// 确认更新前，文档存在未保存修改或磁盘冲突时不能退出。
#[test]
fn updates_never_discard_work() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    assert_eq!(
        act(&mut s, "check_updates", json!({}))["code"],
        "install_disabled"
    );
    edit(&mut s, "monitor.target", Value::Null, json!("mine.exe"));
    assert_eq!(
        act(&mut s, "confirm_update", json!({}))["code"],
        "unsaved_changes"
    );
    act(&mut s, "save", json!({}));
    fs::write(
        dir.path().join("config.yaml"),
        "monitor: {target: other.exe}",
    )
    .unwrap();
    assert_eq!(act(&mut s, "confirm_update", json!({}))["code"], "conflict");
    assert!(!s.exit_requested);
}

/// 绑定文档启动前先保存有效修改。磁盘被替换后，启动不能覆盖外部修改。
#[test]
fn launch_saves_current_edits_before_starting() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    edit(&mut s, "monitor.target", Value::Null, json!("modified.exe"));
    let reply = act(&mut s, "launch_cli", json!({}));
    assert_eq!(reply["code"], "cli_not_found");
    assert_eq!(reply["state"]["dirty"], false);
    let file = dir.path().join("config.yaml");
    assert!(config::read(&file).unwrap().contains("modified.exe"));
    edit(&mut s, "monitor.target", Value::Null, json!("changed.exe"));
    fs::write(&file, "monitor: {target: external.exe}").unwrap();
    assert_eq!(act(&mut s, "launch_cli", json!({}))["code"], "launch_stale");
    assert!(config::read(&file).unwrap().contains("external.exe"));
}

/// 同目录同名的普通文件不能被当作本项目 CLI，也不能被尝试执行。
#[test]
fn launch_requires_cli_identity() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    fs::write(dir.path().join("2RPM.exe"), b"not a PE image").unwrap();
    assert_eq!(
        act(&mut s, "launch_cli", json!({}))["code"],
        "identity_unavailable"
    );
}

/// 升级会替换 current，不能把用户编辑留在这个目录中。
#[test]
fn managed_version_directory_requires_save_as() {
    let dir = tempfile::tempdir().unwrap();
    let bin = dir.path().join("current");
    fs::create_dir(&bin).unwrap();
    fs::write(dir.path().join("Update.exe"), b"fixture").unwrap();
    fs::write(bin.join("sq.version"), b"fixture").unwrap();
    let mut s = open(&bin);
    edit(&mut s, "monitor.target", Value::Null, json!("changed.exe"));
    assert_eq!(act(&mut s, "save", json!({}))["code"], "managed_directory");
    assert_eq!(
        config::read(&bin.join("config.yaml")).unwrap(),
        config::EXAMPLE
    );
    let mut clean = Session::new(bin.clone(), Some(bin.join("config.yaml")), |_| None);
    assert_eq!(
        act(&mut clean, "confirm_update", json!({}))["code"],
        "managed_directory"
    );
}

/// 空目标必须在弹出保存对话框之前提示，不能生成演示文件。
#[test]
fn blank_target_is_reported_before_save_dialog() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = Session::new(dir.path().to_owned(), None, |_| panic!("不应调用选择器"));
    let reply = act(&mut s, "save", json!({}));
    assert_eq!(reply["code"], "validation_failed");
    assert_eq!(reply["state"]["diagnostics"][0]["page"], "monitor");
    assert!(!dir.path().join("config.yaml").exists());
}

/// 老配置在原字段替换凭据，不能残留旧值或新增同义字段。
#[test]
fn save_legacy_channel_credentials_in_place() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("config.yaml");
    let key = "push.push_channel_settings.channels";
    for (provider, legacy, field) in [
        ("serverchan", "key", "sckey"),
        ("serverchanturbo", "key", "sctkey"),
        ("pushdeer", "key", "pushkey"),
        ("dingtalk", "token", "webhook"),
        ("telegram", "userid", "chat_id"),
    ] {
        let extra = if provider == "telegram" {
            "        token: bot\n"
        } else {
            ""
        };
        let original = format!(
            "monitor: {{target: app.exe}}\npush:\n  push_channel_settings:\n    channels:\n      - provider: {provider}\n{extra}        {legacy}: before  # 用户注释\n"
        );
        fs::write(&file, &original).unwrap();
        let mut session = Session::new(dir.path().to_owned(), Some(file.clone()), |_| None);
        let id = session.poll(0)["state"]["rows"][key][0].clone();
        let result = edit(&mut session, &format!("{key}.{field}"), id, json!("after"));
        assert_eq!(result["status"], "ok", "{provider}");
        assert_eq!(
            act(&mut session, "save", json!({}))["code"],
            "saved",
            "{provider}"
        );
        assert_eq!(
            fs::read_to_string(&file).unwrap(),
            original.replace("before", "after")
        );
        let reopened = rpm_core::document::Document::load(&file).unwrap();
        assert_eq!(
            reopened.data.pointer(config::CHANNELS).unwrap()[0][legacy],
            "after"
        );
    }
}

/// 首次进入和从已有文件新建都从未绑定、无演示业务内容的草稿开始。
#[test]
fn new_document_has_no_demo_values() {
    let dir = tempfile::tempdir().unwrap();
    let mut empty = Session::new(dir.path().to_owned(), None, |_| None);
    let mut loaded = open(dir.path());
    for state in [
        empty.poll(0)["state"].clone(),
        act(&mut loaded, "new", json!({}))["state"].clone(),
    ] {
        assert!(state["path"].is_null());
        assert_eq!(state["dirty"], false);
        assert_eq!(state["raw"]["monitor.target"], "");
        assert!(!state["raw"].to_string().contains("notepad.exe"));
        assert!(
            state["rows"]
                .as_object()
                .unwrap()
                .values()
                .all(|row| row == &json!([]))
        );
        for event in config::EVENTS {
            for field in ["title", "content"] {
                assert_eq!(state["raw"][format!("push.templates.{event}.{field}")], "");
            }
            assert_eq!(
                state["raw"][format!("push.templates.{event}.enable")],
                false
            );
        }
    }
    assert_eq!(
        act(&mut empty, "launch_cli", json!({}))["code"],
        "validation_failed"
    );
    assert_eq!(
        config::read(&dir.path().join("config.yaml")).unwrap(),
        config::EXAMPLE
    );
}

/// 轮询状态单调，过期编辑和跨文档命令被拒绝。
#[test]
fn edit_save_and_stale_command() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    let state = s.poll(0)["state"].clone();
    assert_eq!(state["raw"]["monitor.target"], "notepad.exe");
    assert!(s.poll(1)["state"].is_null());
    let r = edit(&mut s, "monitor.target", Value::Null, json!("worker.exe"));
    assert_eq!(r["status"], "ok");
    assert_eq!(r["state"]["dirty"], true);
    let stale = json!({"request_id":"r","document":state["document"],"type":"action","name":"save","payload":{},"acknowledged_seq":0});
    assert_eq!(s.dispatch(stale.clone())["status"], "error");
    assert_eq!(act(&mut s, "save", json!({}))["state"]["dirty"], false);
    assert!(
        config::read(&dir.path().join("config.yaml"))
            .unwrap()
            .contains("worker.exe")
    );
    let next = act(&mut s, "new", json!({}));
    assert_ne!(next["state"]["document"], state["document"]);
    assert_eq!(s.dispatch(stale)["code"], "stale_document");
}

/// 关闭提示允许取消，外部编辑后保存不得覆盖磁盘版本。
#[test]
fn dirty_close_and_disk_conflict() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    edit(&mut s, "log.max_log_files", Value::Null, json!("8"));
    let txn = act(&mut s, "close", json!({}))["state"]["transaction"].clone();
    assert_eq!(txn["kind"], "close");
    assert!(!s.exit_requested);
    let reply=s.dispatch(json!({"request_id":"c","type":"confirm","transaction_id":txn["id"],"revision":txn["revision"],"document":txn["document"],"choice":"cancel"}));
    assert!(reply["state"]["transaction"].is_null());
    let path = dir.path().join("config.yaml");
    fs::write(&path, "monitor: {target: other.exe}\n").unwrap();
    let r = act(&mut s, "save", json!({}));
    assert_eq!(r["state"]["transaction"]["kind"], "conflict");
    assert_eq!(
        fs::read_to_string(path).unwrap(),
        "monitor: {target: other.exe}\n"
    );
}

/// 稳定身份跟随条目移动，移除后不再接受编辑。
#[test]
fn row_identity_and_secret_fields() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    let key = "push.push_channel_settings.channels";
    let first = act(
        &mut s,
        "list_add",
        json!({"list":"channels","provider":"bark"}),
    )["state"]["rows"][key][0]
        .clone();
    act(
        &mut s,
        "list_add",
        json!({"list":"channels","provider":"telegram"}),
    );
    let r = edit(
        &mut s,
        &format!("{key}.token"),
        first.clone(),
        json!("fixture"),
    );
    assert!(
        r["state"]["sensitive"]
            .as_array()
            .unwrap()
            .contains(&json!(format!("{key}[{}].token", first.as_str().unwrap())))
    );
    let r = act(
        &mut s,
        "list_move",
        json!({"list":"channels","item_id":first,"offset":1}),
    );
    assert_eq!(r["state"]["rows"][key][1], first);
    act(
        &mut s,
        "list_delete",
        json!({"list":"channels","item_id":first}),
    );
    assert_eq!(
        edit(&mut s, &format!("{key}.token"), first, json!("old"))["status"],
        "error"
    );
}

/// 模板预览只使用模拟数据，不触发捕获和推送。
#[test]
fn preview_without_delivery() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    let r = act(&mut s, "preview", json!({"template_key":"on_end"}));
    let preview = &r["state"]["page_data"]["preview"];
    assert_eq!(preview["conditions"]["channels"], false);
    assert!(preview["content"].as_str().unwrap().contains("notepad.exe"));
}

/// 外发测试在确认之前不得创建工作进程，编辑后使旧确认失效。
#[test]
fn notify_requires_current_confirmation() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    let first = act(
        &mut s,
        "list_add",
        json!({"list":"channels","provider":"custom"}),
    );
    let key = "push.push_channel_settings.channels";
    let id = first["state"]["rows"][key][0].clone();
    edit(
        &mut s,
        &format!("{key}.url"),
        id,
        json!("http://127.0.0.1:1"),
    );
    let r = act(&mut s, "prepare_test", json!({"kind":"notify"}));
    let txn = &r["state"]["test"];
    assert_eq!(txn["phase"], "awaiting_parameters");
    let send = act(
        &mut s,
        "select_test",
        json!({"parameters":{},"transaction_id":txn["transaction_id"]}),
    );
    assert_eq!(send["state"]["test"]["phase"], "awaiting_send");
    assert_eq!(send["state"]["test"]["active"], false);
    edit(&mut s, "monitor.target", Value::Null, json!("worker.exe"));
    let stale=s.dispatch(json!({"type":"confirm","request_id":"c","transaction_id":txn["transaction_id"],"revision":txn["revision"],"document":txn["document"],"choice":"send"}));
    assert_eq!(stale["status"], "error");
    assert!(stale["state"]["test"].is_null());
}

/// 上传图片必须来自本次原生选择，不能注入任意路径。
#[test]
fn upload_rejects_unselected_path() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    let hosts = act(&mut s, "list_add", json!({"list":"image_host"}));
    let id = &hosts["state"]["rows"]["push.screenshot.image_host"][0];
    let request = act(&mut s, "prepare_test", json!({"kind":"upload"}));
    let txn = &request["state"]["test"]["transaction_id"];
    let r = act(
        &mut s,
        "select_test",
        json!({"transaction_id":txn,"parameters":{"image_path":"fake.png","host_item_id":id}}),
    );
    assert_eq!(r["code"], "invalid_test_parameters");
    assert_eq!(
        act(&mut s, "cancel_test", json!({"transaction_id":txn}))["status"],
        "ok"
    );
}

/// 在同一次保存中混合列表、布尔值与新建配置，重新打开后仍是相同字段类型。
#[test]
fn save_and_reopen_mixed_form() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = open(dir.path());
    let add = act(
        &mut s,
        "list_add",
        json!({"list":"channels","provider":"smtp"}),
    );
    let key = "push.push_channel_settings.channels";
    let id = &add["state"]["rows"][key][0];
    for (field, value) in [
        ("host", json!("smtp.invalid")),
        ("user", json!("demo")),
        ("port", json!("465")),
        ("ssl", json!(true)),
        ("password", json!("fixture")),
    ] {
        let result = edit(&mut s, &format!("{key}.{field}"), id.clone(), value);
        assert_eq!(result["status"], "ok");
    }
    edit(
        &mut s,
        "push.templates.on_end.capture_screenshot",
        Value::Null,
        json!(false),
    );
    let save = act(&mut s, "save", json!({}));
    assert_eq!(save["code"], "saved", "{}", save["state"]["diagnostics"]);
    let path = dir.path().join("config.yaml");
    let raw = config::parse(&config::read(&path).unwrap()).unwrap();
    let channel = &raw.pointer(config::CHANNELS).unwrap()[0];
    assert_eq!(channel["port"], 465);
    assert_eq!(channel["ssl"], true);
    assert_eq!(
        raw["push"]["templates"]["on_end"]["capture_screenshot"],
        false
    );
}

/// 新建文档的保存选择器被取消时不得退出，也不能偷偷生成默认配置。
#[test]
fn save_and_close_can_be_cancelled() {
    let dir = tempfile::tempdir().unwrap();
    let mut s = Session::new(dir.path().to_owned(), None, |_| None);
    edit(&mut s, "monitor.target", Value::Null, json!("changed.exe"));
    let reply = act(&mut s, "close", json!({}));
    let t = &reply["state"]["transaction"];
    let reply=s.dispatch(json!({"type":"confirm","request_id":"c","transaction_id":t["id"],"document":t["document"],"revision":t["revision"],"choice":"save"}));
    assert_eq!(reply["code"], "cancelled");
    assert!(!s.exit_requested);
    assert!(reply["state"]["dirty"] == true);
    assert!(!dir.path().join("config.yaml").exists());
}
