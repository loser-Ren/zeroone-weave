# -*- coding: utf-8 -*-
"""资产查询：组合筛选、分面（facets）、详情与「被哪张画布用到」。

库是人工维护的，量小，所以「引用关系」不做索引表、也不在保存画布时后台同步
（那属于自动同步，本版本刻意不做）。要显示引用时现扫画布 JSON：
几十张画布的量级，一次几十毫秒，换来没有第二份需要保持一致的数据。
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional

from . import asset_db, asset_taxonomy, canvas_store, config

MAX_PROMPT_PREVIEW = 240
SORTS = {
    "updated": "a.updated_at DESC",
    "created": "a.created_at DESC",
    "name": "a.name COLLATE NOCASE ASC",
    "size": "a.size DESC",
}

# 画布里算「素材」的地址：本地素材库与 ComfyUI 风格 /api/view（远程 URL 不入库）
_MEDIA_URL = re.compile(r"^/(?:assets/(?:input|output)/[^\s?#]+|api/view\?[^\s#]+)")
_SCHEME = re.compile(r"^https?://[^/]+", re.I)


def normalize_url(url: str) -> str:
    """去掉协议与主机，只留 `/assets/...` 或 `/api/view?...`。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        raw = _SCHEME.sub("", raw)
    return raw.split("#", 1)[0]


def collect_urls(value: Any) -> list[str]:
    """递归收集节点里出现的媒体 URL（去重、保序）。"""
    found: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, str):
            url = normalize_url(item)
            if _MEDIA_URL.match(url) and url not in found:
                found.append(url)
            return
        if isinstance(item, dict):
            for child in item.values():
                walk(child)
            return
        if isinstance(item, (list, tuple)):
            for child in item:
                walk(child)

    walk(value)
    return found


def iter_canvas_media(canvas_id: str = "") -> Iterator[tuple[dict, dict, str]]:
    """遍历画布里的素材引用：产出 (画布, 节点, url)。"""
    for canvas in canvas_store.iter_canvases(False):
        if canvas_id and str(canvas.get("id") or "") != canvas_id:
            continue
        for node in canvas.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            for url in collect_urls(node):
                yield canvas, node, url


def _urls_of(asset: dict) -> set[str]:
    """资产自己 + 别名。别名 = 入库时画布引用的那个地址（库外文件复制后 URL 会变）。"""
    urls = {normalize_url(asset.get("url") or "")}
    for alias in (asset.get("meta") or {}).get("aliases") or []:
        urls.add(normalize_url(alias))
    urls.discard("")
    return urls


def ref_counts() -> dict[str, int]:
    """url → 被几个画布节点引用。列表卡片上的角标用。"""
    counts: dict[str, int] = {}
    for _canvas, _node, url in iter_canvas_media():
        counts[url] = counts.get(url, 0) + 1
    return counts


def usage(asset: dict) -> list[dict]:
    """该资产被哪些画布节点引用（带画布标题与节点信息）。"""
    urls = _urls_of(asset)
    if not urls:
        return []
    rows: list[dict] = []
    for canvas, node, url in iter_canvas_media():
        if url not in urls:
            continue
        rows.append({
            "canvas_id": str(canvas.get("id") or ""),
            "canvas_title": canvas.get("title") or "未命名画布",
            "node_id": str(node.get("id") or ""),
            "node_type": str(node.get("type") or ""),
            "node_title": str(node.get("title") or node.get("name") or ""),
        })
    return rows


def _like(value: str) -> str:
    return f"%{value.strip()}%"


