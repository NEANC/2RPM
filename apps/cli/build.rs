#[path = "../../tools/rust_identity.rs"]
mod identity;

/// 将产品名称、版本和 CLI 组件身份编入 Windows 可执行文件。
fn main() {
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        tauri_winres::WindowsResource::new()
            .set("ProductName", "2RPM")
            .set("FileDescription", "2RPM CLI")
            .append_rc_content(&identity::resource("cli"))
            .compile()
            .expect("编译 CLI 资源");
    }
}
