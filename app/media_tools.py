# -*- coding: utf-8 -*-
"""本地媒体工具：视频截帧 / 音频裁剪（ffmpeg）。

裁剪图片不在这里做：浏览器已经能解码画面，前端 canvas 烘焙后走 `/api/upload`，
既省一次往返，也避免「前端 Math.round / 后端 int」两套取整规则造成 1px 漂移。
视频不同——浏览器编码不了，只能落到 ffmpeg。音频同理：WebAudio 能解能播，
但重新编码回文件只能靠 ffmpeg，而裁剪本来就该是「原样搬采样」而不是重编码。

依赖口径与 `app/media.py` 一致：系统 PATH 里的 ffmpeg / ffprobe，找不到就返回
None，由路由回 501 并在页面上明确提示，不静默降级。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from . import diag

# 尾帧：精确 seek 到 duration 常常输出 0 字节（末帧不可解码），逐步往回收
TAIL_EPSILONS = (0.05, 0.1, 0.2, 0.5, 1.0)
MIN_PNG_BYTES = 64


def ffmpeg_exe() -> Optional[str]:
    return shutil.which("ffmpeg")


def ffprobe_exe() -> Optional[str]:
    return shutil.which("ffprobe")


def _run(cmd: list[str], timeout: float = 60.0):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        diag.note("media_tools.run", exc, cmd[0] if cmd else "")
        return None


def probe_duration(path: Path | str) -> float:
    """秒。优先 ffprobe，没有就从 `ffmpeg -i` 的 stderr 里抓 Duration。"""
    probe = ffprobe_exe()
    if probe:
        proc = _run([probe, "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=nw=1:nk=1", str(path)], 15)
        if proc is not None and proc.returncode == 0:
            try:
                text = (proc.stdout or b"").decode("utf-8", "ignore").strip()
                if text and text.upper() != "N/A":
                    return max(0.0, float(text))
            except ValueError:
                pass
    ff = ffmpeg_exe()
    if not ff:
        return 0.0
    proc = _run([ff, "-hide_banner", "-i", str(path)], 20)
    if proc is None:
        return 0.0
    text = (proc.stderr or b"").decode("utf-8", "ignore")
    hit = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not hit:
        return 0.0
    hours, minutes, secs = hit.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(secs)


def probe_size(path: Path | str) -> tuple[int, int]:
    probe = ffprobe_exe()
    if not probe:
        return 0, 0
    proc = _run([probe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(path)], 15)
    if proc is None or proc.returncode != 0:
        return 0, 0
    text = (proc.stdout or b"").decode("utf-8", "ignore").strip().splitlines()
    if not text:
        return 0, 0
    parts = text[0].strip().split("x")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return 0, 0
    return int(parts[0]), int(parts[1])


def probe_fps(path: Path | str) -> float:
    """视频平均帧率（avg_frame_rate）。探不到返回 0——调用方自己决定兜底值。

    插帧必须按源帧率算输出帧率：写死 24 会让 30fps 素材变成慢放，且这种错
    在成片里看不出来（画面正常、音画错位），只有对着时长量才发现。
    """
    probe = ffprobe_exe()
    if not probe:
        return 0.0
    proc = _run([probe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=avg_frame_rate",
                 "-of", "default=nw=1:nk=1", str(path)], 15)
    if proc is None or proc.returncode != 0:
        return 0.0
    lines = (proc.stdout or b"").decode("utf-8", "ignore").strip().splitlines()
    if not lines:
        return 0.0
    num, _, den = lines[0].strip().partition("/")
    try:
        value = float(num) / float(den or 1)
    except ValueError:
        return 0.0
    return value if 0.0 < value <= 240.0 else 0.0


def has_audio(path: Path | str) -> bool:
    """有没有音轨。

    插帧链路里 VHS_LoadVideo 必须抽一条音轨出来（哪怕不接给 VideoCombine），
    没有音轨时它会在 ffmpeg 那一层失败，报错是一大段启动日志，用户看不懂。
    所以提交前先问一句，没有就补一条静音的。
    """
    probe = ffprobe_exe()
    if not probe:
        return False
    proc = _run([probe, "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=codec_type",
                 "-of", "default=nw=1:nk=1", str(path)], 15)
    if proc is None or proc.returncode != 0:
        return False
    return b"audio" in (proc.stdout or b"")


def add_silent_audio(source: Path | str, out: Path | str) -> Optional[Path]:
    """给无音轨视频补一条静音 AAC，画面流直接 copy（不重编码、不掉画质）。

    输出帧的长度跟着 -shortest 走，即与原视频等长；音频采样率 48k 立体声是
    AAC 的通用档，AAC 不接受 32000 以下的某些组合。
    """
    ff = ffmpeg_exe()
    if not ff:
        return None
    out = Path(out)
    proc = _run([ff, "-hide_banner", "-loglevel", "error", "-y",
                 "-i", str(source),
                 "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                 "-shortest", "-c:v", "copy", "-c:a", "aac", "-b:a", "96k",
                 str(out)], 180)
    if proc is None or proc.returncode != 0:
        return None
    try:
        return out if out.is_file() and out.stat().st_size > 0 else None
    except OSError:
        return None


def _grab(ff: str, source: Path, out: Path, seek: Optional[float]) -> bool:
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y"]
    if seek is not None:
        cmd += ["-ss", f"{max(0.0, float(seek)):.3f}"]
    cmd += ["-i", str(source), "-frames:v", "1", "-an", str(out)]
    proc = _run(cmd, 90)
    if proc is None or proc.returncode != 0:
        return False
    try:
        return out.is_file() and out.stat().st_size >= MIN_PNG_BYTES
    except OSError:
        return False


def extract_frame(source: Path, at: str = "first", seconds: float = 0.0) -> Optional[Path]:
    """抽一帧存成临时 PNG（调用方负责搬进 assets 并删除）。

    at: first | last | time
    - 首帧：不 seek，直接取第一帧；
    - 指定时间：输入侧 `-ss`（快）；
    - 尾帧：duration - 0/0.05/… 依次尝试，再退到 `-sseof`（imageio-ffmpeg 上
      `-sseof` 会「退出 0 但输出空」，所以不能当主路径）。
    """
    ff = ffmpeg_exe()
    if not ff or not Path(source).is_file():
        return None
    fd, raw = tempfile.mkstemp(prefix="libtv_frame_", suffix=".png")
    os.close(fd)
    out = Path(raw)

    def done() -> Path:
        return out

    def fail() -> None:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass

    if at == "last":
        duration = probe_duration(source)
        for eps in TAIL_EPSILONS:
            if duration > eps and _grab(ff, source, out, duration - eps):
                return done()
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
               "-sseof", "-0.10", "-i", str(source), "-frames:v", "1",
               "-update", "1", "-an", str(out)]
        proc = _run(cmd, 90)
        if proc is not None and proc.returncode == 0 and out.is_file() \
                and out.stat().st_size >= MIN_PNG_BYTES:
            return done()
        fail()
        return None

    if at == "time":
        seek = max(0.0, float(seconds or 0))
        if _grab(ff, source, out, seek):
            return done()
        # 精确 seek 落在关键帧之后太靠前时，退一帧再试
        if seek > 0.12 and _grab(ff, source, out, seek - 0.12):
            return done()
        fail()
        return None

    if _grab(ff, source, out, None) or _grab(ff, source, out, 0.0):
        return done()
    fail()
    return None


MIN_WAV_BYTES = 512


def trim_audio(source: Path, start: float, end: float) -> Optional[Path]:
    """按秒裁一段音频，输出临时 WAV（调用方负责搬进 assets 并删掉临时文件）。

    三个容易踩的点：
    - `-ss` 放 `-i` 前（输入侧 seek）：音频不像视频要等关键帧，输入侧 seek 仍然
      精确到采样点，而且不用把前面几十秒解码一遍；
    - 时长用 `-t end-start`，不要用 `-to`：`-ss` 前置后 `-to` 仍按输入时间轴解释，
      两者混着写会得到「从 0 开始、长度 = end」的多余前奏（听感上像裁错位置）；
    - 出 16bit PCM WAV，不重编码、不指定 -ar/-ac：源是 48k 就还是 48k、源是单声道
      就还是单声道。后面要么当 H3 驱动音、要么进合成台，ffmpeg 自己会重采样，
      在这里强行统一采样率只会白丢一次精度。
    """
    ff = ffmpeg_exe()
    if not ff or not Path(source).is_file():
        return None
    start = max(0.0, float(start or 0))
    end = float(end or 0)
    span = end - start
    if span <= 0.05:
        return None
    fd, raw = tempfile.mkstemp(prefix="libtv_trim_", suffix=".wav")
    os.close(fd)
    out = Path(raw)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-i", str(source),
           "-t", f"{span:.3f}", "-vn", "-c:a", "pcm_s16le", str(out)]
    proc = _run(cmd, 180)
    if proc is None or proc.returncode != 0:
        diag.note("media_tools.trim_audio",
                  (proc.stderr or b"").decode("utf-8", "ignore")[-500:] if proc else "no ffmpeg",
                  Path(source).name)
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    try:
        if out.is_file() and out.stat().st_size >= MIN_WAV_BYTES:
            return out
    except OSError:
        pass
    try:
        out.unlink(missing_ok=True)
    except OSError:
        pass
    return None
