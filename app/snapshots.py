# -*- coding: utf-8 -*-
"""跑片快照：把每次提交固化成「可复现记录」。

要解决的问题（v9 批量跑时踩到的）：
  1. 提交参数只活在内存里 —— `data/tasks/*.json` 只存了 workflow 文件名，
     提示词、参考图清单、seed、申请时长全都没留，事后无法复现。
  2. 画布备份 `data/canvases/_backups/` 只保留 30 份，且是「整张画布」粒度，
     连续跑片时很快就轮转掉，查不到「第三条提示词当时长什么样」。
  3. 工作流模板 `workflows/**/*.json` 会被改，只记文件名等于什么都没记。
  4. 素材按文件名覆盖（`v9_F1_face.png` 被换过两次），文件名相同不代表内容相同。

所以每条快照都存四样东西：
  - request 全量（prompt / params / vars / type）
  - **最终 workflow 副本**（已应用参数、已随机化 seed，就是吃进 ComfyUI 的那一份）
  - workflow 与每个素材的 sha256 指纹
  - 参考图 **Picture 顺序 → 文件名** 的映射（排查「哪张图把脸带歪」的唯一定位手段）

目录：
  data/snapshots/<canvas_id>/<snapshot_id>.json       快照本体
  data/snapshots/<canvas_id>/<snapshot_id>.wf.json    当次最终 workflow
  data/snapshots/index.json                           轻量索引（列表/检索用）

复现：
  rerun(snapshot_id) 默认拿 workflow 副本 inline 提交、显式锁 seed，
  不再经过模板与 spec 映射，等同于「按当时的字节原样再跑一次」。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from typing import Any, Optional

from fastapi import HTTPException

from . import config, media, workflow_slots

LOCK = threading.RLock()
SNAPSHOT_VERSION = 1
MAX_SNAPSHOTS_PER_CANVAS = 500
INDEX_NAME = "index.json"
MEDIA_TYPES = {"LoadImage": ("image", "image"), "LoadAudio": ("audio", "audio"),
               "LoadVideo": ("video", "file")}
SEED_KEYS = ("noise_seed", "seed")
# 提示词 → 画布/单元 的反查缓存：调用方（脚本、第三方接口）不一定带 snapshot 上下文，
# 靠提示词全文反查归属，比要求每个调用方都传参更可靠。
_INFER = {"at": 0.0, "table": {}}


# --------------------------------------------------------------------- 路径

def _safe_key(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", str(value or ""))
    return cleaned or "_adhoc"


def _dir(canvas_id: str):
    return config.SNAPSHOT_DIR / _safe_key(canvas_id)


def _snap_path(canvas_id: str, snapshot_id: str):
    return _dir(canvas_id) / f"{_safe_key(snapshot_id)}.json"


def _wf_path(canvas_id: str, snapshot_id: str):
    return _dir(canvas_id) / f"{_safe_key(snapshot_id)}.wf.json"


def _index_path():
    return config.SNAPSHOT_DIR / INDEX_NAME


def new_id() -> str:
    return "snap_%s_%s" % (time.strftime("%Y%m%d-%H%M%S"), _hex(6))


def _hex(n: int) -> str:
    return os.urandom(n // 2 + 1).hex()[:n]


def _write_json(path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    # newline="\n" 必须显式给：Windows 下默认会把 \n 转成 \r\n，导致落盘字节与
    # 计算 sha256 时用的 json.dumps 输出不一致，verify 每次都会报「副本已损坏」。
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return default


def _write_text(path, text: str) -> None:
    """按 utf-8 字节原样落盘，保证文件 sha256 与计算时用的字符串一致。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(text.encode("utf-8"))
    os.replace(tmp, path)


# --------------------------------------------------------------------- 指纹

def sha256_of(path, limit: int = 128 * 1024 * 1024) -> str:
    """分块哈希。素材最大是几十 MB 的视频，别一次读进内存。"""
    digest = hashlib.sha256()
    total = 0
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                total += len(chunk)
                if total >= limit:
                    break
    except OSError:
        return ""
    return digest.hexdigest()


