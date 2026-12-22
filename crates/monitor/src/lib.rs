//! Windows process and scheduled task monitoring primitives.

use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::thread;
use std::time::{Duration, Instant};
use sysinfo::{ProcessesToUpdate, System};

#[derive(Clone, Debug)]
struct Settings {
    mode: String,
    target: String,
    timeout: Duration,
    poll: Duration,
    check: Duration,
    max_wait: Duration,
    threshold: u64,
    args: String,
    cwd: Option<PathBuf>,
    on_end: String,
    on_timeout: String,
    on_wait_timeout: String,
}

/// 校验监视配置，并检查目标路径和扩展名。
pub fn validate(config: &Value, config_dir: &Path) -> Result<(), String> {
    let parsed = settings(config, config_dir)?;
    resolve_target(&parsed, config_dir).map(|_| ())
}

/// 执行一轮监视，并发出通知事件及模板变量。
pub fn run(
    config: &Value,
    config_dir: &Path,
    mut emit: impl FnMut(&str, Value),
) -> Result<(), String> {
    let settings = settings(config, config_dir)?;
    let target = resolve_target(&settings, config_dir)?;
    let task_target = target.starts_with('\\') && !target.starts_with("\\\\");
    let task_boundary = if task_target {
        ensure_task(&target)?;
        ensure_task_channel_enabled()?;
        let boundary = task_event_boundary()?;
        if settings.mode == "launch" {
            trigger_task(&target)?;
        }
        boundary
    } else {
        0
    };
    let mut child = if settings.mode == "launch" && !task_target {
        Some(launch(&target, &settings.args, settings.cwd.as_deref())?)
    } else {
        None
    };

    let began = Instant::now();
    let mut active = Vec::<(i32, String, u64, Instant, Instant, u64)>::new();
    let mut initial_batch_captured = false;
    let mut child_released = false;
    loop {
        if let Some(ref mut process) = child {
            match process
                .try_wait()
                .map_err(|e| format!("检查启动进程失败: {e}"))?
            {
                Some(_) => {
                    let pid = process.id() as i32;
                    let name = Path::new(&target)
                        .file_name()
                        .and_then(|v| v.to_str())
                        .unwrap_or(&target)
                        .to_owned();
                    finish(
                        &settings,
                        config_dir,
                        &name,
                        pid,
                        began.elapsed(),
                        &mut emit,
                    );
                    return Ok(());
                }
                None => {
                    if active.is_empty() && !child_released {
                        let name = Path::new(&target)
                            .file_name()
                            .and_then(|v| v.to_str())
                            .unwrap_or(&target)
                            .to_owned();
                        active.push((process.id() as i32, name, 0, began, began, 0));
                    }
                }
            }
        } else {
            let found = if task_target && !active.is_empty() {
                find_active_processes(&active)
            } else if task_target {
                let lookback = config
                    .get("monitor")
                    .and_then(|m| m.get("watch"))
                    .and_then(|w| w.get("lookback_minutes"))
                    .and_then(Value::as_u64)
                    .unwrap_or(10);
                let history = (settings.mode == "watch").then_some(lookback);
                match find_task_process(&target, task_boundary, history)? {
                    Some(TaskProcess::Running(process)) => vec![process],
                    Some(TaskProcess::Ended(pid, name, duration)) => {
                        finish(&settings, config_dir, &name, pid, duration, &mut emit);
                        return Ok(());
                    }
                    None => Vec::new(),
                }
            } else {
                find_processes(&target)
            };
            if active.is_empty() && !initial_batch_captured {
                if !found.is_empty() {
                    initial_batch_captured = true;
                    let now = Instant::now();
                    active.extend(found.into_iter().map(|(pid, name, identity)| {
                        let started = if task_target {
                            process_started(identity, now_unix(), now)
                        } else {
                            now
                        };
                        (pid, name, identity, started, now, 0)
                    }));
                } else if began.elapsed() >= settings.max_wait {
                    emit("on_wait_timeout", wait_vars(&target, began.elapsed()));
                    perform(
                        &settings.on_wait_timeout,
                        config_dir,
                        "on_wait_timeout",
                        &target,
                        0,
                        &mut emit,
                    );
                    return Err(format!("等待目标超时: {target}"));
                }
            } else if !active.is_empty() {
                let alive = found
                    .iter()
                    .map(|(pid, _, identity)| (*pid, *identity))
                    .collect::<std::collections::HashSet<_>>();
                let mut index = 0;
                while index < active.len() {
                    let (pid, name, identity, started, _, _) = &active[index];
                    if !alive.contains(&(*pid, *identity)) {
                        finish(
                            &settings,
                            config_dir,
                            name,
                            *pid,
                            started.elapsed(),
                            &mut emit,
                        );
                        active.remove(index);
                    } else {
                        index += 1;
                    }
                }
                if active.is_empty() {
                    return Ok(());
                }
            } else if initial_batch_captured {
                return Ok(());
            }
        }
        let mut index = 0;
        while index < active.len() {
            let (pid, name, _, started, last_warn, timeout_count) = &mut active[index];
            if started.elapsed() >= settings.timeout && last_warn.elapsed() >= settings.timeout {
                *timeout_count += 1;
                *last_warn = Instant::now();
                emit("on_timeout", vars(name, *pid, started.elapsed()));
                if !settings.on_timeout.is_empty()
                    && *timeout_count % settings.threshold == 0
                    && perform(
                        &settings.on_timeout,
                        config_dir,
                        "on_timeout",
                        name,
                        *pid,
                        &mut emit,
                    )
                {
                    active.remove(index);
                    if child.is_some() {
                        child_released = true;
                    }
                    continue;
                }
            }
            index += 1;
        }
        if active.is_empty() && (initial_batch_captured || child_released) {
            return Ok(());
        }
        let interval = if active.is_empty() {
            settings
                .check
                .min(settings.max_wait.saturating_sub(began.elapsed()))
        } else {
            settings.poll
        };
        thread::sleep(interval);
    }
}

