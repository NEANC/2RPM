//! 仅接受由本应用安装包创建的 Velopack 布局。

use serde_json::{Value, json};
use std::path::Path;
use velopack::{UpdateManager, locator, sources::NoneSource};

const APP_ID: &str = "NEANC.2RPM";

pub struct Package {
    portable: bool,
    version: String,
}

impl Package {
    /// 通过 SDK 读取安装清单和便携标记，不触发网络请求。
    pub fn locate(root: &Path) -> Option<Self> {
        let config = locator::create_config_from_root_dir(root);
        let manager = UpdateManager::new(NoneSource {}, None, Some(config)).ok()?;
        (manager.get_app_id() == APP_ID).then(|| Self {
            portable: manager.get_is_portable(),
            version: manager.get_current_version_as_string(),
        })
    }

    /// 打包版本用同一套清单描述两个程序。
    pub fn view(package: Option<&Self>) -> Value {
        let kind = package.map(|p| if p.portable { "portable" } else { "installed" });
        let version = package.map_or(env!("CARGO_PKG_VERSION"), |p| p.version.as_str());
        json!({"phase":"idle","package_kind":kind,"generation":0,"install_enabled":false,
            "check_enabled":false,"components":{"gui":{"current":version,"candidate":null},
            "cli":{"current":version,"candidate":null}}})
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    /// 在独立临时目录中模拟安装和解压后的官方布局。
    fn fixture(id: &str, portable: bool) -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::create_dir(root.join("current")).unwrap();
        fs::write(root.join("Update.exe"), b"fixture").unwrap();
        fs::write(root.join("current/sq.version"), format!(
            "<package><metadata><id>{id}</id><version>{}</version><mainExe>2RPM-GUI.exe</mainExe><channel>win</channel></metadata></package>", env!("CARGO_PKG_VERSION")
        )).unwrap();
        if portable {
            fs::write(root.join(".portable"), b"").unwrap();
        }
        dir
    }

    /// 开发目录和不属于本应用的安装目录不启用更新。
    #[test]
    fn identify_package() {
        let plain = tempfile::tempdir().unwrap();
        assert!(Package::locate(plain.path()).is_none());
        let other = fixture("Other.App", false);
        assert!(Package::locate(other.path()).is_none());
        for portable in [true, false] {
            let dir = fixture(APP_ID, portable);
            let package = Package::locate(dir.path()).unwrap();
            assert_eq!(package.portable, portable);
            assert_eq!(package.version, env!("CARGO_PKG_VERSION"));
        }
    }
}
