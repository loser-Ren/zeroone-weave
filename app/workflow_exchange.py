# -*- coding: utf-8 -*-
"""ComfyUI ⇄ 画布 的双向互通层。

老流水线（workflow_ui → workflow_probe → workflow_build → workflow_import）负责
「读懂一份 ComfyUI JSON 并落成契约」，这里不重写它，只补交互层需要的四件事：

  1. `sources()`   —— 画布里有哪些工作流可以导出（模型 / 工作流文件 / 节点内嵌图）。
  2. `analyze()`   —— 同一份分析给两种用户看：小白要一句话结论，专家要节点级明细。
  3. `export()`    —— 把画布里的任一份工作流序列化成 ComfyUI 能直接吃的 API JSON。
  4. `bind()`      —— 导入完把模型绑到画布节点，让「导入到画布」是条真链路。

边界（有意如此）：
  * 导出只产 **API 格式**（节点号 / class_type）。UI 格式带坐标、尺寸、颜色，
    反推不回来，硬造一份会给用户一个打不开的文件；页面里写明用「导出 (API 格式)」互导。
  * 占位符默认换成本机真实模型名（`workflow_models.localize`）——ComfyUI 不认识占位符。
    专家模式可以关掉，拿到的就是和仓库里一模一样的模板。
  * 导出结果会再喂一次 `analyze()` 做「回导自检」：能识别参数和输出节点才算闭环。
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from fastapi import HTTPException

from . import (canvas_store, config, export_params, gen_catalog, workflow_build,
               workflow_import, workflow_models, workflow_probe, workflow_spec,
               workflow_vars, workflows)

KIND_LABEL = {"image": "图片", "video": "视频", "audio": "音频", "unknown": "未识别"}
PRIVATE_NODE_KEYS = ("_meta", "_canvas", "_ui", "widgets_values", "properties")
SAFE_NAME = re.compile(r"[^a-zA-Z0-9_\-\u4e00-\u9fa5]+")


class ExchangeError(ValueError):
    """互通请求不合法。路由层统一转 400，detail 直接说下一步该做什么。"""


def _clone(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def _as_json(value: Any, what: str) -> dict:
    """契约 / 工作流都允许用户直接贴 JSON 文本，也允许传对象。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ExchangeError(f"{what}不是合法的 JSON：{exc}") from exc
    if not isinstance(value, dict) or not value:
        raise ExchangeError(f"{what}是空的，或不是对象")
    return value


def _short(value: Any, limit: int = 60) -> Any:
    """节点表里的值只给人看，长提示词截断，别把整段戏文塞进表格。"""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
        return ["→ " + value[0], value[1]]     # ComfyUI 连线引用
    return value


# ---------------------------------------------------------------- 来源清单

