use sha2::{Digest, Sha256};
use std::{env, error::Error, fs, io::Cursor, path::PathBuf};
use zip::{ZipArchive, ZipWriter};

const PORTABLE: &str = "validator/NEANC.2RPM-win-Portable.zip";
const SHA256: &str = "f099e0f89347cbbffb551e09fc9178b869a5f61691f8c522549cc0097c44f264";

/// 只打包正式版 --check 需要的文件，原样复用已校验的压缩数据。
fn package_validator() -> Result<(), Box<dyn Error>> {
    let bytes = fs::read(PORTABLE).map_err(|_| format!("请将 v5.0.0 便携包放在 {PORTABLE}"))?;
    if format!("{:x}", Sha256::digest(&bytes)) != SHA256 {
        return Err("校验程序来源与 2RPM v5.0.0 正式版不一致".into());
    }
    let mut input = ZipArchive::new(Cursor::new(bytes))?;
    let path = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("check.zip");
    let mut out = ZipWriter::new(fs::File::create(path)?);
    for name in [
        "2RPM.exe",
        "LICENSE",
        "python3.dll",
        "python312.dll",
        "python312._pth",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "python/LICENSE.txt",
        "python/python312.zip",
        "python/_socket.pyd",
        "python/select.pyd",
        "python/unicodedata.pyd",
        "python/notification/__init__.py",
        "python/notification/catalog.py",
        "python/notification/rendering.py",
        "python/notification/serverchan.py",
    ] {
        out.raw_copy_file_rename(input.by_name(&format!("current/{name}"))?, name)?;
    }
    out.finish()?;
    Ok(())
}

/// 独立编译图标和原生对话框，不修改主程序的资源与版本。
fn main() -> Result<(), Box<dyn Error>> {
    for path in [PORTABLE, "icon.ico", "dialog.rc", "build.rs"] {
        println!("cargo:rerun-if-changed={path}");
    }
    package_validator()?;
    tauri_winres::WindowsResource::new()
        .set_icon("icon.ico")
        .set_manifest(r#"<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
            <dependency><dependentAssembly>
            <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
            </dependentAssembly></dependency>
        </assembly>"#)
        .set("ProductName", "2RPM 旧版配置迁移器")
        .set("FileDescription", "2RPM 旧版配置迁移器")
        .append_rc_content(include_str!("dialog.rc"))
        .compile()?;
    Ok(())
}
