use serde_json::{Value, json};
use std::{
    io::{Read, Write},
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
        let mut buf = [0u8; 8192];
        let size = conn.read(&mut buf).unwrap();
        conn.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            .unwrap();
        String::from_utf8_lossy(&buf[..size]).into_owned()
    });
    let result = request(json!({"kind":"notify","channels":[{"provider":"custom","url":url}]}));
    assert_eq!(result["status"], "success");
    assert!(!result.to_string().contains("private-endpoint"));
    assert!(server.join().unwrap().contains("2RPM 通知测试"));
}
