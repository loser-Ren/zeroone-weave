# -*- coding: utf-8 -*-
"""产物收集：把一次生成的输出落到 assets/output，整理成前端要的结构。

和完整版的差别只有一条（本版本的产品决定）：**不自动登记资产库**。
产物文件照常落盘（画布要能直接显示），但「进库」必须由用户右键
「保存到我的资产」显式触发——库只留挑过的，数量可控。
溯源信息仍留在任务文件（request/params/snapshot_id）与跑片快照里，不会丢。
"""
from __future__ import annotations

import os
import time
import uuid

from . import comfy, media

# 文本类输出：ComfyUI 的节点输出里这几个键都可能装文本
TEXT_KEYS = ("text", "texts", "string", "strings")


def collect(workflow: dict, entry: dict, request: dict, *, snapshot_id: str = "",
            task_id: str = "") -> dict:
    """把 ComfyUI 产物落到 assets/output，返回统一结构（urls / items / 分类桶）。"""
    candidates = comfy.outputs_of(workflow, entry)
    prefix = f"{str(request.get('type') or 'comfy')}_{int(time.time())}_"
    prompt = str(request.get("prompt") or "")

    items: list[dict] = []
    buckets: dict[str, list[str]] = {"image": [], "video": [], "audio": [], "text": [], "file": []}
    for candidate in candidates:
        item = candidate["item"]
        saved = comfy.download(item, prefix=prefix)
        if not saved:
            # 下载失败时退回 ComfyUI 代理 URL，至少让前端能看到文件
            filename = str(item.get("filename") or "")
            url = (f"/api/view?filename={filename}&type={item.get('type') or 'output'}"
                   f"&subfolder={item.get('subfolder') or ''}")
            local_name = filename
        else:
            local_name, url = saved
        items.append({
            "url": url,
            "kind": candidate["kind"],
            "name": os.path.basename(local_name),
            "node_id": candidate["node_id"],
            "class_type": candidate["class_type"],
            "label": candidate.get("label") or "",
            "route": candidate.get("route") or "",
        })
        buckets.setdefault(candidate["kind"], []).append(url)

    text_urls = _text_outputs(entry, prefix)
    buckets["text"].extend(text_urls)

    return {
        "prompt": request.get("prompt") or "",
        "images": buckets.get("image", []),
        "videos": buckets.get("video", []),
        "audios": buckets.get("audio", []),
        "texts": buckets.get("text", []),
        "files": buckets.get("file", []),
        "items": items,
        "outputs": [item["url"] for item in items] + text_urls,
        "workflow_json": (request.get("workflow_json")
                          if isinstance(request.get("workflow_json"), str) else ""),
        "type": request.get("type") or "comfy",
        "params": request.get("params") or {},
        "snapshot_id": snapshot_id,
        "task_id": task_id,
    }


def _text_outputs(entry: dict, prefix: str) -> list[str]:
    """保存工作流里的文本输出（字幕 / 转写等）。"""
    urls: list[str] = []
    for _node_id, node_output in (entry.get("outputs") or {}).items():
        for key in TEXT_KEYS:
            value = (node_output or {}).get(key)
            if value is None:
                continue
            values = value if isinstance(value, list) else [value]
            for item in values:
                text = item if isinstance(item, str) else (
                    item.get("text") if isinstance(item, dict) else None)
                if not text or not str(text).strip():
                    continue
                name = f"{prefix}{uuid.uuid4().hex[:8]}.txt"
                try:
                    path = media.media_path_for_save(name, "output")
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(str(text))
                except OSError:
                    continue
                urls.append(media.output_url(name, "output"))
    return urls
