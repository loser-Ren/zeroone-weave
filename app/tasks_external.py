# -*- coding: utf-8 -*-
"""外部 REST 模型任务执行器：与其它执行器共用任务表、状态值与结果结构。

请求体来自 gen_api._external_request：params.model / params.values / params.images。
支持同步返回与异步 taskId 轮询两种（由 external_api 配置决定）；产物立刻下载进
assets/output，绝不把外链抛给前端；运行时消耗（usage.credits）回显在 result 里。
"""
from __future__ import annotations

import json
import time
from typing import Optional

from . import config, external_api, media


def _model_id(request: dict) -> str:
    return str(((request or {}).get("params") or {}).get("model") or "")


def _values(request: dict) -> dict:
    return dict(((request or {}).get("params") or {}).get("values") or {})


def _images(request: dict) -> list:
    return list(((request or {}).get("params") or {}).get("images") or [])


def run(task_id: str, request: dict, *, update, cancel_requested) -> None:
    """跑一条外部模型任务。异常原样抛给 tasks.py 兜底写 failed。

    全链路留痕（任务审计）：提交报文（脱敏截断）与最终响应都写进 task.audit，
    排错时任务详情里直接看「到底发了什么 / 对方回了什么」。
    """
    model_id = _model_id(request)
    started = time.time()
    audit: dict = {}
    update(task_id, status="submitting", workflow_name=model_id, started_at=started)
    if cancel_requested(task_id):
        return
    info = external_api.submit(model_id, str((request or {}).get("prompt") or ""),
                               _values(request), _images(request))
    usage = info.get("usage") or {}
    audit["request"] = info.get("audit") or {}
    audit["submit_ms"] = int((time.time() - started) * 1000)
    audit["provider"] = model_id

    if info["mode"] == "sync":
        audit["response"] = external_api.audit_response(info)
        update(task_id, audit=audit)
        result = _collect_urls(info["urls"], request, usage, "")
        update(task_id, status="succeeded", result=result, error="", finished_at=time.time())
        return

    remote_id = info["task_id"]
    update(task_id, status="running", prompt_id=remote_id, remote_provider="external",
           remote_task_id=remote_id, remote_endpoint=_model_id(request), audit=audit,
           progress={"state": "queued", "text": "已提交，等待第三方受理",
                     "remote": "external", "elapsed": 0},
           event="已提交外部 API %s，任务号 %s" % (model_id, remote_id))
    deadline = time.time() + external_api.DEADLINE
    raw = None
    while time.time() < deadline:
        if cancel_requested(task_id):
            return
        raw = external_api.query(model_id, remote_id)
        update(task_id, progress=external_api.progress(raw, time.time() - started))
        if raw["success"]:
            break
        if raw["failed"]:
            audit["response"] = external_api.audit_response(raw)
            update(task_id, audit=audit)   # 失败也要留痕：先看响应再怀疑配置
            raise RuntimeError("外部模型生成失败：" + external_api.fail_reason(raw))
        raw = None
        time.sleep(external_api.POLL)
    if not raw:
        raise RuntimeError(f"外部模型生成超时（{external_api.DEADLINE}s）")

    audit["response"] = external_api.audit_response(raw)
    audit["poll_ms"] = int((time.time() - started) * 1000)
    update(task_id, audit=audit)
    result = _collect_urls(raw["urls"], request, raw.get("usage") or usage, remote_id)
    update(task_id, status="succeeded", result=result, error="", finished_at=time.time())


def _collect_urls(urls: list, request: dict, usage: dict, remote_id: str) -> dict:
    items = []
    buckets: dict[str, list[str]] = {"image": [], "video": [], "audio": [], "file": []}
    for remote in urls:
        name, local_url = external_api.download(remote)
        kind = config.kind_of(name)
        items.append({"url": local_url, "kind": kind, "name": name,
                      "node_id": "", "class_type": "external"})
        buckets.setdefault(kind, []).append(local_url)
    return {
        "prompt": str((request or {}).get("prompt") or ""),
        "images": buckets.get("image", []),
        "videos": buckets.get("video", []),
        "audios": buckets.get("audio", []),
        "texts": [],
        "files": buckets.get("file", []),
        "items": items,
        "outputs": [item["url"] for item in items],
        "workflow_json": "",
        "type": "external",
        "provider": "external",
        "params": (request or {}).get("params") or {},
        "remote_task_id": remote_id,
        "usage": usage or {},
    }


def recover(task: dict, *, remember) -> Optional[dict]:
    """服务重启后接回异步外部任务；拿不到返回 None，不影响查询。"""
    remote_id = str(task.get("remote_task_id") or "")
    if not remote_id or task.get("remote_provider") != "external":
        return None
    model_id = str(task.get("workflow_name") or "") or _model_id(task.get("request") or {})
    try:
        raw = external_api.query(model_id, remote_id)
        if raw["success"]:
            return _collect_urls(raw["urls"], task.get("request") or {}, raw.get("usage") or {}, remote_id)
        if raw["failed"]:
            return {"error": "外部模型生成失败：" + external_api.fail_reason(raw)}
    except external_api.ExternalError as exc:
        from . import diag
        diag.note("external.recover_query", exc, detail=remote_id)
    return None
