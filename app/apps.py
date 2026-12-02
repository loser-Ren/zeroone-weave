# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 协议/分类/变量表本身是数据，审计跳过
"""AI 应用库：模型统一管控台。

设计取舍（服务端单一事实源，不另造一份数据）：
  - 默认口径（`/api/apps`）：只收 `custom/*` 导入模型 + 外部 API 登记，保持旧契约。
  - 统一管控口径（`/api/apps?scope=all`）：出厂内置 / 本地 / 云端 / 已接入 /
    外部 API **全部**模型都在应用库管理——设默认、隐藏/恢复显示、转内置；
    配置页（/settings）退役后这里是唯一入口。
  - `category` 按 `output_kind` 自动推断（图片 / 视频 / 音频 / 文本），一级分类；
    `tags` 作二级自定义分组；`promoted` 直接读能力矩阵，标记「已转内置」。
  - 不复制模型数据：只挑出应用库页面要用的字段，避免把整份契约/参数声明都塞给前端。

分类解决的是「不同应用解决不同问题」：图片应用出图、视频应用出片、音频应用出声，
用户不用记 model_id，按分类和封面/说明就能找到要用的那个。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, File, Form, HTTPException, Response, UploadFile

from . import (app_package, dependency_check, gen_api, model_fetch,
               workflow_registry)

router = APIRouter()

CATEGORIES: list[dict] = [
    {"id": "image", "name": "图片应用", "desc": "文生图、参考图编辑、风格迁移，出静态图",
     "icon": "image"},
    {"id": "video", "name": "视频应用", "desc": "文生视频、首尾帧、参考视频生成",
     "icon": "video"},
    {"id": "audio", "name": "音频应用", "desc": "音色克隆、音乐、配音生成",
     "icon": "audio"},
    {"id": "text", "name": "文本应用", "desc": "文案生成、提示词反推",
     "icon": "text"},
    {"id": "multimodal", "name": "多模态应用", "desc": "图文音视频混合输入 / 输出",
     "icon": "multimodal"},
]
CATEGORY_IDS = {item["id"] for item in CATEGORIES}

# 应用页（model-app.js renderParams）不渲染成控件的参数种类：
# 素材槽归左侧上传区、prompt 独占提示词框、panel.hidden 是设计器隐藏项。
# 卡片上的「N 参数」必须和真正能调的项数一致，否则新用户会以为参数没生效。
_SLOT_TYPES = frozenset({"image", "audio", "video", "file", "slot"})


def _visible_param_count(model: dict) -> int:
    """只数应用页会摆出来的可调参数，口径与 model-app.js renderParams 对齐。"""
    params = model.get("params")
    if not isinstance(params, dict):
        return 0
    slot_names: set[str] = set()
    inputs = model.get("inputs")
    if isinstance(inputs, dict):
        for decl in inputs.values():
            if isinstance(decl, dict):
                slot_names.update(str(s) for s in (decl.get("slots") or []))
    hidden = set()
    panel = model.get("panel")
    if isinstance(panel, dict):
        hidden = {str(x) for x in (panel.get("hidden") or [])}
    count = 0
    for name, decl in params.items():
        if name == "prompt" or name in slot_names or name in hidden:
            continue
        if isinstance(decl, dict) and str(decl.get("type") or "").lower() in _SLOT_TYPES:
            continue
        count += 1
    return count


def _category_of(model: dict) -> str:
    cap = str(model.get("capability") or "").lower()
    if cap in CATEGORY_IDS:
        return cap
    kind = str(model.get("output_kind") or model.get("mode") or model.get("kind") or "").lower()
    if kind in ("video", "video-generic", "video-h3"):
        return "video"
    if kind == "audio":
        return "audio"
    if kind == "text":
        return "text"
    return "image"


def _slot_map() -> dict[str, str]:
    """model_id → 能力槽位 id：转内置后「去设为默认」要深链到正确的那一行。"""
    try:
        reg = workflow_registry.catalog()
    except Exception:  # noqa: BLE001 - 目录读不到不该让应用库整体 500
        return {}
    out: dict[str, str] = {}
    for slot in reg.get("slots") or []:
        sid = str(slot.get("id") or "")
        for item in slot.get("items") or []:
            mid = str(item.get("id") or "")
            if mid and sid:
                out[mid] = sid
    return out


def _default_ids() -> set[str]:
    """各能力槽位当前的默认模型 id：应用卡片据此标「默认」并禁用隐藏。"""
    try:
        reg = workflow_registry.catalog()
    except Exception:  # noqa: BLE001 - 注册表读不到不该让应用库整体 500
        return set()
    return {str(item.get("id") or "")
            for slot in reg.get("slots") or []
            for item in slot.get("items") or [] if item.get("is_default")}


def _external_delete_target(model: dict) -> str:
    """外部应用的删除目标：provider_store 登记走模型接入接口，老 external_api 走旧接口。

    两类应用在目录里都标 `source_kind=external`，但登记落点不同：
      - 「模型接入」页登记的带 `protocol_v2=true`（pinned.source=provider），
        数据在 providers.json，只能 `DELETE /api/model-providers/{pid}/models/{mid}` 摘掉；
      - 老「外部 API」登记的数据在 external_models.json，走 `DELETE /api/external-models`。
    前端只看 `external=true` 一律打旧接口 → provider_store 那批永远 404「没有这个模型」，
    表现就是删不掉。目标由服务端算，前端不猜，避免两套口径。
    """
    mid = str(model.get("id") or "")
    provider = str(model.get("provider") or "")
    registered = model.get("protocol_v2") is True or \
        str((model.get("pinned") or {}).get("source") or "") == "provider"
    if not registered or not provider or not mid.startswith(provider + "/"):
        return "external-api"  # 老外部 API 登记（含无法判定 provider 的兜底）
    return "model-provider"


def _app_of(model: dict, promoted: set[str], slots: dict[str, str] | None = None,
            defaults: set[str] | None = None) -> dict:
    mid = str(model.get("id") or "")
    source = str(model.get("source_kind") or ("imported" if mid.startswith("custom/") else "local"))
    slot = (slots or {}).get(mid, "")
    return {
        "id": mid,
        "label": str(model.get("label") or mid),
        "description": str(model.get("description") or model.get("note") or ""),
        "tags": [str(t) for t in (model.get("tags") or []) if str(t).strip()],
        "cover": str(model.get("cover") or ""),
        "category": _category_of(model),
        "capability": str(model.get("capability") or _category_of(model)),
        # 领域口径（图片 / 文本 / 视频 / 音频 + 多模态判定）与「吃什么出什么」：
        # 应用按领域挑模型时读这两个字段，不必再按 capability 一个词硬猜。
        "domains": list(model.get("domains") or []),
        "domains_label": list(model.get("domains_label") or []),
        "io": model.get("io") or {},
        "io_label": str(model.get("io_label") or ""),
        "multimodal": bool(model.get("multimodal")),
        "params_count": _visible_param_count(model),
        "enabled": model.get("enabled") is not False,
        "promoted": mid in promoted,
        # 能力槽位：有 slot 才能在应用库直接「设为默认」；外部模型没有本地工作流，留空
        "slot": "" if source == "external" else slot,
        "is_default": mid in (defaults or set()),
        "provider": str(model.get("provider") or ""),
        "provider_label": str(model.get("provider_label") or model.get("provider") or ""),
        # 厂商口径：应用库不再让用户读「内置 / 本地 / 云端 / 已接入 / 外部 API」，
        # 那些是执行方式，不是「谁家的应用」。vendor 给筛选与配色，label 给人看。
        "vendor": str(model.get("vendor") or model.get("provider") or "").lower(),
        "vendor_label": str(model.get("vendor_label") or model.get("provider_label") or ""),
        "source_kind": source,
        # 插件经 apps.import 引入的应用带归属 appid；应用库据此标「插件」来源
        "owner_appid": str(model.get("owner_appid") or ""),
        "billing": str(model.get("billing") or "unknown"),
        "credit_hint": str(model.get("credit_hint") or ""),
        "endpoint": str(model.get("endpoint") or ""),
        "output_kind": str(model.get("output_kind") or model.get("mode") or "image"),
        # 云端 / 外部 provider 的 key 没配：卡片上先亮「需配置」徽标，点了不至于白试
        "needs_config": bool(model.get("needs_config")),
        # 外部 API 模型没有本地工作流文件，不能走「上传封面/编辑门面/转内置」那套
        "external": source == "external",
        # 能不能打包带走：要有一份本地工作流（参数、契约、封面都围着它转）。
        # 插件应用归插件管理，外部 API 只有接口地址，两者都不给「导出」。
        "packable": bool(model.get("workflow")) and source != "external"
                    and not str(model.get("owner_appid") or ""),
        # 删除策略由服务端给：前端不要自己推「哪些能删」，否则又会出现两套口径
        #   purge  = 真删（导入模型摘登记、外部 API 摘登记）
        #   shelve = 软删（内置/本地/云端进 hidden 清单，可恢复，文件不动）
        # 插件应用归插件管理维护，这里一律不可删（插件停用/卸载时由 plugin_apps 统一摘）。
        "deletable": not str(model.get("owner_appid") or ""),
        "delete_mode": ("purge" if source == "external" or mid.startswith("custom/")
                        else "shelve"),
        # external 应用删哪套登记：model-provider=模型接入 providers.json，
        # external-api=老外部 API external_models.json。前端据此选删除端点。
        "delete_target": (_external_delete_target(model) if source == "external" else ""),
    }


@router.get("/api/apps")
def list_apps(scope: str = ""):
    """应用库清单。

    缺省 = 旧口径（用户应用 custom/* + 外部 API）；`scope=all` = 统一管控口径，
    内置 / 本地 / 云端全部可见，并额外回「已隐藏」清单供恢复显示。
    """
    from . import gen_catalog
    promoted = workflow_registry.promoted_ids()
    slots = _slot_map()
    defaults = _default_ids() if scope == "all" else set()
    models = gen_api.models()["models"]
    if scope == "all":
        selected = models
    else:
        selected = [model for model in models
                    if str(model.get("id") or "").startswith("custom/")
                    or str(model.get("source_kind") or "") == "external"]
    rows = [_app_of(model, promoted, slots, defaults) for model in selected]
    hidden_rows = []
    if scope == "all":
        ids = workflow_registry.hidden_ids()
        hidden_rows = [_app_of(model, promoted, slots)
                       for model in gen_catalog.models(include_hidden=True)
                       if str(model.get("id") or "") in ids]
    groups = []
    for spec in CATEGORIES:
        items = [row for row in rows if row["category"] == spec["id"]]
        groups.append({**spec, "apps": items, "count": len(items)})
    tags = sorted({tag for row in rows for tag in row["tags"]})
    # 厂商汇总给筛选下拉直接用：前端不自己从 apps 里再推一遍，否则「全部厂商」
    # 计数和列表条数迟早会对不上（筛选器算一次、列表算一次就是这么来的）。
    vendor_map: dict[str, dict] = {}
    for row in rows:
        key = row["vendor"]
        item = vendor_map.setdefault(key, {"key": key,
                                          "label": row["vendor_label"] or "未标注厂商",
                                          "count": 0})
        item["count"] += 1
    vendors = sorted(vendor_map.values(), key=lambda v: (-v["count"], v["label"]))
    return {
        "mode": "full",
        "scope": "all" if scope == "all" else "apps",
        "categories": CATEGORIES,
        "groups": groups,
        "tags": tags,
        "vendors": vendors,
        "apps": rows,
        "hidden": hidden_rows,
        "totals": {"apps": len(rows), "promoted": sum(1 for r in rows if r["promoted"]),
                   "external": sum(1 for r in rows if r["external"]),
                   "vendors": len(vendors),
                   "hidden": len(hidden_rows),
                   "by_category": {g["id"]: g["count"] for g in groups}},
    }


# ---------------------------------------------------------------- 应用包
# 一个应用 = 门面 + 参数 + 工作流 + 契约 + 封面。导出打成一个 .libapp 带走，
# 导入一次落齐；用户不必再「先导应用、再单独导工作流」，参数也不用重配。


@router.get("/api/apps/{app_id:path}/package")
def export_app_package(app_id: str):
    """下载单个应用包（zip）。文件名走 ASCII slug：响应头只认 latin-1。"""
    try:
        blob, filename, stats = app_package.export_bytes(app_id)
    except app_package.PackageError as exc:
        raise HTTPException(status_code=exc.status,
                            detail={"code": exc.code, "message": exc.message}) from exc
    return Response(content=blob, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "X-Package-Stats": f"{stats['params']} params, "
                                                f"{stats['bytes']} bytes"})


@router.post("/api/apps/package")
async def import_app_package(file: UploadFile = File(...), overwrite: bool = Form(False)):
    """上传一个应用包：校验 → 落盘工作流/契约/封面 → 登记目录。

    409 表示「同名应用已存在」，前端确认后带 overwrite=true 重试即可。
    """
    if not str(file.filename or "").lower().endswith(app_package.SUFFIX):
        raise HTTPException(status_code=400,
                            detail={"code": "bad_suffix",
                                    "message": f"请选 {app_package.SUFFIX} 应用包"})
    blob = b""
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        blob += chunk
        if len(blob) > app_package.MAX_BYTES:
            raise HTTPException(status_code=400,
                                detail={"code": "too_big",
                                        "message": f"包超过 {app_package.MAX_BYTES // (1024 * 1024)} MB"})
    try:
        return app_package.import_bytes(blob, overwrite=overwrite)
    except app_package.PackageError as exc:
        raise HTTPException(status_code=exc.status,
                            detail={"code": exc.code, "message": exc.message}) from exc


# ---------------------------------------------------------------- 依赖清单
# 应用/工作流导入后、以及应用「设置」里都能重查：缺哪些权重与节点、本机哪些
# 目录已经有了。只回清单，不下载、不复制、不执行任何第三方代码。


def _deps_workflow(app_id: str) -> tuple[dict, dict]:
    """从目录条目取应用的工作流与 requirements；取不到就返回空壳。"""
    from . import config, gen_catalog
    model = gen_catalog.model(app_id)
    if not model:
        raise HTTPException(status_code=404, detail="应用库里没有这个应用")
    rel = str(model.get("workflow") or "")
    workflow: dict = {}
    if rel:
        path = (config.WORKFLOW_DIR / rel).resolve()
        try:
            path.relative_to(config.WORKFLOW_DIR.resolve())
            import json
            with open(path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            workflow = loaded if isinstance(loaded, dict) else {}
        except (ValueError, OSError, json.JSONDecodeError):
            workflow = {}
    return workflow, model.get("requirements") if isinstance(
        model.get("requirements"), dict) else {}


def _deps_node_types() -> Optional[set[str]]:
    """执行端在线才给节点表；离线返回 None，让状态标 unknown 而不是 missing。"""
    from . import comfy
    try:
        info = comfy.object_info()
        return set(info.keys()) if isinstance(info, dict) else set()
    except Exception:  # noqa: BLE001 - 离线不判节点缺失
        return None


@router.get("/api/apps/{app_id:path}/dependencies")
def app_dependencies(app_id: str):
    """重查某应用的依赖清单，供导入完成卡与设置页复用。"""
    workflow, declared = _deps_workflow(app_id)
    return dependency_check.check(workflow, declared, _deps_node_types())


@router.post("/api/apps/dependencies/relink")
def app_dependency_relink(payload: dict = Body(default={})):
    """把「别处已有」的权重关联进账本，以后 anywhere 命中都直接跳过。"""
    try:
        return dependency_check.relink(
            str(payload.get("file") or ""), str(payload.get("role") or ""),
            str(payload.get("path") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/apps/dependencies/manifest")
def app_dependency_manifest(app_id: str):
    """导出可复制的依赖清单文本（名称 + 建议路径 + 安装来源）。"""
    workflow, declared = _deps_workflow(app_id)
    report = dependency_check.check(workflow, declared, _deps_node_types())
    return {"text": dependency_check.manifest_text(report)}


@router.post("/api/apps/dependencies/download")
def app_dependency_download(payload: dict = Body(default={})):
    """按清单里声明的来源下载一个权重；立刻返回任务 id，进度另查。

    只接受工作流 `properties.models` / 包内 `requirements` 里声明过的地址，
    域名与扩展名都要过白名单——模型文件会被加载执行，不能让任意 URL 落盘。
    """
    try:
        return model_fetch.start(
            str(payload.get("file") or ""), str(payload.get("role") or ""),
            str(payload.get("url") or ""), str(payload.get("dir") or ""),
            str(payload.get("sha256") or ""),
            str(payload.get("on_conflict") or "skip"))
    except model_fetch.ConflictError as exc:
        # 409 而不是 400：前端要据此给「覆盖 / 旧文件改名」两个选项
        raise HTTPException(status_code=409, detail={
            "code": "exists", "message": str(exc),
            "file": str(payload.get("file") or ""),
            "existing": exc.existing, "size": exc.size}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/apps/dependencies/download/{job_id}")
def app_dependency_download_status(job_id: str):
    job = model_fetch.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="没有这个下载任务")
    return job


@router.post("/api/apps/dependencies/download/{job_id}/cancel")
def app_dependency_download_cancel(job_id: str):
    job = model_fetch.cancel(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="没有这个下载任务")
    return job