/// 合并缺省值并读取 JSON 配置中的监视字段。
fn settings(config: &Value, config_dir: &Path) -> Result<Settings, String> {
    let monitor = config
        .get("monitor")
        .and_then(Value::as_object)
        .ok_or("缺少 monitor 配置")?;
    let common = monitor.get("common").and_then(Value::as_object);
    let launch = monitor.get("launch").and_then(Value::as_object);
    let external = config.get("external").and_then(Value::as_object);
    let mode = match monitor.get("mode") {
        None => "watch",
        Some(value) => value
            .as_str()
            .filter(|mode| matches!(*mode, "watch" | "launch"))
            .ok_or("monitor.mode 只能为 watch 或 launch")?,
    };
    let target = monitor
        .get("target")
        .and_then(Value::as_str)
        .ok_or("monitor.target 必须是字符串")?
        .trim()
        .to_owned();
    if target.is_empty() {
        return Err("monitor.target 不能为空".into());
    }
    let timeout = duration(common.and_then(|m| m.get("timeout_interval")), 900.0)?;
    let poll =
        duration(common.and_then(|m| m.get("loop_interval")), 1.0)?.max(Duration::from_millis(20));
    let max_wait = duration(common.and_then(|m| m.get("max_wait")), 30.0)?;
    let check =
        duration(common.and_then(|m| m.get("check_interval")), 1.0)?.max(Duration::from_millis(20));
    let threshold = match common.and_then(|m| m.get("timeout_threshold")) {
        Some(value) => value
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or("monitor.common.timeout_threshold 必须为正整数")?,
        None => 3,
    };
    let cwd = launch
        .and_then(|m| m.get("cwd"))
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .map(|v| {
            let p = PathBuf::from(v);
            if p.is_absolute() {
                p
            } else {
                config_dir.join(p)
            }
        });
    Ok(Settings {
        mode: mode.to_owned(),
        target,
        timeout,
        poll,
        check,
        max_wait,
        threshold,
        args: launch
            .and_then(|m| m.get("args"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned(),
        cwd,
        on_end: ext(external, "on_end")?,
        on_timeout: ext(external, "on_timeout")?,
        on_wait_timeout: ext(external, "on_wait_timeout")?,
    })
}

/// 解析秒数或带 h、m、s 后缀的时间值。
fn duration(value: Option<&Value>, default: f64) -> Result<Duration, String> {
    let Some(value) = value else {
        return Ok(Duration::from_secs_f64(default));
    };
    let seconds = if let Some(n) = value.as_f64() {
        n
    } else if let Some(s) = value.as_str() {
        let trimmed = s.trim();
        let suffix = trimmed.chars().last().map(|c| c.to_ascii_lowercase());
        let factor = match suffix {
            Some('s') => Some(1.0),
            Some('m') => Some(60.0),
            Some('h') => Some(3600.0),
            _ => None,
        };
        if let Some(factor) = factor {
            trimmed[..trimmed.len() - 1]
                .parse::<f64>()
                .map_err(|_| format!("无效时间值: {s}"))?
                * factor
        } else {
            trimmed
                .parse::<f64>()
                .map_err(|_| format!("无效时间值: {s}"))?
        }
    } else {
        return Err("时间值必须为数字或时间字符串".into());
    };
    if !seconds.is_finite() || seconds < 0.0 {
        return Err("时间值必须为有限非负数".into());
    }
    Duration::try_from_secs_f64(seconds).map_err(|_| "时间值超出可表示范围".into())
}

/// 读取可选的外部动作配置。
fn ext(external: Option<&serde_json::Map<String, Value>>, key: &str) -> Result<String, String> {
    match external.and_then(|m| m.get(key)) {
        None | Some(Value::Null) => Ok(String::new()),
        Some(Value::String(value)) => Ok(value.trim().to_owned()),
        _ => Err(format!("external.{key} 必须为文本或空值")),
    }
}

/// 将显式相对文件路径解析为基于配置目录的路径。
fn resolve_target(settings: &Settings, config_dir: &Path) -> Result<String, String> {
    let target = settings.target.trim().replace('/', "\\");
    if is_device_path(&target) {
        return Err("不支持设备路径".into());
    }
    let drive_path =
        target.as_bytes().get(1) == Some(&b':') && target.as_bytes()[0].is_ascii_alphabetic();
    if drive_path && !target.as_bytes().get(2).is_some_and(|byte| *byte == b'\\') {
        return Err(format!("不支持盘符相对路径: {target}"));
    }
    let task_target = target.starts_with('\\') && !target.starts_with("\\\\");
    let absolute_file = drive_path || target.starts_with("\\\\");
    let relative_file = target.starts_with(".\\") || target.starts_with("..\\");
    if task_target {
        let normalized = normalize_rooted_path(&target)?;
        if normalized == "\\" || target.ends_with('\\') {
            return Err(format!("计划任务路径必须包含任务名: {target}"));
        }
        return Ok(normalized);
    }
    if absolute_file || relative_file {
        let resolved = if relative_file {
            let base = normalize_windows_absolute(&config_dir.to_string_lossy())?;
            normalize_windows_absolute(&format!("{base}\\{target}"))?
        } else {
            normalize_windows_absolute(&target)?
        };
        let ext = windows_extension(&resolved);
        let allowed = if settings.mode == "watch" {
            ["exe"].as_slice()
        } else {
            ["exe", "bat", "cmd", "ps1", "py"].as_slice()
        };
        if !allowed.contains(&ext.as_str()) {
            return Err(format!("目标扩展名不支持: .{ext}"));
        }
        if settings.mode == "launch" && !Path::new(&resolved).is_file() {
            return Err(format!("目标文件不存在: {resolved}"));
        }
        return Ok(resolved);
    }
    if target.contains('\\') {
        return Err(format!("相对文件路径必须带 .\\ 或 ..\\ 前缀: {target}"));
    }
    if settings.mode == "launch" {
        return Err("launch 模式不接受裸名称".into());
    }
    Ok(target.to_owned())
}

/// 判断斜杠写法归一化后的 Windows 设备路径。
fn is_device_path(path: &str) -> bool {
    let normalized = path.replace('/', "\\");
    normalized.starts_with("\\\\?\\") || normalized.starts_with("\\\\.\\")
}

/// 从 Windows 路径中读取不区分大小写的扩展名。
fn windows_extension(path: &str) -> String {
    path.rsplit(['\\', '/'])
        .next()
        .unwrap_or(path)
        .rsplit_once('.')
        .map(|(_, extension)| extension.to_ascii_lowercase())
        .unwrap_or_default()
}

/// 规范化盘符或 UNC 绝对路径中的点路径段。
fn normalize_windows_absolute(path: &str) -> Result<String, String> {
    let path = path.replace('/', "\\");
    if is_device_path(&path) {
        return Err(format!("不支持设备路径: {path}"));
    }
    let (root, rest) = if let Some(unc) = path.strip_prefix("\\\\") {
        let mut parts = unc.split('\\').filter(|part| !part.is_empty());
        let server = parts
            .next()
            .ok_or_else(|| format!("UNC 路径缺少服务器名: {path}"))?;
        let share = parts
            .next()
            .ok_or_else(|| format!("UNC 路径缺少共享名: {path}"))?;
        (
            format!("\\\\{server}\\{share}"),
            parts.collect::<Vec<_>>().join("\\"),
        )
    } else if path.as_bytes().get(1) == Some(&b':')
        && path.as_bytes()[0].is_ascii_alphabetic()
        && path.as_bytes().get(2) == Some(&b'\\')
    {
        (format!("{}:\\", &path[..1]), path[3..].to_owned())
    } else {
        return Err(format!("目标路径必须是绝对盘符或 UNC 路径: {path}"));
    };
    let mut stack = Vec::new();
    for part in rest.split('\\') {
        match part {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            _ => stack.push(part),
        }
    }
    if root.ends_with('\\') {
        Ok(format!("{root}{}", stack.join("\\")))
    } else if stack.is_empty() {
        Ok(root)
    } else {
        Ok(format!("{root}\\{}", stack.join("\\")))
    }
}

/// 规范化以根反斜杠开头的计划任务路径。
fn normalize_rooted_path(path: &str) -> Result<String, String> {
    let mut stack = Vec::new();
    for part in path[1..].split('\\') {
        match part {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            _ => stack.push(part),
        }
    }
    if stack.is_empty() {
        return Err(format!("计划任务路径必须包含任务名: {path}"));
    }
    Ok(format!("\\{}", stack.join("\\")))
}

/// 使用参数数组启动目标并关闭 shell 展开。
fn launch(target: &str, args: &str, cwd: Option<&Path>) -> Result<Child, String> {
    let extension = windows_extension(target);
    let mut command = match extension.as_str() {
        "exe" => {
            let mut command = Command::new(target);
            append_raw_arg(&mut command, args);
            command
        }
        "bat" | "cmd" => {
            let mut command = Command::new(system_executable("cmd.exe")?);
            let batch_path = if target.contains('%') {
                "%2RPM_LITERAL_TARGET%"
            } else {
                target
            };
            let command_line = if args.trim().is_empty() {
                format!(" \"\"{batch_path}\"\"")
            } else {
                format!(" \"\"{batch_path}\" {args}\"")
            };
            command.args(["/d", "/v:off", "/c"]);
            append_raw_arg(&mut command, &command_line);
            if target.contains('%') {
                command.env("2RPM_LITERAL_TARGET", target);
            }
            command
        }
        "ps1" => {
            let executable = find_on_path("pwsh.exe")
                .unwrap_or(system_executable("WindowsPowerShell/v1.0/powershell.exe")?);
            let mut command = Command::new(executable);
            let quoted_target = target.replace('\'', "''");
            let command_body = if args.trim().is_empty() {
                format!("& '{quoted_target}'")
            } else {
                format!("& '{quoted_target}' {args}")
            };
            command.args(["-NoProfile", "-Command"]).arg(command_body);
            command
        }
        "py" => {
            let mut command = if let Some(python) = find_on_path("python.exe") {
                Command::new(python)
            } else {
                let mut command =
                    Command::new(find_on_path("py.exe").ok_or("找不到 python.exe 或 py.exe")?);
                command.arg("-3");
                command
            };
            command.arg(target);
            append_raw_arg(&mut command, args);
            command
        }
        _ => return Err("不支持的程序扩展名".into()),
    };
    if let Some(dir) = cwd.or_else(|| Path::new(target).parent()) {
        command.current_dir(dir);
    }
    command.spawn().map_err(|e| format!("启动目标失败: {e}"))
}

/// 将配置中的原始参数串完整附加到 Windows 命令行。
#[cfg(windows)]
fn append_raw_arg(command: &mut Command, value: &str) {
    use std::os::windows::process::CommandExt;
    if !value.trim().is_empty() {
        command.raw_arg(format!(" {value}"));
    }
}

/// 在非 Windows 平台测试时将参数串作为单个参数传递。
#[cfg(not(windows))]
fn append_raw_arg(command: &mut Command, value: &str) {
    if !value.trim().is_empty() {
        command.arg(value);
    }
}

/// 查找 PATH 中的解释器可执行文件。
fn find_on_path(name: &str) -> Option<PathBuf> {
    std::env::split_paths(&std::env::var_os("PATH")?)
        .map(|directory| directory.join(name))
        .find(|candidate| candidate.is_file())
}

/// 通过 Win32 API 返回 Windows 系统目录。
#[cfg(windows)]
fn system_directory() -> Result<PathBuf, String> {
    use windows_sys::Win32::System::SystemInformation::GetSystemDirectoryW;
    let mut buffer = vec![0u16; 32768];
    let length = unsafe { GetSystemDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32) };
    if length == 0 || length as usize >= buffer.len() {
        return Err("无法获取 Windows 系统目录".into());
    }
    Ok(PathBuf::from(
        String::from_utf16(&buffer[..length as usize])
            .map_err(|e| format!("系统目录编码错误: {e}"))?,
    ))
}

/// 提供非 Windows 测试平台的系统目录占位路径。
#[cfg(not(windows))]
fn system_directory() -> Result<PathBuf, String> {
    Ok(PathBuf::from(r"C:\Windows\System32"))
}

/// 将系统自带工具解析为不经过 PATH 搜索的绝对路径。
fn system_executable(name: &str) -> Result<PathBuf, String> {
    Ok(system_directory()?.join(name))
}

/// 按完整进程名或路径忽略大小写匹配，并读取创建时间身份。
fn find_processes(target: &str) -> Vec<(i32, String, u64)> {
    let path_target =
        target.contains('\\') || target.contains('/') || target.as_bytes().get(1) == Some(&b':');
    let normalized_target = normalize_windows_path(target);
    let mut system = System::new();
    system.refresh_processes(ProcessesToUpdate::All, true);
    system
        .processes()
        .values()
        .filter_map(|p| {
            let name = p.name().to_string_lossy().into_owned();
            let matches = if path_target {
                p.exe().is_some_and(|path| {
                    normalize_windows_path(&path.to_string_lossy()) == normalized_target
                })
            } else {
                name.to_lowercase() == normalized_target
            };
            matches.then(|| {
                let pid = p.pid().as_u32();
                (pid as i32, name, process_identity(pid, p.start_time()))
            })
        })
        .collect()
}

/// 按固定的 PID 和创建身份检查活动任务进程，不依赖进程名匹配。
fn find_active_processes(
    active: &[(i32, String, u64, Instant, Instant, u64)],
) -> Vec<(i32, String, u64)> {
    let identities = active
        .iter()
        .map(|(pid, _, identity, _, _, _)| (*pid, *identity))
        .collect::<std::collections::HashSet<_>>();
    let mut system = System::new();
    system.refresh_processes(ProcessesToUpdate::All, true);
    system
        .processes()
        .values()
        .filter_map(|process| {
            let pid = process.pid().as_u32();
            let identity = process_identity(pid, process.start_time());
            identities.contains(&(pid as i32, identity)).then(|| {
                (
                    pid as i32,
                    process.name().to_string_lossy().into_owned(),
                    identity,
                )
            })
        })
        .collect()
}

/// 确认完整任务路径可由 Windows 任务计划程序查询。
fn ensure_task(task: &str) -> Result<(), String> {
    let output = Command::new(system_executable("schtasks.exe")?)
        .args(["/query", "/tn", task])
        .output()
        .map_err(|e| format!("查询计划任务失败: {e}"))?;
    if output.status.success() {
        Ok(())
    } else {
        Err(format!("计划任务不存在或不可访问: {task}"))
    }
}

/// 读取任务计划程序日志的最新事件记录号，作为启动事件边界。
fn task_event_boundary() -> Result<u64, String> {
    let output = Command::new(system_executable("wevtutil.exe")?)
        .args([
            "qe",
            "Microsoft-Windows-TaskScheduler/Operational",
            "/q:*",
            "/c:1",
            "/rd:true",
            "/f:xml",
        ])
        .output()
        .map_err(|e| format!("读取计划任务事件边界失败: {e}"))?;
    if !output.status.success() {
        return Err("无法读取计划任务操作日志".into());
    }
    let xml = String::from_utf8_lossy(&output.stdout);
    if xml.trim().is_empty() {
        return Ok(0);
    }
    parse_event_record_id(&xml).ok_or_else(|| "计划任务日志未返回有效事件边界".into())
}

/// 在执行计划任务之前确认 Operational 通道已启用。
fn ensure_task_channel_enabled() -> Result<(), String> {
    let channel = Command::new(system_executable("wevtutil.exe")?)
        .args([
            "gl",
            "Microsoft-Windows-TaskScheduler/Operational",
            "/f:xml",
        ])
        .output()
        .map_err(|e| format!("读取计划任务通道状态失败: {e}"))?;
    let xml = String::from_utf8_lossy(&channel.stdout).to_ascii_lowercase();
    if channel.status.success()
        && (xml.contains("<enabled>true</enabled>") || xml.contains("enabled=\"true\""))
    {
        Ok(())
    } else {
        Err("计划任务事件通道未启用或无法读取".into())
    }
}

enum TaskProcess {
    Running((i32, String, u64)),
    Ended(i32, String, Duration),
}

/// 主动启动只查询本轮记录，等待模式另保留历史启动事件以匹配仍存活的进程。
fn find_task_process(
    task: &str,
    boundary: u64,
    lookback_minutes: Option<u64>,
) -> Result<Option<TaskProcess>, String> {
    let filter = if lookback_minutes.is_some() {
        format!("/q:*[System[EventID=129 or (EventID=201 and EventRecordID>{boundary})]]")
    } else {
        format!("/q:*[System[(EventID=129 or EventID=201) and EventRecordID>{boundary}]]")
    };
    let output = Command::new(system_executable("wevtutil.exe")?)
        .args([
            "qe",
            "Microsoft-Windows-TaskScheduler/Operational",
            &filter,
            "/c:1000",
            "/rd:true",
            "/f:xml",
            "/uni:true",
        ])
        .output()
        .map_err(|e| format!("查询计划任务启动事件失败: {e}"))?;
    if !output.status.success() {
        return Err("无法查询计划任务启动事件".into());
    }
    // wevtutil 默认使用本地代码页，显式读取 UTF-16LE 才能匹配中文任务和路径。
    let units = output
        .stdout
        .as_chunks::<2>()
        .0
        .iter()
        .copied()
        .map(u16::from_le_bytes);
    let xml = char::decode_utf16(units)
        .collect::<Result<String, _>>()
        .map_err(|_| "计划任务启动事件编码错误")?;
    let mut system = System::new();
    Ok(select_task_process(
        &xml,
        task,
        boundary,
        lookback_minutes,
        |event_time, pid, path| {
            if system.processes().is_empty() {
                system.refresh_processes(ProcessesToUpdate::All, true);
            }
            let process = system.process(sysinfo::Pid::from_u32(pid))?;
            if normalize_windows_path(&process.exe()?.to_string_lossy())
                != normalize_windows_path(path)
                || (process_creation_unix(pid, process.start_time()) - event_time).abs() > 1.0
            {
                return None;
            }
            Some((
                pid as i32,
                process.name().to_string_lossy().into_owned(),
                process_identity(pid, process.start_time()),
            ))
        },
    ))
}

/// 只配对本轮同任务、同 PID、同路径的启动和完成记录，避免重放历史结束通知。
fn select_task_process(
    xml: &str,
    task: &str,
    boundary: u64,
    lookback_minutes: Option<u64>,
    mut validate: impl FnMut(f64, u32, &str) -> Option<(i32, String, u64)>,
) -> Option<TaskProcess> {
    let task_key = normalize_windows_path(task);
    let mut starts = Vec::new();
    let mut ends = Vec::new();
    for event in event_blocks(xml) {
        let Some(name) = event_data(event, "TaskName") else {
            continue;
        };
        if normalize_windows_path(&name) != task_key {
            continue;
        }
        let (Some(record), Some(time)) =
            (parse_event_record_id(event), parse_event_time_unix(event))
        else {
            continue;
        };
        if event.contains("<EventID>201</EventID>") && record > boundary {
            if let (Some(pid), Some(path)) = (
                event_data(event, "EnginePID").and_then(|p| p.parse::<u32>().ok()),
                event_data(event, "ActionName"),
            ) {
                ends.push((record, time, pid, normalize_windows_path(&path)));
            }
        } else if event.contains("<EventID>129</EventID>") {
            if record <= boundary
                && !lookback_minutes
                    .is_some_and(|minutes| now_unix() - time <= minutes as f64 * 60.0)
            {
                continue;
            }
            if let (Some(pid), Some(path)) = (
                event_data(event, "ProcessID").and_then(|p| p.parse::<u32>().ok()),
                event_data(event, "Path"),
            ) {
                starts.push((record, time, pid, path));
            }
        }
    }
    starts.sort_by(|a, b| b.1.total_cmp(&a.1));
    for (record, time, pid, path) in starts {
        if let Some((_, end, _, _)) = ends.iter().rev().find(|(id, end, engine, action)| {
            *id > record
                && *end >= time
                && *engine == pid
                && *action == normalize_windows_path(&path)
        }) {
            let name = Path::new(&path).file_name()?.to_string_lossy().into_owned();
            return Some(TaskProcess::Ended(
                pid as i32,
                name,
                Duration::from_secs_f64(end - time),
            ));
        }
        if let Some(process) = validate(time, pid, &path) {
            return Some(TaskProcess::Running(process));
        }
    }
    None
}

/// 根据进程创建时间计算监视起点。
fn process_started(identity: u64, now_unix: f64, now: Instant) -> Instant {
    let created = if identity > 116_444_736_000_000_000 {
        (identity - 116_444_736_000_000_000) as f64 / 10_000_000.0
    } else {
        identity as f64
    };
    now.checked_sub(Duration::from_secs_f64((now_unix - created).max(0.0)))
        .unwrap_or(now)
}

/// 拆分 wevtutil 返回的 XML 事件块。
fn event_blocks(xml: &str) -> Vec<&str> {
    xml.split("<Event ")
        .skip(1)
        .filter_map(|part| part.split_once("</Event>").map(|(event, _)| event))
        .collect()
}

/// 从 XML 事件中读取事件记录号。
fn parse_event_record_id(xml: &str) -> Option<u64> {
    let value = xml
        .split_once("<EventRecordID>")?
        .1
        .split_once("</EventRecordID>")?
        .0;
    value.trim().parse().ok()
}

/// wevtutil 输出的 XML 属性可能使用单引号或双引号。
fn event_attribute<'a>(tag: &'a str, key: &str) -> Option<&'a str> {
    let value = tag.split_once(key)?.1;
    let quote = value.chars().next()?;
    value
        .strip_prefix(['\'', '"'])?
        .split_once(quote)
        .map(|(text, _)| text)
}

