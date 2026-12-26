//! 只操作本测试启动的进程。测试需要 Windows 交互式桌面。
use std::{
    fs,
    process::Command,
    thread::sleep,
    time::{Duration, Instant},
};
use tempfile::tempdir;
use windows_sys::Win32::{Foundation::HWND, UI::WindowsAndMessaging::*};

/// 根据窗口标题和启动进程 ID 等待原生窗口，避免关闭用户已有窗口。
fn wait_for(pid: u32, title: &str) -> Option<HWND> {
    let deadline = Instant::now() + Duration::from_secs(12);
    let title = title.encode_utf16().chain([0]).collect::<Vec<_>>();
    while Instant::now() < deadline {
        let mut owner = 0;
        // SAFETY: 标题为零结尾缓冲区，仅检查本次启动的可见窗口。
        unsafe {
            let hwnd = FindWindowW(std::ptr::null(), title.as_ptr());
            if !hwnd.is_null() && IsWindowVisible(hwnd) != 0 {
                GetWindowThreadProcessId(hwnd, &mut owner);
                if owner == pid {
                    return Some(hwnd);
                }
            }
        }
        sleep(Duration::from_millis(40));
    }
    None
}

/// 混合批量拖入、已有文件保护、未运行程序、继续选择及取消。
#[test]
fn batch_and_select_again() {
    let dir = tempdir().unwrap();
    let cwd = dir.path();
    let samples = [
        (
            "进程.YmL",
            "monitor_settings: {process_name: Demo.exe, monitor_loop_interval: 275}",
        ),
        ("保留.yaml", "monitor: {target: A.exe}"),
        (
            "错误.yaml",
            "monitor: {target: A.exe}\npush: {templates: {on_end: {content: '{PRIVATE}'}}}",
        ),
        (
            "计划 任务.yaml",
            r"monitor: {monitor_mode: task_scheduler}
task: {task_name: '\分组\测试'}",
        ),
        (
            "启动.yaml",
            r"monitor: {mode: launch, target: '.\不会执行.cmd'}",
        ),
    ];
    for (name, input) in samples {
        fs::write(cwd.join(name), input).unwrap();
    }
    fs::write(cwd.join("保留.v5.yaml"), "已有内容").unwrap();
    fs::write(cwd.join("不会执行.cmd"), r#"@echo Fail > "%~dp0ran""#).unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_rpm-config-migrator"))
        .current_dir(cwd)
        .args(samples.map(|(name, _)| name))
        .spawn()
        .unwrap();
    let Some(result) = wait_for(child.id(), "2RPM 旧版配置迁移器") else {
        let _ = child.kill();
        panic!("未显示结果窗口")
    };
    let mut buffer = [0u16; 4096];
    // SAFETY: 系统复制 WM_GETTEXT 文本，按钮 ID 取自本工具的资源文件。
    let len = unsafe {
        let count = SendMessageW(
            GetDlgItem(result, 102),
            WM_GETTEXT,
            buffer.len(),
            buffer.as_mut_ptr() as isize,
        );
        PostMessageW(result, WM_COMMAND, IDRETRY as usize, 0);
        count as usize
    };
    let Some(picker) = wait_for(child.id(), "选择 2RPM v3 / v4 配置文件（可多选）")
    else {
        let _ = child.kill();
        panic!("未显示文件选择框")
    };
    // SAFETY: 已验证窗口属于本次启动的进程。
    unsafe {
        PostMessageW(picker, WM_CLOSE, 0, 0);
    }
    if wait_timeout::ChildExt::wait_timeout(&mut child, Duration::from_secs(5))
        .unwrap()
        .is_none()
    {
        let _ = child.kill();
        panic!("取消后未退出");
    }
    assert!(child.wait().unwrap().success());
    let report = String::from_utf16_lossy(&buffer[..len]);
    assert!(
        report.contains("已存在") && report.contains("on_end") && !report.contains("PRIVATE"),
        "{report}"
    );
    for (name, input) in samples {
        assert_eq!(fs::read_to_string(cwd.join(name)).unwrap(), input);
    }
    assert_eq!(
        fs::read_to_string(cwd.join("保留.v5.yaml")).unwrap(),
        "已有内容"
    );
    for success in ["进程", "计划 任务", "启动"] {
        assert!(cwd.join(format!("{success}.v5.yaml")).exists());
    }
    assert_eq!(fs::read_dir(cwd).unwrap().count(), 10);
}
