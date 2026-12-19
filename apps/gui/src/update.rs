//! 仅接受由本应用安装包创建的 Velopack 布局。

use crate::editor::Outcome;
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    sync::mpsc,
    thread,
};
use velopack::{UpdateCheck, UpdateInfo, sources::GithubSource};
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
            "check_enabled":package.is_some(),"components":{"gui":{"current":version,"candidate":null},
            "cli":{"current":version,"candidate":null}}})
    }
}

type CheckResult = Result<Option<Box<UpdateInfo>>, &'static str>;

pub struct Updates {
    root: PathBuf,
    pub view: Value,
    manager: Option<UpdateManager>,
    candidate: Option<Box<UpdateInfo>>,
    worker: Option<mpsc::Receiver<CheckResult>>,
    #[cfg(test)]
    source: Option<PathBuf>,
}

impl Updates {
    /// 保持网络请求在后台执行，页面只能看到版本和操作状态。
    pub fn new(root: &Path) -> Self {
        Self {
            root: root.to_owned(),
            view: Package::view(Package::locate(root).as_ref()),
            manager: None,
            candidate: None,
            worker: None,
            #[cfg(test)]
            source: None,
        }
    }

    /// 产品只使用固定仓库，单元测试通过 SDK 的文件源完成离线演练。
    fn manager(&self, prerelease: bool) -> Result<UpdateManager, &'static str> {
        let config = Some(locator::create_config_from_root_dir(&self.root));
        #[cfg(test)]
        if let Some(dir) = &self.source {
            return UpdateManager::new(velopack::sources::FileSource::new(dir), None, config)
                .map_err(|_| "install_disabled");
        }
        let source = GithubSource::new("https://github.com/NEANC/2RPM", None, prerelease);
        UpdateManager::new(source, None, config).map_err(|_| "install_disabled")
    }

    /// 切换预发布偏好或重新检查时一并作废旧候选。
    pub fn reset(&mut self) {
        let generation = self.view["generation"].as_u64().unwrap() + 1;
        self.view = Package::view(Package::locate(&self.root).as_ref());
        self.view["generation"] = json!(generation);
        self.candidate = None;
        self.manager = None;
        self.worker = None;
    }

    /// 在新的后台线程查询完整包，绝不接受 WebView 指定的下载地址。
    pub fn check(&mut self, prerelease: bool) -> Outcome {
        if self.worker.is_some() {
            return Err("busy");
        }
        self.reset();
        if self.view["check_enabled"] != true {
            return Err("install_disabled");
        }
        let manager = self.manager(prerelease)?;
        self.manager = Some(manager.clone());
        self.view["phase"] = json!("checking");
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        thread::spawn(move || {
            let _ = tx.send(check_feed(&manager, prerelease));
        });
        Ok("checking")
    }

    /// 合并后台检查结果，失败时不向前端暴露网络请求或本机路径。
    pub fn poll(&mut self) -> bool {
        let Some(rx) = &self.worker else {
            return false;
        };
        let result = match rx.try_recv() {
            Ok(result) => result,
            Err(mpsc::TryRecvError::Empty) => return false,
            Err(mpsc::TryRecvError::Disconnected) => Err("更新线程已结束，请重新检查。"),
        };
        self.worker = None;
        match result {
            Ok(info) => {
                self.view["phase"] = json!("available");
                if let Some(update) = &info {
                    for component in ["gui", "cli"] {
                        self.view["components"][component]["candidate"] =
                            json!(update.TargetFullRelease.Version);
                    }
                }
                self.candidate = info;
            }
            Err(message) => {
                self.view["phase"] = json!("failed");
                self.view["error"] = json!({"code":"check_failed","message":message});
            }
        }
        true
    }
}

/// 只接受约定名称、产品标识与摘要均匹配的完整发行包。
fn check_feed(manager: &UpdateManager, prerelease: bool) -> CheckResult {
    let UpdateCheck::UpdateAvailable(mut info) = manager
        .check_for_updates()
        .map_err(|_| "无法检查发布页，请检查网络并稍后重试。")?
    else {
        return Ok(None);
    };
    let asset = &info.TargetFullRelease;
    if manager.get_app_id() != APP_ID
        || asset.PackageId != APP_ID
        || asset.FileName != format!("{APP_ID}-{}-full.nupkg", asset.Version)
        || asset.Size == 0
        || asset.SHA256.len() != 64
        || !asset.SHA256.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Err("更新包身份或校验信息无效。");
    }
    if !prerelease && asset.Version.split('+').next().unwrap().contains('-') {
        return Ok(None);
    }
    info.DeltasToTarget.clear();
    info.BaseRelease = None;
    Ok(Some(info))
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

    /// 在两种布局中向 SDK 提供离线发布索引。
    fn local_updates(root: &Path, version: &str) -> Updates {
        let digest = rpm_core::config::fingerprint("package");
        let filename = format!("{APP_ID}-{version}-full.nupkg");
        fs::write(root.join(&filename), b"package").unwrap();
        let feed = json!({"Assets":[{"PackageId":APP_ID,"Version":version,"Type":"Full",
            "FileName":filename,"Size":7,"SHA256":digest}]});
        fs::write(root.join("releases.win.json"), feed.to_string()).unwrap();
        let mut updates = Updates::new(root);
        updates.source = Some(root.to_owned());
        updates
    }

    /// 等待后台 SDK 操作完成，不在产品逻辑中引入轮询延迟。
    fn settle(updates: &mut Updates) {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        while updates.worker.is_some() {
            updates.poll();
            assert!(std::time::Instant::now() < deadline);
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
    }

    /// 校验用户偏好、过期候选和包身份，不访问在线仓库。
    #[test]
    fn check_local_feed() {
        for portable in [true, false] {
            let dir = fixture(APP_ID, portable);
            let mut updates = local_updates(dir.path(), "8.0.0-rc.1");
            updates.check(false).unwrap();
            assert_eq!(updates.check(true), Err("busy"));
            settle(&mut updates);
            assert!(updates.view["components"]["gui"]["candidate"].is_null());
            updates.check(true).unwrap();
            settle(&mut updates);
            assert_eq!(updates.view["phase"], "available");
            assert_eq!(updates.view["components"]["cli"]["candidate"], "8.0.0-rc.1");
            assert_eq!(updates.view["generation"], 2);
            let file = dir.path().join("releases.win.json");
            let text = fs::read_to_string(&file).unwrap();
            for broken in [
                text.replace(APP_ID, "Other.Id"),
                text.replace("NEANC.2RPM-", "../NEANC.2RPM-"),
                text.replace("SHA256", "SHA1"),
            ] {
                fs::write(&file, broken).unwrap();
                updates.check(true).unwrap();
                settle(&mut updates);
                assert_eq!(updates.view["phase"], "failed");
                assert!(updates.candidate.is_none());
            }
        }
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
