# -*- coding: utf-8 -*-
"""AI 助手 provider 适配层。

每个 provider 只负责一件事：把一个 agent 配置 + 一段用户输入，变成
**逐段的正文增量**（``chat_stream``），外加一个连通性自检（``probe``）。
上层（routes_agent）不认识 HTTP / JSONL / ACP 的区别——这是阶段 3/4 接
本地 CLI 与 ACP 时唯一的扩展点。

现有成员：
- ``openai_http``：OpenAI 兼容端点（DeepSeek / 通义 / 智谱 / Kimi / Ollama …）。
- ``codex_cli``：本机 Codex CLI（``codex exec --json``，不新增 npm 依赖）。
- ``workbuddy``：WorkBuddy 本地助理 OpenAPI。

约定：
- 失败一律抛 ``ProviderError``，message 直接回显给前端，必须写成人话。
- ``chat_stream`` 产出的就是最终要拼进 assistant 消息的正文，不要夹协议头。
"""
from __future__ import annotations

from typing import Any, AsyncIterator

from . import local_tools
from .openai_http import ProviderError, chat_stream, probe

PROVIDERS = {
    "openai-http": "openai_http",
    "openai_http": "openai_http",
    "codex-cli": "codex_cli",
    "codex_cli": "codex_cli",
    "workbuddy": "workbuddy",
}


def kind_of(agent: dict[str, Any]) -> str:
    kind = str(agent.get("type") or "openai-http").strip().lower()
    return PROVIDERS.get(kind, "")


def supports(agent: dict[str, Any]) -> bool:
    return bool(kind_of(agent))


async def stream(agent: dict[str, Any], message: str, history: list[dict[str, Any]] | None = None,
                 model: str = "", context: str = "",
                 permission: dict[str, Any] | None = None,
                 images: list[str] | None = None,
                 audios: list[str] | None = None) -> AsyncIterator[str]:
    kind = kind_of(agent)
    if not kind:
        raise ProviderError(f"未知的助手类型：{agent.get('type') or '(空)'}，支持 openai-http / codex-cli / workbuddy")
    if kind == "openai_http":
        async for chunk in openai_http_stream(
                agent, message, history, model, context, permission, images, audios):
            yield chunk
        return
    if kind == "codex_cli":
        async for chunk in local_tools.codex_stream(agent, message, history, model, context):
            yield chunk
        return
    if kind == "workbuddy":
        async for chunk in local_tools.workbuddy_stream(agent, message, history, model, context):
            yield chunk
        return
    raise ProviderError(f"助手类型 {kind} 还没有实现")


async def openai_http_stream(agent: dict[str, Any], message: str,
                             history: list[dict[str, Any]] | None = None,
                             model: str = "", context: str = "",
                             permission: dict[str, Any] | None = None,
                             images: list[str] | None = None,
                             audios: list[str] | None = None) -> AsyncIterator[str]:
    async for chunk in chat_stream(
            agent, message, history, model, context, permission, images, audios):
        yield chunk


async def test(agent: dict[str, Any], model: str = "") -> dict[str, Any]:
    kind = kind_of(agent)
    if not kind:
        return {"ok": False, "reason": f"未知的助手类型：{agent.get('type') or '(空)'}"}
    if kind in ("codex_cli", "workbuddy"):
        return await local_tools.probe(agent, model)
    return await probe(agent, model)


__all__ = ["ProviderError", "kind_of", "supports", "stream", "test"]
