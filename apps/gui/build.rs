#[path = "../../tools/rust_identity.rs"]
mod identity;

/// 将图标、清单和 Tauri 权限配置编译进 Windows 宿主。
fn main() {
    let windows =
        tauri_build::WindowsAttributes::new().append_rc_content(identity::resource("gui"));
    tauri_build::try_build(tauri_build::Attributes::new().windows_attributes(windows))
        .expect("编译 GUI 资源");
}
