# -*- coding: utf-8 -*-
"""媒体路由：素材访问（含 Range）、ComfyUI 风格 /api/view、缩略图、尺寸、上传。

单独成模块，让 main.py 只做编排（include_router 一行）。
三类 URL：
  /assets/input|output/<rel>         本地素材库
  /api/view?filename=&type=&subfolder=  ComfyUI 风格（老画布大量使用；只读本地盘）
"""
from __future__ import annotations

import mimetypes
import os
import re
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse

from . import app_exec, audio_segment, comfy, config, diag, media, media_tools

router = APIRouter()


def _range_response(path: Path, request: Request,
                    content_type: Optional[str] = None) -> Response:
    """支持 Range 的流式返回：视频拖动进度条靠它，别整读进内存。"""
    ctype = content_type or media.content_type_for(path)
    size = path.stat().st_size
    range_header = request.headers.get("range") or ""
    match = re.match(r"bytes=(\d*)-(\d*)$", range_header.strip())
    if not match:
        return FileResponse(path, media_type=ctype, headers={"Accept-Ranges": "bytes"})
    start_raw, end_raw = match.groups()
    if start_raw:
        start = int(start_raw)
        end = int(end_raw) if end_raw else size - 1
    else:
        # bytes=-N：最后 N 字节
        length = int(end_raw or 0)
        start = max(0, size - length)
        end = size - 1
    start = max(0, min(start, size - 1))
    end = max(start, min(end, size - 1))
    length = end - start + 1

    def iterate():
        with open(path, "rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        "Content-Range": f"bytes {start}-{end}/{size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
    }
    return StreamingResponse(iterate(), status_code=206, media_type=ctype, headers=headers)


@router.get("/assets/{kind}/{name:path}")
async def serve_asset(kind: str, name: str, request: Request):
    path = media.resolve_asset_url(f"/assets/{kind}/{name}")
    if not path:
        raise HTTPException(status_code=404, detail="素材不存在")
    return _range_response(path, request)


@router.get("/api/view")
async def api_view(filename: str, type: str = "input", subfolder: str = "",
                   request: Request = None):
    """先查 assets/，再查本机 ComfyUI 的 input/output（只读）。"""
    filename = os.path.basename(str(filename or "").replace("\\", "/"))
    if not filename:
        raise HTTPException(status_code=400, detail="缺少 filename")
    file_type = "output" if type == "output" else "input"
    local = media.resolve_comfy_local(filename, file_type, subfolder)
    if not local:
        raise HTTPException(status_code=404, detail="素材不存在")
    if request:
        return _range_response(local, request)
    return FileResponse(local, media_type=media.content_type_for(local))


@router.get("/api/media-preview")
async def media_preview(url: str, w: int = 512):
    path = media.resolve_local_media(url)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    preview = media.preview_path(path, w)
    if not preview:
        raise HTTPException(status_code=415, detail="无法生成预览图（缺 ffmpeg 或格式不支持）")
    return FileResponse(preview, media_type="image/webp")


@router.get("/api/media-size")
async def media_size(url: str):
    path = media.resolve_local_media(url)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    width, height = media.image_size(path)
    if not width:
        raise HTTPException(status_code=415, detail="无法读取图片尺寸")
    return {"url": url, "width": width, "height": height}


@router.post("/api/media/frame")
def media_frame(payload: dict = Body(default={})):
    """视频截帧：ffmpeg 抽一帧落到 assets/input，返回与 /api/upload 同形的结果。

    只接受本地素材（/assets/... 或 /api/view?...）：远程 URL 不下载，避免落一份
    来源不明的文件。前端优先用 canvas 抓帧（零往返），这里兜底「浏览器解不了的
    编码 / 尾帧」这类情况；没有 ffmpeg 时明确回 501，不做假成功。
    """
    url = str((payload or {}).get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="缺少 url")
    at = str((payload or {}).get("at") or "first").strip().lower()
    if at not in {"first", "last", "time"}:
        raise HTTPException(status_code=400, detail="at 只能是 first / last / time")
    try:
        seconds = float((payload or {}).get("seconds") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="seconds 必须是数字")
    path = media.resolve_local_media(url)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail=f"素材不存在：{url}")
    if config.kind_of(path.name) != "video":
        raise HTTPException(status_code=400, detail="这个素材不是视频")
    if not media_tools.ffmpeg_exe():
        raise HTTPException(status_code=501,
                            detail="本机没有 ffmpeg，无法截帧（装 ffmpeg，或用浏览器抓帧）")
    frame = media_tools.extract_frame(path, at, seconds)
    if not frame:
        raise HTTPException(status_code=415,
                            detail="截帧失败：编码不支持，或这个时间点没有可解码画面")
    name = f"frame_{int(time.time())}_{uuid.uuid4().hex[:6]}.png"
    target = media.media_path_for_save(name, "input")
    try:
        os.replace(frame, target)
    except OSError:
        # 临时目录与资源库不在同一盘时 os.replace 会抛，退回 move（跨盘复制+删除）
        shutil.move(str(frame), str(target))
    width, height = media.image_size(target)
    comfy_ready = False
    if config.GENERATION_ENABLED:
        try:
            comfy.upload_path(name, target, media.content_type_for(target))
            comfy_ready = True
        except comfy.ComfyError as exc:
            diag.note("media.frame", exc, detail=name)
    try:
        size = target.stat().st_size
    except OSError:
        size = 0
    return {
        "url": media.output_url(name, "input"),
        "filename": name,
        "name": name,
        "kind": "image",
        "size": size,
        "width": width,
        "height": height,
        "comfy_ready": comfy_ready,
    }


