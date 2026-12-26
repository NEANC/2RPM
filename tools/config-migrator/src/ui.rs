//! Windows 原生多选框和可滚动的只读迁移报告。
use std::{
    path::PathBuf,
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::HWND, System::LibraryLoader::GetModuleHandleW, UI::WindowsAndMessaging::*,
};

/// 创建任何窗口前启用系统 DPI 缩放。
pub(super) fn init() {
    // SAFETY: 无参数，进程启动时只调用一次。
    unsafe {
        SetProcessDPIAware();
    }
}

/// 返回明确选择的文件，取消时不处理任何目录。
pub(super) fn choose() -> Option<Vec<PathBuf>> {
    rfd::FileDialog::new()
        .set_title("选择 2RPM v3 / v4 配置文件（可多选）")
        .add_filter("YAML 配置文件", &["yaml", "yml"])
        .pick_files()
}

/// 把 Rust 字符串交给同步的 Win32 文本接口。
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

/// 初始化时复制报告内容，按钮与关闭事件只返回用户选择。
unsafe extern "system" fn dialog(hwnd: HWND, msg: u32, w: usize, l: isize) -> isize {
    // SAFETY: 仅由下方同步 DialogBoxParamW 调用，传入的两段文本活到对话框关闭。
    unsafe {
        match msg {
            WM_INITDIALOG => {
                let text = &*(l as *const [Vec<u16>; 2]);
                SetDlgItemTextW(hwnd, 101, text[0].as_ptr());
                SetDlgItemTextW(hwnd, 102, text[1].as_ptr());
                let icon = LoadIconW(GetModuleHandleW(null()), 32512 as *const u16);
                SendMessageW(hwnd, WM_SETICON, ICON_SMALL as usize, icon as isize);
                SendMessageW(hwnd, WM_NEXTDLGCTL, GetDlgItem(hwnd, IDOK) as usize, 1);
                0
            }
            WM_COMMAND if matches!(w as u16 as i32, IDOK | IDCANCEL | IDRETRY) => {
                EndDialog(hwnd, w as u16 as isize);
                1
            }
            WM_CLOSE => {
                EndDialog(hwnd, IDCANCEL as isize);
                1
            }
            _ => 0,
        }
    }
}

/// 显示本次结果，按“继续选择”才开始下一批。
pub(super) fn again(summary: &str, report: &str) -> bool {
    let text = [wide(summary), wide(report)];
    // SAFETY: 资源 100 来自 dialog.rc，参数在整个模态调用期间有效。
    let result = unsafe {
        DialogBoxParamW(
            GetModuleHandleW(null()),
            100 as *const u16,
            null_mut(),
            Some(dialog),
            &text as *const _ as isize,
        )
    };
    if result == -1 {
        rfd::MessageDialog::new()
            .set_title("2RPM 旧版配置迁移器")
            .set_description(format!("{summary}\r\n\r\n{report}"))
            .show();
    }
    result == IDRETRY as isize
}
