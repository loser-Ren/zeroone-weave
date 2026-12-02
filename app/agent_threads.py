# -*- coding: utf-8 -*-
"""会话线程：一块画布可以有多条互不干扰的对话。

为什么不是「一个画布一份会话」：批量生产时用户会连着开好几摊事
（第 1 批分镜、修第 3 镜的提示词、试一个新模型），塞进同一条对话会互相污染：
模型看到上一批的镜头名，就会把新指令往旧节点上套。

存储仍在 `data/agents.json`（R1：用户数据不进版本库）：
    "threads": {"<canvas>::<agent>": [{id,title,created_at,updated_at,messages}]}
    "current_threads": {"<canvas>::<agent>": "<thread_id>"}

旧的 `sessions`（单会话）在第一次访问时搬进线程，搬完就删掉那份，避免两处不同步。
"""
from __future__ import annotations

import secrets
import time
from typing import Any

from . import agent_store

MAX_THREADS = 30             # 单个「画布 + 助手」保留的线程数，超了淘汰最久没动的
MAX_MESSAGES = agent_store.MAX_MESSAGES
MAX_TITLE = 40


def key_of(canvas_id: str, agent_id: str) -> str:
    return agent_store.session_key(str(canvas_id or ""), str(agent_id or ""))


def _now() -> int:
    return int(time.time())


def _new_id() -> str:
    return "t" + secrets.token_hex(5)


def _clean_title(text: str) -> str:
    flat = " ".join(str(text or "").split())
    return flat[:MAX_TITLE] or "新会话"


def title_from(messages: list[dict[str, Any]]) -> str:
    """线程标题取第一条用户消息——比「新会话 3」好认，且不额外让用户填。

    富媒体会话里 `content` 会带一段「【附件】...」说明，标题要用用户真正
    打出来的 `text`，否则列表里全是文件名而不是他问的问题。
    """
    for item in messages or []:
        if isinstance(item, dict) and str(item.get("role")) == "user":
            text = str(item.get("text") or item.get("content") or "")
            if text.strip():
                return _clean_title(text)
    return "新会话"


