//! 路径白名单：页面传来的路径，只允许落在壳认可的几个根目录里。
//!
//! 页面是被壳加载的本机页面，但它同样可能被插件注入脚本影响，所以凡是
//! 「按路径操作文件/打开资源管理器」的命令都要先过这里，不做裸信任。
//! 对应规划 §5.2 里的 `path_policy`。

use std::path::{Path, PathBuf};

#[derive(Debug, Default, Clone)]
pub struct PathPolicy {
    roots: Vec<PathBuf>,
}

impl PathPolicy {
    pub fn new(roots: Vec<PathBuf>) -> Self {
        let roots = roots
            .into_iter()
            .filter_map(|r| std::fs::canonicalize(&r).ok())
            .collect();
        Self { roots }
    }

    /// 命中返回规范化后的路径，否则给出人能看懂的拒绝原因。
    pub fn check(&self, raw: &str) -> Result<PathBuf, String> {
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            return Err("路径为空".into());
        }
        let path = PathBuf::from(trimmed);
        if !path.is_absolute() {
            return Err(format!("只接受绝对路径：{trimmed}"));
        }
        let real = normalize(&path)?;
        if self.roots.iter().any(|root| within(&real, root)) {
            return Ok(real);
        }
        Err(format!(
            "路径不在允许范围内：{}\n允许的根：{}",
            real.display(),
            self.roots
                .iter()
                .map(|r| r.display().to_string())
                .collect::<Vec<_>>()
                .join(", ")
        ))
    }
}

/// 存在就 canonicalize；不存在（例如即将生成的文件）就规范化它的父目录再拼回文件名，
/// 这样 `..` 穿越也跑不掉。
fn normalize(path: &Path) -> Result<PathBuf, String> {
    if let Ok(real) = std::fs::canonicalize(path) {
        return Ok(real);
    }
    let parent = path.parent().ok_or_else(|| format!("路径缺少父目录：{}", path.display()))?;
    let name = path
        .file_name()
        .ok_or_else(|| format!("路径缺少文件名：{}", path.display()))?;
    let real_parent = std::fs::canonicalize(parent)
        .map_err(|e| format!("父目录不可访问（{}）：{e}", parent.display()))?;
    Ok(real_parent.join(name))
}

/// 给外部程序（资源管理器、日志、界面）用的可读路径。
///
/// `canonicalize` 在 Windows 上返回 `\\?\C:\...` 这种 verbatim 前缀，
/// 拿它做比较没问题，但显示给用户、交给 explorer 都可能踩坑，统一剥掉。
pub fn plain(path: &Path) -> String {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        return format!(r"\\{rest}");
    }
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        return rest.to_string();
    }
    text.into_owned()
}

/// Windows 路径大小写不敏感，逐段比较时统一转小写，避免 C:\Users 与 c:\users 被判不匹配。
fn within(path: &Path, root: &Path) -> bool {
    let p = path.to_string_lossy().to_lowercase();
    let r = root.to_string_lossy().to_lowercase();
    if p == r {
        return true;
    }
    let prefix = if r.ends_with('\\') || r.ends_with('/') {
        r
    } else {
        format!("{r}{}", std::path::MAIN_SEPARATOR)
    };
    p.starts_with(&prefix)
}
