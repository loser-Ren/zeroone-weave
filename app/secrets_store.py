# -*- coding: utf-8 -*-
"""统一密钥仓库：明文只落 `data/secrets/<ref>.key`，配置里只留引用。

为什么要单独一层
----------------
改造前，AI 助手的 Key 是**明文写在 `data/agents.json` 里**的（`_key` 字段），
外部 API 服务商则只认环境变量名。两套口径的直接后果是：只要有人把 `data/`
打包发出去排查问题，Key 就跟着走了；而且「换 Key」与「换模型」在同一份 json 里
互相牵连，改一个字段就得整份重写。

现在统一成一条口径，与 `node_secrets.py` 完全相同的心智：

  - 明文只写 `<运行数据>/secrets/<ref>.key`，写完 chmod 0600；
  - 主配置（agents.json / providers.json）只存 `key_ref` 与末四位提示；
  - 任何 HTTP 响应都不带明文，只回 `has_key` + `key_hint`；
  - 环境变量仍然优先（老配置、`.env` 部署方式完全不受影响）。

`ref` 是扁平名字（`agent_deepseek-29e089` / `prov_foo`），不接受路径分隔符，
避免把 ref 写成 `../../.env` 这种越界路径。
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from . import config, diag

# ref 只允许这些字符：字母数字加 _ . -，长度 1~96。
# 不允许 `/` 与 `..`，所以拼出来的路径永远在本目录内。
REF_RE = re.compile(r"^[A-Za-z0-9_.-]{1,96}$")
MAX_SECRET = 8192


class SecretError(ValueError):
    """密钥写不进去：给能照着改的中文提示。"""


def dir_path() -> Path:
    return config.DATA_DIR / "secrets"


def safe_ref(ref: str) -> str:
    """把任意名字收敛成合法 ref；收敛后仍可疑（含 `..`）就返回空串。

    只用于「由 id 自动派生 ref」的场景。用户手填的 ref 走 `save()` 的严格校验，
    不做静默改名——否则用户以为存的是 `a/b`，实际落在 `a_b`，排查时对不上。
    """
    text = str(ref or "").strip()
    if not text:
        return ""
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", text)[:96]
    if ".." in clean:
        return ""
    return clean if REF_RE.fullmatch(clean) else ""


def path_of(ref: str) -> Path | None:
    clean = safe_ref(ref)
    if not clean or clean in (".", ".."):
        return None
    return dir_path() / (clean + ".key")


def save(ref: str, value: str) -> str:
    """写入明文，返回实际使用的 ref。空值等于清除（与 `__clear__` 哨兵语义一致）。"""
    text = str(value or "").strip()
    raw = str(ref or "").strip()
    if not raw or not REF_RE.fullmatch(raw) or ".." in raw:
        # 不做「静默改名」：ref 会被拼成文件名，含路径分隔符的一律拒绝，
        # 免得用户以为存进了 a/b、实际落在 a_b，出问题时对不上号。
        raise SecretError("凭据引用名不合法（只能用字母、数字、下划线、点与连字符，且不含 ..）")
    clean = raw
    if not text:
        remove(clean)
        return ""
    if len(text) > MAX_SECRET:
        raise SecretError(f"凭据过长（最多 {MAX_SECRET} 字符）")
    if "\n" in text or "\r" in text:
        raise SecretError("凭据里不能有换行，检查是不是粘贴时带进来了")
    path = path_of(clean)
    if path is None:
        raise SecretError("凭据引用名不合法")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再 os.replace：中途失败不会留下半截 Key（R2 同一口径）
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".sec-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        path.chmod(0o600)
    except OSError as exc:
        raise SecretError(f"凭据写入失败：{exc}") from exc
    return clean


def read(ref: str) -> str:
    """取回明文；文件不在就当没配（用户删过 data 目录是常见情形）。"""
    path = path_of(ref)
    if path is None or not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        diag.note("secrets_store.read", exc, ref)
        return ""


def remove(ref: str) -> None:
    path = path_of(ref)
    if path is None:
        return
    try:
        os.unlink(path)
    except OSError as exc:
        diag.note("secrets_store.remove", exc, ref)


def exists(ref: str) -> bool:
    path = path_of(ref)
    return bool(path) and path.is_file()


def hint_of(value: str) -> str:
    """可见部分只留末四位。与 `agent_store.hint_of` 同一形状，前端不用改。

    太短的凭据**一位都不显示**：`ab` 回显成 `ab` 等于把 Key 完整送出去，
    而短 Key 恰恰更容易被忽略（以为是测试值）。
    """
    text = str(value or "")
    if not text:
        return ""
    if len(text) < 8:
        return "••••"
    return "••••" + text[-4:]


def hint(ref: str) -> str:
    return hint_of(read(ref))


def resolve(env_name: str = "", ref: str = "") -> str:
    """一条凭据当前生效的明文：环境变量优先，其次密钥文件。

    环境变量优先是刻意的——把 Key 放在 `.env` 里的部署方式（以及 CI）不该因为
    这次改造而失效；界面上「填了 Key」只是给单机自用的人少一步。
    """
    name = str(env_name or "").strip()
    if name:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return read(ref)