/// 从事件 SystemTime 解析 Unix 秒时间戳。
fn parse_event_time_unix(xml: &str) -> Option<f64> {
    let value = event_attribute(xml, "SystemTime=")?;
    let date_time = value.strip_suffix('Z')?;
    let (date, time) = date_time.split_once('T')?;
    let mut date = date.split('-').map(|part| part.parse::<i64>().ok());
    let year = date.next()??;
    let month = date.next()??;
    let day = date.next()??;
    let mut time = time.split(':');
    let hour = time.next()?.parse::<i64>().ok()?;
    let minute = time.next()?.parse::<i64>().ok()?;
    let second_text = time.next()?;
    let (second, fraction) = second_text.split_once('.').unwrap_or((second_text, "0"));
    let second = second.parse::<i64>().ok()?;
    let fraction = format!("{fraction:0<9}");
    let nanos = fraction.get(..9)?.parse::<u32>().ok()?;
    let adjusted_year = year - i64::from(month <= 2);
    let era = adjusted_year.div_euclid(400);
    let year_of_era = adjusted_year - era * 400;
    let adjusted_month = month + if month > 2 { -3 } else { 9 };
    let day_of_year = (153 * adjusted_month + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    let days = era * 146097 + day_of_era - 719468;
    Some((days * 86400 + hour * 3600 + minute * 60 + second) as f64 + nanos as f64 / 1e9)
}

/// 获取当前 Unix 秒时间戳。
fn now_unix() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_secs_f64())
        .unwrap_or(0.0)
}

