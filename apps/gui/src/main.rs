#![allow(non_snake_case)]
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use rpm_gui::session::Session;
use serde_json::Value;
use std::{env, path::PathBuf, sync::Mutex};
use tauri::{AppHandle, Manager, State, WindowEvent};

struct Host {
    session: Mutex<Session>,
    smoke: bool,
}

/// 文件路径只能来自原生选择器。
fn choose(purpose: &str) -> Option<PathBuf> {
    let exe = env::current_exe().ok()?;
    let dialog = rfd::FileDialog::new().set_directory(rpm_core::data_directory(exe.parent()?));
    match purpose {
        "open" => dialog.add_filter("YAML", &["yaml", "yml"]).pick_file(),
        "save" => dialog
            .add_filter("YAML", &["yaml", "yml"])
            .set_file_name("config.yaml")
            .save_file(),
        "directory" => dialog.pick_folder(),
        "file" => dialog
            .add_filter("程序或脚本", &["exe", "cmd", "bat", "ps1", "py"])
            .pick_file(),
        "image" => dialog
            .add_filter("图片", &["png", "jpg", "jpeg"])
            .pick_file(),
        _ => None,
    }
}

/// 所有窗口命令串行核对文档身份，确认关闭后才终止宿主。
#[tauri::command]
fn dispatch(command: Value, host: State<'_, Host>, app: AppHandle) -> Value {
    let mut session = host.session.lock().unwrap();
    let reply = session.dispatch(command);
    if session.exit_requested {
        drop(session);
        app.exit(0);
    }
    reply
}

/// Vue 成功接受首个快照后才会带着非零版本号再次轮询。
#[tauri::command]
fn poll(after_version: u64, host: State<'_, Host>, app: AppHandle) -> Value {
    let result = host.session.lock().unwrap().poll(after_version);
    if host.smoke && after_version > 0 {
        app.exit(0);
    }
    result
}

/// 取回当前测试的临时截图。
#[tauri::command]
fn preview(preview_id: String, host: State<'_, Host>) -> Option<String> {
    host.session.lock().unwrap().preview_image(&preview_id)
}

/// 仅在有效的上传事务中使用系统选择器。
#[tauri::command]
fn choose_image(context: Value, host: State<'_, Host>) -> Option<PathBuf> {
    host.session.lock().unwrap().choose_image(&context)
}

/// 支持拖放和旧版显式配置参数。无参数时打开默认配置或新草稿。
fn startup_path(root: &std::path::Path, args: &[String]) -> Result<Option<PathBuf>, &'static str> {
    let name = match args {
        [] => return Ok(Some(root.join("config.yaml")).filter(|file| file.exists())),
        [name] if !name.starts_with('-') => name,
        [flag, name] if matches!(flag.as_str(), "-c" | "--config") && !name.is_empty() => name,
        _ => return Err("用法  2RPM-GUI.exe [-c] [配置路径]"),
    };
    Ok(Some(rpm_core::config::config_path(root, name)))
}

/// 从可执行文件所在目录打开默认文档，接受拖放的配置路径。
fn main() {
    let exe = env::current_exe().expect("读取程序路径");
    let root = exe.parent().unwrap();
    let args: Vec<String> = env::args().skip(1).collect();
    if args == ["--internal-worker"] {
        return rpm_gui::worker::serve();
    }
    if args.iter().any(|s| s == "--self-update-verify") {
        std::process::exit(rpm_core::verify(&exe, &args, "gui"));
    }
    let smoke = args == ["--smoke-test"];
    if !smoke {
        // 安装与升级回调必须早于参数解析。取消过的下载不能在下次启动时自动安装。
        velopack::VelopackApp::build()
            .set_auto_apply_on_startup(false)
            .on_after_update_fast_callback(|_| {
                // 若入口正被占用，下一次正常启动会重试并显示诊断。
                let _ = rpm_gui::refresh_launcher(root);
            })
            .run();
    }
    let path = if smoke {
        None
    } else {
        startup_path(rpm_core::data_directory(root), &args).unwrap_or_else(|message| {
            rfd::MessageDialog::new()
                .set_title("2RPM 配置")
                .set_description(message)
                .show();
            std::process::exit(2)
        })
    };
    let session = Session::new(root.to_owned(), path, choose);
    tauri::Builder::default()
        .runtime(tauri_runtime_wry::Wry::default())
        .manage(Host {
            session: Mutex::new(session),
            smoke,
        })
        .invoke_handler(tauri::generate_handler![
            dispatch,
            poll,
            preview,
            choose_image
        ])
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let host = window.state::<Host>();
                let session = host.session.lock().unwrap();
                if session.connected
                    && !session.exit_requested
                    && let Some(view) = window.get_webview_window("main")
                {
                    api.prevent_close();
                    drop(session);
                    let _ = view.eval("window.dispatchEvent(new Event('2rpm-close-requested'))");
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("启动 2RPM 配置窗口失败");
}

/// 用临时目录确认显式配置和未保存草稿的启动语义。
#[test]
fn startup_paths() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    assert!(startup_path(root, &[]).unwrap().is_none());
    for flag in ["-c", "--config"] {
        assert_eq!(
            startup_path(root, &[flag.into(), "示例".into()])
                .unwrap()
                .unwrap(),
            root.join("示例.yaml")
        );
    }
    assert!(startup_path(root, &["-c".into()]).is_err());
}