def sources() -> dict:
    """导出侧「我能从哪里拿工作流」。三个来源互不重叠，前端按分组渲染。"""
    models: list[dict] = []
    for row in gen_catalog.models():
        wf = str(row.get("workflow") or "")
        if not wf or row.get("endpoint"):        # 云端模型没有本地节点图
            continue
        models.append({
            "id": row["id"], "label": row.get("label") or row["id"],
            "workflow": wf, "provider": row.get("provider") or "",
            "kind": _kind_of_workflow_name(wf),
            "note": "模型目录里登记的工作流",
        })
    files = [{
        "name": item["name"], "title": item.get("title") or item["name"],
        "size": item.get("size") or 0,
        "note": "workflows/ 下的原始文件",
    } for item in workflows.list_workflows()]

    canvases: list[dict] = []
    nodes: list[dict] = []
    # 绑定侧清单与上面的「导出侧」列表是两回事：导出只要自带工作流/已绑模型的节点，
    # 绑定却要列出所有能接产物的生成节点（含还没绑过任何模型的 image / minimax / voice）。
    # 以前前端拿 canvas_nodes 当绑定下拉，结果生图模型进来时一个可选目标都没有。
    targets: list[dict] = []
    # 自己读目录：iter_canvases() 会顺手清理回收站，一个「列来源」的请求不该有副作用
    for path in sorted(config.CANVAS_DIR.glob("*.json")):
        if path.name.startswith(("_", ".")):
            continue
        try:
            canvas = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if canvas.get("deleted_at"):
            continue
        cid = str(canvas.get("id") or "")
        if not cid:
            continue
        title = str(canvas.get("title") or "未命名画布")
        canvases.append({"id": cid, "title": title, "kind": canvas.get("kind") or ""})
        for node in canvas.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            nid = str(node.get("id") or "")
            if not nid:
                continue
            label = str(node.get("title") or node.get("name") or nid)
            inline = node.get("workflowInline")
            custom = node.get("customModel") or {}
            if not isinstance(custom, dict):
                custom = {}

            # ① 可绑定：与 bind() 用同一个 _node_accepts，列出来的必然绑得上
            accepts = _node_accepts(node)
            if accepts:
                bound = str(custom.get("id") or "")
                bound_label = str(custom.get("label") or "")
                targets.append({
                    "canvas_id": cid, "canvas_title": title, "node_id": nid,
                    "label": label, "output_kind": accepts,
                    "model_id": bound, "model_label": bound_label,
                    "note": ("已绑 " + bound_label) if bound_label else "还没绑模型",
                })

            # ② 可导出：只收自带完整节点图或已绑目录模型的节点（原语义不变）
            if not isinstance(inline, dict) or not inline:
                if not custom:
                    continue
            nodes.append({
                "canvas_id": cid, "canvas_title": title, "node_id": nid,
                "label": label,
                "inline": bool(inline), "inline_nodes": len(inline) if isinstance(inline, dict) else 0,
                "model_id": str(custom.get("id") or ""),
                "model_label": str(custom.get("label") or ""),
                "output_kind": accepts,
                "note": ("节点自带完整工作流" if inline else "节点绑定了目录模型"),
            })
    return {"models": models, "workflows": files, "canvas_nodes": nodes,
            "canvases": canvases, "bind_targets": targets,
            "totals": {"models": len(models), "workflows": len(files),
                       "canvas_nodes": len(nodes), "canvases": len(canvases),
                       "bind_targets": len(targets)}}


def _kind_of_workflow_name(name: str) -> str:
    try:
        doc = workflows.load(name)
        return str((workflow_probe.pick_outputs(doc).get("primary") or {}).get("kind") or "unknown")
    except Exception:  # noqa: BLE001 - 单个坏模板不该让整个来源清单 500
        return "unknown"


def _node_accepts(node: dict) -> str:
    """这个画布节点能吃哪种产物：与前端 canvas-model-menu 的 kindOf 同口径。

    视频镜头 = minimax，语音 = voice，图片生成 = image（素材卡是 image 但没生成链路，
    绑定上去只会「绑成功、跑不了」，所以返回空串）。
    """
    kind = str(node.get("type") or "")
    if kind == "minimax":
        return "video"
    if kind == "voice":
        return "audio"
    if kind != "image":
        return ""
    if str(node.get("nodeKind") or "") == "asset":
        return ""
    if node.get("images") and not (node.get("imageModel") or node.get("customModel")):
        return ""     # 上传的素材图：没有生成链路
    return "image"


