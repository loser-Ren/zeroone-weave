//! 壳的原生命令（内联插件 `desktop`，见 build.rs）。
//!
//! 准入判据只有一条：**浏览器里做不到，而且做完不需要知道业务**。据此只剩三类——
//! 系统文件对话框、资源管理器定位、用系统默认程序开链接。业务一律留在 FastAPI：
//! 这里不碰画布数据，也就不必跟着业务改。
//!
//! 命名约定：`desktop_` 前缀专给「壳自身状态」（版本 / 数据根 / 自检 ping），
//! 其余用动词短语（`reveal_path`、`pick_files`、`save_text_as`、`open_external`）。
//! 分成两套的理由很实用——读一行调用点就知道这次是在问壳的情况，还是在动用户的文件。
//!
//! 前端通过 `window.__TINGYIN_CANVAS_DESKTOP__`（bridge）调用；没有壳时 bridge 是
//! `null`，页面走原有分支——同一份代码两种运行环境。

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::Mutex;
use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::DialogExt;

use crate::path_policy::PathPolicy;
use crate::home;
use crate::window_size;

/// prepare() 成功后填充，命令据此告诉前端「数据在哪、后端在哪」。
pub struct Runtime {
    pub backend_url: String,
    pub home: PathBuf,
    pub home_source: String,
    pub policy: PathPolicy,
}

/// 用 Mutex<Option<..>> 而不是 OnceLock：命令可能早于后端就绪到达，不能 panic。
#[derive(Default)]
pub struct Shell(pub Mutex<Option<Runtime>>);

impl Shell {
    pub fn set(&self, runtime: Runtime) {
        *self.0.lock().unwrap() = Some(runtime);
    }

