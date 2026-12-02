# -*- coding: utf-8 -*-
"""画布实时桥：让外部 AI 操作「用户正开着的那一屏画布」。

**它解决什么**：REST 那套工具改的是磁盘上的画布 JSON——看不见用户此刻没保存的改动、
看不见选区、改完页面也不刷新。这里补的是另一条路：外部请求进 SSE 事件队列，页面消费后执行并回传：

```
外部 AI（WorkBuddy / MCP / 脚本）
   ↓ POST /api/live/tool        （带令牌，本机回环）
本模块：选一个在线页面，把 tool_call 塞进它的 SSE 事件队列
   ↓ SSE  event: tool_call
页面 canvas-live-bridge.js 在内存 state 上执行（改节点 / 连线 / 点生成）
   ↓ POST /api/live/result      （requestId + 结果或错误）
本模块：唤醒等待中的调用方，把结果原样回给它
```

三条必须守住的规矩：

1. **没有页面就明说**。写类工具在没连页面时直接报错，不许退回去改文件假装成功——
   那会让用户在别的画布上看到莫名其妙的节点。
2. **超时要说人话**。页面卡死 / 用户切走了，30 秒后返回「页面没有响应」而不是静默挂住。
3. **页面是执行者，服务端不复制第二套节点语义**。怎么建节点、怎么连线、怎么点生成，
   只在页面（`__h3` / `__ab` / `canvas-agent.js` 的 runTool）有一份实现。
"""
from __future__ import annotations

import concurrent.futures as futures
import json
import os
import queue
import secrets
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass, field
from typing import Any, Optional

from . import config, diag, live_spec

VERSION = 1
PROTOCOL = 1
TOOL_TIMEOUT = 30.0
HEARTBEAT = 15.0
STALE_AFTER = 45.0       # 超过这么久没有任何心跳，就算这屏已经掉了（≈3 个心跳周期）
CONFIG_NAME = "live_bridge.json"


class BridgeError(RuntimeError):
    """桥这一侧失败：message 直接给调用方（模型 / 用户）看。"""


@dataclass
class Client:
    """一屏已连接画布。状态由页面自己上报，服务端只做缓存。"""

    queue: "queue.Queue" = field(default_factory=queue.Queue)
    canvas_id: str = ""
    title: str = ""
    state: dict[str, Any] = field(default_factory=dict)
    opened_at: float = field(default_factory=time.time)
    focus: int = 0
    seen: float = field(default_factory=time.time)   # 最后一次心跳 / 上报的时刻


@dataclass
class Pending:
    client_id: str
    future: "futures.Future[Any]"
    name: str
    started_at: float


_LOCK = threading.RLock()
_CLIENTS: dict[str, Client] = {}
_PENDING: dict[str, Pending] = {}
_ACTIVE = ""
_FOCUS = 0
_TOKEN = ""


# ------------------------------------------------------------------ 令牌 / 配置

def config_path():
    return config.DATA_DIR / CONFIG_NAME


def token() -> str:
    """桥令牌：MCP 侧与脚本调 `/api/live/tool` 时带它。存 DATA_DIR，权限 0600。"""
    global _TOKEN
    with _LOCK:
        if _TOKEN:
            return _TOKEN
        file = config_path()
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            _TOKEN = str(data.get("token") or "")
        except (OSError, ValueError):
            _TOKEN = ""
        if not _TOKEN:
            _TOKEN = "live-" + secrets.token_hex(16)
            _write_token(file, _TOKEN)
        return _TOKEN


def _write_token(file, value: str) -> None:
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": VERSION, "token": value},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, file)
    except OSError as exc:                              # 写不进就只在内存里生效
        diag.note("live_bridge.token", detail=f"写不进 {file.name}：{exc}")


def authorized(given: str) -> bool:
    want = token()
    if not given:
        return False
    return secrets.compare_digest(str(given), want)


# ------------------------------------------------------------------ 页面连接

def attach(canvas_id: str = "", title: str = "") -> tuple[str, "queue.Queue"]:
    """页面连上来：分配 clientId，返回它的事件队列。"""
    global _ACTIVE, _FOCUS
    client_id = uuid.uuid4().hex[:12]
    with _LOCK:
        _FOCUS += 1
        _CLIENTS[client_id] = Client(canvas_id=str(canvas_id or ""),
                                     title=str(title or ""), focus=_FOCUS)
        if not _ACTIVE:
            _ACTIVE = client_id
        return client_id, _CLIENTS[client_id].queue


