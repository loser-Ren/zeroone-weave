"""能力契约的读写口径：从条目里读/推导 ops，把目录型号转成可登记的模型声明。

三层分工（别混）：
- `ops.py`  —— 纯数据：动作与角色的定义。
- 本模块   —— 把「条目 / 目录型号 / 用户输入」换算成契约形状，并给出结构化问题。
- 调用方   —— gen_catalog 只负责挂字段，provider_store 只负责落盘。

设计约束：本模块不 import provider_store / gen_catalog（它们反向 import 本模块），
不读盘、不发请求，全部是纯函数，便于单测直接喂 dict。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from . import ops as ops_def

# 与 provider_store.ID_RE 同口径（这里再写一份是因为本模块不能反向 import 存储层）
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
# 目录型号名里常见的中文标注（"原生API" / "国内版"），slug 时保留成有意义的尾缀
_ASCII = re.compile(r"[^a-z0-9._-]+")

# 目录名 → 产物分类。只认**明确的词**，认不出来才用策略分组兜底，最后才是 image。
# 顺序即优先级：图片词必须排在 text 前面，否则 `gpt-4o-image` / `nano-banana` 会被判成对话
# （中转站大量图片模型挂在 `/chat/completions` 上，这类名字最长见）。
_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("image", ("image", "flux", "sdxl", "sd3", "stable-diffusion", "dall", "banana",
               "krea", "midjourney", "mj-", "-mj", "seedream", "cogview", "hidream",
               "kolors", "recraft", "ideogram", "imagen", "qwen-image", "gpt-image")),
    ("video", ("video", "veo", "sora", "kling", "hailuo", "t2v", "i2v", "seedance",
               "runway", "pika", "vidu", "wanx", "motion", "animate")),
    ("audio", ("speech", "tts", "audio", "voice", "sound", "music", "whisper")),
    ("text", ("chat", "gpt-4", "gpt-5", "claude", "deepseek", "qwen-max", "gemini-pro",
              "llama", "embedding", "rerank", "o1", "o3")),
)


def caps_of(row: dict) -> dict:
    """安全取 capabilities：老条目可能没有，也可能是别的类型，一律给 dict。"""
    value = row.get("capabilities") if isinstance(row, dict) else None
    return dict(value) if isinstance(value, dict) else {}


def _media_refs(row: dict) -> tuple[bool, bool]:
    """这条模型有没有图片参考槽、有没有末帧槽（用于在推导时补 i2v / flf2v）。"""
    has_image = False
    has_last = False
    inputs = row.get("inputs") if isinstance(row.get("inputs"), dict) else {}
    for bucket in ("images", "image"):
        decl = inputs.get(bucket)
        if not isinstance(decl, dict):
            continue
        if int(decl.get("max") or 0) > 0:
            has_image = True
        for slot in decl.get("slots") or []:
            if "last" in str(slot).lower() or "尾" in str(slot):
                has_last = True
    ref_slots = caps_of(row).get("ref_slots")
    if isinstance(ref_slots, dict) and int(ref_slots.get("image") or 0) > 0:
        has_image = True
    return has_image, has_last


def ops_of(row: dict) -> dict:
    """条目的动作清单。**用户声明的优先，推导的标 derived**，永不静默二选一。

    返回五件事，前端要全拿到才能既不骗人也不吓人：
    `ops` 生效清单 / `declared` 是否写明 / `unknown` 不认识的声明 / `reason` 推导依据 /
    `source` 这句结论从哪来（user 用户写的 / profile 内置画像 / contract 按契约推断 / derived）。
    """
    caps = caps_of(row)
    declared_raw = caps.get("ops")
    if declared_raw:
        known = ops_def.normalize(declared_raw)
        if known:
            return {"ops": known, "declared": True, "unknown": ops_def.unknown(declared_raw),
                    "reason": "declared",
                    "source": str(caps.get("ops_source") or "user")}
    has_image, has_last = _media_refs(row)
    derived = ops_def.derive(
        str(row.get("capability") or ""), str(row.get("purpose") or ""),
        has_image_ref=has_image, has_last_frame=has_last)
    return {"ops": derived, "declared": False, "unknown": ops_def.unknown(declared_raw),
            "reason": "derived" if derived else "unknown", "source": "derived"}


def attach(row: dict) -> dict:
    """给目录条目补 `ops` / `ops_declared` / `ops_source`。

    调用点只有一个（`gen_catalog.enrich`），这样四类来源（h3 / comfy / 云端厂商 /
    外部与登记）走到出口时形状一致，前端不用按来源分支。
    """
    info = ops_of(row)
    row["ops"] = info["ops"]
    row["ops_declared"] = info["declared"]
    row["ops_source"] = info["source"]
    if info["unknown"]:
        row["ops_unknown"] = info["unknown"]
    return row


def summarize(row: dict) -> dict:
    """模型卡片上的一行摘要：动作中文名 + 是否需要角色 + 是否推导来的。"""
    info = ops_of(row)
    names = [ops_def.label_of(name) for name in info["ops"]]
    return {
        "ops": info["ops"],
        "labels": names,
        "declared": info["declared"],
        "source": info["source"],
        "unknown": info["unknown"],
        "text": " / ".join(names) if names else "未声明动作",
    }


# ---------------------------------------------------------------- 目录型号 → 模型声明

def slug(name: str) -> str:
    """目录型号名 → 合法模型 id 尾段。

    `Image 2.5 Sunburst` → `image-2.5-sunburst`；`Image-2.5-Sunburst-原生API` →
    `image-2.5-sunburst-api`。中文一律折成横线再压缩，不查词典、不音译，
    因为 id 要稳定且可读，翻译反而会随人变。
    """
    text = str(name or "").strip().lower()
    text = text.replace("原生", "-native-").replace("国内", "-cn-").replace("官方", "-official-")
    text = _ASCII.sub("-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-._")
    return text[:40] or "model"


def unique_slug(name: str, taken: Iterable[str]) -> str:
    """撞名就加 -2 / -3，绝不覆盖已有模型（同一条连接里两个型号可能是不同端点）。"""
    base = slug(name)
    used = {str(item) for item in taken}
    if base not in used:
        return base
    for index in range(2, 100):
        candidate = f"{base}-{index}"[:40]
        if candidate not in used:
            return candidate
    return base


def guess_capability(name: str, *, group: str = "", domains: Iterable[str] = ()) -> str:
    """按名字猜产物分类：**名字优先**，再用连接声明的领域，最后才用策略分组兜底。

    为什么名字必须优先：`openai-compatible` 策略的 `menu.group` 是「这条连接主要拿来
    干什么」（对话），但一条连接里完全可以同时卖图片模型（a2afans 就是这样：
    `/chat/completions` 上挂着 `Image 2.5 Sunburst`）。拿 group 覆盖名字，
    会把所有图片型号判成对话——这是 2026-11-16 适配时踩到的第一个坑。

    为什么还要看 `domains`：策略分组是**策略**的属性，不是这条连接的属性。一条
    只声明了「图片」的连接，目录里出现 `Demo Gamma` / `m1` 这种没有语义的名字时，
    按 group 兜成 text 会把它塞进 AI 助手组——用户看到的就是「我明明建的是生图
    连接，导进来的模型全在助手那边」（2026-11-26 实测）。只在声明**唯一且不含
    文本**时才采用，声明里有 text 或跨多个领域就仍按 group 走，不猜。
    """
    low = str(name or "").lower()
    for capability, words in _WORDS:
        if any(word in low for word in words):
            return capability
    declared = [str(item).strip().lower() for item in (domains or [])]
    outputs = [item for item in declared if item in ("image", "video", "audio")]
    if len(outputs) == 1 and "text" not in declared:
        return outputs[0]
    if group == "对话":
        return "text"
    return "image"


def declare(name: str, *, provider: str, taken: Iterable[str] = (), group: str = "",
            label: str = "", domains: Iterable[str] = ()) -> dict:
    """把目录里的一个型号名，转成一份可直接 `upsert_model` 的 payload。

    **只声明能确定的事**：id / 显示名 / 产物分类 / 由分类派生的动作候选。
    动作标 `declared=False`（推导），等用户核对后改成显式声明——不假装是我们验证过的。
    """
    capability = guess_capability(name, group=group, domains=domains)
    derived = ops_def.derive(capability)
    return {
        "id": unique_slug(name, taken),
        "name": str(name).strip(),
        "label": str(label or name).strip()[:80],
        "capability": capability,
        "capabilities": {
            "ops": derived,
            "declared": False,
            "source": "catalog",
        },
    }


def adopt_plan(names: list[str], existing: Iterable[str], *, provider: str,
               group: str = "", domains: Iterable[str] = ()) -> list[dict]:
    """批量预演：每个型号给出 id / 分类 / 动作 / 是否已存在，先给人看再落盘。

    与项目里 `dry_run` / `inspect_zip` 同一个口径：**先摘要，确认后才写**。
    """
    taken = [str(item) for item in existing]
    known = set(taken)
    plan: list[dict] = []
    for raw in names:
        name = str(raw or "").strip()
        if not name:
            continue
        exists = slug(name) in known
        # 已存在的就原样回报它的 id（标 exists，落盘时跳过），不参与撞名避让，
        # 否则「Image 2」会被算成 image-2-2，用户看到的是幽灵型号。
        row = declare(name, provider=provider, group=group, domains=domains,
                      taken=[] if exists else taken)
        if exists:
            row["id"] = slug(name)
        else:
            taken.append(row["id"])
        row["exists"] = exists
        row["ops_label"] = [ops_def.label_of(op) for op in row["capabilities"]["ops"]]
        plan.append(row)
    return plan


# ---------------------------------------------------------------- 提交前预检（P0-b）

def check(op: str, refs: dict | None, caps: dict | None) -> list[dict]:
    """提交前检查：动作支不支持、必填角色有没有、超没超上限。

    只回结构化问题（code / 中文 message），不发请求、不改状态；
    调用方按 `code` 决定是拦下还是只提示。code 与 `00_规划与原型.md` §4.5 的枚举对齐。
    """
    problems: list[dict] = []
    name = str(op or "").strip().lower()
    if name not in ops_def.OPS:
        return [{"code": "unsupported_param", "message": f"不认识的动作：{op or '（空）'}"}]
    allowed = ops_def.normalize((caps or {}).get("ops")) or []
    if allowed and name not in allowed:
        labels = " / ".join(ops_def.label_of(item) for item in allowed)
        return [{"code": "unsupported_op",
                 "message": f"这个模型不支持「{ops_def.label_of(name)}」，它支持：{labels}"}]
    spec = ops_def.OPS[name]
    given = {str(key) for key, value in (refs or {}).items() if value}
    for role in spec["requires"]:
        if role not in given:
            problems.append({"code": "ref_slot_invalid",
                             "message": f"「{ops_def.label_of(name)}」需要{ops_def.ROLE_LABELS.get(role, role)}"})
    for role in given:
        if role not in spec["requires"] and role not in spec["optional"]:
            problems.append({"code": "ref_slot_invalid",
                             "message": f"「{ops_def.label_of(name)}」用不到{role}这类素材"})
    limit = (caps or {}).get("maxImageReferences")
    if isinstance(limit, int) and limit >= 0:
        count = sum(1 for role, value in (refs or {}).items()
                    if value and ops_def.ROLE_ACCEPT.get(str(role)) == "image")
        if count > limit:
            problems.append({"code": "ref_too_many",
                             "message": f"参考图最多 {limit} 张，现在 {count} 张"})
    return problems