def source_document(ref: Any) -> tuple[dict, dict]:
    """ref 支持三种：{kind:'model',id} / {kind:'workflow',name} / {kind:'canvas_node',...}。"""
    ref = ref if isinstance(ref, dict) else {}
    kind = str(ref.get("kind") or "model")
    if kind == "model":
        model_id = str(ref.get("id") or "").strip()
        row = gen_catalog.model(model_id)
        if not row:
            raise ExchangeError(f"模型目录里没有 {model_id or '（空）'}，刷新页面再试")
        name = str(row.get("workflow") or "")
        if not name or row.get("endpoint"):
            raise ExchangeError(f"{model_id} 是云端模型，本地没有可导出的工作流文件")
        doc = workflows.load(name)
        meta = {"title": str(row.get("label") or model_id), "workflow": name,
                "source": "模型目录", "source_id": model_id}
    elif kind == "workflow":
        name = str(ref.get("name") or "").strip()
        if not name or not workflows.path_of(name).is_file():
            raise ExchangeError(f"找不到工作流文件：{name or '（空）'}")
        doc = workflows.load(name)
        meta = {"title": name.rsplit("/", 1)[-1].replace(".json", ""),
                "workflow": name, "source": "工作流文件", "source_id": name}
    elif kind == "canvas_node":
        canvas_id = str(ref.get("canvas_id") or "").strip()
        node_id = str(ref.get("node_id") or "").strip()
        try:
            canvas = canvas_store.load_canvas_any(canvas_id)
        except Exception as exc:  # noqa: BLE001 - 画布不存在/损坏都要变成一句人话
            raise ExchangeError(f"找不到画布 {canvas_id}，可能已删除或移进回收站") from exc
        node = next((item for item in canvas.get("nodes") or []
                     if isinstance(item, dict) and str(item.get("id") or "") == node_id), None)
        if not node:
            raise ExchangeError(f"画布里没有节点 {node_id or '（空）'}")
        inline = node.get("workflowInline")
        if isinstance(inline, dict) and inline:
            doc = _clone(inline)
            meta = {"title": str(node.get("title") or node.get("name") or node_id),
                    "workflow": "", "source": "画布节点内嵌工作流", "source_id": node_id}
        else:
            model_id = str((node.get("customModel") or {}).get("id") or "")
            row = gen_catalog.model(model_id) if model_id else None
            name = str((row or {}).get("workflow") or "")
            if not name:
                raise ExchangeError("这个节点既没有内嵌工作流，也没绑定目录模型，没有可导出的内容")
            doc = workflows.load(name)
            meta = {"title": str(node.get("title") or node.get("name") or node_id),
                    "workflow": name, "source": "画布节点绑定的模型", "source_id": model_id}
    else:
        raise ExchangeError(f"不认识的来源类型：{kind}")

    if not workflow_probe.is_api_format(doc):
        raise ExchangeError("取到的工作流不是 ComfyUI 的 API 格式（节点号 / class_type），无法导出")
    return doc, meta


# ---------------------------------------------------------------- 双向分析

def analyze(document: Any, profile: str = "") -> dict:
    """一次分析，两种读法：`summary` 给小白，`expert` 给高级用户。"""
    data = _as_json(document, "工作流")
    original_format = "api" if workflow_probe.is_api_format(data) else "ui"
    if original_format == "ui":
        # 允许 UI 格式：导入侧本来就吃两种格式，分析也得跟上
        try:
            data, _ = workflow_import.parse_document(data)
        except workflow_import.ImportFailure as exc:
            raise ExchangeError(f"读不懂这份工作流：{exc}") from exc
    try:
        preview = workflow_import.preview(data, title="互通分析", profile=profile)
    except workflow_import.ImportFailure as exc:
        raise ExchangeError(str(exc)) from exc

    contract = _build_contract(data, profile)
    kind = str((contract.get("outputs") or {}).get("primary", {}).get("kind") or "unknown")
    params = preview.get("params") or {}
    inputs = preview.get("inputs") or {}
    media_count = sum(int((decl or {}).get("max") or 0) for decl in inputs.values())
    media_names = [name for decl in inputs.values() for name in (decl.get("slots") or [])]

    warnings: list[dict] = []
    models_info = preview.get("models") or {}
    for item in models_info.get("missing") or []:
        warnings.append({"level": "error", "text": f"本机 ComfyUI 缺少模型权重：{item}",
                         "fix": "在 ComfyUI 里装好对应权重，或改成本机已有的文件名后重新导出"})
    for item in models_info.get("unmapped") or []:
        warnings.append({"level": "warn", "text": f"模板用了占位模型名：{item}",
                         "fix": "导入后可在 .env 配 SIMPLE_MODEL_MAP；导出时会换成本机真实文件名"})
    if models_info.get("checked") is False:
        warnings.append({"level": "info", "text": "执行端（ComfyUI）没连上，暂时无法核对权重",
                         "fix": "接通后再刷新一次分析，导入本身不受影响"})
    if not (contract.get("outputs") or {}).get("primary"):
        warnings.append({"level": "warn", "text": "没找到 SaveImage / SaveVideo / SaveAudio 输出节点",
                         "fix": "产物可能落不到 assets/output；在 ComfyUI 里加一个保存节点再导出"})
    for text in preview.get("notes") or []:
        warnings.append({"level": "info", "text": str(text), "fix": ""})
    if original_format == "ui":
        warnings.append({"level": "info", "text": "这是 ComfyUI 界面格式，已自动转换成 API 格式",
                         "fix": "下次可直接用「导出 (API 格式)」，少一次转换"})

    blocked = any(item["level"] == "error" for item in warnings)
    readiness = "block" if blocked else "warn" if warnings else "ready"
    headline = (f"这是一个出{KIND_LABEL.get(kind, kind)}的工作流，"
                f"共 {len(data)} 个节点，能调 {len(params)} 项")
    if media_count:
        headline += f"，需要 {media_count} 个参考素材"
    summary = {
        "headline": headline, "kind": kind, "kind_label": KIND_LABEL.get(kind, "未识别"),
        "node_count": len(data), "editable": len(params), "locked_count": len(preview.get("locked") or []),
        "media_count": media_count, "media_slots": media_names,
        "readiness": readiness,
        "bullets": [
            f"产物类型：{KIND_LABEL.get(kind, kind)}",
            f"可调参数：{len(params)} 项（" + ("、".join(list(params)[:5]) or "无") +
            ("…" if len(params) > 5 else "") + "）",
            f"参考素材：{media_count} 个" + ("（" + "、".join(media_names[:3]) + "）" if media_names else ""),
            f"模板固定：{len(preview.get('locked') or [])} 项，接入后不可改",
        ],
    }
    entries: list[dict] = []
    try:
        entries = workflow_spec.describe(workflow_spec.parse(contract)).get("params") or []
    except ValueError as exc:
        # 契约解析失败不该把「这份工作流是干什么的」也一起吞掉：分析页照样要能看，
        # 只是把问题摆到 warnings 里，并提示去专家模式改契约。
        warnings.append({"level": "error", "text": f"契约解析失败：{exc}",
                         "fix": "在专家模式里改契约 JSON，或重新导出一份 .config.json 再试"})
        blocked = True
        readiness = "block"
    if blocked:
        summary["readiness"] = "block"
    return {
        "summary": summary, "warnings": warnings, "readiness": readiness,
        "params": params, "inputs": inputs, "locked": preview.get("locked") or [],
        "models": models_info, "format": original_format,
        "report": preview.get("report") or "", "notes": preview.get("notes") or [],
        "expert": {
            "profile": str(contract.get("profile") or ""),
            "nodes": _node_table(data, contract),
            "contract": contract,
            "entries": entries,
        },
        "workflow": data,
    }


