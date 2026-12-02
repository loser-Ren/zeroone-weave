# -*- coding: utf-8 -*-
"""任务中心：所有执行渠道共用的一本任务账。

本机 ComfyUI、外部 API（含模型接入登记的云端厂商）走的是不同的执行路径，但**记录必须是同一套**：
同一张表、同一组状态值、同一份出入参结构。否则排一个「到底是本地慢还是对方慢」的问题，
要开三个地方对照着看。

三条接口：
  GET  /api/task-center/tasks           列表（关键词 / 状态 / 来源 / 时间范围 + 汇总）
  GET  /api/task-center/tasks/{id}      详情（入参含最终 workflow、出参、审计报文、状态流水）
  POST /api/task-center/tasks/{id}/retry 按记录再跑一次（本地走快照、远端重发入参）

模型显示名在路由层解析：`tasks` 只管任务本身，不该反过来依赖模型目录。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from . import gen_catalog, tasks

router = APIRouter()


def _label_of(model_id: str) -> str:
    """model_id → 看得懂的名字（`v-13` 这种内部 id 对排错没帮助）。"""
    if not model_id:
        return ""
    try:
        model = gen_catalog.model(model_id)
    except Exception:  # noqa: BLE001 - 目录读不到就退回 model_id，不该让列表 500
        return ""
    return str((model or {}).get("label") or "")


@router.get("/api/task-center/tasks")
def list_tasks(q: str = "", status: str = "", source: str = "",
               since: float = 0, until: float = 0, limit: int = 20, offset: int = 0):
    data = tasks.search(q=q, status=status, source=source, since=since, until=until,
                        limit=limit, offset=offset)
    for row in data["items"]:
        label = _label_of(str(row.get("model_id") or ""))
        if label:
            row["name"] = label
    return data


@router.get("/api/task-center/tasks/{task_id}")
def task_detail(task_id: str):
    data = tasks.detail(task_id)
    if not data:
        raise HTTPException(status_code=404, detail="任务不存在，可能服务已重启或记录已过期")
    label = _label_of(str((data.get("row") or {}).get("model_id") or ""))
    if label:
        data["row"]["name"] = label
    return data


@router.post("/api/task-center/tasks/{task_id}/retry")
def task_retry(task_id: str):
    try:
        return tasks.resubmit(task_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
