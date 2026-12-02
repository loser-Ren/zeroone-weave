# -*- coding: utf-8 -*-
"""附件里的图片 → 模型真能看的 data URL。

为什么单独一层：`routes_agent._attachment_digest()` 只写文字清单（文件名 / 类型 /
地址），模型拿不到像素，于是「按这张参考图写提示词」只能靠猜 —— 实测它只能回一句
「我看不到你给的那张图的实际画面内容」。真把图喂进去要三件事同时成立：

1. 附件确实是图片，且能在本地找到文件（`/assets/input/...` → 磁盘）；
2. 压到厂商接受的尺寸再内联（越大越贵：DeepSeek 每张图最多算 384 token，
   而它进模型前自己也会缩到约 800×800，我们先压省的是带宽和首字延迟）；
3. 当前模型有视觉能力（`supports_images()`）。

这里只负责前两件。第三步由调用方判断：判断为假就不发图，改为在消息里明说
「这个模型看不了图」，别让用户对着一个沉默的失败瞎猜。
"""
from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

from . import diag, media
from . import provider_store
from .agent_providers import openai_http

MAX_SIDE = 1280              # 长边上限；再大厂商也会缩，纯属白花带宽
JPEG_QUALITY = 85
MAX_IMAGES = 4               # 一轮最多几张：再多既贵也没人真会一次看五张
MAX_BYTES = 8 * 1024 * 1024  # 单张原始字节上限，超过就跳过（不拿 50MB 的 TIFF 赌内存）

# 模型名里出现这些片段的，按「能看图」处理。命中不了的也不要紧：
# 发出去被上游 400 顶回来时 openai_http 会退化成纯文本再试一次。
VISION_HINTS = (
    "vision", "vl-", "-vl", "-4o", "4.1", "omni", "flash", "gemini",
    "glm-4v", "llava", "pixtral", "minicpm-v", "internvl", "step-1v",
)

TEXT_ONLY_NOTE = ("（提示：当前模型 {model} 是纯文本模型，看不到图片。"
                  "把图换上来的办法有两个：换成支持视觉的模型（例如 deepseek-flash），"
                  "或到 设置 → 模型接入 给这个模型勾上「图片」领域；"
                  "这一次先按附件清单回答。）")


def declared_domains(agent: dict[str, Any], model: str = "") -> list[str]:
    """模型接入里给这个模型勾的领域（没勾过返回空数组）。

    为什么要读它：过去「能不能看图」只按模型名猜（`VISION_HINTS`），自建网关
    与改名发布的视觉模型一律落空——用户明明在接入页勾了「图片」，助手仍回
    「我看不到图」，而界面上一句话都没说为什么。用户的声明比名字启发式可信。
    """
    provider, linked = openai_http._linked(agent or {})
    if provider is None:
        return []
    want = str(model or "").strip() or str((linked or {}).get("id") or "")
    return provider_store.domains_declared_of(str(provider.get("id") or ""), want)


def supports_images(agent: dict[str, Any], model: str = "") -> bool:
    """这个助手 + 这个模型能不能吃图。

    判定顺序（前者覆盖后者）：
      1. 助手配置里的 ``vision`` 显式写了 on / off——给「名字看不出来、接入页也
         没法勾」的临时情况留的后门；
      2. 模型在「设置 → 模型接入」里勾的领域：勾了图片就能看，勾了别的没勾图片
         就发不了；
      3. 都没有才按模型名猜（``VISION_HINTS``）。
    """
    flag = (agent or {}).get("vision")
    if isinstance(flag, bool):
        return flag
    text = str(flag or "").strip().lower()
    if text in ("on", "true"):
        return True
    if text in ("off", "false"):
        return False
    declared = declared_domains(agent or {}, model)
    if declared:
        return "image" in declared
    name = str(model or "").strip().lower()
    if not name:
        models = openai_http.models_of(agent or {})
        name = (models[0] if models else "").lower()
    return any(hint in name for hint in VISION_HINTS)


def supports_audio(agent: dict[str, Any], model: str = "") -> bool:
    """能不能把音频原样发过去（OpenAI 的 `input_audio` part）。

    只认「设置 → 模型接入」里明确勾了「音频」的模型，**不做名字启发式**：
    发图猜错最多是多花几百 token 换一次 400 降级，发音频猜错是一段几 MB 的
    base64 打进请求体、网关直接 413，连降级都来不及。
    """
    return "audio" in declared_domains(agent or {}, model)


