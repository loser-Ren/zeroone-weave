# -*- coding: utf-8 -*-
"""资产索引库：连接、建表、行映射（schema v1）。

文件仍然是唯一真相：这里只存「用户决定收进库的那几条」的元数据
（类目 / 标签 / 提示词 / 收藏 / 回收站）。删库不会删文件；
但文件被手动删掉后，索引里的记录会在列表里标成「文件缺失」。

两条写入纪律：
  * 所有 SQL 走参数绑定；按列名写库走白名单（update_fields）。
  * 时间统一毫秒（前端 new Date(ms) 直接用）。
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from typing import Any, Iterable, Iterator, Optional

from . import config, diag

SCHEMA_VERSION = 1
LOCK = threading.RLock()
_INITIALIZED = False

_DDL = """
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'file',
    category TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'canvas',
    size INTEGER NOT NULL DEFAULT 0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    sha1 TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    favorite INTEGER NOT NULL DEFAULT 0,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS asset_tags (
    asset_id TEXT NOT NULL,
    tag TEXT NOT NULL,
    weight INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (asset_id, tag)
);

CREATE TABLE IF NOT EXISTS asset_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""

_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_assets_kind ON assets(kind);
CREATE INDEX IF NOT EXISTS idx_assets_source ON assets(source);
CREATE INDEX IF NOT EXISTS idx_assets_category ON assets(category);
CREATE INDEX IF NOT EXISTS idx_assets_deleted ON assets(deleted_at);
CREATE INDEX IF NOT EXISTS idx_assets_sha1 ON assets(sha1);
CREATE INDEX IF NOT EXISTS idx_asset_tags_tag ON asset_tags(tag);
"""

# update_fields 的白名单：调用方只能改这些列，避免任意键拼进 SQL
WRITABLE = {"name", "category", "prompt", "favorite", "meta", "source",
            "deleted_at", "duration_ms", "width", "height", "size"}


def now_ms() -> int:
    return int(time.time() * 1000)


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextlib.contextmanager
def session() -> Iterator[sqlite3.Connection]:
    """一条连接一个事务；正常退出提交，异常回滚，最后一定 close。

    不要用 `with connect() as conn`：sqlite3 的连接上下文只提交、不关闭，
    长时间跑会攒下一堆句柄。
    """
    conn = connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    global _INITIALIZED
    with LOCK:
        if _INITIALIZED:
            return
        with session() as conn:
            conn.executescript(_DDL)
            conn.executescript(_INDEX_DDL)
            conn.execute(
                "INSERT INTO asset_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(SCHEMA_VERSION),),
            )
        _INITIALIZED = True


def schema_version() -> int:
    init_db()
    with LOCK, session() as conn:
        row = conn.execute("SELECT value FROM asset_meta WHERE key = 'schema_version'").fetchone()
    try:
        return int(row["value"]) if row else 0
    except (TypeError, ValueError) as exc:
        diag.note("asset_db.schema_version", exc, str(row["value"] if row else ""))
        return 0


def _json(raw: Any, where: str) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError) as exc:
        diag.note(where, exc)
        return {}


def row_to_asset(row: sqlite3.Row) -> dict:
    tags = [tag for tag in str(row["tags"] or "").split(",") if tag]
    return {
        "id": row["id"],
        "url": row["url"],
        "path": row["path"],
        "kind": row["kind"],
        "category": row["category"] or "",
        "name": row["name"],
        "source": row["source"],
        "size": row["size"],
        "width": row["width"],
        "height": row["height"],
        "duration_ms": row["duration_ms"] or 0,
        "sha1": row["sha1"],
        "tags": tags,
        "prompt": row["prompt"] or "",
        "favorite": bool(row["favorite"]),
        "meta": _json(row["meta"], "asset_db.row_to_asset.meta"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"] or 0,
    }


def set_tags(conn: sqlite3.Connection, asset_id: str, tags: Iterable[str]) -> list[str]:
    """写标签：同时刷新 assets.tags（列表展示）与 asset_tags（层级筛选索引）。"""
    clean: list[str] = []
    seen: set[str] = set()
    for tag in tags or []:
        value = str(tag or "")[:64]
        if not value or value in seen:
            continue
        seen.add(value)
        clean.append(value)
    stamp = now_ms()
    conn.execute("DELETE FROM asset_tags WHERE asset_id = ?", (asset_id,))
    for tag in clean:
        conn.execute(
            "INSERT OR REPLACE INTO asset_tags(asset_id, tag, weight, created_at) VALUES(?,?,?,?)",
            (asset_id, tag, 1, stamp),
        )
    conn.execute("UPDATE assets SET tags = ?, updated_at = ? WHERE id = ?",
                 (",".join(clean), stamp, asset_id))
    return clean


def tags_of(conn: sqlite3.Connection, asset_id: str) -> list[str]:
    rows = conn.execute("SELECT tag FROM asset_tags WHERE asset_id = ? ORDER BY tag",
                        (asset_id,)).fetchall()
    return [row["tag"] for row in rows]


def update_fields(conn: sqlite3.Connection, asset_id: str, fields: dict[str, Any]) -> None:
    sets: list[str] = []
    params: list[Any] = []
    for key, value in (fields or {}).items():
        if key not in WRITABLE:
            continue
        if key == "meta" and not isinstance(value, str):
            value = json.dumps(value or {}, ensure_ascii=False)
        if key == "favorite":
            value = 1 if value else 0
        sets.append(f"{key} = ?")
        params.append(value)
    if not sets:
        return
    sets.append("updated_at = ?")
    params.extend([now_ms(), asset_id])
    conn.execute(f"UPDATE assets SET {', '.join(sets)} WHERE id = ?", params)


def counts_by(conn: sqlite3.Connection, column: str, include_deleted: bool = False) -> dict[str, int]:
    if column not in {"kind", "source", "category"}:
        raise ValueError(column)
    clause = "" if include_deleted else "WHERE COALESCE(deleted_at, 0) = 0"
    rows = conn.execute(
        f"SELECT COALESCE({column}, '') AS key, COUNT(*) AS n FROM assets {clause} GROUP BY key"
    ).fetchall()
    return {str(row["key"]): int(row["n"]) for row in rows}


def meta_get(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM asset_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO asset_meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def find(conn: sqlite3.Connection, sql: str, params: tuple) -> Optional[dict]:
    row = conn.execute(sql, params).fetchone()
    return row_to_asset(row) if row else None


def find_by_url(conn: sqlite3.Connection, url: str) -> Optional[dict]:
    return find(conn, "SELECT * FROM assets WHERE url = ?", (url,))


def find_by_sha1(conn: sqlite3.Connection, digest: str) -> Optional[dict]:
    if not digest:
        return None
    return find(
        conn,
        "SELECT * FROM assets WHERE sha1 = ? AND COALESCE(deleted_at, 0) = 0 "
        "ORDER BY created_at LIMIT 1",
        (digest,))
