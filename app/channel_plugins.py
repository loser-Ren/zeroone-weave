# -*- coding: utf-8 -*-
"""渠道插件注册表与运行状态：插件级设置、查询、默认执行端解析。

分层：包规范与 zip 校验在 ``plugin_spec.py``，安装/启停等动作在
``routes_plugins.py``，REST 模型同步在 ``channel_protocols.py``。

约束：运行数据全落 ``<SIMPLE_HOME>/data``（R1），写盘 ``tmp + os.replace``（R2），
凭据只写环境变量名（R14），单进程 ``RLock``（AGENTS 6）。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from . import config, diag, plugin_spec
from .plugin_spec import PluginError  # noqa: F401 - 路由层统一从本模块取

LOCK = threading.RLock()
BUILTIN_IDS = plugin_spec.BUILTIN_IDS
FEATURE = plugin_spec.FEATURE
SETTINGS_FILE = plugin_spec.SETTINGS_FILE


def _file() -> Path:
    return config.PLUGIN_REGISTRY_FILE


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_registry() -> dict:
    try:
        raw = json.loads(_file().read_text(encoding="utf-8")) if _file().is_file() else {}
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        diag.note("channel_plugins.read", exc)
        raw = {}
    rows = raw.get("plugins") if isinstance(raw, dict) else None
    plugin_rows = [r for r in rows if isinstance(r, dict) and
                   plugin_spec.ID_RE.match(str(r.get("id") or ""))] if isinstance(rows, list) else []
    default_id = str(raw.get("default_id") or BUILTIN_IDS[0]) if isinstance(raw, dict) else BUILTIN_IDS[0]
    return {"version": plugin_spec.VERSION, "default_id": default_id, "plugins": plugin_rows}


def clear_comfy_cache() -> None:
    try:
        from . import comfy
        comfy.clear_info_cache()
    except Exception as exc:  # noqa: BLE001 - 清缓存失败不该让配置写入失败
        diag.note("channel_plugins.cache", exc)


def write_registry(raw: dict) -> None:
    _atomic_json(_file(), raw)
    clear_comfy_cache()


def sync_protocols() -> None:
    try:
        from . import channel_protocols
        channel_protocols.sync_rest_models()
    except Exception as exc:  # noqa: BLE001
        diag.note("channel_plugins.sync", exc)


def record(pid: str) -> Optional[dict]:
    return next((r for r in read_registry()["plugins"] if r.get("id") == pid), None)


def patch(pid: str, **fields: Any) -> None:
    """内置渠道的状态也写注册表；第一次改动时补一条记录，避免状态丢失。"""
    with LOCK:
        reg = read_registry()
        hit = next((r for r in reg["plugins"] if r.get("id") == pid), None)
        if hit is None and pid in BUILTIN_IDS:
            hit = {"id": pid, "name": plugin_spec.builtin_manifest(pid)["name"],
                   "enabled": True, "verified": True, "removed": False,
                   "sha256": "", "source": "builtin", "installed_at": 0, "updated_at": 0}
            reg["plugins"].append(hit)
        if hit is not None:
            hit.update(fields)
            hit["updated_at"] = time.time()
            write_registry(reg)
            if "enabled" in fields or "removed" in fields:
                _nodes_changed()


def _nodes_changed() -> None:
    """启停 / 卸载会改变插件声明的画布节点类型，清掉注册表缓存让它立刻生效。"""
    from . import node_spec

    node_spec.reset_cache()


# ---------------------------------------------------------------- 设置

def settings_of(pid: str, mf: Optional[dict] = None) -> dict:
    mf = mf or plugin_spec.manifest_of(pid)
    out = plugin_spec.default_settings(pid, mf)
    try:
        saved = json.loads(plugin_spec.settings_path(pid).read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            for row in mf.get("settings") or []:
                if row["key"] in saved:
                    out[row["key"]] = saved[row["key"]]
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return out


def public_settings(pid: str, mf: Optional[dict] = None) -> dict:
    """只回显声明过的键；值里不含密钥，token_env 只是变量名。"""
    mf = mf or plugin_spec.manifest_of(pid)
    values = settings_of(pid, mf)
    keys = {row["key"] for row in mf.get("settings") or []}
    return {k: v for k, v in values.items() if k in keys}


def configured(mf: dict, values: dict) -> bool:
    for row in mf.get("settings") or []:
        if row.get("required") and not str(values.get(row["key"]) or "").strip():
            return False
    env = str(values.get("token_env") or (mf.get("defaults") or {}).get("token_env") or "")
    return (not env) or bool(os.getenv(env))


def save_settings(pid: str, values: Any) -> dict:
    if pid not in BUILTIN_IDS and not record(pid):
        raise PluginError("插件不存在或已移除")
    if not isinstance(values, dict):
        raise PluginError("设置必须是对象")
    mf = plugin_spec.manifest_of(pid)
    allowed = {row["key"]: row for row in mf.get("settings") or []}
    clean: dict = {}
    for key, value in values.items():
        row = allowed.get(str(key))
        if not row:
            continue
        text = str(value if value is not None else "").strip()
        if row["type"] == "url" and text:
            text = plugin_spec.normalize_base(text)
        elif row["type"] == "number" and text:
            try:
                text = float(text)
            except ValueError as exc:
                raise PluginError(f"{row['label']} 必须是数字") from exc
        elif str(key) == "token_env" and text and not plugin_spec.ENV_RE.match(text):
            raise PluginError("Token 环境变量名只能是大写字母/数字/下划线")
        clean[str(key)] = text
    for row in mf.get("settings") or []:
        if row.get("required") and not str(clean.get(row["key"]) or "").strip():
            raise PluginError(f"必填项没填：{row['label']}")
    _atomic_json(plugin_spec.settings_path(pid), clean)
    patch(pid, verified=False)
    sync_protocols()
    return {"ok": True, "id": pid, "settings": public_settings(pid, mf),
            "configured": configured(mf, clean)}


# ---------------------------------------------------------------- 查询

def describe(pid: str, rec: dict, mf: dict, default_id: str) -> dict:
    values = settings_of(pid, mf)
    ready = configured(mf, values)
    enabled, verified = bool(rec.get("enabled")), bool(rec.get("verified"))
    if rec.get("removed"):
        state, label = "removed", "已移除"
    elif not enabled:
        state, label = "disabled", "待配置" if not ready else ("待验证" if not verified else "已停用")
    else:
        state, label = "enabled", "已启用"
    caps = mf.get("capabilities") or []
    return {"id": pid, "name": mf.get("name") or pid, "version": mf.get("version") or 1,
            "protocol": mf.get("protocol") or "comfyui", "capabilities": caps,
            "capability_label": "/".join(caps) or "未声明",
            "group": (mf.get("inject") or {}).get("group") or "未分类",
            "description": mf.get("description") or "", "vendor": mf.get("vendor") or "",
            "state": state, "label": label, "enabled": enabled, "configured": ready,
            "verified": verified, "builtin": pid in BUILTIN_IDS,
            "default": pid == default_id, "sha256": str(rec.get("sha256") or "")[:16],
            "installed_at": rec.get("installed_at") or 0,
            "inject": mf.get("inject") or {}, "models": len(mf.get("models") or []),
            "checks": mf.get("checks") or [], "settings_schema": mf.get("settings") or [],
            "driver": _driver_of(mf.get("protocol")),
            "appid": str(rec.get("appid") or mf.get("appid") or pid),
            "entry": mf.get("entry") or "", "permissions": mf.get("permissions") or [],
            "key_env": str(rec.get("key_env") or ""),
            "key_issued": bool(rec.get("key_hash")),
            "dirs": rec.get("dirs") or {}}


def _driver_of(protocol: Any) -> str:
    from . import channel_protocols
    return channel_protocols.driver_for(protocol)


def list_plugins() -> dict:
    with LOCK:
        reg = read_registry()
        by_id = {r["id"]: r for r in reg["plugins"]}
        rows = []
        for pid in BUILTIN_IDS:
            rec = by_id.get(pid) or {"id": pid, "enabled": True, "verified": True}
            rows.append(describe(pid, rec, plugin_spec.builtin_manifest(pid), reg["default_id"]))
        for rec in reg["plugins"]:
            if rec.get("removed") or rec.get("id") in BUILTIN_IDS:
                continue
            rows.append(describe(rec["id"], rec, plugin_spec.manifest_of(rec["id"]), reg["default_id"]))
        default_id = reg["default_id"]
        if not any(r["id"] == default_id and r["enabled"] and r["protocol"] == "comfyui" for r in rows):
            default_id = BUILTIN_IDS[0]
        for row in rows:
            row["default"] = row["id"] == default_id
        rows.sort(key=lambda r: (not r["default"], not r["builtin"], -float(r["installed_at"] or 0)))
        return {"plugins": rows, "default_id": default_id,
                "totals": {"plugins": len(rows),
                           "enabled": sum(1 for r in rows if r["enabled"]),
                           "models": sum(r["models"] for r in rows)},
                "features": [FEATURE]}


def channels() -> dict:
    data = list_plugins()
    return {"channels": [r for r in data["plugins"] if r["enabled"]],
            "default_id": data["default_id"], "totals": data["totals"]}


def resolve(channel_id: str = "") -> dict:
    """给 comfy._client() 用：默认渠道的地址、凭据头与超时。"""
    data = list_plugins()
    wanted = channel_id or data["default_id"]
    row = next((r for r in data["plugins"] if r["id"] == wanted and
                r["enabled"] and r["protocol"] == "comfyui"), None)
    if row is None:
        row = next((r for r in data["plugins"] if r["id"] == BUILTIN_IDS[0]), None)
    if row is None:
        return {"id": "", "name": "", "base": config.COMFY_URL, "headers": {},
                "timeout": float(config.COMFY_TIMEOUT), "configured": False}
    mf = plugin_spec.manifest_of(row["id"])
    values = settings_of(row["id"], mf)
    try:
        base = plugin_spec.normalize_base(values.get("base") or config.COMFY_URL)
    except PluginError:
        base = config.COMFY_URL
    env = str(values.get("token_env") or (mf.get("defaults") or {}).get("token_env") or "")
    key = os.getenv(env) if env else ""
    return {"id": row["id"], "name": row["name"], "base": base,
            "headers": {"Authorization": "Bearer " + key} if key else {},
            "timeout": float(values.get("timeout") or config.COMFY_TIMEOUT),
            "configured": row["configured"]}


# ---------------------------------------------------------------- 安装落盘

def _trash(pid: str) -> None:
    src = plugin_spec.dir_of(pid)
    if not src.is_dir() or src.is_symlink():
        return
    stamp = f"{pid}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    os.replace(src, config.PLUGIN_DIR / ".trash" / stamp)


def _prepare_dirs(dirs: dict) -> None:
    for value in dirs.values():
        try:
            Path(value).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PluginError(f"运行时目录建不出来：{value} · {exc}") from exc


def _key_fields(key: Optional[tuple]) -> dict:
    if not key:
        return {"key_env": "", "key_hash": "", "key_issued": False}
    from . import plugin_v2
    return plugin_v2.public_record(key[1], key[2])


def commit(mf: dict, incoming: Path, sha: str, options: Optional[dict] = None) -> dict:
    """原子换目录：旧版本进 .trash，设置保留；v2 另建运行时目录与注册密钥。"""
    from . import plugin_v2
    pid, opts = mf["id"], options or {}
    with LOCK:
        config.PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
        (config.PLUGIN_DIR / ".trash").mkdir(parents=True, exist_ok=True)
        reg = read_registry()
        conflicts = plugin_v2.ensure_appid_available(reg, mf, bool(opts.get("overwrite")))
        skip = tuple(str(r.get("id") or "") for r in conflicts)
        dirs = plugin_v2.normalize_dirs(mf, opts, reg, skip)
        key = plugin_v2.new_key(mf["appid"]) if mf.get("v2") else None
        for old in conflicts:
            old.update({"removed": True, "enabled": False, "removed_at": time.time()})
            _trash(str(old.get("id") or ""))
        _prepare_dirs(dirs)
        target = plugin_spec.dir_of(pid)
        saved = (target / SETTINGS_FILE).read_bytes() if (target / SETTINGS_FILE).is_file() else None
        if target.is_dir():
            _trash(pid)
        os.replace(incoming, target)
        if saved:
            (target / SETTINGS_FILE).write_bytes(saved)
        if key:
            plugin_v2.write_key_env(mf["appid"], key[1], key[0])
        rows = [r for r in reg["plugins"] if r.get("id") != pid]
        rows.append({"id": pid, "name": mf["name"], "version": mf["version"],
                     "protocol": mf["protocol"], "enabled": False, "verified": False,
                     "removed": False, "sha256": sha, "source": "zip",
                     "installed_at": time.time(), "updated_at": time.time(),
                     "appid": mf.get("appid") or pid, "entry": mf.get("entry") or "",
                     "permissions": mf.get("permissions") or [], "dirs": dirs,
                     **_key_fields(key)})
        reg["plugins"] = rows
        write_registry(reg)
        # 包内自带执行契约只作初值：用户后来改过就不再覆盖（升级包不丢配置）。
        # 注册表已落盘，exec_pool.save() 才能查到这条插件记录。
        if mf.get("execution"):
            try:
                from . import exec_pool
                if not exec_pool.path_of(pid).is_file():
                    exec_pool.save(pid, mf["execution"])
            except Exception as exc:  # noqa: BLE001 - 初值写坏不该让安装失败
                diag.note("channel_plugins.execution", exc)
        sync_protocols()
    _nodes_changed()
    return {"ok": True, "installed": True, "id": pid, "name": mf["name"],
            "appid": mf.get("appid") or pid,
            "note": "已安装（未启用）；请先打开插件设置，再做连接检查"}
