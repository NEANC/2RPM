#![allow(non_snake_case)]
use rpm_core::config;
use std::{env, path::Path, process::ExitCode};

const USAGE: &str = "2RPM Windows 进程监视器
用法  2RPM [--check] [-c 配置路径] [配置路径]
      2RPM screenshot --source <来源> [--output 路径] [--upload 图床]
      2RPM --version
--check  只读校验配置，不启动目标、不发送通知、不写入文件
相对配置路径基于应用根目录，位置参数优先于 -c。";

/// 先分流更新校验和截图，避免初始化普通监控流程。
fn execute(exe: &Path, args: &[String]) -> Result<i32, String> {
    let root = rpm_core::data_directory(exe.parent().ok_or("无法解析程序目录")?);
    if args.iter().any(|s| s == "--self-update-verify") {
        return Ok(rpm_core::verify(exe, args, "cli"));
    }
    let _running = if Some(root) != exe.parent() {
        Some(rpm_core::running_package(root).map_err(|_| "程序正在更新，请稍后再试。")?)
    } else {
        None
    };
    if args.first().is_some_and(|s| s == "screenshot")
        && args.get(1).is_some_and(|s| s.starts_with('-'))
    {
        return Ok(rpm_capture::cli(&args[1..], root));
    }
    let mut positional = None;
    let mut option = None;
    let mut check = false;
    let mut expected_config = None;
    let mut it = args.iter().map(String::as_str);
    while let Some(arg) = it.next() {
        let (name, inline) = arg
            .split_once('=')
            .map_or((arg, None), |(k, v)| (k, Some(v)));
        match name {
            "--config-sha256" if expected_config.is_none() => {
                let Some(value) = inline
                    .or_else(|| it.next())
                    .filter(|s| s.len() == 64 && s.bytes().all(|c| c.is_ascii_hexdigit()))
                else {
                    return Ok(2);
                };
                expected_config = Some(value);
            }
            "--check" if inline.is_none() => check = true,
            "--help" | "-h" => {
                println!("{USAGE}");
                return Ok(0);
            }
            "--version" | "-V" => {
                println!("2RPM {}", env!("CARGO_PKG_VERSION"));
                return Ok(0);
            }
            "-c" | "-C" | "-config" | "-Config" | "--config" | "--Config" => {
                let Some(path) = inline
                    .or_else(|| it.next())
                    .filter(|s| !s.is_empty() && !s.starts_with('-'))
                else {
                    return Ok(2);
                };
                option = Some(path);
            }
            _ if !arg.starts_with('-') && positional.is_none() => positional = Some(arg),
            _ => return Ok(2),
        }
    }
    let specified = positional.or(option);
    if expected_config.is_some() && specified.is_none() {
        return Ok(2);
    }
    let path = config::config_path(root, specified.unwrap_or("config.yaml"));
    if !check && specified.is_none() && !path.try_exists().map_err(|_| "无法访问配置目录")?
    {
        config::create_example(&path)?;
        println!("已生成配置文件 {}，请编辑后再次运行。", path.display());
        return Ok(0);
    }
    let source = config::read(&path)?;
    if expected_config
        .is_some_and(|digest| !config::fingerprint(&source).eq_ignore_ascii_case(digest))
    {
        return Err("配置在启动期间已被修改，请返回界面重新载入并确认。".into());
    }
    let raw = config::parse(&source)?;
    let effective = config::effective(&raw);
    let dir = path.parent().ok_or("配置路径无效")?;
    config::validate(&effective, dir)?;
    if check {
        println!("配置校验通过");
    } else {
        rpm_core::run(&effective, dir, root)?;
    }
    Ok(0)
}

/// 将命令的稳定错误码交给系统，参数错误不回显可能含有密钥的输入。
fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    let result = env::current_exe()
        .map_err(|_| "无法获取程序路径".to_string())
        .and_then(|exe| execute(&exe, &args));
    match result {
        Ok(2) if !args.iter().any(|s| s == "--self-update-verify") => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
        Ok(code) => ExitCode::from(code as u8),
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}
