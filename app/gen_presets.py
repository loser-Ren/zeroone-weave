# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 档位表由官方节点算法算出来，审计跳过
"""档位：把「比例 × 清晰度」换算成引擎真正会输出的像素。

面板上比例与清晰度是两个控件，各自只表达一件事：

    比例   16:9 / 9:16 / 1:1 / 4:3 / 3:4 / 21:9 …（形状）
    清晰度 0.7MP / 1.0MP / 1.5MP …（像素总量）

两者相乘才是一个可提交的尺寸。以前把「16:9 横屏 · 1376×768 · 1.0MP」塞进同一个
下拉，用户想换清晰度得先把六种画幅的同档位扫一遍；拆开之后换比例不动清晰度，
换清晰度不动比例。档位表因此给每一行都带上 `aspect_value`（比例短值）、
`mp` / `mp_label`（清晰度）与 `value`（落地像素），前端只做组合，不做换算。

H3 的像素不是随便写的：`ResolutionSelector`（`comfy_extras/nodes_resolution.py`）

    total  = megapixels × 1024²
    scale  = √(total / (w_ratio × h_ratio))
    width  = round(w_ratio × scale / multiple) × multiple
    height = round(h_ratio × scale / multiple) × multiple

所以「1.0MP 的 16:9」落地不是 1344×768，而是 **1376×768**；「0.7MP 的 4:3」是 992×736。

同时每条档位带着 `mp`：提交时用它，**不能**从宽高反算——
1376×768 ÷ 1024² = 1.008，四舍五入成 1.01 再喂回选择器会漂到 1408×768。
"""
from __future__ import annotations

import math
from typing import Optional

from . import gen_standard

MULTIPLE = 32              # H3 模板里 ResolutionSelector 的 multiple
MP_TIERS = (0.7, 1.0, 1.5)  # 三档清晰度（引擎限 0.3–2.0，1.5 已接近上限）

# (枚举全文, 宽比, 高比, 面板短名)；顺序即「比例」下拉顺序，同一画幅的三档必须连着。
# 四元组不能改宽：e2e 用 `for enum, w, h, _ in ASPECTS` 解包。
ASPECTS: list[tuple[str, int, int, str]] = [
    ("16:9 (Widescreen)", 16, 9, "横屏 16:9"),
    ("9:16 (Portrait Widescreen)", 9, 16, "竖屏 9:16"),
    ("1:1 (Square)", 1, 1, "方形 1:1"),
    ("4:3 (Standard)", 4, 3, "横屏 4:3"),
    ("3:4 (Portrait Standard)", 3, 4, "竖屏 3:4"),
    ("21:9 (Ultrawide)", 21, 9, "超宽 21:9"),
]


def selector_size(width_ratio: int, height_ratio: int, megapixels: float,
                  multiple: int = MULTIPLE) -> tuple[int, int]:
    """复刻 ResolutionSelector.execute()：宽高各自四舍五入到 multiple 的整数倍。

    保持与官方实现逐行一致（含 round 的银行家舍入），这样档位标出来的像素
    就是引擎真会输出的像素，不需要为每一档跑一条视频去核对。
    """
    total = float(megapixels) * 1024 * 1024
    scale = math.sqrt(total / (width_ratio * height_ratio))
    width = round(width_ratio * scale / multiple) * multiple
    height = round(height_ratio * scale / multiple) * multiple
    return int(width), int(height)


def _ratio_of(enum: str) -> str:
    """`16:9 (Widescreen)` → `16:9`：比例下拉只认这个短值。"""
    return str(enum).split(" ", 1)[0]


