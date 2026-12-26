use crate::validator::Validator;
use rpm_config_migrator::queue::{Queue, migrate};
use std::fs;
use tempfile::tempdir;

/// 带 BOM 的中文路径、YAML 大小写与相对启动目标均交给正式版实际验证。
#[test]
fn check_without_executing() {
    let dir = tempdir().unwrap();
    let src = dir.path().join("备份 任务.YmL");
    let marker = dir.path().join("ran");
    fs::write(
        dir.path().join("不会执行.cmd"),
        r#"@echo FAIL > "%~dp0ran""#,
    )
    .unwrap();
    let input =
        "\u{feff}monitor: {monitor_mode: launch}\nlaunch: {type: program, path: '不会执行.cmd'}\n";
    fs::write(&src, input).unwrap();
    let checker = Validator::prepare().unwrap();
    let (out, _) = migrate(&src, |p| checker.check(p)).unwrap();
    assert_eq!(out, dir.path().join("备份 任务.v5.yaml"));
    checker.check(&out).unwrap();
    assert_eq!(fs::read_to_string(&src).unwrap(), input);
    assert!(!marker.exists());
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 3);
}

/// 离线验证通知和截图所需的模块全部随校验器提供。
#[test]
fn standalone_checker_accepts_all_local_validation_paths() {
    let dir = tempdir().unwrap();
    let src = dir.path().join("demo.yaml");
    fs::write(
        &src,
        r#"monitor: {mode: watch, target: '\分组\任务'}
push:
  push_channel_settings:
    channels:
      - {provider: custom, url: 'https://例子.test/demo'}
      - {provider: serverchan, sckey: SCT-test}
      - {provider: smtp, host: test.example, user: user, password: test, ssl: true}
  screenshot:
    targets:
      - {provider: window, target: App@{version}, out: shot}
    image_host:
      - {provider: catbox, token: `a;b,#{}`}
  templates:
    on_end: {content: '{process_name} {shot}'}
"#,
    )
    .unwrap();
    let checker = Validator::prepare().unwrap();
    migrate(&src, |p| checker.check(p)).unwrap();
}

/// 缺失程序、未知通道和变量错误均不生成副本或回显配置值。
#[test]
fn validator_errors_are_private() {
    let dir = tempdir().unwrap();
    let checker = Validator::prepare().unwrap();
    let src = dir.path().join("错误.yaml");
    for (text, part) in [
        ("monitor: {mode: launch, target: '.\\PRIVATE.exe'}", "目标"),
        ("monitor: {mode: invalid, target: a.exe}", "mode"),
        (
            "monitor: {target: A.exe}\npush: {push_channel_settings: {channels: [{provider: line, key: PRIVATE}]}}",
            "通道",
        ),
        (
            "monitor: {target: A.exe}\npush: {templates: {on_end: {content: '{PRIVATE}'}}}",
            "on_end",
        ),
    ] {
        fs::write(&src, text).unwrap();
        let reason = migrate(&src, |p| checker.check(p)).unwrap_err();
        assert!(
            reason.contains(part) && !reason.contains("PRIVATE"),
            "{reason}"
        );
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
        assert_eq!(fs::read_to_string(&src).unwrap(), text);
    }
}

/// 校验失败、重复运行和校验过程中被占用均不得覆盖现有文件。
#[test]
fn no_clobber_and_cleanup() {
    let dir = tempdir().unwrap();
    let src = dir.path().join("demo.YAML");
    let dest = dir.path().join("demo.v5.yaml");
    fs::write(&src, "monitor: {target: test.exe}").unwrap();
    let reason = migrate(&src, |_| Err("模拟校验失败".into())).unwrap_err();
    assert_eq!(reason, "模拟校验失败");
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    let reason = migrate(&src, |tmp| {
        assert_eq!(tmp.parent(), src.parent());
        fs::write(&dest, "保留").unwrap();
        Ok(())
    })
    .unwrap_err();
    assert!(reason.contains("已存在"));
    assert!(migrate(&src, |_| panic!()).unwrap_err().contains("已存在"));
    assert_eq!(fs::read_to_string(dest).unwrap(), "保留");
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 2);
}

/// 混合预览使用真实校验器，失败和冲突均不影响后续配置。
#[test]
fn check_mixed_queue() {
    let dir = tempdir().unwrap();
    let samples = [
        ("保留.yaml", "monitor: {target: A.exe}"),
        (
            "错误.yaml",
            "monitor: {target: A.exe}\npush: {templates: {on_end: {content: '{PRIVATE}'}}}",
        ),
        (
            "计划 任务.yml",
            "monitor: {monitor_mode: task_scheduler}\ntask: {task_name: '\\分组\\测试'}",
        ),
    ];
    let dest = dir.path().join("保留.v5.yaml");
    fs::write(&dest, "已有内容").unwrap();
    let mut queue = Queue::default();
    queue.add(
        samples
            .iter()
            .map(|(name, input)| {
                let path = dir.path().join(name);
                fs::write(&path, input).unwrap();
                path
            })
            .collect(),
    );
    let checker = Validator::prepare().unwrap();
    queue.run(&false.into(), |p| checker.check(p), |_, _| {});
    let rows = queue.rows();
    assert_eq!(rows[0]["status"], "exists");
    assert!(rows[1]["message"].as_str().unwrap().contains("on_end"));
    assert!(!rows[1].to_string().contains("PRIVATE"));
    assert_eq!(rows[2]["status"], "done");
    assert_eq!(rows[2]["summary"]["kind"], "计划任务");
    assert_eq!(fs::read_to_string(dest).unwrap(), "已有内容");
    assert!(dir.path().join("计划 任务.v5.yaml").exists());
    for (name, input) in samples {
        assert_eq!(fs::read_to_string(dir.path().join(name)).unwrap(), input);
    }
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 5);
}
