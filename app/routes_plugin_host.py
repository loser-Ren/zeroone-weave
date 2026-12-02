# -*- coding: utf-8 -*-
"""插件 v2 宿主页 / 包内资源 / 桥接接口路由。

全部普通 ``def``：路由里有文件读写与同步校验（AGENTS R7）。
资源走 ``FileResponse`` 流式回传（R8），并给入口页加 CSP 禁掉外联与 fetch，
让插件只能经宿主页的 postMessage 桥访问项目数据。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from . import asset_version, config, plugin_bridge, plugin_spec, transfer

router = APIRouter()


def _html(name: str) -> HTMLResponse:
    """宿主页也走统一版本戳：插件页的 js/css 引用不能和主站两套版本。"""
    page = config.STATIC_DIR / name
    if not page.is_file():
        raise HTTPException(500, "缺少 static/" + name)
    return HTMLResponse(asset_version.render(page))


@router.get("/plugin/{appid}")
@router.get("/plugin/{appid}/")
def host_page(appid: str):
    """宿主页本身是静态壳；凭证由 bootstrap 单独签发，不写进 HTML。"""
    try:
        plugin_bridge.record(appid)
    except plugin_bridge.BridgeError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    return _html("plugin-host.html")


@router.get("/api/plugin-host/{appid}/bootstrap")
def bootstrap(appid: str):
    try:
        return plugin_bridge.host_context(appid)
    except plugin_bridge.BridgeError as exc:
        raise HTTPException(exc.code, str(exc)) from exc


@router.get("/plugin/{appid}/assets/{rel:path}")
def asset(appid: str, rel: str):
    """包内 ui/ 下的静态资源；入口页也是从这里进 sandbox iframe。"""
    try:
        rec = plugin_bridge.record(appid)
    except plugin_bridge.BridgeError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    clean = transfer._safe_member(rel)
    if not clean or Path(clean).suffix.lower() not in plugin_bridge.ASSET_EXT:
        raise HTTPException(400, "资源路径不合法")
    root = (plugin_spec.dir_of(str(rec.get("id") or "")) / "ui").resolve()
    target = (root / clean).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(404, "插件包里没有这个资源")
    response = FileResponse(target)
    response.headers["Content-Security-Policy"] = plugin_bridge.CSP
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/api/plugin-bridge/{appid}/{method}")
def bridge(appid: str, method: str, payload: dict = Body(default={})):
    """服务端独立校验凭证 / 权限 / 命名空间，前端桥被绕过也不越权。"""
    try:
        return plugin_bridge.execute(appid, method, payload.get("payload"),
                                     str(payload.get("token") or ""),
                                     str(payload.get("channel_id") or ""))
    except plugin_bridge.BridgeError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
