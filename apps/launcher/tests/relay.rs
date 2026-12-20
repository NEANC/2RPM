//! 在独立目录中用当前测试二进制模拟版本化 CLI。
use std::{
    env, fs,
    io::{Read, Write},
    process::{self, Command, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::Duration,
};
use tempfile::TempDir;
use windows_sys::Win32::System::Console::{
    CTRL_C_EVENT, GenerateConsoleCtrlEvent, GetConsoleProcessList, SetConsoleCtrlHandler,
};

const CONFIG: &str = "配置 目录\\双引号\"与空格\\";
static INTERRUPTED: AtomicBool = AtomicBool::new(false);

/// 子进程单独记录控制事件，以自定义退出码证明启动器等到了它。
unsafe extern "system" fn on_interrupt(event: u32) -> i32 {
    INTERRUPTED.store(event == CTRL_C_EVENT, Ordering::SeqCst);
    1
}

/// 模拟 CLI，保留全部原始参数、重定向和异常退出码。
#[test]
fn child() {
    let Ok(mode) = env::var("RPM_RELAY_TEST") else {
        return;
    };
    if mode == "interrupt" {
        let mut pids = [0; 3];
        // SAFETY: 仅在隔离的隐藏控制台确实只有启动器和模拟 CLI 时触发事件。
        unsafe {
            assert_eq!(GetConsoleProcessList(pids.as_mut_ptr(), 3), 2);
            assert_ne!(SetConsoleCtrlHandler(Some(on_interrupt), 1), 0);
            assert_ne!(GenerateConsoleCtrlEvent(CTRL_C_EVENT, 0), 0);
        }
        for _ in 0..100 {
            if INTERRUPTED.load(Ordering::SeqCst) {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        assert!(INTERRUPTED.load(Ordering::SeqCst));
    } else {
        let args: Vec<_> = env::args().skip(1).collect();
        assert_eq!(
            args,
            ["--exact", "child", "--nocapture", "--skip", CONFIG, ""]
        );
        let mut input = String::new();
        std::io::stdin().read_to_string(&mut input).unwrap();
        print!("收到 {input}");
        std::io::stdout().flush().unwrap();
        eprintln!("诊断");
        assert!(env::current_dir().unwrap().ends_with("外部目录"));
    }
    process::exit(37);
}

/// 每个用例都有独立的双层中文目录，外部工作目录不得影响版本选择。
fn sandbox() -> TempDir {
    let temp = tempfile::Builder::new()
        .prefix("便携 测试")
        .tempdir()
        .unwrap();
    let path = temp.path();
    fs::create_dir(path.join("current")).unwrap();
    fs::create_dir(path.join("外部目录")).unwrap();
    fs::copy(env!("CARGO_BIN_EXE_2RPM-Launcher"), path.join("2RPM.exe")).unwrap();
    fs::copy(env::current_exe().unwrap(), path.join("current/2RPM.exe")).unwrap();
    temp
}

/// 从任意路径转发参数，标准流与退出码保持一致。
#[test]
fn forwards_arguments_streams_and_exit_code() {
    let dir = sandbox();
    let mut launcher = Command::new(dir.path().join("2RPM.exe"))
        .args(["--exact", "child", "--nocapture", "--skip", CONFIG, ""])
        .current_dir(dir.path().join("外部目录"))
        .env("RPM_RELAY_TEST", "stdio")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    launcher
        .stdin
        .take()
        .unwrap()
        .write_all("管道测试".as_bytes())
        .unwrap();
    let reply = launcher.wait_with_output().unwrap();
    assert_eq!(reply.status.code(), Some(37), "{reply:?}");
    assert!(
        String::from_utf8(reply.stdout)
            .unwrap()
            .contains("收到 管道测试")
    );
    assert!(String::from_utf8(reply.stderr).unwrap().contains("诊断"));
}

/// 隐藏的独立控制台不会把测试中断发送给当前终端。
#[test]
fn waits_for_interrupted_cli() {
    let dir = sandbox();
    let status = Command::new("powershell.exe")
        .args(["-NoProfile","-NonInteractive","-Command",
            "$app = Start-Process -FilePath $env:RPM_LAUNCHER -ArgumentList '--exact child' -WindowStyle Hidden -PassThru -Wait; exit $app.ExitCode"])
        .env("RPM_RELAY_TEST", "interrupt")
        .env("RPM_LAUNCHER", dir.path().join("2RPM.exe"))
        .status().unwrap();
    assert_eq!(status.code(), Some(37));
}

/// 缺少版本目录时不能在 PATH 或用户工作目录中尝试其他程序。
#[test]
fn missing_cli_is_an_error() {
    let dir = sandbox();
    fs::remove_file(dir.path().join("current/2RPM.exe")).unwrap();
    let out = Command::new(dir.path().join("2RPM.exe")).output().unwrap();
    assert_eq!(out.status.code(), Some(1));
    assert!(String::from_utf8(out.stderr).unwrap().contains("current"));
}
