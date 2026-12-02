# -*- coding: utf-8 -*-
"""AI 应用工厂：把 ComfyUI 工作流 / 外接 API 模板统一成一条「预览 → 发布」链。

设计口径（v2.2）
----------------
- **契约唯一真相**：三态在 `workflow_spec`（locked/standard/custom），出入参在
  `app_schema`；本模块只编排，不新增字段、不重造执行器。
- **ComfyUI 侧已完整**：节点分类 / 三态建议 / 导入自动适配面板分别在
  `param_studio`、`workflow_probe`、`workflow_spec`；这里只调用
  `workflow_import.import_workflow`，不再复制一份分类表。
- **外接 API 侧只缺契约**：模板扫描在 `api_studio`，结果映射与轮询在
  `external_api` + `tasks_external`（已实装，不动）。
- **落点**：`config.GEN_CATALOG_FILE`（extra 覆盖层），tmp + os.replace（R2）。

归属唯一：带 `owner_appid` 的条目属于插件，工厂拒绝改写（插件应用走
`apps.import` 那条链）。
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from . import api_studio, app_schema, config, external_api, gen_catalog, workflow_import

SOURCES = ("comfy", "external")
OPEN_BUDGET = 8
KINDS = ("image", "video", "audio")
PATCH_KEYS = ("app", "params", "purpose", "inputs")
OWNER_KEY = "owner_appid"


class StudioError(ValueError):
    """工厂请求不合法；文案直接给到向导界面。"""


# ------------------------------------------------------------------ 入口

def preview(source: str, payload: dict) -> dict:
    """产出契约草稿（不落盘）：工厂第②步用。"""
    kind = _source(source)
    return _preview_external(payload) if kind == "external" else _preview_comfy(payload)


def publish(source: str, payload: dict) -> dict:
    """落盘并登记：工厂第③步用。"""
    kind = _source(source)
    return _publish_external(payload) if kind == "external" else _publish_comfy(payload)


def _source(source: Any) -> str:
    text = str(source or "").strip().lower()
    if text not in SOURCES:
        raise StudioError("source 只能是 %s" % " / ".join(SOURCES))
    return text


# ------------------------------------------------------------------ ComfyUI

def _preview_comfy(payload: dict) -> dict:
    """复用既有反推：parse_document → build_contract → parameter_decls。"""
    workflow, notes = workflow_import.parse_document(payload.get("workflow"))
    title = str(payload.get("title") or payload.get("name") or "预览").strip()
    slug = workflow_import.slug_of(str(payload.get("name") or title))
    cfg, more = workflow_import.build_contract(
        workflow, slug, title, str(payload.get("profile") or ""))
    entry = workflow_import.catalog_entry(
        workflow_import.MODEL_PREFIX + slug, slug, title, cfg)
    params = entry.get("params") or {}
    return {
        "ok": True, "source": "comfy", "title": title,
        "output_kind": _output_kind(entry),
        "params": params,
        "slots": entry.get("inputs") or {},
        "stats": {"open": len(params), "limit": OPEN_BUDGET,
                  "standard": len(cfg.get("standard") or []),
                  "custom": len(cfg.get("custom") or []),
                  "fixed": len(cfg.get("locked") or [])},
        "budget": _budget(params),
        "notes": notes + more,
        "contract": cfg,
    }


def _publish_comfy(payload: dict) -> dict:
    """发布 = 导入（默认开自动适配面板）+ 补 app 契约。

    不给 `catalog_patch.params`：导入反推的声明比 app_schema 的通用控件准确，
    用通用控件覆盖会把真实默认值冲掉（画布按模板默认跑才是对的）。
    """
    workflow = payload.get("workflow")
    if not workflow:
        raise StudioError("缺少 workflow：把 ComfyUI 导出的 JSON 贴进来")
    # 先算最终 id 再拒：import_workflow 会落盘，覆盖之后再拒绝就等于已经改了插件应用
    _reject_owner(_comfy_final_id(payload))
    result = workflow_import.import_workflow(
        workflow,
        model_id=str(payload.get("model_id") or ""),
        name=str(payload.get("name") or ""),
        title=str(payload.get("title") or ""),
        profile=str(payload.get("profile") or ""),
        overwrite=bool(payload.get("overwrite")),
        tags=payload.get("tags"),
        description=str(payload.get("description") or ""),
        cover=str(payload.get("cover") or ""),
        auto_design=bool(payload.get("auto_design", True)),
    )
    entry = result.get("model") or {}
    model_id = str(entry.get("id") or "")
    if not model_id:
        raise StudioError("导入没有返回 model_id，无法继续发布")
    app = _app_contract(_output_kind(entry), payload.get("app"))
    if app:
        patch_extra(model_id, {"app": app})
    if payload.get("purpose"):
        patch_extra(model_id, {"purpose": str(payload.get("purpose"))[:20]})
    return {"ok": True, "source": "comfy", "model_id": model_id,
            "label": entry.get("label") or model_id,
            "app": app, "params": sorted((entry.get("params") or {}).keys()),
            "notes": result.get("notes") or [], "auto": result.get("auto")}


# ------------------------------------------------------------------ 外接 API

def _comfy_final_id(payload: dict) -> str:
    """与 import_workflow 的命名规则保持一致，用于「落盘前」判归属。"""
    raw = str(payload.get("model_id") or "").strip()
    if raw.startswith(workflow_import.MODEL_PREFIX):
        raw = raw[len(workflow_import.MODEL_PREFIX):]
    label = raw or str(payload.get("title") or payload.get("name") or "app")
    return workflow_import.MODEL_PREFIX + workflow_import.ascii_slug(label)


def _preview_external(payload: dict) -> dict:
    model_id, model = _external_model(payload)
    body = payload.get("body")
    if not isinstance(body, dict):
        body = model.get("request") if isinstance(model.get("request"), dict) else {}
    draft = api_studio.scan(body, payload.get("examples") or {})
    kind = _external_kind(model)
    return {
        "ok": True, "source": "external", "model_id": model_id,
        "label": str(model.get("label") or model_id),
        "output_kind": kind,
        "params": draft["params"],
        "slots": draft["slots"],
        "standard": draft["standard"],
        "unknown": draft["unknown"],
        "app": _app_contract(kind, payload.get("app")),
        "budget": _budget(draft["params"]),
        # 用示例值/默认值干跑一遍渲染：向导里直接展示「将发送的请求体」，不发真请求
        "body_preview": api_studio.render_body(body, _sample_ctx(draft)),
        "response": model.get("response") if isinstance(model.get("response"), dict) else {},
        "notes": [("模板里的 %s 不是已知占位符，发布时会被原样忽略" % path)
                  for path in draft["unknown"]],
    }


def _sample_ctx(draft: dict) -> dict:
    params = {}
    for name, decl in (draft.get("params") or {}).items():
        params[name] = decl.get("default")
        if params[name] is None:
            params[name] = "<%s>" % name
    return {"prompt": "（示例提示词）", "params": params,
            "refs": {"images": ["sample.png"], "videos": [], "audios": []},
            "task_id": "<task_id>"}


def _publish_external(payload: dict) -> dict:
    model_id, model = _external_model(payload)
    _reject_owner(model_id)
    body = payload.get("body")
    if not isinstance(body, dict):
        body = model.get("request") if isinstance(model.get("request"), dict) else {}
    draft = api_studio.scan(body, payload.get("examples") or {})
    given = payload.get("params")
    params = dict(draft["params"])
    if isinstance(given, dict):
        params.update({str(k): v for k, v in given.items() if isinstance(v, dict)})
    kind = str(payload.get("output_kind") or _external_kind(model))
    app = _app_contract(kind, payload.get("app"))
    if not app and not params:
        raise StudioError("这个模型既没有可渲染参数，也不是 image/video/audio 产物，"
                          "先补 request 模板里的 {{params.*}} 占位符")
    patch: dict[str, Any] = {"params": params}
    if app:
        patch["app"] = app
        # app 声明里带的控件补空位（同名以模板扫描/设计结果为准，别冲掉真实默认值）
        for name, decl in (app_schema.catalog_patch(app).get("params") or {}).items():
            params.setdefault(name, decl)
    if payload.get("purpose"):
        patch["purpose"] = str(payload.get("purpose"))[:20]
    patch_extra(model_id, patch)
    return {"ok": True, "source": "external", "model_id": model_id,
            "label": str(model.get("label") or model_id),
            "app": app, "params": sorted(params.keys()),
            "slots": draft["slots"], "notes": []}


def _external_model(payload: dict) -> tuple[str, dict]:
    model_id = str(payload.get("model_id") or "").strip()
    if not model_id:
        raise StudioError("缺少 model_id：先在「外部 API 模型」里登记一个模型")
    model = external_api.model_of(model_id)
    if not model:
        raise StudioError("外部模型 %s 未注册" % model_id)
    return model_id, model


def _external_kind(model: dict) -> str:
    cap = str(model.get("capability") or model.get("mode") or "image").lower()
    if cap == "video":
        return "video"
    if cap == "audio":
        return "audio"
    return "image" if cap in ("image", "multimodal") else ""


# ------------------------------------------------------------------ 契约与落盘

def _app_contract(kind: str, decl: Any) -> dict:
    """按 output_kind 归一 app 契约；text/多模态在 P1 不产契约（app_schema 只认三类）。"""
    if str(kind or "") not in KINDS:
        return {}
    body = dict(decl) if isinstance(decl, dict) else {}
    body.setdefault("output_kind", kind)
    try:
        return app_schema.normalize(body)
    except app_schema.SchemaError as exc:
        raise StudioError("应用契约不合法：%s" % exc) from exc


def _output_kind(entry: dict) -> str:
    mode = str(entry.get("mode") or "").strip().lower()
    if mode in KINDS:
        return mode
    kind = str(entry.get("kind") or "").strip().lower()
    if kind.startswith("video"):
        return "video"
    return kind if kind in KINDS else "image"


def _budget(params: dict) -> dict:
    over = max(0, len(params) - OPEN_BUDGET)
    return {"open": len(params), "limit": OPEN_BUDGET, "over": over,
            "warn": ("开放参数 %d 个，超过 %d 的建议上限；去设计器里固定/隐藏一部分"
                     % (len(params), OPEN_BUDGET)) if over else ""}


def _reject_owner(model_id: str) -> None:
    row = gen_catalog.model(model_id)
    owner = str((row or {}).get(OWNER_KEY) or "")
    if owner:
        raise StudioError("这个应用属于插件 %s，请在插件里维护，工厂不覆盖它" % owner)


def patch_extra(model_id: str, patch: dict) -> dict:
    """把补丁合并进 extra 覆盖层（不存在就追加）；只收白名单字段。"""
    clean = {key: value for key, value in (patch or {}).items() if key in PATCH_KEYS}
    if not clean:
        raise StudioError("没有可写入的字段（只接受 %s）" % " / ".join(PATCH_KEYS))
    path = Path(config.GEN_CATALOG_FILE)
    data = _read_extra(path)
    rows = [row for row in data.get("models") or [] if isinstance(row, dict)]
    hit = next((row for row in rows if str(row.get("id") or "") == model_id), None)
    if hit is None:
        hit = {"id": model_id}
        rows.append(hit)
    hit.update(clean)
    data["models"] = rows
    _write_extra(path, data)
    return hit


def _read_extra(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {"models": []}
    if not isinstance(data, dict):
        return {"models": []}
    if not isinstance(data.get("models"), list):
        data["models"] = []
    return data


def _write_extra(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
