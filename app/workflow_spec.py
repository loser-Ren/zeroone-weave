# -*- coding: utf-8 -*-
"""工作流参数契约（spec v2）：锁定层 / 标准变量层 / 自定义层。

三层职责，缺一不可：

  locked   固定层。模型、LoRA、采样器、调度器、输出前缀、参考槽精度档等。
           每次提交都强制写回声明值，外部传同名字段一律拒绝 —— 这是"配置固定"。
  standard 标准变量层。只允许映射到 workflows/_spec/standard_vars.json 里的变量，
           语义与单位全项目统一（秒、百万像素、1 起始的槽位号）。一个工作流可以有
           多个 standard 槽位（最多 standard_quota 个），这是"多个可入参"。
  custom   自定义层。工作流特有、标准变量表达不了的参数，配额内（默认 2 个、硬上限 3）。
           优先绑定 workflows/_spec/custom_params.json 的预设（同 id 同量纲），
           目录里没有的允许用户自写，但必须补齐 label / type / 范围 / reason。

v1 兼容：只有 fields 数组的旧 config，由 derive_spec() 反推成三层；input 名或中文名
命中标准变量的进 standard，其余进 custom，超配额的降级为 locked（值仍为原值）。
"""
from __future__ import annotations

import json
import re
from typing import Optional

from .workflow_vars import (
    SpecError,
    coerce,
    duration_scale,
    exposed,
    match_var,
    profile,
    scale_value,
    workflow_vars,
)
from . import workflow_custom, workflow_slots

SPEC_VERSION = 2
CUSTOM_QUOTA = workflow_custom.DEFAULT_QUOTA
CUSTOM_CAP = workflow_custom.HARD_CAP
STANDARD_QUOTA = 24
VAR_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")

# 素材桶 → 语义单值槽。编号槽（ref_image_1…）之外，模板也可能用一个有语义的名字
# 表示「第一张图/第一段视频」（编辑类底图、首尾帧、驱动音频）。
SINGLE_SLOT_VARS = {
    "images": ("input_image", "first_frame", "last_frame"),
    "videos": ("source_video", "context_video"),
    "audios": ("source_audio", "drive_audio"),
}
# 有自己独立的 ref 桶、**不参与**同类按序编号的变量。接续源 `context_video` 就是这种：
# 目录里它是 `refs.context`（专用通道，单个文件），如果同时算进 `refs.videos` 的槽位
# 顺序，第 1 个参考视频会被顶到第 2 个槽（实测：带槽名发 `ref_video_1`，落点是
# `ref_videos.ref_video_1`；裸数组则整个视频桶往后错一格）。
DEDICATED_REF_VARS = {"context_video"}
SLOT_NUMBER_PREFIX = {"images": "ref_image_", "videos": "ref_video_", "audios": "ref_audio_"}


def slot_order(entries: dict, bucket: str) -> list[str]:
    """某类素材能落在哪些槽，**顺序 = 契约里的声明顺序**（唯一真源）。

    这个顺序就是提示词里 `<Picture N>` / `<imageN>` 的 N：第 1 张素材必须落第 1 个槽。
    以前窄接口按「编号槽优先（ref_image_2/3），语义槽（input_image）垫后」排，于是
    多图编辑的裸数组一定错位——P1 落进 ref_image_2、P3 反而成了主图（实测三张全错）。
    编号槽和语义槽混排的模板不止一个（qwen 编辑、inpaint），靠命名猜顺序必错，
    所以直接信契约：`standard` 里先写哪个槽，哪个就是 P1。

    落槽（gen_api._assign_refs）与铺图（resource_spec）都从这里取顺序，
    不允许各自再写一份「谁先谁后」。
    """
    prefix = SLOT_NUMBER_PREFIX.get(bucket, "")
    singles = SINGLE_SLOT_VARS.get(bucket, ())
    out: list[str] = []
    for name in entries:
        if name in DEDICATED_REF_VARS:
            continue
        if prefix and name.startswith(prefix) and name[len(prefix):].isdigit():
            out.append(name)
        elif name in singles:
            out.append(name)
    return out


# ---------------------------------------------------------------- 契约解析