/// 从 XML 事件中读取指定名称的数据字段。
fn event_data(xml: &str, name: &str) -> Option<String> {
    let (_, after) = xml
        .split("<Data ")
        .skip(1)
        .filter_map(|data| data.split_once('>'))
        .find(|(tag, _)| event_attribute(tag, "Name=") == Some(name))?;
    let content = after.split_once("</Data>")?.0;
    Some(xml_unescape(content.trim()))
}

/// 将 Windows XML 常见实体还原为字段文本。
fn xml_unescape(value: &str) -> String {
    value
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
}

/// 规范化 Windows 路径以进行不区分大小写的身份比较。
fn normalize_windows_path(path: &str) -> String {
    path.replace('/', "\\")
        .trim_end_matches('\\')
        .to_lowercase()
}

/// 读取进程的高精度创建身份，无法读取时返回 sysinfo 提供的时间值。
#[cfg(windows)]
fn process_identity(pid: u32, fallback: u64) -> u64 {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Threading::{
        GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            return fallback;
        }
        let mut creation = std::mem::zeroed();
        let mut exit = std::mem::zeroed();
        let mut kernel = std::mem::zeroed();
        let mut user = std::mem::zeroed();
        let read = GetProcessTimes(handle, &mut creation, &mut exit, &mut kernel, &mut user);
        CloseHandle(handle);
        if read == 0 {
            fallback
        } else {
            ((creation.dwHighDateTime as u64) << 32) | creation.dwLowDateTime as u64
        }
    }
}