def detach(client_id: str) -> None:
    """页面断开：清掉它的缓存状态，并让它名下挂着的调用立刻失败（别等 30 秒）。"""
    with _LOCK:
        _CLIENTS.pop(client_id, None)
        stale = [rid for rid, item in _PENDING.items() if item.client_id == client_id]
        for rid in stale:
            item = _PENDING.pop(rid, None)
            if item and not item.future.done():
                item.future.set_exception(BridgeError("画布页面已断开，操作没有执行"))
        global _ACTIVE
        if _ACTIVE == client_id:
            alive = sorted(_CLIENTS.items(), key=lambda kv: kv[1].focus, reverse=True)
            _ACTIVE = alive[0][0] if alive else ""


def update_state(client_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """页面上报当前画布（节点 / 连线 / 选区 / 视口）。"""
    with _LOCK:
        client = _CLIENTS.get(client_id)
        if client is None:
            raise BridgeError("页面还没连上实时桥")
        state = body if isinstance(body, dict) else {}
        client.state = state
        client.seen = time.time()
        client.canvas_id = str(state.get("canvas_id") or client.canvas_id or "")
        client.title = str(state.get("title") or client.title or "")
        return {"ok": True, "clients": len(_CLIENTS)}


def resolve(client_id: str, request_id: str, result: Any = None,
            error: str = "") -> bool:
    """页面回传一次工具调用结果。"""
    with _LOCK:
        item = _PENDING.get(request_id)
        if item is None or item.client_id != client_id:
            return False
        _PENDING.pop(request_id, None)
    if error:
        item.future.set_exception(BridgeError(str(error)))
    else:
        item.future.set_result(result)
    return True


def touch(client_id: str) -> None:
    """页面有活动：把它设为当前操作目标（多标签页时以最后动过的为准）。"""
    global _ACTIVE, _FOCUS
    with _LOCK:
        client = _CLIENTS.get(client_id)
        if client is None:
            return
        _FOCUS += 1
        client.focus = _FOCUS
        client.seen = time.time()
        _ACTIVE = client_id


def alive(client_id: str) -> bool:
    """这屏还在不在（按心跳算）。页面被强杀时 TCP 可能很久才报错，不能只看连接数。"""
    with _LOCK:
        client = _CLIENTS.get(client_id)
        return bool(client) and (time.time() - client.seen) <= STALE_AFTER


# ------------------------------------------------------------------ 查询

def health() -> dict[str, Any]:
    now = time.time()
    with _LOCK:
        rows = [{"client_id": cid, "canvas_id": c.canvas_id, "title": c.title,
                 "nodes": len((c.state or {}).get("nodes") or []), "active": cid == _ACTIVE,
                 "alive": (now - c.seen) <= STALE_AFTER, "seen_ago": round(now - c.seen, 1)}
                for cid, c in _CLIENTS.items()]
        live = [row for row in rows if row["alive"]]
        return {"ok": True, "protocol": PROTOCOL, "version": VERSION,
                "clients": len(_CLIENTS), "live_clients": len(live),
                "has_canvas": bool(live), "active": _ACTIVE, "pages": rows,
                "token_required": True}


def page_state(client_id: str = "") -> dict[str, Any]:
    with _LOCK:
        client = _CLIENTS.get(client_id or _ACTIVE)
        if client is None:
            raise BridgeError("当前没有已连接的画布页面。请先在浏览器里打开画布（/h3）。")
        return dict(client.state or {})


# ------------------------------------------------------------------ 工具分派

def call(name: str, args: Optional[dict[str, Any]] = None,
         client_id: str = "") -> Any:
    """执行一个实况工具。调用方是 HTTP 路由 / MCP 脚本。"""
    row = live_spec.require(name)
    payload = dict(args or {})
    if row.get("local"):
        return _LOCAL[name](payload, client_id)
    missing = [key for key in (row["inputSchema"].get("required") or []) if key not in payload]
    if missing:
        raise BridgeError(f"{name} 缺少参数：{', '.join(missing)}")
    return _dispatch(name, payload, client_id)


def _dispatch(name: str, args: dict[str, Any], client_id: str) -> Any:
    """把 tool_call 推给页面并等结果。这是整条链路唯一会「卡住」的地方，超时要说话。"""
    target_id = _pick(client_id)
    request_id = uuid.uuid4().hex
    started = time.time()
    future: "futures.Future[Any]" = futures.Future()
    with _LOCK:
        _PENDING[request_id] = Pending(client_id=target_id, future=future,
                                       name=name, started_at=started)
    _push(target_id, "tool_call", {"requestId": request_id, "name": name, "input": args})
    try:
        return future.result(timeout=TOOL_TIMEOUT)
    except futures.TimeoutError:
        with _LOCK:
            _PENDING.pop(request_id, None)
            client = _CLIENTS.get(target_id)
            quiet = client is None or client.seen <= started
        if quiet:
            # 等的这 30 秒里一次心跳都没有：页面是真没了（被关掉 / 被强杀）。
            # 这时候留着它只会让下一次调用再白等 30 秒，直接清掉。
            detach(target_id)
            raise BridgeError("画布页面已经掉线（30 秒内没有任何心跳，标签页可能被关掉了）。"
                              "刷新一下画布页再试。") from None
        raise BridgeError(f"画布页面 {int(TOOL_TIMEOUT)} 秒没有响应（页面还在心跳，"
                          f"可能是标签页在后台被休眠，或正在跑生成）。请到画布页确认后重试。") from None


def _pick(client_id: str) -> str:
    """挑一屏页面：调用方指定 > 最近动过的那屏。只认「还在心跳」的，别把活派给死页。"""
    now = time.time()
    with _LOCK:
        fresh = {cid: c for cid, c in _CLIENTS.items() if now - c.seen <= STALE_AFTER}
        if client_id and client_id in fresh:
            return client_id
        if _ACTIVE and _ACTIVE in fresh:
            return _ACTIVE
        if fresh:
            return max(fresh.items(), key=lambda kv: kv[1].focus)[0]
        ghosts = len(_CLIENTS)
    if ghosts:
        raise BridgeError(f"画布页面已经掉线（{int(STALE_AFTER)} 秒没有心跳，标签页可能被关了或休眠了）。"
                          f"刷新一下画布页再试；服务端还记着 {ghosts} 个无响应的连接。")
    raise BridgeError("当前没有已连接的画布页面。请先在浏览器里打开画布（/h3），"
                      "页面会自动连上实时桥；也可以先调 canvas_open。")


def _push(client_id: str, event: str, payload: dict[str, Any]) -> None:
    with _LOCK:
        client = _CLIENTS.get(client_id)
    if client is None:
        raise BridgeError("画布页面已断开，操作没有执行")
    try:
        client.queue.put_nowait((event, payload))
    except queue.Full:
        raise BridgeError("画布页面事件积压过多（可能已卡死），请刷新页面后重试") from None


# ------------------------------------------------------------------ 服务端本地工具

def _open(args: dict[str, Any], _client_id: str) -> dict[str, Any]:
    # 画布 id 走路径（`/h3/<id>`），h3-canvas.js 是从 pathname 里读的，不是 query。
    path = "/h3"
    if args.get("canvas_id"):
        path += "/" + str(args["canvas_id"]).strip().strip("/")
    url = f"http://127.0.0.1:{config.PORT}{path}"
    opened = False
    try:
        opened = bool(webbrowser.open(url))
    except Exception as exc:                            # noqa: BLE001  打不开也要把地址给出去
        diag.note("live_bridge.open", detail=str(exc))
    return {"ok": True, "url": url, "opened": opened,
            "note": "画布页打开后会自动接上实时桥；稍等一秒再调 canvas_state。"}


def _generation_status(args: dict[str, Any], _client_id: str) -> dict[str, Any]:
    from . import tasks                                    # 延迟导入：避免循环依赖

    if args.get("task_id"):
        row = tasks.detail(str(args["task_id"]))
        if not row:
            raise BridgeError(f"没有这个任务：{args['task_id']}")
        return {"task": row}
    rows = tasks.list_recent(model_id=str(args.get("model_id") or ""),
                             limit=int(args.get("limit") or 20),
                             node_id=str(args.get("node_id") or ""),
                             canvas_id=str(args.get("canvas_id") or ""))
    return {"tasks": rows, "total": len(rows)}


_LOCAL = {
    "canvas_open": _open,
    "generation_status": _generation_status,
}
