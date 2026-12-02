# -*- coding: utf-8 -*-
"""远端 ComfyUI 节点的 Token 存储（AGENTS 13.3）。

云端镜像 / 反代后面的 ComfyUI 常常要一个访问口令。老口径只让用户填
``token_env``（环境变量名），对只想粘贴一个口令的人来说太重；这里补上
「直接填」这条主路径，落盘口径与外部 API 服务商的密钥完全一致：

  - 明文只写 ``<运行数据>/node_secrets/<pid>_<endpoint>.key``（0600）；
  - ``channel_execution/<pid>.json`` 里只留文件名引用（``token_file``）；
  - 任何接口都不回显明文，只回 ``has_token`` 这个布尔。

``token_env`` 仍然优先：老配置、以及把口令放在 .env 里的部署方式不受影响。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import config, diag

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}\.key$")
MAX_TOKEN = 4096


class SecretError(ValueError):
    """Token 写不进去：给能照着改的中文提示。"""


def dir_path() -> Path:
    return config.DATA_DIR / "node_secrets"


def _safe(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or ""))[:40] or "node"


def name_for(pid: str, endpoint_id: str) -> str:
    return f"{_safe(pid)}__{_safe(endpoint_id)}.key"


def save(pid: str, endpoint_id: str, token: str) -> str:
    """写入口令，返回文件名（写进端点的 token_file）。空口令等于清除。"""
    text = str(token or "").strip()
    if not text:
        return ""
    if len(text) > MAX_TOKEN:
        raise SecretError("Token 过长（最多 4096 字符）")
    if "\n" in text or "\r" in text:
        raise SecretError("Token 里不能有换行，检查是不是粘贴时带进来了")
    name = name_for(pid, endpoint_id)
    path = dir_path() / name
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        path.chmod(0o600)
    except OSError as exc:
        raise SecretError(f"Token 写入失败：{exc}") from exc
    return name


def read(name: str) -> str:
    """按文件名取回明文；文件不在（用户删了 data）就当没配。"""
    clean = str(name or "").strip()
    if not NAME_RE.fullmatch(clean):
        return ""
    try:
        return (dir_path() / clean).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        diag.note("node_secrets.read", exc)
        return ""


def remove(name: str) -> None:
    clean = str(name or "").strip()
    if not NAME_RE.fullmatch(clean):
        return
    try:
        os.unlink(dir_path() / clean)
    except OSError as exc:
        diag.note("node_secrets.remove", exc)


def exists(name: str) -> bool:
    clean = str(name or "").strip()
    return bool(NAME_RE.fullmatch(clean)) and (dir_path() / clean).is_file()


def resolve(endpoint: dict) -> str:
    """一个执行端当前生效的口令：token_env 优先，其次 token_file。"""
    env = str((endpoint or {}).get("token_env") or "").strip()
    if env:
        value = os.getenv(env) or ""
        if value.strip():
            return value.strip()
    return read(str((endpoint or {}).get("token_file") or ""))
