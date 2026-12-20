#[path = "../../tools/rust_identity.rs"]
mod identity;

/// 独立的组件标识用于识别可被便携升级替换的根目录文件。
fn main() {
    tauri_winres::WindowsResource::new()
        .set("ProductName", "2RPM")
        .set("FileDescription", "2RPM Portable CLI Launcher")
        .append_rc_content(&identity::resource("launcher"))
        .compile()
        .expect("编译启动器资源");
}
