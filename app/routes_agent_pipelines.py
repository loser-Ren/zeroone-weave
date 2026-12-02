# -*- coding: utf-8 -*-
"""AI 流程配置的读写口。校验与落盘都在 `agent_pipelines`，这里只做 HTTP 转换。

路径设计：固定段（`defaults` / `skills` / `reset`）全部注册在 `{pipeline_id}`
之前——FastAPI 按注册顺序匹配，反了会把 `defaults` 当成一个流程 id。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from . import agent_pipelines as store

router = APIRouter(tags=["agents"])


def _bad(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/api/agents/pipelines")
def list_pipelines():
    """整份配置：默认项 + 技能 + 流程（每步带解析后的引擎）+ 可选引擎目录。"""
    return store.public()


@router.put("/api/agents/pipelines/defaults")
def put_defaults(payload: dict = Body(default={})):
    try:
        return {"ok": True, "defaults": store.set_defaults(payload)}
    except ValueError as exc:
        raise _bad(exc) from exc


@router.post("/api/agents/pipelines/reset")
def reset_pipelines():
    store.reset()
    return {"ok": True, **store.public()}


@router.put("/api/agents/pipelines/skills")
def put_skill(payload: dict = Body(default={})):
    try:
        return {"ok": True, "skill": store.upsert_skill(payload)}
    except ValueError as exc:
        raise _bad(exc) from exc


@router.delete("/api/agents/pipelines/skills")
def drop_skill(skill_id: str = Query("")):
    removed = store.remove_skill(skill_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"找不到技能 {skill_id}")
    return {"ok": True, "removed": removed}


@router.put("/api/agents/pipelines")
def put_pipeline(payload: dict = Body(default={})):
    try:
        pipe = store.upsert_pipeline(payload)
    except ValueError as exc:
        raise _bad(exc) from exc
    return {"ok": True, "pipeline": pipe}


@router.delete("/api/agents/pipelines")
def drop_pipeline(pipeline_id: str = Query("")):
    removed = store.remove_pipeline(pipeline_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"找不到流程 {pipeline_id}")
    return {"ok": True, "removed": removed}
