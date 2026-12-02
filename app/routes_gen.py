# -*- coding: utf-8 -*-
"""生成通道路由：统一入口 `/api/gen/*` + 旧契约（画布 inline）兼容。

两条契约并存是**有意的**：
  * `/api/gen/tasks` 是规划里的统一入口（model_id + refs，参数按声明）；
  * `/api/canvas-comfy-tasks` 是 h3-canvas.js 现在就在用的旧格式（inline params）。
    同一张任务表、同一个执行器，所以取消、轮询、快照、产物落盘完全一致。

全部用普通 `def`：路由里是同步 httpx / sqlite / 文件读写（AGENTS R7）。
"""
from __future__ import annotations

import re
import time
from typing import Optional

from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from . import (channel_plugins, comfy, config, export_params, external_api, gen_api,
               gen_standard, param_studio, plugin_roots, preview_frames, snapshots, tasks,
               workflow_build, workflow_exchange, workflow_import, workflow_spec, workflows)

router = APIRouter()


# ------------------------------- 外部 API 模型 -------------------------------

@router.get("/api/external-models")
def external_models_config():
    """外部 API provider / 模型登记清单（key 不回显，只回显配没配）。"""
    return external_api.config_summary()


@router.post("/api/external-models")
def external_models_register(payload: dict = Body(default={})):
    """登记 / 更新一个外部 provider 或模型。"""
    try:
        parsed = external_api.validate(payload)
        return external_api.register(parsed["kind"], parsed[parsed["kind"]],
                                     overwrite=bool(payload.get("overwrite")))
    except external_api.ExternalError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/external-models")
def external_models_remove(payload: dict = Body(default={})):
    kind = str(payload.get("kind") or "model")
    item_id = str(payload.get("id") or "")
    if kind not in ("model", "provider") or not item_id:
        raise HTTPException(status_code=400, detail="需要 kind(model|provider) 和 id")
    try:
        return external_api.remove(kind, item_id)
    except external_api.ExternalError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/external-models/test")
def external_models_test(payload: dict = Body(default={})):
    """连通性探测：只发一条最小请求，不产生成品，也不落任务表。"""
    model_id = str(payload.get("id") or "")
    model = external_api.model_of(model_id)
    if not model:
        raise HTTPException(status_code=404, detail="没有这个外部模型")
    provider = external_api.provider_of(str(model.get("provider") or "")) or {}
    if not str(provider.get("base") or ""):
        raise HTTPException(status_code=400, detail="provider 没配 base 地址")
    env_name = str(provider.get("auth_env") or "")
    configured = (not env_name) or bool(__import__("os").getenv(env_name))
    return {"ok": True, "id": model_id, "provider": provider.get("id"),
            "endpoint": str(model.get("endpoint") or ""),
            "configured": configured,
            "note": "已记录配置；实际提交会在生成任务时按注册映射发起"}


# ------------------------------- 目录 -------------------------------

@router.get("/api/gen/providers")
def gen_providers():
    """provider 清单 + 配置状态（key 只回显「配没配」）。"""
    return gen_api.providers()


@router.get("/api/gen/models")
def gen_models(kind: str = "", provider: str = "", tag: str = "", detail: bool = False,
               capability: str = "", source_kind: str = "", billing: str = "",
               purpose: str = "", include_hidden: bool = False):
    """模型能力目录：带统一分类 / 来源 / 计费 / 用途元数据，支持按四者筛选。

    `include_hidden=1` 连「界面上隐藏」的内置一起返回：体检/回归脚本要覆盖全量，
    界面上藏起来的模板仍然可提交，不能因为隐藏就漏测。
    """
    return gen_api.models(kind=kind, provider=provider, tag=tag, detail=detail,
                          capability=capability, source_kind=source_kind,
                          billing=billing, purpose=purpose,
                          include_hidden=include_hidden)


@router.get("/api/gen/models/presets")
def gen_video_presets():
    """统一视频模型选择器：按用途分组、按来源分节、带默认/计费/推荐。"""
    return gen_api.video_presets()


# ------------------------------- 导入 ComfyUI 工作流 -------------------------------
# 导入 = 「结构转换（UI→API）+ 反推契约 + 落盘 + 登记目录」四步，见 app/workflow_import.py。
# 导入后的模型是一等公民：`/api/gen/tasks` 用 model_id 调，参数按契约校验。