def _as_entries(decls: list, layer: str) -> dict:
    """把 [{var|id, node, input, scale?}] 解析成 {public_name: entry}。"""
    table = workflow_vars()
    out: dict[str, dict] = {}
    for decl in decls or []:
        name = str(decl.get("var") or decl.get("id") or "")
        node = str(decl.get("node") or "")
        src = str(decl.get("input") or "")
        if not name or not node or not src:
            raise SpecError("bad_spec", f"{layer} 条目缺 name/node/input：{decl}")
        if layer == "standard":
            if name not in table:
                raise SpecError("bad_var", f"未登记的标准变量：{name}（只能从 standard_vars.json 取）")
            if not VAR_ID_RE.match(name):
                raise SpecError("bad_var", f"标准变量命名不合规：{name}")
            defn = dict(table[name])
            # 标准量的语义/单位是全局的，但「落到哪种 loader」可以因模板而异：
            # Qwen2.1 Turbo 的移除/扩图用 LoadImageGoohai 从 alpha 直接取蒙版，
            # 模板自带的那张图既是底图又是蒙版源，必须复用同一个 loader。
            slot_override = decl.get("slot")
            if isinstance(slot_override, dict) and slot_override:
                defn["slot"] = {**dict(defn.get("slot") or {}), **slot_override}
        else:
            defn = dict(decl)
            defn.setdefault("type", "text")
        out[name] = {
            "name": name,
            "layer": layer,
            "node": node,
            "input": src,
            "kind": decl.get("kind") or "param",
            "default": decl.get("default", defn.get("default")),
            "required": bool(decl.get("required")),
            "scale": decl.get("scale") or {"kind": "identity"},
            "def": defn,
        }
    return out


def parse(raw: dict) -> dict:
    """把 config.json 里的 spec 段解析成带索引的结构。raw 为 None 时返回空契约。"""
    raw = raw or {}
    locked = []
    for item in raw.get("locked") or []:
        node, src = str(item.get("node") or ""), str(item.get("input") or "")
        if not node or not src:
            raise SpecError("bad_spec", f"locked 条目缺 node/input：{item}")
        if not str(item.get("reason") or "").strip():
            raise SpecError("bad_spec", f"locked 条目必须写 reason：{node}.{src}")
        locked.append({"node": node, "input": src, "value": item.get("value"), "reason": item["reason"]})
    entries = _as_entries(raw.get("standard"), "standard")
    for name, entry in _as_entries(raw.get("custom"), "custom").items():
        if name in entries:
            raise SpecError("bad_spec", f"参数名重复：{name}")
        entries[name] = entry
    quota = int(raw.get("custom_quota") or CUSTOM_QUOTA)
    if quota > CUSTOM_CAP:
        raise SpecError("quota", f"custom_quota={quota} 超过硬上限 {CUSTOM_CAP}")
    layers = [entry["layer"] for entry in entries.values()]
    if layers.count("custom") > quota:
        raise SpecError("quota", f"自定义参数 {layers.count('custom')} 个，超过配额 {quota}")
    if layers.count("standard") > STANDARD_QUOTA:
        raise SpecError("quota", f"标准变量槽位超过 {STANDARD_QUOTA} 个")
    locked_keys = {(item["node"], item["input"]) for item in locked}
    for entry in entries.values():
        if (entry["node"], entry["input"]) in locked_keys:
            where = f"{entry['node']}.{entry['input']}"
            raise SpecError("bad_spec", f"{entry['name']} 同时出现在 locked 与 {entry['layer']}：{where}")
    warns: list[str] = []
    for name, entry in entries.items():
        if entry["layer"] == "custom":
            warns.extend(workflow_custom.validate(name, entry["def"]))
    return {
        "version": int(raw.get("spec_version") or SPEC_VERSION),
        "title": raw.get("title") or "",
        "profile": str(raw.get("profile") or ""),
        "expose_extra": list(raw.get("expose_extra") or []),
        "outputs": raw.get("outputs") or {},
        "locked": locked,
        "entries": entries,
        "warnings": warns,
        "raw": raw,
    }


def auto_profile(workflow: dict) -> str:
    """没写 profile 时按模板自动判定：H3 视频模板走 libtv 窄面，其余全量。"""
    for node in workflow.values():
        if isinstance(node, dict) and str(node.get("class_type") or "").startswith("MiniMaxH3"):
            return "libtv"
    return "full"


