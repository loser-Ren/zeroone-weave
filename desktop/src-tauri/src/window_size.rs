//! 「应用窗口大小」偏好：设置 → 外观里选的那一档尺寸。
//!
//! 与 `window_state.rs` 的分工先说清，两个文件都写 `window-*.json`，容易混：
//!   - `window_state.rs` 记的是「上次关窗时窗口在哪、多大」，每次拖拽都会变；
//!   - 本模块记的是「用户显式选过的初窗尺寸」，只有点设置才会写。
//!
//! 优先级也据此定：**有 prefs 就按 prefs 开窗**，没有才回落到上次关窗的样子。
//! 反过来（让上次拖拽覆盖用户选的档位）用户会以为设置没保存——他明明选了紧凑，
//! 下次打开还是上次拖大的尺寸。
//!
//! 尺寸口径统一按**外框**（`set_size` / `outer_size`）：设置里写 1280×720，
//! 用户眼睛量到的窗口边缘就是 1280×720，不差一个标题栏。

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use tauri::{AppHandle, LogicalSize, Manager, WebviewWindow};

/// 与 `WebviewWindowBuilder::min_inner_size` 对齐：再小界面三栏会挤成一团。
const MIN_W: f64 = 1024.0;
const MIN_H: f64 = 700.0;
/// 上限只用来挡住手改坏的 JSON（比如 99999），不是产品约束。
const MAX_W: u32 = 5120;
const MAX_H: u32 = 3200;

/// 没选过偏好的默认档。必须与 `lib.rs` 的 `.inner_size(...)` 同值
/// （`tests/test_core.py::DesktopWindowSizeTests` 校两处）。
pub const DEFAULT_W: u32 = 1280;
pub const DEFAULT_H: u32 = 800;

/// 「默认档已经生效过」的标记文件名。
///
/// 为什么需要它：0.2.30 之前没有这个设置，老用户机器上的 `window-state.json`
/// 记着当时拖出来的大小（现场 2022×1319）。只把 `.inner_size` 改小没有用 ——
/// 开窗先 `window_state::restore()`，旧尺寸原样还原，用户看到的还是「太大」。
/// 所以第一次跑到带本标记的版本时按默认档开一次并写下标记；之后用户拖多大就
/// 记多大（`window-state` 正常接管），或者在设置里选档（prefs 更优先）。
///
/// 标记内容写版本号，出问题能看出来是哪一版打的。
const STAMP_FILE: &str = "window-default.stamp";
const STAMP_BODY: &str = "v1";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct WindowPrefs {
    pub width: u32,
    pub height: u32,
    /// 选的是哪个宽高比（"16:9" / "16:10" / "4:3"）。只用于设置页回显选中态，
    /// 不参与开窗计算——真正生效的永远是 width × height 这两个数。
    #[serde(default)]
    pub ratio: String,
}

impl WindowPrefs {
    fn sane(&self) -> bool {
        self.width >= MIN_W as u32
            && self.height >= MIN_H as u32
            && self.width <= MAX_W
            && self.height <= MAX_H
    }
}

fn store_path(app: &AppHandle) -> Option<PathBuf> {
    app.path()
        .app_config_dir()
        .ok()
        .map(|dir| dir.join("window-prefs.json"))
}

/// 标记文件与 `window-prefs.json` 同目录（`%APPDATA%\<identifier>\`），
/// 不新开配置路径 —— 卸载器与新版本都按同一个目录认。
fn stamp_path(app: &AppHandle) -> Option<PathBuf> {
    app.path()
        .app_config_dir()
        .ok()
        .map(|dir| dir.join(STAMP_FILE))
}

/// 默认档是否已经生效过。读不到目录时当作「没有」，宁可多按一次默认档，
/// 也不能让老尺寸永远盖着新默认。
pub fn default_applied(app: &AppHandle) -> bool {
    stamp_path(app).map(|path| path.is_file()).unwrap_or(false)
}