@router.post("/api/media/audio-trim")
def media_audio_trim(payload: dict = Body(default={})):
    """音频裁剪：ffmpeg 按秒切一段，落 assets/input，返回与 /api/upload 同形的结果。

    为什么不放浏览器做：WebAudio 能解码能播放，但把裁好的采样**重新编码成文件**
    只有 ffmpeg 能做；而裁剪的正确做法恰恰是不重编码（pcm_s16le 搬比特），
    一旦走 encodeAudioBuffer 就是有损再压缩，母带这种素材经不起二次损耗。

    start / end 都在源文件时间轴上；end 超出时长会被夹到尾部而不是报错——
    用户拖手柄到最右端时不该因为「多了 3 毫秒」失败。
    """
    url = str((payload or {}).get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="缺少 url")
    try:
        start = float((payload or {}).get("start") or 0)
        end = float((payload or {}).get("end") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="start / end 必须是秒数")
    start = max(0.0, start)
    path = media.resolve_local_media(url)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail=f"素材不存在：{url}")
    if config.kind_of(path.name) != "audio":
        raise HTTPException(status_code=400, detail="这个素材不是音频")
    if not media_tools.ffmpeg_exe():
        raise HTTPException(status_code=501,
                            detail="本机没有 ffmpeg，无法裁剪音频（装 ffmpeg 后重试）")
    duration = media_tools.probe_duration(path)
    if duration > 0:
        end = min(end, duration)
    if end - start <= 0.05:
        raise HTTPException(status_code=400, detail="结束时间要晚于开始时间（至少 0.05 秒）")
    trimmed = media_tools.trim_audio(path, start, end)
    if not trimmed:
        raise HTTPException(status_code=415, detail="裁剪失败：这个音频解不开，或区间内没有采样")
    stem = os.path.splitext(path.stem)[0]
    # 文件名用毫秒整数：`_unique_name` 会把 "." 洗成 "_"，8.95 秒会变成 8_95，
    # 和「8 分 95 秒」看着像，用 8950ms-22620ms 不会有歧义
    name = _unique_name(
        f"{stem}_t{int(round(start * 1000))}ms-{int(round(end * 1000))}ms.wav")
    target = media.media_path_for_save(name, "input")
    try:
        os.replace(trimmed, target)
    except OSError:
        shutil.move(str(trimmed), str(target))
    comfy_ready = False
    if config.GENERATION_ENABLED:
        try:
            comfy.upload_path(name, target, media.content_type_for(target))
            comfy_ready = True
        except comfy.ComfyError as exc:
            diag.note("media.audio_trim", exc, detail=name)
    try:
        size = target.stat().st_size
    except OSError:
        size = 0
    return {
        "url": media.output_url(name, "input"),
        "filename": name,
        "name": f"{stem} {start:.2f}-{end:.2f}s.wav",
        "kind": "audio",
        "size": size,
        "duration": round(end - start, 3),
        "from": round(start, 3),
        "to": round(end, 3),
        "comfy_ready": comfy_ready,
    }


MAX_SPLIT_SEGMENTS = 60      # 一次最多切这么多段：再多就是参数错了，不是需求


