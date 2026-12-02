# -*- coding: utf-8 -*-
"""应用工厂的 HTTP 门面：preview（草稿）与 publish（落盘）。

只做两件事：取 body、把领域异常翻成 400。分类 / 反推 / 落盘都在
`app_studio`（ComfyUI 复用 `workflow_import`，外接 API 复用 `external_api`）。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from . import app_schema, app_studio, external_api, plugin_roots, workflow_import

router = APIRouter()

ERRORS = (app_studio.StudioError, workflow_import.ImportFailure,
          external_api.ExternalError, app_schema.SchemaError,
          plugin_roots.RootError)


def _detail(exc: Exception) -> str:
    text = str(exc).strip()
    return text or "请求不合法"


@router.post("/api/apps/studio/preview")
def studio_preview(payload: dict = Body(default={})):
    """契约草稿：不落盘、不登记，工厂第②步用。"""
    try:
        return app_studio.preview(payload.get("source"), payload)
    except ERRORS as exc:
        raise HTTPException(status_code=400, detail=_detail(exc))


@router.post("/api/apps/studio/publish")
def studio_publish(payload: dict = Body(default={})):
    """发布成 AI 应用：ComfyUI 走导入，外接 API 写 extra 补丁。

    发布前先确认执行根插件可用（没插件不许建应用），发布后把 ComfyUI 应用
    挂到这个根下；外接 API 不落统一目录，跳过挂载。
    """
    try:
        root = plugin_roots.require_root(payload.get("root"))
        out = app_studio.publish(payload.get("source"), payload)
        mid = str(out.get("model_id") or "")
        if mid and str(out.get("source") or "") != "external":
            plugin_roots.attach_root(root, mid)
            out[plugin_roots.ROOT_FIELD] = root
        return out
    except ERRORS as exc:
        raise HTTPException(status_code=400, detail=_detail(exc))