def _build_contract(workflow: dict, profile: str = "") -> dict:
    """analyze / export 都要看一眼完整契约；失败时给空契约，不把分析整个打断。

    走 `workflow_import.build_contract` 是为了和「真正导入时会写成什么样」完全一致：
    那里会把反推出来但不合规的 custom 条目降级成 locked，分析页看到的可调项就是
    导入后能用的可调项，不会出现「分析说有 3 项、导入后只剩 2 项」。
    """
    try:
        workflow_build.take_notes()
        contract, _ = workflow_import.build_contract(workflow, "analysis", "互通分析", profile)
        return contract
    except Exception:  # noqa: BLE001
        return {"spec_version": workflow_spec.SPEC_VERSION, "title": "互通分析",
                "profile": profile, "outputs": workflow_probe.pick_outputs(workflow),
                "locked": [], "standard": [], "custom": []}


def _node_table(workflow: dict, contract: dict) -> list[dict]:
    """专家模式的节点表：谁是什么、被谁连、字段归哪一层。"""
    layers: dict[tuple[str, str], str] = {}
    for bucket in ("standard", "custom", "locked"):
        for item in contract.get(bucket) or []:
            layers[(str(item.get("node")), str(item.get("input")))] = bucket
    outputs = {str(item.get("node")) for item in
               ((contract.get("outputs") or {}).get("all") or [])}
    primary = str(((contract.get("outputs") or {}).get("primary") or {}).get("node") or "")
    rows = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        klass = str(node.get("class_type") or "")
        ins = node.get("inputs") or {}
        links = [str(v[0]) for v in ins.values()
                 if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)]
        role = ("output" if node_id == primary or node_id in outputs else
                "loader" if any(x in klass for x in ("Load", "Loader")) else
                "sampler" if "Sampler" in klass else "other")
        rows.append({
            "id": str(node_id), "class_type": klass, "role": role,
            "title": str((node.get("_meta") or {}).get("title") or ""),
            "inputs": {str(k): _short(v) for k, v in ins.items()},
            "links": sorted(set(links)),
            "fields": [{"name": str(k), "value": _short(v), "layer": layers.get((str(node_id), str(k)), "free")}
                       for k, v in ins.items() if not isinstance(v, list)],
        })
    return rows


