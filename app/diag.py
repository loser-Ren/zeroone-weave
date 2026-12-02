# -*- coding: utf-8 -*-
"""降级记录：被吞掉的异常不该无声无息。

资产库到处是「拿不到就算了」的兜底（缩略图没有 ffmpeg、溯源读不到工作流、
历史素材指向已删除的画布……）。这些失败**不该阻断主流程**，但也不能消失——
否则出问题时只能靠猜。统一记到这里，`GET /api/status` 会带最近 20 条。
"""
from __future__ import annotations

import collections
import threading
import time
from typing import Optional

MAX_ITEMS = 200
_LOCK = threading.Lock()
_ITEMS: collections.deque = collections.deque(maxlen=MAX_ITEMS)


def note(where: str, exc: Optional[BaseException] = None, detail: str = "") -> None:
    """记一条降级。任何异常都不许从记录器里抛出去。"""
    entry = {
        "at": time.time(),
        "where": str(where)[:80],
        "error": f"{type(exc).__name__}: {exc}"[:300] if exc is not None else "",
        "detail": str(detail)[:200],
    }
    with _LOCK:
        _ITEMS.append(entry)


def recent(limit: int = 20) -> list[dict]:
    with _LOCK:
        items = list(_ITEMS)
    return items[-max(1, min(MAX_ITEMS, int(limit or 20))):][::-1]


def clear() -> None:
    with _LOCK:
        _ITEMS.clear()