def _audio_options(payload: dict) -> tuple[Path, dict]:
    """解析分段接口的公共参数（两个接口共用），返回 (磁盘路径, 分析参数)。

    参数越界一律夹到合法区间而不是报错：这是「推荐工具」，用户在滑块上
    手滑到 0.3 秒上限时给一句「长度要在 1-60 秒之间」不如直接按 1 秒算，
    推荐结果摆在那里，用户看一眼就知道不对。
    """
    url = str((payload or {}).get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="缺少 url")
    path = media.resolve_local_media(url)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail=f"素材不存在：{url}")
    if config.kind_of(path.name) != "audio":
        raise HTTPException(status_code=400, detail="这个素材不是音频")
    if not media_tools.ffmpeg_exe():
        raise HTTPException(status_code=501,
                            detail="本机没有 ffmpeg，无法分析音频（装 ffmpeg 后重试）")

    def num(key, default, lo, hi):
        try:
            value = float((payload or {}).get(key))
        except (TypeError, ValueError):
            return default
        if not value or value != value:          # 0 / NaN 都当没填
            return default
        return min(hi, max(lo, value))

    opts = {
        "max_sec": num("max_sec", audio_segment.DEFAULT_MAX_SEC, 1.0, 60.0),
        "min_silence": num("min_silence", audio_segment.MIN_SILENCE, 0.05, 2.0),
        "target_sec": num("target_sec", None, 1.0, 60.0),
        "noise_db": num("noise_db", None, -80.0, -5.0),
        # 指定段数：0 / 缺省 / 越界都当「自动推荐」。段数越界不夹紧——
        # 夹到 60 再报「60 段太碎」比直接按自动推荐更让人费解。
        "count": _count_of(payload),
    }
    return path, opts


def _count_of(payload: dict) -> int | None:
    """从请求里取「指定段数」。1..MAX_PLAN_COUNT 之外一律当没填（自动）。"""
    try:
        value = int(float((payload or {}).get("count")))
    except (TypeError, ValueError):
        return None
    if 1 <= value <= audio_segment.MAX_PLAN_COUNT:
        return value
    return None


@router.post("/api/media/audio-segment")
def media_audio_segment(payload: dict = Body(default={})):
    """分析音频并给出分段建议（不落盘）。

    一次返回三样东西：逐帧包络压出来的 `peaks`（前端画波形）、`silences`
    （每一处闭口的区间与宽度）、`segments`（推荐切法）。前端据此把切点画在
    波形上，让用户先看见「切在哪儿」再决定要不要生成——这是这个工具的核心，
    直接闷头切完再让人发现切错位置，返工成本比这里多一圈。
    """
    path, opts = _audio_options(payload)
    try:
        result = audio_segment.analyze(path, **opts)
    except ValueError as exc:
        # 指定段数不可行（塞不进上限 / 太碎）：说清「至少要几段」，别让用户猜
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=415,
                            detail="分析失败：这个音频解不开（换个格式，或用 ffmpeg 转一下）")
    result["url"] = str(payload.get("url") or "")
    return result


@router.post("/api/media/audio-split")
def media_audio_split(payload: dict = Body(default={})):
    """按分段方案真切，每段落一个 WAV，返回与 /api/upload 同形的文件列表。

    `segments` 可选：前端把用户拖过的切点回传，缺省就用服务端刚算出来的方案。
    回传时只认 start/end，其余字段（cut_kind / share）由服务端重算——
    浏览器里算出来的东西不该被当成落盘依据。
    """
    path, opts = _audio_options(payload)
    try:
        analysis = audio_segment.analyze(path, with_peaks=False, **opts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if analysis is None:
        raise HTTPException(status_code=415,
                            detail="分析失败：这个音频解不开（换个格式，或用 ffmpeg 转一下）")

    duration = float(analysis.get("duration") or 0)
    raw = payload.get("segments")
    if not isinstance(raw, list) or not raw:
        raw = analysis["segments"]
    if len(raw) > MAX_SPLIT_SEGMENTS:
        raise HTTPException(status_code=400,
                            detail=f"最多一次切 {MAX_SPLIT_SEGMENTS} 段，收到 {len(raw)} 段")

    base = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fa5]+", "_", path.stem)[:20] or "audio"
    files = []
    for idx, item in enumerate(raw):
        try:
            start = max(0.0, float((item or {}).get("start") or 0))
            end = float((item or {}).get("end") or 0)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"第 {idx + 1} 段的起止不是秒数")
        if duration > 0:
            end = min(end, duration)
        if end - start <= 0.05:
            raise HTTPException(status_code=400,
                                detail=f"第 {idx + 1} 段结束要晚于开始（至少 0.05 秒）")
        trimmed = media_tools.trim_audio(path, start, end)
        if not trimmed:
            raise HTTPException(status_code=415,
                                detail=f"第 {idx + 1} 段切不出来：区间内没有可解码采样")
        # 名字里带序号和毫秒区间：素材卡一片 `xxx_p01 / p02` 时，
        # 光看名字就知道谁在前谁在后，不用点开听
        name = _unique_name(f"{base}_p{idx + 1:02d}_"
                            f"{int(round(start * 1000))}-{int(round(end * 1000))}ms.wav")
        target = media.media_path_for_save(name, "input")
        try:
            os.replace(trimmed, target)
        except OSError:
            shutil.move(str(trimmed), str(target))
        comfy_ready = False
        if config.GENERATION_ENABLED:
            try:
                comfy.upload_path(name, target, media.content_type_for(target))
                comfy_ready = True
            except comfy.ComfyError as exc:
                diag.note("media.audio_split", exc, detail=name)
        try:
            size = target.stat().st_size
        except OSError:
            size = 0
        files.append({
            "url": media.output_url(name, "input"),
            "filename": name,
            "name": f"{base} 第{idx + 1}段 {start:.2f}-{end:.2f}s.wav",
            "kind": "audio",
            "size": size,
            "duration": round(end - start, 3),
            "from": round(start, 3),
            "to": round(end, 3),
            "index": idx + 1,
            "comfy_ready": comfy_ready,
        })

    return {"files": files, "count": len(files),
            "plan": {"mode": analysis.get("mode"), "count": analysis.get("count"),
                     "max_sec": analysis.get("max_sec"),
                     "target_sec": analysis.get("target_sec"),
                     "notes": analysis.get("notes") or [],
                     "threshold_db": analysis.get("threshold_db")}}


