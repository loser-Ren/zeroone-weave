# -*- coding: utf-8 -*-
"""对外参数标准（param-standard）：应用页与接口只认这几项。

用户口径：「9:16 + 1K」和「一个自定义 宽×高」是同一件事的两种说法，换算一下就行，
不该让用户对着画幅 / 清晰度 / 宽 / 高四套尺寸各填一遍；也不该让生图模型出现「时长」。

所以分三层：

    对外标准（本模块，照 Seedance / Doubao 的字段口径）
        ↓ 换算（比例+档位 ↔ 宽高、秒 ↔ 帧）
    中间标准变量（workflows/_spec/standard_vars.json，契约里真正写盘的名字）
        ↓ 映射（契约 entries 的 node.input）
    工作流节点字段（用户导入的那张图）

导入时按标准面逐项「一一对应」：能直连的直连，形状不同的标成「换算落地」，
工作流里压根没有的标成「这条工作流没有」——不造假参数，也不硬塞默认值。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from . import config

SCHEMA = "param-standard/v1"
SIZE_FACETS = ("ratio", "tier", "size")
_CACHE: dict[str, dict] = {}
STATUS_CN = {"direct": "直接对应", "convert": "换算落地", "missing": "这条工作流没有"}


def spec_path() -> Path:
    return Path(config.WORKFLOW_DIR) / "_spec" / "param_standard.json"


def spec() -> dict:
    """标准面定义（按 mtime 失效缓存）；文件缺失时返回空骨架，不抛异常。"""
    path = spec_path()
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError:
        return {"schema": SCHEMA, "kinds": {}, "tiers": {}, "ratio_options": []}
    if stamp not in _CACHE:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        _CACHE.clear()
        _CACHE[stamp] = data if isinstance(data, dict) else {}
    return _CACHE[stamp]


def kinds() -> list[dict]:
    """登记了标准面的产物类型。"""
    return [{"id": key, "label": str(val.get("label") or key)}
            for key, val in (spec().get("kinds") or {}).items()]


def facets(kind: str) -> list[dict]:
    """这一产物类型的对外标准字段，顺序就是面板顺序。"""
    kind = "video" if str(kind) == "video" else "image" if str(kind) == "image" else "audio" \
        if str(kind) == "audio" else "image"
    doc = spec()
    table = doc.get("kinds") or {}
    item = table.get(kind) or {}
    out: list[dict] = []
    for raw in item.get("facets") or []:
        facet = dict(raw)
        facet["kind"] = kind
        if facet.get("type") == "ratio":
            facet["options"] = [{"value": str(o.get("id")), "label": str(o.get("label"))}
                                for o in doc.get("ratio_options") or []]
        if facet.get("id") == "tier":
            tiers = (doc.get("tiers") or {}).get(kind) or {}
            facet["options"] = [{"value": str(o.get("id")), "label": str(o.get("label"))}
                                for o in tiers.get("options") or []]
            facet["label"] = str(facet.get("label") or tiers.get("label") or "清晰度")
        out.append(facet)
    return out


def facet_vars(kind: str) -> set:
    """标准面覆盖到的中间标准变量（含换算后要写的派生项）。"""
    return {str(var) for facet in facets(kind) for var in facet.get("maps") or []}


def ratio_value(ratio: Any) -> float:
    for item in spec().get("ratio_options") or []:
        if str(item.get("id")) == str(ratio or "").strip():
            return float(item.get("value") or 1.0)
    return 1.0


def video_tier_of(mp: Any) -> str:
    """H3 的 MP 档 → 对外标准档（1.0MP 标 720p+，不假称 1080p）。

    映射只在 `param_standard.json.tiers.video` 里维护；应用页、画布、工作流换算
    都读这里，避免三处各写一份 MP→档名表，改一个档就错位。
    """
    table = (spec().get("tiers") or {}).get("video") or {}
    options = table.get("options") or []
    try:
        value = float(mp)
    except (TypeError, ValueError):
        return ""
    for item in options:
        for key, alias in (item.get("aliases") or {}).items():
            try:
                hit = abs(float(key) - value) < 0.0001
            except (TypeError, ValueError):
                hit = str(key) == str(value)
            if hit:
                return str(alias)
    best, gap = "", None
    for item in options:
        try:
            diff = abs(float(item.get("mp")) - value)
        except (TypeError, ValueError):
            continue
        if gap is None or diff < gap:
            best, gap = str(item.get("id") or ""), diff
    return best


def _round_to(value: float, step: int) -> int:
    step = max(int(step), 1)
    return max(step, int(round(float(value) / float(step))) * step)


def _round8(value: float) -> int:
    return _round_to(value, 8)


def size_of(kind: str, ratio: str = "", tier: str = "") -> tuple[int, int]:
    """标准面 → 具体宽高（9:16 + 1K → 576×1024；720p + 16:9 → 1280×720）。

    生图优先读 `param_standard.json` 的 `matrix.image`（比例 × 档位的显式配置，
    见文件内 note）——改那张表即可调整默认分辨率，不用动代码。配置里没有的
    比例 / 档位（或文件缺了 matrix）回退到下面的算法现算：生图按长边、生视频
    按短边（与两家 API 的 720p / 1080p 口径一致），两边都对齐 8 的倍数，
    latent 尺寸不整会被采样器截断。
    """
    doc = spec()
    # ① 生图走显式配置：matrix.image[比例][档位] = [宽, 高]
    if str(kind or "image") == "image":
        cell = (((doc.get("matrix") or {}).get("image") or {})
                .get(str(ratio or "")) or {}).get(str(tier or ""))
        if isinstance(cell, (list, tuple)) and len(cell) >= 2:
            try:
                return int(cell[0]), int(cell[1])
            except (TypeError, ValueError):
                pass
    # ② 兜底算法：配置缺失 / 视频 / 未知组合都还能算。
    #    对齐步长按模板真实要求：生图模板的 ResolutionSelector 是 multiple=32
    #    （只对齐 8 会让界面写 1024×680、模板实际出 1024×672 —— 用户看到的是
    #    「按比例选的和出来的一样吗」这种对不上的账），视频侧沿用 8。
    step = 32 if str(kind or "image") == "image" else 8

    def _align(value: float) -> int:
        return _round_to(value, step)

    table = (doc.get("tiers") or {}).get(str(kind or "image")) or {}
    edge = 1024
    for item in table.get("options") or []:
        if str(item.get("id")) == str(tier or ""):
            edge = int(item.get("edge") or edge)
    value = ratio_value(ratio)
    if str(table.get("basis")) == "short":
        if value >= 1:
            return _align(edge * value), _align(edge)
        return _align(edge), _align(edge / value)
    if value >= 1:
        return _align(edge), _align(edge / value)
    return _align(edge * value), _align(edge)


def nearest_ratio(width: Any, height: Any) -> str:
    """反查：工作流给的是宽高时，等价的比例是哪一档。"""
    try:
        value = float(width) / float(height)
    except (TypeError, ValueError, ZeroDivisionError):
        return ""
    best, gap = "", None
    for item in spec().get("ratio_options") or []:
        diff = abs(float(item.get("value") or 1.0) - value)
        if gap is None or diff < gap:
            best, gap = str(item.get("id")), diff
    return best


def nearest_tier(kind: str, width: Any, height: Any) -> str:
    """反查：工作流的宽高最接近哪一档清晰度。"""
    table = (spec().get("tiers") or {}).get(str(kind or "image")) or {}
    try:
        edge = float(min(width, height)) if str(table.get("basis")) == "short" \
            else float(max(width, height))
    except (TypeError, ValueError):
        return ""
    best, gap = "", None
    for item in table.get("options") or []:
        diff = abs(float(item.get("edge") or 0) - edge)
        if gap is None or diff < gap:
            best, gap = str(item.get("id")), diff
    return best


def _hint(facet: dict, targets: list[dict], kind: str) -> str:
    """一句话说清「这一项在你这张图里是怎么落地的」。"""
    names = [row["var"] for row in targets]
    fid = str(facet.get("id"))
    if not names:
        if fid == "duration":
            return "这条工作流没有时长（出图片），该字段不出控件"
        if fid in ("ratio", "tier", "size"):
            return "这条工作流没有可写的尺寸字段，尺寸固定为模板值"
        return "工作流里没有对应字段，该字段不出控件"
    where = "、".join(row["node"] + "." + row["input"] for row in targets[:3])
    if fid in ("ratio", "tier", "size"):
        if "width" in names and "height" in names:
            return f"工作流只有 宽×高：比例 + 档位换算后写 {where}"
        if "megapixels" in names:
            return f"工作流按总像素缩放：比例 + 档位换算成画幅与百万像素后写 {where}"
        return f"工作流用画幅枚举：按比例就近取整后写 {where}"
    if fid == "duration" and "duration_seconds" not in names:
        return f"工作流按帧数表达时长：秒数换算成帧后写 {where}"
    return f"直接写 {where}"


def align(work: dict = None, entries: Optional[dict] = None, kind: str = "image",
          decisions: Optional[dict] = None) -> dict:
    """一一对应表：标准字段 ← 工作流落点（含要不要换算、工作流里有没有）。

    `decisions` 是 workflow_probe.decide_fields 的 fields（(node,input) → 处置），
    `entries` 是契约 entries（变量名 → node/input）。两者给哪个都能算，一起给最准。
    """
    index: dict[str, dict] = {}
    for row in (decisions or {}).values():
        var = str(row.get("var") or "")
        if var and var not in index:
            index[var] = {"var": var, "node": str(row.get("node") or ""),
                          "input": str(row.get("input") or ""),
                          "mode": str(row.get("mode") or "")}
    for name, entry in (entries or {}).items():
        index.setdefault(str(name), {"var": str(name), "node": str(entry.get("node") or ""),
                                     "input": str(entry.get("input") or ""),
                                     "mode": "open"})
    rows: list[dict] = []
    for facet in facets(kind):
        targets = [index[var] for var in facet.get("maps") or [] if var in index]
        if not targets:
            status = "missing"
        elif str(facet.get("id")) in SIZE_FACETS:
            status = "convert"
        elif str(facet.get("convert")) != "identity" and len(targets) > 1:
            status = "convert"
        elif str(facet.get("id")) == "duration" and not any(
                row["var"] == "duration_seconds" for row in targets):
            status = "convert"
        else:
            status = "direct"
        row = {key: facet.get(key) for key in
               ("id", "label", "type", "group", "required", "default", "options",
                "min", "max", "unit", "derived") if key in facet}
        row.update({"status": status, "status_label": STATUS_CN[status],
                    "targets": [{"var": t["var"], "node": t["node"], "input": t["input"]}
                                for t in targets],
                    "hint": _hint(facet, targets, kind)})
        rows.append(row)
    counts = {key: sum(1 for row in rows if row["status"] == key) for key in STATUS_CN}
    counts["total"] = len(rows)
    return {"schema": SCHEMA, "kind": kind,
            "kind_label": str(((spec().get("kinds") or {}).get(kind) or {}).get("label")
                              or kind),
            "rows": rows, "counts": counts,
            "note": "标准面是目标、工作流是实现：形状不同的标「换算落地」，"
                    "工作流里没有的标「这条工作流没有」，都不造假参数。"}


def preset_ratio(kind: str) -> str:
    """默认比例：视频 16:9、生图 1:1（与两家 API 的默认口径一致）。"""
    return "16:9" if str(kind) == "video" else "1:1"


def preset_tier(kind: str) -> str:
    table = (spec().get("tiers") or {}).get(str(kind or "image")) or {}
    options = table.get("options") or []
    wanted = "720p" if str(kind) == "video" else "1K"
    for item in options:
        if str(item.get("id")) == wanted:
            return wanted
    return str((options[0] if options else {}).get("id") or "")