def _bucket(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """取（并顺手把旧版单会话搬进）这个「画布 + 助手」的线程列表。"""
    threads = data.setdefault("threads", {})
    rows = threads.get(key)
    if not isinstance(rows, list):
        rows = []
        threads[key] = rows
    if not rows:
        legacy = (data.get("sessions") or {}).pop(key, None)
        if isinstance(legacy, list) and legacy:
            rows.append({"id": _new_id(), "title": title_from(legacy),
                         "created_at": _now(), "updated_at": _now(),
                         "messages": list(legacy)})
    return rows


def _public(row: dict[str, Any], current: str) -> dict[str, Any]:
    messages = [m for m in (row.get("messages") or []) if isinstance(m, dict)]
    return {"id": str(row.get("id") or ""), "title": str(row.get("title") or "新会话"),
            "created_at": int(row.get("created_at") or 0),
            "updated_at": int(row.get("updated_at") or 0),
            "count": len(messages), "current": str(row.get("id") or "") == current}


def _touch(data: dict[str, Any], key: str) -> str:
    """保证至少有一条线程并设为当前，返回它的 id。"""
    rows = _bucket(data, key)
    if not rows:
        rows.append({"id": _new_id(), "title": "新会话",
                     "created_at": _now(), "updated_at": _now(), "messages": []})
    current = str((data.setdefault("current_threads", {}) or {}).get(key) or "")
    if current not in {str(r.get("id")) for r in rows}:
        current = str(rows[0].get("id"))
        data["current_threads"][key] = current
    return current


def list_threads(canvas_id: str, agent_id: str) -> dict[str, Any]:
    if not canvas_id or not agent_id:
        return {"threads": [], "current": ""}

    def run(data: dict[str, Any]) -> dict[str, Any]:
        key = key_of(canvas_id, agent_id)
        current = _touch(data, key)
        rows = _bucket(data, key)
        rows.sort(key=lambda r: int(r.get("updated_at") or 0), reverse=True)
        return {"threads": [_public(r, current) for r in rows], "current": current}

    return agent_store.mutate(run)


def create(canvas_id: str, agent_id: str, title: str = "") -> dict[str, Any]:
    def run(data: dict[str, Any]) -> dict[str, Any]:
        key = key_of(canvas_id, agent_id)
        rows = _bucket(data, key)
        row = {"id": _new_id(), "title": _clean_title(title) if title else "新会话",
               "created_at": _now(), "updated_at": _now(), "messages": []}
        rows.append(row)
        data.setdefault("current_threads", {})[key] = row["id"]
        # 超出上限只淘汰最久没动的；当前这条永不淘汰
        while len(rows) > MAX_THREADS:
            rows.sort(key=lambda r: int(r.get("updated_at") or 0))
            victim = next((r for r in rows if r.get("id") != row["id"]), None)
            if victim is None:
                break
            rows.remove(victim)
        return {"thread": _public(row, row["id"]), "current": row["id"]}

    return agent_store.mutate(run)


def switch(canvas_id: str, agent_id: str, thread_id: str) -> dict[str, Any]:
    def run(data: dict[str, Any]) -> dict[str, Any]:
        key = key_of(canvas_id, agent_id)
        _touch(data, key)
        rows = _bucket(data, key)
        if thread_id not in {str(r.get("id")) for r in rows}:
            raise KeyError(thread_id)
        data.setdefault("current_threads", {})[key] = thread_id
        return {"current": thread_id}

    return agent_store.mutate(run)


def rename(canvas_id: str, agent_id: str, thread_id: str, title: str) -> dict[str, Any]:
    def run(data: dict[str, Any]) -> dict[str, Any]:
        key = key_of(canvas_id, agent_id)
        current = _touch(data, key)
        for row in _bucket(data, key):
            if str(row.get("id")) == thread_id:
                row["title"] = _clean_title(title)
                return {"thread": _public(row, current)}
        raise KeyError(thread_id)

    return agent_store.mutate(run)


def delete(canvas_id: str, agent_id: str, thread_id: str) -> dict[str, Any]:
    def run(data: dict[str, Any]) -> dict[str, Any]:
        key = key_of(canvas_id, agent_id)
        _touch(data, key)
        rows = _bucket(data, key)
        keep = [r for r in rows if str(r.get("id")) != thread_id]
        if len(keep) == len(rows):
            raise KeyError(thread_id)
        rows[:] = keep
        current = _touch(data, key)     # 删掉的是当前这条时，自动落到最新一条
        return {"current": current, "count": len(rows)}

    return agent_store.mutate(run)


def _clean_ask(item: dict[str, Any]) -> dict[str, Any] | None:
    """确认卡要能跨刷新回来：选项与勾选状态都得存。

    不存的话，用户关一下面板再打开，卡片就没了——而这时助手正**等着**他勾选，
    整个流程卡在原地，用户只看到「助手不说话」。
    """
    ask = item.get("ask")
    if not isinstance(ask, dict):
        return None
    groups = []
    for group in (ask.get("groups") if isinstance(ask.get("groups"), list) else [])[:6]:
        if not isinstance(group, dict):
            continue
        options = []
        rows = group.get("options")
        for opt in (rows if isinstance(rows, list) else [])[:14]:
            if not isinstance(opt, dict):
                continue
            options.append({"value": str(opt.get("value") or "")[:80],
                            "label": str(opt.get("label") or "")[:80],
                            "desc": str(opt.get("desc") or "")[:120],
                            "checked": bool(opt.get("checked"))})
        groups.append({"key": str(group.get("key") or "")[:32],
                       "label": str(group.get("label") or "")[:60],
                       "multi": group.get("multi") is not False, "options": options})
    if not groups:
        return None
    return {"id": str(ask.get("id") or "")[:40], "title": str(ask.get("title") or "")[:80],
            "note": str(ask.get("note") or "")[:800], "submit": str(ask.get("submit") or "")[:32],
            "done": bool(ask.get("done")), "picked": str(ask.get("picked") or "")[:300],
            "groups": groups}


def save_messages(canvas_id: str, agent_id: str, messages: list[dict[str, Any]],
                  thread_id: str = "") -> int:
    """覆盖式保存当前线程（前端每次发完整列表）。thread_id 缺省用当前线程。"""
    if not canvas_id or not agent_id:
        return 0
    clean: list[dict[str, Any]] = []
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "")
        ask = _clean_ask(item)
        # 只有确认卡、没有正文的消息也要收：那张卡就是这一轮的全部内容
        if role not in ("user", "assistant") or (not content.strip() and not ask):
            continue
        row: dict[str, Any] = {"role": role, "content": content[:agent_store.MAX_CONTEXT_CHARS]}
        if ask:
            row["ask"] = ask
        # 富媒体聊天框需要在重开会话后仍能显示原图/原音频/原视频，所以额外存
        # 展示字段；content 仍是给模型读的那一份（带附件摘要），两者不互相覆盖。
        text = str(item.get("text") or "")
        if text.strip():
            row["text"] = text[:agent_store.MAX_CONTEXT_CHARS]
        attachments = item.get("attachments")
        if isinstance(attachments, list) and attachments:
            row["attachments"] = [
                {"name": str(a.get("name") or ""), "url": str(a.get("url") or ""),
                 "kind": str(a.get("kind") or ""), "size": int(a.get("size") or 0),
                 "comfy_name": str(a.get("comfy_name") or "")}
                for a in attachments[:12] if isinstance(a, dict)
            ]
        conclusion = str(item.get("conclusion") or "").strip()
        if conclusion:
            row["conclusion"] = conclusion[:2000]
        # `@` 引用（节点/素材）：正文里只留 `@名字`，id 必须另存 —— 刷新后接着聊，
        # 模型要能把「那个视频节点」还原成 node_id，否则上一轮的指代就丢了。
        refs = item.get("refs")
        if isinstance(refs, list) and refs:
            clean_refs = []
            for ref in refs[:12]:
                if not isinstance(ref, dict) or not str(ref.get("id") or "").strip():
                    continue
                keep = {}
                for key in ("kind", "id", "name", "token", "type", "assetKind", "url", "xy", "prompt"):
                    value = str(ref.get(key) or "")[:200]
                    if value:
                        keep[key] = value
                clean_refs.append(keep)
            if clean_refs:
                row["refs"] = clean_refs
        steps = item.get("steps")
        if isinstance(steps, list) and steps:
            row["steps"] = [
                {"tool": str(s.get("tool") or ""), "brief": str(s.get("brief") or "")[:300],
                 "status": str(s.get("status") or "")}
                for s in steps[:40] if isinstance(s, dict)
            ]
        clean.append(row)
    clean = clean[-MAX_MESSAGES:]

    def run(data: dict[str, Any]) -> int:
        key = key_of(canvas_id, agent_id)
        current = _touch(data, key)
        target = thread_id or current
        rows = _bucket(data, key)
        if target not in {str(r.get("id")) for r in rows}:
            target = current          # 线程被删了就落回当前这条，别把这一轮消息丢了
        for row in rows:
            if str(row.get("id")) != target:
                continue
            row["messages"] = clean
            row["updated_at"] = _now()
            # 用户自己改过名字就别覆盖；否则跟着第一条消息走
            if clean and str(row.get("title") or "") in ("", "新会话"):
                row["title"] = title_from(clean)
            return len(clean)
        return 0

    return agent_store.mutate(run)


