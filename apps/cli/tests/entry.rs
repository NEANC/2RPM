use sha2::{Digest, Sha256};
use std::{fs, process::Command};
use tempfile::{TempDir, tempdir};

/// 将测试用可执行文件隔离，防止碰触开发目录下的用户配置。
fn sandbox() -> (TempDir, Command) {
    let dir = tempdir().unwrap();
    let exe = dir.path().join("2RPM.exe");
    fs::copy(env!("CARGO_BIN_EXE_2RPM"), &exe).unwrap();
    (dir, Command::new(exe))
}

/// 首次运行只生成安全示例，不监视、不写日志。
#[test]
fn first_run_is_in_executable_directory() {
    let (dir, mut cmd) = sandbox();
    let result = cmd.output().unwrap();
    assert!(result.status.success());
    let text = fs::read_to_string(dir.path().join("config.yaml")).unwrap();
    assert!(text.contains("notepad.exe"));
    assert!(text.contains("channels: []"));
    assert!(!dir.path().join("logs").exists());
}

/// 安装包和便携包只替换 current，配置和日志必须位于受管版本目录之外。
#[test]
fn managed_packages_use_persistent_data_directory() {
    for portable in [false, true] {
        let dir = tempdir().unwrap();
        let root = dir.path();
        let current = root.join("current");
        fs::create_dir(&current).unwrap();
        fs::write(root.join("Update.exe"), []).unwrap();
        fs::write(current.join("sq.version"), []).unwrap();
        if portable {
            fs::write(root.join(".portable"), []).unwrap();
        }
        let exe = current.join("2RPM.exe");
        fs::copy(env!("CARGO_BIN_EXE_2RPM"), &exe).unwrap();
        assert!(Command::new(&exe).output().unwrap().status.success());
        assert!(root.join("config.yaml").is_file());
        assert!(!current.join("config.yaml").exists());
        let checked = Command::new(&exe)
            .args(["--check", "-c", "config"])
            .output()
            .unwrap();
        assert!(checked.status.success());
        assert!(!root.join("logs").exists());
    }
}

/// 内嵌通知模块只检查本地配置，既不发送请求，也不回显密钥。
#[test]
fn check_validates_embedded_channel_settings() {
    let (dir, mut cmd) = sandbox();
    let path = dir.path().join("测试 配置.yaml");
    let yaml = "monitor: {target: demo.exe}\npush:\n  push_channel_settings:\n    channels:\n    - {provider: smtp, host: localhost, port: 70000, user: name, password: hidden-marker}\n";
    fs::write(&path, yaml).unwrap();
    cmd.arg("--check").arg(&path);
    let result = cmd.output().unwrap();
    assert_eq!(result.status.code(), Some(1));
    let error = String::from_utf8(result.stderr).unwrap();
    assert!(error.contains("SMTP 端口无效") && !error.contains("hidden-marker"));
    fs::write(&path, yaml.replace("70000", "587")).unwrap();
    assert!(cmd.output().unwrap().status.success());
    assert!(!dir.path().join("logs").exists());
}

/// 显式指定的路径不存在时，不允许回退成默认配置。
#[test]
fn missing_explicit_path_does_not_generate() {
    let (dir, mut cmd) = sandbox();
    let result = cmd.args(["-Config", "missing"]).output().unwrap();
    assert_eq!(result.status.code(), Some(1));
    assert!(!dir.path().join("config.yaml").exists());
    assert!(!dir.path().join("missing.yaml").exists());
}

