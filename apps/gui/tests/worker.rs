use serde_json::{Value, json};
#[path = "../../../tools/http_fixture.rs"]
mod http_fixture;

/// 资源读取应识别当前 GUI，并拒绝把同一份文件当作 CLI。
#[test]
fn gui_component_is_not_a_cli() {
    let path = std::path::Path::new(env!("CARGO_BIN_EXE_2RPM-GUI"));
    assert_eq!(
        rpm_core::identity::version(path, "gui")
            .unwrap()
            .to_string(),
        env!("CARGO_PKG_VERSION")
    );
    assert!(rpm_core::identity::version(path, "cli").is_none());
}
use std::{
    io::Write,
    net::TcpListener,
    process::{Command, Stdio},
    thread,
};

/// 通过真实管道请求 GUI 的单次测试进程，不创建窗口。
fn request(data: Value) -> Value {
    let mut worker = Command::new(env!("CARGO_BIN_EXE_2RPM-GUI"))
        .arg("--internal-worker")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    serde_json::to_writer(worker.stdin.take().unwrap(), &data).unwrap();
    let reply = worker.wait_with_output().unwrap();
    assert!(reply.status.success());
    serde_json::from_slice(&reply.stdout).unwrap()
}

/// 未知来源、非图片输入与任意文件路径不会触发截图或者网络请求。
#[test]
fn worker_rejects_invalid_input() {
    for data in [
        json!({"kind":"capture","source":"invalid","target":"test"}),
        json!({"kind":"upload","path":"fake.png"}),
        json!({"kind":"upload","image":"MTIz"}),
    ] {
        assert_eq!(request(data)["status"], "failure");
    }
}

/// 固定测试消息只向本机回环服务投递，管道结果不含请求地址和凭据。
#[test]
fn worker_delivers_only_test_content() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/private-endpoint", listener.local_addr().unwrap());
    let server = thread::spawn(move || {
        let (mut conn, _) = listener.accept().unwrap();
        let request = http_fixture::read_request(&conn);
        conn.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            .unwrap();
        request
    });
    let result = request(json!({"kind":"notify","channels":[{"provider":"custom","url":url}]}));
    assert_eq!(result["status"], "success");
    assert!(!result.to_string().contains("private-endpoint"));
    let request = server.join().unwrap();
    let body: Value = serde_json::from_str(request.split_once("\r\n\r\n").unwrap().1).unwrap();
    assert_eq!(body["title"], "2RPM 通知测试");
}

/// 同一确认的多个通道只发送一次，超时后不得重试或回显凭据。
#[test]
fn worker_batches_channels_and_preserves_unknown_status() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = thread::spawn(move || {
        let mut paths = Vec::new();
        for _ in 0..2 {
            let (mut stream, _) = listener.accept().unwrap();
            let msg = http_fixture::read_request(&stream);
            let path = msg.split_whitespace().nth(1).unwrap();
            let status = if path == "/first" {
                "200 OK"
            } else {
                "504 Gateway Timeout"
            };
            write!(
                stream,
                "HTTP/1.1 {status}\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
            )
            .unwrap();
            paths.push(path.to_owned());
        }
        paths.sort();
        paths
    });
    let result = request(json!({"kind":"notify","channels":[
        {"provider":"custom","url":format!("{url}/first")},
        {"provider":"custom","url":format!("{url}/private")}
    ]}));
    assert_eq!(result["status"], "partial");
    assert_eq!(result["channels"][0]["status"], "success");
    assert_eq!(result["channels"][1]["status"], "unknown");
    assert!(!result.to_string().contains("private"));
    assert_eq!(server.join().unwrap(), ["/first", "/private"]);
}