    pub(crate) fn snapshot(&self) -> Option<Runtime> {
        self.0.lock().unwrap().as_ref().map(|r| Runtime {
            backend_url: r.backend_url.clone(),
            home: r.home.clone(),
            home_source: r.home_source.clone(),
            policy: r.policy.clone(),
        })
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Info {
    is_desktop: bool,
    version: String,
    backend_url: String,
    data_root: String,
    data_root_source: String,
    /// 数据根指针文件；为空表示这一份是「默认位置」，用户还没指定过。
    data_root_pointer: String,
    platform: String,
}

#[tauri::command]
pub fn desktop_info(app: AppHandle) -> Info {
    let shell = app.state::<Shell>().snapshot();
    Info {
        is_desktop: true,
        version: app.package_info().version.to_string(),
        backend_url: shell
            .as_ref()
            .map(|r| r.backend_url.clone())
            .unwrap_or_default(),
        data_root: shell
            .as_ref()
            .map(|r| r.home.display().to_string())
            .unwrap_or_default(),
        data_root_source: shell.map(|r| r.home_source).unwrap_or_default(),
        data_root_pointer: home::read_pointer(&app)
            .map(|p| p.display().to_string())
            .unwrap_or_default(),
        platform: std::env::consts::OS.to_string(),
    }
}

/// 自检用：页面加载后 bridge 会主动打一次，壳日志里能看到就说明
/// 「远程源 → IPC → ACL」整条链路通了。
#[tauri::command]
pub fn desktop_ping(phase: String) -> String {
    eprintln!("[desktop] bridge 已连上（phase={phase}）");
    format!("pong:{phase}")
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct HomeChange {
    /// 下次启动会用的数据根（已规范化）。
    home: String,
    /// 改动之前的数据根，给页面写「原数据仍在 …」。
    previous: String,
    /// 指针文件路径，用户想手改可以直接找它。
    pointer: String,
}

/// 改数据根：只写指针，**不搬数据**。
///
/// 搬数据由后端 `/api/home/relocate` 做（它能在后端进程内用 SQLite 在线备份，
/// 拿到一致的 `library.db`）。分工的理由是错误处理：复制可能因为磁盘满、权限、
/// 中文路径在中途失败，这时指针必须保持原样，否则下次启动就是空目录；
/// 而写指针本身只有成功/失败两种结果，放在壳里最干净。
#[tauri::command]
pub fn desktop_set_home(app: AppHandle, path: String) -> Result<HomeChange, String> {
    let raw = path.trim().trim_matches('"').trim();
    if raw.is_empty() {
        return Err("数据目录为空".into());
    }
    let dst = PathBuf::from(raw);
    if !dst.is_absolute() {
        return Err(format!("需要绝对路径：{raw}"));
    }
    if dst.exists() && !dst.is_dir() {
        return Err(format!("{} 已存在且不是目录", dst.display()));
    }
    std::fs::create_dir_all(&dst)
        .map_err(|e| format!("创建目录失败（{}）：{e}", dst.display()))?;

    // 真写一个文件再删：只看权限位不够——OneDrive 占位目录、只读挂载点、
    // 被安全软件锁住的目录都会让权限看起来正常而实际写不进去。
    let probe = dst.join(".tingyin-write-test");
    std::fs::write(&probe, b"ok")
        .map_err(|e| format!("该目录不可写（{}）：{e}", dst.display()))?;
    let _ = std::fs::remove_file(&probe);

    let previous = app
        .state::<Shell>()
        .snapshot()
        .map(|r| r.home.display().to_string())
        .unwrap_or_default();
    let pointer = home::write_pointer(&app, &dst)?;
    eprintln!(
        "[desktop] 数据根改为 {}（原 {}），指针 {}",
        dst.display(),
        if previous.is_empty() { "未知" } else { &previous },
        pointer.display()
    );
    Ok(HomeChange {
        home: dst.display().to_string(),
        previous,
        pointer: pointer.display().to_string(),
    })
}

/// 重启应用。`SIMPLE_HOME` 是启动后端时注入的，不重启就换不了数据根。
///
/// 延迟 400ms 再退：命令要能先返回，页面才有机会显示「正在重启」而不是
/// 直接白屏。后端进程挂在壳的 Job Object 上，壳一退出它跟着结束，新壳起来
/// 会按新指针重新拉起——不需要单独杀后端。
#[tauri::command]
pub async fn desktop_restart(app: AppHandle) -> Result<(), String> {
    eprintln!("[desktop] 按页面请求重启");
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(400));
        app.restart();
    });
    Ok(())
}

