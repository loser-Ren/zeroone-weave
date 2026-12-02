# -*- coding: utf-8 -*-
"""服务监听的设置接口（`/api/net/config`）。

保存只写 `<数据目录>/network.json`，**不重启进程**：监听地址在 uvicorn 启动时
就绑定了，运行期改 socket 等于自己拔自己的网线。界面上的「重启后生效」与
桌面版的「保存并重启」按钮都基于这里的 `pending` 字段。

`POST` 不做权限判断：鉴权开启时，这个接口本身已经被 Basic 中间件拦住；
关闭时本机单用户，没有第二个能改它的人。和 `routes_auth` 同一套口径。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import net_config

router = APIRouter()


@router.get("/api/net/config")
async def net_status():
    """当前监听 / 已保存 / 是否需要重启。"""
    return net_config.view()


@router.post("/api/net/config")
async def net_update(payload: dict[str, Any] = Body(default={})):
    try:
        view = net_config.update(payload)
    except net_config.ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if view["pending"]:
        # 通配地址不能当 URL 打开（浏览器连 0.0.0.0 的行为各平台不一样），
        # 提示里换回回环地址；对外访问用本机在局域网里的 IP。
        host = "127.0.0.1" if net_config.is_wildcard(view["host"]) else view["host"]
        view["hint"] = (
            "已保存。重启后用 http://%s:%d/ 打开（当前仍在 %s:%d）。"
            % (host, view["port"], view["running_host"], view["running_port"])
        )
    else:
        view["hint"] = "已保存，与当前监听一致。"
    return view