# ---------------------------------------------------------------- 导出

def export(ref: Any, options: Optional[dict] = None) -> dict:
    """把画布里的工作流变成 ComfyUI 能直接打开/提交的一份 API JSON。"""
    opt = options if isinstance(options, dict) else {}
    doc, meta = source_document(ref)
    work = _clone(doc)
    notes: list[str] = []

    if opt.get("workflow_json"):
        # 专家模式里手改过的 JSON 优先：所见即所得，别再拿服务端缓存覆盖掉
        work = _as_json(opt["workflow_json"], "编辑后的工作流")
        notes.append("使用了专家模式里编辑后的工作流 JSON")

    # 规范化可选参数（与应用页同一套语义名 + 分辨率下拉）。留空即用模板默认，
    # 勾了才写进节点；落点逐项回报，避免「导出成功但参数其实没生效」。
    normalized = opt.get("normalized_params")
    has_normalized = isinstance(normalized, dict) and bool(normalized)
    param_report: dict = {"applied": [], "skipped": [], "values": {}, "kind": ""}
    described: Optional[dict] = None
    if has_normalized:
        described = export_params.describe_document(work, meta, ref)
        try:
            param_report = export_params.apply_to(work, meta, normalized, ref)
        except export_params.ParamError as exc:
            raise ExchangeError(str(exc)) from exc
        notes.append(f"写入 {len(param_report['applied'])} 个节点字段"
                     f"（页面选了 {len(normalized)} 项规范化参数；分辨率会展开成多个字段）")
        for item in param_report["skipped"]:
            notes.append(f"参数 {item['name']} 没写进去：{item['reason']}")

    # 顺序有讲究：固化参数要在「裁剪节点」之前做，否则参数对应的节点已被删掉，
    # 就会静默写出「0 个参数生效」。手工 edits 放最后，保证所见即所得。
    params = opt.get("params")
    if opt.get("freeze_params") and isinstance(params, dict) and params:
        applied = _freeze(work, meta.get("workflow") or "", params)
        notes.append(f"把 {applied}/{len(params)} 个参数当前值固化进节点")

    keep = opt.get("nodes")
    if isinstance(keep, list) and keep:
        wanted = {str(item) for item in keep}
        missing = sorted(wanted - set(work))
        if missing:
            raise ExchangeError("要保留的节点里有的已经不存在了：" + "、".join(missing[:6]))
        work = {key: value for key, value in work.items() if key in wanted}
        dropped = _prune_links(work, wanted)
        notes.append(f"只保留 {len(work)} 个节点" + (f"，清掉 {dropped} 条悬空连线" if dropped else ""))

    edits = opt.get("edits")
    if isinstance(edits, dict) and edits:
        count = 0
        for node_id, patch in edits.items():
            node = work.get(str(node_id))
            if not isinstance(node, dict) or not isinstance(patch, dict):
                continue
            for name, value in patch.items():
                node.setdefault("inputs", {})[str(name)] = value
                count += 1
        notes.append(f"应用了 {count} 处节点改动")

    if opt.get("strip_private", True):
        removed = 0
        for node in work.values():
            if not isinstance(node, dict):
                continue
            for key in PRIVATE_NODE_KEYS:
                if key in node:
                    node.pop(key)
                    removed += 1
        if removed:
            notes.append(f"去掉 {removed} 处画布/界面私有字段（_meta 等）")

    unresolved = workflow_models.unresolved(work)
    if opt.get("localize", True):
        work = workflow_models.localize(work)
        left = workflow_models.unresolved(work)
        notes.append("已把模型占位符换成本机真实文件名" if unresolved else "模板没有占位符，无需替换")
        if left:
            notes.append("仍有未映射的占位符：" + "、".join(left) + "（到 ComfyUI 里需手动选模型）")
    elif unresolved:
        notes.append("保留了占位符：" + "、".join(unresolved) + "（ComfyUI 里要换成实际权重名）")

    contract_text = ""
    if opt.get("include_contract"):
        cfg = meta.get("workflow") or ""
        if cfg:
            try:
                raw = workflow_spec.load(cfg).get("raw") or {}
            except Exception:  # noqa: BLE001
                raw = _build_contract(work)
        else:
            raw = _build_contract(work)
        if opt.get("contract_json"):
            raw = _as_json(opt["contract_json"], "编辑后的契约")
            notes.append("使用了专家模式里编辑后的契约")
        if has_normalized or opt.get("include_ui_params"):
            if described is None:
                described = export_params.describe_document(work, meta, ref)
            raw = {**raw, "ui_params": export_params.declarations(described)}
            notes.append("契约写入 ui_params，导回本画布能复原同一套参数下拉")
        contract_text = json.dumps(raw, ensure_ascii=False, indent=2)
        notes.append("附带 .config.json，导回本画布时参数映射可直接沿用")

    text = json.dumps(work, ensure_ascii=False, indent=2)
    safe = SAFE_NAME.sub("-", str(opt.get("filename") or meta["title"])).strip("-.")[:60]
    filename = (safe or "workflow") + ".api.json"

    # 参数卡：ComfyUI 的 API JSON 顶层每个键都会被当节点，绝不往里塞自定义元数据。
    # 这张卡单独成文件，记录这次选了什么、还有哪些档位、落到哪个节点。
    want_card = opt.get("include_param_card")
    if want_card is None:
        want_card = has_normalized
    param_card_text = ""
    if want_card:
        if described is None:
            described = export_params.describe_document(work, meta, ref)
        param_card_text = export_params.dumps(
            export_params.card(filename, described, param_report))
        notes.append("附带 .params.json 参数卡，标出每个参数在 ComfyUI 里对应的节点")

    # 回导自检：导出的东西再喂回分析器，确认不会变成一份「读不懂的 JSON」
    try:
        check = analyze(work)
        selfcheck = {"ok": True, "kind": check["summary"]["kind_label"],
                     "editable": check["summary"]["editable"],
                     "nodes": check["summary"]["node_count"],
                     "note": "这份文件导回本画布仍能识别出参数与输出节点"}
    except ExchangeError as exc:
        selfcheck = {"ok": False, "note": f"回导自检没通过：{exc}"}

    return {
        "filename": filename, "workflow": work, "workflow_json": text,
        "contract_json": contract_text, "contract_filename": filename.replace(".api.json", ".config.json"),
        "param_card_json": param_card_text,
        "param_card_filename": filename.replace(".api.json", ".params.json"),
        "param_report": param_report,
        "meta": meta, "notes": notes, "selfcheck": selfcheck,
        "howto": [
            "在 ComfyUI 里：菜单 → 工作流 → 打开（或把文件拖进画布），选这份 .api.json",
            "页面上选的参数已经写进节点，打开就能直接排队；要改值照 .params.json 里标的节点号改",
            "API 格式对应 ComfyUI 的「导出 (API 格式)」；要在界面里继续连线，请用 ComfyUI 的 UI 格式另存",
            "模型权重、LoRA、输入图片的文件名用的是本机名字，换机器后要在 ComfyUI 里重选一次",
        ],
    }


