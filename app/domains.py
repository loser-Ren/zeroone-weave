# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 领域分类表本身就是数据（与 ops / provider_policies 同类），审计跳过
"""接入领域的分类口径：图片 / 文本 / 视频 / 音频，以及「多模态」怎么算。

为什么要单独一层：
  「模型接入」页的每条连接要回答「这家厂商干什么」，每个型号又要回答「这个型号
  干什么」，两句话必须是同一套词。散在界面里各写一份的结果是「连接声明支持视频、
  模型却挂在图片组」，用户只能靠人肉发现这种自相矛盾。

三层分工（别混）：
- `ops.py`  —— 动作与素材角色的定义（文生图 / 图生视频 / 语音合成……）。
- 本模块   —— 把动作归到领域，并从动作推出「吃什么素材、出什么产物」。
- 调用方   —— 接入页存 `domains`，目录条目标 `io`，应用侧按领域筛选。

本模块只有数据与纯函数：不读盘、不发请求、不 import 业务模块，便于被目录、
存储、路由与测试同时引用，不会循环导入。
"""
from __future__ import annotations

from typing import Any, Iterable

from . import ops as ops_def

# 顺序即界面上的展示顺序：先最常用的图片，再文本、视频、音频。
# 这里只列「单一产物领域」；多模态不是领域，是「一次能跨多个领域」的判定结果。
DOMAINS: tuple[dict[str, str], ...] = (
    {"id": "image", "label": "图片", "note": "文生图、图生图、图片编辑"},
    {"id": "text", "label": "文本", "note": "对话、改写、结构化输出"},
    {"id": "video", "label": "视频", "note": "文生视频、图生视频、参考生视频"},
    {"id": "audio", "label": "音频", "note": "语音合成、音乐、转写"},
)
DOMAIN_IDS: tuple[str, ...] = tuple(item["id"] for item in DOMAINS)
# 模型「主领域」的合法值：四个单领域 + 多模态。多模态在库里是一个值（老数据与
# 资产分组都按它分），在界面上则表现成「同时勾了多个领域」。
MODEL_DOMAINS: tuple[str, ...] = DOMAIN_IDS + ("multimodal",)

# 输入模态的显示名：素材角色（ops.ROLE_ACCEPT）映射到这里的键。
MODALITY_LABELS: dict[str, str] = {
    "text": "文字",
    "image": "图片",
    "video": "视频",
    "audio": "音频",
}

# ---------------------------------------------------------------------------
# 两轴标准（2026-11-26 用户口径重定义）
#
# 问题：以前一个模型上有三套重叠字段——`capability`（主领域，单选）、`domains`
# （模态，多选）、`uses`（用途，多选），三处都能改、口径还互相影响。表现是
# 「同一个模型在列表里标图片、在画布菜单里是视频」「对话模型混进生图菜单」。
#
# 现在的唯一答法，只问两件事：
#   1. **用途**（`uses`）—— 给谁用：AI 助手（`chat`）还是画布节点（`generate`）。
#   2. **能力**（`kinds`）—— 文本 / 图片 / 音频 / 视频，可多选。
#      语义按用途解释（同一句话在两处含义本来就不同）：
#        · 生成：能力 = **产物**（能出图 / 出视频 / 出音频）。
#        · 助手：能力 = **能理解什么**（文本必选；图片＝能看图；音频＝能听音），
#          产物恒为文字。
#
# 剩下三个字段是**派生**的，界面上不再让用户单独填：
#   `capability` 主产物（`kinds[0]`，老代码路径还认它）；
#   `domains`    能处理的模态（助手看图/听音判定、连接按领域筛选读它）；
#   `ops`        可调用类型（由主产物 + 用户勾选的细类推导）。
#
# 为什么不在界面上问「主领域」：单选的主领域与多选的能力打架时，用户改了一个
# 另一个没跟着变，谁也不知道以哪个为准。现在只有一个可编辑的能力清单。
USES: tuple[dict[str, Any], ...] = (
    {"id": "chat", "label": "AI 助手（对话）", "short": "助手",
     "note": "助手聊天、读图/听音理解；产物是文字",
     # 可勾的能力：文本必选，图片/音频表示「能看懂/能听懂」
     "kinds": ("text", "image", "audio"),
     # 产物：助手的回答永远是文字
     "outputs": ("text",),
     "default": "text"},
    {"id": "generate", "label": "画布生成（节点）", "short": "生成",
     "note": "画布节点与应用；勾的是它能产出什么",
     "kinds": ("image", "video", "audio", "text"),
     "outputs": ("image", "video", "audio", "text"),
     "default": "image"},
)
USE_IDS: tuple[str, ...] = tuple(item["id"] for item in USES)


