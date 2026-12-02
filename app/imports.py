# -*- coding: utf-8 -*-
"""导入任务：服务端执行 + 进度持久化 + 导入记录。

为什么不在浏览器里循环导入：
  - 刷新/关页会导致前端循环中断，用户不知道导入到哪一步
  - 大 zip 包导入耗时较长，需要能看到进度与失败明细
所以导入统一提交为服务端任务：
  data/imports/<job_id>.json  任务快照（滚动保留 100 条）
导入是“逐项落盘”的：每导入一台画布就立即写盘，任务中断也不会丢已完成的画布。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from . import canvas_store, config, node_spec, transfer

LOCK = threading.RLock()
JOBS: dict[str, dict] = {}
MAX_JOBS = 100
_LAST_REPORT: dict[str, float] = {}
_INITED = False

ACTIVE_STATUSES = {"queued", "running"}


def now_ms() -> int:
    return int(time.time() * 1000)


def _job_path(job_id: str) -> Path:
    safe = "".join(char for char in str(job_id) if char.isalnum() or char in "_-")
    return config.IMPORT_DIR / f"{safe}.json"


def _persist(job: dict) -> None:
    try:
        config.IMPORT_DIR.mkdir(parents=True, exist_ok=True)
        target = _job_path(job["id"])
        tmp = target.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(job, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
    except OSError:
        return


def _prune() -> None:
    if not config.IMPORT_DIR.is_dir():
        return
    files = sorted(config.IMPORT_DIR.glob("*.json"), key=lambda path: path.stat().st_mtime)
    for path in files[:-MAX_JOBS]:
        try:
            path.unlink()
        except OSError:
            pass


def _load(job_id: str) -> Optional[dict]:
    path = _job_path(job_id)
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


def init() -> None:
    """进程启动后做一次清理：
    - 上一个进程遗留的 running/queued 任务标记为中断（本进程内存里的活动任务不动）
    - 清理一天前的临时上传包
    """
    global _INITED
    if _INITED:
        return
    config.ensure_dirs()
    cutoff = time.time() - 24 * 3600
    for path in config.IMPORT_DIR.glob("*.json"):
        if path.stem in JOBS:
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                job = json.load(handle)
        except (OSError, json.JSONDecodeError):
            continue
        if job.get("status") in ACTIVE_STATUSES:
            job["status"] = "failed"
            job["error"] = "服务重启导致导入中断；已写入的画布与素材已保留，可重新导入剩余部分"
            job["finished_at"] = now_ms()
            job["updated_at"] = now_ms()
            _persist(job)
    for leftover in config.IMPORT_UPLOAD_DIR.glob("*.zip"):
        try:
            if leftover.stat().st_mtime < cutoff:
                leftover.unlink()
        except OSError:
            continue
    _INITED = True


def _new_job(kind: str, sources: list[str], total: int = 0,
             project: str = "", project_mode: str = "keep") -> dict:
    stamp = now_ms()
    return {
        "id": f"imp_{uuid.uuid4().hex[:16]}",
        "kind": kind,
        "status": "queued",
        "sources": [str(name)[:160] for name in sources][:200],
        # 导入归属：project=目标项目名（target 模式），project_mode=keep|target|clear，
        # source_project=包内 manifest 记录的原项目名（导入完成后回填）
        "project": str(project or "").strip()[:80],
        "project_mode": transfer.normalize_project_mode(project_mode),
        "source_project": "",
        "total": total,
        "processed": 0,
        "imported": 0,
        "failed": 0,
        "assets": 0,
        "bytes": 0,
        "current": "",
        "error": "",
        "items": [],
        "created_at": stamp,
        "updated_at": stamp,
        "finished_at": 0,
    }


def update(job_id: str, **patch) -> Optional[dict]:
    with LOCK:
        job = JOBS.get(job_id) or _load(job_id)
        if not job:
            return None
        JOBS[job_id] = job
        job.update(patch)
        job["updated_at"] = now_ms()
        snapshot = json.loads(json.dumps(job))
    _persist(snapshot)
    return snapshot


def get(job_id: str) -> Optional[dict]:
    with LOCK:
        job = JOBS.get(job_id) or _load(job_id)
        if job:
            JOBS[job_id] = job
            return json.loads(json.dumps(job))
    return None


def list_jobs(active_only: bool = False, limit: int = 50, include_items: bool = True) -> list[dict]:
    init()
    jobs: list[dict] = []
    if config.IMPORT_DIR.is_dir():
        for path in config.IMPORT_DIR.glob("*.json"):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    jobs.append(json.load(handle))
            except (OSError, json.JSONDecodeError):
                continue
    if active_only:
        jobs = [job for job in jobs if job.get("status") in ACTIVE_STATUSES]
    jobs.sort(key=lambda job: int(job.get("created_at") or 0), reverse=True)
    jobs = jobs[: max(1, min(200, int(limit or 50)))]
    if not include_items:
        for job in jobs:
            job["items"] = (job.get("items") or [])[:20]
    return jobs


def remove(job_id: str) -> bool:
    with LOCK:
        JOBS.pop(job_id, None)
    path = _job_path(job_id)
    if path.is_file():
        try:
            path.unlink()
        except OSError:
            return False
        return True
    return False


# ------------------------------- 任务执行 -------------------------------

def submit_json(entries: list[tuple[str, Optional[dict]]], project: str = "",
                project_mode: str = "keep") -> dict:
    job = _new_job("json", [name for name, _data in entries], total=len(entries),
                   project=project, project_mode=project_mode)
    job["items"] = [{"name": name, "status": "pending", "canvas_id": "", "title": "", "error": ""}
                    for name, _data in entries]
    with LOCK:
        JOBS[job["id"]] = job
    _persist(job)
    threading.Thread(target=_run_json,
                     args=(job["id"], entries, job["project"], job["project_mode"]),
                     daemon=True).start()
    return get(job["id"]) or job


def _scoped_payload(payload: Optional[dict], project: str, project_mode: str) -> Optional[dict]:
    """JSON 导入：先归一成裸画布，再按目标项目规则注入 project 字段。

    归一必须先做：`infinite-canvas` 文档的 canvas 只是元信息，直接往里写 project
    会被 normalize 剥掉，target / clear 两种归属就静默失效。
    """
    if not isinstance(payload, dict):
        return payload
    data = canvas_store.normalize_import_payload(payload)
    if project_mode == "keep":
        return data
    clone = dict(data)
    clone["project"] = str(project or "").strip()[:80] if project_mode == "target" else ""
    return clone


def _run_json(job_id: str, entries: list[tuple[str, Optional[dict]]],
              project: str = "", project_mode: str = "keep") -> None:
    update(job_id, status="running", current="开始导入画布")
    imported = 0
    failed = 0
    for index, (entry_name, payload) in enumerate(entries):
        name = entry_name
        try:
            if payload is None:
                raise ValueError("JSON 解析失败")
            # 文档自带的节点类型定义先登记（内存生效），未知类型不影响导入
            node_spec.register_document(
                payload.get("nodeTypes") if isinstance(payload, dict) else None)
            canvas = canvas_store.import_canvas(_scoped_payload(payload, project, project_mode))
            item = {"name": name, "status": "succeeded", "canvas_id": canvas["id"],
                    "title": canvas.get("title") or "", "error": ""}
            imported += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其余画布
            detail = getattr(exc, "detail", None) or str(exc)
            item = {"name": name, "status": "failed", "canvas_id": "", "title": "",
                    "error": str(detail)[:300]}
            failed += 1
        with LOCK:
            job = JOBS.get(job_id)
            if not job:
                return
            job["items"][index] = item
        update(
            job_id,
            status="running",
            processed=index + 1,
            imported=imported,
            failed=failed,
            current=f"{name} · {'成功' if item['status'] == 'succeeded' else '失败'}",
        )

    status = "succeeded" if failed == 0 else ("partial" if imported else "failed")
    update(job_id, status=status, processed=len(entries), imported=imported, failed=failed,
           current="", finished_at=now_ms(),
           error="" if imported else "全部画布导入失败")
    _LAST_REPORT.pop(job_id, None)


def submit_package(zip_path: Path, filename: str, project: str = "",
                   project_mode: str = "keep") -> dict:
    job = _new_job("package", [filename], project=project, project_mode=project_mode)
    with LOCK:
        JOBS[job["id"]] = job
    _persist(job)
    threading.Thread(target=_run_package,
                     args=(job["id"], Path(zip_path), job["project"], job["project_mode"]),
                     daemon=True).start()
    return get(job["id"]) or job


def _run_package(job_id: str, zip_path: Path, project: str = "",
                 project_mode: str = "keep") -> None:
    update(job_id, status="running", current="读取压缩包")
    _LAST_REPORT[job_id] = 0.0

    def on_progress(processed: int, total: int, state: dict) -> None:
        now = time.time()
        last = _LAST_REPORT.get(job_id, 0.0)
        # 大包每 0.5s 落一次盘，避免频繁写索引
        if now - last < 0.5 and processed not in (0, total):
            return
        _LAST_REPORT[job_id] = now
        canvases = state.get("canvases") or []
        update(
            job_id,
            status="running",
            processed=int(processed),
            total=int(total),
            assets=int(state.get("assets") or 0),
            imported=len(canvases),
            current=str(state.get("current") or ""),
        )

    try:
        result = transfer.import_package(zip_path, on_progress=on_progress,
                                         project_mode=project_mode, project=project)
        items = [{"name": item.get("title") or item.get("id"), "status": "succeeded",
                  "canvas_id": item.get("id"), "title": item.get("title") or "", "error": ""}
                 for item in result.get("canvases") or []]
        skipped = result.get("skipped_canvases") or []
        items.extend({"name": name, "status": "failed", "canvas_id": "", "title": "",
                      "error": "画布 JSON 无法解析"} for name in skipped)
        imported = len(result.get("canvases") or [])
        failed = len(skipped)
        current = get(job_id) or {}
        # 一条画布都没进库就不能报 succeeded：老逻辑只看 failed，
        # 「包布局不认识」会变成 0 画布 / 0 失败 / 已完成，用户以为导完了。
        if not imported and not failed:
            status = "failed"
            error = ("包里没有可导入的画布：没找到 canvases/*.json，也没有 "
                     "canvas.json + resources-manifest.json")
        else:
            status = "partial" if failed else "succeeded"
            error = ""
        update(
            job_id,
            status=status,
            processed=int(current.get("total") or 0),
            imported=imported,
            failed=failed,
            assets=int(result.get("assets") or 0),
            bytes=int(result.get("bytes") or 0),
            source_project=str(result.get("source_project") or ""),
            current="",
            items=items,
            finished_at=now_ms(),
            error=error,
        )
    except Exception as exc:  # noqa: BLE001 - 导入失败要回传原因
        update(job_id, status="failed", error=str(getattr(exc, "detail", None) or exc),
               finished_at=now_ms(), current="")
    finally:
        _LAST_REPORT.pop(job_id, None)
        try:
            zip_path.unlink(missing_ok=True)
        except OSError:
            pass