def _fingerprint(path) -> dict:
    if not path or not os.path.isfile(path):
        return {"path": "", "sha256": "", "bytes": 0, "missing": True}
    return {"path": str(path), "sha256": sha256_of(path),
            "bytes": os.path.getsize(path), "missing": False}


# --------------------------------------------------------------------- 结构解析

def _h3_node(workflow: dict) -> tuple[str, dict]:
    """找 H3 主节点：先认节点类，再退到 autogrow 槽位键，最后兜底 136。

    模板里的槽位可能一个都没接线（纯文本基线就是这种），所以不能只靠 ref_images.*。
    """
    for node_id, node in (workflow or {}).items():
        if isinstance(node, dict) and str(node.get("class_type") or "").startswith("MiniMaxH3"):
            return str(node_id), node
    for node_id, node in (workflow or {}).items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        if any(str(key).startswith(workflow_slots.SLOT_PREFIXES) for key in inputs):
            return str(node_id), node
    node = (workflow or {}).get("136")
    return "136", node if isinstance(node, dict) else {}


def collect_seeds(workflow: dict) -> dict:
    seeds = {}
    for node_id, node in (workflow or {}).items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        for key in SEED_KEYS:
            if key in inputs and not isinstance(inputs[key], (list, dict)):
                seeds[str(node_id)] = inputs[key]
                break
    return seeds


def _media_filename(node: dict) -> str:
    inputs = (node or {}).get("inputs") or {}
    class_type = str(node.get("class_type") or "")
    _, key = MEDIA_TYPES.get(class_type, ("", "image"))
    value = inputs.get(key)
    if isinstance(value, list):          # 引用式写法：["文件名", 0]
        value = value[0] if value else ""
    return str(value or "")


def media_refs(workflow: dict) -> list[dict]:
    """把 workflow 里的素材节点摊平：谁、什么类型、哪个文件名、对应第几个参考槽。"""
    h3_id, h3 = _h3_node(workflow)
    slots: dict[str, str] = {}
    for key, value in (h3.get("inputs") or {}).items():
        if not isinstance(value, list) or not value:
            continue
        label = workflow_slots.role_of(key)
        if not label:
            continue
        slots[str(value[0])] = label
        # 参考视频是两段：槽位指到 GetVideoComponents，真正的文件在它上游的 LoadVideo，
        # 这一段也要标上角色，否则复现时这条 AVI 会被当成"无关素材"跳过。
        for node_id in workflow_slots.sources(workflow, str(value[0])):
            slots.setdefault(node_id, label)
    drive = (h3.get("inputs") or {}).get("drive_audio")
    if isinstance(drive, list) and drive:
        slots[str(drive[0])] = "drive_audio"

    rows = []
    for node_id, node in (workflow or {}).items():
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "")
        if class_type not in MEDIA_TYPES:
            continue
        kind, _ = MEDIA_TYPES[class_type]
        filename = _media_filename(node)
        if not filename:
            continue
        path = media.resolve_comfy_local(filename, "input")
        row = {"node": str(node_id), "class_type": class_type, "kind": kind,
               "filename": filename, "role": slots.get(str(node_id), ""),
               # 模板里还会残留几个没被 ref_images 引用的 LoadImage（旧版本素材占位），
               # 它们不参与这一段的画面，校验与复现时都不该拿它们当失败项。
               "referenced": str(node_id) in slots,
               "label": str((node.get("_meta") or {}).get("title") or "")}
        row.update(_fingerprint(path))
        rows.append(row)
    rows.sort(key=lambda item: (workflow_slots.role_rank(item["role"]), item["node"]))
    return rows


# --------------------------------------------------------------------- 索引

def _read_index() -> list[dict]:
    data = _read_json(_index_path(), [])
    return data if isinstance(data, list) else []


