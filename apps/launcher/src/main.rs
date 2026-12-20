#![allow(non_snake_case)]

use std::{
    env, io,
    process::{self, Command},
};
use windows_sys::Win32::System::Console::{CTRL_BREAK_EVENT, CTRL_C_EVENT, SetConsoleCtrlHandler};

/// 系统同时通知同一控制台中的 CLI，启动器等待它退出，避免留下后台监视。
unsafe extern "system" fn wait_for_cli(event: u32) -> i32 {
    i32::from(matches!(event, CTRL_C_EVENT | CTRL_BREAK_EVENT))
}

/// 只按自身位置查找版本目录，不解析命令、不改变调用方的工作目录和标准流。
fn run() -> io::Result<i32> {
    let cli = env::current_exe()?
        .with_file_name("current")
        .join("2RPM.exe");
    // SAFETY: 静态回调仅判断控制事件，不占用锁，也不会将忽略信号的状态传给子进程。
    unsafe {
        SetConsoleCtrlHandler(Some(wait_for_cli), 1);
    }
    let status = Command::new(cli).args(env::args_os().skip(1)).status()?;
    Ok(status.code().unwrap_or(1))
}

/// 保留完整 Windows 退出码，程序缺失时只报告固定相对位置。
fn main() {
    process::exit(run().unwrap_or_else(|error| {
        eprintln!(r"无法启动 current\2RPM.exe，请检查便携包是否完整。{error}");
        1
    }));
}
