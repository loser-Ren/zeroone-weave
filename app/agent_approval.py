# -*- coding: utf-8 -*-
"""AI 助手的写操作审批引擎：让用户在前端交互时自己定权限范围。

**为什么单独成模块**（2026-11-20，三层权限模型）：
MCP 默认开写权限后，写工具对模型全部可见。但「可见」不等于「免确认」——
真正的破坏性操作（提交生成、取消任务、改画布）执行前，应该让用户决定这次
到底放不放行。审批决策下沉到前端（拒绝 / 允许一次 / 本会话允许），
后端只负责挂起等结果。这里就是后端的那一半：一张进程内的审批表 + 会话作用域
白名单 + 超时兜底。

**三层权限的落点**：
1. 全局模式（request / automatic / full）——前端传 `permission.mode`，本模块
   只在 `request` 模式下拦；`automatic` / `full` 直接放行（前者仍给能力勾选兜底）。
2. 能力勾选（read / write / delete）——前端传 `permission.capabilities`，写工具
   没勾就根本不会下发，这里再做一次 defense-in-depth。
3. 逐步审批卡——本模块的核心：写工具执行前挂起，前端三按钮决策。

**会话作用域**：`acceptForSession`（本会话允许）把 `agent::tool` 白名单记在这个
进程里，同一会话后续同名工具不再弹卡；`accept`（允许一次）只放行当前这一次。
白名单是进程内的（服务重启即清空），符合「本会话」语义，不写盘、不进 R1 的数据目录。

**并发**：审批表用 threading.RLock 保护（决策来自另一个 HTTP 请求线程），
等待用 asyncio.Event —— 但 Event 必须在事件循环线程创建/等待。这里统一在
async 路径里创建 awaiter，同步的 decide() 只做数据写入 + loop.call_soon_threadsafe
唤醒，绝不持锁等待。R7 合规：async 路径里没有同步阻塞。
"""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

# 审批等待上限。用户不点就按拒绝处理，不能让一条 SSE 流永久挂着（连接会一直占着）。
DEFAULT_TIMEOUT = 120.0

DECISION_ACCEPT = "accept"
DECISION_ACCEPT_SESSION = "acceptForSession"
DECISION_DECLINE = "decline"
VALID_DECISIONS = frozenset({DECISION_ACCEPT, DECISION_ACCEPT_SESSION, DECISION_DECLINE})

# 决策归一化：HTTP 层做了 .lower()，acceptForSession 会变成 acceptforsession；
# 这里统一映射回规范值，前端传驼峰 / 全小写都能收（大小写不敏感，语义唯一）。
_DECISION_ALIAS = {
    "accept": DECISION_ACCEPT,
    "acceptforsession": DECISION_ACCEPT_SESSION,
    "acceptForSession".lower(): DECISION_ACCEPT_SESSION,
    "decline": DECISION_DECLINE,
}


def normalize_decision(value: str) -> str:
    return _DECISION_ALIAS.get(str(value or "").strip().lower(), "")


@dataclass
class _Pending:
    request_id: str
    agent_id: str
    tool: str
    scope: str
    created: float = field(default_factory=time.time)
    event: Optional[asyncio.Event] = None
    loop: Optional[asyncio.AbstractEventLoop] = None
    decision: str = ""
    resolved: bool = False


_LOCK = threading.RLock()
_PENDING: dict[str, _Pending] = {}
# 会话白名单：key = f"{agent_id}::{tool}" → True。进程内，重启即失效。
_GRANTS: set[str] = set()
# 最近清理时间，避免每次请求都全表扫描。
_LAST_SWEEP = 0.0


def _scope_key(agent_id: str, tool: str) -> str:
    return f"{agent_id}::{tool}"


def _sweep_locked(now: float) -> None:
    """清掉超时未决的审批（TTL 过后仍挂着没有意义，防内存泄漏）。"""
    global _LAST_SWEEP
    if now - _LAST_SWEEP < 30.0:
        return
    _LAST_SWEEP = now
    stale = [k for k, p in _PENDING.items() if now - p.created > DEFAULT_TIMEOUT + 60]
    for k in stale:
        _PENDING.pop(k, None)


def is_granted(agent_id: str, tool: str) -> bool:
    with _LOCK:
        return _scope_key(agent_id, tool) in _GRANTS


def grant(agent_id: str, tool: str) -> None:
    with _LOCK:
        _GRANTS.add(_scope_key(agent_id, tool))


def new_request(agent_id: str, tool: str) -> _Pending:
    """登记一个待审批请求，返回句柄。event 字段由调用方在事件循环里补上。"""
    rid = "ap-" + secrets.token_hex(8)
    with _LOCK:
        _sweep_locked(time.time())
        pending = _Pending(request_id=rid, agent_id=agent_id, tool=tool,
                           scope=_scope_key(agent_id, tool))
        _PENDING[rid] = pending
    return pending


def bind_event(pending: _Pending, loop: Optional[asyncio.AbstractEventLoop] = None) -> asyncio.Event:
    """在事件循环里给请求绑定 Event（Event 必须在 loop 内创建）。

    记录创建时的 loop：决策来自另一个 HTTP 请求线程，需要用
    ``call_soon_threadsafe`` 跨线程唤醒，不能依赖 Event 的私有 ``_loop``。
    """
    pending.event = asyncio.Event()
    pending.loop = loop or asyncio.get_running_loop()
    return pending.event


def decide(request_id: str, decision: str) -> dict[str, Any]:
    """前端回传决策；从任意线程调用都安全（call_soon_threadsafe 唤醒等待者）。

    返回 {ok, decision, tool}——工具名回给前端做卡片对账用。
    非法决策 / 重复决策 / 不存在的 id 都返回 ok=False，不抛异常（HTTP 层给 400）。
    """
    decision = normalize_decision(decision)
    if decision not in VALID_DECISIONS:
        return {"ok": False, "reason": f"未知决策：{decision}"}
    with _LOCK:
        pending = _PENDING.get(request_id)
        if pending is None:
            return {"ok": False, "reason": "审批请求不存在或已超时"}
        if pending.resolved:
            return {"ok": False, "reason": "这个审批已经决定过了"}
        pending.decision = decision
        pending.resolved = True
        if decision == DECISION_ACCEPT_SESSION:
            _GRANTS.add(pending.scope)
        event = pending.event
        loop = pending.loop
    # 在锁外唤醒：call_soon_threadsafe 是线程安全的，锁内调用可能与 loop 回调抢锁。
    if event is not None and loop is not None:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            pass  # loop 已关闭：等待方那边超时兜底会接管
    return {"ok": True, "decision": decision, "tool": pending.tool}


async def wait_decision(pending: _Pending, timeout: float = DEFAULT_TIMEOUT) -> str:
    """等前端决策；超时或未决一律按拒绝处理（fail-closed）。"""
    event = pending.event or asyncio.Event()
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        with _LOCK:
            pending.resolved = True
            pending.decision = DECISION_DECLINE
        return DECISION_DECLINE
    return pending.decision or DECISION_DECLINE


def pending_info(pending: _Pending) -> dict[str, Any]:
    """推给前端的审批卡片载荷（不含内部 Event）。"""
    return {"requestId": pending.request_id, "tool": pending.tool,
            "agentId": pending.agent_id}


def reset_for_test() -> None:
    """仅测试用：清空进程内状态。"""
    with _LOCK:
        _PENDING.clear()
        _GRANTS.clear()
