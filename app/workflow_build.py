# -*- coding: utf-8 -*-
"""把分类结果组装成 config.json（spec v2），并支持作者覆写。

分类在内核 app/workflow_probe.py；这里只管"落成契约"：覆写顺序、custom 条目构造、
v1 fields 派生、mini_cards 继承、以及给人看的报告。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from . import workflow_custom, workflow_spec, workflow_vars
from .workflow_probe import classify, pick_outputs, var_rank

_NOTES: list[str] = []


def note(message: str) -> None:
    """覆写过程的提示。app 层不直接 print，交回 CLI 或调用方输出。"""
    _NOTES.append(message)


def take_notes() -> list[str]:
    """取走本次导入产生的提示（调用方负责打印/落日志）。"""
    notes, _NOTES[:] = list(_NOTES), []
    return notes


def drop(result: dict, node: str, name: str) -> None:
    for bucket in ("locked", "standard", "custom"):
        result[bucket] = [item for item in result[bucket]
                          if not (item.get("node") == node and item.get("input") == name)]


def custom_for(target: str, hit: dict, taken: list) -> dict:
    """把 pool/locked 里的字段变成 custom 条目：显式预设 > 按字段名反查 > 用户自写。"""
    node, _, rest = target.partition(".")
    name, _, preset_id = rest.partition(":")
    value = hit["value"] if isinstance(hit, dict) else hit
    if not preset_id:
        auto = workflow_custom.preset_for_input(name)
        preset_id = auto["id"] if auto else ""
    if preset_id:
        item = workflow_custom.from_preset(preset_id, node, name, value)
    else:
        item = workflow_custom.from_user(node, name, value)
    # 同一个 id 只能出现一次：预设复用到另一层 LoRA 时加节点号，并把节点号写进
    # label/note，面板上两行「LoRA 强度」才分得清是哪一路。
    if any(existing["id"] == item["id"] for existing in taken):
        item["id"] = f"{item['id']}_{node}"[:32]
        if item.get("preset"):
            item["label"] = f"{item.get('label') or name}（节点 {node}）"[:40]
        item["note"] = (str(item.get("note") or "") + f" 节点 {node}").strip()
    return item


def note(message: str) -> None:
    """覆写过程的提示。app 层不直接 print，交回 CLI 或调用方输出。"""
    _NOTES.append(message)


def apply_overrides(result: dict, overrides: dict, workflow: dict, profile_name: str) -> None:
    """作者覆写：freeze 固定、expose 提升为标准变量、custom 强制暴露。

    顺序很重要：先 drop 再从池子里取，最后才写目标层。反过来写会被 drop 自己删掉
    （曾经 --freeze/--expose/--custom 三个开关全部静默失效）。
    """
    quota = int(workflow_vars.profile(profile_name).get("custom_quota") or workflow_custom.DEFAULT_QUOTA)
    allowed = workflow_vars.exposed(profile_name)
    for spec_text in overrides.get("freeze") or []:
        target, _, raw = spec_text.partition("=")
        node, _, name = target.partition(".")
        value = json.loads(raw) if raw else None
        drop(result, node, name)
        result["locked"].append({"node": node, "input": name, "value": value, "reason": "手工固定（--freeze）"})
    for spec_text in overrides.get("expose") or []:
        target, _, var_id = spec_text.partition(":")
        node, _, name = target.partition(".")
        scale = (workflow_spec.duration_scale(workflow, node)
                 if var_id == "duration_seconds" else {"kind": "identity"})
        drop(result, node, name)
        result["standard"].append({"var": var_id, "node": node, "input": name, "scale": scale})
        if var_id not in allowed:
            result["expose_extra"].append(var_id)
    for target in overrides.get("custom") or []:
        node, _, rest = target.partition(".")
        name = rest.partition(":")[0]
        hit = next((f for f in result["pool"] if f["node"] == node and f["input"] == name), None)
        if hit is None:
            hit = next((x for x in result["locked"] if x["node"] == node and x["input"] == name), None)
        if hit is None:
            note(f"跳过 --custom {target}：工作流里没有这个字段")
            continue
        if len(result["custom"]) >= quota:
            note(f"跳过 --custom {target}：已到配额 {quota}")
            continue
        drop(result, node, name)
        item = custom_for(target, hit, result["custom"])
        result["custom"].append(item)
        tag = f"预设 {item['preset']}" if item.get("preset") else "用户自定义"
        note(f"自定义参数 {item['id']} ← {node}.{name}（{tag}）")


def derive_fields(config: dict) -> list[dict]:
    """从 standard + custom 派生 v1 fields，给 gpu_smoke / 旧验证脚本留兼容口。"""
    fields = []
    for item in config["standard"]:
        defn = workflow_vars.workflow_vars()[item["var"]]
        fields.append({
            "id": f"f_{item['var']}", "node": item["node"], "input": item["input"],
            "name": defn.get("label") or item["var"], "type": defn.get("type") or "text",
            "default": item.get("default", defn.get("default")),
            "min": defn.get("min"), "max": defn.get("max"),
            "step": defn.get("step"), "options": defn.get("options") or [],
            "random_enabled": True if defn.get("random") else None,
            "bind_prompt": True if item["var"] == "prompt" else None,
        })
    for item in config["custom"]:
        fields.append({
            "id": item["id"], "node": item["node"], "input": item["input"],
            "name": item["label"], "type": item["type"], "default": item["default"],
            "min": item.get("min"), "max": item.get("max"), "step": item.get("step"),
            "options": item.get("options") or [], "random_enabled": None, "bind_prompt": None,
        })
    return fields


def build_config(workflow: dict, title: str = "", name: str = "",
                 profile_name: Optional[str] = None, overrides: Optional[dict] = None,
                 old_config: Optional[Path] = None) -> dict:
    """产出一份完整的 config.json（不含写盘）。"""
    profile_name = profile_name or workflow_spec.auto_profile(workflow)
    quota = int(workflow_vars.profile(profile_name).get("custom_quota") or workflow_custom.DEFAULT_QUOTA)
    result = classify(workflow, profile_name)
    result["expose_extra"] = []
    apply_overrides(result, overrides or {}, workflow, profile_name)
    result["standard"].sort(key=lambda item: var_rank(item["var"]))
    config: dict[str, Any] = {
        "spec_version": workflow_spec.SPEC_VERSION,
        "title": title or name or "未命名工作流",
        "workflow": name or "",
        "profile": profile_name,
        "custom_quota": quota,
        "expose_extra": result["expose_extra"],
        "outputs": pick_outputs(workflow),
        "locked": result["locked"],
        "standard": result["standard"],
        "custom": result["custom"],
    }
    config["fields"] = derive_fields(config)
    config["mini_cards"] = read_mini_cards(old_config)
    return config


def read_mini_cards(path: Optional[Path]) -> dict:
    """旧 config 里的 mini_cards 是前端手绘的，重导入不能丢。"""
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8")) or {}
    except (OSError, json.JSONDecodeError):
        data = {}
    return data.get("mini_cards") or {}


def report(config: dict) -> str:
    quota = config.get("custom_quota") or workflow_custom.DEFAULT_QUOTA
    profile_title = workflow_vars.profile(config.get("profile") or "full").get("title") or ""
    lines = [f"spec v{config['spec_version']} · {config['title']}",
             f"  开放面 {config.get('profile')} —— {profile_title}",
             f"  锁定 {len(config['locked'])} 项 · 标准变量 {len(config['standard'])} 个 · "
             f"自定义 {len(config['custom'])}/{quota} 个"]
    lines.append("  标准变量（多个可入参）：")
    for item in config["standard"]:
        scale = "" if item["scale"]["kind"] == "identity" else f" [{item['scale']['kind']}]"
        lines.append(f"    {item['var']:<18} → {item['node']}.{item['input']}{scale}")
    lines.append("  自定义（少量传参）：")
    for item in config["custom"]:
        tag = f"预设 {item['preset']}" if item.get("preset") else "用户自定义"
        limits = f" [{item.get('min')}, {item.get('max')}]" if item.get("min") is not None else ""
        lines.append(f"    {item['id']:<24} {item['label']} ({tag}) = {item['default']}{limits}")
    if config.get("expose_extra"):
        lines.append(f"  开放面例外（需在 lint 里说明）：{config['expose_extra']}")
    lines.append("  已固定（改动即偏离基线）：")
    for item in config["locked"][:8]:
        lines.append(f"    {item['node']}.{item['input']} = {str(item['value'])[:48]}")
    if len(config["locked"]) > 8:
        lines.append(f"    … 另有 {len(config['locked']) - 8} 项")
    return "\n".join(lines)
