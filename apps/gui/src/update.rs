//! 仅接受由本应用安装包创建的 Velopack 布局。

use crate::editor::Outcome;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{fs::File, os::windows::fs::OpenOptionsExt};
use std::{
    path::{Path, PathBuf},
    sync::mpsc,
    thread,
};
use velopack::{UpdateCheck, UpdateInfo, sources::GithubSource};
use velopack::{UpdateManager, locator, sources::NoneSource};

const APP_ID: &str = "NEANC.2RPM";
const RELEASES: &str = "https://api.github.com/repos/NEANC/2RPM/releases?per_page=10&page=1";
const RELEASE_ERROR: &str = "无法检查发布页，请检查网络并稍后重试。";
const INDEX_ERROR: &str = "无法读取最新版本的有效更新索引，请稍后重试。";

/// 仅补齐受管便携目录，已存在的文件必须是本产品的旧版启动器。
pub fn refresh_launcher(bin: &Path) -> Result<(), &'static str> {
    let root = rpm_core::data_directory(bin);
    if root == bin || !root.join(".portable").is_file() {
        return Ok(());
    }
    let _lock =
        rpm_core::running_package(root).map_err(|_| "程序正在更新，请稍后重新打开界面。")?;
    let Some(package) = Package::locate(root).filter(|package| package.portable) else {
        return Ok(());
    };
    let source = bin.join("2RPM-Launcher.exe");
    let version = rpm_core::identity::version(&source, "launcher")
        .filter(|v| {
            v.to_string() == package.version && package.version == env!("CARGO_PKG_VERSION")
        })
        .ok_or("便携启动器身份或版本不匹配，请重新解压完整包。")?;
    let target = root.join("2RPM.exe");
    let replace = match target.symlink_metadata() {
        Ok(meta) if meta.is_file() => {
            let current = rpm_core::identity::version(&target, "launcher")
                .ok_or("根目录已有同名程序，已保留原文件。可运行 current\\2RPM.exe。")?;
            if current >= version {
                return Ok(());
            }
            true
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        _ => return Err("无法安全写入便携入口，请检查根目录的 2RPM.exe。"),
    };
    let bytes = std::fs::read(source).map_err(|_| "无法读取便携启动器。")?;
    rpm_core::config::write_atomic(&target, &bytes, replace)
        .map_err(|_| "无法写入便携启动器，请关闭监视进程并检查目录权限。")
}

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
        json!({"phase":"idle","package_kind":kind,"generation":0,"install_enabled":package.is_some(),
            "check_enabled":package.is_some(),"components":{"gui":{"current":version,"candidate":null},
            "cli":{"current":version,"candidate":null}}})
    }
}

type CheckResult = Result<Option<Box<UpdateInfo>>, &'static str>;

enum Completed {
    Checked(Option<Box<UpdateInfo>>),
    Downloaded(File),
}

