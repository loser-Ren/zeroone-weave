# -*- coding: utf-8 -*-
"""资产库门面：只收「用户显式保存」的素材。

本版本刻意不做目录扫描、不轮询 ComfyUI、不监听 inbox，也不在保存画布时后台同步关联。
入库只有两个入口：
  * 画布右键「保存到我的资产」→ POST /api/hooks/capture（一个节点一条）
  * 资产库页面「上传素材」→ 上传到 assets/input 后再 capture 一次
这样库里只留下人工挑过的素材，数量可控、每条都有分类/标签/提示词。

落盘语义：
  * 已在 assets/ 下的文件原地登记，不复制；
  * 库外文件（ComfyUI 输出目录、历史素材根）复制到 assets/output/_library/<年-月>/，
    因为那些目录随时会被清理，只存指针等于没存。
删除默认只进回收站；`purge=True` 才动文件，且被画布引用时要 `force=True`。
"""
from __future__ import annotations

import json
import os
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

from . import asset_db, asset_query, asset_taxonomy, config, diag, media

LOCK = asset_db.LOCK


def now_ms() -> int:
    return asset_db.now_ms()


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _url_of(path: Path) -> str:
    """/assets/input|output/<rel>。库外的文件没有对应 URL，返回空串。"""
    for kind, root in (("input", config.INPUT_DIR), ("output", config.OUTPUT_DIR)):
        if _inside(path, root):
            rel = path.resolve().relative_to(root.resolve()).as_posix()
            return f"/assets/{kind}/{urllib.parse.quote(rel, safe='/')}"
    return ""


def _store(src: Path, source: str) -> Path:
    """库外文件复制进 assets/output/_library/<年-月>/，同内容同名直接复用。"""
    if _inside(src, config.ASSET_DIR):
        return src
    target_dir = config.LIBRARY_DIR / time.strftime("%Y-%m")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / src.name
    if target.exists() and target.stat().st_size == src.stat().st_size:
        return target
    stem, suffix = os.path.splitext(src.name)
    index = 1
    while target.exists():
        target = target_dir / f"{stem}_{index}{suffix}"
        index += 1
    shutil.copy2(src, target)
    return target


# meta.gen 的白名单：只收「复现这一版」需要的标量/短字符串。
# 不收整个 workflow JSON（跑片快照里已有），也不收任意键（meta 不变成垃圾桶）。
_GEN_KEYS = ("kind", "model", "model_key", "engine", "workflow", "seed", "width", "height",
             "aspect_ratio", "megapixels", "duration", "steps", "count", "upscale", "refs")


