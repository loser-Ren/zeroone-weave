# -*- coding: utf-8 -*-
"""视频插帧（RIFE）：帧率 ×2 / ×3，音轨原样带过去。

为什么用 ComfyUI 而不是 ffmpeg：
  ffmpeg 的 minterpolate 慢且糊；RIFE 在 ComfyUI 里有现成节点（`RIFE VFI`，
  来自 ComfyUI-Frame-Interpolation），本机装了就能跑。没装就明确报出来，
  不做「看起来跑完了其实没插」的假成功。

链路（三段固定图，不落模板文件）：
  1 VHS_LoadVideo   读 input 里的素材，输出 IMAGE / frame_count / AUDIO
  2 RIFE VFI        图像序列插帧（multiplier 2 或 3）
  3 VHS_VideoCombine 合回 mp4，音频从 1 的第 3 路直连

两条硬约束（都是踩过的坑）：
  * **输出帧率 = 源帧率 × 倍率**。写死 24 时 30fps 素材会变成慢放，而画面上
    完全看不出来，只有对着时长量才发现。
  * **音轨不能重新编码**：RIFE 只吐图像序列；音频由 LoadVideo 的 AUDIO 输出直接
    接进 VideoCombine，避免「插完帧没声音」和音画错位。

产物与任务记录复用 tasks：提交进去就是一个普通任务，队列 / 取消 / 任务中心 /
输出落 assets/output 全都跟生成任务一致，不为一条工具单开一套。
"""
from __future__ import annotations

import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

from . import comfy, media, media_tools, tasks

MULTIPLIERS = (2, 3)
# 探不到源帧率时的兜底：H3 出片就是 24，这是本项目绝大多数素材的帧率
DEFAULT_FPS = 24.0
# RIFE 节点包（ComfyUI-Frame-Interpolation）的节点名与模型候选优先级
RIFE_NODE = "RIFE VFI"
RIFE_PREFERRED = ("rife49.pth", "rife47.pth", "rife426.pth")


class InterpolateError(ValueError):
    """插帧请求本身有问题（素材找不到 / 倍率不合法 / 节点没装）。"""


def source_path(video: str) -> Path:
    """把画布上的视频引用解析成本机文件；解析不到就明确报错。"""
    raw = str(video or "").strip()
    if not raw:
        raise InterpolateError("缺少输入视频")
    path = media.resolve_local_media(raw) or media.resolve_asset_url(raw)
    if not path or not Path(path).is_file():
        raise InterpolateError("找不到这个视频（素材可能已被清理，重新上传一次）")
    return Path(path)


def rife_ckpt() -> str:
    """当前执行端实际装着的 RIFE 模型名。

    各家装的是 rife47 / rife49 / rife426 不同版本，写死 rife49.pth 在别人机器上
    会直接 Value not in list。节点都没有时给可行动的报错。
    """
    try:
        info = comfy.object_info() or {}
    except comfy.ComfyError as exc:
        raise InterpolateError(f"连不上 ComfyUI，插帧要用本机执行端：{exc}") from exc
    node = info.get(RIFE_NODE)
    if not isinstance(node, dict):
        raise InterpolateError(
            "本机 ComfyUI 没装 ComfyUI-Frame-Interpolation（RIFE VFI 节点），"
            "装上并重启 ComfyUI 后再试")
    spec = ((node.get("input") or {}).get("required") or {}).get("ckpt_name") or []
    options = [str(item) for item in (spec[0] if spec and isinstance(spec[0], list) else [])]
    if not options:
        raise InterpolateError("RIFE 节点没有可用的模型文件，去它的 ckpts 目录放一个 rife49.pth")
    for name in RIFE_PREFERRED:
        if name in options:
            return name
    return options[0]