pub struct Updates {
    root: PathBuf,
    pub view: Value,
    manager: Option<UpdateManager>,
    candidate: Option<Box<UpdateInfo>>,
    worker: Option<mpsc::Receiver<Result<Completed, &'static str>>>,
    progress: Option<mpsc::Receiver<i16>>,
    verified: Option<File>,
    running: Option<File>,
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
            progress: None,
            verified: None,
            running: rpm_core::running_package(root).ok(),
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
        self.progress = None;
        self.verified = None;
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
        let check = check_github;
        #[cfg(test)]
        let check = if self.source.is_some() {
            check_feed
        } else {
            check
        };
        self.manager = Some(manager.clone());
        self.view["phase"] = json!("checking");
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        thread::spawn(move || {
            let _ = tx.send(check(&manager, prerelease).map(Completed::Checked));
        });
        Ok("checking")
    }

    /// 在下载前固定完整包和重启选项。下载完成后仍需另外确认安装。
    pub fn prepare(&mut self, p: &Value) -> Outcome {
        if p["generation"] != self.view["generation"] {
            return Err("stale_generation");
        }
        if self.view["phase"] != "available" {
            return Err("no_candidate");
        }
        if p["components"] != json!(["gui", "cli"]) || !p["restart_gui"].is_boolean() {
            return Err("invalid_command");
        }
        let info = self.candidate.clone().ok_or("no_candidate")?;
        let manager = self.manager.clone().ok_or("install_disabled")?;
        let locator =
            locator::VelopackLocator::new(&locator::create_config_from_root_dir(&self.root))
                .map_err(|_| "install_disabled")?;
        let asset = &info.TargetFullRelease;
        self.view["plan_id"] = json!(format!("bundle-{}", self.view["generation"]));
        self.view["phase"] = json!("downloading");
        self.view["cancellable"] = json!(true);
        self.view["progress"] =
            json!({"component":"bundle","completed_bytes":0,"total_bytes":asset.Size});
        let items: Vec<_> = ["gui", "cli"]
            .into_iter()
            .map(|component| {
                json!({
                    "component":component,"current":self.view["components"][component]["current"],
                    "candidate":asset.Version
                })
            })
            .collect();
        self.view["confirmation"] = json!({"components":items,"restart_gui":p["restart_gui"]});
        let (tx, rx) = mpsc::channel();
        let (progress, rx_progress) = mpsc::channel();
        self.worker = Some(rx);
        self.progress = Some(rx_progress);
        thread::spawn(move || {
            let result = manager
                .download_updates(&info, Some(progress))
                .map_err(|_| "下载或校验失败，请重新检查更新。")
                .and_then(|_| verify_cache(&locator, &info));
            let _ = tx.send(result.map(Completed::Downloaded));
        });
        Ok("downloading")
    }

    /// 校验确认令牌和其他实例的读锁，将版本切换完全交给 Velopack。
    pub fn apply(&mut self, p: &Value, document: Option<&Path>) -> Outcome {
        if self.verified.is_none()
            || self.view["phase"] != "ready"
            || p["generation"] != self.view["generation"]
            || p["plan_id"] != self.view["plan_id"]
        {
            return Err("no_plan");
        }
        let manager = self.manager.as_ref().ok_or("install_disabled")?;
        let info = self.candidate.as_deref().ok_or("no_candidate")?;
        let restart = self.view["confirmation"]["restart_gui"] == true;
        let args = document
            .filter(|_| restart)
            .map(|path| vec![std::ffi::OsString::from("-c"), path.as_os_str().to_owned()])
            .unwrap_or_default();
        let manifest = self.running.as_ref().ok_or("package_busy")?;
        manifest.unlock().map_err(|_| "package_busy")?;
        if manifest.try_lock().is_err() {
            let _ = manifest.try_lock_shared();
            return Err("package_busy");
        }
        if manager
            .wait_exit_then_apply_updates(info, cfg!(test), restart, args)
            .is_err()
        {
            let _ = manifest.unlock();
            let _ = manifest.try_lock_shared();
            return Err("install_failed");
        }
        self.view["phase"] = json!("installing");
        self.view["cancellable"] = json!(false);
        Ok("installing")
    }

    /// SDK 的同步下载无法中断，取消后丢弃结果，禁止交给更新程序。
    pub fn cancel(&mut self, p: &Value) -> Outcome {
        if self.view["plan_id"].is_null() || p["plan_id"] != self.view["plan_id"] {
            return Err("no_plan");
        }
        if self.view["cancellable"] != true {
            return Err("not_cancellable");
        }
        self.verified = None;
        self.view["cancellable"] = json!(false);
        self.view["confirmation"] = Value::Null;
        self.view["phase"] = json!(if self.worker.is_some() {
            "cancelling"
        } else {
            "cancelled"
        });
        Ok("cancelled")
    }

    /// 合并后台检查结果，失败时不向前端暴露网络请求或本机路径。
    pub fn poll(&mut self) -> bool {
        let Some(rx) = &self.worker else {
            return false;
        };
        let mut changed = false;
        if let Some(percent) = self.progress.as_ref().and_then(|rx| rx.try_iter().last()) {
            let total = self.view["progress"]["total_bytes"].as_u64().unwrap();
            self.view["progress"]["completed_bytes"] =
                json!(total.saturating_mul(percent.clamp(0, 100) as u64) / 100);
            changed = true;
        }
        let result = match rx.try_recv() {
            Ok(result) => result,
            Err(mpsc::TryRecvError::Empty) => return changed,
            Err(mpsc::TryRecvError::Disconnected) => Err("更新线程已结束，请重新检查。"),
        };
        self.worker = None;
        self.progress = None;
        if self.view["phase"] == "cancelling" {
            self.view["phase"] = json!("cancelled");
            return true;
        }
        match result {
            Ok(Completed::Downloaded(file)) => {
                self.verified = Some(file);
                self.view["progress"]["completed_bytes"] =
                    self.view["progress"]["total_bytes"].clone();
                self.view["phase"] = json!("ready");
            }
            Ok(Completed::Checked(info)) => {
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
                self.view["cancellable"] = json!(false);
                self.view["confirmation"] = Value::Null;
                self.view["phase"] = json!("failed");
                self.view["error"] = json!({"code":"check_failed","message":message});
            }
        }
        true
    }
}

