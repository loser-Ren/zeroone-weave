"""能力契约：动作（op）与素材角色（role）的唯一定义。

# hardcode-audit: data-layer —— 动作/角色表本身就是数据（与 provider_policies /
# channel_protocols 同类），审计跳过。这里的每一行都是「平台替所有厂商约定的语义」，
# 不属于某个模板或某台机器，所以不迁到 workflows/_spec。

为什么要有这一层：`capability` 只有 image / video / audio / text / multimodal，
同一个「文生图」和「图生图」在系统里是同一个值，前端只能靠模型名猜该给几个图槽，
槽位摆错也不报错。op 描述「这次生成是什么动作」，role 描述「这张素材在动作里扮演什么」。

本模块只有数据与纯函数：不读盘、不发请求、不 import 业务模块，
便于被目录（gen_catalog）、存储（provider_store）、路由与测试同时引用，不会循环导入。

命名沿用 `gen_catalog.VIDEO_PURPOSES` 的既有缩写（t2v / i2v），不引入新词；
`lipsync` / `anchor` 仍留在 purpose 里，等有第二个厂商真需要时再升成 op。
"""
from __future__ import annotations

from typing import Any, Iterable

# ---------------------------------------------------------------- 素材角色
# 顺序即表单里的展示顺序：先「必填的源」，再「可选的参考」，最后「附件」。
ROLE_LABELS: dict[str, str] = {
    "source": "待编辑原图",
    "first_frame": "首帧",
    "last_frame": "尾帧",
    "subject": "参考主体",
    "style": "风格参考",
    "mask": "蒙版",
    "reference": "普通参考",
    "video": "参考视频",
    "context": "接续视频",
    "audio": "参考音频",
    "attach": "随消息附图",
}

# 媒体类别：一个角色只接受一种素材，跨角色不能拖动。
ROLE_ACCEPT: dict[str, str] = {
    "source": "image",
    "first_frame": "image",
    "last_frame": "image",
    "subject": "image",
    "style": "image",
    "mask": "image",
    "reference": "image",
    "video": "video",
    "context": "video",
    "audio": "audio",
    "attach": "image",
}

# ---------------------------------------------------------------- 动作（op）
# requires / optional 只写「素材角色」，提示词与参数不在这里（它们不是素材）。
# output 是产物类别，用来决定任务中心怎么展示、资产库落到哪个分组。
OPS: dict[str, dict[str, Any]] = {
    "image.t2i": {
        "label": "文生图",
        "capability": "image",
        "requires": [],
        "optional": ["subject", "style", "reference"],
        "output": "image",
    },
    "image.edit": {
        "label": "图片编辑",
        "capability": "image",
        "requires": ["source"],
        "optional": ["subject", "style", "mask", "reference"],
        "output": "image",
    },
    "video.t2v": {
        "label": "文生视频",
        "capability": "video",
        "requires": [],
        "optional": ["subject", "style", "video", "context", "audio"],
        "output": "video",
    },
    "video.i2v": {
        "label": "图生视频",
        "capability": "video",
        "requires": ["first_frame"],
        "optional": ["subject", "video", "context", "audio"],
        "output": "video",
    },
    "video.r2v": {
        "label": "参考生视频",
        "capability": "video",
        # 参考图是「主体长什么样」，不是「第一帧长什么样」——这两件事在请求里都是
        # 一个图片数组，靠角色区分。混成一个 op 的后果是首帧被当参考图吃掉，
        # 出来的人像对但构图完全不对，而且不报错。
        "requires": ["subject"],
        "optional": ["style", "video", "audio"],
        "output": "video",
    },
    "video.flf2v": {
        "label": "首尾帧视频",
        "capability": "video",
        "requires": ["first_frame", "last_frame"],
        "optional": [],
        "output": "video",
    },
    "audio.tts": {
        "label": "语音合成",
        "capability": "audio",
        "requires": [],
        "optional": [],
        "output": "audio",
    },
    "text.chat": {
        "label": "对话",
        "capability": "text",
        "requires": [],
        "optional": ["attach"],
        "output": "text",
    },
}

# capability → 可派生的 op。只用来「从老字段推导」，不是能力白名单。
# 推导值一律标 derived，前端显示「由旧字段推导，建议核对」，不假装是用户声明的。
DERIVE: dict[str, list[str]] = {
    "image": ["image.t2i"],
    "video": ["video.t2v"],
    "audio": ["audio.tts"],
    "text": ["text.chat"],
    "multimodal": ["image.t2i", "text.chat"],
}

