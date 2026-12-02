# -*- coding: utf-8 -*-
"""访问鉴权的设置接口（`/api/auth/config`）。

只有两个动作：读状态、改开关 + 用户名密码。中间件（`main.py`）负责真正
拦住请求；这里不判断权限——开启之后，连这个接口本身也要先过 Basic，
所以「谁能改」不需要另写一套规则。

关闭状态下谁都能调 POST：本机单用户，本来就没人竞争这把开关；写成「必须先
登录才能设置密码」反而会绕成死循环（第一次哪来的密码）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import auth_guard

router = APIRouter()


@router.get("/api/auth/config")
async def auth_config():
    """设置面板读状态：不含密码、不含派生值。"""
    return auth_guard.view()


@router.post("/api/auth/config")
async def auth_update(payload: dict[str, Any] = Body(default={})):
    try:
        auth_guard.update(payload)
    except auth_guard.ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return auth_guard.view()