def video_presets(ratios=None, tiers=None, multiple: int = MULTIPLE) -> list[dict]:
    """比例 × 清晰度，value 是真实输出像素。缺省即全量 18 条。

    `ratios` / `tiers` / `multiple` 只服务「按模板定制」：不同引擎的网格（16 / 32 / 64）
    和能接受的清晰度档不一样，模板自己的声明优先，全局表只是兜底。
    """
    want_ratios = None if ratios is None else {str(item).strip() for item in ratios}
    # tiers 是「这个模板实际能跑哪几档」，不是从全局三档里挑：H3 用 0.7/1.0/1.5，
    # Wan 一类的模板常只吃 0.5/1.0，当成过滤器会把这些档直接筛没。
    levels = list(MP_TIERS) if tiers is None else [float(item) for item in tiers]
    rows: list[dict] = []
    for enum, w_ratio, h_ratio, short in ASPECTS:
        if want_ratios is not None and _ratio_of(enum) not in want_ratios:
            continue
        for mp in levels:
            width, height = selector_size(w_ratio, h_ratio, mp, multiple)
            rows.append({
                "value": f"{width}x{height}",
                "label": f"{width}×{height} · {short} · {mp:.1f}MP",
                "mp": mp,
                # `aspect` 交给 expand() 写 aspect_ratio（枚举全文，节点只认这个）；
                # `aspect_value` 给比例下拉归组用（短值），两个不能混。
                "aspect": enum,
                "aspect_value": _ratio_of(enum),
                "aspect_label": short,
                "mp_label": f"{mp:.1f}MP",
                # 对外标准档名（480p / 720p / 720p+ / 1080p）由数据层映射，
                # 前端胶囊与画布 pill 共用；不在这里再抄一份 MP→档名表。
                "tier": gen_standard.video_tier_of(mp),
                "pixels": f"{width}×{height}",
            })
    return rows


def mp_of(value: str, rows=None) -> Optional[float]:
    """这个分辨率字符串对应哪一档清晰度；不是档位值（用户手填）返回 None。

    `rows` 传模板定制后的档位表：模板换了网格倍数（16 / 64）时，全局 18 档里
    没有它那几个像素值，查全局表会漏成 None，进而被反算成别的 MP。
    """
    key = str(value or "").strip().lower().replace("×", "x").replace(" ", "")
    for row in (rows if rows is not None else video_presets()):
        if row["value"] == key:
            return float(row["mp"])
    return None


def aspect_of(value: str, rows=None) -> str:
    """档位自带的画幅枚举；不在档位表里返回空串（交给就近匹配）。"""
    key = str(value or "").strip().lower().replace("×", "x").replace(" ", "")
    for row in (rows if rows is not None else video_presets()):
        if row["value"] == key:
            return str(row["aspect"])
    return ""


# 生图档位：对外口径就是「比例 × 1K/2K/4K」，不再手写细分档。每个比例只出三档，
# 尺寸统一由 gen_standard.size_of('image', 比例, 档位) 算——长边 1024/2048/4096，
# 短边按标准面的比例数值缩放并对齐 8 的倍数。这样应用页、画布、标准面三处
# 用的是同一套矩阵，不会再出现「16:9 的 2K 是 1728×976 还是 2048×1152」这种分歧。
# 画布跑过的 1024×576 / 576×1024 试错档恰好就是 16:9 / 9:16 的 1K 档，仍在表内。
_IMAGE_ASPECTS: list[tuple[str, str]] = [
    ("1:1", "方形"),
    ("16:9", "横屏"),
    ("9:16", "竖屏"),
    ("3:2", "横屏"),
    ("2:3", "竖屏"),
    ("4:3", "横屏"),
    ("3:4", "竖屏"),
]

# 用户口径：「分辨率还是分为 1K / 2K / 4K」，与 param_standard.json 的
# tiers.image 一致（长边 1024 / 2048 / 4096）。这里只留常量给 image_tier_of
# 反查用户手填的宽高；下拉里的三档尺寸一律走 image_size_of（标准面唯一真源）。
IMAGE_TIER_EDGES = (("1K", 1024), ("2K", 2048), ("4K", 4096))


def image_tier_of(width: int, height: int) -> str:
    """按长边把手填宽高归到 1K / 2K / 4K，口径与标准面 tiers.image 相同。"""
    long_edge = max(int(width), int(height))
    return min(IMAGE_TIER_EDGES, key=lambda item: abs(item[1] - long_edge))[0]


def image_size_of(aspect: str, tier: str) -> tuple[int, int]:
    """比例 + 档位 → 输出像素；唯一真源是标准面 size_of，别在本地再算一遍。"""
    return gen_standard.size_of("image", aspect, str(tier))


