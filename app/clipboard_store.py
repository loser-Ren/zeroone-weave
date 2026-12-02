# -*- coding: utf-8 -*-
"""节点剪贴板的服务端副本（本机单人使用，后写覆盖）。

前端 localStorage 只在「同源 + 同 profile」的窗口之间共享：换浏览器、
无痕窗口、或者一个窗口用 127.0.0.1、另一个用 localhost 就读不到对方。
这里在 data/clipboard.json 落一份，前端复制时双写、粘贴时按 at 取新的那份。

只存一个节点（可带一级上游素材），超过 4MB 直接拒绝——正常节点含内嵌
工作流也就几十 KB，真超了说明复制的东西不对。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

LOCK = threading.RLock()
MAX_BYTES = 4 * 1024 * 1024
EMPTY = {"node": None, "nodes": [], "connections": [], "anchor": "", "at": 0, "from": ""}


def _path() -> Path:
    return config.DATA_DIR / "clipboard.json"


def _normalize(data: dict) -> dict:
    """v2 是一次复制里的整组节点（节点 + 一级上游素材 + 组内连线），v1 只有单个 node。"""
    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        node = data.get("node")
        nodes = [node] if isinstance(node, dict) else []
    nodes = [n for n in nodes if isinstance(n, dict) and n.get("type")]
    if not nodes:
        return dict(EMPTY)
    connections = data.get("connections")
    connections = [c for c in connections if isinstance(c, dict)] if isinstance(connections, list) else []
    anchor = str(data.get("anchor") or nodes[0].get("id") or "")
    return {
        "node": nodes[0],
        "nodes": nodes,
        "connections": connections,
        "anchor": anchor,
        "at": int(data.get("at") or 0),
        "from": str(data.get("from") or "")[:64],
    }


def read_clipboard() -> dict:
    path = _path()
    if not path.is_file():
        return dict(EMPTY)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("剪贴板读取失败：%s", exc)
        return dict(EMPTY)
    if not isinstance(data, dict):
        return dict(EMPTY)
    return _normalize(data)


def write_clipboard(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("剪贴板内容不合法：需要对象")
    box = _normalize(payload)
    if not box["nodes"]:
        raise ValueError("剪贴板内容不合法：nodes 里没有带 type 的节点")
    box["at"] = int(payload.get("at") or time.time() * 1000)
    raw = json.dumps(box, ensure_ascii=False)
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"剪贴板内容过大（上限 {MAX_BYTES // 1024 // 1024}MB）")
    path = _path()
    with LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 临时名唯一：两个窗口同时复制时不会抢同一个 .tmp（与 canvas_store 同一教训）
        tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(raw, encoding="utf-8")
            for attempt in range(3):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError as exc:
                    # 临时文件留着不影响正确性，但别把真实原因吞掉
                    log.warning("剪贴板临时文件清理失败：%s（%s）", tmp.name, exc)
    return box
