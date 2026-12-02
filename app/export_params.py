# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 协议/分类/变量表本身是数据，审计跳过
"""从页面导出的 ComfyUI 工作流，也要能用「规范化、可选、下拉」的参数方式。

背景
----
模型应用页已经把参数收敛成一组语义名（prompt / negative_prompt / seed / steps /
cfg）外加一个统一的 `resolution` 下拉，留空即按模板默认。但互通中心的导出页原先只有
一个让专家手填 JSON 的「固化参数」输入框 —— 导出去的文件里参数仍散落在十几个节点里，
在 ComfyUI 里改一次要翻半天，小白更是完全不知道哪些能改。

本模块把同一套参数规范搬到导出侧，做三件事：

  1. `describe_document()` —— 针对任意来源（模型 / 文件 / 画布内嵌图）列出可用参数，
     带 label、类型、可选档位（分辨率下拉直接复用 `gen_resolutions.presets()`）、
     当前值、以及真正会写到哪个节点的哪个输入。**扫不到落点的一律标灰**，杜绝假生效。
  2. `apply_to()` —— 把页面上选中的参数展开（分辨率 → 契约变量或节点补丁）后，
     直接写进导出的 API 节点图；每个参数的落点都进报告，写不进去的明确回报。
  3. `card()` / `declarations()` —— 随文件附一张 `.params.json` 参数卡，并把参数声明
     写进附带的 `.config.json` 的 `ui_params` 段。参数卡记录「这次用了什么、还有哪些
     档位、落在哪个节点」，在 ComfyUI 里照着改节点值即可；导回本画布时下拉能复原。

红线：ComfyUI 的 API JSON 顶层每个键都会被当成节点，**不往里面塞任何自定义键**。
参数值只写进真实节点的 inputs，元数据一律放随附文件，保证导出的文件 ComfyUI 能打开。
"""
from __future__ import annotations

import json
from typing import Any, Optional

from . import gen_catalog, gen_resolutions, gen_semantic, workflow_spec, workflow_vars

CARD_SCHEMA = "workflow-param-card/v1"
RESOLUTION = gen_resolutions.PARAM

# 顺序即页面上的顺序；与模型应用页的语义名保持一致，不另起一套叫法。
CORE_DEFS: list[dict] = [
    {"name": "prompt", "label": "提示词", "type": "textarea", "group": "内容",
     "hint": "正向提示词；留空 = 用模板里原来那句"},
    {"name": "negative_prompt", "label": "反向提示词", "type": "textarea", "group": "内容",
     "hint": "没有独立负面槽的工作流会自动置灰"},
    {"name": RESOLUTION, "label": "分辨率", "type": "select", "group": "尺寸",
     "hint": "留空 = 完全不改尺寸；选了才写进宽高节点"},
    {"name": "seed", "label": "随机种子", "type": "int", "group": "采样",
     "hint": "固定种子便于复现；留空 = 模板默认"},
    {"name": "steps", "label": "采样步数", "type": "int", "group": "采样",
     "hint": "留空 = 模板默认；turbo 模型一般 4–8 步"},
    {"name": "cfg", "label": "引导强度", "type": "float", "group": "采样",
     "hint": "留空 = 模板默认"},
]
CORE_NAMES = {item["name"] for item in CORE_DEFS}
# 分辨率展开出来的内部量，不重复出现在「更多参数」里
SIZE_INTERNALS = {"width", "height", "aspect_ratio", "megapixels"}


class ParamError(ValueError):
    """规范化参数取值不合法或找不到落点。"""


# ---------------------------------------------------------------- 落点解析

def load_entries(work: dict, meta: dict) -> dict:
    """只认真实契约；没有契约就返回空表，交给语义扫描兜底，不自行反推契约。"""
    name = str((meta or {}).get("workflow") or "")
    if not name:
        return {}
    try:
        return workflow_spec.load(name).get("entries") or {}
    except Exception:  # noqa: BLE001 - 契约缺失/损坏不该让导出页 500
        return {}


def kind_of(ref: Any, work: dict) -> str:
    """图片 / 视频 / 音频：决定分辨率下拉给哪套档位。"""
    if isinstance(ref, dict) and str(ref.get("kind") or "") == "model":
        row = gen_catalog.model(str(ref.get("id") or "")) or {}
        declared = str(row.get("output_kind") or "")
        if declared:
            return declared
        raw = str(row.get("kind") or "")
        if raw:
            return "video" if "video" in raw else "audio" if "audio" in raw else "image"
    classes = {str(node.get("class_type") or "") for node in (work or {}).values()
               if isinstance(node, dict)}
    if any(item.startswith("MiniMaxH3") or "Video" in item for item in classes):
        return "video"
    if any("Audio" in item for item in classes):
        return "audio"
    return "image"