def text_only_note(agent: dict[str, Any], model: str = "") -> str:
    """模型看不了图时给用户看的一句话（也进模型上下文，避免它假装看过）。"""
    return TEXT_ONLY_NOTE.format(model=_model_name(agent, model) or "当前模型")


def _model_name(agent: dict[str, Any], model: str = "") -> str:
    name = str(model or "").strip()
    if name:
        return name
    models = openai_http.models_of(agent or {})
    return models[0] if models else ""


def pick_model(agent: dict[str, Any], model: str = "") -> tuple[str, str]:
    """带图时挑一个能看图的模型。返回 ``(用哪个, 从哪个切过来的)``。

    为什么要挑：请求里不带 model 时后端取 ``models[0]``（助手配置里关联的那个），
    它可能正是纯文本模型，于是「传了图也白传」。这里只在**用户没点名模型**、
    且助手自己的模型表里确实有能看图的型号时才换，换的是能力匹配，不是替用户选
    偏好；换过会在附件清单里写一行，模型自己知道这次换了谁。
    （任务台的模型下拉带一项「自动 · <默认模型>」，选它就把决定权交回这里；
    用户明确点了某个型号则一字不动。）
    """
    if model:                              # 用户点名了就不动，尊重显式选择
        return model, ""
    primary = _model_name(agent, "")
    if not primary or supports_images(agent, primary):
        return primary, ""
    for name in openai_http.models_of(agent):
        candidate = str(name or "").strip()
        if candidate and candidate != primary and supports_images(agent, candidate):
            return candidate, primary
    return primary, ""


def _encode(path: Path) -> tuple[str, str] | None:
    """图片 → (mime, 字节)。有透明通道走 PNG，其余压成 JPEG。"""
    try:
        from PIL import Image, ImageOps
    except Exception:                      # Pillow 没装：这一版就不发图
        diag.note("agent.vision.pillow")
        return None
    try:
        with Image.open(path) as image:
            img = ImageOps.exif_transpose(image)
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in image.info)
            buf = io.BytesIO()
            if alpha:
                img.convert("RGBA").save(buf, format="PNG", optimize=True)
                return "image/png", buf.getvalue()
            img.convert("RGB").save(buf, format="JPEG", quality=JPEG_QUALITY)
            return "image/jpeg", buf.getvalue()
    except Exception as exc:               # noqa: BLE001 - 单张坏图不该打断整轮对话
        diag.note("agent.vision.encode", exc, detail=str(path)[:200])
        return None


def file_data_url(path: Path | str, max_bytes: int = MAX_BYTES) -> str | None:
    """磁盘文件 → data URL（缩放在 `_encode` 里做）。

    提示词扩写要的参考图往往十几 MB（相机直出 / 4K 截帧），`MAX_BYTES` 那道
    8MB 闸门是给聊天附件设的；这里单独放开，由调用方决定上限。
    """
    target = Path(path)
    try:
        if not target.is_file() or target.stat().st_size > max(1, int(max_bytes)):
            return None
    except OSError:
        return None
    encoded = _encode(target)
    if not encoded:
        return None
    mime, data = encoded
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _data_url(ref: str) -> str | None:
    """一个本地地址 → data URL；认不出/太大/不是图/解码失败都返回 None。

    这一层是「地址是不是真图」的**最终裁判**：调用方不必先猜类型，PIL 打不开
    就不是图（视频节点、`.psd`、坏文件都会在这里被静默挡掉）。
    """
    text = str(ref or "").strip()
    if not text:
        return None
    try:
        path = media.resolve_local_media(text)
    except Exception:                      # noqa: BLE001 - 解析失败等同找不到
        path = None
    if not path or not path.is_file():
        return None
    try:
        if path.stat().st_size > MAX_BYTES:
            diag.note("agent.vision.too_large", detail=f"{path.name} {path.stat().st_size}")
            return None
    except OSError:
        return None
    return file_data_url(path, MAX_BYTES)


def build(attachments: Any, limit: int = MAX_IMAGES) -> list[str]:
    """把本轮附件里的图片整理成 data URL 列表（顺序即用户选择顺序）。

    认不出来的（远程 URL、找不到文件、不是图片、太大、解码失败）一律跳过 ——
    文字清单里本来就有它们，跳过只是「看不到像素」，不会让助手以为附件不存在。
    """
    return [data for _label, data in build_labeled(attachments, limit)]