def _document(payload: dict) -> dict:
    """从请求里取出工作流本体：JSON 对象、JSON 字符串，或直接就是节点图。"""
    data = payload.get("workflow")
    if data is None:
        data = payload.get("data")
    if data is None and "nodes" in payload:
        data = payload
    if isinstance(data, str):
        return workflow_import.read_bytes(data.encode("utf-8"))
    if isinstance(data, dict) and data:
        return data
    raise HTTPException(status_code=400,
                        detail="缺少 workflow：要 ComfyUI 导出的 JSON（API 或 UI 格式都行）")


@router.post("/api/gen/workflows/preview")
def workflow_preview(payload: dict = Body(default={})):
    """只探测不落盘：先看会反推出哪些参数、锁了什么。"""
    try:
        return workflow_import.preview(_document(payload),
                                       title=str(payload.get("title") or ""),
                                       profile=str(payload.get("profile") or ""))
    except workflow_import.ImportFailure as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/gen/workflows/import")
def workflow_import_endpoint(payload: dict = Body(default={})):
    """导入并注册成模型：返回目录条目与契约报告。

    插件是根：``root`` 指定这个应用挂在哪个已启用插件下；不填落到内置执行端。
    """
    try:
        root = plugin_roots.require_root(payload.get("root"))
        out = workflow_import.import_workflow(
            _document(payload),
            model_id=str(payload.get("model_id") or ""),
            title=str(payload.get("title") or ""),
            name=str(payload.get("name") or ""),
            profile=str(payload.get("profile") or ""),
            overwrite=bool(payload.get("overwrite")),
            tags=payload.get("tags"),
            description=str(payload.get("description") or ""),
            cover=str(payload.get("cover") or ""),
            auto_design=bool(payload.get("auto_design")),
        )
        plugin_roots.attach_root(root, str((out.get("model") or {}).get("id") or ""))
        return {**out, plugin_roots.ROOT_FIELD: root}
    except (workflow_import.ImportFailure, plugin_roots.RootError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/gen/workflows/import-file")
def workflow_import_file(file: UploadFile = File(...), model_id: str = Form(""),
                         title: str = Form(""), name: str = Form(""),
                         profile: str = Form(""), overwrite: bool = Form(False),
                         root: str = Form("")):
    """同上，但直接收文件：ComfyUI 里「导出」拿到的那份 JSON。"""
    raw = file.file.read(workflow_import.MAX_BYTES + 1)
    try:
        root_pid = plugin_roots.require_root(root)
        out = workflow_import.import_workflow(
            workflow_import.read_bytes(raw), model_id=model_id, title=title,
            name=name, profile=profile, overwrite=overwrite)
        plugin_roots.attach_root(root_pid, str((out.get("model") or {}).get("id") or ""))
        return {**out, plugin_roots.ROOT_FIELD: root_pid}
    except (workflow_import.ImportFailure, plugin_roots.RootError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/api/gen/models/{model_id:path}")
def update_imported_model(model_id: str, payload: dict = Body(default={})):
    """编辑模型门面：名称 / 说明 / 分类标记 / 效果示例 / 参数默认值覆盖。

    两类模型的门面存在不同文件里，按 id 分流：
      - 「模型接入」登记的外部模型 → providers.json（provider_store）
      - ComfyUI 导入的工作流 → gen_catalog.json（workflow_import）
    以前一律走后者，登记模型设效果示例被当成「目录只读」拒绝（2026-11-18）。
    """
    from . import provider_store
    try:
        if provider_store.model_of(model_id) is not None:
            return provider_store.update_model_facade(model_id, payload)
        return workflow_import.update_model(model_id, payload)
    except (workflow_import.ImportFailure, provider_store.StoreError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/gen/workflows/imported")
def imported_workflows():
    rows = workflow_import.imported_models()
    return {"models": rows, "total": len(rows), "broken": workflow_import.catalog_unused()}


@router.delete("/api/gen/models/{model_id:path}")
def remove_imported_model(model_id: str, purge: bool = False):
    """撤下导入的模型。默认只摘目录登记，工作流文件保留。"""
    try:
        return workflow_import.remove(model_id, purge=purge)
    except workflow_import.ImportFailure as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------- 工作流互通（ComfyUI ⇄ 画布） -------------------------------
# 新交互页 /workflow-exchange 用的一组端点。老导入接口（preview/import）原样保留：
# 引导模式走老接口，专家模式才需要下面的 contract / export / bind 能力。

def _exchange_document(payload: dict) -> dict:
    """互通页传 {workflow: doc}；也兼容直接把节点图/JSON 字符串贴进来。"""
    data = payload.get("workflow")
    if data is None:
        data = payload.get("data")
    if data is None:
        rest = {key: value for key, value in payload.items()
                if key not in ("profile", "title", "model_id", "contract", "bind",
                               "options", "fields", "order", "notes", "warnings")}
        if rest:
            data = rest
    if isinstance(data, str):
        try:
            return workflow_import.read_bytes(data.encode("utf-8"))
        except workflow_import.ImportFailure as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(data, dict) and data:
        return data
    raise HTTPException(status_code=400, detail="缺少 workflow：要一份 ComfyUI 导出的工作流 JSON")


@router.get("/api/workflow-exchange/sources")
def exchange_sources():
    """导出侧的来源清单：模型 / 工作流文件 / 画布节点内嵌工作流。"""
    try:
        return workflow_exchange.sources()
    except workflow_exchange.ExchangeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/workflow-exchange/analyze")
def exchange_analyze(payload: dict = Body(default={})):
    """同一份分析给两种用户看：summary（小白） + expert（高级自定义）。"""
    try:
        return workflow_exchange.analyze(_exchange_document(payload),
                                         profile=str(payload.get("profile") or ""))
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        # 契约违规是 SpecError（ValueError 子类）：属于「这份文件得改」，不是服务故障，
        # 一律翻成 400，页面能把原因原样显示出来，而不是一个光的「请求失败（500）」。
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/workflow-exchange/apply-mapping")
def exchange_apply_mapping(payload: dict = Body(default={})):
    """导入时的「参数映射」→ 可直接随导入落盘的契约。

    前端那张勾选行表格只描述「每个节点输入：开不开放、叫什么、默认值多少」，
    不懂契约的 standard/custom/locked 三层。这里复用设计器的 compile_design
    把它编译成合法契约，再用 validate_contract 过一遍，保证用户点「接入」时
    拿到的就是一份能落盘、能被 workflow_spec.parse 读懂的 config.json。

    请求：{workflow, contract, fields: {"<节点>.<输入>": {...}}, order: [...]}
    返回：{contract, notes, warnings, counts}
    """
    try:
        from . import workflow_probe
        doc = _exchange_document(payload)
        work = workflow_import.parse_document(doc)[0]
        design = {
            "fields": payload.get("fields") or {},
            "order": payload.get("order") or [],
        }
        meta = {
            "workflow": str((payload.get("contract") or {}).get("workflow") or "imported/preview.json"),
            "title": str((payload.get("contract") or {}).get("title") or "工作流"),
            "kind": str((((payload.get("contract") or {}).get("outputs") or {})
                         .get("primary") or {}).get("kind") or ""),
        }
        cfg, notes, warns = param_studio.compile_design(
            work, meta, design, contract=payload.get("contract"))
        # 设计器只把 label 存进 ui.labels，默认值则走条目自身的 default。
        # 导入映射里用户改的中文名 / 默认值要统一落到 ui 展示层：
        # parameter_decls() 会读它，画布、模型应用、设计器看到的名字才一致。
        ui = dict(cfg.get("ui") or {})
        labels = dict(ui.get("labels") or {})
        defaults = dict(ui.get("defaults") or {})
        for fid, item in (design.get("fields") or {}).items():
            if not isinstance(item, dict):
                continue
            if str(item.get("label") or "").strip():
                labels[str(fid)] = str(item["label"]).strip()[:40]
            if item.get("value") is not None and str(item.get("mode") or "") == "open":
                defaults[str(fid)] = item["value"]
        ui["labels"] = labels
        ui["defaults"] = defaults
        cfg["ui"] = ui
        # compile_design 已 parse 过一遍；这里再用导入侧同一把尺子量，避免
        # 「设计器能存、导入却拒收」这种半路翻车。
        cfg = workflow_import.validate_contract(cfg, "preview", meta["title"])
        counts = {
            "standard": len(cfg.get("standard") or []),
            "custom": len(cfg.get("custom") or []),
            "locked": len(cfg.get("locked") or []),
            "open": len(cfg.get("standard") or []) + len(cfg.get("custom") or []),
        }
        return {"contract": cfg, "notes": notes, "warnings": warns, "counts": counts}
    except (workflow_import.ImportFailure, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        workflow_build.take_notes()


@router.post("/api/workflow-exchange/params")
def exchange_params(payload: dict = Body(default={})):
    """导出侧的规范化可选参数清单：同一个来源，页面上该显示哪些下拉 / 输入框。"""
    try:
        ref = payload.get("ref") or payload.get("source")
        doc, meta = workflow_exchange.source_document(ref)
        return export_params.describe_document(doc, meta, ref)
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------- 参数面板设计器 -------------------------------
# 设计器的产物就是一份普通契约：开放 → standard/custom，固定 → locked，
# 不暴露 → 什么都不写。页面 /param-panel 用它画节点图与简化面板。

def _panel_target(payload: dict) -> tuple[dict, dict]:
    """两种来源：已有的 ref（模型/文件/画布节点），或直接贴一份工作流 JSON。"""
    ref = payload.get("ref") or payload.get("source")
    if isinstance(ref, dict) and ref.get("kind"):
        return workflow_exchange.source_document(ref)
    if payload.get("workflow") is not None or payload.get("data") is not None:
        doc = _exchange_document(payload)
        return doc, {"title": str(payload.get("title") or "粘贴的工作流"),
                     "workflow": "", "source": "粘贴的工作流", "source_id": ""}
    raise workflow_exchange.ExchangeError(
        "缺少 ref 或 workflow：要么指定一份来源，要么直接贴工作流 JSON")


@router.post("/api/workflow-exchange/panel")
def exchange_panel(payload: dict = Body(default={})):
    """变量清单 + 节点图 + 当前处置 + 已固定清单，设计器一次拿全。"""
    try:
        doc, meta = _panel_target(payload)
        return param_studio.catalog(doc, meta, payload.get("contract"),
                                    str(payload.get("profile") or ""))
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/workflow-exchange/panel/save")
def exchange_panel_save(payload: dict = Body(default={})):
    """把设计稿编译成契约；有同名 .config.json 的工作流直接落盘，内嵌图只回契约。"""
    try:
        doc, meta = _panel_target(payload)
        return param_studio.save(doc, meta, payload.get("design") or {},
                                 payload.get("contract"),
                                 bool(payload.get("dry_run")))
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/workflow-exchange/panel/auto")
def exchange_panel_auto(payload: dict = Body(default={})):
    """一键适配：按分类内核的建议生成整份面板并落盘。

    等价于「设计器里点一键适配再保存」，只是不用先把整张变量表拉下来逐项算。
    已有契约里的 locked/标准变量会被建议覆盖——这是用户明确点「一键适配」的语义。
    """
    try:
        doc, meta = _panel_target(payload)
        auto = param_studio.autopanel(doc, meta, str(payload.get("profile") or ""),
                                      payload.get("contract"))
        saved = param_studio.save(doc, meta, auto["design"], payload.get("contract"),
                                  bool(payload.get("dry_run")))
        return {"auto": auto["stats"], "saved": saved.get("saved"),
                "path": saved.get("path"), "stats": saved.get("stats"),
                "notes": (auto.get("notes") or []) + (saved.get("notes") or []),
                "warnings": (auto.get("warnings") or []) + (saved.get("warnings") or [])}
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/workflow-exchange/standard")
def exchange_standard(kind: str = "image"):
    """对外参数标准（目标面）：生图 / 生视频各认哪几个字段。

    与具体工作流无关——它是「目标」，工作流是「实现」。前端拿它画对照表，
    提交侧拿它做换算（比例 + 档位 → 宽×高、秒 → 帧）。
    """
    rows = gen_standard.facets(kind)
    if not rows:
        raise HTTPException(status_code=400, detail=f"没有为 {kind!r} 登记对外参数标准")
    tiers = ((gen_standard.spec().get("tiers") or {}).get(kind) or {}).get("options") or []
    ratios = gen_standard.spec().get("ratio_options") or []
    # 比例 × 档位 → 具体宽高：前端选完就能显示「9:16 · 1K = 576×1024」，
    # 也免得各页自己算一遍（算错一次就是四套尺寸互相打架）。
    matrix: dict = {}
    for ratio in ratios:
        matrix[str(ratio.get("id"))] = {
            str(tier.get("id")): list(gen_standard.size_of(kind, str(ratio.get("id")),
                                                           str(tier.get("id"))))
            for tier in tiers}
    return {"schema": gen_standard.SCHEMA, "kind": kind, "kinds": gen_standard.kinds(),
            "tiers": tiers, "ratios": ratios, "matrix": matrix,
            "facets": rows,
            "presets": {"ratio": gen_standard.preset_ratio(kind),
                        "tier": gen_standard.preset_tier(kind)}}


@router.post("/api/workflow-exchange/panel/standard")
def exchange_panel_standard(payload: dict = Body(default={})):
    """一键转换：按对外标准面生成面板，并回一张「标准字段 ← 工作流字段」的对照表。

    `dry_run` 默认 true：只回设计稿与契约，不动盘上的 .config.json。确认好再
    走 `/panel/save` 落盘（同一个 design 直接回传即可）。
    """
    try:
        doc, meta = _panel_target(payload)
        out = param_studio.standard_panel(doc, meta, str(payload.get("profile") or ""),
                                          payload.get("contract"))
        saved = param_studio.save(doc, meta, out["design"], out["contract"],
                                  not bool(payload.get("apply")))
        return {"mapping": out["mapping"], "stats": out["stats"], "contract": out["contract"],
                "design": out["design"], "saved": saved.get("saved"),
                "path": saved.get("path"),
                "notes": (out.get("notes") or []) + (saved.get("notes") or []),
                "warnings": (out.get("warnings") or []) + (saved.get("warnings") or [])}
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/workflow-exchange/export")
def exchange_export(payload: dict = Body(default={})):
    try:
        return workflow_exchange.export(payload.get("ref") or payload.get("source"),
                                        payload.get("options"))
    except (workflow_exchange.ExchangeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/workflow-exchange/import")
def exchange_import(payload: dict = Body(default={})):
    """专家模式导入：可自带契约（contract），并可选一步绑定到画布节点（bind）。

    绑定失败不回滚已落盘的导入——否则用户会遇到「导入没了但文件还在」的半状态。
    """
    try:
        out = workflow_import.import_workflow(
            _exchange_document(payload),
            model_id=str(payload.get("model_id") or ""),
            title=str(payload.get("title") or ""),
            name=str(payload.get("name") or ""),
            profile=str(payload.get("profile") or ""),
            overwrite=bool(payload.get("overwrite")),
            tags=payload.get("tags"),
            description=str(payload.get("description") or ""),
            cover=str(payload.get("cover") or ""),
            contract=payload.get("contract"),
            auto_design=bool(payload.get("auto_design")),
        )
    except (workflow_import.ImportFailure, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    bind = payload.get("bind")
    if isinstance(bind, dict) and bind.get("canvas_id") and bind.get("node_id"):
        try:
            out["bind"] = workflow_exchange.bind(
                str(bind["canvas_id"]), str(bind["node_id"]), out["model"]["id"],
                base_updated_at=int(bind.get("base_updated_at") or 0))
        except (workflow_exchange.ExchangeError, ValueError, TypeError) as exc:
            out["bind"] = {"ok": False, "note": str(exc),
                           "open": "/model-app?id=" + out["model"]["id"]}
        except Exception as exc:  # noqa: BLE001 - 模型已落盘，绑定出任何意外都不能让导入整体 500
            out["bind"] = {"ok": False,
                           "note": f"模型已接入，但绑定没成功：{exc}。回画布刷新后再绑一次",
                           "open": "/model-app?id=" + out["model"]["id"]}
    return out


@router.post("/api/workflow-exchange/validate-contract")
def exchange_validate_contract(payload: dict = Body(default={})):
    """专家模式里「校验自定义契约」按钮：只校验不落盘，提前把错话说清楚。"""
    try:
        cfg = workflow_import.validate_contract(payload.get("contract"), "preview", "契约校验")
        spec = workflow_spec.parse(cfg)
        return {"ok": True, "params": sorted((spec.get("entries") or {}).keys()),
                "standard": len(cfg.get("standard") or []),
                "custom": len(cfg.get("custom") or []),
                "warnings": spec.get("warnings") or []}
    except workflow_import.ImportFailure as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        workflow_build.take_notes()      # 校验产生的提示别漏到下一次导入的 notes 里


@router.post("/api/workflow-exchange/bind")
def exchange_bind(payload: dict = Body(default={})):
    """把已接入的模型绑到画布节点（写 customModel，画布基线认识这个字段）。"""
    try:
        return workflow_exchange.bind(str(payload.get("canvas_id") or ""),
                                      str(payload.get("node_id") or ""),
                                      str(payload.get("model_id") or ""),
                                      base_updated_at=int(payload.get("base_updated_at") or 0))
    except (workflow_exchange.ExchangeError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ------------------------------- 任务 -------------------------------

@router.post("/api/gen/tasks")
def gen_submit(payload: dict = Body(default={})):
    """统一提交：窄接口（model_id）或旧格式（workflow_json + params）。"""
    from .h3_engine import refs as h3_refs

    try:
        return gen_api.submit(payload)
    except gen_api.GenError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except h3_refs.RefError as exc:
        # 参考素材解析不了（/static/… 或已被清理的旧文件）是**请求写错了**，
        # 不是服务端崩了：以前这条会穿透成 500 空白页，前端只能显示「HTTP 500」。
        raise HTTPException(status_code=400, detail=str(exc))
    except comfy.ComfyError as exc:
        # 参考图要在组装阶段就传进执行端；那一步连不上是**执行端不可用**（502），
        # 不是请求写错了（400）。以前没接这个分支，用户只看到 500 空白。
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/api/gen/tasks")
def gen_tasks_list(model_id: str = "", limit: int = 20):
    """最近任务（任务审计入口）：按 model_id 过滤，行内带耗时与脱敏报文。"""
    return {"tasks": tasks.list_recent(model_id, limit)}


@router.get("/api/gen/tasks/{task_id}")
def gen_task(task_id: str):
    return _task_payload(task_id)


@router.post("/api/gen/tasks/{task_id}/cancel")
@router.delete("/api/gen/tasks/{task_id}")
def gen_cancel(task_id: str):
    task = tasks.cancel(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在，可能服务已重启或任务已过期")
    return task


# ------------------------------- 旧契约（画布） -------------------------------

@router.post("/api/canvas-comfy-tasks")
def legacy_submit(payload: dict = Body(default={})):
    """旧格式提交：画布自己拼好 params，这里只做范围校验与入队。"""
    try:
        return gen_api.submit(payload)
    except gen_api.GenError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/canvas-comfy-tasks/{task_id}")
def legacy_task(task_id: str):
    return _task_payload(task_id)


@router.post("/api/canvas-comfy-tasks/{task_id}/cancel")
def legacy_cancel(task_id: str):
    return gen_cancel(task_id)


# ------------------------------- 生成过程预览 -------------------------------

@router.get("/api/gen/preview/{prompt_id}")
def gen_preview(prompt_id: str):
    """生成过程的实时预览帧（ComfyUI 采样途中推过来的小图）。

    只在本地 ComfyUI 链路有这一路；还没画面就 404，前端把 404 当「暂时没有」，
    不能让缺图变成节点上的报错。
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", prompt_id or ""):
        raise HTTPException(status_code=400, detail="任务号不合法")
    path = preview_frames.path_of(prompt_id)
    if not path:
        raise HTTPException(status_code=404, detail="这一帧还没生成")
    return FileResponse(path, headers={"Cache-Control": "no-store"})


def _task_payload(task_id: str) -> dict:
    task = tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在，可能服务已重启或任务已过期")
    remote = str(task.get("remote_provider") or "")
    if task.get("status") in ("submitting", "running") and remote:
        # 外部 / 云端任务不在本机 ComfyUI 队列里：拿它的任务号去问 ComfyUI 只会
        # 得到「无响应」，用户看到的是「本地挂了」而实际在等第三方。这类任务
        # 的进度由执行器自己回写（tasks_external / tasks_provider）。
        task["progress"] = _remote_progress(task, remote)
    elif task.get("status") == "running" and task.get("prompt_id"):
        try:
            task["progress"] = comfy.progress(task["prompt_id"])
        except Exception:  # noqa: BLE001 - 进度拿不到不该把轮询打成 500
            task["progress"] = {"state": "offline"}
    elif task.get("status") == "succeeded":
        task["progress"] = {"state": "finished", "prompt_id": task.get("prompt_id", "")}
        _carry_preview(task)
    else:
        task["progress"] = task.get("progress") or {"state": "queued", "queue_position": 0,
                                                    "queue_total": 0}
    return task


def _carry_preview(task: dict) -> None:
    """收尾任务也把最后一帧预览带上（画布往往在收尾那一刻才轮到下一次轮询）。"""
    prompt_id = str(task.get("prompt_id") or "")
    if not prompt_id:
        return
    try:
        from . import progress_hub

        snap = progress_hub.snapshot(prompt_id)
    except Exception:  # noqa: BLE001 - 预览拿不到不该让轮询 500
        return
    if snap and snap.get("preview"):
        task["progress"]["preview"] = snap["preview"]


def _remote_progress(task: dict, remote: str) -> dict:
    """第三方执行中的进度：把「等了多久」变成一等字段，文案也在这里定。"""
    saved = dict(task.get("progress") or {})
    started = float(task.get("started_at") or 0) or 0
    waited = int(max(0, time.time() - started)) if started else 0
    label = "外部 API" if remote == "external" else "云端"
    text = str(saved.get("text") or "")
    if not text:
        text = ("已提交，等待第三方受理" if task.get("status") == "submitting"
                else f"{label}生成中")
    return {"state": str(saved.get("state") or "running"),
            "percent": saved.get("percent") or 0,
            "remote": remote, "remote_label": label,
            "elapsed": waited, "text": text,
            # 本机那套队列字段也照着给空值：前端只读一份结构，不用按渠道分叉
            "queue_position": 0, "queue_total": 0}


# ------------------------------- 工作流 / 节点选项 -------------------------------

@router.get("/api/workflows")
def list_workflows():
    return workflows.list_bundle()


@router.get("/api/workflows/{name:path}/spec")
def workflow_spec_summary(name: str):
    """参数契约摘要：哪些能传、类型范围、哪些被固定。"""
    if not workflows.path_of(name).is_file():
        raise HTTPException(status_code=404, detail=f"工作流不存在：{name}")
    try:
        return {"name": name, **workflow_spec.describe(workflow_spec.load(name))}
    except workflow_spec.SpecError as exc:
        raise HTTPException(status_code=400, detail=exc.detail()) from exc


@router.get("/api/workflows/{name:path}")
def get_workflow(name: str):
    return {"name": name, "workflow": workflows.load(name)}


@router.get("/api/comfy-options")
def comfy_options(class_type: str, input_name: str):
    """某节点某输入的下拉候选（模型/ LoRA 文件名）。ComfyUI 离线时返回空 + 原因。"""
    try:
        return {"class_type": class_type, "input_name": input_name,
                "options": comfy.input_options(class_type, input_name)}
    except comfy.ComfyError as exc:
        return {"class_type": class_type, "input_name": input_name, "options": [],
                "error": str(exc)}


@router.get("/api/comfy-status")
def comfy_status():
    current = channel_plugins.resolve()
    return {"online": comfy.online(), "url": current["base"],
            "channel_id": current["id"], "channel_name": current["name"],
            "generation": bool(config.GENERATION_ENABLED)}


# ------------------------------- 跑片快照 -------------------------------
# 静态路径（manifest）必须排在 `/{snapshot_id}` 之前，否则会被当成 id。

@router.get("/api/snapshots")
def list_snapshots(canvas_id: str = "", node_id: str = "", limit: int = 100,
                   with_result_only: bool = False):
    return {"snapshots": snapshots.list_snapshots(canvas_id, node_id, limit,
                                                  with_result_only)}


@router.get("/api/snapshots/manifest")
def snapshots_manifest(canvas_id: str = "", node_id: str = ""):
    return {"markdown": snapshots.manifest(canvas_id, node_id)}


@router.get("/api/snapshots/{snapshot_id}")
def get_snapshot(snapshot_id: str):
    row = snapshots.get(snapshot_id)
    if not row:
        raise HTTPException(status_code=404, detail="快照不存在")
    return {"snapshot": row}


@router.get("/api/snapshots/{snapshot_id}/workflow")
def get_snapshot_workflow(snapshot_id: str):
    return {"workflow": snapshots.get_workflow(snapshot_id)}


@router.get("/api/snapshots/{snapshot_id}/verify")
def verify_snapshot(snapshot_id: str):
    return snapshots.verify(snapshot_id)


@router.post("/api/snapshots/{snapshot_id}/rerun")
def rerun_snapshot(snapshot_id: str, payload: Optional[dict] = Body(default={})):
    return snapshots.rerun(snapshot_id, overrides=payload or {})