/// 读取进程创建时间并转换为 Unix 秒，供任务事件身份校验。
#[cfg(windows)]
fn process_creation_unix(pid: u32, fallback: u64) -> f64 {
    let filetime = process_identity(pid, fallback);
    if filetime <= fallback {
        return fallback as f64;
    }
    (filetime as f64 - 116_444_736_000_000_000.0) / 10_000_000.0
}

/// 在非 Windows 平台使用 sysinfo 的进程创建时间作为身份值。
#[cfg(not(windows))]
fn process_identity(_: u32, fallback: u64) -> u64 {
    fallback
}

/// 在非 Windows 平台以 sysinfo 创建时间核对任务事件时间。
#[cfg(not(windows))]
fn process_creation_unix(_: u32, fallback: u64) -> f64 {
    fallback as f64
}

/// 执行任务计划程序，并保留标准错误作为失败原因。
fn trigger_task(task: &str) -> Result<(), String> {
    let output = Command::new(system_executable("schtasks.exe")?)
        .args(["/run", "/tn", task])
        .output()
        .map_err(|e| format!("启动计划任务失败: {e}"))?;
    if output.status.success() {
        return Ok(());
    }
    let detail = String::from_utf8_lossy(&output.stderr).trim().to_owned();
    Err(format!("启动计划任务失败: {task} {detail}"))
}

