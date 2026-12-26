#![windows_subsystem = "windows"]
//! 本地旧版配置迁移器，双击选择文件或将文件拖到程序图标上。
#[cfg(test)]
mod files;
mod ui;
mod validator;
use rpm_config_migrator::queue::migrate;
use std::{env, path::PathBuf};
use validator::Validator;

/// 逐份报告成功或失败，任何一份失败都不影响另一份。
fn batch(paths: &[PathBuf]) -> (usize, String) {
    let validator = match Validator::prepare() {
        Ok(v) => v,
        Err(reason) => return (0, reason),
    };
    let mut report = Vec::new();
    let mut count = 0;
    let mut previous = None;
    for path in paths {
        if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty())
            && previous != Some(dir)
        {
            report.push(format!("目录    {}\r\n", dir.display()));
            previous = Some(dir);
        }
        match migrate(path, |tmp| validator.check(tmp)) {
            Ok((dest, notes)) => {
                count += 1;
                report.push(format!(
                    "已另存    {}",
                    dest.file_name().unwrap().to_string_lossy()
                ));
                report.extend(notes.into_iter().map(|note| format!("提示    {note}")));
            }
            Err(err) => report.push(format!(
                "未生成    {}\r\n{err}",
                path.file_name()
                    .unwrap_or(path.as_os_str())
                    .to_string_lossy()
            )),
        }
        report.push(String::new());
    }
    (count, report.join("\r\n"))
}

/// 取消选取或关闭结果窗口即退出，未选取文件时不解压校验程序。
fn main() {
    ui::init();
    let mut paths: Vec<_> = env::args_os().skip(1).map(PathBuf::from).collect();
    loop {
        if paths.is_empty() {
            let Some(selected) = ui::choose() else { break };
            paths = selected;
        }
        let (done, report) = batch(&paths);
        let summary = format!(
            "已另存 {done} 份      未生成 {} 份      ·      2RPM v3 / v4 → v5.0.0",
            paths.len() - done
        );
        if !ui::again(&summary, &report) {
            break;
        }
        paths.clear();
    }
}
