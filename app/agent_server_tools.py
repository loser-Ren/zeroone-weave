# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 工具精选清单与摘要文案是数据，不是端点/模型表。
"""内置助手的服务端工具层：让助手直接调用本服务已有的能力。

**为什么要有这层**（2026-11-20，学 dsh/DSH 的 MCP 驱动方案）：

内置助手原先只有画布内存态工具（```` ```agent-tool ```` 文本协议，前端执行）。
服务端能力——任务中心、模型目录、统一生成、执行端状态——助手一个都摸不到，
生成失败了只能道歉。而 MCP 服务端（`mcp_server.py`）早就把这些能力按
Streamable HTTP 暴露给外部 agent 了，工具表在 `scripts/listening_bridge.py`
一处维护。这层把同一份工具表**精选**后接给内置助手，走原生 function calling
（provider 在 `agent_providers/openai_http.py`），一轮 SSE 流内完成
「模型调工具 → 服务端执行 → 结果回喂 → 模型继续」的循环。

**为什么复用 `bridge()` 而不是另写执行器**：工具表唯一来源是
`listening_bridge.TOOLS`（stdio 模式与 HTTP MCP 都用它）——另写一份就是
「两处都说是权威」，改一处忘一处，上次已经为此返工过。

**精选口径**（不下发全部 13 个工具）：
  * 画布文件态工具（canvas_get / node_add / node_patch / node_connect /
    canvas_create / canvases_list）**不下发**——它们写的是画布文件，用户正开着
    画布页时和内存态打架（覆盖未保存改动，node_connect 的描述里自己都写了警告）。
    画布内存态操作走前端协议那套，两不干扰。
  * assets_search 不下发——前端已有 asset.search 走同一个库，重复。
  * 保留下来的六个：listening_status / models_list / generation_submit /
    task_get / task_list / task_cancel。

**权限口径**：写类（generation_submit / task_cancel）跟 agent.capabilities.write
走，没开就不下发（学 MCP「只读模式下写工具连 tools/list 都不出现」的哲学，
不是列出来再拒）。**不吃** MCP 的 enabled / read_only 开关——那是管外部客户端
的门；内置助手与服务同进程，天然可信，写权限由助手自己的能力位决定。
"""
from __future__ import annotations

import json
import os
from typing import Any

from . import config, diag, mcp_server

SERVER_TOOL_NAMES = ("listening_status", "models_list", "generation_submit",
                     "task_get", "task_list", "task_cancel")
SERVER_WRITE_TOOLS = frozenset({"generation_submit", "task_cancel"})

# 中文标签（卡片标题直接显示，协议名怼用户脸上观感很差）。与前端
# canvas-agent.js 的 TOOL_LABEL 保持一致，test_e2e 有覆盖断言。
LABELS = {
    "listening_status": "执行端体检",
    "models_list": "列模型目录",
    "generation_submit": "提交生成任务",
    "task_get": "查任务详情",
    "task_list": "列最近任务",
    "task_cancel": "取消任务",
}


def _bridge():
    return mcp_server.bridge()


def _row(name: str) -> dict[str, Any]:
    for row in _bridge().TOOLS:
        if row.get("name") == name:
            return row
    return {}


def available(write_allowed: bool) -> list[dict[str, Any]]:
    """给模型看的 OpenAI function 形状工具清单。

    write_allowed=False 时写类工具直接从清单里消失——模型看不到就不会去试
    一个注定被拒的调用（学 mcp_server 只读模式的口径）。
    """
    rows = []
    for name in SERVER_TOOL_NAMES:
        if name in SERVER_WRITE_TOOLS and not write_allowed:
            continue
        source = _row(name)
        if not source:
            continue
        rows.append({"type": "function", "function": {
            "name": name,
            "description": str(source.get("description") or ""),
            "parameters": source.get("inputSchema") or {"type": "object", "properties": {}},
        }})
    return rows


def names(write_allowed: bool) -> list[str]:
    """本次会话实际下发的工具名（执行时校验用，防模型调未下发的工具）。"""
    return [row["function"]["name"] for row in available(write_allowed)]


def _summary(name: str, value: Any) -> str:
    """执行结果的一句话摘要（给卡片与回喂的摘要行用；数据本体另走 data 段）。"""
    if not isinstance(value, dict):
        return LABELS.get(name, name)
    if name == "listening_status":
        online = value.get("comfy_online")
        return "执行端在线" if online else "执行端离线"
    if name == "models_list":
        models = value.get("models") or value.get("items") or []
        return "共 %d 个模型" % len(models)
    if name == "task_list":
        items = value.get("items") or value.get("tasks") or []
        return "共 %d 条任务" % len(items)
    if name == "task_get":
        return "状态：%s" % str(value.get("status") or "未知")
    if name == "generation_submit":
        return "已提交：%s" % str(value.get("task_id") or value.get("id") or "(任务已排队)")
    if name == "task_cancel":
        return "已请求取消" if value.get("ok") else str(value.get("reason") or "取消失败")
    return LABELS.get(name, name)


def execute(name: str, args: dict[str, Any], write_allowed: bool,
            base_url: str = "") -> dict[str, Any]:
    """执行一个服务端工具，返回 {ok, summary, data}（data 给模型，summary 给人）。

    执行在 provider 的事件循环外（asyncio.to_thread）跑：桥用 urllib 打回本机
    REST，同步阻塞，绝不能在事件循环里直接调——自己等自己，客户端只见超时
    （routes_mcp 在 JSON-RPC 路径上踩过同一个坑）。
    """
    if name not in SERVER_TOOL_NAMES:
        return {"ok": False, "summary": "不是服务端工具", "data": None}
    if name in SERVER_WRITE_TOOLS and not write_allowed:
        return {"ok": False, "summary": "这个助手没有写权限（capability.write 未开）",
                "data": None}
    source = _row(name)
    if not source:
        return {"ok": False, "summary": "工具表里没有这个工具", "data": None}

    # 桥自己不带地址，默认读环境变量：按本次会话的端口指回本机，
    # 不写死 3200——e2e 与用户改端口都靠这个对上（同 mcp_server._call 的做法）。
    target = base_url or f"http://127.0.0.1:{config.PORT}"
    os.environ["LISTENING_API_URL"] = target
    os.environ.setdefault("LISTENING_ALLOW_REMOTE", "0")
    try:
        result = _bridge().call_tool(name, args or {})
    except Exception as exc:  # noqa: BLE001 - 桥里已兜一层，这里兜剩下的
        diag.note("agent_server_tools.execute", exc, detail=name)
        return {"ok": False, "summary": "调用失败：%s" % str(exc)[:160], "data": None}

    error = bool(result.get("isError"))
    text = ""
    content = result.get("content") or []
    if content and isinstance(content[0], dict):
        text = str(content[0].get("text") or "")
    try:
        data = json.loads(text) if text else None
    except ValueError:
        data = text[:600]
    return {"ok": not error, "summary": _summary(name, data), "data": data}
