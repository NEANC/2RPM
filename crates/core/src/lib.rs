//! 2RPM 桌面端和命令行共享的配置与运行逻辑。
pub mod config;
pub mod document;
mod retention;
mod runtime;
pub use runtime::{log_directory, references_capture, run, verify};
