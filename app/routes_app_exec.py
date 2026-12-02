# -*- coding: utf-8 -*-
"""应用侧执行端选择的 HTTP 门面。

model_id 里带 ``custom/`` 斜杠，所以走 query / body 而不是 path 参数——
用 ``{model_id:path}`` 会把后面的子路径也吞掉。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from . import app_exec

router = APIRouter()


def _bad(exc: Exception) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/app-exec/options")
def exec_options():
    """全部可选执行端，按插件分组；给应用页渲染勾选用。"""
    return app_exec.options()


@router.get("/api/app-exec")
def get_app_exec(model_id: str = Query("")):
    """某个应用当前勾选了哪几台；没存过返回默认端（自动勾选）。"""
    try:
        return app_exec.targets_of(str(model_id or "").strip())
    except app_exec.AppExecError as exc:
        _bad(exc)


@router.put("/api/app-exec")
def put_app_exec(payload: dict = Body(default={})):
    """保存勾选。targets 为空 / ["auto"] = 恢复默认（只勾本机）。"""
    try:
        return app_exec.save_targets(
            str(payload.get("model_id") or "").strip(), payload.get("targets"))
    except app_exec.AppExecError as exc:
        _bad(exc)


@router.put("/api/app-exec/channel")
def put_app_channel(payload: dict = Body(default={})):
    """应用只选渠道；空 / auto / 全局默认 = 跟随全局设置。"""
    try:
        return app_exec.save_channel(
            str(payload.get("model_id") or "").strip(),
            str(payload.get("channel_id") or "").strip())
    except app_exec.AppExecError as exc:
        _bad(exc)


@router.post("/api/app-exec/reset")
def reset_app_exec(payload: dict = Body(default={})):
    """恢复「跟随全局默认渠道」。"""
    try:
        return app_exec.save_channel(
            str(payload.get("model_id") or "").strip(), "")
    except app_exec.AppExecError as exc:
        _bad(exc)