def _index_row(rec: dict) -> dict:
    prompt = str(rec.get("prompt") or "")
    return {
        "snapshot_id": rec["snapshot_id"],
        "canvas_id": rec.get("canvas_id") or "",
        "node_id": rec.get("node_id") or "",
        "segment_id": rec.get("segment_id") or "",
        "label": rec.get("label") or "",
        "created_at": rec.get("created_at") or 0,
        "status": rec.get("status") or "submitted",
        "seed": rec.get("seed"),
        "apply_seconds": rec.get("apply_seconds"),
        "workflow_name": rec.get("workflow_name") or "",
        "workflow_sha256": (rec.get("workflow") or {}).get("sha256") or "",
        "media_count": len(rec.get("media") or []),
        "prompt_head": re.sub(r"\s+", " ", prompt)[:60],
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16],
        "result_url": ((rec.get("result") or {}).get("url") or ""),
        "task_id": rec.get("task_id") or "",
        "parent": rec.get("parent") or "",
        "backfilled": bool(rec.get("backfilled")),
    }


def _upsert_index(rec: dict) -> None:
    rows = _read_index()
    row = _index_row(rec)
    for index, item in enumerate(rows):
        if item.get("snapshot_id") == row["snapshot_id"]:
            rows[index] = row
            break
    else:
        rows.append(row)
    rows.sort(key=lambda item: item.get("created_at") or 0, reverse=True)
    _write_json(_index_path(), rows)


def _drop_index(snapshot_id: str) -> None:
    rows = [item for item in _read_index() if item.get("snapshot_id") != snapshot_id]
    _write_json(_index_path(), rows)


# --------------------------------------------------------------------- 抓取

def _infer_context(prompt: str) -> dict:
    """按提示词全文反查这段属于哪张画布哪个单元（提示词在各段之间是唯一的）。"""
    if not prompt.strip():
        return {}
    now = time.time()
    if now - _INFER["at"] > 300 or not _INFER["table"]:
        table: dict[str, dict] = {}
        if config.CANVAS_DIR.is_dir():
            for path in config.CANVAS_DIR.glob("*.json"):
                if path.name.startswith(("_", ".")):
                    continue
                canvas = _read_json(path)
                if not isinstance(canvas, dict):
                    continue
                for node in canvas.get("nodes") or []:
                    if not isinstance(node, dict):
                        continue
                    for seg in node.get("segments") or []:
                        text = str((seg or {}).get("prompt") or "")
                        if text.strip():
                            table[hashlib.sha256(text.encode("utf-8")).hexdigest()] = {
                                "canvas_id": canvas.get("id"), "node_id": node.get("id"),
                                "segment_id": seg.get("id")}
        _INFER.update(at=now, table=table)
    key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return _INFER["table"].get(key) or {}


