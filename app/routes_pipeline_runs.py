# -*- coding: utf-8 -*-
"""流水线执行的口。状态机与落盘都在 `pipeline_runs`，这里只做 HTTP 转换。

路径顺序有讲究：`/runners` 必须注册在 `{run_id}` 之前 —— FastAPI 按声明顺序
匹配，反过来 `runners` 会被当成一个 run id 去吃。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from . import pipeline_runs as store

router = APIRouter(tags=["agents"])


def _fail(exc: store.PipelineError) -> HTTPException:
    return HTTPException(status_code=getattr(exc, "status", 400), detail=str(exc))


@router.get("/api/pipeline-runs/runners")
def list_runners():
    """这台机器上已接执行器的能力。前端据此把「点了会失败」的按钮先标出来。"""
    return {"kinds": store.registered_kinds(),
            "labels": store.KIND_LABEL,
            "states": {"run": list(store.RUN_STATES), "step": list(store.STEP_STATES)}}


@router.get("/api/pipeline-runs")
@router.get("/api/pipeline-runs/")
def list_runs(canvas_id: str = Query(""), limit: int = Query(30)):
    return {"runs": store.list_runs(canvas_id, limit)}


@router.post("/api/pipeline-runs")
def create_run(payload: dict = Body(default={})):
    try:
        run = store.create(str(payload.get("pipeline_id") or ""),
                           str(payload.get("canvas_id") or ""),
                           payload.get("gates"),
                           str(payload.get("source") or ""))
    except store.PipelineError as exc:
        raise _fail(exc) from exc
    return {"ok": True, "run": store.detail(run["id"])}


@router.get("/api/pipeline-runs/{run_id}")
def get_run(run_id: str):
    try:
        return store.detail(run_id)
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.get("/api/pipeline-runs/{run_id}/trace")
def read_trace(run_id: str, offset: int = Query(0, ge=0),
               wait: float = Query(0.0, ge=0, le=5)):
    """过程流增量读：给偏移、拿新行 + 面板视图。

    `wait` 是长轮询秒数：面板在「跑着但暂时没新内容」时挂着等，
    有新行或状态变了立刻返回，不用把轮询间隔压到 200ms 去打接口。
    响应里同时带 `run`（面板视图），所以一次请求就把「过程 + 进度」都更新了。
    """
    try:
        chunk = store.trace_read(run_id, offset, wait)
        run = store.load(run_id)
    except store.PipelineError as exc:
        raise _fail(exc) from exc
    return {"ok": True, "offset": chunk["offset"], "rows": chunk["rows"],
            "run": store.panel(run), "changed": chunk["changed"]}


@router.get("/api/pipeline-runs/{run_id}/step/{step_id}")
def get_product(run_id: str, step_id: str):
    """某一步的完整产物。面板点开某一步时才取，不参与轮询。"""
    try:
        return store.product(run_id, step_id)
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.post("/api/pipeline-runs/{run_id}/start")
def start_run(run_id: str, payload: dict = Body(default={})):
    try:
        return {"ok": True, "run": store.start(
            run_id,
            from_step=str(payload.get("from_step") or ""),
            only_step=str(payload.get("only_step") or ""),
            stop_after=str(payload.get("stop_after") or ""))}
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.post("/api/pipeline-runs/{run_id}/resume")
def resume_run(run_id: str):
    try:
        return {"ok": True, "run": store.resume(run_id)}
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.post("/api/pipeline-runs/{run_id}/confirm")
def confirm_step(run_id: str, payload: dict = Body(default={})):
    try:
        return {"ok": True, "run": store.confirm(
            run_id,
            str(payload.get("step_id") or ""),
            payload.get("edits"),
            str(payload.get("action") or "approve"),
            bool(payload.get("auto_resume", True)))}
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.post("/api/pipeline-runs/{run_id}/pause")
def pause_run(run_id: str):
    try:
        return {"ok": True, "run": store.pause(run_id)}
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.post("/api/pipeline-runs/{run_id}/cancel")
def cancel_run(run_id: str):
    try:
        return {"ok": True, "run": store.cancel(run_id)}
    except store.PipelineError as exc:
        raise _fail(exc) from exc


@router.delete("/api/pipeline-runs/{run_id}")
def drop_run(run_id: str):
    try:
        removed = store.delete(run_id)
    except store.PipelineError as exc:
        raise _fail(exc) from exc
    if not removed:
        raise HTTPException(status_code=404, detail=f"没有这个 run：{run_id}")
    return {"ok": True, "removed": run_id}