def load_messages(canvas_id: str, agent_id: str, thread_id: str = "") -> list[dict[str, Any]]:
    if not canvas_id or not agent_id:
        return []
    data = agent_store.read()
    key = key_of(canvas_id, agent_id)
    rows = (data.get("threads") or {}).get(key) or []
    target = thread_id or str((data.get("current_threads") or {}).get(key) or "")
    for row in rows:
        if isinstance(row, dict) and str(row.get("id")) == target:
            return list(row.get("messages") or [])
    return []


def overview(max_groups: int = 20, per_group: int = 6) -> dict[str, Any]:
    """任务台左栏：跨画布的会话总览，按画布分组（一块画布 ≈ 一个项目）。

    为什么要跨画布：读者打开「任务台」时想的是「我最近在忙哪几摊事」，不是
    「这块画布上有几条对话」。按画布分组正好对应他们脑子里的项目，和
    WorkBuddy 左栏按项目分组是同一个信息结构（见 AGENTS.md 本轮记录）。

    两个克制的地方：
    - **空会话一律不进列表**：新建画布会顺手建一条空线程，全列出来就是一屏
      「新会话」，等于把列表变成噪音。当前画布的空会话由前端用 `/agents/state`
      里的 threads 补一行（见 canvas-agent.js 的 railGroups），数据层不掺和。
    - 每组只给前 `per_group` 条、总共 `max_groups` 组：侧栏是导航不是台账。
    """
    data = agent_store.read()
    threads = data.get("threads") or {}
    currents = data.get("current_threads") or {}
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for key, rows in threads.items():
        if not isinstance(rows, list):
            continue
        canvas_id, _, agent_id = str(key).partition("::")
        if not canvas_id or not agent_id:
            continue
        current = str(currents.get(key) or "")
        rows = [row for row in rows if isinstance(row, dict)]
        kept: list[dict[str, Any]] = []
        for row in rows:
            tid = str(row.get("id") or "")
            count = len([m for m in (row.get("messages") or []) if isinstance(m, dict)])
            if not count:
                continue
            kept.append({"id": tid, "title": str(row.get("title") or "新会话"),
                         "updated_at": int(row.get("updated_at") or 0),
                         "count": count, "current": tid == current})
        if not kept:
            continue
        kept.sort(key=lambda item: item["updated_at"], reverse=True)
        buckets[(canvas_id, agent_id)] = kept[:per_group]

    groups: list[dict[str, Any]] = []
    for (canvas_id, agent_id), items in buckets.items():
        groups.append({"canvas_id": canvas_id, "agent_id": agent_id,
                       "updated_at": max((item["updated_at"] for item in items), default=0),
                       "threads": items})
    groups.sort(key=lambda item: item["updated_at"], reverse=True)
    total = sum(len(group["threads"]) for group in groups)
    return {"groups": groups[:max_groups], "total": total}


