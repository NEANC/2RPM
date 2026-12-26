#![windows_subsystem = "windows"]
//! 本地旧版配置迁移器，双击选择文件或将文件拖到程序图标上。
#[cfg(test)]
mod files;
mod ui;
mod validator;
use std::{
    env, fs,
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
};
use validator::Validator;

const EXISTS: &str = "同名 .v5.yaml 已存在，未覆盖。请先移走已有副本。";
const IO_ERROR: &str = "读写失败，请检查文件、目录写入权限和磁盘空间。";

/// 先在原目录校验副本，再以禁止替换的方式保存，防止并发覆盖。
fn migrate(
    source: &Path,
    check: impl FnOnce(&Path) -> Result<(), String>,
) -> Result<(PathBuf, Vec<String>), String> {
    if !source
        .extension()
        .is_some_and(|s| s.eq_ignore_ascii_case("yaml") || s.eq_ignore_ascii_case("yml"))
    {
        return Err("请选取 .yaml 或 .yml 配置文件。".into());
    }
    let src = std::path::absolute(source).map_err(|_| IO_ERROR)?;
    let dest = src.with_extension("v5.yaml");
    if dest.try_exists().map_err(|_| IO_ERROR)? {
        return Err(EXISTS.into());
    }
    let input = fs::read_to_string(&src).map_err(|err| {
        if err.kind() == ErrorKind::InvalidData {
            "配置文件需使用 UTF-8 编码。"
        } else {
            IO_ERROR
        }
    })?;
    let (output, notes) = rpm_config_migrator::transform(&input)?;
    let mut tmp = tempfile::Builder::new()
        .prefix(".2rpm-")
        .suffix(".yaml")
        .tempfile_in(src.parent().ok_or(IO_ERROR)?)
        .map_err(|_| IO_ERROR)?;
    tmp.write_all(output.as_bytes())
        .and_then(|_| tmp.as_file().sync_all())
        .map_err(|_| IO_ERROR)?;
    check(tmp.path())?;
    tmp.persist_noclobber(&dest).map_err(|err| {
        if err.error.kind() == ErrorKind::AlreadyExists {
            EXISTS
        } else {
            IO_ERROR
        }
    })?;
    Ok((dest, notes))
}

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
