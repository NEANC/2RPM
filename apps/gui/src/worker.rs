//! 隔离截图与网络请求。管道只传本次操作所需数据，取消时回收子进程。
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::{
    io::{self, Read},
    os::windows::process::CommandExt,
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

pub(crate) struct Worker {
    child: Child,
    response: Receiver<Value>,
    started: Instant,
}

impl Worker {
    /// 从当前 GUI 可执行文件启动一次性工作进程。
    pub(crate) fn start(payload: Value) -> Result<Self, &'static str> {
        let mut child = Command::new(std::env::current_exe().map_err(|_| "test_unavailable")?)
            .arg("--internal-worker")
            .creation_flags(0x08000000)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "test_unavailable")?;
        let input = child.stdin.take().unwrap();
        let output = child.stdout.take().unwrap();
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            if serde_json::to_writer(input, &payload).is_ok()
                && let Ok(result) = serde_json::from_reader(output.take(64 * 1024 * 1024))
            {
                let _ = tx.send(result);
            }
        });
        Ok(Self {
            child,
            response: rx,
            started: Instant::now(),
        })
    }

    /// 轮询不会阻塞界面，超时后由析构回收。
    pub(crate) fn poll(&mut self) -> Option<Value> {
        match self.response.try_recv() {
            Ok(out) => Some(out),
            Err(mpsc::TryRecvError::Empty) if self.started.elapsed() < Duration::from_secs(120) => {
                None
            }
            _ => Some(failure("测试进程超时或未正常返回")),
        }
    }
}

impl Drop for Worker {
    /// 无论完成、取消或切换文档，都不保留后台子进程。
    fn drop(&mut self) {
        if self.child.try_wait().ok().flatten().is_none() {
            let _ = self.child.kill();
        }
        let _ = self.child.wait();
    }
}

/// 只返回中文诊断，不回传请求数据。
pub(crate) fn failure(message: &str) -> Value {
    json!({"status":"failure","problem":message,"solution":"请检查参数、设备或网络连接后重试。"})
}

/// 对每个通道发送固定测试正文，不执行用户模板中的截图或外部动作。
fn notify(channels: &[Value]) -> Value {
    let mut rows = vec![];
    let mut sent = 0;
    for channel in channels {
        let cfg = json!({"push":{"push_channel_settings":{"channels":[channel]},"templates":{"test":{"enable":true,"title":"2RPM 通知测试","content":"这是一条来自 2RPM 的测试消息。"}},"retry":{"max_count":1}}});
        let ok = rpm_notification::send(&cfg, "test", &json!({})).is_ok();
        if ok {
            sent += 1;
        }
        rows.push(json!({"provider":channel["provider"],"status":if ok{"success"}else{"failure"},"reason":if ok{""}else{"发送失败，请检查通道设置"}}));
    }
    let status = if sent == 0 {
        "failure"
    } else if sent == channels.len() {
        "success"
    } else {
        "partial"
    };
    json!({"status":status,"channels":rows})
}

/// 只接受固定类型的请求，上传从管道接收选定图片，不接受任意磁盘路径。
fn process(input: &Value) -> Result<Value, String> {
    match input["kind"].as_str() {
        Some("notify") => Ok(notify(input["channels"].as_array().ok_or("缺少测试通道")?)),
        Some("capture") => {
            let target = input["target"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .ok_or("缺少截图目标")?;
            let png = match input["source"].as_str() {
                Some("window") => rpm_capture::capture_window(target, "png")?,
                Some("adb") => rpm_capture::capture_adb(target, "png")?,
                _ => return Err("截图来源无效".into()),
            };
            Ok(
                json!({"status":"success","preview":format!("data:image/png;base64,{}",STANDARD.encode(png))}),
            )
        }
        Some("upload") => {
            let bytes = STANDARD
                .decode(input["image"].as_str().ok_or("缺少图片")?)
                .map_err(|_| "图片编码无效")?;
            let name = if bytes.starts_with(b"\x89PNG\r\n\x1a\n") {
                "test.png"
            } else if bytes.starts_with(b"\xff\xd8\xff") {
                "test.jpg"
            } else {
                return Err("只支持 PNG 或 JPEG 图片".into());
            };
            let url = rpm_capture::upload(&input["host"], bytes, name)?;
            Ok(json!({"status":"success","upload_url":url}))
        }
        _ => Err("未知测试类型".into()),
    }
}

/// 不初始化 WebView 或配置上下文，只处理一个受限的标准输入请求。
pub fn serve() {
    let input =
        serde_json::from_reader(io::stdin().lock().take(48 * 1024 * 1024)).unwrap_or(Value::Null);
    let result = process(&input).unwrap_or_else(|msg| failure(&msg));
    let _ = serde_json::to_writer(io::stdout().lock(), &result);
}