def build_labeled(attachments: Any, limit: int = MAX_IMAGES) -> list[tuple[str, str]]:
    """同上，但每张图带一个标签（``附件「name」``）。

    为什么必须带标签：正文里那句「共 N 张图，按顺序对应 图1 → …」是模型把像素
    和对象对上的唯一依据。只标了视频帧、漏掉用户亲手传的图时，序号整体错位，
    模型会把参考图 A 的特征写到对象 B 上——这种错用户看不出来，只会觉得
    「生成的怎么不像」。
    """
    if not isinstance(attachments, list):
        return []
    from . import agent_files          # 本地导入：类型判定只有一处定义
    rows: list[tuple[str, str]] = []
    cap = max(1, int(limit or MAX_IMAGES))
    for item in attachments:
        if len(rows) >= cap:
            break
        if not isinstance(item, dict):
            continue
        if agent_files.kind_of(item) != "image":
            continue
        data = _data_url(str(item.get("url") or ""))
        if not data:
            continue
        name = " ".join(str(item.get("name") or "").split())[:60] or "未命名图片"
        rows.append((f"附件「{name}」", data))
    return rows


# --------------------------- `@` 引用的对象 ---------------------------------
# 为什么单独一条腿：`@` 引用过去只发 id + 文字清单（见 agent_mentions），
# 于是用户 @ 了一个图片节点，助手仍回「我看不到图片内容，工具只返回元数据」——
# 它没撒谎：node.get 的返回值里确实没有像素，而工具通道（OpenAI tool message）
# 只能带文本，给不了图。唯一能把像素送到模型眼前的位置是**用户消息**，所以引用
# 里的图必须在这里变成 image_url，而不是指望模型自己去工具里挖。

IMAGE_TYPES = ("image", "img", "picture", "photo")


def _image_ref_url(ref: dict[str, Any]) -> str:
    """引用项里可用于取像素的地址（前端标的 image 优先，其次 url）。"""
    for key in ("image", "finalUrl", "url"):
        value = str(ref.get(key) or "").strip()
        if value:
            return value
    return ""


def is_image_ref(ref: dict[str, Any]) -> bool:
    """这个引用项该不该附图。

    只认**明确是图片**的：节点 type / 素材 assetKind 命中图片类型，或者前端自己
    标了 image 地址（节点 type 为 image 时前端才会填）。视频/音频节点也有 url，
    按 url 非空就发会白白触发一次模型切换，还多花几百 token 换一个「解码失败」。
    """
    if not isinstance(ref, dict):
        return False
    if str(ref.get("kind") or "").strip().lower() not in ("node", "asset"):
        return False
    if str(ref.get("image") or "").strip():
        return True
    kind = str(ref.get("assetKind") or ref.get("type") or "").strip().lower()
    return kind in IMAGE_TYPES


def has_ref_images(mentions: Any) -> bool:
    """本轮 @ 的清单里有没有图片（决定要不要挑视觉模型）。

    轻量判断，不读盘不编码：真正的可用性由 `build_ref_images` 用 PIL 判定。
    """
    if not isinstance(mentions, list):
        return False
    return any(is_image_ref(item) and _image_ref_url(item) for item in mentions)


def build_ref_images(mentions: Any, limit: int = MAX_IMAGES) -> list[tuple[str, str]]:
    """`@` 引用的图片 → ``[(给模型看的标签, data URL)]``。

    标签要和 `agent_mentions.digest()` 的清单同序同源：模型消息里同时出现
    「清单第 N 条」和「第 N 张图」，才能把像素和 id 对上。顺序错一位，它就
    会把参考图 A 的特征写到节点 B 上 —— 比看不到图更糟。
    """
    if not isinstance(mentions, list):
        return []
    cap = max(1, int(limit or MAX_IMAGES))
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in mentions:
        if len(out) >= cap:
            break
        if not is_image_ref(item):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        ident = " ".join(str(item.get("id") or "").split())[:80]
        if not ident:
            continue
        key = f"{kind}:{ident}"
        if key in seen:                    # 同一个对象 @ 两次只发一张
            continue
        seen.add(key)
        data = _data_url(_image_ref_url(item))
        if not data:
            continue
        name = " ".join(str(item.get("name") or "").split())[:60]
        label = ("节点 " if kind == "node" else "素材 ") + ident
        if name:
            label += f"「{name}」"
        out.append((label, data))
    return out
