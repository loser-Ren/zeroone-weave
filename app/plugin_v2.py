# -*- coding: utf-8 -*-
"""插件 v2 的纯逻辑层：manifest 校验、导入路径选项、appid 与注册密钥。

分工：`plugin_spec.py` 管 zip 与 manifest 的通用校验，本模块只管 v2 独有的
字段与规则；注册表落盘在 `channel_plugins.commit()`，HTTP 参数在
`routes_plugins.py`。这里不碰 HTTP、不碰注册表写锁。

P0 只做「导入 → 注册」这一段：sandbox 宿主页、postMessage 桥与权限代理是 P1。
见 AGENTS 11.1。注册密钥明文只写运行目录下的 `plugin.env`（不入库、不回显），
注册表里只有环境变量名与 SHA-256。
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import uuid
from pathlib import Path
from typing import Any

from . import config, plugin_spec, sysenv
from .plugin_spec import PluginError

MANIFEST_VERSIONS = (1, 2)
PERMISSIONS = frozenset({
    "data.read", "data.write", "config.read", "config.write",
    "gen.models.read", "gen.tasks.submit", "gen.tasks.read", "apps.import",
    "apps.list", "apps.revoke",
})
ENTRY_RE = re.compile(r"^ui/[a-z0-9][a-z0-9._-]{0,63}\.html$")
LAYOUT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
BACKEND_KEYS = ("script", "python", "backend", "entrypoint")
REPO = Path(__file__).resolve().parent.parent
DEFAULT_LAYOUT = {"data": "data", "config": "user-config"}


# ---------------------------------------------------------------- manifest

def _permissions(rows: Any) -> list[str]:
    if not isinstance(rows, list) or len(rows) > 16:
        raise PluginError("permissions 必须是数组，且不超过 16 项")
    out: list[str] = []
    for row in rows:
        key = str(row or "").strip()
        if key not in PERMISSIONS:
            raise PluginError(f"permissions 不认识：{key[:40]}")
        if key not in out:
            out.append(key)
    return out


def _layout(raw: Any) -> dict:
    out = dict(DEFAULT_LAYOUT)
    if raw is None:
        return out
    if not isinstance(raw, dict):
        raise PluginError("paths 必须是对象")
    for key in ("data", "config"):
        if key not in raw:
            continue
        value = str(raw[key] or "").strip()
        if not LAYOUT_RE.match(value):
            raise PluginError("paths 只能写单层相对目录名（如 data / user-config），不能写绝对路径")
        out[key] = value
    return out


def validate(mf: dict, raw: dict) -> dict:
    """v1 补齐默认值；v2 Fail-loud 校验 appid / entry / permissions / registration。"""
    if mf["version"] != 2:
        mf.update({"appid": mf["id"], "entry": "", "permissions": [],
                   "registration": {}, "layout": dict(DEFAULT_LAYOUT), "v2": False})
        return mf
    appid = str(raw.get("appid") or "").strip()
    if not plugin_spec.ID_RE.match(appid) or appid.startswith("builtin."):
        raise PluginError("v2 包的 appid 只能用小写字母/数字/._-，且 builtin.* 是保留前缀")
    ui = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    entry = str(raw.get("entry") or ui.get("entry") or "").strip()
    if not ENTRY_RE.match(entry):
        raise PluginError("v2 包的 entry 必须是 ui/<名字>.html")
    reg = raw.get("registration") if isinstance(raw.get("registration"), dict) else {}
    for key in ("key", "secret", "token", "value"):
        if key in reg:
            raise PluginError("registration 里不许写密钥值，密钥由主程序生成")
    key_env = str(reg.get("key_env") or "")
    if key_env and not plugin_spec.ENV_RE.match(key_env):
        raise PluginError("registration.key_env 只能是大写环境变量名")
    mf.update({"appid": appid, "entry": entry,
               "permissions": _permissions(raw.get("permissions") or []),
               "registration": {"key_env": key_env},
               "layout": _layout(raw.get("paths")), "v2": True})
    return mf


def check_entries(names: list[str], mf: dict) -> None:
    """v1 不许带前端文件；v2 的前端文件只能在 ui/ 下，入口页与默认配置必须存在。"""
    front = [n for n in names if n.lower().endswith((".html", ".js"))]
    if mf["version"] != 2:
        if front:
            raise PluginError("v1 插件包不允许前端脚本；请把 version 升到 2 并声明 entry")
        return
    for name in front:
        if not name.startswith("ui/"):
            raise PluginError(f"v2 包的前端文件只能放在 ui/ 下：{name[:60]}")
    if mf["entry"] not in names:
        raise PluginError(f"v2 包缺入口页 {mf['entry']}")
    if not any(n.startswith("config/") and n.endswith(".json") for n in names):
        raise PluginError("v2 包应在 config/ 下带至少一份默认配置 JSON")


def runtime_dir(appid: str) -> Path:
    """运行时数据放 DATA_DIR/plugin-data，与包目录分开：升级时换包不带走数据。"""
    return config.DATA_DIR / "plugin-data" / appid


def key_path(appid: str) -> Path:
    return runtime_dir(appid) / "plugin.env"


def default_dirs(mf: dict) -> dict:
    if not mf.get("v2"):
        return {}
    base = runtime_dir(mf["appid"])
    layout = mf.get("layout") or DEFAULT_LAYOUT
    return {"data_dir": str(base / layout["data"]),
            "config_dir": str(base / layout["config"])}


def brief(mf: dict) -> dict:
    """预览摘要里的 v2 字段；不含任何密钥或用户填过的路径。"""
    return {"version": mf["version"], "appid": mf["appid"],
            "entry": mf.get("entry") or "", "permissions": mf.get("permissions") or [],
            "default_dirs": default_dirs(mf)}


# ---------------------------------------------------------------- 导入选项

def _inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _taken(reg: dict, pid: str, skip_ids: tuple = ()) -> list[Path]:
    out: list[Path] = []
    for row in reg.get("plugins") or []:
        rid = str(row.get("id") or "")
        if row.get("removed") or rid == pid or rid in skip_ids:
            continue
        for key in ("data_dir", "config_dir"):
            value = (row.get("dirs") or {}).get(key)
            if value:
                out.append(Path(str(value)).resolve())
        out.append(plugin_spec.dir_of(str(row.get("id") or "")).resolve())
        appid = str(row.get("appid") or "")
        if appid:
            out.append((config.PLUGIN_DIR / appid).resolve())
            out.append(runtime_dir(appid).resolve())
    return out


def _one_path(raw: str, key: str, taken: list[Path]) -> str:
    rows = sysenv.split_paths(raw)
    if len(rows) > 1:
        raise PluginError(f"{key} 只能填一个目录")
    if ".." in Path(raw).parts:
        raise PluginError(f"{key} 不许用 .. 越级")
    path = (rows[0] if rows else Path(raw)).expanduser().resolve()
    if path.is_file():
        raise PluginError(f"{key} 指向的是文件，不是目录")
    repo, data_root = REPO.resolve(), config.DATA_DIR.resolve()
    if _inside(path, repo) and not _inside(path, data_root):
        raise PluginError(f"{key} 不能落在仓库源码目录里；请放到数据目录或仓库外")
    if path in (repo, config.PLUGIN_DIR.resolve()):
        raise PluginError(f"{key} 不能是仓库根目录或插件根目录")
    for other in taken:
        if _inside(path, other) or _inside(other, path):
            raise PluginError(f"{key} 与另一个插件的目录重叠：{str(other)[:60]}")
    return str(path)


def normalize_dirs(mf: dict, options: dict, reg: dict,
                   skip_ids: tuple = ()) -> dict:
    """导入时用户填的两个目录：默认落在 PLUGIN_DIR/appid 下，允许改到仓库外。"""
    if not mf.get("v2"):
        return {}
    defaults = default_dirs(mf)
    taken = _taken(reg, mf["id"], skip_ids)
    out: dict = {}
    for key in ("data_dir", "config_dir"):
        raw = str((options or {}).get(key) or "").strip()
        out[key] = _one_path(raw, key, taken) if raw else str(
            Path(defaults[key]).resolve())
    if out["data_dir"] == out["config_dir"]:
        raise PluginError("数据目录与配置目录不能是同一个")
    return out


def ensure_appid_available(reg: dict, mf: dict, overwrite: bool) -> list[dict]:
    """v2 的 appid 全局唯一；冲突要显式覆盖，返回将被软删的旧记录。"""
    if not mf.get("v2"):
        return []
    hits = [row for row in reg.get("plugins") or []
            if not row.get("removed") and row.get("id") != mf["id"]
            and str(row.get("appid") or row.get("id") or "") == mf["appid"]]
    if hits and not overwrite:
        raise PluginError(f"appid {mf['appid']} 已被插件 {hits[0].get('id')} 占用；"
                          "确认要替换请勾「覆盖同名 appid」")
    return hits


# ---------------------------------------------------------------- 注册密钥

def new_key(appid: str) -> tuple[str, str, str]:
    """返回 (明文, 环境变量名, 哈希)。明文只写运行目录，不回显、不入库。"""
    key = secrets.token_urlsafe(32)
    suffix = re.sub(r"[^A-Z0-9]", "_", appid.upper())[:40]
    key_env = "SIMPLE_PLUGIN_KEY_" + suffix
    return key, key_env, hashlib.sha256(key.encode("utf-8")).hexdigest()


def write_key_env(appid: str, key_env: str, key: str) -> None:
    path = key_path(appid)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("plugin.env." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write("# 插件注册密钥由主程序生成；运行数据，不入库、不回显\n")
            handle.write(f"{key_env}={key}\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def public_record(key_env: str, key_hash: str) -> dict:
    """注册表里关于密钥的三项：绝不含明文。"""
    return {"key_env": key_env, "key_hash": key_hash, "key_issued": True}
