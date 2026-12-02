# -*- coding: utf-8 -*-
"""自定义参数（custom 层）：目录、绑定、合规校验。

custom 是三层契约里唯一"模板私有"的一层。为了不让它变成随便塞字段的后门，规则是：

  1. 先查目录（workflows/_spec/custom_params.json）。同一个旋钮在任何工作流里都必须
     同 id、同中文标签、同量纲、同范围 —— 这样前端和调用方不用为每个模板学一套参数。
  2. 目录里没有的，允许用户自己写（ad-hoc），但必须补齐 label / type / 范围 / reason，
     并通过同样的校验；推断出来的范围会带上 range=inferred，lint 会提示写死。
  3. 无论哪一种，条目都必须带 preset 或 source 之一，且 id 以 c_ 开头 —— 避免与标准
     变量重名，也让"这个参数不是标准件"在 JSON 里一眼可辨。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from .workflow_vars import SpecError

CUSTOM_ID_RE = re.compile(r"^c_[a-z][a-z0-9_]{1,29}$")
TYPES = {"int", "float", "bool", "text", "enum", "image", "video", "audio"}
NUMERIC = {"int", "float"}
DEFAULT_QUOTA = 2
# 硬上限只约束「模板作者显式声明 custom_quota」这一档，默认仍是 2。
# 2026-11-21 由 3 提到 6：扩图画板需要四边独立的扩/裁参数（左/右/上/下），
# 加上采样长边一共 5 个，3 装不下；6 给同类「多方向几何参数」留一格余量。
HARD_CAP = 6
_CACHE: dict[str, dict] = {}


def catalog_path() -> Path:
    from . import config

    return Path(config.WORKFLOW_DIR) / "_spec" / "custom_params.json"


def catalog() -> dict:
    """目录本体，按 mtime 失效。缺文件时退化为空目录（只允许 ad-hoc）。"""
    path = catalog_path()
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError:
        stamp = ""
    if not stamp:
        return {"rules": {"quota": DEFAULT_QUOTA, "hard_cap": HARD_CAP}, "presets": {}}
    if stamp not in _CACHE:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
        _CACHE.clear()
        _CACHE[stamp] = {
            "rules": data.get("rules") or {},
            "groups": data.get("groups") or {},
            "presets": {item["id"]: item for item in data.get("presets") or []},
        }
    return _CACHE[stamp]


def preset(preset_id: str) -> Optional[dict]:
    return catalog()["presets"].get(str(preset_id or ""))


def preset_for_input(input_name: str, auto_only: bool = False) -> Optional[dict]:
    """按节点字段名反查目录。auto_only 时只返回允许自动绑定的预设。

    自动绑定只给"模型/LoRA 与尺寸"这类创意决策面；采样细节（τ、tile）与生成模式
    必须由作者用 --custom 显式提出，免得配额被内部旋钮占满。
    """
    name = str(input_name or "")
    for item in catalog()["presets"].values():
        if auto_only and not item.get("auto"):
            continue
        if name in (item.get("input") or []):
            return item
    return None


def infer_range(value: Any) -> tuple[float, float, float]:
    """给 ad-hoc 数值参数推一个保守范围：不猜创意口径，只保证不至于跑飞。"""
    if isinstance(value, bool):
        return 0, 1, 1
    if isinstance(value, int):
        return 0, max(2, abs(value) * 2), 1
    base = float(value)
    if 0 < base <= 1:
        return 0.0, 1.0, 0.05
    return 0.0, round(max(2.0, abs(base) * 2), 2), 0.05


def from_preset(preset_id: str, node: str, input_name: str, default: Any) -> dict:
    item = preset(preset_id)
    if not item:
        raise SpecError("bad_custom", f"目录里没有自定义参数预设：{preset_id}")
    entry = {
        "id": f"c_{item['id']}",
        "node": str(node),
        "input": str(input_name),
        "preset": item["id"],
        "label": item.get("label") or item["id"],
        "type": item.get("type") or "text",
        "group": item.get("group") or "other",
        "default": default if default is not None else item.get("default_hint"),
        "reason": item.get("why") or "目录内预设",
        "note": item.get("note") or "",
        "source": "catalog",
    }
    for key in ("min", "max", "step", "options"):
        if item.get(key) is not None:
            entry[key] = item[key]
    return entry


def from_user(node: str, input_name: str, default: Any, **extra: Any) -> dict:
    """用户在 config 里自己写的参数：类型由默认值推断，范围可显式给。"""
    if isinstance(default, bool):
        kind = "bool"
    elif isinstance(default, int):
        kind = "int"
    elif isinstance(default, float):
        kind = "float"
    else:
        kind = "text"
    entry = {
        "id": str(extra.get("id") or f"c_{re.sub(r'[^a-z0-9]+', '_', str(input_name).lower())}"),
        "node": str(node),
        "input": str(input_name),
        "label": str(extra.get("label") or input_name),
        "type": kind,
        "group": str(extra.get("group") or "other"),
        "default": default,
        "reason": str(extra.get("reason") or "工作流特有参数，标准变量无法表达"),
        "source": "user",
    }
    if kind in NUMERIC:
        lo, hi, step = infer_range(default)
        entry.update({"min": lo, "max": hi, "step": step, "range": "inferred"})
        for key in ("min", "max", "step"):
            if extra.get(key) is not None:
                entry[key] = extra[key]
        if extra.get("min") is not None or extra.get("max") is not None:
            entry["range"] = "explicit"
        # 整数参数不允许 0.05 这类步长（老 config 里混着写），统一抬到 1
        if kind == "int" and float(entry["step"]) < 1:
            entry["step"] = 1
    if extra.get("options"):
        entry["type"] = "enum"
        entry["options"] = list(extra["options"])
    return entry


def _check_numbers(name: str, decl: dict, label: str) -> None:
    lo, hi, step = decl.get("min"), decl.get("max"), decl.get("step")
    if lo is None or hi is None or step is None:
        raise SpecError("bad_custom", f"{name} 是数值参数，必须写 min/max/step")
    if float(lo) > float(hi):
        raise SpecError("bad_custom", f"{name} 的 min({lo}) 大于 max({hi})")
    if float(step) <= 0:
        raise SpecError("bad_custom", f"{name} 的 step 必须大于 0")
    if decl.get("type") == "int" and float(step) < 1:
        raise SpecError("bad_custom", f"{name} 是整数参数，step 不能小于 1")
    value = decl.get("default")
    if value is None:
        return
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise SpecError("bad_custom", f"{name} 的默认值不是数字：{value!r}")
    if not float(lo) <= float(value) <= float(hi):
        raise SpecError("bad_custom", f"{name} 的默认值 {value} 不在 [{lo}, {hi}] 内", label=label)


def _check_preset(name: str, decl: dict) -> None:
    pid = str(decl.get("preset") or "")
    if not pid:
        return
    item = preset(pid)
    if not item:
        raise SpecError("bad_custom", f"{name} 引用了目录里不存在的预设：{pid}")
    suffix = name[len(f"c_{pid}"):]
    # 同一个预设可能要挂到多个节点上（三个 LoRA 各有 strength_model），id 必须唯一，
    # 所以允许 c_<preset>_<后缀>；后缀前必须是下划线，避免 c_lora_strengthx 这种
    # 只是长得像的 id 混进预设体系。
    if suffix and not suffix.startswith("_"):
        raise SpecError("bad_custom", f"{name} 绑定了预设 {pid}，id 必须是 c_{pid} 或 c_{pid}_<后缀>")
    for key in ("type", "min", "max", "step", "options", "label"):
        expected = item.get(key)
        if expected is None:
            continue
        actual = decl.get(key)
        if key == "label" and suffix:
            # 多节点复用时 label 允许带「（节点 394）」这类区分后缀，语义仍以预设为准
            if not str(actual or "").startswith(str(expected)):
                raise SpecError("bad_custom", f"{name} 的 label={actual!r} 应以预设名 {expected!r} 开头")
            continue
        if actual != expected:
            raise SpecError("bad_custom", f"{name} 的 {key}={actual!r} 与目录预设不一致（应为 {expected!r}）")


def validate(name: str, decl: dict) -> list[str]:
    """校验一条 custom 条目。致命问题抛 SpecError，风格问题以 warning 返回。"""
    warns: list[str] = []
    if not CUSTOM_ID_RE.match(name):
        raise SpecError("bad_custom", f"自定义参数命名必须是 c_<snake_case>：{name}")
    kind = str(decl.get("type") or "")
    if kind not in TYPES:
        raise SpecError("bad_custom", f"{name} 的类型 {kind!r} 不在 {sorted(TYPES)} 里")
    label = str(decl.get("label") or "").strip()
    if not label:
        raise SpecError("bad_custom", f"{name} 缺 label（给用户看的中文名）")
    if not str(decl.get("reason") or "").strip():
        raise SpecError("bad_custom", f"{name} 缺 reason（为什么标准变量表达不了）")
    if not str(decl.get("input") or "").strip():
        raise SpecError("bad_custom", f"{name} 缺 input（写到节点的哪个字段）")
    if kind in NUMERIC:
        _check_numbers(name, decl, label)
    if kind == "enum":
        options = decl.get("options") or []
        if len(options) < 2:
            raise SpecError("bad_custom", f"{name} 是枚举，options 至少两项")
        if decl.get("default") not in options:
            raise SpecError("bad_custom", f"{name} 的默认值 {decl.get('default')!r} 不在 options 里")
    if kind == "bool" and not isinstance(decl.get("default"), bool):
        raise SpecError("bad_custom", f"{name} 是布尔参数，默认值必须是 true/false")
    _check_preset(name, decl)
    if label == str(decl.get("input")):
        warns.append(f"W6 {name} 的 label 与字段名相同（{label}），用户看不懂，建议写中文名")
    if decl.get("range") == "inferred":
        warns.append(f"W7 {name} 的范围是推断的，建议显式写 min/max/step")
    return warns
