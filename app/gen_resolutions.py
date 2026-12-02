# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 本文件就是那份数据（目录/档位/绑定表），审计跳过
"""统一「分辨率」下拉：目录声明 + 提交时展开成契约里的真实参数。

为什么需要一个虚拟参数
----------------------
同一个「分辨率」在这套系统里有四种互不兼容的落地方式：

  1. H3 视频模板：`ResolutionSelector` 只吃 `aspect_ratio` 枚举全文 + `megapixels`
     浮点，像素由节点按 `multiple=32` 自己算，引擎还把 MP 限死在 0.3–2.0。
  2. 高清生图模板：`width` / `height` 两个 int 标准变量。
  3. 单图编辑 / 放大模板：只有 `megapixels`（`ImageScaleToTotalPixels`，不锁比例）。
  4. 没有契约的老模板：只能走节点补丁改 `EmptyLatentImage` 的 width/height。

让前端按模型去猜该提交哪一个，等于把契约知识复制到每个入口。所以对外只暴露一个
`resolution`（"1344x768" 这种 WxH 字符串），在 `gen_api.submit` 入口按模型能力展开；
展开后的参数名全部是契约里登记过的标准变量，画布/CLI/应用页三条链路共用同一套语义。

红线：只读契约，不猜节点号。第 4 类的节点号是从工作流 JSON 里按 class_type 明确
扫出来的（`EmptyLatentImage` / `EmptySD3LatentImage`），且仅在模板确实没有契约时启用；
有契约但没暴露尺寸变量的模板一律标 `fixed`，不偷偷绕过契约写节点补丁。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

# 档位与「枚举全文 → 数值比例」同属数据层，统一放 `gen_presets`，这里只做换算与落地。
from . import config
from .gen_presets import (ASPECT_VALUES, MULTIPLE, aspect_of, group_aspects,
                          mp_of, presets)

PARAM = "resolution"
SIZE_RE = re.compile(r"^(\d{2,5})\s*[x×]\s*(\d{2,5})$", re.I)
LOCAL_PROVIDERS = ("h3", "comfy-local")
H3_MP_TIERS = (0.7, 1.0, 1.5)   # H3 ResolutionSelector 的三档清晰度

# 视频档位不是手写的：`gen_presets` 按 ResolutionSelector 的官方算法算出来，
# 标签与值是同一份**真实输出像素**（1.0MP 的 16:9 是 1376×768，不是名义上的 1344×768）。
# 每档还带 `mp`，提交时直接用它——从宽高反算会漂（1376×768 → 1.01 → 1408×768）。
VIDEO_PRESETS: list[dict] = presets("video")


class ResolutionError(ValueError):
    """分辨率取值不合法，或模型根本不支持分辨率参数。"""


def parse_size(value: Any) -> tuple[int, int]:
    match = SIZE_RE.match(str(value or "").strip())
    if not match:
        raise ResolutionError(f"分辨率格式应为 宽x高（如 1344x768）：{value!r}")
    width, height = int(match.group(1)), int(match.group(2))
    if not (64 <= width <= 4096 and 64 <= height <= 4096):
        raise ResolutionError(f"宽高要在 64–4096 之间：{width}×{height}")
    return width, height


# ---------------------------------------------------------------- 档位裁剪

# 模板定制表：`workflows/_spec/presets.json`
#
#     {"workflows": {"imported/wan-t2v.json": {
#         "ratios": ["16:9", "9:16"], "tiers": [0.5, 1.0], "multiple": 16,
#         "sizes": ["1280x704"]}}}
#
# 与 `param_standard.json` 分工不同：那份是「对外按什么口径说话」（1K/2K/4K、480p/720p），
# 这份只管「这个模板实际能选什么」。两套别混着改——混了就会出现对外写 1080p、
# 模板只认 720p 的错位。
OVERRIDE_CACHE: dict = {}
_RATIO_TEXT = re.compile(r"(\d+(?:\.\d+)?)\s*[:：/]\s*(\d+(?:\.\d+)?)")


def override_path() -> Path:
    return Path(config.WORKFLOW_DIR) / "_spec" / "presets.json"


def override_spec() -> dict:
    """读模板定制表（按 mtime 失效缓存）；文件缺失/损坏当作没有定制，不抛。"""
    path = override_path()
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError:
        return {}
    if OVERRIDE_CACHE.get("stamp") != stamp:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        OVERRIDE_CACHE.clear()
        OVERRIDE_CACHE["stamp"] = stamp
        OVERRIDE_CACHE["data"] = data if isinstance(data, dict) else {}
    return OVERRIDE_CACHE.get("data") or {}


def override_of(workflow: str) -> dict:
    """这条工作流自己的档位定制；没有则返回空字典（走全局表）。"""
    name = str(workflow or "")
    rows = override_spec().get("workflows")
    if not name or not isinstance(rows, dict):
        return {}
    found = rows.get(name)
    return found if isinstance(found, dict) else {}


def ratio_of(text: Any) -> Optional[float]:
    """`16:9` / `16:9 (Widescreen)` / `1.777` 都归一成数值比例；认不出返回 None。"""
    if isinstance(text, (int, float)):
        return float(text)
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw in ASPECT_VALUES:
        return float(ASPECT_VALUES[raw])
    hit = _RATIO_TEXT.search(raw)
    if hit:
        width, height = float(hit.group(1)), float(hit.group(2))
        if width and height:
            return width / height
    return None


def _size_key(value: Any) -> str:
    return str(value or "").strip().lower().replace("×", "x").replace(" ", "")


def _aspect_allow(model_params: dict) -> set:
    """契约声明的画幅选项 → 数值比例集合。没声明就返回空集（不裁）。"""
    decl = model_params.get("aspect_ratio") or {}
    out: set = set()
    for opt in decl.get("options") or ():
        value = opt.get("value") if isinstance(opt, dict) else opt
        number = ratio_of(value)
        if number:
            out.add(round(number, 4))
    return out


def _numeric_range(decl: dict) -> tuple[Optional[float], Optional[float]]:
    """一个参数声明的上下限：优先 options 的极值，其次 min/max。"""
    options = [float(item) for item in (decl.get("options") or ())
               if isinstance(item, (int, float))]
    if options:
        return min(options), max(options)
    low, high = decl.get("min"), decl.get("max")
    try:
        return (float(low) if low is not None else None,
                float(high) if high is not None else None)
    except (TypeError, ValueError):
        return None, None


def _within(value: float, low: Optional[float], high: Optional[float]) -> bool:
    if low is not None and value < low:
        return False
    if high is not None and value > high:
        return False
    return True


def _narrow(rows: list, model_params: dict, kind: str = "image") -> list:
    """按契约声明的能力收窄档位。

    比例（形状）一律按模板声明的 aspect_ratio 过滤：模板不认的画幅选不了，
    这与「分辨率档」是两件事。

    分辨率档的口径（2026-11-23 用户口径改）：**图片生成固定摆全 1K / 2K / 4K**。
    应用页与画布的自定义宽高本来就能填到 4096，只把 4K 藏掉会让同一件事在两个
    入口说法不一致；而目录里的上限只是保守声明，不是引擎硬限（标准面
    width/height 就是 64–4096，megapixels 到 16）。所以超出声明能力的档不删，
    改为打 `over_cap: True`，由前端提示「更吃显存，可能失败或画质下降」。
    视频保持原口径：跑不动的档不摆出来。
    """
    if not rows:
        return []
    out = list(rows)
    allowed = _aspect_allow(model_params)
    if allowed:
        kept = [row for row in out
                if round(ratio_of(row.get("aspect") or row.get("aspect_value")) or 0.0, 4)
                in allowed]
        out = kept or out

    low, high = _numeric_range(model_params.get("megapixels") or {})
    w_low, w_high = _numeric_range(model_params.get("width") or {})
    h_low, h_high = _numeric_range(model_params.get("height") or {})

    def over(row: dict) -> bool:
        """这一档是否超出目录声明的能力（只用于提示，不再删档）。"""
        if not _within(float(row.get("mp") or 0), low, high):
            return True
        try:
            width, height = (int(part) for part in _size_key(row.get("value")).split("x"))
        except ValueError:
            return False
        return not (_within(width, w_low, w_high) and _within(height, h_low, h_high))

    if str(kind) != "video":
        return [{**row, "over_cap": True} if over(row) else row for row in out]
    if low is not None or high is not None:
        out = [row for row in out if _within(float(row.get("mp") or 0), low, high)] or out
    if w_high or h_high or w_low or h_low:
        kept = []
        for row in out:
            try:
                width, height = (int(part) for part in _size_key(row.get("value")).split("x"))
            except ValueError:
                kept.append(row)
                continue
            if _within(width, w_low, w_high) and _within(height, h_low, h_high):
                kept.append(row)
        out = kept or out
    return out


def rows_of(kind: str, workflow: str = "", model_params: Optional[dict] = None) -> list[dict]:
    """这个模板实际该显示哪些档位：全局表 → 模板覆盖 → 按声明能力处理。

    图片不裁分辨率档（1K/2K/4K 全留，超限只打 over_cap），视频仍按能力裁。

    三个入口（应用页 / 画布 / 设计器预览）都从这里取，避免各算一份又对不上。
    """
    spec = override_of(workflow)
    try:
        multiple = int(spec.get("multiple") or MULTIPLE)
    except (TypeError, ValueError):
        multiple = MULTIPLE
    rows = presets(kind, spec.get("ratios"), spec.get("tiers"), multiple)
    allow = {_size_key(item) for item in spec.get("sizes") or ()}
    if allow:
        rows = [row for row in rows if _size_key(row.get("value")) in allow] or rows
    narrowed = _narrow(rows, model_params or {}, kind)
    return narrowed or rows or presets(kind)


def latent_node_in(data: dict) -> str:
    """节点图里第一个带 width/height 的 EmptyLatent 节点号（明确扫描，不是猜）。"""
    for node_id, node in (data.items() if isinstance(data, dict) else []):
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type") or "") not in (
                "EmptyLatentImage", "EmptySD3LatentImage", "EmptySdxlLatentImage"):
            continue
        inputs = node.get("inputs") or {}
        if "width" in inputs and "height" in inputs:
            return str(node_id)
    return ""


@lru_cache(maxsize=64)
def _latent_node(workflow: str) -> str:
    """无契约模板里第一个带 width/height 的 EmptyLatent 节点号。"""
    if not workflow:
        return ""
    try:
        from .workflows import path_of

        with open(path_of(workflow), "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except Exception:  # noqa: BLE001 - 模板缺失/损坏 = 没有可写节点，不该让目录 500
        return ""
    return latent_node_in(data)


def plan(entries: dict, kind: str = "image") -> dict:
    """一个尺寸控件要往哪几个变量上写（空 dict = 这份契约没有尺寸变量）。

    重点在「比例 + 自定义宽高」这种模板：模板里同时有 `aspect_ratio` 和 `width`/`height`，
    以前只认画幅 + 清晰度，用户选了 1344×768，宽高还停在模板原值，等于比例白选。
    现在三者一起写，比例决定形状、宽高是它的落地数值。
    """
    has_ratio = "aspect_ratio" in entries
    has_wh = "width" in entries and "height" in entries
    has_mp = "megapixels" in entries
    video = kind == "video"
    if has_ratio:
        targets = ["aspect_ratio"] + (["width", "height"] if has_wh else [])
        if has_mp:
            targets.append("megapixels")
        if has_wh:
            note = ("展开为 画幅 + 宽高 + 清晰度（比例与自定义宽高自动换算）" if video
                    else "展开为 画幅 + 宽高（比例决定形状，宽高由档位换算）")
        elif video:
            # 只有真出视频的模板才给 H3 那套 32 倍数网格 + 三档清晰度的说明
            note = "展开为 画幅 + 清晰度（档位像素已按 32 网格换算成实际输出）"
        else:
            note = "展开为 画幅 + 清晰度"
        return {"mode": "vars", "targets": targets,
                "preset_kind": "video" if video else "image", "note": note}
    if has_wh:
        return {"mode": "vars", "targets": ["width", "height"], "preset_kind": "image",
                "note": "展开为 宽 + 高"}
    if has_mp:
        return {"mode": "vars", "targets": ["megapixels"], "preset_kind": "image",
                "note": "模板按总像素缩放，展开为 百万像素（不锁定宽高比）"}
    return {}


def describe(row: dict, entries: Optional[dict]) -> dict:
    """给目录用的能力描述：这个模型的分辨率下拉该往哪展开。"""
    kind = str(row.get("output_kind") or row.get("mode") or "").lower()
    if not kind:   # gen_catalog.model() 返回的是未附加 output_kind 的原始条目
        raw_kind = str(row.get("kind") or "")
        kind = "video" if "video" in raw_kind else "audio" if "audio" in raw_kind else "image"
    if str(row.get("provider") or "") not in LOCAL_PROVIDERS or kind not in ("image", "video"):
        return {"mode": "none", "note": "非本地图片/视频模型，没有分辨率参数"}
    workflow = str(row.get("workflow") or "")
    if entries:
        found = plan(entries, kind)
        if found:
            return found
        return {"mode": "fixed", "targets": [], "preset_kind": "",
                "note": "模板未暴露尺寸变量，分辨率固定；需要可调请先到「模型接入」补契约"}
    node = _latent_node(workflow)
    if node:
        return {"mode": "node_patch", "targets": [node], "preset_kind": "image",
                "note": "模板无契约，展开为 EmptyLatentImage 节点的宽高补丁"}
    return {"mode": "none", "targets": [], "preset_kind": "",
            "note": "模板没有可写的尺寸节点"}


def describe_document(data: dict, entries: Optional[dict], kind: str = "image") -> dict:
    """导出侧专用：来源是「一份节点图」而不是目录里的模型条目。

    判定规则与 `describe()` 完全一致，只是无契约时的尺寸节点直接从 `data` 里扫，
    不再依赖模板文件路径（画布内嵌图 / 刚导入的文件没有可查的路径）。
    """
    if kind == "audio":
        return {"mode": "none", "targets": [], "preset_kind": "",
                "note": "音频工作流没有分辨率参数"}
    if entries:
        found = plan(entries, kind)
        if found:
            return found
        return {"mode": "fixed", "targets": [], "preset_kind": "",
                "note": "这份工作流有契约但没暴露尺寸变量，尺寸固定；不绕过契约偷写节点"}
    node = latent_node_in(data)
    if node:
        return {"mode": "node_patch", "targets": [node], "preset_kind": "image",
                "note": "无契约模板，展开为 EmptyLatentImage 节点的宽高补丁"}
    return {"mode": "none", "targets": [], "preset_kind": "",
            "note": "节点图里没有可写的尺寸节点"}


def _option_vars(value: str, info: dict, model_params: dict, engine: str = "",
                 item: Optional[dict] = None) -> dict:
    """这一档展开后会写成哪些契约变量。

    给前端做联动用：分辨率下拉与「画幅 / 清晰度」是同一件事的两种说法，若两边各
    显示各的值（下拉写 1.0MP、下面输入框还是 1.5MP），提交时显式参数优先，用户
    选的那档会静默失效。带上 vars，前端选中时把下面写成同样的值。
    """
    try:
        width, height = parse_size(value)
    except ResolutionError:
        return {}
    item = item or {}
    out: dict = {}
    # `submit_mp` 是节点口径（1024²），`mp` 是给人看的口径（1e6）——两者差 5%，
    # 拿错一个就会「选 1024×576、出 1056×576」。
    hint = item.get("submit_mp")
    if hint is None:
        hint = item.get("mp")
    _expand(out, width, height, info, model_params, engine,
            hint, str(item.get("aspect") or ""))
    return {key: val for key, val in out.items() if isinstance(val, (str, int, float))}


def attach(row: dict, entries: Optional[dict]) -> None:
    """在 /api/gen/models 的每条模型上挂 `resolution` 参数声明 + 能力元数据。

    只有真的能落地的模型才出现下拉；`fixed` / `none` 只留元数据给前端做说明。
    """
    info = describe(row, entries)
    row["resolution"] = info
    if info["mode"] not in ("vars", "node_patch"):
        return
    if list(info.get("targets") or []) == ["megapixels"]:
        # 只剩 megapixels 的模板（部分重绘 / 移除）：输出宽高比仍由底图决定，
        # 模板里没有画幅可写，摆一组比例按钮就是「点了不生效」——
        # 用户选 16:9、出来还是 1024×1024（2026-11-22 体检）。
        # qwen 多图编辑自 2026-11-24 起已把宽高声明到输出 latent（445），会走上面的
        # width/height 分支，不再落到这里；这里保留给真正只按总像素缩放的模板。
        info["note"] = "输出宽高比跟随参考图，只按总像素缩放"
        return
    raw_params = row.get("params") if isinstance(row.get("params"), dict) else {}
    engine = "h3" if str(row.get("provider") or "") == "h3" else ""
    kind = "video" if info["preset_kind"] == "video" else "image"
    # 深拷贝：presets() 返回模块级常量，直接把 vars 写进去会污染下一次请求。
    # 同时按模板裁剪：契约只认三种比例、或清晰度上限 2MP 的模板，不该摆出全套 18 档。
    options = [dict(item) for item in
               rows_of(kind, str(row.get("workflow") or ""), raw_params)]
    for item in options:
        item["vars"] = _option_vars(str(item.get("value") or ""), info, raw_params,
                                    engine, item)
    params = row.get("params")
    if not isinstance(params, dict):
        params = {}
        row["params"] = params
    # 设计器面板可能已经声明过这个名字（生图叫「画面尺寸」）：叫法与分组以面板为准，
    # 档位与展开落点以这里为准（只有这里知道 options 会写成哪几个变量）。
    before = params.get(PARAM) if isinstance(params.get(PARAM), dict) else {}
    params[PARAM] = {
        "label": str(before.get("label") or "分辨率"),
        "type": "select",
        "options": options,
        # 比例 × 清晰度两级联动：前端拿 groups 渲染两个控件，再合成 options 里的
        # 某个 value 写回 resolution。分成一份扁平 options 让前端自己归组也行，
        # 但归组规则（哪些比例、每档推荐值）属于数据层，不该复制到每个入口。
        # groups 与 options 必须同源：分开算会出现「清晰度里点得到、下拉里没有」。
        "groups": group_aspects(kind, options),
        # 默认留空 = 不改模板尺寸。H3-02 单采是 0.7MP、WF-13 是 1.0MP，
        # 若默认预选一个档位，一键运行会悄悄覆盖各模板自己的基线清晰度。
        "default": "",
        "placeholder": "按模板默认（不改尺寸）",
        "group": str(before.get("group") or "size"),
        # 比例与清晰度已经是两个控件，hint 只留「这一档会展开成什么」，
        # 「要先选比例」这种操作提示交给控件本身（清晰度在选比例前是禁用的）。
        "hint": str(before.get("hint") or "") or info["note"],
    }


def control(info: dict, kind: str = "image", derived=(), workflow: str = "",
            model_params: Optional[dict] = None) -> dict:
    """对外那一个尺寸控件（面板 / 设计器预览共用同一份声明）。

    名字固定 `resolution`，值形如 `1344x768`；`derived` 里的变量由它统一换算，
    面板不再单独摆「画幅 / 清晰度 / 宽 / 高」——四套尺寸各自能改，必然打架。
    `workflow` / `model_params` 用来套模板定制表并按声明能力裁剪，与目录侧同源。
    """
    image = str(kind) != "video"
    names = [str(item) for item in derived or ()]
    hint = str(info.get("note") or "")
    if names:
        hint += "；" + "、".join(names) + " 由这一项统一换算"
    preset_kind = str(info.get("preset_kind") or ("image" if image else "video"))
    rows = rows_of(preset_kind, workflow, model_params)
    return {
        "name": PARAM,
        "label": "画面尺寸" if image else "分辨率",
        "type": "select",
        "group": "size",
        "options": [dict(item) for item in rows],
        # 比例 / 清晰度两级：设计器预览与应用页、画布共用同一份分组数据
        "groups": group_aspects(preset_kind, rows),
        # 默认留空 = 不改模板尺寸（各模板自己的基线清晰度不能被静默覆盖）
        "default": "",
        "placeholder": "按模板默认（不改尺寸）",
        "hint": hint,
        "derived": names,
    }


def _nearest_aspect(ratio: float, options: list) -> str:
    """在模板声明的画幅里挑最接近的一个。

    模板可能写 `16:9`、`16:9 (Widescreen)`，也可能混着 `Square` 这种没数字的；
    只把「能算出比例」的选项纳入候选，全都算不出来才退回标准表。
    """
    parsed = [(str(opt), ratio_of(opt)) for opt in options or ()]
    allowed = [(name, value) for name, value in parsed if value]
    if not allowed:
        return min(ASPECT_VALUES, key=lambda name: abs(ASPECT_VALUES[name] - ratio))
    return min(allowed, key=lambda item: abs(item[1] - ratio))[0]


def _megapixels_of(width: int, height: int, model_params: dict, engine: str,
                   tier: Optional[float]) -> float:
    """这一对宽高该按多少 MP 提交。

    档位自带 `tier` 时直接用——档位像素是官方节点算出来的，从宽高反算会漂一格
    （1376×768 ÷ 1024² = 1.008 → 1.01 → 引擎又算成 1408×768）。
    手填的宽高才反算。

    两套口径必须分开（2026-11-22 现场：应用页选 4:3 1K 出 1056×800）：

      * `ResolutionSelector` 的 total 是 `megapixels × 1024²`，所以要按 **1024²**
        换算。按 1e6 算，1024×1024 会得 1.05MP，节点再算一次就是 1056×1056；
        1024×768 得 0.79MP → 1056×800。用户选的每一档都大一号。
      * H3 引擎是 32 网格 + 0.7/1.0/1.5 三档，按引擎口径就近对齐；它自己的
        megapixels 也是 1024² 口径，但硬限 0.3–2.0，且 UI 只摆三档。

    非 H3 模板不再「就近对齐档位」：导入模板的 megapixels 是自由浮点，
    把 0.75 吸到 0.7 等于静默改掉用户选定的尺寸。
    """
    if tier is not None:
        return float(tier)
    decl = model_params.get("megapixels") or {}
    if engine == "h3":
        megapixels = max(0.3, min(2.0, round(width * height / 1_000_000, 2)))
        tiers = decl.get("options") or H3_MP_TIERS
        try:
            return min((float(item) for item in tiers),
                       key=lambda item: abs(item - megapixels))
        except (TypeError, ValueError):
            return megapixels
    # ResolutionSelector 口径：总像素 / 1024²（不是 /1e6）
    megapixels = round(width * height / (1024 * 1024), 4)
    low, high = _numeric_range(decl)
    if low is not None:
        megapixels = max(float(low), megapixels)
    # 目录 max 只用来裁「档位下拉」（_narrow），不是手填尺寸的硬上限。
    # 手填是用户明确选定的宽高：静默夹到 max 会让他填 3840×2160 却出
    # 2752×1536，任务照常报成功——比不给这个输入框更糟。
    # 档位展开走的是上面的 `tier is not None` 分支（已带 submit_mp，不经过这里）；
    # 这里只在手填时生效，硬边界由 parse_size 的 64–4096 与 ComfyUI 节点兜底。
    return megapixels


def _pixel_bounds(model_params: dict) -> tuple[Optional[float], Optional[float]]:
    """模板声明的宽/高上下限（目录 params 与契约 def 都读，取两轴里更严的那边）。"""
    lows: list[float] = []
    highs: list[float] = []
    for name in ("width", "height"):
        decl = model_params.get(name) or {}
        if isinstance(decl.get("min"), (int, float)):
            lows.append(float(decl["min"]))
        if isinstance(decl.get("max"), (int, float)):
            highs.append(float(decl["max"]))
    return (max(lows) if lows else None), (min(highs) if highs else None)


def _check_pixel_bounds(width: int, height: int, model_params: dict,
                        kind: str = "image") -> None:
    """宽高必须落在模板声明的范围内，超了明确报错而不是静默写进模板。

    2026-11-23 用户口径：**图片生成默认支持 1K / 2K / 4K + 自定义**，四个入口
    必须一致。目录里 MOSS 曾写 512–2048，导致应用页能看到 4K 档、画布自定义也能
    填 4096，提交却被这条窄边界拒掉——同一件事两套说法。图片现在只受全局
    64–4096 约束（`parse_size` 已校验），不再用目录的保守上限拒单；
    视频仍按模板声明范围校验（H3 这类模板的清晰度上限是硬约束）。
    """
    if str(kind) != "video":
        return
    low, high = _pixel_bounds(model_params)
    if low is None and high is None:
        return
    for label, value in (("宽", width), ("高", height)):
        if (low is not None and value < low) or (high is not None and value > high):
            if low is not None and high is not None:
                span = f"{low:g}–{high:g}"
            elif low is not None:
                span = f"≥{low:g}"
            else:
                span = f"≤{high:g}"
            raise ResolutionError(
                f"这个模板的{label}只支持 {span} 像素：请求 {width}×{height}")


def _expand(out: dict, width: int, height: int, info: dict, model_params: dict,
            engine: str = "", tier: Optional[float] = None,
            aspect: str = "") -> dict:
    """把一对宽高写进 out（契约变量名或节点号补丁），显式传入的同名参数优先。"""
    mode = info["mode"]
    if mode == "node_patch":
        node = info["targets"][0]
        _check_pixel_bounds(width, height, model_params,
                            str(info.get("preset_kind") or "image"))
        patch = out.get(node)
        out[node] = {**(patch if isinstance(patch, dict) else {}),
                     "width": width, "height": height}
        return out

    targets = info["targets"]
    # 「比例 + 自定义宽高」的模板三样都要写：只写比例，宽高会停在模板原值；
    # 只写宽高，比例又和数字对不上。一个档位 = 一份自洽的形状 + 像素。
    if "width" in targets:
        _check_pixel_bounds(width, height, model_params,
                            str(info.get("preset_kind") or "image"))
        out.setdefault("width", width)
        out.setdefault("height", height)

    if "aspect_ratio" in targets:
        megapixels = _megapixels_of(width, height, model_params, engine, tier)
        options = (model_params.get("aspect_ratio") or {}).get("options") or []
        # 档位带的是全局表里的枚举全文（`16:9 (Widescreen)`）；模板可能只写 `16:9`。
        # 这里就归一到模板自己的写法，而不是等到提交时靠 coerce 去救——画布内嵌图、
        # 节点补丁这些路径不经过 coerce，写错一个字就是 ComfyUI 的 value not in list。
        declared = [opt.get("value") if isinstance(opt, dict) else opt for opt in options]
        chosen = str(aspect or "")
        if declared and chosen not in [str(item) for item in declared]:
            chosen = _nearest_aspect(width / height, options)
        out.setdefault("aspect_ratio", chosen or _nearest_aspect(width / height, options))
    else:
        megapixels = max(0.1, min(4.0, round(width * height / 1_000_000, 2)))
    if "megapixels" in targets:
        out.setdefault("megapixels", megapixels)
    return out


def vars_from_size(entries: Optional[dict], model_params: Optional[dict],
                   width: int, height: int) -> dict:
    """一对宽高 → 模板认的「画幅枚举 + 清晰度」。

    给「模板只声明 aspect_ratio / megapixels、压根没有 width/height」的场景用：
    画布的图片节点一直递宽高，这类模板会把宽高**静默丢掉**，画幅停在模板原值。
    Qwen2.1 Turbo 九步系列（498 号 ResolutionSelector）模板默认 9:16 ——
    用户选 4:3、清晰度 1K，出来是 768×1376 的竖图（2026-11-22 现场）。

    清晰度按「宽高 / 1024²」给，而不是 /1e6：ResolutionSelector 的 total 是
    `megapixels × 1024²`，用 1e6 会把 1024×768 算成 0.79MP，落地变 1056×792。
    """
    merged = _merge_params(params_from_entries(entries), model_params or {})
    mp = int(width) * int(height) / (1024 * 1024)
    decl = merged.get("megapixels") or {}
    low = decl.get("min")
    high = decl.get("max")
    if isinstance(low, (int, float)):
        mp = max(float(low), mp)
    if isinstance(high, (int, float)):
        mp = min(float(high), mp)
    out: dict = {}
    _expand(out, int(width), int(height),
            {"mode": "vars", "targets": ["aspect_ratio", "megapixels"]},
            merged, "", round(mp, 4), "")
    return out


def expand(model: dict, params: dict, entries: Optional[dict]) -> dict:
    """把 `params.resolution` 展开成契约变量 / 节点补丁，返回新的 params。

    显式传入的同名参数优先（`setdefault`）：高级用户手填 aspect_ratio 或 width
    不会被下拉覆盖。展开后不再保留 `resolution`，后端看到的全是契约里的名字。
    """
    out = {key: value for key, value in (params or {}).items() if key != PARAM}
    raw = (params or {}).get(PARAM)
    if raw in (None, ""):
        return out
    width, height = parse_size(raw)
    info = describe(model, entries)
    if info["mode"] in ("fixed", "none"):
        raise ResolutionError(
            f"{model.get('label') or model.get('id')} 不支持分辨率参数：{info['note']}")
    engine = "h3" if str(model.get("provider") or "") == "h3" else ""
    preset_kind = str(info.get("preset_kind") or "image")
    # 目录层的 params 未必声明过 aspect_ratio（面板没摆它），此时靠契约的 def 兜底，
    # 否则「模板只认 16:9」这条信息就丢了，提交时还会写成 H3 的枚举全文。
    model_params = _merge_params(params_from_entries(entries), model.get("params") or {})
    rows = rows_of(preset_kind, str(model.get("workflow") or ""), model_params)
    tier, aspect = _tier_of(raw, preset_kind, rows)
    return _expand(out, width, height, info, model_params, engine, tier, aspect)


def _merge_params(base: dict, extra: dict) -> dict:
    """契约兜底 + 目录层优先：目录声明了空 options 时不覆盖契约里的真档位。"""
    out = {key: dict(value) if isinstance(value, dict) else value
           for key, value in (base or {}).items()}
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            filled = {k: v for k, v in value.items() if v not in (None, [], "")}
            out[key].update(filled)
        else:
            out[key] = value
    return out


def _tier_of(value: Any, kind: str, rows=None) -> tuple[Optional[float], str]:
    """选的是面板档位时返回它自带的清晰度与画幅；手填的宽高返回 (None, "")。

    视频档位的像素是官方节点算出来的，清晰度必须取档位值而不是反算——
    反算会把 1376×768 变成 1.01MP，引擎再算一次就成了 1408×768，尺寸越选越飘。
    `rows` 是模板定制后的档位表（网格倍数可能不是 32），查全局表会漏。
    """
    if str(kind) != "video":
        return None, ""
    return mp_of(value, rows), aspect_of(value, rows)


def params_from_entries(entries: Optional[dict]) -> dict:
    """从契约条目的标准变量定义里还原尺寸参数的档位与上下限。

    四个尺寸变量都要：`aspect_ratio` / `megapixels` 决定枚举与清晰度范围，
    `width` / `height` 决定像素范围（生图模板没有 megapixels 时只靠这两个兜）。
    带上 min/max 才能把越界档裁掉，只带 options 会把 3.0MP 摆在 max=2 的模板里。
    """
    out: dict = {}
    for name in ("aspect_ratio", "megapixels", "width", "height"):
        entry = (entries or {}).get(name) or {}
        defn = entry.get("def") or {}
        row: dict = {"options": defn.get("options") or []}
        for key in ("min", "max"):
            if defn.get(key) is not None:
                row[key] = defn[key]
        out[name] = row
    return out


def expand_document(data: dict, entries: Optional[dict], kind: str,
                    value: Any, params: Optional[dict] = None,
                    workflow: str = "") -> dict:
    """导出侧：把一份节点图的 `resolution` 展开成契约变量名 / 节点号补丁。

    返回结构与 `expand()` 的 params 完全一致，调用方按「契约名 or 节点号」落地即可。
    `workflow` 只为套模板定制表（网格倍数不同时档位像素也不同）。
    """
    out = dict(params or {})
    if value in (None, ""):
        return out
    width, height = parse_size(value)
    info = describe_document(data, entries, kind)
    if info["mode"] in ("fixed", "none"):
        raise ResolutionError(f"这份工作流不支持分辨率参数：{info['note']}")
    model_params = params_from_entries(entries) if entries else {}
    preset_kind = str(info.get("preset_kind") or kind or "image")
    tier, aspect = _tier_of(value, preset_kind,
                            rows_of(preset_kind, workflow, model_params))
    return _expand(out, width, height, info, model_params,
                   _engine_of(data), tier, aspect)


def _engine_of(graph: dict) -> str:
    """源节点图是不是 H3 引擎（只看 MiniMaxH3* 节点，不猜名字）。"""
    for node in (graph or {}).values():
        if isinstance(node, dict) and str(node.get("class_type") or "").startswith("MiniMaxH3"):
            return "h3"
    return ""