def _prune_links(workflow: dict, keep: set[str]) -> int:
    """只保留选中的节点后，把指向被删节点的连线引用换成空，避免 ComfyUI 报断线。"""
    dropped = 0
    for node in workflow.values():
        if not isinstance(node, dict):
            continue
        for name, value in list((node.get("inputs") or {}).items()):
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) \
                    and str(value[0]) not in keep:
                node["inputs"].pop(name)
                dropped += 1
    return dropped


def _freeze(workflow: dict, workflow_name: str, params: dict) -> int:
    """把对外参数名（prompt / seed / aspect_ratio…）按契约换算后写回节点。"""
    try:
        spec = workflow_spec.load(workflow_name) if workflow_name else workflow_spec.parse(_build_contract(workflow))
    except Exception:  # noqa: BLE001
        spec = workflow_spec.parse(_build_contract(workflow))
    entries = spec.get("entries") or {}
    count = 0
    for name, value in params.items():
        entry = entries.get(str(name))
        if not entry:
            continue
        try:
            clean = workflow_vars.coerce(dict(entry["def"]), value)
            real = workflow_vars.scale_value(entry.get("scale") or {"kind": "identity"}, clean)
        except Exception:  # noqa: BLE001 - 单个值不合法不该毁掉整次导出
            continue
        node = workflow.get(str(entry["node"]))
        if not isinstance(node, dict):
            continue
        node.setdefault("inputs", {})[str(entry["input"])] = real
        count += 1
    return count