def capture(request: dict, workflow: dict, meta: Optional[dict] = None, *,
            task_id: str = "") -> dict:
    """在 build_workflow 之后、提交 ComfyUI 之前调用：把最终状态落成一条快照。

    任何异常都不应阻断生成，调用方负责兜住。
    """
    meta = meta or {}
    ctx = dict(request.get("snapshot") if isinstance(request.get("snapshot"), dict) else {})
    if not ctx.get("canvas_id"):
        for key, value in _infer_context(str(request.get("prompt") or "")).items():
            ctx.setdefault(key, value)
    canvas_id = _safe_key(ctx.get("canvas_id") or "")
    snapshot_id = new_id()
    seeds = collect_seeds(workflow)
    seed = _primary_seed(seeds)
    h3_id, h3 = _h3_node(workflow)
    apply_seconds = _apply_seconds(workflow, h3)

    wf_blob = json.dumps(workflow, ensure_ascii=False, indent=1)
    wf_sha = hashlib.sha256(wf_blob.encode("utf-8")).hexdigest()

    rec = {
        "snapshot_version": SNAPSHOT_VERSION,
        "snapshot_id": snapshot_id,
        "created_at": time.time(),
        "canvas_id": canvas_id,
        "node_id": str(ctx.get("node_id") or ""),
        "segment_id": str(ctx.get("segment_id") or ""),
        "label": str(ctx.get("label") or ""),
        "note": str(ctx.get("note") or ""),
        "parent": str(ctx.get("parent") or ""),
        "backfilled": False,
        "task_id": task_id,
        "prompt_id": "",
        "status": "submitted",
        "type": str(request.get("type") or "comfy"),
        "client_id": str(request.get("client_id") or ""),
        "prompt": str(request.get("prompt") or ""),
        "workflow_name": str(meta.get("workflow_name") or request.get("workflow_json") or ""),
        "inline_workflow": isinstance(request.get("workflow_json"), dict),
        "seed": seed,
        "seeds": seeds,
        "apply_seconds": apply_seconds,
        "h3_node": h3_id,
        "h3_mode": (h3.get("inputs") or {}).get("task_type") or "",
        "audio_mode": (h3.get("inputs") or {}).get("audio_mode") or "",
        "workflow": {"sha256": wf_sha, "bytes": len(wf_blob.encode("utf-8")),
                     "file": f"{snapshot_id}.wf.json",
                     "node_count": len(workflow)},
        "params": request.get("params") or {},
        "vars": request.get("vars") or {},
        # 用户点选时的工具选项（params 是展开/写回后的值，看不出选过哪个比例档位）；
        # 模型与输出路数也一并留档，跑片快照才够复现这次生成。
        "model_id": str(request.get("model_id") or ""),
        "provider": str(request.get("provider") or ""),
        "ui_options": request.get("ui_options") or {},
        "output_route": str(request.get("output_route") or ""),
        "spec": meta.get("spec") or {},
        "media": media_refs(workflow),
        "env": env_info(),
        "result": {},
    }
    _write_text(_wf_path(canvas_id, snapshot_id), wf_blob)
    _write_json(_snap_path(canvas_id, snapshot_id), rec)
    _upsert_index(rec)
    prune(canvas_id)
    return rec


def _primary_seed(seeds: dict):
    if not seeds:
        return None
    return seeds.get("129", next(iter(seeds.values())))


def _apply_seconds(workflow: dict, h3: dict):
    """申请的秒数：前端写在 132.value（= 申请值，不是最终出片时长）。"""
    value = ((workflow.get("132") or {}).get("inputs") or {}).get("value")
    if isinstance(value, (int, float)):
        return float(value)
    length = (h3.get("inputs") or {}).get("length")
    if isinstance(length, (int, float)):
        return round(float(length) / 24.0, 3)
    return None


def env_info() -> dict:
    return {
        "comfy_url": config.COMFY_URL,
        "workflow_dir": str(config.WORKFLOW_DIR),
        "snapshot_version": SNAPSHOT_VERSION,
    }


def attach_result(snapshot_id: str, *, task_id: str = "", prompt_id: str = "",
                  result: Optional[dict] = None, status: str = "succeeded",
                  error: str = "") -> Optional[dict]:
    rec = get(snapshot_id, soft=True)
    if not rec:
        return None
    videos = [item for item in ((result or {}).get("items") or []) if item.get("kind") == "video"]
    rec["status"] = status
    rec["task_id"] = task_id or rec.get("task_id") or ""
    rec["prompt_id"] = prompt_id or rec.get("prompt_id") or ""
    rec["error"] = error
    rec["finished_at"] = time.time()
    rec["result"] = {
        "url": (videos[0].get("url") if videos else ""),
        "items": (result or {}).get("items") or [],
        "outputs": (result or {}).get("outputs") or [],
    }
    _write_json(_snap_path(rec["canvas_id"], snapshot_id), rec)
    _upsert_index(rec)
    return rec


# --------------------------------------------------------------------- 查询