/// 外部程序按配置目录解析，不继承监视目标的启动参数和工作目录。
fn start_action(action: &str, config_dir: &Path) -> Result<String, String> {
    let task = action.strip_prefix("task:");
    let program = action.strip_prefix("program:");
    let value = task.or(program).unwrap_or(action).trim();
    let path = config_dir.join(value);
    if task.is_none() && path.is_file() {
        let target = path.to_string_lossy();
        launch(&target, "", None)?;
        return Ok(target.into_owned());
    }
    if program.is_some() || (task.is_none() && Path::new(value).is_absolute()) {
        return Err("程序文件不存在或无法访问".into());
    }
    if task.is_none() && ensure_task(value).is_err() {
        return Err("找不到程序文件或可访问的计划任务".into());
    }
    trigger_task(value).map_err(|_| "计划任务不存在或无法启动")?;
    Ok(value.to_owned())
}

/// 只有成功启动时才发送外部事件并允许解除超时监视。
fn perform(
    action: &str,
    config_dir: &Path,
    event: &str,
    name: &str,
    pid: i32,
    emit: &mut impl FnMut(&str, Value),
) -> bool {
    if action.is_empty() {
        return false;
    }
    match start_action(action, config_dir) {
        Ok(value) => {
            emit("on_external", external_vars(&value, event, name, pid));
            true
        }
        Err(reason) => {
            emit(
                "external_error",
                json!(format!("外部动作 {event} 启动失败，{reason}")),
            );
            false
        }
    }
}

/// 校验和界面预览复用实际事件的变量构造方式和字段类型。
pub fn sample_variables(event: &str, name: &str) -> Value {
    match event {
        "on_wait_timeout" => wait_vars(name, Duration::from_secs(30)),
        "on_external" => external_vars(r"C:\Apps\example.exe", "on_end", name, 1234),
        _ => vars(name, 1234, Duration::from_secs(900)),
    }
}

/// 外部程序启动事件包含触发原因和实际程序路径。
fn external_vars(value: &str, event: &str, name: &str, pid: i32) -> Value {
    let display = Path::new(value)
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or(value);
    json!({"external_program_name": display, "external_program_path": value, "process_name": name, "process_pid": pid, "trigger_event": event})
}

/// 等待超时时还没有进程 PID 或运行时长。
fn wait_vars(name: &str, duration: Duration) -> Value {
    json!({"process_name": name, "process_wait_time": format_duration(duration)})
}

/// 构造进程结束和运行超时事件的变量。
fn vars(name: &str, pid: i32, duration: Duration) -> Value {
    json!({"process_name": name, "process_pid": pid, "process_run_time": format_duration(duration)})
}

/// 将时长格式化为 HH:MM:SS。
fn format_duration(duration: Duration) -> String {
    let seconds = duration.as_secs();
    format!(
        "{:02}:{:02}:{:02}",
        seconds / 3600,
        (seconds / 60) % 60,
        seconds % 60
    )
}

