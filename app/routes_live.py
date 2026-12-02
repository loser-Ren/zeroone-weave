# -*- coding: utf-8 -*-
"""实时桥的 HTTP 门面：SSE 下行、页面回报、工具入口。

四个端点分两类，别混用：

- **页面在用**：`GET /api/live/events`（SSE）、`POST /api/live/state`、`POST /api/live/result`。
  同源、本机、浏览器自己连，不需要令牌——页面本来就是画布的主人。
- **外部 AI 在用**：`POST /api/live/tool`。MCP 脚本 / CLI 打进来，**必须带桥令牌**
  （`X-Live-Token` 或 `Authorization: Bearer`），否则本机随便一个网页都能改画布。

`GET /api/live/status` 两边都能看：页面拿它显示「已接入」，排障时也用它。

工具错误一律 200 + `ok:false`：调用方（MCP 脚本）要把中文原因原样转给模型，
用 4xx/5xx 会让客户端把它吞成 "HTTP error"。
"""
from __future__ import annotations

import json
import queue
import time
from typing import Any, Iterator

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import live_bridge, live_spec

router = APIRouter(tags=["live"])

PING_SECONDS = live_bridge.HEARTBEAT


def _frame(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _client_id(value: str) -> str:
    client = str(value or "").strip()
    if not client:
        raise HTTPException(status_code=400, detail="缺少 client_id：先连 /api/live/events 拿一个")
    return client


@router.get("/api/live/status")
def live_status():
    """实时桥现状：连了几屏、每屏是哪台画布、当前目标是哪一屏。"""
    view = live_bridge.health()
    view["tools"] = len(live_spec.NAMES)
    view["write_tools"] = len(live_spec.WRITE_NAMES)
    return view


@router.get("/api/live/events")
def live_events(canvas_id: str = Query(default=""), title: str = Query(default="")):
    """画布页连上来的 SSE 长连接：下行 `hello` / `tool_call` / `ping`。

    每次连接都分配新的 clientId（页面刷新就是新的一屏），旧连接的挂起调用由
    `detach` 立刻收掉——不复活幽灵连接，否则工具会打进已经关掉的标签页。
    """
    assigned, box = live_bridge.attach(canvas_id=canvas_id, title=title)
    return StreamingResponse(_stream(assigned, box, canvas_id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform",
                                      "Connection": "keep-alive",
                                      "X-Accel-Buffering": "no"})


def _stream(client_id: str, box: "queue.Queue", canvas_id: str) -> Iterator[str]:
    """一条 SSE 连接的生命周期。断开（GeneratorExit）时把该页的挂起调用一起收掉。"""
    live_bridge.touch(client_id)
    yield _frame("hello", {"ok": True, "clientId": client_id,
                            "protocol": live_bridge.PROTOCOL,
                            "canvasId": canvas_id,
                            "tools": live_spec.NAMES,
                            "writeTools": sorted(live_spec.WRITE_NAMES)})
    last = time.time()
    try:
        while True:
            try:
                event, payload = box.get(timeout=1.0)
            except queue.Empty:
                if time.time() - last >= PING_SECONDS:
                    last = time.time()
                    yield _frame("ping", {"time": int(time.time() * 1000)})
                continue
            yield _frame(event, payload)
    except GeneratorExit:                            # 浏览器关页 / 刷新
        raise
    finally:
        live_bridge.detach(client_id)


@router.post("/api/live/ping")
def live_ping(client_id: str = Query(default="")):
    """页面回心跳。别看它小：页面被强杀时 TCP 可能几分钟不报错，只有心跳能及时判死，
    否则外部 AI 的调用会白等满 30 秒才拿到「没有响应」。"""
    live_bridge.touch(_client_id(client_id))
    return {"ok": True, "alive": live_bridge.alive(client_id)}


@router.post("/api/live/state")
def live_state(payload: dict[str, Any] = Body(default={}),
               client_id: str = Query(default="")):
    """页面上报当前画布快照（节点 / 连线 / 选区 / 视口）。"""
    try:
        return live_bridge.update_state(_client_id(client_id), payload)
    except live_bridge.BridgeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/live/result")
def live_result(payload: dict[str, Any] = Body(default={}),
                client_id: str = Query(default="")):
    """页面回传一次工具调用的结果。"""
    ok = live_bridge.resolve(_client_id(client_id), str(payload.get("requestId") or ""),
                             payload.get("result"), str(payload.get("error") or ""))
    if not ok:
        raise HTTPException(status_code=409, detail="requestId 已失效（调用超时或页面已换）")
    return {"ok": True}


@router.post("/api/live/tool")
def live_tool(request: Request, payload: dict[str, Any] = Body(default={})):
    """外部调用入口：执行一个实况工具。令牌不对直接 401。"""
    given = (request.headers.get("x-live-token") or "").strip()
    auth = (request.headers.get("authorization") or "").strip()
    if not given and auth.lower().startswith("bearer "):
        given = auth[7:].strip()
    if not given:
        given = (request.query_params.get("token") or "").strip()
    if not live_bridge.authorized(given):
        return JSONResponse({"ok": False, "error": "实时桥令牌无效：从 data/live_bridge.json 读取，"
                                                   "或在 CLI 里跑 python scripts/live_tools.py token"},
                            status_code=401)
    name = str(payload.get("name") or "").strip()
    args = payload.get("input") if isinstance(payload.get("input"), dict) else {}
    client = str(payload.get("client_id") or "").strip()
    if not name:
        return {"ok": False, "error": "缺少工具名 name"}
    try:
        return {"ok": True, "result": live_bridge.call(name, args, client)}
    except (live_bridge.BridgeError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:                          # noqa: BLE001  工具内部炸了也要给中文
        return {"ok": False, "error": f"{name} 执行失败：{exc}"}
