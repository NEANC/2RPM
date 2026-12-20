//! 测试事务绑定操作类型、文档修订号、原生选择和用户确认。
use crate::{
    editor::{Editor, Outcome},
    worker::{Worker, failure},
};
use base64::{Engine, engine::general_purpose::STANDARD};
use rpm_core::config::{CHANNELS, HOSTS};
use serde_json::{Value, json};
use std::{fs::File, io::Read, path::PathBuf};

#[derive(Default)]
pub(crate) struct TestFlow {
    pub view: Value,
    selected: Option<(PathBuf, Vec<u8>)>,
    job: Value,
    worker: Option<Worker>,
    preview: Option<String>,
}

impl TestFlow {
    /// 只在原生文件选择器确认后读取图片，并锁定所选字节。
    pub fn choose(
        &mut self,
        context: &Value,
        picker: fn(&str) -> Option<PathBuf>,
    ) -> Option<PathBuf> {
        if self.view["kind"] != "upload"
            || self.view["phase"] != "awaiting_parameters"
            || !self.matches(context)
        {
            return None;
        }
        self.selected = None;
        let path = picker("image")?;
        let mut bytes = vec![];
        File::open(&path)
            .ok()?
            .take(24 * 1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .ok()?;
        if bytes.len() > 24 * 1024 * 1024
            || !(bytes.starts_with(b"\x89PNG\r\n\x1a\n") || bytes.starts_with(b"\xff\xd8\xff"))
        {
            return None;
        }
        self.selected = Some((path.clone(), bytes));
        Some(path)
    }

    /// 不允许通过预览标识读取文件系统。
    pub fn preview(&self, id: &str) -> Option<String> {
        if self.view["result"]["preview_id"] == id {
            self.preview.clone()
        } else {
            None
        }
    }

    /// 准备一次新测试，旧的图像和凭据不跨事务共享。
    pub fn prepare(&mut self, kind: &str, document: Value, revision: u64, version: u64) -> Outcome {
        if self.worker.is_some() || self.view["stage"] == "preparing" {
            return Err("test_busy");
        }
        if !matches!(kind, "notify" | "capture" | "upload") {
            return Err("invalid_test_parameters");
        }
        *self = Self::default();
        self.view = json!({"kind":kind,"stage":"preparing","phase":"awaiting_parameters","active":false,"visible":false,
            "transaction_id":format!("test-{version}"),"document":document,"revision":revision,"options":[],"result":null});
        Ok("prepared")
    }

    /// 只接收当前文档修订和当前测试的确认。
    fn matches(&self, c: &Value) -> bool {
        ["transaction_id", "document", "revision"]
            .iter()
            .all(|key| self.view[key] == c[key])
    }

    /// 验证选项。只有本地截图可以直接开始，所有外发都需要第二次确认。
    pub fn select(&mut self, p: &Value, editor: &Editor, data: &Value) -> Outcome {
        if self.view["phase"] != "awaiting_parameters"
            || self.view["transaction_id"] != p["transaction_id"]
        {
            return Err("test_stale");
        }
        let params = &p["parameters"];
        match self.view["kind"].as_str() {
            Some("capture") => {
                if !matches!(params["source"].as_str(), Some("window" | "adb"))
                    || params["target"]
                        .as_str()
                        .is_none_or(|s| s.trim().is_empty())
                {
                    return Err("invalid_test_parameters");
                }
                self.job =
                    json!({"kind":"capture","source":params["source"],"target":params["target"]});
                return self.start();
            }
            Some("notify") => {
                let channels = data
                    .pointer(CHANNELS)
                    .and_then(Value::as_array)
                    .filter(|list| !list.is_empty())
                    .ok_or("incomplete")?;
                rpm_notification::bridge::validate(data).map_err(|_| "incomplete")?;
                self.job = json!({"kind":"notify","channels":channels});
            }
            Some("upload") => {
                let (path, bytes) = self.selected.as_ref().ok_or("invalid_test_parameters")?;
                if params["image_path"] != json!(path) {
                    return Err("invalid_test_parameters");
                }
                let i = editor.index(
                    HOSTS,
                    params["host_item_id"]
                        .as_str()
                        .ok_or("invalid_test_parameters")?,
                )?;
                let host = &data.pointer(HOSTS).ok_or("invalid_test_parameters")?[i];
                rpm_capture::validate(&json!({"push":{"screenshot":{"image_host":[host]}}}))
                    .map_err(|_| "incomplete")?;
                self.job = json!({"kind":"upload","host":host,"image":STANDARD.encode(bytes)});
                self.selected = None;
            }
            _ => return Err("test_stale"),
        }
        self.view["phase"] = json!("awaiting_send");
        self.view["options"] = json!(["send", "cancel"]);
        Ok("awaiting_send")
    }

    /// 发送确认不可重复使用。
    pub fn confirm(&mut self, c: &Value) -> Outcome {
        if self.view["phase"] != "awaiting_send" || !self.matches(c) {
            return Err("test_stale");
        }
        match c["choice"].as_str() {
            Some("send") => self.start(),
            Some("cancel") => {
                *self = Self::default();
                Ok("cancelled")
            }
            _ => Err("invalid_choice"),
        }
    }

    /// 创建子进程并将视图切换为等待结果。
    fn start(&mut self) -> Outcome {
        let worker = Worker::start(self.job.take())?;
        self.worker = Some(worker);
        self.view["request_id"] = self.view["transaction_id"].clone();
        self.view["phase"] = Value::Null;
        self.view["stage"] = json!("running");
        self.view["active"] = json!(true);
        self.view["options"] = json!([]);
        Ok("started")
    }

    /// 准备阶段可以撤销，运行中的请求按实际请求标识终止。
    pub fn cancel(&mut self, p: &Value) -> Outcome {
        if self.worker.is_some() && p["active_request_id"] == self.view["request_id"] {
            let mut result = failure("测试已取消");
            result["status"] = json!("cancelled");
            if self.view["kind"] == "notify" {
                result["solution"] = json!("已发出的消息无法撤回，请先核对收件端。");
            }
            self.finish(result);
        } else if self.view["stage"] == "preparing"
            && p["transaction_id"] == self.view["transaction_id"]
        {
            *self = Self::default();
        } else {
            return Err("test_stale");
        }
        Ok("cancelled")
    }

    /// 将子进程输出接入正常的 Vue 轮询链路。
    pub fn poll(&mut self) -> bool {
        if let Some(mut value) = self.worker.as_mut().and_then(Worker::poll) {
            if self.view["kind"] == "notify" && value.get("channels").is_none() {
                value["status"] = json!("unknown");
                value["solution"] = json!("请先核对收件端，避免重复发送。");
            }
            self.finish(value);
            true
        } else {
            false
        }
    }

    /// 结果只保存预览标识，单独请求时才传输图像字节。
    fn finish(&mut self, mut result: Value) {
        self.worker = None;
        for key in ["document", "revision", "kind", "request_id"] {
            result[key] = self.view[key].clone();
        }
        self.preview = result
            .as_object_mut()
            .and_then(|map| map.remove("preview"))
            .and_then(|v| v.as_str().map(str::to_owned));
        if self.preview.is_some() {
            result["preview_id"] = self.view["request_id"].clone();
        }
        self.view["result"] = result;
        self.view["active"] = json!(false);
        self.view["visible"] = json!(true);
        self.view["stage"] = json!("finished");
    }
}

/// 发送确认只消费一次，过期的取消标识不能终止新请求。
#[test]
fn notify_confirmation_is_single_use() {
    let mut flow = TestFlow::default();
    let data = json!({"push":{"push_channel_settings":{"channels":[{"provider":"custom","url":"http://127.0.0.1:1"}]}}});
    let editor = Editor::new(&data);
    flow.prepare("notify", json!("draft"), 1, 2).unwrap();
    let confirm =
        json!({"document":"draft","revision":1,"transaction_id":"test-2","choice":"send"});
    flow.select(&confirm, &editor, &data).unwrap();
    assert_eq!(flow.confirm(&confirm), Ok("started"));
    assert_eq!(flow.confirm(&confirm), Err("test_stale"));
    assert_eq!(
        flow.cancel(&json!({"active_request_id":"test-1"})),
        Err("test_stale")
    );
    flow.cancel(&json!({"active_request_id":"test-2"})).unwrap();
    assert_eq!(flow.view["result"]["status"], "cancelled");
    assert!(flow.worker.is_none() && flow.job.is_null());
}
