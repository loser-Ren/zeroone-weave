# -*- coding: utf-8 -*-
"""插件是根：AI 应用必须挂在一个已启用的根插件下，才允许创建与提交。

归属关系是：先有插件（执行端 + 工作流 + 参数契约），
再由插件派生应用；插件停用，它下面的应用一起下架，不可能出现「应用还在、
执行端没了」的孤儿。

与现有 ``plugin_apps`` 的分工：
  - ``owner_appid``：v2 插件经 ``apps.import`` 引入的应用，**归属**语义（跨插件改写拒绝）
  - ``root_plugin``：任何应用（含主程序导入 / 应用工厂发布 / 历史遗留）的**执行根**，
    决定任务打到哪个执行池。两者可以指向同一个插件。

老数据不销毁：``migrate()`` 把没有根的历史应用挂到内置 ``builtin.comfyui``，
只补一个字段，工作流文件与目录条目一个都不删（R2）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from . import (app_schema, channel_plugins, config, exec_pool, plugin_apps,
               plugin_spec, workflow_import)

DEFAULT_ROOT = "builtin.comfyui"
ROOT_FIELD = "root_plugin"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_APPS_PER_ROOT = 40
MAX_IMPORT_BYTES = 2 * 1024 * 1024


class RootError(ValueError):
    """根插件不合法，或应用不属于这个根。"""


def _rows() -> list[dict]:
    return channel_plugins.list_plugins()["plugins"]


def by_pid(pid: str) -> Optional[dict]:
    return next((r for r in _rows() if r.get("id") == pid), None)


def by_appid(appid: str) -> Optional[dict]:
    return next((r for r in _rows() if r.get("appid") == appid or r.get("id") == appid), None)


def is_root(row: Optional[dict]) -> bool:
    """只有本地 ComfyUI 协议的执行端能当根：REST / 云端走各自的 provider，没有池。"""
    return bool(row and row.get("enabled") and not row.get("removed")
                and row.get("protocol") == "comfyui")


def ensure_root(pid: str) -> dict:
    row = by_pid(str(pid or "").strip())
    if not row:
        raise RootError("找不到这个插件；请先安装并启用插件，再在它下面创建应用")
    if not is_root(row):
        raise RootError(f"插件「{row.get('name') or pid}」未启用或不是 ComfyUI 执行端，不能作为应用根")
    return row


def require_root(value: Any) -> str:
    """创建应用前的一道闸：没有可用插件就不许建应用。

    不传 root 时落到内置执行端——它本身也是一个插件，所以「先有插件再建应用」
    对主程序导入、应用工厂、插件引入三条入口都成立，同时不破坏老调用方。
    """
    pid = str(value or "").strip() or DEFAULT_ROOT
    ensure_root(pid)
    return pid


def appid_of(pid: str) -> str:
    """v2 包用 manifest.appid；v1 / 内置插件用 pid 自己当 appid。"""
    row = by_pid(pid)
    return str(plugin_apps.resolve_appid(pid)
               or (row or {}).get("appid") or pid)


def pid_for(model: dict) -> str:
    """给生成链路用：从应用记录反推执行根 pid。

    优先认插件归属（owner_appid），再认显式 root_plugin，最后回落到内置根——
    保证任何应用都有一个根，同时老应用的执行行为与改造前一致。
    """
    owner = str((model or {}).get("owner_appid") or "")
    if owner:
        row = by_appid(owner)
        if row and is_root(row):
            return str(row["id"])
    root = str((model or {}).get(ROOT_FIELD) or "")
    if root and is_root(by_pid(root)):
        return root
    return DEFAULT_ROOT


def roots() -> dict:
    """根插件总览：应用数、执行契约摘要、运行态负载。"""
    try:
        catalog = plugin_apps._read()
        entries = plugin_apps._rows(catalog)
    except Exception:  # noqa: BLE001 - 目录坏了不该让插件页 500
        entries = []
    out = []
    for row in _rows():
        if row.get("protocol") != "comfyui" or row.get("removed"):
            continue
        pid = str(row["id"])
        appid = str(row.get("appid") or pid)
        owned = [e for e in entries
                 if str(e.get("owner_appid") or "") == appid
                 or str(e.get(ROOT_FIELD) or "") == pid
                 or str(e.get("id") or "").startswith("custom/" + plugin_apps.namespace(appid))]
        cfg = exec_pool.load(pid)
        stats = None
        pool = exec_pool.pool_for(pid)
        if pool:
            stats = pool.stats()
        out.append({"id": pid, "name": row.get("name") or pid, "appid": appid,
                    "enabled": bool(row.get("enabled")), "usable": is_root(row),
                    "builtin": bool(row.get("builtin")), "default": bool(row.get("default")),
                    "version": row.get("version"), "protocol": row.get("protocol"),
                    "apps": len(owned), "apps_enabled": sum(
                        1 for e in owned if e.get("enabled") is not False),
                    "execution": {"enabled": cfg["enabled"], "mode": cfg["mode"],
                                  "load_policy": cfg["load_policy"],
                                  "concurrency": cfg["concurrency"],
                                  "max_workers": cfg["max_workers"],
                                  "endpoints": len([e for e in cfg["endpoints"] if e["enabled"]])},
                    "pool": stats})
    return {"roots": out, "default_root": DEFAULT_ROOT,
            "total": len(out), "ready": sum(1 for r in out if r["usable"])}


def apps_of(pid: str) -> dict:
    ensure_root(pid)
    appid = appid_of(pid)
    try:
        rows = plugin_apps._rows(plugin_apps._read())
    except Exception:  # noqa: BLE001
        rows = []
    prefix = "custom/" + plugin_apps.namespace(appid)
    owned = [r for r in rows
             if str(r.get("owner_appid") or "") == appid
             or str(r.get(ROOT_FIELD) or "") == pid
             or str(r.get("id") or "").startswith(prefix)]
    return {"pid": pid, "appid": appid, "apps": [
        {"model_id": r.get("id"), "label": r.get("label"),
         "enabled": r.get("enabled") is not False,
         "owner_appid": r.get("owner_appid") or "",
         ROOT_FIELD: r.get(ROOT_FIELD) or "",
         "workflow": r.get("workflow"),
         "output_kind": (r.get("app") or {}).get("output_kind") or ""}
        for r in owned], "total": len(owned)}


def attach_root(pid: str, model_id: str) -> dict:
    """给已存在的应用补执行根（主程序导入 / 应用工厂发布后调用）。"""
    ensure_root(pid)
    data = plugin_apps._read()
    hit = next((r for r in plugin_apps._rows(data)
                if str(r.get("id") or "") == model_id), None)
    if hit is None:
        raise RootError(f"目录里找不到应用：{model_id}")
    old = str(hit.get(ROOT_FIELD) or "")
    if old == pid:
        # 幂等：已经挂在这个根上就别再整体重写一次目录。
        # catalog 是「读整份→改→原子替换」，服务与测试进程可能同时在写，
        # 少一次无意义的全量写就少一次互相覆盖的窗口。
        return {"ok": True, "pid": pid, "model_id": model_id, "root": pid,
                "changed": False}
    if old and by_pid(old):
        # 已有别的根：不静默改归属，让调用方显式决定
        raise RootError(f"这个应用已挂在插件「{old}」下，不能悄悄改到「{pid}」")
    hit[ROOT_FIELD] = pid
    plugin_apps._write(data)
    return {"ok": True, "pid": pid, "model_id": model_id, "root": pid,
            "changed": True}


def migrate() -> dict:
    """一次性兼容：把没有根的历史应用挂到内置执行端。幂等，只补字段。"""
    data = plugin_apps._read()
    changed = 0
    for row in plugin_apps._rows(data):
        mid = str(row.get("id") or "")
        if not mid.startswith("custom/"):
            continue
        if row.get("owner_appid") or row.get(ROOT_FIELD):
            continue
        row[ROOT_FIELD] = DEFAULT_ROOT
        changed += 1
    if changed:
        plugin_apps._write(data)
    return {"ok": True, "changed": changed, "default_root": DEFAULT_ROOT}


# ---------------------------------------------------------------- 创建应用

def _document(pid: str, payload: dict) -> bytes:
    """四种来源：内联工作流 / 包内 config 文件 / 已导入应用的工作流 / JSON 字符串。"""
    raw = payload.get("workflow")
    if isinstance(raw, dict) and raw:
        return json.dumps(raw, ensure_ascii=False).encode("utf-8")
    if isinstance(raw, str) and raw.strip():
        return raw.encode("utf-8")
    rel = str(payload.get("rel") or "").strip()
    if rel:
        clean = rel.replace("\\", "/").lstrip("/")
        if not clean.startswith("config/") or ".." in Path(clean).parts \
                or not clean.lower().endswith(".json"):
            raise RootError("rel 只能指向包内 config/ 下的 .json 文件")
        root = plugin_spec.dir_of(pid).resolve()
        target = (root / clean).resolve()
        if root not in target.parents or not target.is_file():
            raise RootError("包内没有这份工作流：" + clean)
        if target.stat().st_size > MAX_IMPORT_BYTES:
            raise RootError("包内工作流超过 2 MB")
        return target.read_bytes()
    source = str(payload.get("source_model_id") or "").strip()
    if source:
        from . import gen_catalog
        model = gen_catalog.model(source)
        path = str((model or {}).get("workflow") or "")
        if not path:
            raise RootError(f"找不到源应用的工作流：{source}")
        target = Path(config.WORKFLOW_DIR) / str(path).lstrip("/")
        if ".." in str(path) or not target.is_file():
            raise RootError(f"源应用的工作流文件不存在：{path}")
        return target.read_bytes()
    raise RootError("需要 workflow（工作流 JSON）、rel（包内文件）或 source_model_id（复制已有应用）")


def create_app(pid: str, payload: Optional[dict] = None) -> dict:
    """「先选插件 → 再在它下面建应用」：唯一的主程序侧创建入口。

    model_id 与工作流文件名一律重写进该插件的命名空间，调用方传什么都不能越界；
    建完同时打上 owner_appid（归属）与 root_plugin（执行根）。
    """
    payload = payload or {}
    ensure_root(pid)
    document = _document(pid, payload)
    try:
        parsed = workflow_import.read_bytes(document)
    except workflow_import.ImportFailure as exc:
        raise RootError(str(exc)) from exc
    slug = str(payload.get("slug") or payload.get("model_id") or "").strip().split("/")[-1].lower()
    if not SLUG_RE.fullmatch(slug):
        raise RootError("slug 只能是 1–32 位小写字母 / 数字 / - _")
    try:
        app_decl = app_schema.normalize(payload.get("app"))
    except app_schema.SchemaError as exc:
        raise RootError("应用契约不合法：" + str(exc)) from exc
    appid = appid_of(pid)
    prefix = plugin_apps.namespace(appid)
    namespaced = prefix + slug
    model_id = "custom/" + namespaced
    owned = [str(r.get("id") or "") for r in workflow_import.imported_models()
             if str(r.get("id") or "").startswith("custom/" + prefix)]
    if len(owned) >= MAX_APPS_PER_ROOT and model_id not in owned:
        raise RootError(f"这个插件最多建 {MAX_APPS_PER_ROOT} 个应用，请先撤下不用的")
    try:
        out = workflow_import.import_workflow(
            parsed, model_id=model_id,
            title=str(payload.get("title") or payload.get("name") or slug).strip()[:60],
            name=namespaced, overwrite=bool(payload.get("overwrite")),
            auto_design=bool(payload.get("auto_design")))
    except workflow_import.ImportFailure as exc:
        raise RootError(str(exc)) from exc
    entry = out["model"]
    try:
        attached = plugin_apps.attach(appid, entry["id"], app_decl)
    except plugin_apps.AppOwnerError as exc:
        raise RootError(str(exc)) from exc
    attach_root(pid, entry["id"])
    schema = attached.get("param_schema") or entry.get("params") or {}
    return {"ok": True, "source": "plugin-root", "pid": pid, "appid": appid,
            ROOT_FIELD: pid, "owner_appid": appid,
            "model_id": entry["id"], "label": entry.get("label"),
            "params": sorted(schema.keys()), "param_schema": schema,
            "app": app_decl or {}, "workflow": out.get("workflow"),
            "contract": out.get("contract"), "notes": out.get("notes") or []}
