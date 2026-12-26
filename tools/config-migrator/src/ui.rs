//! 本地 WebView2 窗口。前端只能按编号请求操作，不能自行指定磁盘路径。
use super::{Action, Message, TITLE};
use serde_json::json;
use std::{env, path::PathBuf};
use tao::{
    dpi::{LogicalSize, PhysicalPosition},
    event_loop::{EventLoop, EventLoopProxy},
    platform::windows::{IconExtWindows, WindowBuilderExtWindows},
    window::{Icon, Window, WindowBuilder},
};
use wry::{
    DragDropEvent, NewWindowResponse, WebContext, WebView, WebViewBuilder, WebViewBuilderExtWindows,
};

/// 取消系统选择框后继续保留主窗口和原有列表。
pub(super) fn choose(window: &Window) -> Option<Vec<PathBuf>> {
    rfd::FileDialog::new()
        .set_parent(window)
        .set_title("选择 2RPM v3 / v4 配置文件（可多选）")
        .add_filter("YAML 配置文件", &["yaml", "yml"])
        .pick_files()
}

/// 初始尺寸按屏幕缩放，主窗口居中，文件拖放统一交给 WebView2。
fn window(events: &EventLoop<Message>) -> Result<Window, tao::error::OsError> {
    let icon = Icon::from_resource(32512, None).ok();
    let mut builder = WindowBuilder::new()
        .with_title(TITLE)
        .with_window_icon(icon.clone())
        .with_taskbar_icon(icon)
        .with_visible(false)
        // Tao 在这里初始化 OLE，否则 WebView2 子窗口无法注册文件投放。
        .with_drag_and_drop(true)
        .with_min_inner_size(LogicalSize::new(680, 450));
    if let Some(screen) = events.primary_monitor() {
        let scale = screen.scale_factor();
        let size = screen.size().to_logical::<f64>(scale);
        let width = (size.width - 48.0).clamp(680.0, 940.0);
        let height = (size.height - 104.0).clamp(450.0, 650.0);
        let origin = screen.position();
        builder = builder
            .with_inner_size(LogicalSize::new(width, height))
            .with_position(PhysicalPosition::new(
                origin.x + ((size.width - width) * scale / 2.0) as i32,
                origin.y + ((size.height - height - 72.0) * scale / 2.0).max(0.0) as i32,
            ));
    }
    builder.build(events)
}

/// 只加载内嵌页面。系统运行时的缓存放在用户数据目录，避免在桌面生成附属文件夹。
pub(super) fn build(
    events: &EventLoop<Message>,
    proxy: EventLoopProxy<Message>,
) -> Result<(Window, WebView), Box<dyn std::error::Error>> {
    let window = window(events)?;
    let cache = env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(env::temp_dir)
        .join("2RPM")
        .join("ConfigMigrator");
    let mut context = WebContext::new(Some(cache));
    let page = include_str!("index.html")
        .replace("/*STYLE*/", include_str!("app.css"))
        .replace("/*SCRIPT*/", include_str!("app.js"));
    let ipc = proxy.clone();
    // WebView2 将 NavigateToString 报作 data: 导航，只允许这次内嵌页面加载。
    let first = std::cell::Cell::new(true);
    let view = WebViewBuilder::new_with_web_context(&mut context)
        .with_incognito(true)
        .with_html(page)
        .with_devtools(false)
        .with_browser_accelerator_keys(false)
        .with_default_context_menus(false)
        .with_navigation_handler(move |url| {
            first.replace(false) && (url == "about:blank" || url.starts_with("data:text/html"))
        })
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_ipc_handler(move |request| {
            if let Ok(action) = serde_json::from_str::<Action>(request.body()) {
                let _ = ipc.send_event(Message::Request(action));
            }
        })
        .with_drag_drop_handler(move |event| {
            let active = matches!(event, DragDropEvent::Enter { .. });
            if !matches!(event, DragDropEvent::Over { .. }) {
                let _ = proxy.send_event(Message::Update(json!({"drag":active})));
            }
            if let DragDropEvent::Drop { paths, .. } = event {
                let _ = proxy.send_event(Message::Request(Action::Add(paths)));
            }
            true
        })
        .build(&window)?;
    Ok((window, view))
}