def _current(work: dict, node: str, field: str) -> Any:
    value = ((work.get(node) or {}).get("inputs") or {}).get(field)
    if isinstance(value, (list, tuple)):
        return "→ " + str(value[0])
    return value


def _limits(defn: dict) -> dict:
    out: dict = {}
    for key in ("min", "max", "step"):
        if defn.get(key) is not None:
            out[key] = defn[key]
    options = defn.get("options") or []
    if options:
        out["options"] = [{"value": str(item), "label": str(item)} for item in options]
    return out


def _short(value: Any) -> Any:
    if isinstance(value, str) and len(value) > 120:
        return value[:120] + "…"
    return value


# ---------------------------------------------------------------- 参数清单

def describe_document(work: dict, meta: dict, ref: Any = None) -> dict:
    """给导出页画参数面板：每项都带可用性与真实落点。"""
    work = work if isinstance(work, dict) else {}
    entries = load_entries(work, meta or {})
    mapping = gen_semantic.scan_nodes(work)
    kind = kind_of(ref, work)
    res = gen_resolutions.describe_document(work, entries, kind)

    table = workflow_vars.workflow_vars()
    params: list[dict] = []
    for decl in CORE_DEFS:
        name = decl["name"]
        row = {**decl, "default": "", "placeholder": "按模板默认（不改）",
               "required": False, "optional": True, "options": [], "source": "",
               "available": False, "target": "", "current": "", "reason": ""}
        if name == RESOLUTION:
            usable = res["mode"] in ("vars", "node_patch")
            row["available"] = usable
            row["source"] = "contract" if res["mode"] == "vars" else "node"
            row["target"] = "、".join(res["targets"]) or "—"
            row["options"] = (gen_resolutions.rows_of(
                res["preset_kind"] or "image", str((meta or {}).get("workflow") or ""),
                gen_resolutions.params_from_entries(entries)) if usable else [])
            row["hint"] = res["note"] + "；留空 = 不改尺寸"
            row["reason"] = "" if usable else res["note"]
        else:
            defn = dict(table.get(name) or {})
            row.update({key: value for key, value in _limits(defn).items()
                        if key in ("min", "max", "step")})
            if name in entries:
                entry = entries[name]
                row.update(_limits(dict(entry.get("def") or {})))
                node, field = str(entry["node"]), str(entry["input"])
                row.update({"available": True, "source": "contract",
                            "target": node + "." + field,
                            "current": _current(work, node, field),
                            "reason": ""})
                row["label"] = str((entry.get("def") or {}).get("label") or row["label"])
            elif name in mapping:
                node, field = mapping[name]
                row.update({"available": True, "source": "semantic",
                            "target": node + "." + field,
                            "current": _current(work, node, field), "reason": ""})
            else:
                row["reason"] = "这份工作流里找不到对应的节点或契约变量"
            if row["current"] not in (None, ""):
                row["placeholder"] = "按模板默认（当前 " + str(_short(row["current"])) + "）"
        params.append(row)

    # 契约里其余对外变量收进「更多参数」，仍保持「留空即不改」
    advanced: list[dict] = []
    for name, entry in sorted(entries.items()):
        if name in CORE_NAMES or name in SIZE_INTERNALS:
            continue
        defn = dict(entry.get("def") or {})
        node, field = str(entry["node"]), str(entry["input"])
        advanced.append({
            "name": name, "label": str(defn.get("label") or name),
            "type": "select" if defn.get("options") else ("int" if defn.get("type") == "int"
                     else "float" if defn.get("type") == "float" else "text"),
            "group": "更多参数", "source": "contract", "available": True,
            "optional": not bool(entry.get("required")), "required": bool(entry.get("required")),
            "default": "", "placeholder": "按模板默认（不改）",
            "target": node + "." + field, "current": _current(work, node, field),
            "hint": str(defn.get("note") or "契约里登记的对外变量"),
            "reason": "", **_limits(defn),
        })

    usable = sum(1 for row in params + advanced if row["available"])
    return {
        "schema": CARD_SCHEMA,
        "title": str((meta or {}).get("title") or "工作流"),
        "source": str((meta or {}).get("source") or ""),
        "workflow": str((meta or {}).get("workflow") or ""),
        "kind": kind,
        "params": params, "advanced": advanced,
        "resolution": {"mode": res["mode"], "preset_kind": res["preset_kind"],
                       "targets": res["targets"], "note": res["note"]},
        "available": usable, "total": len(params) + len(advanced),
        "note": "全部可选：留空就用模板默认值，只有填了的参数才会写进导出的工作流。",
        "howto": [
            "在下面选好参数，勾上「写进导出的工作流」，点生成 —— 值会直接落到 ComfyUI 节点里",
            "下载的 .params.json 是参数卡：记录这次用了什么、还有哪些档位、改哪个节点，ComfyUI 不读取它",
            "回导本画布时，勾选「附带契约」会把这份下拉声明一起带走，导回来参数面板原样复原",
        ],
    }