def _clean_gen(raw: Any) -> dict:
    """生成参数快照：模型 / 尺寸 / 步数 / 种子等，写进 meta.gen。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _GEN_KEYS:
        value = raw.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool) or isinstance(value, (int, float)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = value.strip()[:200]
        elif isinstance(value, (list, tuple)):
            items = [str(item)[:120] for item in list(value)[:12] if item]
            if items:
                out[key] = items
    return out


def _merge_tags(conn, asset: dict, tags: Iterable[str]) -> list[str]:
    values = asset_taxonomy.normalize_tags(list(asset.get("tags") or []) + list(tags or []))
    return asset_db.set_tags(conn, asset["id"], values)


def capture(payload: dict) -> dict:
    """统一入库：一个文件 + 它是怎么来的，返回登记后的资产。

    去重按「同 URL」和「同 sha1」两种：重复保存不产生第二条记录，
    只把空着的提示词/分类/生成参数补上，并把这次用的 URL 记进别名（引用关系靠它对上）。
    `gen` 是生成参数快照（模型 / 尺寸 / 步数 / 种子 / 工作流），落在 meta.gen。
    """
    payload = payload or {}
    want_url = asset_query.normalize_url(payload.get("url") or "")
    raw_path = str(payload.get("path") or "").strip()
    src = Path(raw_path) if raw_path else media.resolve_local_media(want_url)
    if not src:
        raise ValueError("素材不在本机：只支持 /assets 下或本机 ComfyUI 目录里的文件")
    if not src.is_file():
        raise FileNotFoundError(str(src))

    source = str(payload.get("source") or "canvas").strip()[:24] or "canvas"
    name = str(payload.get("name") or src.name).strip()[:120] or src.name
    prompt = str(payload.get("prompt") or "")[:8000]
    tags = asset_taxonomy.normalize_tags(payload.get("tags") or [])
    gen = _clean_gen(payload.get("gen"))
    digest = media.file_sha1(src)

    with LOCK, asset_db.session() as conn:
        existing = asset_db.find_by_url(conn, want_url) if want_url else None
        existing = existing or asset_db.find_by_sha1(conn, digest)
        if existing:
            return _touch(conn, existing, prompt, tags, want_url, gen)
        stored = _store(src, source)
        url = _url_of(stored) or want_url or f"/assets/output/{urllib.parse.quote(stored.name)}"
        return _insert(conn, stored, url, source, name, prompt, tags, digest, want_url, gen)


def _touch(conn, asset: dict, prompt: str, tags: Iterable[str], alias: str,
           gen: dict) -> dict:
    """命中去重：只补空位，不覆盖人工编辑过的值。"""
    patch: dict[str, Any] = {}
    if prompt and not asset["prompt"]:
        patch["prompt"] = prompt
    meta = dict(asset.get("meta") or {})
    aliases = list(meta.get("aliases") or [])
    if alias and alias != asset["url"] and alias not in aliases:
        aliases.append(alias)
        meta["aliases"] = aliases
    # 生成参数同样只补空：第一次入库的那一版才是这条媒体的来源，后来的不推翻
    if gen and not meta.get("gen"):
        meta["gen"] = gen
    if meta != dict(asset.get("meta") or {}):
        patch["meta"] = meta
    if patch:
        asset_db.update_fields(conn, asset["id"], patch)
    if tags:
        _merge_tags(conn, asset, tags)
    row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset["id"],)).fetchone()
    return asset_db.row_to_asset(row)


def _insert(conn, path: Path, url: str, source: str, name: str, prompt: str,
            tags: Iterable[str], digest: str, alias: str, gen: dict) -> dict:
    kind = config.kind_of(path.name)
    width, height = media.image_size(path) if kind == "image" else (0, 0)
    duration = media.duration_ms(path) if kind in {"video", "audio"} else 0
    category = asset_taxonomy.valid_category(
        asset_taxonomy.guess_category(name, kind, prompt))
    asset_id = uuid.uuid4().hex[:16]
    stamp = now_ms()
    meta: dict[str, Any] = {"aliases": [alias] if alias and alias != url else []}
    if gen:
        meta["gen"] = gen
    conn.execute(
        """INSERT INTO assets(id,url,path,kind,category,name,source,size,width,height,
           duration_ms,sha1,tags,prompt,favorite,meta,created_at,updated_at,deleted_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,0)""",
        (asset_id, url, str(path), kind, category, name, source, path.stat().st_size,
         width, height, duration, digest, "", prompt,
         json.dumps(meta, ensure_ascii=False), stamp, stamp),
    )
    if tags:
        asset_db.set_tags(conn, asset_id, asset_taxonomy.normalize_tags(tags))
    row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    return asset_db.row_to_asset(row)


def count_assets() -> int:
    asset_db.init_db()
    with LOCK, asset_db.session() as conn:
        return int(conn.execute(
            "SELECT COUNT(*) AS n FROM assets WHERE COALESCE(deleted_at,0) = 0").fetchone()["n"])


def get_asset(asset_id: str) -> Optional[dict]:
    asset_db.init_db()
    with LOCK, asset_db.session() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    return asset_db.row_to_asset(row) if row else None


def update_asset(asset_id: str, *, name: Optional[str] = None, tags: Optional[Iterable[str]] = None,
                 category: Optional[str] = None, prompt: Optional[str] = None,
                 favorite: Optional[bool] = None) -> dict:
    asset_db.init_db()
    with LOCK, asset_db.session() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if not row:
            raise KeyError(asset_id)
        patch: dict[str, Any] = {}
        if name is not None:
            patch["name"] = str(name).strip()[:120] or str(row["name"])
        if category is not None:
            patch["category"] = asset_taxonomy.valid_category(category)
        if prompt is not None:
            patch["prompt"] = str(prompt)[:8000]
        if favorite is not None:
            patch["favorite"] = bool(favorite)
        if patch:
            asset_db.update_fields(conn, asset_id, patch)
        if tags is not None:
            asset_db.set_tags(conn, asset_id, asset_taxonomy.normalize_tags(tags))
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    return asset_db.row_to_asset(row)


def delete_asset(asset_id: str, force: bool = False, purge: bool = False) -> dict:
    """默认进回收站（软删）；`purge=True` 才删文件。"""
    asset = get_asset(asset_id)
    if not asset:
        raise KeyError(asset_id)
    if not purge:
        with LOCK, asset_db.session() as conn:
            asset_db.update_fields(conn, asset_id, {"deleted_at": now_ms()})
        return {"ok": True, "id": asset_id, "mode": "trash"}
    usage = asset_query.usage(asset)
    if usage and not force:
        raise PermissionError(json.dumps({"message": "资产仍被画布引用", "usage": usage},
                                         ensure_ascii=False))
    _purge_row(asset_id, asset)
    return {"ok": True, "id": asset_id, "mode": "purge", "usage": usage}


def _purge_row(asset_id: str, asset: dict) -> None:
    path = Path(asset.get("path") or "")
    # 只删 assets/ 下的文件：历史根目录与 ComfyUI 目录是别人的地盘，只删索引
    writable = _inside(path, config.INPUT_DIR) or _inside(path, config.OUTPUT_DIR)
    if writable and path.is_file():
        try:
            path.unlink()
        except OSError as exc:
            diag.note("assets.purge.unlink", exc, str(path))
    with LOCK, asset_db.session() as conn:
        conn.execute("DELETE FROM asset_tags WHERE asset_id = ?", (asset_id,))
        conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))


def restore_asset(asset_id: str) -> dict:
    with LOCK, asset_db.session() as conn:
        asset_db.update_fields(conn, asset_id, {"deleted_at": 0})
    return {"ok": True, "id": asset_id}


def batch(ids: Iterable[str], action: str = "trash", force: bool = False) -> dict:
    """批量：回收站 / 恢复 / 彻底删除。一次算引用，被引用的在 purge 时跳过。"""
    action = action if action in {"trash", "restore", "purge"} else "trash"
    out: dict[str, Any] = {"ok": True, "action": action, "requested": 0, "done": 0,
                           "freed": 0, "skipped": [], "missing": [], "trash": 0}
    for asset_id in list(ids or [])[:2000]:
        out["requested"] += 1
        asset = get_asset(asset_id)
        if not asset:
            out["missing"].append(asset_id)
            continue
        if action == "purge":
            usage = asset_query.usage(asset)
            if usage and not force:
                out["skipped"].append({"id": asset_id, "usage": usage})
                continue
            out["freed"] += int(asset.get("size") or 0)
            _purge_row(asset_id, asset)
        else:
            with LOCK, asset_db.session() as conn:
                asset_db.update_fields(conn, asset_id,
                                       {"deleted_at": now_ms() if action == "trash" else 0})
        out["done"] += 1
    out["trash"] = count_trash()
    return out


def count_trash() -> int:
    asset_db.init_db()
    with LOCK, asset_db.session() as conn:
        return int(conn.execute(
            "SELECT COUNT(*) AS n FROM assets WHERE COALESCE(deleted_at,0) != 0").fetchone()["n"])


def empty_trash(limit: int = 500) -> dict:
    """清空回收站：只删回收站里的，被画布引用的跳过并回报。"""
    asset_db.init_db()
    with LOCK, asset_db.session() as conn:
        rows = conn.execute(
            "SELECT id FROM assets WHERE COALESCE(deleted_at,0) != 0 "
            "ORDER BY deleted_at LIMIT ?", (max(1, min(2000, int(limit or 500))),)).fetchall()
    return batch([row["id"] for row in rows], "purge")