def _find_row(snapshot_id: str) -> Optional[dict]:
    for row in _read_index():
        if row.get("snapshot_id") == snapshot_id:
            return row
    return None


def get(snapshot_id: str, soft: bool = False) -> Optional[dict]:
    row = _find_row(snapshot_id)
    if not row:
        if soft:
            return None
        raise HTTPException(status_code=404, detail="快照不存在：%s" % snapshot_id)
    rec = _read_json(_snap_path(row["canvas_id"], snapshot_id))
    if rec is None:
        if soft:
            return None
        raise HTTPException(status_code=404, detail="快照文件缺失：%s" % snapshot_id)
    return rec


def get_workflow(snapshot_id: str) -> dict:
    rec = get(snapshot_id)
    workflow = _read_json(_wf_path(rec["canvas_id"], snapshot_id))
    if not isinstance(workflow, dict):
        raise HTTPException(status_code=500, detail="快照里的 workflow 副本已损坏")
    return workflow


def list_snapshots(canvas_id: str = "", node_id: str = "", limit: int = 100,
                   with_result_only: bool = False) -> list[dict]:
    rows = _read_index()
    canvas_id = _safe_key(canvas_id) if canvas_id else ""
    if canvas_id:
        rows = [item for item in rows if item.get("canvas_id") == canvas_id]
    if node_id:
        # 接受 U05 与 H3-U05 两种写法（命令行里习惯写短的那一种）
        want = {node_id}
        if node_id.upper().startswith("H3-"):
            want.add(node_id[3:])
        else:
            want.add("H3-" + node_id)
        rows = [item for item in rows if item.get("node_id") in want]
    if with_result_only:
        rows = [item for item in rows if item.get("result_url")]
    return rows[:max(1, min(int(limit or 100), 1000))]


def by_node(canvas_id: str, node_id: str) -> list[dict]:
    return list_snapshots(canvas_id=canvas_id, node_id=node_id, limit=1000)


def prune(canvas_id: str) -> None:
    """每条画布最多留 MAX_SNAPSHOTS_PER_CANVAS 条；有产物的优先保留。"""
    rows = [item for item in _read_index() if item.get("canvas_id") == _safe_key(canvas_id)]
    if len(rows) <= MAX_SNAPSHOTS_PER_CANVAS:
        return
    rows.sort(key=lambda item: (bool(item.get("result_url")), item.get("created_at") or 0))
    for item in rows[:len(rows) - MAX_SNAPSHOTS_PER_CANVAS]:
        for path in (_snap_path(canvas_id, item["snapshot_id"]),
                     _wf_path(canvas_id, item["snapshot_id"])):
            try:
                path.unlink()
            except OSError:
                pass
        _drop_index(item["snapshot_id"])


# --------------------------------------------------------------------- 校验 / 对比

def verify(snapshot_id: str) -> dict:
    """核对快照记下的字节是否还在：workflow 副本、每个素材的 sha256。"""
    rec = get(snapshot_id)
    wf_path = _wf_path(rec["canvas_id"], snapshot_id)
    expected = (rec.get("workflow") or {}).get("sha256") or ""
    actual = sha256_of(wf_path) if wf_path.is_file() else ""
    media_rows = []
    for item in rec.get("media") or []:
        path = media.resolve_comfy_local(item.get("filename") or "", "input")
        current = _fingerprint(path)
        if not path:
            state, reason = "missing", "文件已不在任何素材目录里"
        elif current["sha256"] != item.get("sha256"):
            state, reason = "changed", "同名文件内容已变（%s → %s）" % (
                str(item.get("sha256"))[:8], current["sha256"][:8])
        else:
            state, reason = "ok", ""
        media_rows.append({"filename": item.get("filename"), "role": item.get("role"),
                           "referenced": item.get("referenced", True),
                           "state": state, "reason": reason,
                           "path": current["path"], "bytes": item.get("bytes")})
    blocking = [row for row in media_rows if row["referenced"] and row["state"] != "ok"]
    return {
        "snapshot_id": snapshot_id,
        "workflow": {"ok": bool(actual) and actual == expected,
                     "expected": expected, "actual": actual},
        "media": media_rows,
        "ok": (bool(actual) and actual == expected and not blocking),
        "blocking": [row["filename"] for row in blocking],
        "unreferenced": sum(1 for row in media_rows if not row["referenced"]),
        "media_ok": sum(1 for row in media_rows if row["state"] == "ok"),
        "media_total": len(media_rows),
    }


