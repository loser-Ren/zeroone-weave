# -*- coding: utf-8 -*-
"""插件根与执行池的 HTTP 门面。

关系：插件（根）→ 它派生的 AI 应用 → 任务按根插件的执行池分流到多个 URL / 多台
ComfyUI 进程。所有路径都是普通 ``def``（AGENTS R7），领域异常统一 400 + 中文原因。

静态路径 ``/migrate`` 必须写在 ``/{pid}`` 之前，否则会被当成 pid。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from . import exec_pool, plugin_roots

router = APIRouter()
ERRORS = (plugin_roots.RootError, exec_pool.ExecPoolError)


def _bad(exc: Exception) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


# ------------------------------- 静态路径 -------------------------------

@router.get("/api/plugin-roots")
def list_roots():
    """根插件总览：能不能建应用、下面挂了几个应用、执行池现状。"""
    return plugin_roots.roots()


@router.post("/api/plugin-roots/migrate")
def migrate_roots():
    """把历史遗留的无根应用挂到内置执行端；幂等，只补字段不删数据。"""
    return plugin_roots.migrate()


# ------------------------------- 应用（插件派生） -------------------------------

@router.get("/api/plugin-roots/{pid}/apps")
def root_apps(pid: str):
    try:
        return plugin_roots.apps_of(pid)
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/plugin-roots/{pid}/apps")
def create_root_app(pid: str, payload: dict = Body(default={})):
    """在指定插件下创建 AI 应用：先有插件，才有应用。"""
    try:
        return plugin_roots.create_app(pid, payload)
    except ERRORS as exc:
        _bad(exc)


# ------------------------------- 执行池配置 -------------------------------

@router.get("/api/plugin-roots/{pid}/execution")
def get_execution(pid: str):
    try:
        plugin_roots.ensure_root(pid)
        return exec_pool.public(pid)
    except ERRORS as exc:
        _bad(exc)


@router.put("/api/plugin-roots/{pid}/execution")
def put_execution(pid: str, payload: dict = Body(default={})):
    """保存插件自己的执行契约：多 URL、并发、线程上限、调度策略、四档超时。"""
    try:
        plugin_roots.ensure_root(pid)
        raw = payload.get("execution") if "execution" in payload else payload
        return {"ok": True, **exec_pool.save(pid, raw)}
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/plugin-roots/{pid}/execution/reset")
def reset_execution(pid: str):
    """回到单 URL 串行（行为等同改造前），不删插件、不删应用。"""
    try:
        plugin_roots.ensure_root(pid)
        return {"ok": True, **exec_pool.reset(pid)}
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/plugin-roots/{pid}/execution/check")
def check_execution(pid: str):
    """逐个端点打 /system_stats：哪台在线、哪台掉线一眼看到。"""
    try:
        plugin_roots.ensure_root(pid)
        return exec_pool.check_endpoints(pid)
    except ERRORS as exc:
        _bad(exc)


@router.get("/api/plugin-roots/{pid}/execution/stats")
def execution_stats(pid: str):
    """运行态：插件总闸门与各端点的 running / waiting / 累计完成数。"""
    try:
        plugin_roots.ensure_root(pid)
        pool = exec_pool.pool_for(pid)
        return {"ok": True, "pid": pid,
                "stats": pool.stats() if pool else None,
                "note": "未启用执行池（单 URL 串行）" if pool is None else ""}
    except ERRORS as exc:
        _bad(exc)