/// 已退出的短任务和持续跟踪的进程共用结束通知及外部动作。
fn finish(
    settings: &Settings,
    config_dir: &Path,
    name: &str,
    pid: i32,
    duration: Duration,
    emit: &mut impl FnMut(&str, Value),
) {
    emit("on_end", vars(name, pid, duration));
    perform(&settings.on_end, config_dir, "on_end", name, pid, emit);
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 验证缺省值处理和 watch 目标模式。
    #[test]
    fn validates_watch_process_target_with_defaults() {
        let config = json!({"monitor":{"target":"worker.exe"}});
        assert!(validate(&config, Path::new(r"C:\app")).is_ok());
    }

    /// 拒绝不支持的模式和设备路径。
    #[test]
    fn rejects_invalid_modes_and_device_paths() {
        assert!(
            validate(
                &json!({"monitor":{"mode":"other","target":"x.exe"}}),
                Path::new(r"C:\app")
            )
            .is_err()
        );
        assert!(
            validate(
                &json!({"monitor":{"mode":"watch","target":r"\\?\C:\x.exe"}}),
                Path::new(r"C:\app")
            )
            .is_err()
        );
        assert!(validate(&json!({"monitor":{"target":"\\"}}), Path::new(r"C:\app")).is_err());
    }

    /// 拒绝 drive-relative、隐式目录相对和斜杠设备路径。
    #[test]
    fn rejects_ambiguous_windows_target_syntax() {
        for target in ["C:foo.exe", "dir/a.exe", "//?/C:/x.exe", "//./C:/x.exe"] {
            let config = json!({"monitor":{"mode":"watch","target":target}});
            assert!(validate(&config, Path::new(r"C:\app")).is_err(), "{target}");
        }
    }

    /// 词法规范化显式相对路径和 UNC 路径，不要求 watch 文件存在。
    #[test]
    fn normalizes_relative_and_unc_targets_without_filesystem_lookup() {
        let settings = settings(
            &json!({"monitor":{"mode":"watch","target":r".\folder\..\worker.exe"}}),
            Path::new(r"C:\app"),
        )
        .unwrap();
        assert_eq!(
            resolve_target(&settings, Path::new(r"C:\app")).unwrap(),
            r"C:\app\worker.exe"
        );
        assert_eq!(
            normalize_windows_absolute(r"\\server\share\folder\..\worker.exe").unwrap(),
            r"\\server\share\worker.exe"
        );
        assert!(normalize_windows_absolute(r"\\server").is_err());
    }

    /// 按事件中的真实创建时间计算任务进程已运行时长。
    #[test]
    fn derives_runtime_from_process_creation_identity() {
        let now = Instant::now();
        let start = process_started(100, 110.0, now);
        assert!(now.duration_since(start) >= Duration::from_secs(9));
        assert!(now.duration_since(start) <= Duration::from_secs(11));
        let filetime = 116_444_736_000_000_000 + 100 * 10_000_000;
        let start = process_started(filetime, 110.0, now);
        assert!(now.duration_since(start) >= Duration::from_secs(9));
        assert!(now.duration_since(start) <= Duration::from_secs(11));
    }

    /// 裸名称忽略大小写，仍要求完整名称并保留真实进程名。
    #[cfg(windows)]
    #[test]
    fn finds_process_by_case_insensitive_name() {
        let exe = std::env::current_exe().unwrap();
        let name = exe.file_name().unwrap().to_str().unwrap();
        let pid = std::process::id() as i32;
        assert!(
            find_processes(&name.to_uppercase())
                .iter()
                .any(|(id, actual, _)| *id == pid && actual == name)
        );
        assert!(
            !find_processes(&name[1..])
                .iter()
                .any(|(id, _, _)| *id == pid)
        );
    }

    /// 按 PID 和创建身份复查任务实例，不受进程名称差异影响。
    #[test]
    fn tracks_task_processes_by_pid_and_creation_identity() {
        let mut system = System::new();
        system.refresh_processes(ProcessesToUpdate::All, true);
        let pid = std::process::id();
        let process = system
            .processes()
            .values()
            .find(|process| process.pid().as_u32() == pid)
            .unwrap();
        let identity = process_identity(pid, process.start_time());
        let now = Instant::now();
        let active = vec![(
            pid as i32,
            "other-process-name.exe".to_owned(),
            identity,
            now,
            now,
            0,
        )];
        let found = find_active_processes(&active);
        assert_eq!(found.len(), 1);
        assert_eq!((found[0].0, found[0].2), (pid as i32, identity));
    }

    /// 按事件时间从新到旧选择首个有效实例。
    #[test]
    fn selects_newest_valid_task_instance() {
        let xml = r"<Event xmlns='urn:test'><EventID>129</EventID><TimeCreated SystemTime='1970-01-01T00:00:20Z'/><EventRecordID>20</EventRecordID><Data Name='TaskName'>\job</Data><Data Name='Path'>older.exe</Data><Data Name='ProcessID'>20</Data></Event>
        <Event xmlns='urn:test'><EventID>129</EventID><TimeCreated SystemTime='1970-01-01T00:00:30Z'/><EventRecordID>30</EventRecordID><Data Name='TaskName'>\job</Data><Data Name='Path'>new.exe</Data><Data Name='ProcessID'>30</Data></Event>";
        assert!(matches!(
            select_task_process(xml, r"\Job", 0, None, |_, pid, path| {
                (pid == 20 && path == "older.exe")
                    .then(|| (pid as i32, path.to_owned(), pid as u64))
            }),
            Some(TaskProcess::Running((20, name, 20))) if name == "older.exe"
        ));
        assert!(matches!(
            select_task_process(xml, r"\job", 0, None, |_, pid, path| {
                Some((pid as i32, path.to_owned(), pid as u64))
            }),
            Some(TaskProcess::Running((30, name, 30))) if name == "new.exe"
        ));
    }

    /// 真实任务日志按记录号倒序返回，动作结束时的 EnginePID 对应启动时的 ProcessID。
    #[test]
    fn recognizes_task_ending_before_first_poll() {
        let xml = r"<Event xmlns='urn:test'><System><EventID>201</EventID><TimeCreated SystemTime='1970-01-01T00:00:02.125Z'/><EventRecordID>46</EventRecordID></System><EventData><Data Name='TaskName'>\甲&amp;乙</Data><Data Name='ActionName'>C:\程序\Worker.exe</Data><Data Name='EnginePID'>77</Data></EventData></Event>
        <Event xmlns='urn:test'><System><EventID>129</EventID><TimeCreated SystemTime='1970-01-01T00:00:02Z'/><EventRecordID>42</EventRecordID></System><EventData><Data Name='TaskName'>\甲&amp;乙</Data><Data Name='Path'>C:\程序\worker.exe</Data><Data Name='ProcessID'>77</Data></EventData></Event>";
        let find = |text: &str, boundary, watch| {
            select_task_process(text, r"\甲&乙", boundary, watch, |_, _, _| None)
        };
        for watch in [None, Some(10)] {
            assert!(matches!(
                find(xml, 41, watch),
                Some(TaskProcess::Ended(77, name, duration))
                    if name == "worker.exe" && duration == Duration::from_millis(125)
            ));
            assert!(find(xml, 42, watch).is_none());
            assert!(find(xml, 46, watch).is_none());
        }
        // 等待开始时仍在运行的实例，可在首次轮询前结束。历史完成事件不能重放。
        assert!(matches!(
            find(xml, 43, Some(u64::MAX)),
            Some(TaskProcess::Ended(77, _, _))
        ));
        assert!(find(xml, 46, Some(u64::MAX)).is_none());
        for different in [
            xml.replacen("77", "78", 1),
            xml.replace("Worker.exe", "other.exe"),
            xml.replacen("甲", "丙", 1),
            xml.replace(">46<", ">40<"),
            xml.replace("02.125Z", "01.125Z"),
        ] {
            assert!(find(&different, 39, None).is_none());
        }
    }

    /// 验证轮询间隔和阈值配置拒绝无效值。
    #[test]
    fn rejects_invalid_poll_settings() {
        for common in [
            json!({"check_interval":"bad"}),
            json!({"timeout_threshold":0}),
            json!({"timeout_threshold":"oops"}),
        ] {
            assert!(
                validate(
                    &json!({"monitor":{"target":"test.exe","common":common}}),
                    Path::new(".")
                )
                .is_err()
            );
        }
    }

    /// 解析时间后缀并拒绝非法值。
    #[test]
    fn parses_duration_values() {
        assert_eq!(
            duration(Some(&json!("2m")), 0.0).unwrap(),
            Duration::from_secs(120)
        );
        assert!(duration(Some(&json!("bad")), 0.0).is_err());
        assert!(duration(Some(&json!("中文")), 0.0).is_err());
        assert!(duration(Some(&json!("1e9999s")), 0.0).is_err());
    }

    /// 验证事件日志中的记录号、任务字段与 XML 转义内容解析。
    #[test]
    fn parses_task_event_fields() {
        let xml = r#"<Event xmlns="urn:test"><System><TimeCreated SystemTime="1970-01-01T00:00:00.0000000Z"/><EventRecordID>42</EventRecordID></System><EventData><Data Name="TaskName">\Folder&amp;Name\Job</Data><Data Name="Path">C:\Tools\worker.exe</Data><Data Name="ProcessID">10</Data></EventData></Event>"#;
        let block = event_blocks(xml).pop().unwrap();
        assert_eq!(parse_event_record_id(block), Some(42));
        assert_eq!(
            event_data(block, "TaskName").as_deref(),
            Some("\\Folder&Name\\Job")
        );
        assert_eq!(
            event_data(block, "Path").as_deref(),
            Some(r"C:\Tools\worker.exe")
        );
        assert_eq!(event_data(block, "ProcessID").as_deref(), Some("10"));
        assert_eq!(parse_event_time_unix(block), Some(0.0));
    }

    /// wevtutil 返回单引号属性，中文路径和 XML 实体不能干扰相邻事件。
    #[test]
    fn parses_windows_task_events_with_single_quotes() {
        let xml = r"<Event xmlns='urn:test'><System><TimeCreated SystemTime='1970-01-01T00:00:01.1250000Z'/><EventRecordID>43</EventRecordID></System><EventData><Data Name='TaskName'>\中文\甲&amp;乙</Data><Data Name='Path'>C:\程序\A&amp;lt;.exe</Data><Data Name='ProcessID'>11</Data></EventData></Event><Event xmlns='urn:test'><EventRecordID>44</EventRecordID></Event>";
        let blocks = event_blocks(xml);
        assert_eq!(parse_event_time_unix(blocks[0]), Some(1.125));
        assert_eq!(
            event_data(blocks[0], "TaskName").as_deref(),
            Some(r"\中文\甲&乙")
        );
        assert_eq!(
            event_data(blocks[0], "Path").as_deref(),
            Some(r"C:\程序\A&lt;.exe")
        );
        assert_eq!(event_data(blocks[0], "ProcessID").as_deref(), Some("11"));
        assert_eq!(parse_event_record_id(blocks[1]), Some(44));
        assert_eq!(event_data(blocks[1], "ProcessID"), None);
    }

    /// 验证原始参数被传给程序，不在 Rust 中重做引号拆分。
    #[test]
    fn parses_launch_arguments() {
        let target = system_executable("cmd.exe").unwrap();
        let cfg =
            json!({"monitor":{"target":target, "mode":"launch","launch":{"args":"/d /c exit 42"}}});
        let parsed = settings(&cfg, Path::new(".")).unwrap();
        assert_eq!(
            launch(
                target.to_str().unwrap(),
                &parsed.args,
                parsed.cwd.as_deref()
            )
            .unwrap()
            .wait()
            .unwrap()
            .code(),
            Some(42)
        );
    }

    /// 用含空格和百分号的临时批处理路径验证启动时不展开路径文本。
    #[cfg(windows)]
    #[test]
    fn launches_batch_file_with_percent_and_spaces_in_path() {
        use std::fs;
        use std::time::{SystemTime, UNIX_EPOCH};

        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let directory = std::env::temp_dir().join(format!("rpm monitor %NAME% {unique}"));
        fs::create_dir_all(&directory).unwrap();
        let target = directory.join("batch file.cmd");
        let marker = directory.join("marker file.txt");
        fs::write(
            &target,
            "@echo off\r\necho started > \"marker file.txt\"\r\n",
        )
        .unwrap();
        let config = json!({"monitor":{"mode":"launch","target":target.to_string_lossy()}});
        let parsed = settings(&config, &directory).unwrap();
        let result = launch(
            target.to_str().unwrap(),
            &parsed.args,
            parsed.cwd.as_deref(),
        )
        .unwrap()
        .wait()
        .unwrap();
        assert!(result.success());
        assert!(marker.is_file());
        fs::remove_dir_all(directory).unwrap();
    }

    /// 只有空值和空文本可省略外部动作，错误类型不能被当作未配置。
    #[test]
    fn validates_external_action_types() {
        for (action, valid) in [(Value::Null, true), (json!(" "), true), (json!(42), false)] {
            let config = json!({"monitor":{"target":"worker.exe"}, "external":{"on_end":action}});
            assert_eq!(validate(&config, Path::new(".")).is_ok(), valid);
        }
    }

    /// 验证外部程序通过绝对系统路径启动并发出成功事件。
    #[cfg(windows)]
    #[test]
    fn performs_external_program_action() {
        let program = system_executable("cmd.exe").unwrap();
        let mut events = Vec::new();
        assert!(perform(
            &format!("program:{}", program.display()),
            Path::new("."),
            "on_timeout",
            "worker.exe",
            42,
            &mut |event, value| events.push((event.to_owned(), value)),
        ));
        assert_eq!(events[0].0, "on_external");
        assert_eq!(events[0].1["process_pid"], 42);
    }

    /// 为父测试提供一个无外部依赖的短命子进程。
    #[test]
    fn short_lived_child_fixture() {
        thread::sleep(Duration::from_millis(120));
    }

    /// 启动并监视自身测试二进制，确认真实进程结束事件与 PID 变量。
    #[test]
    fn emits_end_for_short_lived_child_process() {
        let executable = std::env::current_exe().unwrap();
        let config = json!({
            "monitor": {
                "mode": "launch",
                "target": executable.to_string_lossy(),
                "launch": {"args": "--exact tests::short_lived_child_fixture --nocapture"},
                "common": {"loop_interval": "0.02s", "timeout_interval": "30s"}
            }
        });
        let mut events = Vec::new();
        run(&config, executable.parent().unwrap(), |event, value| {
            events.push((event.to_owned(), value));
        })
        .unwrap();
        let (event, value) = events.iter().find(|(event, _)| event == "on_end").unwrap();
        assert_eq!(event, "on_end");
        assert!(value["process_pid"].as_i64().unwrap() > 0);
        assert_eq!(
            value["process_name"],
            executable.file_name().unwrap().to_string_lossy().as_ref()
        );
    }
}