def use_catalog() -> list[dict[str, Any]]:
    """用途词表（给 /vocab 与接入页的勾选块）。含每项可勾的能力与产物。"""
    return [dict(item, kinds=list(item["kinds"]), outputs=list(item["outputs"]))
            for item in USES]


def use_label(use: str) -> str:
    key = str(use or "").strip().lower()
    for item in USES:
        if item["id"] == key:
            return str(item["label"])
    return str(use or "")


def normalize_uses(raw: Any) -> list[str]:
    """用途声明：只收 chat / generate，去重保序；空数组＝让 `uses_of()` 推。"""
    if isinstance(raw, str):
        raw = [part for part in raw.replace("，", ",").split(",")]
    if not isinstance(raw, Iterable) or isinstance(raw, (bytes, dict)):
        return []
    out: list[str] = []
    for item in raw:
        name = str(item or "").strip().lower()
        if name in USE_IDS and name not in out:
            out.append(name)
    return out


def normalize_kinds(raw: Any) -> list[str]:
    """能力声明：只收四个单模态（多模态是「勾了多个」的结果，不单独存值）。"""
    if isinstance(raw, str):
        raw = [part for part in raw.replace("，", ",").split(",")]
    if not isinstance(raw, Iterable) or isinstance(raw, (bytes, dict)):
        return []
    out: list[str] = []
    for item in raw:
        name = str(item or "").strip().lower()
        if name in DOMAIN_IDS and name not in out:
            out.append(name)
    return out


def kinds_of(row: dict) -> list[str]:
    """这个模型能处理 / 产出哪些模态（多选，已归一）。

    优先级：显式 `kinds` > 老字段（`capability` + `multimodal` 摊开）> `domains`。
    **没有 `kinds` 的历史数据一律按主产物算**，不给它凭空加能力：老数据里
    `domains` 含输入模态（图生视频会带 image），拿它当产物会让视频模型出现在
    图片节点菜单里 —— 那正是 AGENTS 14 禁止的互选。
    """
    declared = normalize_kinds((row or {}).get("kinds"))
    if declared:
        return declared
    capability = str((row or {}).get("capability") or "").strip().lower()
    if capability == "multimodal":
        # 老口径的多模态：按它能覆盖的领域摊开；没声明领域就当四个都行（与 expand 一致）
        return domains_of_row(row) or list(DOMAIN_IDS)
    if capability in DOMAIN_IDS:
        return [capability]
    return domains_of_row(row)


def domains_of_row(row: dict) -> list[str]:
    """`domains` 的归一（老数据里它就是模态集合，含输入模态）。"""
    return normalize((row or {}).get("domains"))


def outputs_of(row: dict) -> list[str]:
    """产物模态：给画布节点菜单与「这个模型能出什么」的徽标用。

    助手模型恒为文字（看图/听音是输入，不是产物）；生成模型就等于能力清单。
    """
    uses = uses_of(row)
    if uses and all(use == "chat" for use in uses):
        return ["text"]
    return kinds_of(row)


def uses_of(row: dict) -> list[str]:
    """这个模型能出现在哪些入口（chat / generate）。

    显式声明的优先；没声明就按能力推，兼容 2026-11-23 之前的行为：
    文本 → 对话，图片 / 视频 / 音频 → 生成；多模态两边都算。
    """
    declared = normalize_uses((row or {}).get("uses"))
    if declared:
        return declared
    capability = str((row or {}).get("capability") or "").strip().lower()
    kinds = kinds_of(row)
    ops = (row or {}).get("ops")
    if ops is None:
        ops = ((row or {}).get("capabilities") or {}).get("ops")
    # 老口径「多模态」两边都算（AGENTS 13.7），保持兼容。
    if capability == "multimodal":
        return ["chat", "generate"]
    # **不能拿「ops 非空」当生成**：文本模型的 ops 是 `['text.chat']`，非空即判生成
    # 会让每个纯对话模型同时出现在画布生图菜单里（2026-11-26 实测：glm 的 13 个
    # 模型在接入页两组全中，画布菜单里也能选到 glm-4.5）。
    # 判生成看 op 的**领域前缀**：`image.` / `video.` / `audio.` 才是产物侧。
    op_domains = {str(item).split(".", 1)[0].strip().lower()
                  for item in (ops or []) if str(item).strip()}
    out: list[str] = []
    if "text" in kinds or "text" in op_domains:
        out.append("chat")
    if capability in ("image", "video", "audio") or (op_domains & {"image", "video", "audio"}):
        out.append("generate")
    return out or ["generate"]