/// 配置检查必须只读、接受位置参数优先和扩展名补全，并隐藏凭证。
#[test]
fn check_is_read_only_and_uses_positional_path() {
    let (dir, mut cmd) = sandbox();
    let path = dir.path().join("配置.yaml");
    let source = "# 用户注释\r\nmonitor: {mode: watch, target: worker.exe}\r\nunknown: 'sensitive-string'\r\n";
    fs::write(&path, source).unwrap();
    let result = cmd
        .args(["--check", "-C", "wrong", "配置"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{:?}", result);
    let output = String::from_utf8(result.stdout).unwrap();
    assert!(output.contains("通过"));
    assert!(!output.contains("sensitive-string"));
    assert_eq!(fs::read_to_string(path).unwrap(), source);
    assert!(!dir.path().join("logs").exists());
}

/// 拒绝旧布局和无效模式，错误不可输出敏感原文。
#[test]
fn rejected_configuration_is_unchanged() {
    for source in [
        "monitor: {target: a.exe, psutil: secret}\n",
        "monitor: {mode: true, target: worker.exe}\n",
        "monitor: {mode: 123, target: worker.exe}\n",
        "monitor: {mode: null, target: worker.exe}\n",
        "monitor: {mode: secret, target: worker.exe}\n",
        "monitor: {mode: launch, target: worker.exe}\n",
        "monitor: {target: a.exe}\nexternal: {timeout_threshold: 4}\n",
        "monitor: {target: abc.exe}\nsecret: [secret\n",
        "monitor: {target: app.exe}\nmonitor: {target: two.exe}\n",
    ] {
        let (dir, mut cmd) = sandbox();
        let path = dir.path().join("bad.yml");
        fs::write(&path, source).unwrap();
        let result = cmd.args(["--check", "bad.yml"]).output().unwrap();
        assert_eq!(result.status.code(), Some(1), "{result:?}");
        assert!(!String::from_utf8_lossy(&result.stderr).contains("secret"));
        assert_eq!(fs::read_to_string(path).unwrap(), source);
    }
}

/// 校验摘要与版本时不触发常规启动逻辑。
#[test]
fn self_verify_has_distinct_exit_codes() {
    let (dir, mut cmd) = sandbox();
    let digest = format!(
        "{:X}",
        Sha256::digest(fs::read(dir.path().join("2RPM.exe")).unwrap())
    );
    for (sha, version, code) in [
        ("bad", "v1", 1),
        (&"0".repeat(64), "v1", 2),
        (&digest, "v1", 3),
        (&digest, concat!("v", env!("CARGO_PKG_VERSION")), 0),
        (&digest, env!("CARGO_PKG_VERSION"), 0),
    ] {
        let result = Command::new(cmd.get_program())
            .args([
                "--expected-sha256",
                sha,
                "--self-update-verify",
                "--expected-version",
                version,
            ])
            .output()
            .unwrap();
        assert_eq!(result.status.code(), Some(code));
    }
    assert_eq!(
        cmd.arg("--self-update-verify")
            .output()
            .unwrap()
            .status
            .code(),
        Some(1)
    );
    assert!(!dir.path().join("config.yaml").exists());
}

/// 截图缺参时先返回用法错误，不访问窗口或设备。
#[test]
fn screenshot_argument_errors_return_two() {
    let (dir, mut cmd) = sandbox();
    assert_eq!(
        cmd.args(["screenshot", "--source", "adb"])
            .output()
            .unwrap()
            .status
            .code(),
        Some(2)
    );
    assert!(!dir.path().join("config.yaml").exists());
}

/// 在 GUI 核对文件后、CLI 读入前替换配置也必须中止运行。
#[test]
fn gui_snapshot_is_verified_before_monitoring() {
    let (dir, cmd) = sandbox();
    let path = dir.path().join("launch.yaml");
    let original = "monitor: {target: original.exe}\n";
    let digest = format!("{:x}", Sha256::digest(original.as_bytes()));
    fs::write(&path, original).unwrap();
    let check = Command::new(cmd.get_program())
        .arg("-c")
        .arg(&path)
        .args(["--config-sha256", &digest, "--check"])
        .output()
        .unwrap();
    assert!(check.status.success(), "{check:?}");
    fs::write(
        &path,
        "monitor: {target: replacement.exe, common: {max_wait: 0s}}\n",
    )
    .unwrap();
    let changed = Command::new(cmd.get_program())
        .arg("-c")
        .arg(&path)
        .args(["--config-sha256", &digest])
        .output()
        .unwrap();
    assert_eq!(changed.status.code(), Some(1));
    assert!(!dir.path().join("logs").exists());
}

/// 清理仅限程序自己的历史文件，目录中其他文件应保持原样。
#[test]
fn retention_only_touches_managed_files() {
    let (dir, mut cmd) = sandbox();
    let logs = dir.path().join("logs");
    let shots = dir.path().join("screenshot/v5/2000_01_01");
    fs::create_dir_all(&logs).unwrap();
    fs::create_dir_all(&shots).unwrap();
    let old = logs.join("2RPM_2000-01-01_08-00-01.123_4200.log");
    let old_shot = shots.join("2RPM_on_end_080001123_4200_01.jpg");
    for path in [
        &old,
        &old_shot,
        &logs.join("manual.log"),
        &shots.join("my-photo.jpg"),
    ] {
        fs::write(path, "fixture").unwrap();
    }
    let exe = std::env::var("SystemRoot").unwrap() + r"\System32\whoami.exe";
    fs::write(dir.path().join("test.yaml"),format!("monitor: {{mode: launch, target: '{exe}', common: {{loop_interval: 0.05s}}}}\npush:\n  screenshot:\n    retention: {{enabled: true, max_days: 3}}\nlog: {{max_log_files: 1, retention_days: 3}}\n")).unwrap();
    let out = cmd.arg("test.yaml").output().unwrap();
    assert!(out.status.success(), "{out:?}");
    assert!(!old.exists() && !old_shot.exists());
    assert!(logs.join("manual.log").is_file());
    assert!(shots.join("my-photo.jpg").is_file());
}

/// 启动失败必须写入日志并返回非零状态，不能发出外部程序成功事件。
#[test]
fn reports_failed_external_actions_and_keeps_watching() {
    for event in ["on_end", "on_timeout", "on_wait_timeout"] {
        let (dir, mut cmd) = sandbox();
        let monitor = if event == "on_wait_timeout" {
            serde_json::json!({"target":"2rpm-missing-fixture.exe","common":{"max_wait":0}})
        } else {
            serde_json::json!({"mode":"launch","target":std::env::var("SystemRoot").unwrap() + r"\System32\ping.exe",
                "launch":{"args":"127.0.0.1 -n 2"},
                "common":{"timeout_interval":0.3,"loop_interval":0.05,"timeout_threshold":1}})
        };
        let path = dir.path().join("action.yaml");
        let config = serde_json::json!({"monitor":monitor,"external":{(event):"program:missing-secret.exe"}});
        fs::write(&path, config.to_string()).unwrap();
        let result = cmd.arg(path).output().unwrap();
        assert_eq!(result.status.code(), Some(1), "{event}");
        let file = fs::read_dir(dir.path().join("logs"))
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        let log = fs::read_to_string(file).unwrap();
        let output = String::from_utf8_lossy(&result.stdout);
        for text in [log.as_str(), output.as_ref()] {
            assert!(
                text.contains(&format!("外部动作 {event} 启动失败")),
                "{text}"
            );
            assert!(!text.contains("on_external") && !text.contains("missing-secret"));
            if event == "on_timeout" {
                assert!(text.contains("on_end"), "{text}");
            }
        }
    }
}

/// 外部脚本使用自己的目录和空参数启动，不能继承监视目标的命令行。
#[test]
fn launches_external_python_script() {
    let (dir, mut cmd) = sandbox();
    let script = dir.path().join("外部 测试.py");
    fs::write(
        &script,
        "import sys\nfrom pathlib import Path\nPath('args.txt').write_text(str(len(sys.argv)))\n",
    )
    .unwrap();
    let config = serde_json::json!({"monitor":{"mode":"launch","target":std::env::var("SystemRoot").unwrap() + r"\System32\cmd.exe",
        "launch":{"args":"/d /c exit 0"},"common":{"loop_interval":"0.02s"}},
        "external":{"on_end":r".\外部 测试.py"}});
    let path = dir.path().join("action.yaml");
    fs::write(&path, config.to_string()).unwrap();
    let result = cmd.arg(path).output().unwrap();
    assert!(result.status.success(), "{result:?}");
    assert!(String::from_utf8_lossy(&result.stdout).contains("on_external"));
    assert_eq!(
        fs::read_to_string(dir.path().join("args.txt")).unwrap(),
        "1"
    );
}

/// launch 启动短命系统程序，等待退出并写出真实事件日志。
#[test]
fn launch_records_end_without_network() {
    let (dir, mut cmd) = sandbox();
    let exe = std::env::var("SystemRoot").unwrap() + r"\System32\whoami.exe";
    let path = dir.path().join("start.yaml");
    fs::write(&path, format!("monitor:\n  mode: launch\n  target: '{exe}'\n  common: {{loop_interval: 0.05s}}\npush:\n  push_channel_settings: {{channels: []}}\n")).unwrap();
    let result = cmd.arg(path).output().unwrap();
    assert!(result.status.success(), "{result:?}");
    assert!(String::from_utf8_lossy(&result.stdout).contains("on_end"));
    assert!(
        fs::read_dir(dir.path().join("logs"))
            .unwrap()
            .next()
            .is_some()
    );
}