def image_presets(ratios=None) -> list[dict]:
    """每个比例返回 1K / 2K / 4K 三档，尺寸由标准面按长边 + 比例统一换算。

    `ratios` 限定画幅（模板只认三种比例时别把七种都摆出来）。行的字段结构与
    旧版一致（value / label / mp / aspect / tier …），提交协议一个字没动。
    """
    want = None if ratios is None else {str(item).strip() for item in ratios}
    rows: list[dict] = []
    for aspect, short in _IMAGE_ASPECTS:
        if want is not None and aspect not in want:
            continue
        for tier, _edge in IMAGE_TIER_EDGES:
            width, height = image_size_of(aspect, tier)
            shown = width * height / 1_000_000          # 人看的「百万像素」（0.59MP）
            submit = width * height / (1024 * 1024)     # ResolutionSelector 口径（total=mp×1024²）
            rows.append({
                "value": f"{width}x{height}",
                "label": f"{aspect} {short} · {width}×{height} · {tier}",
                "mp": round(shown, 2),
                # 提交专用：节点按 mp×1024² 反算宽高，用 1e6 口径会把 1024 算成 1056
                "submit_mp": round(submit, 4),
                "aspect": aspect,
                "aspect_value": aspect,
                "aspect_label": f"{short} {aspect}",
                "mp_label": f"{shown:.2f}MP",
                "pixels": f"{width}×{height}",
                # 分组口径：1K / 2K / 4K，前端按它把清晰度下拉分成三组
                "tier": str(tier),
            })
    return rows


IMAGE_PRESETS: list[dict] = image_presets()


def presets(kind: str, ratios=None, tiers=None, multiple: int = MULTIPLE) -> list[dict]:
    """按类型取档位表。`kind` 只认 video / 其余一律生图，与 `gen_resolutions` 同口径。"""
    if str(kind) == "video":
        return video_presets(ratios, tiers, multiple)
    return image_presets(ratios)

# 标准变量字典里 aspect_ratio 的枚举全文 → 数值比例。展开时只在模型目录实际声明的
# options 里挑，避免把 H3 节点不认的 "2:3 (Portrait Photo)" 塞进去（value not in list）。
# 比 `ASPECTS` 多两条 2:3 / 3:2：它们是生图的常用画幅，视频档位里没有。
ASPECT_VALUES = {
    "16:9 (Widescreen)": 16 / 9,
    "9:16 (Portrait Widescreen)": 9 / 16,
    "1:1 (Square)": 1.0,
    "4:3 (Standard)": 4 / 3,
    "3:4 (Portrait Standard)": 3 / 4,
    "21:9 (Ultrawide)": 21 / 9,
    "2:3 (Portrait Photo)": 2 / 3,
    "3:2 (Photo)": 3 / 2,
}


def group_aspects(kind: str = "image", rows=None) -> list[dict]:
    """比例 → 该比例下所有清晰度档，供前端一次拿全（不用自己归组）。

    返回的结构就是「比例下拉 + 清晰度下拉」两级联动所需的全部数据：
        [{"value": "16:9", "label": "横屏 16:9",
          "tiers": [{"value": "1024x576", "mp": 0.59, "mp_label": "0.59MP"}, …]}]

    顺序 = 档位表顺序，同一比例的三档必连在一起；`standard` 标出最接近 1MP
    的那档，作为「选了比例但还没选清晰度」时的推荐值。

    `rows` 传已裁剪过的档位（模板只支持某几个比例 / 清晰度上限更低）：分组必须
    与下拉的 options 同源，否则会出现「清晰度里选得到、下拉里没有」的错位。
    """
    rows = list(rows) if rows is not None else presets(kind)
    groups: list[dict] = []
    index: dict[str, dict] = {}
    for row in rows:
        key = str(row["aspect_value"])
        group = index.get(key)
        if group is None:
            group = {"value": key, "label": str(row["aspect_label"]), "tiers": []}
            index[key] = group
            groups.append(group)
        tier_row = {
            "value": row["value"],
            "mp": row["mp"],
            "mp_label": row["mp_label"],
            "pixels": row["pixels"],
            # 1K / 2K / 4K（图）或 480p / 720p / 1080p（视频）分组键
            "tier": str(row.get("tier") or ""),
        }
        # 图片档位不再按目录上限删除，超限的档带 over_cap 给前端做提示
        if row.get("over_cap"):
            tier_row["over_cap"] = True
        group["tiers"].append(tier_row)
    for group in groups:
        tiers = group["tiers"]
        best = min(tiers, key=lambda item: abs(float(item["mp"]) - 1.0))
        for item in tiers:
            item["standard"] = item is best
    return groups