def declarations(described: dict) -> dict:
    """写进 .config.json 的 `ui_params` 段：让回导后下拉能复原。"""
    def slim(row: dict) -> dict:
        return {key: row.get(key) for key in
                ("name", "label", "type", "group", "source", "available",
                 "target", "options", "min", "max", "step", "placeholder", "hint")
                if row.get(key) not in (None, "", [], False) or key == "available"}
    return {"schema": CARD_SCHEMA,
            "kind": described.get("kind"),
            "params": [slim(row) for row in
                       (described.get("params") or []) + (described.get("advanced") or [])]}


# ---------------------------------------------------------------- 落地

def apply_to(work: dict, meta: dict, values: dict, ref: Any = None) -> dict:
    """把选定的规范化参数写进节点图，返回 applied / skipped 明细。

    优先顺序：契约变量 → 语义节点 → 节点补丁。写不进去的不静默吞掉，全部进 skipped，
    由导出页把原因原样显示给用户（这是之前「参数假生效」踩过的坑）。
    """
    if not isinstance(work, dict):
        raise ParamError("工作流不是一份有效的节点图")
    entries = load_entries(work, meta or {})
    mapping = gen_semantic.scan_nodes(work)
    kind = kind_of(ref, work)
    picked = {str(key): value for key, value in (values or {}).items()
              if value not in (None, "", [])}
    if not picked:
        return {"applied": [], "skipped": [], "values": {}, "kind": kind}

    merged: dict[str, Any] = {}
    raw_size = picked.pop(RESOLUTION, None)
    if raw_size not in (None, ""):
        try:
            expanded = gen_resolutions.expand_document(
                work, entries, kind, raw_size,
                workflow=str((meta or {}).get("workflow") or ""))
        except gen_resolutions.ResolutionError as exc:
            raise ParamError(str(exc)) from exc
        for key, value in expanded.items():
            merged.setdefault(str(key), value)
        merged[RESOLUTION] = raw_size      # 仅用于报告，落地时不参与
    for key, value in picked.items():
        merged.setdefault(key, value)

    applied: list[dict] = []
    skipped: list[dict] = []
    for name, value in merged.items():
        if name == RESOLUTION:
            continue
        targets: list[tuple[str, str, Any]] = []
        source = ""
        if name in entries:
            entry = entries[name]
            try:
                clean = workflow_vars.coerce(dict(entry["def"]), value)
                real = workflow_vars.scale_value(entry.get("scale") or {"kind": "identity"}, clean)
            except Exception as exc:   # noqa: BLE001 - 单个值不合法只跳过这一项
                skipped.append({"name": name, "value": _short(value),
                                "reason": "取值不合法：" + str(exc)})
                continue
            targets.append((str(entry["node"]), str(entry["input"]), real))
            source = "契约变量"
        elif name in mapping and not isinstance(value, dict):
            node, field = mapping[name]
            targets.append((node, field, value))
            source = "语义节点"
        elif isinstance(value, dict) and name in work:
            targets.extend((name, str(key), item) for key, item in value.items())
            source = "节点补丁"
        else:
            skipped.append({"name": name, "value": _short(value),
                            "reason": "这份工作流里找不到对应的契约变量或节点"})
            continue

        written: list[dict] = []
        for node, field, real in targets:
            item = work.get(node)
            if not isinstance(item, dict):
                skipped.append({"name": name, "value": _short(value),
                                "reason": "节点 " + node + " 已被裁剪掉"})
                continue
            item.setdefault("inputs", {})[field] = real
            written.append({"node": node, "input": field, "value": _short(real)})
        if written:
            applied.append({"name": name, "value": _short(value), "source": source,
                            "targets": written})
    return {"applied": applied, "skipped": skipped, "values": dict(values or {}),
            "kind": kind}


def card(filename: str, described: dict, report: dict) -> dict:
    """随文件下载的参数卡：ComfyUI 不读它，只给人查档位与落点。"""
    options = {RESOLUTION: [dict(item) for item in
                            next((row["options"] for row in described.get("params") or []
                                  if row["name"] == RESOLUTION), [])]}
    return {
        "schema": CARD_SCHEMA,
        "workflow": filename,
        "title": described.get("title") or "",
        "kind": described.get("kind") or "",
        "source": described.get("source") or "",
        "note": "参数值已经写进 .api.json 的节点里；本卡只记录这次用了哪些规范化参数、"
                "还有哪些可选档位、对应哪个节点。ComfyUI 不读取本文件。",
        "chosen": report.get("values") or {},
        "selected": report.get("applied") or [],
        "skipped": report.get("skipped") or [],
        "options": options,
        "available_params": [{"name": row["name"], "label": row["label"],
                              "available": row["available"], "target": row["target"]}
                             for row in (described.get("params") or [])
                             + (described.get("advanced") or [])],
        "howto": described.get("howto") or [],
    }


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