def accepts_of(row: dict) -> list[str]:
    """输入模态：助手判定「能不能看图 / 听音」用。产物里的模态不算输入。"""
    uses = uses_of(row)
    kinds = kinds_of(row)
    if uses and all(use == "chat" for use in uses):
        return [item for item in kinds if item in ("text", "image", "audio")] or ["text"]
    io = io_of(((row or {}).get("capabilities") or {}).get("ops")
               or (row or {}).get("ops") or [],
               capability=str((row or {}).get("capability") or ""))
    return list(io.get("in") or ["text"])


def standard() -> dict[str, Any]:
    """两轴标准的完整描述（给 /vocab 与文档）：用途、能力、以及谁被谁消费。"""
    return {
        "axes": ["uses", "kinds"],
        "uses": use_catalog(),
        "kinds": [{"id": item["id"], "label": item["label"]} for item in DOMAINS],
        "consumers": {"chat": "AI 助手模型下拉（agent_providers.models_of）",
                      "generate": "画布节点菜单与应用（/api/gen/models）"},
        "rule": "用途决定出现在哪个入口；能力决定能接什么样的活。两者都不猜，"
                "用户勾了就按勾的，没勾才按主产物推。",
    }


def label_of(domain: str) -> str:
    """领域中文名；不认识的按原值回，不编名字。"""
    key = str(domain or "").strip().lower()
    for item in DOMAINS:
        if item["id"] == key:
            return item["label"]
    return "多模态" if key == "multimodal" else str(domain or "")


def normalize(raw: Any) -> list[str]:
    """把用户声明的领域收敛成合法值：滤掉不认识的、去重、保持声明顺序。

    `multimodal` 也接受（老数据与「一次出多种产物」的模型会这么写），
    但它在 `expand` 里会被摊成具体领域。
    """
    if isinstance(raw, str):
        raw = [part for part in raw.replace("，", ",").split(",")]
    if not isinstance(raw, Iterable) or isinstance(raw, (bytes, dict)):
        return []
    out: list[str] = []
    for item in raw:
        name = str(item or "").strip().lower()
        if name in MODEL_DOMAINS and name not in out:
            out.append(name)
    return out


def expand(domains: Iterable[str]) -> list[str]:
    """声明里的 `multimodal` → 具体领域（按动作实际覆盖的领域，兜底全部四个）。"""
    names = normalize(list(domains or []))
    if "multimodal" not in names:
        return names
    concrete = [name for name in names if name != "multimodal"]
    return concrete or list(DOMAIN_IDS)


def types() -> list[dict[str, Any]]:
    """可调用类型清单：动作 → 领域 + 输入模态 + 产物。

    这是「多模态可选类型」的落点：用户勾「多模态」之后要选的具体类型
    （文生图 / 图生视频 / 语音合成……）就来自这里，和 `capabilities.ops` 同一份
    定义，不另抄一套。
    """
    rows: list[dict[str, Any]] = []
    for name, spec in ops_def.OPS.items():
        roles = list(spec.get("requires") or []) + list(spec.get("optional") or [])
        modalities = sorted({ops_def.ROLE_ACCEPT.get(role, "image") for role in roles})
        rows.append({
            "op": name,
            "label": str(spec.get("label") or name),
            "domain": str(spec.get("output") or spec.get("capability") or "image"),
            "inputs": modalities,
            "requires": list(spec.get("requires") or []),
        })
    rows.sort(key=lambda row: (DOMAIN_IDS.index(row["domain"])
                               if row["domain"] in DOMAIN_IDS else 99, row["op"]))
    return rows


def io_of(ops: Iterable[str], *, capability: str = "") -> dict[str, list[str]]:
    """动作集合 → 「吃什么 / 出什么」（模态名，不是角色名）。

    输入分两档，别混：
      `in`       这次调用**必须有**的素材（另有 `text`：入口都是提示词）；
      `optional` 可以额外挂上、但不挂也能跑的素材。
    混成一档的后果是「图生视频」被写成「文＋图＋视＋音→视频」，徽标一眼看去
    像个全能模型，实际只吃一张首帧。
    产物取动作声明里的 output；没有动作声明时退回主领域。
    """
    names = ops_def.normalize(list(ops or []))
    ins = {"text"}
    optional: set[str] = set()
    outs: list[str] = []
    for name in names:
        spec = ops_def.OPS.get(name) or {}
        for role in spec.get("requires") or []:
            accept = str(ops_def.ROLE_ACCEPT.get(role) or "")
            if accept:
                ins.add(accept)
        for role in spec.get("optional") or []:
            accept = str(ops_def.ROLE_ACCEPT.get(role) or "")
            if accept:
                optional.add(accept)
        out = str(spec.get("output") or "")
        if out and out not in outs:
            outs.append(out)
    optional -= ins
    cap = str(capability or "").strip().lower()
    if not outs and cap and cap != "multimodal":
        outs = [cap]
    return {"in": [key for key in MODALITY_LABELS if key in ins],
            "optional": [key for key in MODALITY_LABELS if key in optional],
            "out": outs}