def search(query: str, limit: int = 30) -> dict[str, Any]:
    """跨画布全文搜会话：给全局助手顶部的搜索框用。

    会话按 `canvas::agent` 分桶，单看某个画布的线程列表找不到"那句提示词
    是在哪次对话里说的"。这里把所有线程的消息正文与附件名一起扫，返回可点击
    定位的命中片段；命中文字带上下文，用户不用点进去才知道是不是那条。
    """
    q = " ".join(str(query or "").split()).lower()
    if not q:
        return {"query": "", "items": [], "total": 0}
    data = agent_store.read()
    threads = data.get("threads") or {}
    items: list[dict[str, Any]] = []
    for key, rows in threads.items():
        canvas_id, _, agent_id = str(key).partition("::")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            thread_id = str(row.get("id") or "")
            title = str(row.get("title") or "新会话")
            stamp = int(row.get("updated_at") or 0)
            for index, msg in enumerate(row.get("messages") or []):
                if not isinstance(msg, dict):
                    continue
                body = str(msg.get("text") or msg.get("content") or "")
                names = [str(a.get("name") or "") for a in (msg.get("attachments") or [])
                         if isinstance(a, dict)]
                hay = body + "\n" + " ".join(names)
                pos = hay.lower().find(q)
                if pos < 0:
                    continue
                start = max(0, pos - 42)
                end = min(len(hay), pos + len(q) + 78)
                snippet = ("…" if start else "") + hay[start:end].replace("\n", " ") \
                    + ("…" if end < len(hay) else "")
                items.append({"canvas_id": canvas_id, "agent_id": agent_id,
                              "thread_id": thread_id, "title": title,
                              "role": str(msg.get("role") or ""), "index": index,
                              "snippet": snippet, "updated_at": stamp})
    items.sort(key=lambda item: item["updated_at"], reverse=True)
    return {"query": str(query or ""), "items": items[:max(1, min(int(limit or 30), 100))],
            "total": len(items)}


def clear_all(canvas_id: str, agent_id: str = "") -> int:
    """删掉某画布（或某助手的）全部线程；旧 sessions 一并清掉。"""
    def run(data: dict[str, Any]) -> int:
        removed = 0
        threads = data.setdefault("threads", {})
        for key in [k for k in list(threads)
                    if str(k).startswith(str(canvas_id or "") + "::")
                    and (not agent_id or str(k).endswith("::" + str(agent_id)))]:
            removed += len(threads.pop(key) or [])
        currents = data.setdefault("current_threads", {})
        for key in [k for k in list(currents)
                    if str(k).startswith(str(canvas_id or "") + "::")
                    and (not agent_id or str(k).endswith("::" + str(agent_id)))]:
            currents.pop(key, None)
        sessions = data.setdefault("sessions", {})
        for key in [k for k in list(sessions)
                    if str(k).startswith(str(canvas_id or "") + "::")
                    and (not agent_id or str(k).endswith("::" + str(agent_id)))]:
            sessions.pop(key, None)
        return removed

    return agent_store.mutate(run)
