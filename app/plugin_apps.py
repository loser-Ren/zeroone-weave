# -*- coding: utf-8 -*-
"""插件拥有的 AI 应用：归属标记、上下架、契约挂载。

插件经 `apps.import` 把包内工作流封装成 `custom/plugin-<appid>-*` 应用。
插件被停用或移入回收站时，这些应用必须从 `/api/gen/models` 与 `/api/apps`
消失——画布就选不到这个执行端的模型，只能选别的；重新启用再回来。

只改 `enabled` 标记，不删工作流文件、不删目录条目（R2 用户数据只增不毁）；
写盘一律 `tmp + os.replace`。归属按 appid 严格校验，跨插件改写直接拒绝。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from . import config

OWNER = "owner_appid"
MAX_APPID = 64


class AppOwnerError(ValueError):
    """应用不归这个插件，或目录条目损坏。"""


def namespace(appid: str) -> str:
    text = re.sub(r"[^a-z0-9_-]+", "-", str(appid).lower()).strip("-")[:24].strip("-")
    return "plugin-" + (text or "app") + "-"


def _read() -> dict:
    path = Path(config.GEN_CATALOG_FILE)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {"models": []}
    if not isinstance(data, dict):
        return {"models": []}
    if not isinstance(data.get("models"), list):
        data["models"] = []
    return data


def _write(data: dict) -> None:
    path = Path(config.GEN_CATALOG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _rows(data: dict) -> list[dict]:
    return [row for row in data.get("models") or [] if isinstance(row, dict)]


def _owned_rows(rows: list[dict], appid: str) -> list[dict]:
    prefix = "custom/" + namespace(appid)
    return [row for row in rows if str(row.get("id") or "").startswith(prefix)
            or str(row.get(OWNER) or "") == appid]


def _check_owner(appid: str, model_id: str) -> None:
    if not str(model_id or "").startswith("custom/" + namespace(appid)):
        raise AppOwnerError("这个应用不属于该插件")


def list_apps(appid: str) -> dict:
    rows = _owned_rows(_rows(_read()), appid)
    return {"appid": appid, "apps": [
        {"model_id": row.get("id"), "label": row.get("label"),
         "enabled": row.get("enabled") is not False,
         "output_kind": (row.get("app") or {}).get("output_kind"),
         "workflow": row.get("workflow")} for row in rows],
        "total": len(rows)}


def attach(appid: str, model_id: str, app: dict | None = None) -> dict:
    """引入成功后给目录条目打归属 + 应用契约；只允许写本插件命名空间。"""
    _check_owner(appid, model_id)
    data = _read()
    hit = None
    for row in _rows(data):
        if str(row.get("id") or "") == model_id:
            hit = row
            break
    if hit is None:
        raise AppOwnerError("目录里找不到刚引入的应用")
    hit[OWNER] = appid
    hit["enabled"] = True
    if app:
        from .app_schema import catalog_patch
        patch = catalog_patch(app)
        hit["app"] = patch.get("app") or {}
        params = hit.get("params")
        if not isinstance(params, dict):
            params = {}
        hit["params"] = {**params, **patch.get("params", {})}
    _write(data)
    return {"ok": True, "appid": appid, "model_id": model_id,
            "app": bool(app), "params": sorted((hit.get("params") or {}).keys()),
            "param_schema": hit.get("params") or {}}


def set_enabled(appid: str, enabled: bool) -> dict:
    """插件生命周期联动：停用 / 卸载下架，重新启用恢复。幂等。"""
    if not appid or len(appid) > MAX_APPID:
        return {"ok": True, "changed": 0, "skipped": "无效 appid"}
    data = _read()
    changed = 0
    for row in _owned_rows(_rows(data), appid):
        # 老版本引入的条目没有归属标记：补上，否则目录过滤认不出它属于这个插件
        if not row.get(OWNER):
            row[OWNER] = appid
            changed += 1
        want = bool(enabled)
        if (row.get("enabled") is not False) != want:
            row["enabled"] = want
            changed += 1
    if changed:
        _write(data)
    return {"ok": True, "appid": appid, "enabled": bool(enabled),
            "changed": changed, "total": len(_owned_rows(_rows(data), appid))}


def revoke(appid: str, model_id: str) -> dict:
    _check_owner(appid, model_id)
    data = _read()
    for row in _rows(data):
        if str(row.get("id") or "") == model_id:
            if str(row.get(OWNER) or "") not in ("", appid):
                raise AppOwnerError("这个应用属于别的插件")
            row["enabled"] = False
            _write(data)
            return {"ok": True, "model_id": model_id, "enabled": False}
    raise AppOwnerError("目录里没有这个应用")


def resolve_appid(pid: str) -> str:
    """给路由用：从注册包的 manifest 取 appid，v1 包或坏包返回空串。"""
    try:
        from . import plugin_spec
        mf = plugin_spec.manifest_of(pid)
        if int(mf.get("version") or 0) < 2:
            return ""
        return str(mf.get("appid") or "")[:MAX_APPID]
    except Exception:  # noqa: BLE001 - 坏包不该挡住插件卸载
        return ""
