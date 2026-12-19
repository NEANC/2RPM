//! 2RPM 桌面端和命令行共享的配置与运行逻辑。
pub mod config;
pub mod document;
#[cfg(windows)]
pub mod identity;
mod retention;
mod runtime;
pub use runtime::{log_directory, references_capture, run, verify};

/// 安装版和便携版的 current 目录随版本切换，用户文件放在不被替换的上一级。
pub fn data_directory(bin: &std::path::Path) -> &std::path::Path {
    if bin
        .file_name()
        .is_some_and(|name| name.eq_ignore_ascii_case("current"))
        && let Some(parent) = bin.parent()
        && bin.join("sq.version").is_file()
        && parent.join("Update.exe").is_file()
    {
        return parent;
    }
    bin
}

/// 使用共享读锁标识正在运行的打包程序，无需创建额外文件。
pub fn running_package(root: &std::path::Path) -> std::io::Result<std::fs::File> {
    let manifest = std::fs::File::open(root.join("current/sq.version"))?;
    manifest.try_lock_shared()?;
    Ok(manifest)
}