/// SDK 会复用同名缓存，因此交给更新程序前仍须核对大小和摘要，并保持只读句柄。
fn verify_cache(
    locator: &locator::VelopackLocator,
    info: &UpdateInfo,
) -> Result<File, &'static str> {
    let _lock = locator
        .try_get_exclusive_lock()
        .map_err(|_| "更新目录正在使用，请稍后重试。")?;
    let asset = &info.TargetFullRelease;
    let path = locator.get_packages_dir().join(&asset.FileName);
    let mut file = File::options()
        .read(true)
        .share_mode(1)
        .open(&path)
        .map_err(|_| "无法读取已下载的更新包。")?;
    let mut digest = Sha256::new();
    let size = std::io::copy(&mut file, &mut digest).map_err(|_| "无法校验更新包。")?;
    if size != asset.Size || !format!("{:x}", digest.finalize()).eq_ignore_ascii_case(&asset.SHA256)
    {
        // SDK 看到同名文件就跳过下载。仅移开本次校验失败的缓存，保留已有备份。
        drop(file);
        let mut backup = path.with_extension("nupkg.invalid");
        let mut index = 0;
        while backup.symlink_metadata().is_ok() {
            index += 1;
            backup = path.with_extension(format!("nupkg.{index}.invalid"));
        }
        if backup
            .symlink_metadata()
            .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
            && std::fs::rename(&path, backup).is_ok()
        {
            return Err("损坏的更新包已添加 .invalid 后缀，请重新检查并下载。");
        }
        return Err("更新缓存已损坏，请移除损坏的更新包并重新检查。");
    }
    Ok(file)
}

/// 先核对公开发布列表，避免 SDK 跳过损坏的索引后误报无更新。
fn check_github(manager: &UpdateManager, prerelease: bool) -> CheckResult {
    let options = velopack::HttpOptions {
        TimeoutMilliseconds: 30_000,
        ..Default::default()
    };
    let body = velopack::download::download_url_as_string(RELEASES, Some(&options))
        .map_err(|_| RELEASE_ERROR)?;
    let releases: Vec<Value> = serde_json::from_str(&body).map_err(|_| RELEASE_ERROR)?;
    check_releases(manager, prerelease, &releases)
}

/// 按版本号选择当前通道的最高版本。只有确实存在新版时才请求更新索引。
fn check_releases(manager: &UpdateManager, prerelease: bool, releases: &[Value]) -> CheckResult {
    let current = manager.get_current_version();
    let mut latest = current.clone();
    for release in releases {
        if release["draft"] == true || (!prerelease && release["prerelease"] == true) {
            continue;
        }
        let tag = release["tag_name"].as_str().ok_or(RELEASE_ERROR)?;
        if let Some(version) = tag
            .strip_prefix('v')
            .and_then(|s| semver::Version::parse(s).ok())
            && (prerelease || version.pre.is_empty())
        {
            latest = latest.max(version);
        }
    }
    if latest == current {
        return Ok(None);
    }
    let info = check_feed(manager, prerelease)?.ok_or(INDEX_ERROR)?;
    if info.TargetFullRelease.Version != latest.to_string() {
        return Err(INDEX_ERROR);
    }
    Ok(Some(info))
}