def diff(left_id: str, right_id: str) -> dict:
    """两条快照的差异：提示词、seed、申请时长、参考图清单、workflow 版本、产物。"""
    left, right = get(left_id), get(right_id)
    changes = {}

    def put(key, a, b):
        if a != b:
            changes[key] = {"left": a, "right": b}

    put("prompt", left.get("prompt"), right.get("prompt"))
    put("seed", left.get("seed"), right.get("seed"))
    put("apply_seconds", left.get("apply_seconds"), right.get("apply_seconds"))
    put("node_id", left.get("node_id"), right.get("node_id"))
    put("workflow_sha256", (left.get("workflow") or {}).get("sha256"),
        (right.get("workflow") or {}).get("sha256"))
    put("workflow_name", left.get("workflow_name"), right.get("workflow_name"))
    put("media", _media_signature(left), _media_signature(right))
    put("result", (left.get("result") or {}).get("url"), (right.get("result") or {}).get("url"))
    return {"left": left_id, "right": right_id,
            "identical": not changes, "changes": changes}


def _media_signature(rec: dict) -> list[dict]:
    return [{"role": item.get("role"), "filename": item.get("filename"),
             "sha256": (item.get("sha256") or "")[:12]} for item in (rec.get("media") or [])]


# --------------------------------------------------------------------- 复现

def rerun(snapshot_id: str, overrides: Optional[dict] = None) -> dict:
    """按快照原样重跑。

    - 用快照里的 workflow 副本 inline 提交，不重新走模板与 spec 映射
    - 显式传 vars.seed，绕开 build_workflow 的随机化（否则 seed 会被重掷）
    - 素材先对齐：ComfyUI input 里同名文件哈希不符时从快照记录的路径复制过去
    - overrides["dry_run"] 只做素材校验与参数重建，不提交（验证复现路径时不占显卡）
    """
    from . import tasks  # 延迟导入：tasks 依赖本模块

    rec = get(snapshot_id)
    overrides = overrides or {}
    workflow = get_workflow(snapshot_id)

    problems = []
    for item in rec.get("media") or []:
        if not item.get("referenced", True):
            continue
        ok, reason = _ensure_comfy_input(item)
        if not ok:
            problems.append("%s（%s）：%s" % (item.get("filename"), item.get("role") or "素材", reason))
    if problems:
        raise HTTPException(status_code=409, detail={
            "message": "素材已漂移，无法原样复现", "problems": problems,
            "hint": "先跑 verify 看细节，或把素材放回 assets/input 的同名文件"})

    seed = overrides.get("seed", rec.get("seed"))
    if overrides.get("dry_run"):
        return {"snapshot_id": snapshot_id, "dry_run": True, "seed": seed,
                "apply_seconds": rec.get("apply_seconds"),
                "workflow_sha256": (rec.get("workflow") or {}).get("sha256"),
                "media_checked": sum(1 for item in rec.get("media") or []
                                     if item.get("referenced", True)),
                "pictures": [{"role": item.get("role"), "filename": item.get("filename")}
                             for item in rec.get("media") or [] if item.get("role")]}
    request = {
        "workflow_json": workflow,
        "params": {},
        "vars": {"seed": seed},
        "prompt": overrides.get("prompt", rec.get("prompt") or ""),
        "type": rec.get("type") or "comfy",
        "client_id": "snapshot-rerun",
        "snapshot": {
            "canvas_id": rec.get("canvas_id"),
            "node_id": rec.get("node_id"),
            "segment_id": rec.get("segment_id"),
            "label": overrides.get("label") or ("rerun of %s" % snapshot_id),
            "parent": snapshot_id,
        },
    }
    if seed is None:
        request.pop("vars")
    submitted = tasks.submit(request)
    return {"snapshot_id": snapshot_id, "task_id": submitted["task_id"],
            "seed": seed, "media_checked": len(rec.get("media") or [])}


