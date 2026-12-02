# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 协议/分类/变量表本身是数据，审计跳过
"""渠道插件 → 协议驱动的桥接：把已启用的 REST 插件模型同步进通用适配器。

为什么不写新执行器：``external_api.py`` 已经把「请求怎么拼、任务号在哪、
产物 URL 怎么取」做成了声明式配置，``tasks_external.py`` 复用同一张任务表。
插件只要按它的契约登记 provider + models，就能被 ``/api/gen/models`` 看到、
被画布选中并真正跑通，``gen_catalog.py`` 一行都不用改。

ComfyUI 协议插件不走这里：它由 ``channel_plugins.resolve()`` 直接给
``comfy._client()`` 提供地址与凭据头。
"""
from __future__ import annotations

from . import channel_plugins, diag, plugin_spec

DRIVERS = {
    "comfyui": "comfy.py",
    "rest": "external_api.py",
}


def driver_for(protocol: str) -> str:
    """给详情面板展示「这个插件由哪个适配器执行」。"""
    return DRIVERS.get(str(protocol or ""), "")


def _clear_plugin_rows() -> None:
    from . import external_api
    summary = external_api.config_summary()
    for kind, key in (("model", "models"), ("provider", "providers")):
        for row in summary.get(key) or []:
            rid = str(row.get("id") or "")
            if not rid.startswith("plugin/"):
                continue
            try:
                external_api.remove(kind, rid)
            except Exception as exc:  # noqa: BLE001 - 单个残留不该中断同步
                diag.note("channel_protocols.clear", exc, rid)


def _register(plugin: dict) -> None:
    from . import external_api
    mf = plugin_spec.manifest_of(plugin["id"])
    models = mf.get("models") or []
    if not models or not (mf.get("inject") or {}).get("models"):
        return
    values = channel_plugins.settings_of(plugin["id"], mf)
    pid = "plugin/" + plugin["id"]
    base = str(values.get("base") or (mf.get("defaults") or {}).get("base") or "")
    if not base:
        return
    try:
        external_api.register("provider", {
            "id": pid, "label": plugin["name"], "base": base,
            "auth_env": str(values.get("token_env") or ""),
            "auth_header": "Authorization", "auth_prefix": "Bearer ",
        }, overwrite=True)
        for item in models:
            row = dict(item)
            row["id"] = pid + "/" + str(item.get("id") or "")
            row["provider"] = pid
            external_api.register("model", row, overwrite=True)
    except Exception as exc:  # noqa: BLE001
        diag.note("channel_protocols.register", exc, pid)


def sync_rest_models() -> dict:
    """按当前启用状态重建插件模型；只增删 ``plugin/`` 前缀，不碰用户自己的登记。"""
    _clear_plugin_rows()
    count = 0
    for row in channel_plugins.list_plugins()["plugins"]:
        if row["state"] != "enabled" or row["protocol"] != "rest" or row["builtin"]:
            continue
        _register(row)
        count += 1
    return {"ok": True, "plugins": count}