def _where(*, kind: str = "", source: str = "", category: str = "", model: str = "",
           query: str = "", has_prompt: Optional[bool] = None,
           favorite: Optional[bool] = None, include_deleted: bool = False,
           only_deleted: bool = False) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if only_deleted:
        # 回收站是「只看已删」的独立视图；混着正常资产显示会让人以为删失败了
        clauses.append("COALESCE(a.deleted_at, 0) != 0")
    elif not include_deleted:
        clauses.append("COALESCE(a.deleted_at, 0) = 0")
    if kind:
        clauses.append("a.kind = ?")
        params.append(kind)
    if source:
        clauses.append("a.source = ?")
        params.append(source)
    if category:
        clauses.append("a.category = ?")
        params.append(category)
    if model:
        # 「按模型筛」是生成物入库后的第一诉求：同一句提示词换个模型就是另一种结果
        clauses.append("json_extract(a.meta, '$.gen.model') = ?")
        params.append(model)
    if favorite is not None:
        clauses.append("COALESCE(a.favorite, 0) = ?")
        params.append(1 if favorite else 0)
    if has_prompt is not None:
        clauses.append("(COALESCE(a.prompt,'') != '') = ?")
        params.append(1 if has_prompt else 0)
    if query:
        like = _like(query)
        clauses.append("(a.name LIKE ? OR a.tags LIKE ? OR a.url LIKE ?"
                       " OR COALESCE(a.prompt,'') LIKE ?)")
        params.extend([like, like, like, like])
    return clauses, params


def _card(asset: dict, refs: int) -> dict:
    prompt = asset.get("prompt") or ""
    meta = asset.get("meta") or {}
    return {
        "id": asset["id"],
        "url": asset["url"],
        "kind": asset["kind"],
        "category": asset["category"],
        "name": asset["name"],
        "source": asset["source"],
        "size": asset["size"],
        "width": asset["width"],
        "height": asset["height"],
        "duration_ms": asset["duration_ms"],
        "tags": asset["tags"],
        "favorite": asset["favorite"],
        "prompt": prompt[:MAX_PROMPT_PREVIEW],
        "prompt_len": len(prompt),
        # 生成参数快照：卡片上就能看到模型/种子，不必先点详情
        "gen": meta.get("gen") or {},
        "refs": refs,
        "missing": not asset["path"] or not _exists(asset["path"]),
        "created_at": asset["created_at"],
        "updated_at": asset["updated_at"],
        "deleted_at": asset["deleted_at"],
    }


def _exists(path: str) -> bool:
    from pathlib import Path

    try:
        return Path(path).is_file()
    except OSError:
        return False


def list_assets(*, kind: str = "", query: str = "", source: str = "", category: str = "",
                model: str = "", tag: str = "", limit: int = 200, offset: int = 0,
                sort: str = "updated", has_prompt: Optional[bool] = None,
                favorite: Optional[bool] = None, include_deleted: bool = False,
                only_deleted: bool = False) -> dict:
    asset_db.init_db()
    clauses, params = _where(kind=kind, source=source, category=category, model=model,
                             query=query, has_prompt=has_prompt, favorite=favorite,
                             include_deleted=include_deleted, only_deleted=only_deleted)
    join = ""
    tag_value = asset_taxonomy.normalize_tag(tag)
    if tag_value:
        clause, tag_params = asset_taxonomy.sql_tag_clause(tag_value)
        join = "JOIN asset_tags t ON t.asset_id = a.id"
        clauses.append(clause)
        params.extend(tag_params)
    clause = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order = SORTS.get(sort, SORTS["updated"])
    limit = max(1, min(1000, int(limit or 200)))
    with asset_db.LOCK, asset_db.session() as conn:
        total = conn.execute(
            f"SELECT COUNT(DISTINCT a.id) AS n FROM assets a {join} {clause}", params
        ).fetchone()["n"]
        rows = conn.execute(
            f"SELECT DISTINCT a.* FROM assets a {join} {clause} ORDER BY {order} "
            "LIMIT ? OFFSET ?", (*params, limit, max(0, int(offset or 0)))
        ).fetchall()
    counts = ref_counts()
    cards = []
    for row in rows:
        asset = asset_db.row_to_asset(row)
        cards.append(_card(asset, sum(counts.get(url, 0) for url in _urls_of(asset))))
    return {"assets": cards, "total": int(total),
            "filters": {"kind": kind, "category": category, "tag": tag_value,
                        "source": source, "model": model, "q": query, "sort": sort}}