def derive_spec(config_json: dict, workflow: dict) -> dict:
    """v1 config（只有 fields）反推三层。用于老工作流与第三方直接扔进来的 config。"""
    name = str(config_json.get("profile") or "")
    try:
        name = name or auto_profile(workflow if isinstance(workflow, dict) else {})
        allowed: Optional[set] = exposed(name)
        quota = int(config_json.get("custom_quota")
                    or profile(name).get("custom_quota") or CUSTOM_QUOTA)
    except SpecError:
        allowed, quota = None, CUSTOM_QUOTA
    locked, standard, custom = [], [], []
    seen: set[tuple[str, str]] = set()
    for field in config_json.get("fields") or []:
        node = str(field.get("node") or "")
        src = str(field.get("input") or "")
        if not node or not src or (node, src) in seen:
            continue
        seen.add((node, src))
        label = str(field.get("name") or "")
        target = (workflow.get(node) or {}) if isinstance(workflow, dict) else {}
        var_id = match_var(target, src, label)
        scale = duration_scale(workflow, node) if var_id == "duration_seconds" else {"kind": "identity"}
        if var_id:
            if allowed is not None and var_id not in allowed:
                continue  # 不在开放面内：保持模板原值就够了，不声明
            standard.append({"var": var_id, "node": node, "input": src, "scale": scale})
            continue
        if allowed is not None and len(custom) >= quota:
            continue
        # v1 没有"固定"语义：未暴露的字段保持模板原值就够了。
        # 不写 locked —— 否则 timeline_data 这类由编译器注入的动态内容会被冻进契约，
        # 每次剧本变化都变成"漂移"，而且几万字符的锁值既无意义也难审。
        item = workflow_custom.from_user(
            node, src, field.get("default"), label=label or src,
            min=field.get("min"), max=field.get("max"), step=field.get("step"),
            options=field.get("options") or None,
            reason="v1 fields 反推：无标准变量可表达",
        )
        if any(existing["id"] == item["id"] for existing in custom):
            item["id"] = f"{item['id']}_{node}"[:32]
        custom.append(item)
    return parse({
        "spec_version": SPEC_VERSION,
        "title": config_json.get("title") or "",
        "profile": name,
        "locked": locked,
        "standard": standard,
        "custom": custom,
    })


def load(name_or_path: str, workflow: Optional[dict] = None) -> dict:
    """读工作流同名 .config.json 的 spec 段；没有 spec 但有 fields 就走反推。"""
    from .workflows import path_of

    wf_path = path_of(name_or_path)
    cfg_path = wf_path.with_name(wf_path.stem + ".config.json")
    if not cfg_path.is_file():
        return parse({})
    with open(cfg_path, "r", encoding="utf-8") as handle:
        cfg = json.load(handle) or {}
    if int(cfg.get("spec_version") or 0) >= SPEC_VERSION:
        return parse(cfg)
    if workflow is None:
        with open(wf_path, "r", encoding="utf-8") as handle:
            workflow = json.load(handle) or {}
    return derive_spec(cfg, workflow)


# ---------------------------------------------------------------- 归一化主流程

def _locked_index(spec: dict) -> dict:
    return {(item["node"], item["input"]): item for item in spec.get("locked") or []}


def _resolve_vars(spec: dict, incoming: dict, report: dict) -> None:
    entries = spec.get("entries") or {}
    for name, value in incoming.items():
        entry = entries.get(name)
        if entry is None:
            raise SpecError(
                "unsupported_var",
                f"该工作流不支持参数 {name}；可用：{sorted(entries)}",
                param=name,
            )
        defn = dict(entry["def"])
        defn["id"] = name
        clean = coerce(defn, value)
        report["applied"][name] = {"node": entry["node"], "input": entry["input"], "value": clean}
        report["set"][(entry["node"], entry["input"])] = scale_value(entry["scale"], clean)


def _check_required(spec: dict, report: dict) -> None:
    """必填槽位没传就在提交前拦下来。

    模板里 `required` 的槽位都带着一个占位文件名（`context_prev.mp4` 这种），原样送进
    ComfyUI 只会回一句 `Invalid file`；说是"参数校验"，实际是"文件不存在"，排查方向全错。

    报错给中文名 + 变量名：只报 `ref_audio_1` 的话，画布上看到的是「缺少必填参数：
    ref_audio_1」，用户不知道该上传什么；只报中文名又对不上接口字段。
    """
    missing = sorted(
        entry["name"] for entry in (spec.get("entries") or {}).values()
        if entry.get("required") and (entry["node"], entry["input"]) not in report["set"])
    if not missing:
        return
    labels = []
    for name in missing:
        entry = (spec.get("entries") or {}).get(name) or {}
        label = str((entry.get("def") or {}).get("label") or name)
        labels.append(label if label == name else f"{label}（{name}）")
    raise SpecError("missing_required",
                    f"缺少必填参数：{'、'.join(labels)}", params=missing)


