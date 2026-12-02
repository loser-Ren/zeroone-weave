# -*- coding: utf-8 -*-
"""参数面板设计器：把 ComfyUI 的几十上百个输入，收成「开放 / 固定 / 不暴露」三态。

三个问题，三个答案
------------------
1. 「原 ComfyUI 有很多变量，平台上怎么改？」
   `catalog()` 把每个可写输入逐个列出来（连线输入单独标 `wired`，不参与），
   设计器里对每一项给处置：开放 → 用户可调；固定 → 值冻结；不暴露 → 保持模板原值。
2. 「怎么固定一些变量？」
   `mode=fixed` 编译进契约 locked 层。锁定的字段每次提交都会被 `enforce_locked`
   写回，外部想用同名字段覆盖会被 `workflow_spec.normalize` 直接拒绝。
3. 「怎么像 ComfyUI 画布那样图形化？」
   `catalog()` 同时给 nodes / links / depth，前端按上游深度把节点排成左右分列的
   卡片与连线；「简化面板」由 `panel_of()` 从同一份设计直接渲染，所见即所得。

只做编排，不新造语义：标准变量仍取自 `workflows/_spec/standard_vars.json`，自定义
参数仍走 `workflow_custom` 的目录与配额，固定层仍是 `locked`。设计器的产物就是一份
普通契约（spec v2 + 一个只影响展示的 `ui` 段），ComfyUI 侧、应用页、画布都按老规矩读。

配额是硬约束，不是设计器偷懒：标准变量槽位 24 个、自定义 3 个。放开再多，前端就退化成
ComfyUI 画布本身；所以超出配额的一律降级为「固定」并写明原因，而不是悄悄丢掉。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any, Optional

from . import (gen_resolutions, gen_semantic, gen_standard, workflow_build,
               workflow_custom, workflow_probe, workflow_spec, workflow_vars)

SCHEMA = "workflow-param-panel/v1"
UI_VERSION = 1
MODES = ("open", "fixed", "hidden")
CUSTOM_ID_RE = re.compile(r"^c_[a-z][a-z0-9_]{1,29}$")
ROLE_LABEL = {
    "model": "模型", "text": "文本", "media": "素材", "sample": "采样",
    "size": "尺寸", "post": "后处理", "output": "输出", "other": "其他",
}
# 判定顺序即优先级：输出/素材先认，免得 SaveImage 被 "Image" 后缀认成后处理
ROLE_RULES = (
    ("output", ("SaveImage", "SaveVideo", "SaveAudio", "PreviewImage", "VHS_VideoCombine")),
    ("media", ("LoadImage", "LoadVideo", "LoadAudio", "VHS_LoadVideo", "LoadDiffusion")),
    ("text", ("CLIPTextEncode", "PrimitiveString", "String Literal", "Text Multiline")),
    ("model", ("CheckpointLoader", "LoraLoader", "UNETLoader", "CLIPLoader",
               "VAELoader", "DualCLIPLoader", "ModelSampling")),
    ("sample", ("KSampler", "SamplerCustom", "MiniMaxH3")),
    ("size", ("EmptyLatent", "SD3Latent", "SdxlLatent", "ImageScale", "Resize", "LatentUpscale")),
    ("post", ("Upscale", "Detailer", "ColorCorrect", "GrowMask")),
)
GROUP_FALLBACK = {"text": "文本", "media": "媒体输入", "size": "尺寸", "time": "时长与帧",
                  "sampling": "采样", "post": "后处理", "other": "其他"}
# 这几个名字是「入口级」参数，简化面板里固定排在最前
CORE_ORDER = ("prompt", "negative_prompt", "resolution", "seed", "steps", "cfg")


class PanelError(ValueError):
    """设计稿不合法（配额、命名、固定值与锁定层冲突等）。"""


# ---------------------------------------------------------------- 小工具

def _atomic_write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _natural(value: str) -> tuple:
    return tuple(int(part) if part.isdigit() else part
                 for part in re.split(r"(\d+)", str(value)))


def _short(value: Any, limit: int = 42) -> Any:
    if isinstance(value, list):
        return "← " + str(value[0]) if value else "—"
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    return value


def _raw(value: Any, limit: int = 4000) -> Any:
    """给「固定」用的原值：不能拿展示用的截断串去写 locked，否则固定下来的是半句话。"""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit]
    return value


def _role_of(class_type: str) -> str:
    klass = str(class_type or "")
    for role, hints in ROLE_RULES:
        if any(hint in klass for hint in hints):
            return role
    return "other"


def _group_labels() -> dict:
    """标准变量字典里的分组标题；缺文件时用内置兜底，不让设计器打不开。"""
    try:
        with open(workflow_vars.vars_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
        groups = data.get("groups") or {}
    except (OSError, json.JSONDecodeError):
        groups = {}
    out = dict(GROUP_FALLBACK)
    out.update({str(key): str(val) for key, val in groups.items()})
    return out


def _type_of(value: Any) -> str:
    if isinstance(value, bool):
        return "switch"
    if isinstance(value, (int, float)):
        return "number"
    return "text"


def _widget_of(kind: str, name: str, options: list) -> str:
    if options:
        return "select"
    if kind == "switch":
        return "switch"
    if kind == "number":
        return "number"
    if name in ("prompt", "negative_prompt"):
        return "textarea"
    return "text"


def _depths(work: dict) -> dict[str, int]:
    """节点在上游链上的深度：卡片分列就用它，纯图论，不猜节点号。"""
    depth: dict[str, int] = {}

    def visit(node_id: str, stack: set) -> int:
        if node_id in depth:
            return depth[node_id]
        if node_id in stack:
            return 0
        stack.add(node_id)
        node = work.get(node_id) or {}
        ups = [str(item[0]) for item in (node.get("inputs") or {}).values()
               if isinstance(item, list) and len(item) == 2 and str(item[0]) in work]
        depth[node_id] = 0 if not ups else 1 + max(visit(up, stack) for up in ups)
        stack.discard(node_id)
        return depth[node_id]

    for node_id in work:
        visit(str(node_id), set())
    return depth


def _config_path(workflow_name: str):
    from .workflows import path_of

    wf_path = path_of(workflow_name)
    return wf_path.with_name(wf_path.stem + ".config.json")


def read_contract(workflow_name: str) -> Optional[dict]:
    """读工作流同名 .config.json 的原始内容；没有或损坏都返回 None（设计器还能用建议模式）。"""
    if not workflow_name:
        return None
    try:
        path = _config_path(workflow_name)
    except Exception:  # noqa: BLE001 - 非法名字交给上层给 400
        return None
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- 变量清单

def _entry_index(spec: dict) -> dict[tuple[str, str], dict]:
    return {(entry["node"], entry["input"]): entry
            for entry in (spec.get("entries") or {}).values()}


def _locked_index(spec: dict) -> dict[tuple[str, str], dict]:
    return {(item["node"], item["input"]): item
            for item in (spec.get("locked") or [])}


def route_control(routes: list, options: list) -> dict:
    """「输出路数」虚拟控件：与尺寸控件同构，不进契约（它裁的是节点图）。"""
    where = "、".join(f"{row['label']}（{row['node']}）" for row in routes)
    return {
        "name": "output_route", "label": "输出", "type": "select", "group": "output",
        "options": [dict(item) for item in options], "default": "both", "placeholder": "",
        "hint": f"检测到 {len(routes)} 路结果：{where}；选「关闭二采」会整条裁掉二采链路，"
                "真的少跑一次采样，不只是少显示一张图",
        "derived": [],
    }


def catalog(work: dict, meta: Optional[dict] = None, contract: Optional[dict] = None,
            profile: str = "") -> dict:
    """列出每个可写输入 + 图结构 + 当前处置，供设计器一次渲染完。"""
    work = work if isinstance(work, dict) else {}
    meta = meta or {}
    cfg = contract if isinstance(contract, dict) and contract else read_contract(
        str(meta.get("workflow") or ""))
    warns: list[str] = []
    try:
        spec = workflow_spec.parse(cfg or {})
    except Exception as exc:  # noqa: BLE001 - 坏契约不该让设计器 500，降级成「没契约」
        warns.append("现有契约读不了（" + str(exc) + "），先按建议模式展示")
        cfg, spec = None, workflow_spec.parse({})
    name = str((cfg or {}).get("profile") or profile or
               workflow_spec.auto_profile(work))
    try:
        allowed = workflow_vars.exposed(name)
    except workflow_vars.SpecError:
        allowed = set(workflow_vars.workflow_vars())
        warns.append("开放面 " + name + " 未登记，按全部标准变量展示建议")
    groups = _group_labels()
    table = workflow_vars.workflow_vars()
    locked_idx, entry_idx = _locked_index(spec), _entry_index(spec)
    ui = (cfg or {}).get("ui") or {}
    labels = ui.get("labels") or {}
    widgets = ui.get("widgets") or {}
    hints = ui.get("hints") or {}
    derived_ids = [str(item) for item in (ui.get("derived") or [])]
    depth = _depths(work)
    # 建议值只算一次：判定内核与导入分类是同一份（workflow_probe.decide_fields），
    # 设计器里看到的「建议开放」与导入后真正进契约的条目不会各说一套。
    decision = workflow_probe.decide_fields(work, name)

    nodes: list[dict] = []
    links: list[dict] = []
    fields: list[dict] = []
    for node_id, node in work.items():
        if not isinstance(node, dict):
            continue
        nid = str(node_id)
        klass = str(node.get("class_type") or "")
        title = str((node.get("_meta") or {}).get("title") or "") or klass
        role = _role_of(klass)
        node_fields: list[dict] = []
        for input_name, value in (node.get("inputs") or {}).items():
            wired = isinstance(value, list) and len(value) == 2 and isinstance(value[0], (str, int))
            if wired:
                links.append({"from": str(value[0]), "to": nid, "input": str(input_name)})
            key = (nid, str(input_name))
            fid = nid + "." + str(input_name)
            row = {
                "id": fid, "node": nid, "input": str(input_name), "class_type": klass,
                "role": role, "wired": wired, "value": _short(value),
                "raw_value": None if wired else _raw(value),
                "raw_type": _type_of(value), "type": _type_of(value),
                "label": labels.get(fid) or str(input_name), "group": "",
                "widget": widgets.get(fid) or _widget_of(_type_of(value), str(input_name), []),
                "min": None, "max": None, "step": None, "options": [],
                "hint": hints.get(fid) or "", "reason": "", "var": "",
                "layer": "", "mode": "hidden", "suggest": "hidden", "suggest_var": "",
                "custom": False, "required": False, "locked_value": None,
                "preset": "", "derived": fid in derived_ids,
            }
            if not wired:
                locked = locked_idx.get(key)
                entry = entry_idx.get(key)
                if locked:
                    row.update({"mode": "fixed", "layer": "locked",
                                "locked_value": _short(locked.get("value")),
                                "raw_value": _raw(locked.get("value")),
                                "reason": str(locked.get("reason") or "")})
                elif entry:
                    defn = dict(entry.get("def") or {})
                    row.update({"mode": "open", "layer": entry["layer"], "var": entry["name"],
                                "custom": entry["layer"] == "custom",
                                "label": labels.get(fid) or str(defn.get("label") or entry["name"]),
                                "group": str(defn.get("group") or "other"),
                                "required": bool(entry.get("required")),
                                "hint": hints.get(fid) or str(defn.get("note") or ""),
                                "reason": ""})
                    for key_name in ("min", "max", "step"):
                        if defn.get(key_name) is not None:
                            row[key_name] = defn[key_name]
                    if defn.get("options"):
                        row["options"] = [str(item) for item in defn["options"]]
                        row["type"] = "select"
                        row["widget"] = widgets.get(fid) or "select"
                else:
                    pick = decision["fields"].get(key) or {}
                    mode = str(pick.get("mode") or "hidden")
                    var = str(pick.get("var") or "")
                    row.update({"mode": mode, "suggest": mode, "suggest_var": var,
                                "var": var, "custom": bool(pick.get("preset")),
                                "preset": str(pick.get("preset") or ""),
                                "derived": bool(pick.get("derived")),
                                "layer":
                                ("standard" if var else "custom") if mode == "open" else "",
                                "reason": str(pick.get("reason") or "")})
                    if var and row["label"] == str(input_name):
                        row["label"] = str((table.get(var) or {}).get("label") or input_name)
                        row["group"] = str((table.get(var) or {}).get("group") or "other")
            else:
                row["mode"] = "wired"
            node_fields.append(row)
        node_fields.sort(key=lambda item: (item["wired"],
                                           -workflow_probe.importance_of(item["input"]),
                                           item["input"]))
        fields.extend(node_fields)
        nodes.append({
            "id": nid, "class_type": klass, "title": title, "role": role,
            "depth": depth.get(nid, 0), "fields": [item["id"] for item in node_fields],
            "inputs": len(node_fields),
        })

    nodes.sort(key=lambda item: (item["depth"], _natural(item["id"])))
    fields.sort(key=lambda item: (_natural(item["node"]),
                                  (item["node"], item["input"]) not in entry_idx,
                                  -workflow_probe.importance_of(item["input"])))
    open_count = sum(1 for item in fields if item["mode"] == "open")
    custom_count = sum(1 for item in fields
                       if item["mode"] == "open" and item["layer"] == "custom")
    quota = int((cfg or {}).get("custom_quota")
                or _profile_quota(name) or workflow_custom.DEFAULT_QUOTA)
    # 尺寸族收成一个控件：对外只说「画面尺寸 / 分辨率」，画幅、清晰度、宽高都是它的
    # 展开结果。派生项仍留在契约里（提交时要能被写回），只是不再单独出控件。
    kind = _kind(work)
    derived_vars = [str(item["var"]) for item in fields
                    if item.get("derived") and item.get("var")]
    virtual: list = []
    size = gen_resolutions.describe_document(work, spec.get("entries") or {}, kind)
    if derived_vars and size.get("mode") in ("vars", "node_patch"):
        virtual.append(gen_resolutions.control(
            size, kind, derived_vars, str(meta.get("workflow") or ""),
            gen_resolutions.params_from_entries(spec.get("entries") or {})))
    # 双结果路（一采直出 + 二采精修）：给一个「关闭二采 / 都保留」的选择
    routes = workflow_probe.output_routes(work)
    route_options = workflow_probe.route_modes(routes)
    if len(route_options) >= 2:
        virtual.append(route_control(routes, route_options))
    return {
        "schema": SCHEMA,
        "title": str(meta.get("title") or (cfg or {}).get("title") or "工作流"),
        "workflow": str(meta.get("workflow") or ""),
        "source": str(meta.get("source") or ""),
        "profile": name,
        "kind": kind,
        "nodes": nodes, "links": links, "fields": fields,
        "ui": {"groups": ui.get("groups") or [], "order": ui.get("order") or [],
               "labels": labels, "widgets": widgets, "hints": hints,
               "derived": [str(item["id"]) for item in fields if item.get("derived")]},
        "virtual": virtual,
        "outputs": workflow_probe.pick_outputs(work),
        # 对外标准面的「一一对应」表：每个标准字段在工作流里落到哪、要不要换算
        "standard": gen_standard.align(work, spec.get("entries") or {}, kind,
                                       decision["fields"]),
        "stats": {
            "total": len([item for item in fields if not item["wired"]]),
            "wired": len([item for item in fields if item["wired"]]),
            "open": open_count, "fixed": sum(1 for item in fields if item["mode"] == "fixed"),
            "hidden": sum(1 for item in fields if item["mode"] == "hidden"),
            "derived": len(derived_vars),
            "custom_used": custom_count,
            "standard_quota": workflow_spec.STANDARD_QUOTA,
            "custom_quota": quota, "custom_cap": workflow_custom.HARD_CAP,
        },
        "groups": [{"id": key, "label": val} for key, val in groups.items()],
        "standard_vars": [{"id": vid, "label": str(defn.get("label") or vid),
                           "group": str(defn.get("group") or "other"),
                           "type": str(defn.get("type") or "text"),
                           "allowed": vid in allowed}
                          for vid, defn in table.items()],
        "custom_presets": [{"id": str(item.get("id") or ""),
                            "label": str(item.get("label") or item.get("id") or ""),
                            "input": list(item.get("input") or [])}
                           for item in (workflow_custom.catalog().get("presets") or {}).values()][:40],
        "writable": bool(meta.get("workflow")) and _config_writable(
            str(meta.get("workflow") or "")),
        "contract": cfg or {},
        "warnings": warns,
        "note": "放开 = 用户可调；固定 = 每次提交强制写回这个值；不暴露 = 保持模板原值不平白改写。",
    }


def _config_writable(workflow_name: str) -> bool:
    """工作流在工作流目录里，才有同名 config 可写；内嵌图 / 非法名字都只能带走契约。"""
    if not workflow_name:
        return False
    try:
        path = _config_path(workflow_name)
    except Exception:  # noqa: BLE001
        return False
    return path.parent.is_dir()


def _profile_quota(name: str) -> int:
    try:
        return int(workflow_vars.profile(name).get("custom_quota") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _kind(work: dict) -> str:
    outputs = workflow_probe.pick_outputs(work)
    return str(((outputs.get("primary") or {}).get("kind")) or "image")


# ---------------------------------------------------------------- 编译成契约

def _design_fields(design: dict) -> dict[str, dict]:
    raw = design.get("fields")
    if isinstance(raw, dict):
        return {str(key): dict(val or {}) for key, val in raw.items()}
    if isinstance(raw, list):
        return {str(item.get("id")): dict(item or {}) for item in raw if item.get("id")}
    return {}


def _custom_id(item: dict, input_name: str, node: str) -> str:
    preset = str(item.get("preset") or "")
    if preset:
        return ("c_" + preset)[:32]
    wanted = str(item.get("custom_id") or "").strip()
    base = re.sub(r"[^a-z0-9]+", "_", input_name.lower()).strip("_")[:24] or "param"
    if wanted and CUSTOM_ID_RE.match(wanted):
        return wanted
    return ("c_" + base)[:32]


def compile_design(work: dict, meta: dict, design: dict,
                   contract: Optional[dict] = None) -> tuple[dict, list[str], list[str]]:
    """把设计稿编译成一份可直接落盘的契约。返回 (contract, notes, warnings)。"""
    work = work if isinstance(work, dict) else {}
    meta = meta or {}
    design = design if isinstance(design, dict) else {}
    base = contract if isinstance(contract, dict) and contract else read_contract(
        str(meta.get("workflow") or ""))
    if not base:
        # 没有现成契约：先让分类内核给一份基线，保证 profile/outputs/quota 是项目口径
        base, _ = workflow_import_build(work, meta)
    base = dict(base or {})
    name = str(base.get("profile") or workflow_spec.auto_profile(work))
    try:
        allowed = workflow_vars.exposed(name)
    except workflow_vars.SpecError:
        allowed = set(workflow_vars.workflow_vars())
    table = workflow_vars.workflow_vars()
    locked: dict[tuple[str, str], dict] = {}
    standard: dict[tuple[str, str], dict] = {}
    custom: dict[tuple[str, str], dict] = {}
    for bucket, store in (("locked", locked), ("standard", standard), ("custom", custom)):
        for item in base.get(bucket) or []:
            if isinstance(item, dict) and item.get("node") and item.get("input"):
                store[(str(item["node"]), str(item["input"]))] = dict(item)
    base_locked = {(str(item["node"]), str(item["input"])): item.get("value")
                   for item in base.get("locked") or []
                   if isinstance(item, dict) and item.get("node") and item.get("input")}

    notes: list[str] = []
    warns: list[str] = []
    quota = int(base.get("custom_quota") or _profile_quota(name)
                or workflow_custom.DEFAULT_QUOTA)
    quota = min(quota, workflow_custom.HARD_CAP)
    extra: set[str] = set(base.get("expose_extra") or [])
    design_fields = _design_fields(design)
    order = [str(item) for item in (design.get("order") or [])]
    ids = order + [key for key in design_fields if key not in order]

    def drop(key: tuple[str, str]) -> None:
        locked.pop(key, None)
        standard.pop(key, None)
        custom.pop(key, None)

    def as_fixed(key: tuple[str, str], value: Any, reason: str) -> None:
        node, input_name = key
        locked[key] = {"node": node, "input": input_name, "value": value,
                       "reason": reason or "设计器固定：不对用户开放"}

    for fid in ids:
        item = design_fields.get(fid)
        if not item:
            continue
        node, _, input_name = str(fid).partition(".")
        if not node or not input_name:
            continue
        key = (node, input_name)
        node_def = work.get(node) or {}
        if not isinstance(node_def, dict) or input_name not in (node_def.get("inputs") or {}):
            warns.append(f"{fid} 在工作流里找不到，已跳过")
            continue
        current = (node_def.get("inputs") or {}).get(input_name)
        if isinstance(current, list) and len(current) == 2:
            warns.append(f"{fid} 是连线输入，只能由上游节点决定，已跳过")
            continue
        mode = str(item.get("mode") or "hidden")
        if mode not in MODES:
            warns.append(f"{fid} 的处置 {mode!r} 不认识，按「不暴露」处理")
            mode = "hidden"
        drop(key)
        if mode == "hidden":
            if key in base_locked:
                warns.append(f"{fid} 原来固定在 {base_locked[key]!r}，现在不暴露："
                             "不再强制写回，手改 JSON 会生效")
            continue
        if mode == "fixed":
            value = item.get("value", current)
            as_fixed(key, value, str(item.get("reason") or ""))
            continue

        # ---- 开放：先认标准变量，再退自定义 ----
        var = str(item.get("var") or "").strip()
        # 明确选了「自定义参数」就不再回填标准变量，否则用户的选择会被静默改掉
        if not var and not item.get("custom"):
            var = workflow_spec.match_var(node_def, input_name) or ""
        if var and var in table:
            if any(entry["var"] == var for entry in standard.values()):
                as_fixed(key, current, f"{var} 已由其他节点开放，同名变量只能有一个")
                warns.append(f"{fid}：{var} 已被占用，改为固定")
                continue
            entry: dict = {"var": var, "node": node, "input": input_name,
                           "scale": (workflow_spec.duration_scale(work, node)
                                     if var == "duration_seconds" else {"kind": "identity"})}
            if item.get("default") is not None and var != "seed":
                entry["default"] = item["default"]
            standard[key] = entry
            if var not in allowed:
                extra.add(var)
            continue

        if len(custom) >= quota:
            as_fixed(key, current, f"自定义参数已到配额 {quota}，改为固定")
            warns.append(f"{fid}：自定义配额已满（{quota}），改为固定")
            continue
        preset = str(item.get("preset") or "")
        if not preset:
            hit = workflow_custom.preset_for_input(input_name)
            preset = str((hit or {}).get("id") or "")
        label = str(item.get("label") or "").strip() or str(input_name)
        value = item.get("value", current)
        # 范围没填就按当前值给一个不至于跑飞的上限；cfg=1.0 这类边界值不能把上限压到 1
        max_value = item.get("max")
        if (max_value is None and isinstance(value, (int, float))
                and not isinstance(value, bool)):
            max_value = round(max(2.0, abs(float(value)) * 2), 0 if isinstance(value, int) else 2)
            if isinstance(value, int):
                max_value = int(max_value)
        entry = (workflow_custom.from_preset(preset, node, input_name, value)
                 if preset else
                 workflow_custom.from_user(node, input_name, value,
                                           id=_custom_id(item, input_name, node), label=label,
                                           group=str(item.get("group") or "other"),
                                           reason="设计器开放：标准变量表达不了",
                                           min=item.get("min"), max=max_value,
                                           step=item.get("step"),
                                           options=item.get("options") or None))
        if item.get("label"):
            entry["label"] = label[:40]
        if item.get("group"):
            entry["group"] = str(item["group"])
        if item.get("hint"):
            entry["note"] = str(item["hint"])[:160]
        name_id = str(entry.get("id") or "")
        if name_id in {row["id"] for row in custom.values()}:
            suffix = "_" + re.sub(r"[^a-z0-9]+", "_", node.lower()).strip("_")
            name_id = (name_id[:32 - len(suffix)] + suffix)[:32]
            entry["id"] = name_id
        try:
            workflow_custom.validate(name_id, entry)
        except workflow_vars.SpecError as exc:
            as_fixed(key, current, "自定义参数校验不过，改为固定：" + str(exc))
            warns.append(f"{fid}：{exc}")
            continue
        custom[key] = dict(entry, id=name_id)

    out = dict(base)
    out.update({
        "spec_version": workflow_spec.SPEC_VERSION,
        "title": str(meta.get("title") or base.get("title") or "工作流"),
        "workflow": str(meta.get("workflow") or base.get("workflow") or ""),
        "profile": name,
        "custom_quota": quota,
        "expose_extra": sorted(extra),
        "outputs": base.get("outputs") or workflow_probe.pick_outputs(work),
        "locked": sorted(locked.values(), key=lambda item: (_natural(item["node"]), item["input"])),
        "standard": sorted(standard.values(), key=lambda item: workflow_probe.var_rank(item["var"])),
        "custom": list(custom.values()),
    })
    out["fields"] = workflow_build.derive_fields(out)
    out["mini_cards"] = base.get("mini_cards") or {}
    out["ui"] = _ui_block(out, design, design_fields, order)
    try:
        workflow_spec.parse(out)
    except workflow_vars.SpecError as exc:
        raise PanelError("这份设计编译不出合法契约：" + str(exc)) from exc
    counts = {"open": len(standard) + len(custom), "fixed": len(out["locked"]),
              "custom": len(out["custom"]), "standard": len(out["standard"])}
    notes.append(f"开放 {counts['open']} 项（标准 {counts['standard']} + 自定义 "
                 f"{counts['custom']}/{quota}）· 固定 {counts['fixed']} 项")
    return out, notes, warns


def autopanel(work: dict, meta: Optional[dict] = None, profile: str = "",
              contract: Optional[dict] = None) -> dict:
    """一键适配：按分类内核的建议生成整份设计稿，并编译成带 ui 段的契约。

    设计器里的「按推荐」是逐项落建议；导入时用户还没打开设计器，这里直接给一版
    开箱可用的面板（分组、显示名、固定原因都填好），当起点微调就行。
    不落盘——落盘交给调用方（导入时写 .config.json，设计器里走 save）。

    返回 {design, contract, notes, warnings, stats}；stats 给前端报「开放几项 / 固定几项」。
    """
    meta = meta or {}
    cat = catalog(work, meta, contract, profile)
    design: dict = {"fields": {}, "order": [], "groups": []}
    stats = {"open": 0, "standard": 0, "custom": 0, "fixed": 0, "hidden": 0, "wired": 0}
    for field in cat.get("fields") or []:
        if field.get("wired"):
            stats["wired"] += 1
            continue
        # catalog 已经把三态统一过了：进了契约的字段 mode=open/fixed，没进契约的
        # 字段 mode 就是 _suggest() 的建议值。这里不能只看 suggest——entry 字段的
        # suggest 一律是 hidden，照着它落会把已开放的参数全丢掉。
        mode = str(field.get("mode") or "hidden")
        var = str(field.get("var") or "")
        if mode == "hidden":
            suggested = str(field.get("suggest") or "hidden")
            if suggested != "hidden":
                mode = suggested
                var = str(field.get("suggest_var") or "")
        # 自定义参数在契约里也有名字（c_lora_strength），所以不能只看「有没有 var」
        custom = bool(field.get("custom")) or (mode == "open" and not var)
        design["order"].append(field["id"])
        design["fields"][field["id"]] = {
            "mode": mode,
            "var": var,
            "custom": custom,
            "derived": bool(field.get("derived")) and mode == "open",
            "label": str(field.get("label") or field.get("input") or ""),
            "group": str(field.get("group") or ""),
            "widget": str(field.get("widget") or ""),
            "value": field.get("raw_value"),
            "reason": str(field.get("reason") or "") if mode == "fixed" else "",
            "hint": "",
        }
        stats[mode] = stats.get(mode, 0) + 1
        if mode == "open":
            stats["custom" if custom else "standard"] += 1
    cfg, notes, warns = compile_design(work, meta, design, contract)
    return {"design": design, "contract": cfg, "notes": notes,
            "warnings": warns, "stats": stats}


def standard_panel(work: dict, meta: Optional[dict] = None, profile: str = "",
                   contract: Optional[dict] = None) -> dict:
    """按「对外参数标准」生成面板：标准面上的字段才开放，其余保持模板原值。

    与 `autopanel` 的分工：
      autopanel     = 能对上就开放（图纸里有什么就摆什么，适合专家微调）
      standard_panel= 只认标准面（生图：提示词 / 比例+档位 / 种子 / 张数；生视频再加
                      首尾帧、时长），对不上的一律不出控件，对得上但形状不同的走换算。
    用户在设计器里手动加回来的字段，就是「在原工作流上组合自己的模型应用」。
    """
    meta = meta or {}
    cat = catalog(work, meta, contract, profile)
    kind = str(cat.get("kind") or "image")
    wanted = gen_standard.facet_vars(kind)
    design: dict = {"fields": {}, "order": [], "groups": []}
    stats = {"open": 0, "standard": 0, "custom": 0, "fixed": 0, "hidden": 0,
             "wired": 0, "off_standard": 0}
    for field in cat.get("fields") or []:
        fid = str(field["id"])
        if field.get("wired"):
            stats["wired"] += 1
            continue
        mode = str(field.get("mode") or "hidden")
        var = str(field.get("var") or "")
        reason = str(field.get("reason") or "")
        custom = bool(field.get("custom")) or (mode == "open" and not var)
        if mode == "open" and not (var in wanted or custom):
            # 标准面外的字段（两个采样器的 steps/cfg、整数常量的 value…）一律不摆出来。
            # 用 fixed 而不是 hidden：契约里仍强制写回模板原值，保证出片可复现。
            mode = "fixed"
            reason = (f"「{field.get('label')}」不在对外标准面内，保持模板原值；"
                      "需要它就在设计器里手动勾开放")
            stats["off_standard"] += 1
        design["order"].append(fid)
        design["fields"][fid] = {
            "mode": mode, "var": var, "custom": custom,
            "derived": bool(field.get("derived")) and mode == "open",
            "label": str(field.get("label") or field.get("input") or ""),
            "group": str(field.get("group") or ""),
            "widget": str(field.get("widget") or ""),
            "value": field.get("raw_value"),
            "reason": reason if mode == "fixed" else "",
            "hint": "",
        }
        stats[mode] = stats.get(mode, 0) + 1
        if mode == "open":
            stats["custom" if custom else "standard"] += 1
    cfg, notes, warns = compile_design(work, meta, design, contract)
    mapping = cat.get("standard") or gen_standard.align(work, {}, kind)
    counts = (mapping.get("counts") or {})
    notes.insert(0, f"按对外标准面适配：{counts.get('direct', 0)} 项直接对应、"
                    f"{counts.get('convert', 0)} 项换算落地、"
                    f"{counts.get('missing', 0)} 项这条工作流没有")
    return {"design": design, "contract": cfg, "mapping": mapping,
            "notes": notes, "warnings": warns, "stats": stats}


def workflow_import_build(work: dict, meta: dict) -> tuple[dict, list[str]]:
    """没有现成契约时的基线：直接借导入器的分类结果，口径与真正导入完全一致。"""
    from . import workflow_import

    title = str(meta.get("title") or "工作流")
    name = str(meta.get("workflow") or "")
    slug = (name.rsplit("/", 1)[-1].replace(".json", "") or "design")[:40]
    cfg, notes = workflow_import.build_contract(work, slug or "design", title)
    return cfg, notes


def _ui_block(cfg: dict, design: dict, design_fields: dict[str, dict],
              order: list[str]) -> dict:
    """只影响展示的一段：分组、顺序、显示名、控件、明确不暴露的清单。

    不往里塞任何生效逻辑——参数能不能改，由 standard/custom/locked 决定。
    """
    labels: dict[str, str] = {}
    widgets: dict[str, str] = {}
    hints: dict[str, str] = {}
    hidden: list[str] = []
    derived: list[str] = []
    open_ids: list[str] = []
    for fid, item in design_fields.items():
        if item.get("label"):
            labels[fid] = str(item["label"])[:40]
        if item.get("widget"):
            widgets[fid] = str(item["widget"])
        if item.get("hint"):
            hints[fid] = str(item["hint"])[:160]
        if str(item.get("mode") or "") == "hidden":
            hidden.append(fid)
        elif item.get("derived"):
            # 派生尺寸：仍开放（提交时要能写回），只是不出控件——由「画面尺寸」换算
            derived.append(fid)
    open_ids = [(item["node"] + "." + item["input"],
                 str(item.get("var") or item.get("id") or ""))
                for bucket in ("standard", "custom") for item in cfg.get(bucket) or []]
    # 入口级参数（提示词 / 分辨率 / 种子）永远排最前：用户打开面板第一眼要看到它们
    seq = [fid for core in CORE_ORDER for fid, name in open_ids if name == core]
    seq += [fid for fid in order if fid in {item[0] for item in open_ids} and fid not in seq]
    seq += [fid for fid, _ in sorted(open_ids) if fid not in seq]
    wanted = [str(item.get("group") or "") for item in design_fields.values()
              if item.get("group") and str(item.get("mode") or "") == "open"]
    known = _group_labels()
    # 设计器里用户新建的分组（design.groups，前端发 [{id, label}]）要保留中文名：
    # 只认标准变量字典的话，自建分组落盘 label 就退化成 group id（如 my_tuning），
    # 应用页与画布面板看到的分组标题全是拼音/英文代号。
    for item in design.get("groups") or []:
        if not isinstance(item, dict):
            continue
        gid, glabel = str(item.get("id") or "").strip(), str(item.get("label") or "").strip()
        if gid and glabel:
            known.setdefault(gid, glabel[:40])
    table = workflow_vars.workflow_vars()

    def group_of(item: dict) -> str:
        if item.get("group"):
            return str(item["group"])
        if item.get("var"):
            return str((table.get(item["var"]) or {}).get("group") or "other")
        return str((item.get("def") or {}).get("group") or "other")

    ids = []
    for gid in wanted + [group_of(item) for bucket in ("standard", "custom")
                         for item in cfg.get(bucket) or []]:
        if gid and gid not in ids:
            ids.append(gid)
    groups = [{"id": gid, "label": known.get(gid) or gid} for gid in ids] or \
             [{"id": "other", "label": known["other"]}]
    return {"version": UI_VERSION, "groups": groups, "order": seq,
            "labels": labels, "widgets": widgets, "hints": hints,
            "hidden": hidden[:400], "derived": derived[:400]}


# ---------------------------------------------------------------- 简化面板

def _decl_type(defn: dict, value: Any) -> str:
    options = defn.get("options") or []
    if options:
        return "select"
    kind = str(defn.get("type") or "").lower()
    if kind in ("int", "float", "number"):
        return "number"
    if kind in ("bool", "boolean", "switch"):
        return "switch"
    if kind in ("enum",):
        return "select"
    return _type_of(value) if kind in ("", "text") else "text"


def panel_of(cfg: dict, work: dict) -> dict:
    """把契约 + ui 段渲染成「用户看到的简化面板」：分组、顺序、控件、已固定清单。"""
    spec = workflow_spec.parse(cfg or {})
    ui = (cfg or {}).get("ui") or {}
    labels = ui.get("labels") or {}
    widgets = ui.get("widgets") or {}
    hints = ui.get("hints") or {}
    known = _group_labels()
    rows: list[dict] = []
    params: dict[str, dict] = {}
    # 派生尺寸（画幅 / 清晰度 / 宽 / 高）不出控件：它们由下面注入的那一个尺寸控件
    # 统一换算。留在契约里是为了提交时能写回，不是为了给用户看四份尺寸。
    derived_ids = {str(item) for item in (ui.get("derived") or [])}
    derived_names: list[str] = []
    for name, entry in (spec.get("entries") or {}).items():
        defn = dict(entry.get("def") or {})
        fid = entry["node"] + "." + entry["input"]
        if fid in derived_ids:
            derived_names.append(str(name))
            continue
        current = ((work.get(entry["node"]) or {}).get("inputs") or {}).get(entry["input"]) \
            if isinstance(work.get(entry["node"]), dict) else None
        kind = _decl_type(defn, current)
        label = labels.get(fid) or str(defn.get("label") or name)
        default = item_default(defn, entry)
        row = {
            "name": name, "id": fid, "layer": entry["layer"], "label": label,
            "type": kind, "widget": widgets.get(fid) or kind,
            "group": str(defn.get("group") or "other"),
            "min": defn.get("min"), "max": defn.get("max"), "step": defn.get("step"),
            "options": [dict(o) if isinstance(o, dict) else {"value": str(o), "label": str(o)}
                        for o in (defn.get("options") or [])],
            "default": default, "current": _short(current),
            "hint": hints.get(fid) or str(defn.get("note") or defn.get("reason") or ""),
            "required": bool(entry.get("required")),
        }
        rows.append(row)
        params[name] = {"type": kind, "label": label, "default": default,
                        "min": row["min"], "max": row["max"], "step": row["step"],
                        "options": row["options"], "hint": row["hint"],
                        "group": row["group"]}
    kind_name = str(((cfg.get("outputs") or {}).get("primary") or {}).get("kind") or "")
    size = gen_resolutions.describe_document(work, spec.get("entries") or {},
                                            kind_name or "image")
    virtual: list[dict] = []
    if derived_names and size.get("mode") in ("vars", "node_patch"):
        virtual.append(gen_resolutions.control(
            size, kind_name or "image", derived_names, str(cfg.get("workflow") or ""),
            gen_resolutions.params_from_entries(spec.get("entries") or {})))
    routes = workflow_probe.output_routes(work)
    route_options = workflow_probe.route_modes(routes)
    if len(route_options) >= 2:
        virtual.append(route_control(routes, route_options))
    for item in virtual:
        ctl = dict(item)
        default = ctl.get("default") or ""
        ctl.update({"id": ctl["name"], "widget": "select", "current": default,
                    "required": False, "layer": "virtual"})
        rows.append(ctl)
        params[ctl["name"]] = {"type": "select", "label": ctl["label"], "default": default,
                               "min": None, "max": None, "step": None,
                               "options": ctl["options"], "hint": ctl["hint"],
                               "group": ctl["group"]}
    order = [str(item) for item in (ui.get("order") or [])]
    rows.sort(key=lambda row: (
        0 if row["name"] in CORE_ORDER else 1,
        CORE_ORDER.index(row["name"]) if row["name"] in CORE_ORDER else 0,
        order.index(row["id"]) if row["id"] in order else len(order)))
    groups_def = {str(item.get("id")): str(item.get("label") or item.get("id"))
                  for item in (ui.get("groups") or []) if isinstance(item, dict)}
    for row in rows:
        groups_def.setdefault(row["group"], known.get(row["group"]) or row["group"])
    buckets = {gid: [] for gid in groups_def}
    for row in rows:
        buckets.setdefault(row["group"], []).append(row)
    fixed = []
    for item in spec.get("locked") or []:
        fid = item["node"] + "." + item["input"]
        fixed.append({"id": fid, "label": labels.get(fid) or item["input"],
                      "value": _short(item.get("value")), "reason": str(item.get("reason") or "")})
    fixed.sort(key=lambda row: (_natural(row["id"])))
    return {
        "groups": [{"id": gid, "label": label,
                    "rows": [row for row in buckets.get(gid) or []]}
                   for gid, label in groups_def.items() if buckets.get(gid)],
        "rows": rows, "params": params, "fixed": fixed[:200],
        # hidden = 只有换算入口的派生尺寸（前端不要再单独画输入框）
        "hidden": derived_names,
        "counts": {"open": len(rows), "fixed": len(spec.get("locked") or [])},
    }


def item_default(defn: dict, entry: dict) -> Any:
    """默认值：契约显式值 > 变量字典默认；seed 不给默认（-1 才是每次随机的正确写法）。"""
    if entry.get("default") not in (None, ""):
        return entry["default"]
    if entry["input"] == "seed" and entry["name"] == "seed":
        return ""
    value = defn.get("default")
    return "" if value is None else value


# ---------------------------------------------------------------- 给模型目录用

_PANEL_CACHE: dict[str, dict] = {}


def model_panel(workflow_name: str) -> Optional[dict]:
    """应用页读的那份面板：只有「设计器保存过」的契约（带 ui 段）才接管。

    没动过的模板保持原样——目录里怎么写就怎么渲染，免得一次保存把全站面板都换了。
    按 config 文件 mtime 失效，保存后下一次请求立刻生效。
    """
    if not workflow_name:
        return None
    try:
        path = _config_path(workflow_name)
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except Exception:  # noqa: BLE001
        return None
    if stamp in _PANEL_CACHE:
        return _PANEL_CACHE[stamp]
    cfg = read_contract(workflow_name)
    if not cfg or not cfg.get("ui"):
        return None
    try:
        from . import workflows

        panel = panel_of(cfg, workflows.load(workflow_name))
    except Exception:  # noqa: BLE001 - 面板读不出来就退回目录声明
        return None
    result = {
        "params": panel["params"],
        "panel": {
            "groups": [{"id": group["id"], "label": group["label"],
                        "names": [row["name"] for row in group["rows"]]}
                       for group in panel["groups"]],
            "counts": panel["counts"],
            "hidden": panel.get("hidden") or [],
        },
    }
    _PANEL_CACHE.clear()
    _PANEL_CACHE[stamp] = result
    return result


# ---------------------------------------------------------------- 保存

def save(work: dict, meta: dict, design: dict, contract: Optional[dict] = None,
         dry_run: bool = False) -> dict:
    """编译并（有盘可写时）落盘。内嵌工作流只回契约，让调用方随导入一起带上。"""
    cfg, notes, warns = compile_design(work, meta, design, contract)
    panel = panel_of(cfg, work)
    name = str(meta.get("workflow") or "")
    path = None
    saved = False
    if name:
        try:
            path = _config_path(name)
        except Exception:  # noqa: BLE001 - 非法工作流名：只回契约，不写盘
            path = None
    if name and path is not None and path.parent.is_dir():
        if not dry_run:
            _atomic_write(path, json.dumps(cfg, ensure_ascii=False, indent=2))
            saved = True
    elif not name:
        warns.append("画布内嵌工作流没有可写的 .config.json：先把这份契约下载下来，"
                     "接入时一并上传即可生效")
    return {
        "ok": True, "saved": saved, "dry_run": bool(dry_run),
        "path": str(path) if path else "", "workflow": name,
        "contract": cfg,
        "contract_json": json.dumps(cfg, ensure_ascii=False, indent=2),
        "panel": panel, "notes": notes, "warnings": warns,
        "stats": {"open": panel["counts"]["open"], "fixed": panel["counts"]["fixed"],
                  "custom": len(cfg.get("custom") or [])},
    }