# ---------------------------------------------------------------- 绑定到画布

def bind(canvas_id: str, node_id: str, model_id: str,
         base_updated_at: int = 0) -> dict:
    """导入完成后把模型绑到画布节点，写的是画布基线认识的 `customModel`。

    写入走 `canvas_store.save_nodes`：只提交 nodes（patch 语义，不整份覆盖画布），
    并带 `base_updated_at` 过乐观锁。base 优先用调用方手里的画布快照；没传就用自己
    读到的 updated_at 兜底，这样「读完之后有别人保存过」也会撞冲突而不是被静默盖掉。
    返回新的 updated_at，前端可据此同步自己的保存基线。
    """
    cid, nid = str(canvas_id or "").strip(), str(node_id or "").strip()
    mid = str(model_id or "").strip()
    if not cid or not nid or not mid:
        raise ExchangeError("绑定需要 canvas_id、node_id 和 model_id 三个参数")
    row = gen_catalog.model(mid)
    if not row:
        raise ExchangeError(f"模型目录里没有 {mid}，先接入模型再绑定")
    label = row.get("label") or mid
    if row.get("enabled") is False:
        raise ExchangeError(f"模型 {label} 已停用：去「模型接入」页重新开启后再绑定")
    try:
        canvas = canvas_store.load_canvas_any(cid)
    except Exception as exc:  # noqa: BLE001
        raise ExchangeError(f"找不到画布 {cid}，可能已删除或移进回收站") from exc
    if canvas.get("deleted_at"):
        raise ExchangeError(f"画布 {cid} 在回收站里，先恢复再绑定")
    node = next((item for item in canvas.get("nodes") or []
                 if isinstance(item, dict) and str(item.get("id") or "") == nid), None)
    if not node:
        raise ExchangeError(f"这台画布里没有节点 {nid}，回画布选中一个镜头节点再试")
    # 绑定按产物类型匹配节点：视频镜头（minimax）/ 图片生成节点 / 语音节点
    # 各吃各的。以前这里一律要求视频，图片模型虽然已经能接了也得先绑到视频节点，
    # 属于补丁层打通三类节点后遗留的过期限制。
    output_kind = str(row.get("kind") or "")
    produced = ("video" if "video" in output_kind else
                "audio" if "audio" in output_kind else
                "image" if "image" in output_kind else "")
    accepts = _node_accepts(node)
    if not accepts:
        raise ExchangeError(
            f"节点 {nid} 不是生成节点（素材 / 提示词节点接不住模型）。"
            "请选视频镜头、图片生成或语音节点")
    if produced and accepts != produced:
        want = {"video": "视频镜头", "image": "图片生成", "audio": "语音"}.get(produced, produced)
        have = {"video": "视频镜头", "image": "图片生成", "audio": "语音"}.get(accepts, accepts)
        raise ExchangeError(
            f"{label} 出的是{want}产物，这台节点是{have}节点，接不住。"
            "换一个同类型的节点，或到「模型应用」页单独运行")
    node["customModel"] = {"id": mid, "label": label, "kind": produced or accepts}
    try:
        base = int(base_updated_at or canvas.get("updated_at") or 0)
    except (TypeError, ValueError):
        base = int(canvas.get("updated_at") or 0)
    try:
        saved = canvas_store.save_nodes(cid, {
            "nodes": canvas.get("nodes") or [],
            "base_updated_at": base,
        })
    except HTTPException as exc:
        detail = exc.detail
        message = (detail.get("message") if isinstance(detail, dict) else str(detail))
        raise ExchangeError(message or "这台画布在别处被改过了，刷新后再绑一次") from exc
    return {"ok": True, "canvas_id": cid, "node_id": nid, "model_id": mid,
            "label": label,
            "base_updated_at": base,
            "updated_at": int(saved.get("updated_at") or 0),
            "open": f"/h3/{cid}",
            "note": "已绑定。回画布刷新一下就能看到；画布若正开着，"
                    "刷新也会把保存基线同步到最新，避免旧快照再存时被 409 挡下"}
