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

/// 找到本次窗口内已注册 OLE 拖放的子窗口，不读取接口内容。
unsafe extern "system" fn registered(hwnd: HWND, found: isize) -> i32 {
    let key = "OleDropTargetInterface\0"
        .encode_utf16()
        .collect::<Vec<_>>();
    // SAFETY: 枚举是同步的，调用方的标记在整个枚举期间有效。
    unsafe {
        let present = !GetPropW(hwnd, key.as_ptr()).is_null();
        *(found as *mut bool) = present;
        (!present) as i32
    }
}

/// 双击和拖到程序图标都进入主窗口，预览期间不得写入或强制弹出选取框。
#[test]
fn opens_main_window_before_migrating() {
    let dir = tempdir().unwrap();
    let input = "monitor_settings: {process_name: Demo.exe, monitor_loop_interval: 275}";
    let src = dir.path().join("原始 配置.YmL");
    fs::write(&src, input).unwrap();
    for paths in [vec![src.clone()], vec![]] {
        let mut child = Command::new(env!("CARGO_BIN_EXE_rpm-config-migrator"))
            .current_dir(dir.path())
            .args(paths)
            .spawn()
            .unwrap();
        let Some(hwnd) = wait_for(child.id(), "2RPM 旧版配置迁移器") else {
            let _ = child.kill();
            panic!("未显示主窗口")
        };
        sleep(Duration::from_millis(800));
        // SAFETY: 确认本次启动的主窗口未被模态文件框阻塞后请求关闭。
        let (enabled, drop_target) = unsafe {
            let enabled = GetWindowLongW(hwnd, GWL_STYLE) as u32 & WS_DISABLED == 0;
            let mut drop_target = false;
            EnumChildWindows(hwnd, Some(registered), (&raw mut drop_target) as isize);
            PostMessageW(hwnd, WM_CLOSE, 0, 0);
            (enabled, drop_target)
        };
        if wait_timeout::ChildExt::wait_timeout(&mut child, Duration::from_secs(6))
            .unwrap()
            .is_none()
        {
            let _ = child.kill();
            panic!("无法关闭主窗口");
        }
        assert!(enabled);
        assert!(drop_target, "WebView2 子窗口没有注册文件拖放");
        assert!(child.wait().unwrap().success());
        assert_eq!(fs::read_to_string(&src).unwrap(), input);
        assert_eq!(
            fs::read_dir(dir.path()).unwrap().count(),
            1,
            "未确认时不能生成副本"
        );
    }
}
