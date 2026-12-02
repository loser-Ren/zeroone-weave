# -*- coding: utf-8 -*-
"""本地工具型 AI 助手 provider：Codex CLI 与 WorkBuddy OpenAPI。

设计取舍：
- Codex 不走 npm 依赖，只发现本机已安装的 CLI；当前助手会话仍由本项目落盘。
- WorkBuddy 走官方 localassistant OpenAPI；Access Token 复用现有 Key 存储，不回显。
- 两个 provider 都收敛为 ``chat_stream`` 的文本增量，上层 SSE / 前端不用分叉。
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from .. import agent_store, config
from .openai_http import ProviderError

CONNECT_TIMEOUT = 10.0
WORKBUDDY_READ_TIMEOUT = 8.0
WORKBUDDY_MAX_WAIT = 180.0
CODEX_TIMEOUT = 240.0
_SAFE_URL = re.compile(r"^https?://", re.I)


def kind_of(agent: dict[str, Any]) -> str:
    return str(agent.get("type") or "").strip().lower()


def _base_url(agent: dict[str, Any], default: str = "") -> str:
    url = str(agent.get("base_url") or default).strip().rstrip("/")
    if url and not _SAFE_URL.match(url):
        raise ProviderError("服务地址要以 http:// 或 https:// 开头")
    return url


def _token(agent: dict[str, Any]) -> str:
    token = str(agent.get("_key") or "").strip()
    if not token:
        raise ProviderError("还没有设置 Access Token（在管理界面填，Token 只存服务端）")
    return token


def _text(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(str(item or "") for item in value).strip()
    return str(value or "").strip()


def _prompt(agent: dict[str, Any], message: str,
            history: list[dict[str, Any]] | None = None, context: str = "") -> str:
    role = str(agent.get("system_prompt") or "").strip() or agent_store.DEFAULT_SYSTEM_PROMPT
    chunks = [role]
    if context:
        chunks.append("【当前画布上下文】\n" + context)
    for item in (history or [])[-12:]:
        role_name = str(item.get("role") or "").strip()
        content = str(item.get("content") or "").strip()
        if role_name in ("user", "assistant") and content:
            chunks.append(("用户" if role_name == "user" else "助手") + "：" + content)
    chunks.append("用户：" + str(message).strip())
    return "\n\n".join(chunks)


def _headers(agent: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": "Bearer " + _token(agent), "Accept": "application/json"}


async def _workbuddy_request(agent: dict[str, Any], method: str, path: str,
                             payload: Any = None) -> dict[str, Any]:
    url = _base_url(agent, "https://www.workbuddy.cn") + path
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(
                CONNECT_TIMEOUT, read=WORKBUDDY_READ_TIMEOUT), trust_env=True) as client:
            if method.upper() == "POST":
                response = await client.post(url, json=payload, headers={
                    **_headers(agent), "Content-Type": "application/json"})
            else:
                response = await client.get(url, headers=_headers(agent))
    except httpx.TimeoutException:
        raise ProviderError("WorkBuddy 连接超时，请确认桌面端在线") from None
    except httpx.HTTPError as exc:
        raise ProviderError(f"WorkBuddy 请求失败：{type(exc).__name__}") from None
    if response.status_code >= 400:
        raise ProviderError(f"WorkBuddy 返回 HTTP {response.status_code}：{response.text[:180]}")
    try:
        body = response.json()
    except ValueError:
        raise ProviderError("WorkBuddy 返回的不是 JSON") from None
    if not isinstance(body, dict):
        raise ProviderError("WorkBuddy 返回格式不正确")
    if body.get("code") not in (0, "0"):
        raise ProviderError(str(body.get("msg") or "WorkBuddy 返回失败"))
    return body


async def workbuddy_status(agent: dict[str, Any]) -> dict[str, Any]:
    body = await _workbuddy_request(agent, "GET", "/openapi/v2/localassistant")
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    return {"ok": True, "online": bool(data.get("online"))}


async def workbuddy_stream(agent: dict[str, Any], message: str,
                           history: list[dict[str, Any]] | None = None,
                           model: str = "", context: str = "") -> AsyncIterator[str]:
    body = await _workbuddy_request(agent, "POST", "/openapi/v2/localassistant/message", {
        "content": _prompt(agent, message, history, context), "msg_type": "text",
    })
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    message_id = str(data.get("message_id") or "").strip()
    if not message_id:
        raise ProviderError("WorkBuddy 没有返回 message_id")

    deadline = time.monotonic() + WORKBUDDY_MAX_WAIT
    while time.monotonic() < deadline:
        await asyncio.sleep(1.5)
        poll = await _workbuddy_request(
            agent, "GET", "/openapi/v2/localassistant/message?message_id=" + message_id)
        rows = (poll.get("data") or {}).get("messages") if isinstance(poll.get("data"), dict) else []
        replies = [row for row in (rows or []) if isinstance(row, dict)
                   and row.get("role") == "assistant"]
        if not replies:
            continue
        text = "\n".join(filter(None, (_text(row.get("content")) for row in replies)))
        if text:
            yield text
            return
    raise ProviderError("WorkBuddy 回复等待超时（180 秒），请到桌面端确认任务状态")


def _codex_exe() -> str:
    # Windows npm shim 是 .cmd，直接用 asyncio 拉起不可靠；官方包附带 codex.exe。
    exe = shutil.which("codex.exe") or shutil.which("codex")
    if not exe:
        raise ProviderError("没有找到本机 Codex CLI；请先安装并登录 Codex")
    return exe


def _codex_cwd(agent: dict[str, Any]) -> Path:
    raw = str(agent.get("base_url") or "").strip()
    if not raw:
        return config.ROOT
    path = Path(raw).expanduser()
    try:
        path = path.resolve()
    except OSError as exc:
        raise ProviderError("Codex 工作目录不合法") from exc
    if not path.is_dir():
        raise ProviderError(f"Codex 工作目录不存在：{path}")
    return path


def codex_command(agent: dict[str, Any], prompt: str, model: str = "") -> list[str]:
    caps = agent.get("capabilities") or {}
    sandbox = "workspace-write" if caps.get("write") else "read-only"
    command = [_codex_exe(), "exec", "--json", "--ephemeral", "--skip-git-repo-check",
               "--sandbox", sandbox, "--color", "never", "-C", str(_codex_cwd(agent))]
    wanted = str(model or "").strip()
    if wanted:
        command.extend(["-m", wanted])
    command.append(_prompt(agent, prompt))
    return command


async def codex_stream(agent: dict[str, Any], message: str,
                       history: list[dict[str, Any]] | None = None,
                       model: str = "", context: str = "") -> AsyncIterator[str]:
    command = codex_command(agent, message, model)
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        raise ProviderError(f"无法启动 Codex CLI：{exc}") from None

    text = ""
    errors: list[str] = []
    deadline = time.monotonic() + CODEX_TIMEOUT
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                raise ProviderError("Codex 执行超时（240 秒）")
            line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
            if not line:
                break
            raw = line.decode("utf-8", "ignore").strip()
            if not raw.startswith("{"):
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            item = event.get("item") if isinstance(event.get("item"), dict) else {}
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                text = _text(item.get("text"))
            elif event.get("type") == "item.completed" and item.get("type") == "error":
                detail = _text(item.get("message"))
                if detail:
                    errors.append(detail)
            elif event.get("type") in ("error", "turn.failed"):
                detail = _text(event.get("message") or event.get("error"))
                if detail:
                    errors.append(detail)
            if event.get("type") == "turn.completed":
                # Codex CLI 收尾时可能还在等插件 / MCP 清理；正文已完成就不等进程退出。
                process.kill()
                await process.wait()
                break
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.wait()
        raise ProviderError("Codex 执行超时（240 秒）") from exc
    except ProviderError:
        await process.wait()
        raise

    if not text.strip() and errors:
        raise ProviderError("Codex 返回错误：" + "；".join(errors[:3]))
    if not text.strip():
        stderr = (await process.stderr.read() if process.stderr else b"").decode("utf-8", "ignore")
        raise ProviderError("Codex 没有返回回复：" + stderr.strip()[:240])
    # Codex exec 一次返回完整 item；切成小块可复用现有打字机渲染。
    step = max(24, len(text) // 40)
    for start in range(0, len(text), step):
        yield text[start:start + step]
        await asyncio.sleep(0)


async def probe(agent: dict[str, Any], model: str = "") -> dict[str, Any]:
    started = time.time()
    kind = kind_of(agent)
    try:
        if kind == "workbuddy":
            result = await workbuddy_status(agent)
            return {"ok": True, "latency_": int((time.time() - started) * 1000),
                    "model": "", "preview": "桌面端在线" if result.get("online") else "桌面端离线"}
        chunks = []
        async for chunk in codex_stream(agent, "请只回复两个字：正常", [], model, ""):
            chunks.append(chunk)
        return {"ok": True, "latency_": int((time.time() - started) * 1000),
                "model": str(model or "默认"), "preview": "".join(chunks)[:40]}
    except ProviderError as exc:
        return {"ok": False, "reason": str(exc), "latency_": int((time.time() - started) * 1000)}


__all__ = ["probe", "workbuddy_status", "workbuddy_stream", "codex_command", "codex_stream"]