/// 在资源管理器里定位文件 / 打开目录。只接受白名单内的路径。
#[tauri::command]
pub fn reveal_path(app: AppHandle, path: String) -> Result<String, String> {
    eprintln!("[desktop] 收到 reveal 请求: {path}");
    let policy = app
        .state::<Shell>()
        .snapshot()
        .map(|r| r.policy)
        .unwrap_or_default();
    let target = match policy.check(&path) {
        Ok(p) => p,
        Err(err) => {
            eprintln!("[desktop] reveal 被拒: {err}");
            return Err(err);
        }
    };

    let shown = crate::path_policy::plain(&target);
    let mut cmd = std::process::Command::new("explorer.exe");
    if target.is_file() {
        // /select 会打开父目录并选中该文件，比直接打开文件更符合「定位」语义。
        cmd.arg(format!("/select,{shown}"));
    } else {
        cmd.arg(&shown);
    }
    crate::backend::spawn_silent(&mut cmd)?;
    eprintln!("[desktop] 已在资源管理器打开: {shown}");
    Ok(shown)
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PickOptions {
    /// 筛选器显示名，例如「图片」。
    #[serde(default)]
    pub name: String,
    /// 扩展名，不带点，例如 ["png", "jpg"]；空数组表示不限。
    #[serde(default)]
    pub extensions: Vec<String>,
    #[serde(default)]
    pub multiple: bool,
    #[serde(default)]
    pub directory: bool,
}

#[tauri::command]
pub async fn pick_files(app: AppHandle, opts: PickOptions) -> Result<Vec<String>, String> {
    let (tx, rx) = std::sync::mpsc::channel();
    let mut dialog = app.dialog().file();
    if !opts.extensions.is_empty() {
        let name = if opts.name.trim().is_empty() {
            "支持的文件".to_string()
        } else {
            opts.name.clone()
        };
        let exts: Vec<&str> = opts.extensions.iter().map(|s| s.as_str()).collect();
        dialog = dialog.add_filter(name, &exts);
    }

    if opts.directory {
        dialog.pick_folder(move |picked| {
            let _ = tx.send(picked.map(|p| vec![p]));
        });
    } else if opts.multiple {
        dialog.pick_files(move |picked| {
            let _ = tx.send(picked);
        });
    } else {
        dialog.pick_file(move |picked| {
            let _ = tx.send(picked.map(|p| vec![p]));
        });
    }

    let picked = tauri::async_runtime::spawn_blocking(move || rx.recv())
        .await
        .map_err(|e| format!("对话框线程失败: {e}"))?
        .map_err(|_| "对话框没有返回结果".to_string())?;

    Ok(picked
        .unwrap_or_default()
        .into_iter()
        .map(|f| f.to_string())
        .collect())
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveOptions {
    pub default_name: String,
    pub content: String,
    /// 不带点，例如 "srt"；同时用作文件筛选器。
    #[serde(default)]
    pub extension: String,
    /// 默认 UTF-8 文本；"base64" 表示 content 是 base64，解码后按二进制写盘
    /// （图片/视频/zip 等产物走这条）。留空等价于文本，兼容旧调用。
    #[serde(default)]
    pub encoding: String,
}

/// 原生「另存为」：选路径由系统对话框完成，用户点了才写盘。
#[tauri::command]
pub async fn save_text_as(app: AppHandle, opts: SaveOptions) -> Result<Option<String>, String> {
    // 解码放在弹对话框之前：base64 写错时立刻报错，不打扰用户选路径。
    let bytes: Vec<u8> = if opts.encoding.eq_ignore_ascii_case("base64") {
        use base64::Engine;
        base64::engine::general_purpose::STANDARD
            .decode(opts.content.as_bytes())
            .map_err(|e| format!("文件内容不是合法的 base64：{e}"))?
    } else {
        opts.content.into_bytes()
    };
    let (tx, rx) = std::sync::mpsc::channel();
    let mut dialog = app.dialog().file().set_file_name(&opts.default_name);
    if !opts.extension.trim().is_empty() {
        let ext = opts.extension.trim().trim_start_matches('.');
        dialog = dialog.add_filter(ext.to_uppercase(), &[ext]);
    }
    dialog.save_file(move |picked| {
        let _ = tx.send(picked);
    });

    let picked = tauri::async_runtime::spawn_blocking(move || rx.recv())
        .await
        .map_err(|e| format!("对话框线程失败: {e}"))?
        .map_err(|_| "对话框没有返回结果".to_string())?;

    let Some(target) = picked else {
        return Ok(None); // 用户取消
    };
    let target = target
        .into_path()
        .map_err(|e| format!("对话框返回的路径不可用: {e}"))?;
    std::fs::write(&target, &bytes)
        .map_err(|e| format!("写入失败（{}）：{e}", target.display()))?;
    Ok(Some(target.display().to_string()))
}

/// 用系统默认浏览器打开链接：webview 里直接跳外链会把应用窗口顶掉。
#[tauri::command]
pub fn open_external(url: String) -> Result<(), String> {
    open_external_url(&url)
}

/// `open_external` 的实现本体。壳内部也要用（新窗拦截走同一条路，见 lib.rs
/// `route_new_window`），所以拆出来而不是让命令自己干活。
///
/// 走 `rundll32 url.dll,FileProtocolHandler` 而不是 `ShellExecuteW`：它转给系统的
/// URL 关联（默认浏览器），与用户在资源管理器里双击链接完全一致，且不需要额外依赖。
pub fn open_external_url(url: &str) -> Result<(), String> {
    let url = url.trim();
    let allowed = url.starts_with("https://") || url.starts_with("http://");
    if !allowed || url.contains(char::is_whitespace) || url.contains('"') {
        return Err(format!("只接受 http/https 链接：{url}"));
    }
    let mut cmd = std::process::Command::new("rundll32.exe");
    cmd.arg("url.dll,FileProtocolHandler").arg(url);
    crate::backend::spawn_silent(&mut cmd)?;
    Ok(())
}

// ---------------------------------------------------------------------------
// 应用窗口大小（设置 → 外观）
// ---------------------------------------------------------------------------
// 为什么要壳来管：浏览器里窗口尺寸由浏览器决定，页面改不了；而桌面板第一屏
// 开多大、下次还开多大，只有壳知道。所以「选哪一档」存在壳的配置目录，
// 由壳在开窗时应用，页面只负责把选中的档位报上来。
//
// 命名走 `desktop_` 前缀：这是壳自身状态，不是用户资产。

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct WindowSizeReq {
    /// 目标宽高（外框、逻辑像素）。两个都给才算「设置」，否则只读。
    #[serde(default)]
    pub width: Option<u32>,
    #[serde(default)]
    pub height: Option<u32>,
    /// "16:9" / "16:10" / "4:3"，只做回显。
    #[serde(default)]
    pub ratio: Option<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct WindowSizeInfo {
    /// 用户选的档位（下次启动按它开窗）；没选过时等于窗口当前尺寸。
    target_width: u32,
    target_height: u32,
    /// 此刻窗口的真实尺寸——可能被屏幕收敛过，所以和 target 不一定相等。
    width: u32,
    height: u32,
    ratio: String,
    has_prefs: bool,
}

/// 读 / 改窗口大小。`req` 为空只读。
///
/// **必须是 async**：命令在 IPC 线程执行，而 tao 的 `set_size` 在非主线程会同步等
/// 主线程处理消息；此时主线程正在 WebView2 的回调栈里（页面刚点完按钮），两边互等
/// → 界面冻结。0.2.31 现场实测：点 16:10 后 `Responding=False`，事件日志只有一条
/// `AppHangTransient`（不是崩溃退出）。所以窗口操作一律 `run_on_main_thread` 派发，
/// 结果用 channel 回传；async 只是为了让等待发生在 tokio 线程，不占主线程。
#[tauri::command]
pub async fn desktop_window_size(
    app: AppHandle,
    req: Option<WindowSizeReq>,
) -> Result<WindowSizeInfo, String> {
    let win = app
        .get_webview_window("main")
        .ok_or("主窗口还没建好，稍后再试")?;

    // 先应用再落盘：写文件失败时窗口已经变过，用户看到的至少是「改了」，
    // 只是下次打开不记得——比「提示成功但窗口没动」好解释。
    let mut applied: Option<(u32, u32)> = None;
    if let Some(r) = req.as_ref() {
        if let (Some(w), Some(h)) = (r.width, r.height) {
            if w < 640 || h < 480 {
                return Err(format!("窗口不能小于 640×480（收到 {w}×{h}）"));
            }
            let (aw, ah) = apply_on_main(&app, &win, w, h)?;
            applied = Some((aw, ah));
            let prefs = window_size::WindowPrefs {
                width: w,
                height: h,
                ratio: r.ratio.clone().unwrap_or_default(),
            };
            window_size::save(&app, &prefs)?;
            eprintln!(
                "[desktop] 窗口大小设为 {}×{}（实际 {}×{}，ratio={}）",
                w,
                h,
                aw,
                ah,
                if prefs.ratio.is_empty() { "—" } else { &prefs.ratio }
            );
        }
    }

    let prefs = window_size::load(&app);
    let has_prefs = prefs.is_some();
    let (cw, ch) = match applied {
        Some(pair) => pair,
        None => window_size::current(&win).unwrap_or((0, 0)),
    };
    Ok(WindowSizeInfo {
        target_width: prefs.as_ref().map(|p| p.width).unwrap_or(cw),
        target_height: prefs.as_ref().map(|p| p.height).unwrap_or(ch),
        width: cw,
        height: ch,
        ratio: prefs.map(|p| p.ratio).unwrap_or_default(),
        has_prefs,
    })
}

/// 把「改窗口」派发到主线程并等它做完（最多 3 秒）。
///
/// 为什么不能直接在当前线程调 `window_size::apply`：tao 在非主线程执行
/// `set_size` / `center` 时会 post 一条消息**并同步等待**主线程处理。命令线程不是
/// 主线程，而主线程此刻往往还在 WebView2 的点击回调里，于是谁都不往前走。
/// `run_on_main_thread` 只是把闭包排进主线程队列，不等待，所以不会自锁。
fn apply_on_main(
    app: &AppHandle,
    win: &tauri::WebviewWindow,
    width: u32,
    height: u32,
) -> Result<(u32, u32), String> {
    let (tx, rx) = std::sync::mpsc::channel();
    let target = win.clone();
    app.run_on_main_thread(move || {
        let _ = tx.send(window_size::apply(&target, width, height));
    })
    .map_err(|e| format!("改窗口失败（派发主线程）：{e}"))?;
    rx.recv_timeout(std::time::Duration::from_secs(3))
        .map_err(|_| "改窗口没有响应，请稍后重试".to_string())
}

// ---------------------------------------------------------------------------
// 自动更新
// ---------------------------------------------------------------------------
// 更新包是整包（NSIS），里面既有壳也有冻结后端 —— 业务代码、静态资源、内置模板
// 随它一起换。用户自己的画布/素材/导入的应用在数据根，不受影响（见 app/workflow_seed.py）。
//
// 只提供两条命令：查、装。页面不直接调 updater 的 JS API，理由和其余命令一样 ——
// 远程来源要额外授权，封装进内联插件后仍然只用 `desktop:default`。

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateCheck {
    /// 有没有比当前更新的版本；false 时其余字段仍给全，便于页面直接展示。
    available: bool,
    current: String,
    version: String,
    notes: String,
}

#[tauri::command]
pub async fn check_update(app: AppHandle) -> Result<UpdateCheck, String> {
    use tauri_plugin_updater::UpdaterExt;

    let current = app.package_info().version.to_string();
    let updater = app.updater().map_err(|e| format!("更新器不可用: {e}"))?;
    let found = updater.check().await.map_err(|e| format!("检查更新失败: {e}"))?;
    Ok(match found {
        Some(update) => UpdateCheck {
            available: true,
            current,
            version: update.version.clone(),
            notes: update.body.clone().unwrap_or_default(),
        },
        None => UpdateCheck {
            available: false,
            current: current.clone(),
            version: current,
            notes: String::new(),
        },
    })
}

/// 下载并安装，完成后由安装器重启应用。
///
/// 进度用事件回传而不是返回值：一次下载几十 MB，页面需要看到「在动」而不是转圈。
#[tauri::command]
pub async fn install_update(app: AppHandle) -> Result<(), String> {
    use tauri::Emitter;
    use tauri_plugin_updater::UpdaterExt;

    let updater = app.updater().map_err(|e| format!("更新器不可用: {e}"))?;
    let Some(update) = updater.check().await.map_err(|e| format!("检查更新失败: {e}"))? else {
        return Err("当前已是最新版本".into());
    };

    let handle = app.clone();
    let mut downloaded: u64 = 0;
    update
        .download_and_install(
            move |chunk, total| {
                downloaded += chunk as u64;
                let _ = handle.emit(
                    "desktop://update-progress",
                    serde_json::json!({ "downloaded": downloaded, "total": total }),
                );
            },
            || {},
        )
        .await
        .map_err(|e| format!("下载或安装失败: {e}"))?;

    // Windows 上安装器会自行结束旧进程；这行只在其它平台兜底。
    app.restart()
}
