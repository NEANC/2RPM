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
    child: Option<Child>,
    response: Receiver<Value>,
    started: Instant,
    window_preview: bool,
}

impl Worker {
    /// 从当前 GUI 可执行文件启动一次性工作进程。
    pub(crate) fn start(payload: Value) -> Result<Self, &'static str> {
        let window_preview = payload["kind"] == "capture" && payload["source"] == "window";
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
            child: Some(child),
            response: rx,
            started: Instant::now(),
            window_preview,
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
    /// 网络请求立即终止。仅窗口预览在后台留出还原窗口的时间，不阻塞界面。
    fn drop(&mut self) {
        let mut child = self.child.take().unwrap();
        if child.try_wait().ok().flatten().is_some() {
            return;
        }
        if self.window_preview {
            thread::spawn(move || {
                let deadline = Instant::now() + Duration::from_secs(2);
                while Instant::now() < deadline {
                    if child.try_wait().ok().flatten().is_some() {
                        return;
                    }
                    thread::sleep(Duration::from_millis(40));
                }
                terminate(child);
            });
        } else {
            terminate(child);
        }
    }
}

/// 结束仍在运行的子进程并回收句柄。
fn terminate(mut child: Child) {
    let _ = child.kill();
    let _ = child.wait();
}

/// 只返回中文诊断，不回传请求数据。
pub(crate) fn failure(message: &str) -> Value {
    json!({"status":"failure","problem":message,"solution":"请检查参数、设备或网络连接后重试。"})
}

/// 只接受固定类型的请求，上传从管道接收选定图片，不接受任意磁盘路径。
fn process(input: &Value) -> Result<Value, String> {
    match input["kind"].as_str() {
        Some("notify") => rpm_notification::bridge::send_test(&input["channels"]),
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

#[cfg(test)]
#[path = "../../../tools/http_fixture.rs"]
mod http_fixture;

/// 失败回执只显示服务错误码，不能泄露地址、令牌或响应正文。
#[test]
fn notify_keeps_error_code_without_body_or_credentials() {
    use std::{io::Write, net::TcpListener};
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!(
        "http://{}/?access_token=private-token",
        listener.local_addr().unwrap()
    );
    let server = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let request = http_fixture::read_request(&stream);
        assert!(request.contains("timestamp=") && request.contains("sign="));
        let body = r#"{"errcode":310000,"errmsg":"private-body"}"#;
        write!(
            stream,
            "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        )
        .unwrap();
    });
    let result = process(&json!({"kind":"notify","channels":[{"provider":"dingtalk","webhook":url,"secret":"private-secret"}]})).unwrap();
    server.join().unwrap();
    assert_eq!(result["status"], "failure");
    assert!(
        result["channels"][0]["reason"]
            .as_str()
            .unwrap()
            .contains("310000"),
        "{result}"
    );
    assert!(!result.to_string().contains("private-"));
}

/// 取消阻塞中的网络测试时立即回收子进程，不能留在后台继续发送。
#[test]
fn cancelling_network_worker_reaps_child() {
    let mut child = Command::new("powershell.exe")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Start-Sleep -Seconds 30",
        ])
        .creation_flags(0x08000000)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut output = child.stdout.take().unwrap();
    let (_tx, response) = mpsc::channel();
    let started = Instant::now();
    drop(Worker {
        child: Some(child),
        response,
        started,
        window_preview: false,
    });
    assert_eq!(output.read(&mut [0; 1]).unwrap(), 0);
    assert!(started.elapsed() < Duration::from_secs(5));
}

/// 用本地子进程模拟临时还原后等待重绘，验证取消不会打断恢复步骤。
#[test]
fn cancelling_window_preview_allows_restoration() {
    use std::io::{BufRead, BufReader};
    let dir = tempfile::tempdir().unwrap();
    let mut child = Command::new("powershell.exe")
        .args([
            "-NoProfile", "-NonInteractive", "-Command",
            "Write-Output 'ready'; Start-Sleep -Milliseconds 300; [IO.File]::WriteAllText('restored', 'ok')",
        ])
        .current_dir(dir.path())
        .creation_flags(0x08000000)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut reader = BufReader::new(child.stdout.take().unwrap());
    let mut line = String::new();
    reader.read_line(&mut line).unwrap();
    assert_eq!(line.trim(), "ready");
    let (_tx, response) = mpsc::channel();
    drop(Worker {
        child: Some(child),
        response,
        started: Instant::now(),
        window_preview: true,
    });
    let restored = dir.path().join("restored");
    let deadline = Instant::now() + Duration::from_secs(3);
    while !restored.exists() && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(20));
    }
    assert!(restored.exists());
}