def facets() -> dict:
    """左栏与筛选条的计数：类目、标签树、类型、来源，一次给全。"""
    asset_db.init_db()
    with asset_db.LOCK, asset_db.session() as conn:
        kinds = asset_db.counts_by(conn, "kind")
        sources = asset_db.counts_by(conn, "source")
        categories = asset_db.counts_by(conn, "category")
        tag_rows = conn.execute("SELECT tag, COUNT(*) AS n FROM asset_tags GROUP BY tag").fetchall()
        prompt_rows = conn.execute(
            "SELECT kind, COUNT(*) AS n FROM assets WHERE COALESCE(prompt,'') != '' "
            "AND COALESCE(deleted_at,0) = 0 GROUP BY kind").fetchall()
        # 生成模型：从 meta.gen.model 聚合（老资产没有这一段，自然不进列表）
        model_rows = conn.execute(
            "SELECT json_extract(meta, '$.gen.model') AS model, COUNT(*) AS n FROM assets "
            "WHERE COALESCE(deleted_at,0) = 0 "
            "AND COALESCE(json_extract(meta, '$.gen.model'), '') != '' "
            "GROUP BY model ORDER BY n DESC, model").fetchall()
        trash = conn.execute(
            "SELECT COUNT(*) AS n FROM assets WHERE COALESCE(deleted_at,0) != 0").fetchone()["n"]
        size = conn.execute("SELECT COALESCE(SUM(size),0) AS s FROM assets "
                            "WHERE COALESCE(deleted_at,0) = 0").fetchone()["s"]
    known = {item["name"] for item in asset_taxonomy.CATEGORIES}
    category_rows = [{"name": item["name"], "hint": item["hint"], "kinds": item["kinds"],
                      "count": categories.get(item["name"], 0)}
                     for item in asset_taxonomy.CATEGORIES]
    for name, count in sorted(categories.items(), key=lambda pair: -pair[1]):
        if name in known or not name:
            continue
        category_rows.append({"name": name, "hint": "自定义类目", "kinds": [], "count": count})
    category_rows.append({"name": "", "hint": "还没归类", "kinds": [],
                          "count": categories.get("", 0)})
    return {
        "total": sum(kinds.values()),
        "size": int(size or 0),
        "trash": int(trash),
        "by_kind": kinds,
        "by_source": sources,
        "categories": category_rows,
        "tags": asset_taxonomy.tree((row["tag"], row["n"]) for row in tag_rows),
        "tag_count": len(tag_rows),
        "with_prompt": {row["kind"]: int(row["n"]) for row in prompt_rows},
        "models": [{"name": row["model"], "count": int(row["n"])} for row in model_rows],
    }


def detail(asset_id: str) -> dict:
    """详情：完整资产 + 被哪些画布节点引用（按画布分组）。"""
    asset_db.init_db()
    with asset_db.LOCK, asset_db.session() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if not row:
            raise KeyError(asset_id)
        asset = asset_db.row_to_asset(row)
        asset["tags"] = asset_db.tags_of(conn, asset_id) or asset["tags"]
    links = usage(asset)
    groups: list[dict] = []
    for link in links:
        group = next((item for item in groups if item["canvas_id"] == link["canvas_id"]), None)
        if not group:
            group = {"canvas_id": link["canvas_id"],
                     "canvas_title": link["canvas_title"], "nodes": []}
            groups.append(group)
        group["nodes"].append({"node_id": link["node_id"], "node_type": link["node_type"],
                               "node_title": link["node_title"]})
    asset["usage"] = links
    asset["used_by"] = groups
    asset["missing"] = not _exists(asset["path"])
    return {"asset": asset}


def stats() -> dict:
    facet = facets()
    canvases = canvas_store.list_canvases()
    return {
        "assets": facet["total"],
        "by_kind": facet["by_kind"],
        "by_source": facet["by_source"],
        "categories": {item["name"]: item["count"] for item in facet["categories"]
                       if item["name"] and item["count"]},
        "total_size": facet["size"],
        "trash": facet["trash"],
        "tags": facet["tag_count"],
        "canvases": len(canvases),
        "shots": sum(item.get("shots", 0) for item in canvases),
        "library": str(config.ASSET_DIR),
        "db": str(config.DB_PATH),
    }
