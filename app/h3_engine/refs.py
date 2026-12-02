# -*- coding: utf-8 -*-
"""参考素材：本地 URL / 路径 / ComfyUI 文件名 → ComfyUI input 里的文件名。

画布以前在 JS 里一个个 `uploadToComfy()`，顺序、上限、口型首条规则散在
`runVideo` 里。收进引擎后规则只剩这一份：
  * 上限由目录的 capabilities 决定（9 图 / 3 视频 / 3 音频）；
  * 音频第 1 条在 lipsync 模板里兼任口型驱动（drive_audio），其余进 ref_audios；
  * 接续源单独一个 context_video，只允许 1 条，且模板必须 `anchor: true`。

远程 URL 一律拒绝：服务端不去抓外网（SSRF + 不可控体积），要云端素材先落到本地。
"""
from __future__ import annotations

import urllib.parse
from typing import Any

from .. import comfy, media
from . import catalog


class RefError(ValueError):
    pass


def _raw(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ("name", "comfy_name", "url", "path"):
            value = item.get(key)
            if value:
                return str(value).strip()
    return ""


def to_comfy(item: Any, kind: str = "image") -> str:
    """把一个引用变成 ComfyUI 侧文件名。已经是纯文件名就直接用。"""
    raw = _raw(item)
    if not raw:
        raise RefError("参考素材为空")
    if raw.startswith(("http://", "https://")):
        raise RefError("不接受远程素材链接：先保存到本机（assets/）再引用")
    if raw.startswith("/"):
        # `/api/view?filename=…&type=input` 的查询串是有用的（文件名与类型都在里面），
        # 只有 `/assets/…?v=…` 那种缓存戳才要先砍掉再找文件。
        # 早先一律 `split("?", 1)[0]`，把 /api/view 砍成光秃秃的 `/api/view`，
        # 解析必然落空 → 画布上从 ComfyUI 导入的素材一进多图编辑就报「文件不存在」。
        probe = raw if raw.startswith("/api/view") else raw.split("?", 1)[0]
        path = media.resolve_local_media(urllib.parse.unquote(probe))
        if not path or not path.is_file():
            raise RefError(f"素材文件不存在：{raw}")
        return comfy.upload_path(path.name, path, media.content_type_for(path))
    # 纯文件名 / ComfyUI 子目录名
    return raw.replace("\\", "/").lstrip("/")


def collect(refs: Any, model: dict) -> dict:
    """归一化 refs → {images, videos, audios, context_video, drive_audio}（都是 ComfyUI 名）。"""
    refs = refs if isinstance(refs, dict) else {}
    limits = catalog.limits(model)
    caps = catalog.capabilities(model)
    out: dict[str, Any] = {"images": [], "videos": [], "audios": [],
                           "context_video": "", "drive_audio": ""}

    for key, kind in (("images", "image"), ("videos", "video"), ("audios", "audio")):
        items = refs.get(key) or []
        if not isinstance(items, list):
            raise RefError(f"refs.{key} 必须是数组")
        if len(items) > limits.get(kind, 0):
            raise RefError(f"参考{'图' if kind == 'image' else '视频' if kind == 'video' else '音频'}"
                           f"最多 {limits.get(kind, 0)} 条，收到 {len(items)}")
        out[key] = [to_comfy(item, kind) for item in items]

    context = refs.get("context_video")
    if context:
        if not caps.get("anchor"):
            raise RefError("该模板不支持接续帧（缺 capabilities.anchor）")
        out["context_video"] = to_comfy(context, "video")

    drive = refs.get("drive_audio")
    if drive:
        if not caps.get("lipsync"):
            raise RefError("该模板不支持口型贴轨（缺 capabilities.lipsync）")
        out["drive_audio"] = to_comfy(drive, "audio")
    return out


def vars_of(collected: dict, model: dict) -> dict:
    """把归一化结果摊成契约里的标准变量：ref_image_1..N / drive_audio / context_video。

    口型模板的第一条音频是 drive_audio（与 h3-canvas.js 的既有行为一致），
    其余才是 ref_audio_1..N；不能把 drive 那条也编号进参考槽，否则音色会被喂两遍。
    """
    out: dict[str, Any] = {}
    for index, name in enumerate(collected.get("images") or [], 1):
        out[f"ref_image_{index}"] = name
    for index, name in enumerate(collected.get("videos") or [], 1):
        out[f"ref_video_{index}"] = name

    caps = catalog.capabilities(model)
    audios = list(collected.get("audios") or [])
    drive = collected.get("drive_audio") or ""
    if caps.get("lipsync") and not drive and audios:
        drive = audios.pop(0)
    if drive:
        out["drive_audio"] = drive
    for index, name in enumerate(audios, 1):
        out[f"ref_audio_{index}"] = name
    if collected.get("context_video"):
        out["context_video"] = collected["context_video"]
    return out
