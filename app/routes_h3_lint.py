# -*- coding: utf-8 -*-
"""提示稿机检接口：把 H1–H36 暴露给画布、助手与命令行。

为什么是一个独立接口而不是塞进 `/api/prompt-tasks`
-------------------------------------------------
`prompt-tasks` 是「让模型改写一句话」，吃的是 provider 与应用凭据，会花钱、
会超时、有并发；机检是「对已有文本做确定性判定」，纯本地正则、零成本、毫秒级。
两者混在一个接口里，前端要为一个不需要等待的动作准备加载态与超时提示，
模型侧也会误以为改完就算完事——真正该做的是改完必检。

约定
----
- 输入 `text` 必填，`duration` 缺省不校验时长相关规则（H2/H3 会跳过），
  `aspect` 缺省按正文里出现的画幅判。
- 多段合稿自动切段并跑跨段图槽一致性，不需要调用方先拆。
- 失败返回 400 + 中文原因（空稿、超长、画幅写法不认识），不返回 500。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import h3_lint

router = APIRouter(tags=["h3-lint"])

MAX_TEXT = 200_000        # 一份稿子上限；超过这个量级说明传错了（整份画布 JSON）
KNOWN_ASPECTS = {"9:16", "16:9", "1:1", "4:3", "3:4", "21:9"}


def _aspect(value: Any) -> str:
    text = str(value or "").strip().replace("：", ":").replace("x", ":").replace("X", ":")
    if not text:
        return ""
    if text not in KNOWN_ASPECTS:
        raise HTTPException(
            status_code=400,
            detail=f"画幅 {text} 不认识，只接受 " + " / ".join(sorted(KNOWN_ASPECTS)),
        )
    return text


@router.post("/api/h3/lint")
def lint(payload: dict = Body(...)):
    """跑一遍机检。`ok=false` 表示有 FAIL，稿子不该直接投生成。"""
    text = str(payload.get("text") or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="稿子是空的，没有可检查的内容")
    if len(text) > MAX_TEXT:
        raise HTTPException(
            status_code=400,
            detail=f"稿子超过 {MAX_TEXT} 字符，机检只处理单条/单份合稿，请先拆段",
        )

    duration = payload.get("duration")
    if duration in (None, ""):
        duration = None
    else:
        try:
            duration = float(duration)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="duration 必须是秒数")
        if not 4 <= duration <= 15:
            # 4-15s 是 H3 单段的硬边界；超出这个范围的稿子再检也没意义
            raise HTTPException(
                status_code=400,
                detail=f"段时长 {duration:g}s 超出 H3 单段 4–15 秒的范围",
            )

    try:
        return h3_lint.lint_text(
            text, duration=duration, aspect=_aspect(payload.get("aspect")) or None,
            whole=bool(payload.get("whole")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
