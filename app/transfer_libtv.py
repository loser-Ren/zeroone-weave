# -*- coding: utf-8 -*-
"""libtv 云端导出的「画布 + 资源」包（第三种包布局）。

libtv 网页版「⋯ → 本地复刻」下载下来的是这样一份 zip：

  canvas.json               整份画布（节点里同时存本地 `/assets/...` 路径与外链）
  resources-manifest.json   {"canvas_id": ..., "resources": [{url, file, size}]}
  resources/<file>          资源文件，file 与 url 一一对应

本仓库自己的包是 `manifest.json + canvases/*.json + assets/`（见 transfer.py），
两者布局完全不同 —— 实测「过来人」1.4GB 的包按老逻辑解完 135 条，一条都没进库，
任务还报「已完成」（0 画布 0 失败）。所以单独认这一份布局：

  - URL 是 `/assets/...` 的：按原相对路径落盘，画布里的引用一字不改（与 R4 一致）
  - 只有外链的：落到 `assets/output/libtv_ext/<url 哈希>-<文件名>`，并把画布里的
    外链改写成新的本地路径 —— 否则画布要连 libtv 才显示得出图

画布落盘仍由 transfer 的 absorb 负责（归一化 / 新 id / 项目归属只有一份实现）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from typing import Any, Callable
from urllib.parse import unquote

from . import config

ROOT_CANVAS = "canvas.json"
RES_MANIFEST = "resources-manifest.json"
RES_DIR = "resources/"
# 外链资源统一落这里：和原站目录结构无关，靠 url 哈希避免同名覆盖
EXT_DIR = "output/libtv_ext"
CHUNK = 1024 * 1024


def looks_like(names: list[str] | set[str]) -> bool:
    """只认「根上有 canvas.json + resources-manifest.json」这一种。"""
    pool = set(names or [])
    return ROOT_CANVAS in pool and RES_MANIFEST in pool


def _safe_member(name: str) -> str | None:
    cleaned = str(name or "").replace("\\", "/").lstrip("/")
    if not cleaned or cleaned.endswith("/"):
        return None
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _safe_name(name: str) -> str:
    base = os.path.basename(str(name or "").replace("\\", "/"))
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", base).strip("._")
    return cleaned[:80] or "file"


def _hash(text: str) -> str:
    return hashlib.sha1(str(text).encode("utf-8")).hexdigest()[:12]


def _local_rel(url: str) -> str:
    """`/assets/...` → assets 目录下的相对路径；别的 URL 返回空串。"""
    raw = str(url or "").split("?", 1)[0]
    if not raw.startswith("/assets/"):
        return ""
    rel = unquote(raw[len("/assets/"):]).replace("\\", "/").strip("/")
    if not rel or ".." in rel.split("/") or not os.path.splitext(rel)[1]:
        return ""
    return rel


def plan(manifest: Any) -> tuple[dict[str, str], dict[str, str]]:
    """包内文件 → assets 相对路径；以及需要改写的外链 URL → 新本地 URL。"""
    files: dict[str, str] = {}
    rewrite: dict[str, str] = {}
    rows = manifest.get("resources") if isinstance(manifest, dict) else None
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        name = _safe_member(item.get("file") or "")
        if not url or not name or not name.startswith(RES_DIR):
            continue
        rel = _local_rel(url)
        if rel:
            files[name] = rel
            continue
        ext = os.path.splitext(name)[1].lower()[:8]
        rel = f"{EXT_DIR}/{_hash(url)}-{_safe_name(name)}"
        files[name] = rel
        rewrite[url] = "/assets/" + rel
    return files, rewrite


def _rewrite(node: Any, mapping: dict[str, str]) -> Any:
    """整份画布里的外链换成新的本地路径（nodes / logs / libtv.sourceUrl 都要换）。"""
    if isinstance(node, str):
        hit = mapping.get(node)
        return hit or node
    if isinstance(node, dict):
        return {key: _rewrite(value, mapping) for key, value in node.items()}
    if isinstance(node, list):
        return [_rewrite(value, mapping) for value in node]
    return node


def import_archive(archive, infos, state: dict, report: Callable[..., None],
                   absorb: Callable[[Any, str], None]) -> int:
    """把 libtv 包解开：资源落 assets/，画布交给 absorb。

    state 是 transfer 那份进度字典（assets / assets_skipped / processed / canvases），
    返回本次读到的资源条目数（给调用方做核对）。
    """
    try:
        manifest = json.loads(archive.read(RES_MANIFEST).decode("utf-8-sig"))
    except Exception:  # noqa: BLE001 - 清单坏掉不该拦住宿主画布，只是外链没得改写
        manifest = {}
    files, rewrite = plan(manifest)
    total = max(1, len(infos))
    touched = 0

    for info in infos:
        state["processed"] += 1
        name = _safe_member(info.filename)
        label = os.path.basename(name or info.filename or "")
        if name and name.startswith(RES_DIR):
            rel = files.get(name)
            if not rel:
                continue
            touched += 1
            _copy_asset(archive, info, rel, state)
        report(total, label)

    try:
        payload = json.loads(archive.read(ROOT_CANVAS).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        absorb(None, ROOT_CANVAS)
        return touched
    if rewrite:
        payload = _rewrite(payload, rewrite)
    absorb(payload, ROOT_CANVAS)
    report(total, ROOT_CANVAS)
    return touched


def _copy_asset(archive, info, rel: str, state: dict) -> None:
    size = int(getattr(info, "file_size", 0) or 0)
    target = config.ASSET_DIR / rel
    try:
        if target.is_file() and target.stat().st_size == size:
            state["assets_skipped"] += 1
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info, "r") as source, open(target, "wb") as sink:
            shutil.copyfileobj(source, sink, CHUNK)
        state["assets"] += 1
    except OSError:
        # 单个素材写失败不该让整包停下：画布照进，缺的那张图在画布上是空的
        state["assets_skipped"] += 1
