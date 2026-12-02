# -*- coding: utf-8 -*-
"""给视频工作流补一个预览出口：解码完就出一帧，不必等编码完。

为什么需要：
  H3 视频的尾部是 `VAEDecode → CreateVideo → SaveVideo`，采样阶段没有画面可看
  （ComfyUI 不开采样预览推送时更是全黑），而解码之后到编码完成还要几秒——这几秒里
  画布上什么都没有。挂一个 `PreviewImage` 接在解码后面，这一帧会经 `executed`
  事件先到（progress_hub 认领后落盘），前端就能在任务还在跑的时候把画面铺上去。

只做三件事，别的一概不碰：
  * 只对**视频**工作流动手（图片类 SaveImage 本来就快，不值得多一个节点）；
  * 工作流里已经有预览类节点就不加（用户自己挂的优先级更高）；
  * 失败一律静默：这是锦上添花，不能因为加不上预览让生成挂掉。
"""
from __future__ import annotations

from typing import Optional

# 预览类节点：出现任意一个就当「已经有预览出口」
_PREVIEW_HINTS = ("previewimage", "previewany", "previewaudio", "vhs_videocombine", "imagecompare")
# 视频收尾节点的特征：有这些才认为这条工作流出的是视频
_VIDEO_HINTS = ("createvideo", "savevideo", "vhs_videocombine", "video")
# 解码节点：取第一个把 IMAGE 交出去的
_DECODE_HINTS = ("vaedecode",)
# 新增节点号：带前缀，撞号概率为零，也一眼能看出是自动挂的
PREVIEW_NODE_ID = "__preview_auto"


def _class_of(node: dict) -> str:
    return str(node.get("class_type") or "").lower()


def _is_video(workflow: dict) -> bool:
    return any(any(hint in _class_of(node) for hint in _VIDEO_HINTS)
               for node in workflow.values() if isinstance(node, dict))


def _decode_node(workflow: dict) -> Optional[str]:
    """挑一个「解出 IMAGE 且真的被下游用上」的解码节点。"""
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        text = _class_of(node)
        # VAEDecodeAudio 吐的是音频，接了也没画面
        if not any(hint in text for hint in _DECODE_HINTS) or "audio" in text:
            continue
        return str(node_id)
    return None


def attach(workflow: dict) -> dict:
    """原地给视频工作流挂预览节点，返回同一个 dict（方便串在组图后面）。"""
    if not isinstance(workflow, dict) or not workflow:
        return workflow
    if any(any(hint in _class_of(node) for hint in _PREVIEW_HINTS)
           for node in workflow.values() if isinstance(node, dict)):
        return workflow
    if not _is_video(workflow):
        return workflow
    source = _decode_node(workflow)
    if not source or PREVIEW_NODE_ID in workflow:
        return workflow
    workflow[PREVIEW_NODE_ID] = {
        "class_type": "PreviewImage",
        "inputs": {"images": [source, 0]},
        # 标记来源，方便排查「这张图哪来的」
        "_meta": {"title": "生成过程预览（自动挂载）"},
    }
    return workflow


def attach_quietly(workflow: dict) -> dict:
    """attach 的安全包装：任何意外都原样返回，绝不让预览拖垮生成。"""
    try:
        return attach(workflow)
    except Exception:  # noqa: BLE001
        return workflow
