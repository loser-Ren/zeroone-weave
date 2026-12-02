# -*- coding: utf-8 -*-
"""AI 运行日志：把「这一轮到底发生了什么」留下来，供面板排障。

为什么要有：批量跑 20 个镜头时，失败的那一个通常只在界面上闪一句 toast，
事后既不知道是哪个工具挂的，也不知道是模型没给参数还是画布拒绝了操作。

存储策略（R1 / R2）：
  * 只写 `data/agent_events.json`，不进版本库；
  * 环形缓冲，最多 500 条，老的自然淘汰——这是日志不是账本，不该无限长；
  * 写盘走 tmp + os.replace，中途断电不会留下半份 JSON。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from typing import Any

from . import config

FILE = config.DATA_DIR / "agent_events.json"
MAX_EVENTS = 500
MAX_TEXT = 400
LEVELS = ("info", "warn", "error")

_LOCK = threading.Lock()
_SEQ = [0]


def _read_unlocked() -> list[dict[str, Any]]:
    if not FILE.is_file():
        return []
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("events") if isinstance(data, dict) else data
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _write_unlocked(rows: list[dict[str, Any]]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"events": rows}, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(dir=str(FILE.parent), prefix=".events-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def record(level: str = "info", kind: str = "note", text: str = "",
           canvas_id: str = "", **extra: Any) -> dict[str, Any]:
    """追加一条事件。任何字段异常都吞掉——日志写失败不该把主流程弄挂。"""
    lv = level if level in LEVELS else "info"
    _SEQ[0] += 1
    row: dict[str, Any] = {
        "seq": _SEQ[0], "ts": int(time.time() * 1000), "level": lv,
        "kind": str(kind or "note")[:32], "text": str(text or "")[:MAX_TEXT],
        "canvas_id": str(canvas_id or "")[:64],
    }
    for key, value in (extra or {}).items():
        if value is None or value == "":
            continue
        name = str(key)[:24]
        if isinstance(value, (int, float, bool)):
            row[name] = value
        elif isinstance(value, str):
            row[name] = value[:MAX_TEXT]
        else:
            try:
                row[name] = json.dumps(value, ensure_ascii=False)[:MAX_TEXT]
            except (TypeError, ValueError):
                row[name] = str(value)[:MAX_TEXT]
    try:
        with _LOCK:
            rows = _read_unlocked()
            rows.append(row)
            _write_unlocked(rows[-MAX_EVENTS:])
    except OSError:
        pass
    return row


def list_events(canvas_id: str = "", level: str = "", limit: int = 100) -> dict[str, Any]:
    """最新的在前。`level` 传 error / warn 时只看该级别，方便只看失败。"""
    try:
        limit = max(1, min(500, int(limit or 100)))
    except (TypeError, ValueError):
        limit = 100
    with _LOCK:
        rows = _read_unlocked()
    if canvas_id:
        rows = [r for r in rows if str(r.get("canvas_id") or "") in ("", canvas_id)]
    if level in LEVELS:
        rows = [r for r in rows if r.get("level") == level]
    counts = {lv: 0 for lv in LEVELS}
    for row in rows:
        counts[row.get("level", "info")] = counts.get(row.get("level", "info"), 0) + 1
    return {"events": rows[-limit:][::-1], "counts": counts, "total": len(rows)}


def clear(canvas_id: str = "") -> int:
    with _LOCK:
        rows = _read_unlocked()
        if not canvas_id:
            _write_unlocked([])
            return len(rows)
        keep = [r for r in rows if str(r.get("canvas_id") or "") != canvas_id]
        _write_unlocked(keep)
        return len(rows) - len(keep)