# purpose（gen_catalog 已有）→ 更精确的 op。purpose 是视频细分，比 capability 准。
PURPOSE_OPS: dict[str, list[str]] = {
    "t2v": ["video.t2v"],
    "i2v": ["video.i2v"],
    "r2v": ["video.r2v"],
    "flf2v": ["video.flf2v"],
    "lipsync": ["video.i2v"],
    "anchor": ["video.t2v"],
}


def normalize(raw: Any) -> list[str]:
    """把用户声明收敛成合法 op 列表：滤掉不认识的、去重、保持声明顺序。

    不认识的**不静默丢**：由调用方用 `unknown()` 拿出来给人看，
    否则「我明明写了 video.flf2v 怎么没生效」会变成最费时间的一类排查。
    """
    if isinstance(raw, str):
        raw = [part for part in raw.replace("，", ",").split(",")]
    if not isinstance(raw, Iterable) or isinstance(raw, (bytes, dict)):
        return []
    out: list[str] = []
    for item in raw:
        name = str(item or "").strip().lower()
        if name in OPS and name not in out:
            out.append(name)
    return out


def unknown(raw: Any) -> list[str]:
    """声明里不认识的动作名（给人看的清单，与 normalize 配对使用）。"""
    if isinstance(raw, str):
        raw = raw.replace("，", ",").split(",")
    if not isinstance(raw, Iterable) or isinstance(raw, (bytes, dict)):
        return []
    return [str(item).strip() for item in raw
            if str(item or "").strip() and str(item).strip().lower() not in OPS]


def derive(capability: str, purpose: str = "", *, has_image_ref: bool = False,
           has_last_frame: bool = False) -> list[str]:
    """从老字段推导动作。只在模型没有显式声明 `capabilities.ops` 时走这里。

    `has_image_ref` / `has_last_frame` 来自槽位声明：有末帧槽就是首尾帧，
    有图槽的图片模型除了文生图还给图片编辑——但都只做「候选」，不写成用户声明。
    """
    cap = str(capability or "").strip().lower()
    if cap == "video":
        base = PURPOSE_OPS.get(str(purpose or "").strip().lower()) or DERIVE["video"]
        ops = list(base)
        if has_last_frame and "video.flf2v" not in ops:
            ops.append("video.flf2v")
        if has_image_ref and "video.i2v" not in ops and ops != ["video.i2v"]:
            ops.append("video.i2v")
        return ops
    ops = list(DERIVE.get(cap, []))
    if cap == "image" and has_image_ref and "image.edit" not in ops:
        ops.append("image.edit")
    return ops


def capability_of(ops: Iterable[str]) -> str:
    """动作 → 产物分类（capability 的真实含义是分类，不是动作）。

    多动作取「最能代表它」的那个：图片动作里只要全是 edit 也算 image；
    同时有图和对话（multimodal）时给 multimodal，与老口径一致。
    """
    names = normalize(list(ops or []))
    if not names:
        return ""
    caps = [str((OPS[name] or {}).get("capability") or "") for name in names]
    uniq = [c for c in dict.fromkeys(caps) if c]
    if not uniq:
        return ""
    if len(uniq) > 1:
        return "multimodal"
    return uniq[0]


def roles_of(ops: Iterable[str]) -> dict[str, dict[str, Any]]:
    """动作集合 → 该模型需要哪些素材角色（给前端渲染表单用）。

    同一个角色在多个 op 里出现时，`required` 取「任一 op 必填」不代表通用表单必填，
    所以这里给的是 op 维度的事实，由调用方按当前 op 取。
    """
    out: dict[str, dict[str, Any]] = {}
    for name in normalize(list(ops or [])):
        spec = OPS[name]
        for role in spec["requires"]:
            out.setdefault(role, {"label": ROLE_LABELS.get(role, role),
                                  "accept": ROLE_ACCEPT.get(role, "image"),
                                  "required_by": []})["required_by"].append(name)
        for role in spec["optional"]:
            out.setdefault(role, {"label": ROLE_LABELS.get(role, role),
                                  "accept": ROLE_ACCEPT.get(role, "image"),
                                  "required_by": []})
    return out


def label_of(op: str) -> str:
    return str((OPS.get(str(op or "").strip().lower()) or {}).get("label") or op)


def catalog() -> list[dict[str, str]]:
    """给前端下拉的清单：动作名 + 中文名 + 产物类别（一次给全，不让前端抄一份）。"""
    return [{"op": name, "label": str(spec["label"]), "capability": str(spec["capability"]),
             "output": str(spec["output"])} for name, spec in OPS.items()]
