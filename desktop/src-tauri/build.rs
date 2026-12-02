//! 除了常规的 tauri 构建，这里把壳自己的原生命令声明成「内联插件 desktop」。
//!
//! 为什么必须声明：Tauri 2 的 ACL 对非本地来源（我们的窗口加载的是
//! http://127.0.0.1:<port>，属于 remote 来源）会强制校验命令白名单，
//! 没在 capability 里登记的自定义命令一律拒绝。把命令做成插件后，
//! 就能用标准的 `desktop:default` 权限在 capabilities/*.json 里授权，
//! 与官方插件同一套写法。

fn main() {
    // 新增原生命令时这三处要一起改：本文件 commands、src/commands.rs 的
    // generate_handler、capabilities/*.json 的权限。
    tauri_build::try_build(
        tauri_build::Attributes::new().plugin(
            "desktop",
            tauri_build::InlinedPlugin::new()
                .commands(&[
                    "desktop_info",
                    "desktop_ping",
                    "desktop_window_size",
                    "reveal_path",
                    "pick_files",
                    "save_text_as",
                    "open_external",
                    "check_update",
                    "install_update",
                ])
                .default_permission(tauri_build::DefaultPermissionRule::AllowAllCommands),
        ),
    )
    .expect("tauri-build 失败");
}