/// 写下标记。写失败只记日志：最坏结果是下次启动再按默认档开一次，
/// 比因为一个标记文件起不来窗口轻得多。
pub fn mark_default_applied(app: &AppHandle) {
    let Some(path) = stamp_path(app) else {
        return;
    };
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Err(err) = std::fs::write(&path, STAMP_BODY) {
        eprintln!("[desktop] 写窗口默认档标记失败（{err}），下次启动会再按默认档开一次");
    }
}

/// 读偏好。文件不在 / 解析失败 / 数值离谱一律当「没选过」，让老逻辑接管，
/// 不让一个坏文件把应用卡在开不了窗的状态。
pub fn load(app: &AppHandle) -> Option<WindowPrefs> {
    let path = store_path(app)?;
    let text = std::fs::read_to_string(path).ok()?;
    match serde_json::from_str::<WindowPrefs>(&text) {
        Ok(prefs) if prefs.sane() => Some(prefs),
        Ok(_) => {
            eprintln!("[desktop] window-prefs.json 尺寸不合理，忽略");
            None
        }
        Err(err) => {
            eprintln!("[desktop] window-prefs.json 解析失败（{err}），忽略");
            None
        }
    }
}

/// 先写临时文件再 `rename`：写到一半断电不会留下半截 JSON 让下次启动读空。
///
/// 顺手打默认档标记：用户既然在设置里选过，就说明旧 `window-state.json`
/// 里那套尺寸不再代表他想要的开窗大小，不必再按默认档覆盖一次。
pub fn save(app: &AppHandle, prefs: &WindowPrefs) -> Result<(), String> {
    let path = store_path(app).ok_or("找不到应用配置目录")?;
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("创建配置目录失败：{e}"))?;
    }
    let json = serde_json::to_string_pretty(prefs).map_err(|e| format!("序列化失败：{e}"))?;
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, json).map_err(|e| format!("写入失败：{e}"))?;
    std::fs::rename(&tmp, &path).map_err(|e| format!("替换失败：{e}"))?;
    mark_default_applied(app);
    Ok(())
}

/// 把窗口调成 `width × height`（外框、逻辑像素），超出屏幕时收缩并居中。
/// 返回实际生效的尺寸，页面直接拿它回显，不用再问一次窗口要。
pub fn apply(win: &WebviewWindow, width: u32, height: u32) -> (u32, u32) {
    let (w, h) = clamp(win, width as f64, height as f64);
    if let Err(err) = win.set_size(LogicalSize::new(w, h)) {
        eprintln!("[desktop] 设置窗口尺寸失败: {err}");
        return current(win).unwrap_or((width, height));
    }
    let _ = win.center();
    (w.round() as u32, h.round() as u32)
}

/// 屏幕收敛：留 6% 宽、10% 高给任务栏与窗口边框。
///
/// 下限也要夹：小屏（1280×800、缩放 150%）上 `max` 可能比 `MIN_W` 还小，
/// 直接 `min(max).max(MIN)` 会反过来把窗口撑出屏幕。
pub fn clamp(win: &WebviewWindow, w: f64, h: f64) -> (f64, f64) {
    let Ok(Some(monitor)) = win.current_monitor() else {
        return (w, h);
    };
    let screen = monitor.size().to_logical::<f64>(monitor.scale_factor());
    let max_w = (screen.width * 0.94).max(MIN_W);
    let max_h = (screen.height * 0.90).max(MIN_H);
    (w.min(max_w).max(MIN_W), h.min(max_h).max(MIN_H))
}

/// 当前窗口外框尺寸（逻辑像素）。取不到返回 None，调用方自己退。
pub fn current(win: &WebviewWindow) -> Option<(u32, u32)> {
    let size = win.outer_size().ok()?;
    let scale = win.scale_factor().ok()?;
    let logical = size.to_logical::<f64>(scale);
    Some((logical.width.round() as u32, logical.height.round() as u32))
}
