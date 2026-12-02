# -*- coding: utf-8 -*-
"""导入任务路由：提交、查进度、列表、删记录。

为什么不在浏览器里循环导入：刷新/关页会中断，用户不知道导入到哪一步。
所以统一提交为服务端任务（`data/imports/<job_id>.json`），进度可轮询、刷新不丢。
"""
from __future__ import annotations

import json
import uuid
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from . import config, imports, transfer

router = APIRouter()


@router.post("/api/imports")
async def start_import(files: list[UploadFile] = File(default=[]),
                       file: Optional[UploadFile] = File(default=None),
                       project: str = Form(""), project_mode: str = Form("keep")):
    """支持两种输入：一个 .zip 全量包，或一个/多个 .json 画布。

    project / project_mode 控制导入后的项目归属：keep 保留包内分组、
    target 强制挂到指定项目、clear 全部不分组。
    """
    incoming = [item for item in (files or []) if item is not None]
    if file is not None:
        incoming.append(file)
    if not incoming:
        raise HTTPException(status_code=400, detail="没有收到文件")
    mode, target_project = transfer.parse_import_scope(project, project_mode)

    zips = [item for item in incoming if str(item.filename or "").lower().endswith(".zip")]
    if zips:
        if len(incoming) > 1:
            raise HTTPException(status_code=400, detail="全量包一次只能上传一个，请分批导入")
        source = zips[0]
        config.IMPORT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        target = config.IMPORT_UPLOAD_DIR / f"{uuid.uuid4().hex[:16]}.zip"
        try:
            with open(target, "wb") as handle:
                while True:
                    chunk = await source.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return {"job": imports.submit_package(target, source.filename or target.name,
                                              project=target_project, project_mode=mode)}

    entries: list[tuple[str, Optional[dict]]] = []
    for item in incoming:
        name = item.filename or "canvas.json"
        if not name.lower().endswith(".json"):
            raise HTTPException(status_code=400, detail=f"不支持的文件类型：{name}")
        raw = await item.read()
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except Exception:  # noqa: BLE001 - 单条解析失败按单条失败上报，不整体 500
            payload = None
        entries.append((name, payload))
    return {"job": imports.submit_json(entries, project=target_project, project_mode=mode)}


@router.get("/api/imports/active")
async def active_imports():
    return {"jobs": imports.list_jobs(active_only=True, limit=20)}


@router.get("/api/imports")
async def list_imports(active: bool = False, limit: int = 50, items: bool = True):
    return {"jobs": imports.list_jobs(active_only=active, limit=limit, include_items=items)}


@router.get("/api/imports/{job_id}")
async def get_import_job(job_id: str):
    job = imports.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="导入记录不存在")
    return {"job": job}


@router.delete("/api/imports/{job_id}")
async def delete_import_job(job_id: str):
    if not imports.remove(job_id):
        raise HTTPException(status_code=404, detail="导入记录不存在")
    return {"ok": True}
