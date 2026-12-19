//! 仅读取 Windows 可执行文件数据资源，不加载或运行候选程序的代码。
use std::{os::windows::ffi::OsStrExt, path::Path, ptr};
use windows_sys::Win32::{
    Foundation::FreeLibrary,
    System::LibraryLoader::{
        FindResourceW, LOAD_LIBRARY_AS_DATAFILE_EXCLUSIVE, LOAD_LIBRARY_AS_IMAGE_RESOURCE,
        LoadLibraryExW, LoadResource, LockResource, SizeofResource,
    },
};

/// 读取产品、工具、组件、架构和主版本均兼容的组件版本。
pub fn version(exe: &Path, component: &str) -> Option<semver::Version> {
    if !exe.is_absolute() || !exe.is_file() {
        return None;
    }
    let name: Vec<_> = exe.as_os_str().encode_wide().chain([0]).collect();
    // SAFETY: 路径以 NUL 结尾。仅映射资源，绝不解析导入表或调用入口。
    let module = unsafe {
        LoadLibraryExW(
            name.as_ptr(),
            ptr::null_mut(),
            LOAD_LIBRARY_AS_DATAFILE_EXCLUSIVE | LOAD_LIBRARY_AS_IMAGE_RESOURCE,
        )
    };
    if module.is_null() {
        return None;
    }
    // SAFETY: 资源指针由当前模块持有，在 FreeLibrary 之前已解析为独立的值。
    let data = unsafe {
        let resource = FindResourceW(module, windows_sys::w!("RPM_IDENTITY"), 10 as _);
        let mut result = None;
        if !resource.is_null() {
            let size = SizeofResource(module, resource) as usize;
            let addr = LockResource(LoadResource(module, resource)).cast::<u8>();
            if !addr.is_null() && (1..=4096).contains(&size) {
                result = serde_json::from_slice::<serde_json::Value>(std::slice::from_raw_parts(
                    addr, size,
                ))
                .ok();
            }
        }
        FreeLibrary(module);
        result?
    };
    let arch = match std::env::consts::ARCH {
        "x86_64" => "AMD64",
        "aarch64" => "ARM64",
        _ => "x86",
    };
    let version = semver::Version::parse(data["version"].as_str()?.strip_prefix('v')?).ok()?;
    (data["product"] == "2RPM"
        && data["component"] == component
        && data["tool"] == "Rust"
        && data["architecture"] == arch
        && data["commit"].as_str().is_some_and(|s| !s.is_empty())
        && version.major.to_string() == env!("CARGO_PKG_VERSION_MAJOR"))
    .then_some(version)
}