/// 只接受约定名称、产品标识与摘要均匹配的完整发行包。
fn check_feed(manager: &UpdateManager, prerelease: bool) -> CheckResult {
    let mut info = match manager.check_for_updates().map_err(|_| INDEX_ERROR)? {
        UpdateCheck::RemoteIsEmpty => return Err(INDEX_ERROR),
        UpdateCheck::NoUpdateAvailable => return Ok(None),
        UpdateCheck::UpdateAvailable(info) => info,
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
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(60);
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

    /// 索引不可用时清除上一轮候选，只有有效且没有新版的索引才报告无更新。
    #[test]
    fn unavailable_index_is_not_an_up_to_date_result() {
        let dir = fixture(APP_ID, true);
        let mut updates = local_updates(dir.path(), "8.0.0");
        updates.check(false).unwrap();
        settle(&mut updates);
        assert!(updates.candidate.is_some());
        let file = dir.path().join("releases.win.json");
        let valid = fs::read_to_string(&file).unwrap();
        for invalid in [r#"{"Assets":[]}"#, "{", r#"{"Assets":[{"Type":"Delta"}]}"#] {
            fs::write(&file, invalid).unwrap();
            updates.check(false).unwrap();
            settle(&mut updates);
            assert_eq!(updates.view["phase"], "failed");
            assert_eq!(updates.view["error"]["code"], "check_failed");
            assert!(updates.view["components"]["gui"]["candidate"].is_null());
            assert!(updates.candidate.is_none());
        }
        fs::write(&file, valid.replace("8.0.0", env!("CARGO_PKG_VERSION"))).unwrap();
        updates.check(false).unwrap();
        settle(&mut updates);
        assert_eq!(updates.view["phase"], "available");
        assert!(updates.view["error"].is_null());
        assert!(updates.candidate.is_none());
    }

    /// 旧索引不能掩盖新版索引异常，也不能把预发布或草稿当作正式版。
    #[test]
    fn check_release_requires_the_announced_version() {
        let dir = fixture(APP_ID, true);
        let updates = local_updates(dir.path(), "8.0.0");
        let manager = updates.manager(false).unwrap();
        let releases = json!([
            {"tag_name":"v9.0.0","draft":true,"prerelease":false},
            {"tag_name":"v8.1.0-rc.1","draft":false,"prerelease":true},
            {"tag_name":"v8.0.0","draft":false,"prerelease":false},
            {"tag_name":"v4.0.0","draft":false,"prerelease":false}
        ]);
        let list = releases.as_array().unwrap();
        assert!(check_releases(&manager, false, list).unwrap().is_some());
        assert!(check_releases(&manager, true, list).is_err());
        assert!(
            check_releases(&manager, false, &list[3..])
                .unwrap()
                .is_none()
        );
        assert!(check_releases(&manager, false, &[]).unwrap().is_none());
        let newer = json!({"tag_name":"v8.2.0","draft":false,"prerelease":false});
        assert!(check_releases(&manager, false, std::slice::from_ref(&newer)).is_err());
        let updates = local_updates(dir.path(), "4.0.0");
        assert!(check_releases(&updates.manager(false).unwrap(), false, &[newer]).is_err());
    }

    /// 使用两个独立安装目录验证下载、取消、缓存损坏和失效确认。
    #[test]
    fn prepare_full_package() {
        for portable in [true, false] {
            let dir = fixture(APP_ID, portable);
            let mut updates = local_updates(dir.path(), "8.0.0");
            updates.check(false).unwrap();
            settle(&mut updates);
            let request = json!({"generation":1,"components":["gui","cli"],"restart_gui":true});
            assert_eq!(
                updates.prepare(&json!({"generation":0})),
                Err("stale_generation")
            );
            assert_eq!(
                updates.prepare(&json!({"generation":1,"components":["cli"]})),
                Err("invalid_command")
            );
            updates.prepare(&request).unwrap();
            let plan = updates.view["plan_id"].clone();
            assert_eq!(updates.cancel(&json!({"plan_id":"old"})), Err("no_plan"));
            settle(&mut updates);
            assert_eq!(updates.view["phase"], "ready", "{}", updates.view);
            assert_eq!(updates.view["progress"]["completed_bytes"], 7);
            let file = dir
                .path()
                .join("packages")
                .join("NEANC.2RPM-8.0.0-full.nupkg");
            assert_eq!(fs::read(&file).unwrap(), b"package");
            updates.cancel(&json!({"plan_id":plan})).unwrap();
            assert_eq!(updates.view["phase"], "cancelled");
            fs::write(&file, b"damaged").unwrap();
            updates.check(false).unwrap();
            settle(&mut updates);
            let mut retry = request.clone();
            retry["generation"] = updates.view["generation"].clone();
            updates.prepare(&retry).unwrap();
            settle(&mut updates);
            assert_eq!(updates.view["phase"], "failed");
            assert!(updates.verified.is_none());

            // 同名坏缓存不能让下次下载继续命中原文件。
            updates.check(false).unwrap();
            settle(&mut updates);
            retry["generation"] = updates.view["generation"].clone();
            updates.prepare(&retry).unwrap();
            settle(&mut updates);
            assert_eq!(updates.view["phase"], "ready", "{}", updates.view);
            assert_eq!(fs::read(&file).unwrap(), b"package");
            let backup = file.with_extension("nupkg.invalid");
            assert_eq!(fs::read(&backup).unwrap(), b"damaged");
            updates.reset();
            fs::write(&file, b"damaged-again").unwrap();
            updates.check(false).unwrap();
            settle(&mut updates);
            retry["generation"] = updates.view["generation"].clone();
            updates.prepare(&retry).unwrap();
            settle(&mut updates);
            assert_eq!(updates.view["phase"], "failed");
            assert_eq!(fs::read(&backup).unwrap(), b"damaged");
            assert!(!file.exists());
            assert_eq!(
                fs::read(file.with_extension("nupkg.1.invalid")).unwrap(),
                b"damaged-again"
            );
        }
    }

    /// 模拟同目录正在工作的 CLI，确认不能抢占、也不能使用过期计划。
    #[test]
    fn applying_is_explicit_and_exclusive() {
        let dir = fixture(APP_ID, true);
        let mut updates = local_updates(dir.path(), "8.0.0");
        updates.check(false).unwrap();
        settle(&mut updates);
        updates
            .prepare(&json!({"generation":1,"components":["gui","cli"],"restart_gui":false}))
            .unwrap();
        settle(&mut updates);
        let mut confirm = json!({"generation":1,"plan_id":"stale"});
        assert_eq!(updates.apply(&confirm, None), Err("no_plan"));
        confirm["plan_id"] = updates.view["plan_id"].clone();
        let active = rpm_core::running_package(dir.path()).unwrap();
        assert_eq!(updates.apply(&confirm, None), Err("package_busy"));
        drop(active);
        assert_eq!(updates.apply(&confirm, None), Err("install_failed"));
        updates.cancel(&confirm).unwrap();
        assert_eq!(updates.apply(&confirm, None), Err("no_plan"));
    }

    /// 仅由打包验收脚本显式运行。安装版只下载，便携版在临时目录真正切换版本。
    #[test]
    #[ignore = "需要两个版本的 Velopack 产物"]
    fn packaged_upgrade() {
        let root = PathBuf::from(std::env::var_os("RPM_TEST_PACKAGE_ROOT").unwrap());
        let feed = PathBuf::from(std::env::var_os("RPM_TEST_PACKAGE_FEED").unwrap());
        assert!(root.join(".2rpm-test-fixture").is_file());
        let mut updates = Updates::new(&root);
        updates.source = Some(feed);
        let portable = root.join(".portable").is_file();
        let kind = if portable { "portable" } else { "installed" };
        assert_eq!(updates.view["package_kind"], kind);
        updates.check(true).unwrap();
        settle(&mut updates);
        assert_eq!(
            updates.view["components"]["gui"]["candidate"],
            env!("CARGO_PKG_VERSION"),
            "{}",
            updates.view
        );
        updates
            .prepare(&json!({"generation":1,"components":["gui","cli"],"restart_gui":false}))
            .unwrap();
        settle(&mut updates);
        assert_eq!(updates.view["phase"], "ready", "{}", updates.view);
        assert!(updates.verified.is_some());
        let confirm = json!({"generation":1,"plan_id":updates.view["plan_id"]});
        if portable {
            updates.apply(&confirm, None).unwrap();
        } else {
            updates.cancel(&confirm).unwrap();
        }
    }

    /// 非便携包不部署根入口，便携包拒绝未知来源并尊重更新独占锁。
    #[test]
    fn launcher_respects_layout_identity_and_update_lock() {
        for (id, portable) in [(APP_ID, false), ("Other.App", true)] {
            let dir = fixture(id, portable);
            let bin = dir.path().join("current");
            assert!(refresh_launcher(&bin).is_ok());
            assert!(!dir.path().join("2RPM.exe").exists());
        }
        let dir = fixture(APP_ID, true);
        let bin = dir.path().join("current");
        let path = dir.path().join("2RPM.exe");
        fs::write(&path, "private file").unwrap();
        fs::write(bin.join("2RPM-Launcher.exe"), "untrusted").unwrap();
        let manifest = File::open(bin.join("sq.version")).unwrap();
        manifest.try_lock().unwrap();
        assert!(refresh_launcher(&bin).unwrap_err().contains("更新"));
        manifest.unlock().unwrap();
        assert!(refresh_launcher(&bin).unwrap_err().contains("身份"));
        assert_eq!(fs::read(&path).unwrap(), b"private file");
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
