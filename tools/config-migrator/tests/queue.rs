//! 窗口操作需要显式确认，预览阶段不落盘，列表只接收脱敏摘要。
use rpm_config_migrator::queue::Queue;
use std::{fs, sync::atomic::AtomicBool};
use tempfile::tempdir;

/// 添加、去重和查看预览不会写入临时副本或把通知密钥交给页面。
#[test]
fn preview_only_and_private() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("个人 配置.YmL");
    fs::write(&path,"monitor_settings: {process_name: demo.exe, monitor_loop_interval: 250}\npush_settings: {push_channel_settings: {push_channel: {provider: qmsg, key: SECRET}}}").unwrap();
    let mut q = Queue::default();
    q.add(vec![path.clone(), path.clone()]);
    let rows = q.rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["status"], "ready");
    assert_eq!(rows[0]["output"], "个人 配置.v5.yaml");
    assert_eq!(rows[0]["summary"]["version"], "v3");
    assert_eq!(rows[0]["summary"]["target"], "demo.exe");
    assert!(!rows[0].to_string().contains("SECRET"));
    assert!(!rows[0].to_string().contains("push_channel_settings"));
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    assert!(q.output_dir(0).is_none());
    q.remove(0);
    assert!(q.rows().is_empty());
}

/// 任何源文件在预览之后被修改，都要重新确认，避免写入用户未看过的内容。
#[test]
fn changed_input_requires_new_preview() {
    let dir = tempdir().unwrap();
    let src = dir.path().join("监视.yaml");
    let out = dir.path().join("监视.v5.yaml");
    fs::write(&src, "monitor: {target: a.exe}").unwrap();
    let mut q = Queue::default();
    q.add(vec![src.clone()]);
    fs::write(&src, "monitor: {target: b.exe}").unwrap();
    let cancel = AtomicBool::new(false);
    q.run(&cancel, |_| panic!(), |_, _| {});
    assert_eq!(q.rows()[0]["status"], "error");
    assert!(!out.exists());
    q.reload(0);
    assert_eq!(q.rows()[0]["summary"]["target"], "b.exe");
    q.run(&cancel, |_| Ok(()), |_, _| {});
    assert_eq!(q.rows()[0]["status"], "done");
    assert_eq!(q.output_dir(0), Some(dir.path()));
    assert_eq!(fs::read_to_string(out).unwrap(), "monitor: {target: b.exe}");
}

/// 遇到冲突、无效文件、校验失败时不中断整批，成功结果不重复执行。
#[test]
fn mixed_batch_and_retry() {
    let dir = tempdir().unwrap();
    let mut paths = vec![];
    for name in ["已有", "无效", "失败", "成功"] {
        let path = dir.path().join(format!("{name}.yaml"));
        fs::write(
            &path,
            if name == "无效" {
                "monitor: ["
            } else {
                "monitor: {target: a.exe}"
            },
        )
        .unwrap();
        paths.push(path);
    }
    let existing = dir.path().join("已有.v5.yaml");
    fs::write(&existing, "保留").unwrap();
    let mut q = Queue::default();
    q.add(paths.clone());
    let cancel = AtomicBool::new(false);
    let mut calls = 0;
    q.run(
        &cancel,
        |_| {
            calls += 1;
            if calls == 1 {
                Err("校验错误".into())
            } else {
                Ok(())
            }
        },
        |_, _| {},
    );
    assert_eq!(calls, 2);
    let rows = q.rows();
    for (index, state) in ["exists", "error", "error", "done"].iter().enumerate() {
        assert_eq!(rows[index]["status"], *state);
    }
    assert_eq!(fs::read_to_string(existing).unwrap(), "保留");
    assert!(!dir.path().join("失败.v5.yaml").exists());
    fs::write(&paths[1], "monitor: {target: okay.exe}").unwrap();
    q.reload(1);
    q.reload(2);
    q.run(&cancel, |_| Ok(()), |_, _| {});
    assert_eq!(q.rows()[1]["status"], "done");
    assert_eq!(q.rows()[2]["status"], "done");
    q.clear();
    assert!(q.rows().is_empty());
}

/// 停止只影响后续文件，正在提交的副本仍保持完整。
#[test]
fn stop_between_files() {
    let dir = tempdir().unwrap();
    let mut q = Queue::default();
    let paths = ["a.yaml", "b.yaml"].map(|name| dir.path().join(name));
    for path in &paths {
        fs::write(path, "monitor: {target: test.exe}").unwrap();
    }
    q.add(paths.to_vec());
    let stop = AtomicBool::new(false);
    q.run(
        &stop,
        |_| {
            stop.store(true, std::sync::atomic::Ordering::Release);
            Ok(())
        },
        |_, _| {},
    );
    assert_eq!(q.rows()[0]["status"], "done");
    assert_eq!(q.rows()[1]["status"], "ready");
    assert!(!paths[1].with_extension("v5.yaml").exists());
}

/// 网页摘要不能包含启动参数、模板、脚本路径或任意对象。
#[test]
fn no_raw_fields() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("隐藏.yaml");
    fs::write(&path,"monitor: {target: a.exe, launch: {args: PRIVATE}}\nexternal: {on_end: PRIVATE}\npush:\n  templates: {on_end: {content: PRIVATE}}\n  push_channel_settings: {channels: '{qmsg, PRIVATE}'}").unwrap();
    let mut q = Queue::default();
    q.add(vec![path]);
    assert!(!q.rows()[0].to_string().contains("PRIVATE"));
}

/// 兼容格式同正式版一样按 Windows 路径识别正斜杠任务和网络文件。
#[test]
fn preview_classifies_windows_targets() {
    let dir = tempdir().unwrap();
    let mut q = Queue::default();
    let paths = ["/分组/备份", "//server/share/app.exe", "demo.exe"]
        .iter()
        .enumerate()
        .map(|(index, name)| {
            let path = dir.path().join(format!("{index}.yaml"));
            fs::write(&path, format!("monitor: {{target: '{name}'}}")).unwrap();
            path
        });
    assert_eq!(q.add(paths.collect()), 0);
    let rows = q.rows();
    assert_eq!(rows[0]["summary"]["kind"], "计划任务");
    assert_eq!(rows[1]["summary"]["kind"], "程序路径");
    assert_eq!(rows[2]["summary"]["kind"], "进程名称");
}

/// 真实校验结束前再次保存原件，旧版本的摘要和临时副本都不能保留。
#[test]
fn changed_during_validation() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("任务.yaml");
    fs::write(&path, "monitor: {target: old.exe}").unwrap();
    let mut q = Queue::default();
    q.add(vec![path.clone()]);
    q.run(
        &false.into(),
        |_| {
            fs::write(&path, "monitor: {target: new.exe}").unwrap();
            Ok(())
        },
        |_, _| {},
    );
    let row = &q.rows()[0];
    assert_eq!(row["status"], "error");
    assert!(row["summary"].is_null());
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    q.reload(0);
    assert_eq!(q.rows()[0]["summary"]["target"], "new.exe");
}
