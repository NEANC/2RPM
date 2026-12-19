//! 生成与原版读取器兼容的组件资源，供两个 Windows 构建脚本共用。
use std::{env, fs, path::PathBuf, process::Command};

/// 获取仓库提交和跟踪文件，源码归档没有 Git 时仍可构建。
fn git(args: &[&str]) -> Option<String> {
    let result = Command::new("git").args(args).output().ok()?;
    result
        .status
        .success()
        .then(|| String::from_utf8_lossy(&result.stdout).trim().to_owned())
}

/// 将身份写为 UTF-8 数据文件，避免资源编译器转码 JSON 字符串。
pub fn resource(component: &str) -> String {
    println!("cargo:rerun-if-env-changed=GITHUB_SHA");
    println!("cargo:rerun-if-changed=../../tools/rust_identity.rs");
    for name in [Some("HEAD".into()), git(&["symbolic-ref", "-q", "HEAD"])]
        .into_iter()
        .flatten()
    {
        if let Some(path) = git(&["rev-parse", "--git-path", &name]) {
            println!("cargo:rerun-if-changed={path}");
        }
    }
    let commit = env::var("GITHUB_SHA")
        .ok()
        .or_else(|| git(&["rev-parse", "HEAD"]))
        .filter(|s| s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        .unwrap_or_else(|| "source".to_owned());
    let arch = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("x86_64") => "AMD64",
        Ok("aarch64") => "ARM64",
        _ => "x86",
    };
    let version = env!("CARGO_PKG_VERSION");
    let path = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("2rpm-identity.json");
    let data = format!(
        r#"{{"architecture":"{arch}","commit":"{commit}","component":"{component}","product":"2RPM","tool":"Rust","version":"v{version}"}}"#
    );
    fs::write(&path, data).expect("写入组件身份");
    format!(
        r#"RPM_IDENTITY RCDATA "{}""#,
        path.display().to_string().replace('\\', "/")
    )
}