def _ensure_comfy_input(row: dict) -> tuple[bool, str]:
    """保证 ComfyUI input 根目录里有这份素材，且内容与快照一致。"""
    filename = str(row.get("filename") or "")
    if not filename:
        return False, "快照里没记文件名"
    expected = str(row.get("sha256") or "")
    targets = [path / filename for path in config.comfy_media_dirs("input")]
    for target in targets:
        if target.is_file() and (not expected or sha256_of(target) == expected):
            return True, ""
    source = None
    for candidate in (row.get("path"), str(media.resolve_comfy_local(filename, "input") or "")):
        if candidate and os.path.isfile(candidate):
            source = candidate
            break
    if not source:
        return False, "快照记录的路径与素材目录里都找不到该文件"
    if expected and sha256_of(source) != expected:
        return False, "现有同名文件内容与快照不一致（素材被覆盖过）"
    for target in targets:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            return True, ""
        except OSError:
            continue
    return False, "复制到 ComfyUI input 失败"


# --------------------------------------------------------------------- 补录

def backfill(canvas_id: str, node_id: str, *, prompt: str, params: dict,
             workflow: dict, workflow_name: str, seed=None, result_url: str = "",
             label: str = "", note: str = "", created_at: Optional[float] = None) -> dict:
    """给「快照机制上线之前就跑完的段」补一条记录。

    注意：workflow 由调用方按当前模板 + 记录下来的参数重建，**不等于当时吃进去的字节**，
    因此标记 backfilled=True，复现前先看 verify。
    """
    fake_request = {"prompt": prompt, "params": params, "type": "minimax-h3",
                    "workflow_json": workflow_name,
                    "snapshot": {"canvas_id": canvas_id, "node_id": node_id,
                                 "label": label or "backfill", "note": note}}
    rec = capture(fake_request, workflow, {"workflow_name": workflow_name})
    rec["backfilled"] = True
    rec["created_at"] = created_at or rec["created_at"]
    if seed is not None:
        rec["seed"] = seed
    if result_url:
        rec["status"] = "succeeded"
        rec["result"] = {"url": result_url, "items": [{"url": result_url, "kind": "video"}],
                         "outputs": [result_url]}
    _write_json(_snap_path(rec["canvas_id"], rec["snapshot_id"]), rec)
    _upsert_index(rec)
    return rec


# --------------------------------------------------------------------- 报表

def manifest(canvas_id: str = "", node_id: str = "") -> str:
    """人读的清单（markdown 表格），用于贴进评审文档。"""
    rows = list_snapshots(canvas_id=canvas_id, node_id=node_id, limit=1000)
    if not rows:
        return "（没有快照）"
    lines = ["| 时间 | 单元 | seed | 申请 | 图数 | 状态 | 产物 | 快照 |",
             "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        stamp = time.strftime("%m-%d %H:%M", time.localtime(row.get("created_at") or 0))
        lines.append("| %s | %s | %s | %s | %s | %s | %s | `%s` |" % (
            stamp, row.get("node_id") or "-", row.get("seed") if row.get("seed") is not None else "-",
            ("%.2fs" % row["apply_seconds"]) if row.get("apply_seconds") else "-",
            row.get("media_count") or 0,
            ("补录 " if row.get("backfilled") else "") + (row.get("status") or "-"),
            (row.get("result_url") or "-").split("/")[-1],
            row.get("snapshot_id")))
    return "\n".join(lines)
