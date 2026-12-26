#![windows_subsystem = "windows"]
//! 本地旧版配置迁移器。文件选择和拖入只生成预览，写入需要单独确认。
#[cfg(test)]
mod files;
mod ui;
mod validator;

use rpm_config_migrator::queue::Queue;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    env,
    path::PathBuf,
    process::Command,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    thread,
};
use tao::{
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy},
};
use validator::Validator;

const TITLE: &str = "2RPM 旧版配置迁移器";

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "lowercase")]
enum Action {
    Ready,
    Pick,
    Clear,
    Remove {
        id: usize,
    },
    Reload {
        id: usize,
    },
    Open {
        id: usize,
    },
    Start,
    Stop,
    #[serde(skip)]
    Add(Vec<PathBuf>),
}

enum Message {
    Request(Action),
    Update(Value),
    Finished(Queue, Option<String>),
}

/// 文件操作始终由单个工作线程独占列表。界面只接收进度和脱敏后的行。
fn work(mut queue: Queue, action: Action, stop: Arc<AtomicBool>, proxy: EventLoopProxy<Message>) {
    let mut notice = None;
    match action {
        Action::Add(paths) => {
            let duplicates = queue.add(paths);
            if duplicates > 0 {
                notice = Some(format!("已跳过 {duplicates} 份重复配置。"));
            }
        }
        Action::Reload { id } => queue.reload(id),
        Action::Start => match Validator::prepare() {
            Ok(checker) => queue.run(
                &stop,
                |tmp| checker.check(tmp),
                |completed, row| {
                    let _ =
                        proxy.send_event(Message::Update(json!({"completed":completed,"row":row})));
                },
            ),
            Err(error) => notice = Some(error),
        },
        _ => unreachable!(),
    }
    let _ = proxy.send_event(Message::Finished(queue, notice));
}

/// 双击只显示主窗口。初始文件与原生拖入共用同一条只读路径。
fn run() -> Result<(), Box<dyn std::error::Error>> {
    let event_loop = EventLoopBuilder::<Message>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let (window, view) = ui::build(&event_loop, proxy.clone())?;
    let mut initial: Vec<_> = env::args_os().skip(1).map(PathBuf::from).collect();
    let mut available = Some(Queue::default());
    let stop = Arc::new(AtomicBool::new(false));
    let mut closing = false;
    let send = move |data: Value| {
        let _ = view.evaluate_script(&format!("window.receive({data})"));
    };

    event_loop.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                if available.is_some() {
                    *flow = ControlFlow::Exit;
                } else {
                    closing = true;
                    stop.store(true, Ordering::Release);
                    send(json!({"stopping":true}));
                }
            }
            Event::UserEvent(Message::Update(data)) => send(data),
            Event::UserEvent(Message::Finished(queue, notice)) => {
                send(json!({"rows":queue.rows(),"notice":notice}));
                available = Some(queue);
                if closing {
                    *flow = ControlFlow::Exit;
                }
            }
            Event::UserEvent(Message::Request(Action::Stop)) => {
                stop.store(true, Ordering::Release);
                send(json!({"stopping":true}));
            }
            Event::UserEvent(Message::Request(action)) => {
                let Some(queue) = available.as_mut() else {
                    if matches!(action, Action::Add(_)) {
                        send(json!({"notice":"正在处理配置，请完成后再拖入文件。"}));
                    }
                    return;
                };
                let action = match action {
                    Action::Ready => {
                        window.set_visible(true);
                        window.set_focus();
                        if initial.is_empty() {
                            send(json!({"rows":queue.rows()}));
                            return;
                        }
                        Action::Add(std::mem::take(&mut initial))
                    }
                    Action::Pick => {
                        let Some(paths) = ui::choose(&window) else {
                            return;
                        };
                        Action::Add(paths)
                    }
                    other => other,
                };
                match action {
                    Action::Open { id } => {
                        if let Some(dir) = queue.output_dir(id)
                            && Command::new(
                                PathBuf::from(env::var_os("SystemRoot").unwrap_or_default())
                                    .join("explorer.exe"),
                            )
                            .arg(dir)
                            .spawn()
                            .is_err()
                        {
                            send(json!({"notice":"未能打开文件夹，请按预览中的路径查看副本。"}));
                        }
                        return;
                    }
                    Action::Remove { id } => queue.remove(id),
                    Action::Clear => queue.clear(),
                    Action::Start | Action::Add(_) | Action::Reload { .. } => {
                        let mode = if matches!(action, Action::Start) {
                            "run"
                        } else {
                            "read"
                        };
                        send(json!({"busy":mode}));
                        let queue = available.take().unwrap();
                        let proxy = proxy.clone();
                        stop.store(false, Ordering::Release);
                        let stop = stop.clone();
                        thread::spawn(move || work(queue, action, stop, proxy));
                        return;
                    }
                    _ => unreachable!(),
                }
                send(json!({"rows":queue.rows()}));
            }
            _ => {}
        }
    })
}

/// 没有控制台时也要让用户知道窗口初始化失败的原因。
fn main() {
    if run().is_err() {
        rfd::MessageDialog::new()
            .set_title(TITLE)
            .set_level(rfd::MessageLevel::Error)
            .set_description("无法创建迁移窗口。请确认 Microsoft Edge WebView2 运行时已安装，且本地应用数据目录可写。")
            .show();
    }
}