def _unique_name(filename: str) -> str:
    stem, ext = os.path.splitext(os.path.basename(str(filename or "upload")))
    stem = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fa5]+", "_", stem)[:40] or "upload"
    return f"{stem}_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext.lower()}"


UPLOAD_CHUNK = 1024 * 1024


async def _save_upload(item: UploadFile, target: Path) -> int:
    """分块落盘，边写边计数：不把整个文件读进内存（R8）。

    超限先删掉半成品再抛 413，别留下半个文件占磁盘。
    """
    size = 0
    try:
        with open(target, "wb") as handle:
            while True:
                chunk = await item.read(UPLOAD_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > config.UPLOAD_MAX_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"{item.filename or '文件'} 超过上传大小限制",
                    )
                handle.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return size


def _comfy_name_of(url: str, path: Path) -> str:
    """画布素材在 ComfyUI 侧该用的文件名。

    /api/view?filename=<真实名> 用 URL 里的名字（老画布就是这么存的）；
    /assets/... 用磁盘文件名。两者都不能用 URL 末段：/api/view 的末段是 "view"。
    """
    raw = str(url or "")
    if raw.startswith("/api/view"):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query)
        name = os.path.basename(str((query.get("filename") or [""])[0]).replace("\\", "/"))
        if name:
            return name
    return path.name


@router.post("/api/upload/ensure")
def upload_ensure(payload: dict = Body(default={})):
    """把画布里的素材转投到 ComfyUI input（幂等），返回 ComfyUI 侧文件名。

    为什么需要：画布上的历史素材有两种 URL（/assets/... 与 /api/view?...）。
    后者以前被前端当成「ComfyUI 里已经有这个文件」直接写进 LoadImage，但 ComfyUI
    的 input 会被清理、画布也可能是从别处导入的——生成就报
    `LoadImage: Custom validation failed（Invalid image file）`，而这条素材明明
    在 assets/ 里好好的。这里用 HEAD /view 问 ComfyUI 自己该文件在不在它当前
    input 里：在就复用，不在就覆盖上传（ComfyUI 侧 overwrite=true，不会产生
    (1)(2) 副本）。**不能**扫本地候选目录判「同名 + 同大小」——ComfyUI Desktop
    把 input 重定向到 Comfy-Shared/input，别处残留同名文件会误判 reused 跳过上传。

    渠道（2026-11-28）：这一步发生在建任务之前，以前只能落到「ComfyUI 设置」里
    那条单机地址（没配过就退 `SIMPLE_COMFY_URL`）——渠道里明明配着云端，上传
    照样打 127.0.0.1，本机没开 ComfyUI 就报 WinError 10061，看着像「渠道没生效」。
    现在按 ``channel_id``（空 = 跟随全局）取候选执行端，逐台传一遍。
    """
    url = str((payload or {}).get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="缺少 url")
    if not config.GENERATION_ENABLED:
        raise HTTPException(status_code=400, detail="生成通道已关闭（SIMPLE_GENERATION_ENABLED=0）")
    path = media.resolve_local_media(url)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail=f"素材不存在：{url}")
    name = _comfy_name_of(url, path)
    size = path.stat().st_size
    # 复用判定必须问 ComfyUI 自己（HEAD /view），不能扫本地候选目录：
    # ComfyUI Desktop 把 input 重定向到 Comfy-Shared/input（--input-directory），
    # 而磁盘别处可能残留同名同大小文件（导入的旧画布、另一套安装）。扫那些候选
    # 目录命中残留就 reused、跳过上传，结果 ComfyUI 当前 input 里根本没有 →
    # LoadImage 校验失败 `Invalid image file: xxx.png`。
    # has_input 离线返回 False → 走真上传，让连接错误自然暴露，不会静默跳过。
    payload = payload or {}
    targets = app_exec.upload_targets_for_channel(
        str(payload.get("channel_id") or ""), str(payload.get("channel_node") or ""))
    with comfy.upload_multi_scope(targets):
        if comfy.has_input(name):
            return {"comfy_name": name, "name": name, "size": size, "reused": True}
        try:
            comfy_name = comfy.upload_path(name, path, media.content_type_for(path))
        except comfy.ComfyError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return {"comfy_name": comfy_name, "name": name, "size": size, "reused": False}