def is_multimodal(io: dict[str, list[str]], capability: str = "") -> bool:
    """多模态判定：产物跨领域，或输入有两种以上非文字模态。"""
    if str(capability or "").strip().lower() == "multimodal":
        return True
    outs = list((io or {}).get("out") or [])
    if len(set(outs)) > 1:
        return True
    ins = [item for item in (io or {}).get("in") or [] if item != "text"]
    return len(set(ins)) > 1


def io_label(io: dict[str, list[str]]) -> str:
    """一行摘要：「文→图」「文+图→视频」。给卡片徽标用，前端不再自己拼。"""
    ins = "＋".join(MODALITY_LABELS.get(item, item)[:1]
                    for item in (io or {}).get("in") or ["text"])
    outs = (io or {}).get("out") or []
    out = "＋".join(MODALITY_LABELS.get(item, item)[:1] for item in outs) or "?"
    return f"{ins}→{out}"


def of(row: dict) -> dict[str, Any]:
    """目录条目 / 登记模型 → 领域声明。

    `domains` 是「这个模型能被哪些领域调用」；`io` 是同一件事的更细口径。
    用户显式声明优先，没有就按动作 / 主领域推——推出来的不给它加「已声明」的光环，
    与本项目其它推导字段（ops_source）同一口径。
    """
    declared = normalize((row or {}).get("domains"))
    capability = str((row or {}).get("capability") or "").strip().lower()
    ops = (row or {}).get("ops")
    if ops is None:
        ops = ((row or {}).get("capabilities") or {}).get("ops")
    io = io_of(ops or [], capability=capability)
    derived = list(dict.fromkeys([*(io.get("out") or []),
                                  *[item for item in (io.get("in") or []) if item != "text"]]))
    if capability and capability != "multimodal" and capability not in derived:
        derived.insert(0, capability)
    if not derived:
        derived = list(DOMAIN_IDS)
    return {
        "domains": declared or derived,
        "declared": bool(declared),
        "io": io,
        "io_label": io_label(io),
        "multimodal": is_multimodal(io, capability),
        "labels": [label_of(item) for item in (declared or derived)],
    }


def attach(row: dict) -> dict:
    """给目录条目补 `domains` / `io` / `io_label` / `multimodal` / `kinds` / `outputs`。

    注意空数组也算「没声明」：接入页存的是 `domains: []`（用户没勾），
    这时候要按动作 / 主领域推，否则卡片上永远显示「未分类」。

    `kinds` / `outputs` 是只读派生：画布节点菜单按 `outputs` 判「这个模型能不能
    在这个节点用」，界面按 `kinds` 画能力徽标。**不写回盘**——存的是用户勾的，
    推出来的不冒充声明。
    """
    info = of(row)
    if not row.get("domains"):
        row["domains"] = info["domains"]
    row["domains_declared"] = info["declared"]
    row["domains_label"] = info["labels"]
    row["io"] = info["io"]
    row["io_label"] = info["io_label"]
    if info["multimodal"]:
        row["multimodal"] = True
    row["kinds"] = kinds_of(row)
    row["kinds_label"] = [label_of(item) for item in row["kinds"]]
    row["outputs"] = outputs_of(row)
    return row


def catalog() -> dict[str, Any]:
    """给接入页的词汇表：领域 + 可调用类型（按领域分组）+ 两轴标准。"""
    rows = types()
    return {
        "domains": [dict(item) for item in DOMAINS],
        "model_domains": list(MODEL_DOMAINS),
        "modalities": [{"id": key, "label": value} for key, value in MODALITY_LABELS.items()],
        # 用途 → 能力的两轴标准：界面只渲染这一份，不再自己拼分类表
        "standard": standard(),
        "types": rows,
        "groups": [{"domain": item["id"], "label": item["label"],
                    "types": [row for row in rows if row["domain"] == item["id"]]}
                   for item in DOMAINS],
    }