def build_workflow(comfy_name: str, multiplier: int, source_fps: float,
                   ckpt: str = "rife49.pth") -> dict:
    """三段固定图。参数全部显式写死，模板文件被替换/加节点都不会影响这里。"""
    try:
        factor = int(multiplier)
    except (TypeError, ValueError) as exc:
        raise InterpolateError("插帧倍率只支持 2× 或 3×") from exc
    if factor not in MULTIPLIERS:
        raise InterpolateError("插帧倍率只支持 2× 或 3×")
    fps = float(source_fps) if float(source_fps or 0) > 0 else DEFAULT_FPS
    out_fps = round(fps * factor, 3)
    stem = Path(str(comfy_name or "input.mp4")).stem[:40] or "input"
    return {
        "1": {"class_type": "VHS_LoadVideo", "inputs": {
            "video": str(comfy_name), "force_rate": 0.0,
            "custom_width": 0, "custom_height": 0, "frame_load_cap": 0,
            "skip_first_frames": 0, "select_every_nth": 1}},
        "2": {"class_type": RIFE_NODE, "inputs": {
            "ckpt_name": str(ckpt or "rife49.pth"),
            "frames": ["1", 0],
            "clear_cache_after_n_frames": 10,
            "multiplier": factor,
            "fast_mode": True,
            "ensemble": True,
            "scale_factor": 1.0,
            "dtype": "float32",
            "torch_compile": False,
            "batch_size": 1}},
        "3": {"class_type": "VHS_VideoCombine", "inputs": {
            "images": ["2", 0],
            # 第 3 路是 LoadVideo 的 AUDIO：不接这里，插完帧的片子就没声音了
            "audio": ["1", 2],
            "frame_rate": out_fps,
            "loop_count": 0,
            "filename_prefix": f"rife/{stem}",
            "format": "video/h264-mp4",
            "pix_fmt": "yuv420p",
            "crf": 19,
            "save_metadata": True,
            "pingpong": False,
            "save_output": True}},
    }


def submit(video: str, multiplier: int = 2, *, snapshot: Optional[dict] = None) -> dict:
    """上传素材 + 组图 + 入队，返回任务号与帧率账（前端用于提示）。

    无音轨的素材要先补一条静音轨：`VHS_LoadVideo` 内部一定要抽 AUDIO 输出，
    源文件没有音轨时它在 ffmpeg 那层就失败，前端只会看到一大段 ffmpeg 日志。
    补轨只 copy 画面流，不掉画质；补完上传完就删临时文件。
    """
    path = source_path(video)
    factor = int(multiplier)
    if factor not in MULTIPLIERS:
        raise InterpolateError("插帧倍率只支持 2× 或 3×")
    source_fps = media_tools.probe_fps(path)
    silent_added = False
    tmp: Optional[Path] = None
    try:
        send = path
        if not media_tools.has_audio(path):
            fd, raw_tmp = tempfile.mkstemp(suffix=path.suffix or ".mp4", prefix="interp_")
            os.close(fd)
            fixed = media_tools.add_silent_audio(path, raw_tmp)
            if not fixed:
                raise InterpolateError("这个视频没有音轨，补静音轨也失败了，换一个素材试试")
            tmp, send, silent_added = fixed, fixed, True
        name = f"interp_{int(time.time())}_{uuid.uuid4().hex[:6]}{path.suffix or '.mp4'}"
        uploaded = comfy.upload_path(name, send, media.content_type_for(send))
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    workflow = build_workflow(uploaded, factor, source_fps, ckpt=rife_ckpt())
    task = tasks.submit({
        "type": "tool",
        "model_id": "video-rife",
        "workflow_json": workflow,
        "params": {},
        "prompt": "",
        "snapshot": snapshot if isinstance(snapshot, dict) else {},
    })
    fps = source_fps if source_fps > 0 else DEFAULT_FPS
    width, height = media_tools.probe_size(path)
    return {"task_id": task.get("task_id") or task.get("id"),
            "multiplier": factor, "source_fps": round(fps, 3),
            "output_fps": round(fps * factor, 3),
            "width": width, "height": height,
            "guessed_fps": source_fps <= 0,
            "silent_added": silent_added}
