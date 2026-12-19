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
