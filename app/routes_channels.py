# -*- coding: utf-8 -*-
"""渠道的 HTTP 门面（AGENTS 13.1）。

一个渠道 = 一个协议 + 多个 ComfyUI 节点；应用只选渠道，没选就跟随全局默认。
静态路径 ``/test`` 必须写在 ``/{cid}`` 之前，否则会被当成渠道 id。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from . import channels

router = APIRouter()
ERRORS = (channels.ChannelError,)


def _bad(exc: Exception) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/exec-channels")
def list_channels(probe: bool = False):
    """渠道列表 + 全部可用节点 + 全局默认；应用页与渠道页共用这一个接口。

    ``probe=1`` 附带每个渠道的实时状态（在线 / 闲置 / 队列条数），画布的渠道
    弹层用它挑「最闲的那台」。默认不探：渠道页只要配置，不需要为每次翻页付
    一轮网络超时。
    """
    return channels.listing(probe=probe)


@router.post("/api/exec-channels/test")
def test_channel(payload: dict = Body(default={})):
    """保存前测试地址，不走系统代理。ComfyUI 打 /system_stats，外部 API 验根地址。"""
    try:
        return channels.test_url(
            str(payload.get("url") or payload.get("base") or ""),
            str(payload.get("protocol") or "comfyui"),
            str(payload.get("token") or ""))
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/exec-channels")
def create_channel(payload: dict = Body(default={})):
    """一次请求完成「建渠道 + 加远端节点 + 启用并发池」。"""
    try:
        return channels.create(payload)
    except ERRORS as exc:
        _bad(exc)


@router.put("/api/exec-channels/{cid}")
def update_channel(cid: str, payload: dict = Body(default={})):
    try:
        return channels.update(cid, payload)
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/exec-channels/{cid}/default")
def default_channel(cid: str):
    """设为全局默认：所有「跟随全局」的应用立即跟着变。"""
    try:
        return channels.set_default(cid)
    except ERRORS as exc:
        _bad(exc)


@router.delete("/api/exec-channels/{cid}")
def delete_channel(cid: str):
    try:
        return channels.delete(cid)
    except ERRORS as exc:
        _bad(exc)