@router.post("/api/upload")
@router.post("/api/ai/upload")
async def upload(files: list[UploadFile] = File(default=[]),
                 file: Optional[UploadFile] = File(default=None),
                 channel_id: str = Form(default=""),
                 channel_node: str = Form(default="")):
    """上传落 assets/input，并转投一份到 ComfyUI input（生成任务要用 ComfyUI 侧文件名）。

    转投失败不算上传失败：文件已经落盘，comfy_ready=false 让前端知道「能存画布，
    但这张参考图暂时喂不进生成任务」。

    转投**按渠道走**（跟随全局默认渠道），不再用「ComfyUI 设置」里的单机地址：
    渠道里配着云端、本机又没开 ComfyUI 时，旧写法每次上传都白报一次 10061，
    comfy_ready 永远 false，看起来像上传失败。多端点时逐台传（幂等，同名覆盖）。
    """
    incoming = [item for item in (files or []) if item is not None]
    if file is not None:
        incoming.append(file)
    if not incoming:
        raise HTTPException(status_code=400, detail="没有收到文件")
    # 每个请求只解析一次渠道（同一批文件打同一组机器）；没有渠道/解析失败走
    # upload_targets_for_channel 自己的兜底，不在这里判空。画布钉了执行源时表单
    # 带 channel_id / channel_node（canvas-exec-source.js 注入），素材就只投那一台。
    try:
        targets = app_exec.upload_targets_for_channel(channel_id, channel_node)
    except Exception:  # noqa: BLE001 - 配置读不到就当没渠道，回落单机地址
        targets = []
    results = []
    for item in incoming:
        original = item.filename or "upload.bin"
        ext = os.path.splitext(original)[1].lower() or ".bin"
        if ext not in config.MEDIA_EXTS:
            ext = mimetypes.guess_extension(item.content_type or "") or ext
        local_name = _unique_name(f"{os.path.splitext(original)[0]}{ext}")
        target = media.media_path_for_save(local_name, "input")
        size = await _save_upload(item, target)
        if not size:
            target.unlink(missing_ok=True)
            continue
        comfy_name = local_name
        comfy_ready = False
        # 文档/文本只是给人看的附件，不进 ComfyUI input：转投大文件既慢又会
        # 在聊天框里产生无意义的失败日志（ComfyUI 不认 .pdf/.docx）。
        if config.GENERATION_ENABLED and config.kind_of(local_name) in ("image", "video", "audio"):
            try:
                with comfy.upload_multi_scope(targets or None):
                    comfy_name = comfy.upload_path(
                        local_name, target, media.content_type_for(target))
                comfy_ready = True
            except comfy.ComfyError as exc:
                diag.note("upload.comfy", exc, detail=local_name)
        results.append({
            "comfy_name": comfy_name,
            "name": original,
            "filename": local_name,
            "url": media.output_url(local_name, "input"),
            "kind": config.kind_of(local_name),
            "size": size,
            "comfy_ready": comfy_ready,
        })
    if not results:
        raise HTTPException(status_code=400, detail="上传内容为空")
    return {"files": results}
