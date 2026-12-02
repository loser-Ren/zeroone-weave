//! 窗口尺寸与位置记忆：下次启动还原成上次关窗时的样子。
//!
//! 只做三件事：读一次、写一次、把超出屏幕的坐标丢掉。
//! 坐标校验很重要——副屏拔掉后如果照搬旧坐标，窗口会出现在看不见的地方。

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use tauri::{AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewWindow};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct WindowState {
    pub width: u32,
    pub height: u32,
    pub x: i32,
    pub y: i32,
    pub maximized: bool,
}

fn store_path(app: &AppHandle) -> Option<PathBuf> {
    app.path()
        .app_config_dir()
        .ok()
        .map(|dir| dir.join("window-state.json"))
}

/// 还原成功返回 true，调用方据此决定要不要再跑默认的 `fit_to_monitor`。
pub fn restore(win: &WebviewWindow) -> bool {
    let Some(path) = store_path(win.app_handle()) else {
        return false;
    };
    let Ok(text) = std::fs::read_to_string(&path) else {
        return false;
    };
    let Ok(state) = serde_json::from_str::<WindowState>(&text) else {
        eprintln!("[desktop] window-state.json 解析失败，用默认尺寸");
        return false;
    };

    // 明显不合理的尺寸（被截断/手改成 0）直接忽略，避免窗口小到看不见。
    if state.width < 640 || state.height < 480 {
        return false;
    }

    let visible = is_on_some_monitor(win, &state);
    let _ = win.set_size(PhysicalSize::new(state.width, state.height));
    if visible {
        let _ = win.set_position(PhysicalPosition::new(state.x, state.y));
    } else {
        let _ = win.center();
    }
    if state.maximized {
        let _ = win.maximize();
    }
    eprintln!(
        "[desktop] 还原窗口 {}×{} @({},{}) maximized={} onScreen={visible}",
        state.width, state.height, state.x, state.y, state.maximized
    );
    true
}

pub fn save(win: &WebviewWindow) {
    let Some(path) = store_path(win.app_handle()) else {
        return;
    };
    let (Ok(size), Ok(pos)) = (win.outer_size(), win.outer_position()) else {
        return;
    };
    let state = WindowState {
        width: size.width,
        height: size.height,
        x: pos.x,
        y: pos.y,
        maximized: win.is_maximized().unwrap_or(false),
    };
    let Ok(json) = serde_json::to_string_pretty(&state) else {
        return;
    };
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Err(err) = std::fs::write(&path, json) {
        eprintln!("[desktop] 保存窗口状态失败: {err}");
    }
}

/// 窗口矩形与任一显示器至少重叠 120×120 才算可见，防止标题栏飘到屏幕外拖不回来。
fn is_on_some_monitor(win: &WebviewWindow, state: &WindowState) -> bool {
    let Ok(monitors) = win.available_monitors() else {
        return true;
    };
    const MIN_VISIBLE: i64 = 120;
    monitors.iter().any(|m| {
        let mp = m.position();
        let ms = m.size();
        let overlap_x = (state.x as i64 + state.width as i64).min(mp.x as i64 + ms.width as i64)
            - (state.x as i64).max(mp.x as i64);
        let overlap_y = (state.y as i64 + state.height as i64).min(mp.y as i64 + ms.height as i64)
            - (state.y as i64).max(mp.y as i64);
        overlap_x >= MIN_VISIBLE && overlap_y >= MIN_VISIBLE
    })
}
