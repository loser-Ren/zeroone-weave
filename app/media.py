# -*- coding: utf-8 -*-
"""媒体文件解析、缩略图与尺寸读取。

画布里的媒体有三类 URL：
  /assets/input/<file>、/assets/output/<file>   本地资源库
  /api/view?filename=..&type=input|output       ComfyUI 输入/输出（旧画布大量使用）
  http(s)://...                                 远程（只做代理/缩略图，不落库）
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Optional

from . import config, diag

_PREVIEW_CACHE: dict[str, str] = {}


def _safe_name(name: str) -> str:
    return os.path.basename(str(name or "").replace("\\", "/"))


def _search_roots() -> list[Path]:
    return [config.INPUT_DIR, config.OUTPUT_DIR, *(Path(p) for p in config.LEGACY_ASSET_ROOTS)]


def resolve_asset_url(url: str) -> Optional[Path]:
    """把 /assets/<type>/<file> 映射到磁盘；本地优先，其次只读历史根目录。"""
    raw = str(url or "").strip().split("?", 1)[0].split("#", 1)[0]
    if not raw.startswith("/assets/"):
        return None
    rel = urllib.parse.unquote(raw[len("/assets/"):]).replace("\\", "/").strip("/")
    if not rel or ".." in rel.split("/"):
        return None
    kind, _, rest = rel.partition("/")
    if kind not in {"input", "output"} or not rest:
        return None
    primary = config.INPUT_DIR if kind == "input" else config.OUTPUT_DIR
    candidate = primary / rest
    if candidate.is_file():
        return candidate
    for root in config.LEGACY_ASSET_ROOTS:
        candidate = Path(root) / kind / rest
        if candidate.is_file():
            return candidate
    return None


def resolve_local_media(url: str) -> Optional[Path]:
    """解析 /assets/... 与 /api/view?...（本地落盘副本）为磁盘路径。"""
    path = resolve_asset_url(url)
    if path:
        return path
    raw = str(url or "").strip()
    if raw.startswith("/api/view"):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query)
        filename = _safe_name((query.get("filename") or [""])[0])
        file_type = (query.get("type") or ["input"])[0]
        subfolder = (query.get("subfolder") or [""])[0]
        return resolve_comfy_local(filename, file_type, subfolder)
    return None


def adopt_file(ref: str) -> str:
    """把「项目之外」的磁盘素材收编进 assets/input，返回库内引用。

    画布引用、上传接口返回的 URL、ComfyUI 文件名都能被 resolve_local_media 认出；
    但从桌面 / 剪贴板直接扔进来的绝对路径认不出（云端更不该去读本机任意路径）。
    这里复制一份再走既有链路：ComfyUI 能上传、外部厂商能收到链接、审计报文里
    也只留项目内路径。认不出来的原样返回，让上层照旧报错。
    """
    text = str(ref or "").strip()
    if not text or text.startswith(("http://", "https://")):
        return text
    try:
        if resolve_local_media(text):
            return text
    except OSError:
        return text
    candidate = Path(text).expanduser()
    if not candidate.is_file() or candidate.suffix.lower() not in config.MEDIA_EXTS:
        return text
    name = _adopted_name(candidate.suffix.lower())
    try:
        target = media_path_for_save(name, "input")
        shutil.copyfile(candidate, target)
    except OSError as exc:
        diag.note("media.adopt", exc, detail=text[:200])
        return text
    return output_url(target.name, "input")


def _adopted_name(suffix: str) -> str:
    """收编后的库内文件名：时间戳 + 自增序号，避开同秒同名覆盖。"""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = f"adopt_{stamp}"
    for index in range(1, 100):
        name = f"{base}_{index}{suffix}"
        if not (config.INPUT_DIR / name).exists():
            return name
    return f"{base}_{os.getpid()}{suffix}"


def resolve_comfy_local(filename: str, file_type: str = "input", subfolder: str = "") -> Optional[Path]:
    """在本地（资源库 / 历史根目录 / ComfyUI 安装目录）查找 ComfyUI 文件名。"""
    filename = _safe_name(filename)
    if not filename:
        return None
    file_type = "output" if file_type == "output" else "input"
    local_base = config.INPUT_DIR if file_type == "input" else config.OUTPUT_DIR
    roots = [local_base]
    for root in config.LEGACY_ASSET_ROOTS:
        roots.append(Path(root) / file_type)
    roots.extend(config.comfy_media_dirs(file_type))
    sub = str(subfolder or "").replace("\\", "/").strip("/")
    for base in roots:
        candidate = base / sub / filename if sub else base / filename
        try:
            if sub and base.resolve() not in candidate.resolve().parents:
                continue
        except OSError:
            continue
        if candidate.is_file():
            return candidate
    return None


def media_path_for_save(filename: str, kind: str = "output") -> Path:
    base = config.INPUT_DIR if kind == "input" else config.OUTPUT_DIR
    base.mkdir(parents=True, exist_ok=True)
    return base / _safe_name(filename)


def output_url(filename: str, kind: str = "output") -> str:
    return f"/assets/{kind}/{urllib.parse.quote(_safe_name(filename))}"


def content_type_for(path: Path | str) -> str:
    return config.MIME_TYPES.get(os.path.splitext(str(path))[1].lower(), "application/octet-stream")


def file_sha1(path: Path, limit: int = 64 * 1024 * 1024) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        remaining = limit
        while remaining > 0:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()


def image_size(path: Path | str) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return 0, 0


def duration_ms(path: Path | str) -> int:
    """音视频时长（毫秒）。没有 ffprobe 时返回 0，不阻断登记。"""
    probe = shutil.which("ffprobe")
    if not probe:
        return 0
    try:
        proc = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, timeout=15,
        )
        if proc.returncode != 0:
            return 0
        text = proc.stdout.decode("utf-8", "ignore").strip()
        return int(round(float(text) * 1000)) if text else 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        diag.note("media.duration_ms", exc, str(path))
        return 0


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg"))


def _video_poster(path: Path, width: int) -> Optional[Path]:
    if not _has_ffmpeg():
        return None
    fd, frame = tempfile.mkstemp(prefix="storyboard_frame_", suffix=".jpg")
    os.close(fd)
    try:
        cmd = [
            shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
            "-ss", "0.5", "-i", str(path), "-frames:v", "1",
            "-vf", f"scale='min({width},iw)':-2", frame,
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=60)
        if proc.returncode != 0 or not os.path.exists(frame) or os.path.getsize(frame) <= 0:
            return None
        return Path(frame)
    except Exception:
        return None
    finally:
        # 成功时文件会在保存后删除；失败时这里也删除
        if os.path.exists(frame) and not os.path.getsize(frame):
            try:
                os.remove(frame)
            except OSError:
                pass


def preview_path(source: Path, width: int) -> Optional[Path]:
    """返回 webp 缩略图路径（带磁盘缓存）。视频用 ffmpeg 抽首帧。"""
    width = max(64, min(2048, int(width or 512)))
    key = hashlib.sha1(f"{source}|{width}|{source.stat().st_mtime_ns}".encode("utf-8", "ignore")).hexdigest()
    target = config.PREVIEW_DIR / f"{key}.webp"
    if target.is_file():
        return target

    config.PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    kind = config.kind_of(source.name)
    if kind == "video":
        frame = _video_poster(source, width)
        if not frame:
            return None
        try:
            from PIL import Image, ImageOps

            with Image.open(frame) as image:
                img = ImageOps.exif_transpose(image).copy()
                img.thumbnail((width, width))
                img.convert("RGB").save(target, format="WEBP", quality=80, method=1)
            return target
        except Exception:
            return None
        finally:
            try:
                os.remove(frame)
            except OSError:
                pass

    if kind != "image":
        return None
    try:
        from PIL import Image, ImageOps

        with Image.open(source) as image:
            img = ImageOps.exif_transpose(image)
            img.thumbnail((width, width))
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                img.save(target, format="WEBP", quality=80, method=1)
            else:
                img.convert("RGB").save(target, format="WEBP", quality=80, method=1)
        return target
    except Exception:
        return None
