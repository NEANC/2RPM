//! 配置界面的状态和命令处理，测试无需启动 WebView。
mod editor;
mod pages;
pub mod session;
mod test_flow;
mod update;
pub use update::refresh_launcher;
pub mod worker;