def _resolve_node_patch(spec: dict, node: str, patch: dict, report: dict, strict: bool) -> None:
    locked = _locked_index(spec)
    entries = spec.get("entries") or {}
    declared = {(e["node"], e["input"]) for e in entries.values()}
    for src, value in patch.items():
        key = (node, str(src))
        if key in locked:
            item = locked[key]
            # 传相同值不算越权：locked 约束的是"值不可变"，重复声明同一值等价于没动。
            # 这条让老前端（把 lock_source 之类的固定值也塞进 params）不至于被误拦。
            if item["value"] is not None and value == item["value"]:
                report["set"][key] = value
                report["node_patch"].append(f"{node}.{src}(=locked)")
                continue
            raise SpecError(
                "locked_param",
                f"{node}.{src} 已固定为 {item['value']!r}，不允许外部覆盖（{item['reason']}）",
                param=f"{node}.{src}",
                locked_value=item["value"],
                reason=item["reason"],
            )
        if strict and key not in declared:
            raise SpecError("unknown_param", f"{node}.{src} 未在契约中声明", param=f"{node}.{src}")
        report["set"][key] = value
        report["node_patch"].append(f"{node}.{src}")



def normalize(spec: dict, request: dict, workflow: Optional[dict] = None,
              strict: bool = False) -> tuple[dict, dict]:
    """把请求归一化成可直接喂 apply_params 的 params，并给出审计报告。

    request 支持两条通道：
      vars   —— 标准变量名（推荐，多个可入参都走这里）
      params —— 节点号补丁（旧前端通道；locked 字段会被拦下）
    """
    report = {"spec_version": spec.get("version"), "set": {}, "node_patch": [],
              "applied": {}, "strict": strict}
    incoming = request.get("vars") if isinstance(request.get("vars"), dict) else {}
    if incoming:
        _resolve_vars(spec, incoming, report)
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    for node_id, body in params.items():
        key = str(node_id)
        if "." in key:
            head, _, rest = key.partition(".")
            _resolve_node_patch(spec, head, {rest: body}, report, strict)
            continue
        if not isinstance(body, dict):
            continue
        if "class_type" in body and "inputs" in body:
            if key in {item["node"] for item in spec.get("locked") or []}:
                raise SpecError("locked_node", f"节点 {key} 已在契约中固定，不允许整节点替换", param=key)
            report["set"][(key, None)] = body
            report["node_patch"].append(f"{key}(new)")
            continue
        _resolve_node_patch(spec, key, body, report, strict)
    _check_required(spec, report)
    if workflow is not None:
        workflow_slots.expand(workflow, report["set"], spec)
    return report["set"], report


def enforce_locked(workflow: dict, spec: dict) -> int:
    """把固定层的值写回工作流，返回写回条数。防的是"手改 JSON 后偷偷生效"。"""
    count = 0
    for item in spec.get("locked") or []:
        node = workflow.get(item["node"])
        if not isinstance(node, dict):
            continue
        inputs = node.setdefault("inputs", {})
        inputs[item["input"]] = item["value"]
        count += 1
    return count


def missing_targets(workflow: dict, spec: dict) -> list[str]:
    """契约声明的落点节点，必须真的存在于模板里。

    为什么要这一步：契约里写的是**节点号字符串**（`"node": "425"`），模板与契约是
    两份文件，谁也不知道对方改过。节点号对不上时 `workflows.apply_params` 会
    `if head not in workflow: continue` —— 静默丢弃，组装照样「成功」。用户看到的
    是参考图没生效、某个参数怎么调都没反应，而日志里一个字都没有（2026-11-21 实测）。

    只查节点号，不查输入名：输入名允许模板间差异（`image` / `image1`），
    节点号对不上则一定是契约过期或模板被换过。
    """
    lacking: list[str] = []
    for name, entry in (spec.get("entries") or {}).items():
        node = str(entry.get("node") or "")
        if node and node not in workflow:
            label = (entry.get("def") or {}).get("label") or name
            lacking.append(f"{label}（{name} → 节点 {node}）")
    return lacking


def describe(spec: dict) -> dict:
    """给前端/CLI 渲染参数面板用的描述（不含 locked 的具体值，只有计数）。"""
    public = []
    for name, entry in (spec.get("entries") or {}).items():
        defn = entry["def"]
        public.append({
            "name": name,
            "layer": entry["layer"],
            "label": defn.get("label") or name,
            "type": defn.get("type") or "text",
            "default": defn.get("default"),
            "min": defn.get("min"),
            "max": defn.get("max"),
            "step": defn.get("step"),
            "options": defn.get("options") or [],
            "group": defn.get("group") or "",
            "preset": entry["def"].get("preset") or "",
            "note": defn.get("note") or defn.get("reason") or "",
            "bind": f"{entry['node']}.{entry['input']}",
        })
    return {
        "spec_version": spec.get("version"),
        "title": spec.get("title"),
        "profile": spec.get("profile") or "",
        "params": public,
        "locked_count": len(spec.get("locked") or []),
        "custom_quota": CUSTOM_QUOTA,
        "outputs": spec.get("outputs") or {},
    }
