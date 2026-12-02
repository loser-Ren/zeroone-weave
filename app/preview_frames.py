# -*- coding: utf-8 -*-
"""生成过程预览帧：把 ComfyUI 采样途中的画面捞出来，落到 data/previews/gen。

为什么需要这一层：
  一条 H3 视频要跑几分钟，采样到第几步、画面长成什么样，用户全看不见——只有一条
  百分比。ComfyUI 其实在采样过程中就把 latent 解成小图往 `/ws` 推了（
  BinaryEventTypes.PREVIEW_IMAGE），只是没有 prompt_id 字段，得靠事件流的上下文
  认领（progress_hub 负责）。这里只管「一帧字节 → 一个文件」。

两种报文格式都得吃（按图片魔数定位，不猜版本）：
  * 老格式：uint32(BE) 事件类型 + PNG bytes
  * 新格式：uint32(BE) 事件类型 + 4 字节 mime 标记（'JPEG' / 'PNG '）+ 图片 bytes
  两种的图片本体都紧跟在 4~8 字节的头之后，找 `\\x89PNG` / `\\xff\\xd8\\xff` /
  `RIFF....WEBP` 就是本体起点。

工程约束：
  * 写盘一律 tmp + os.replace（R2）：前端随时可能在读同一个路径，不能读到半张图；
  * 节流：采样每步都可能推帧，同一条 prompt 最快 MIN_GAP 秒落一帧，否则磁盘被
    一张几十 KB 的图灌满（一小时能写几百 MB）；
  * 预览是**可丢的装饰**：任何异常都吞掉，绝不反向影响生成链路。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Optional

from . import config

# 落盘子目录：不跟 media.preview_path 的缩略图缓存混在一起（那是 {key}.webp）
SUBDIR = "gen"
# 同一条 prompt 的落盘间隔下限（秒）
MIN_GAP = 0.25
# 预览图不该超过这个体积；超了说明拿到的不是预览图（或解到头了），丢掉
MAX_BYTES = 4 * 1024 * 1024
# 图片魔数一定在前这么多字节里：两种报文头部合计最多 8 字节，留足冗余
_HEAD_BYTES = 96
_MAGICS = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"))

_LOCK = threading.Lock()
# prompt_id -> 上次落盘时间戳
_LAST: dict[str, float] = {}
# prompt_id -> {"seq": 递增帧号, "ext": 扩展名, "ts": 落盘时间}
_STATE: dict[str, dict] = {}


def root() -> Path:
    """预览帧目录（不存在就建）。"""
    target = Path(config.PREVIEW_DIR) / SUBDIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def strip_header(payload: bytes) -> Optional[tuple[bytes, str]]:
    """从 WS 二进制帧里切出图片本体，返回 (bytes, 扩展名)；不是图片返回 None。

    不按「前 4 字节事件类型 + 固定偏移」硬解：老版本发 PNG、新版本前面多 4 字节
    mime 标记，有的后端还会发 JPEG。找魔数最省事，也最能兼容。
    """
    if not payload or len(payload) < 16:
        return None
    head = payload[:_HEAD_BYTES]
    for magic, ext in _MAGICS:
        at = head.find(magic)
        if at >= 0:
            body = payload[at:]
            return (body, ext) if len(body) > 128 else None
    # WebP：RIFF????WEBP，两端都要对上才算
    at = head.find(b"RIFF")
    if at >= 0 and payload[at + 8:at + 12] == b"WEBP":
        body = payload[at:]
        return (body, "webp") if len(body) > 128 else None
    return None


def _target_of(prompt_id: str, ext: str) -> Path:
    return root() / f"{prompt_id}.{ext}"


def save(prompt_id: str, data: bytes, ext: str) -> bool:
    """落一帧（带节流）。返回 True 表示真的写了新文件。"""
    prompt_id = str(prompt_id or "")
    if not prompt_id or not data or len(data) > MAX_BYTES:
        return False
    now = time.time()
    with _LOCK:
        last = _LAST.get(prompt_id, 0.0)
        if now - last < MIN_GAP:
            return False
        _LAST[prompt_id] = now
    try:
        target = _target_of(prompt_id, ext)
        tmp = target.with_name(target.name + f".{os.getpid()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except Exception:  # noqa: BLE001 - 预览写不进去只是少一张图，不影响生成
        return False
    with _LOCK:
        state = _STATE.setdefault(prompt_id, {"seq": 0, "ext": ext, "ts": 0.0})
        state["seq"] = int(state.get("seq") or 0) + 1
        state["ext"] = ext
        state["ts"] = now
    # 扩展名从 png 变成 jpg 时，上一版的文件会变成读不到的孤儿，顺手清掉
    for other in ("png", "jpg", "webp"):
        if other != ext:
            try:
                _target_of(prompt_id, other).unlink()
            except OSError:
                pass
    return True


def state_of(prompt_id: str) -> Optional[dict]:
    """当前这条任务落到第几帧（前端拿它做缓存破坏的版本号）。"""
    with _LOCK:
        state = _STATE.get(str(prompt_id or ""))
        return dict(state) if state else None


def path_of(prompt_id: str) -> Optional[Path]:
    """已落盘的预览图路径；没有就 None。"""
    state = state_of(prompt_id)
    if not state:
        return None
    target = _target_of(str(prompt_id), str(state.get("ext") or "png"))
    return target if target.is_file() else None


def drop(prompt_id: str) -> None:
    """任务收尾后清掉内存记录与文件（TTL 过期时由 progress_hub 调）。"""
    prompt_id = str(prompt_id or "")
    with _LOCK:
        _STATE.pop(prompt_id, None)
        _LAST.pop(prompt_id, None)
    for ext in ("png", "jpg", "webp"):
        try:
            _target_of(prompt_id, ext).unlink()
        except OSError:
            pass


def fetch_view(base: str, headers: dict, item: dict, timeout: float = 3.0) -> Optional[bytes]:
    """把 `executed` 事件里那条 temp 预览图拉回来（PreviewImage 节点的输出）。

    采样预览走二进制帧，但工作流里挂了 PreviewImage 时，那张图只出现在
    `executed` 事件的 output.images 里（type=temp），得自己回 `/view` 取。
    """
    filename = str(item.get("filename") or "")
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    url = str(base or "").rstrip("/") + "/view"
    if not url.startswith(("http://", "https://")):
        return None
    try:
        import httpx

        with httpx.Client(timeout=timeout, headers=headers or None) as client:
            response = client.get(url, params={
                "filename": filename,
                "type": str(item.get("type") or "temp"),
                "subfolder": str(item.get("subfolder") or ""),
            })
        if response.status_code != 200 or not response.content:
            return None
        if len(response.content) > MAX_BYTES:
            return None
        return response.content
    except Exception:  # noqa: BLE001 - 拉不到就是少一帧，不上抛
        return None


def reset_for_tests() -> None:
    """清空内存表（测试用；文件由 data 目录负责回收）。"""
    with _LOCK:
        _STATE.clear()
        _LAST.clear()


def stats() -> dict:
    with _LOCK:
        return {"frames": len(_STATE), "dir": str(Path(config.PREVIEW_DIR) / SUBDIR)}
