# -*- coding: utf-8 -*-
"""插件 v2 的生成任务代理：只提交 / 查询本插件命名空间内的 AI 应用。

安全边界（AGENTS 11.1 / R18）：插件不直接碰 `/api/gen/tasks`。桥在服务端把
`model_id` 锁进 `custom/plugin-<appid>-` 前缀、只放行窄接口字段、拒绝内联
工作流与外链素材，查任务时按 `model_id` 复核归属；跨插件 / 内置模型一律拒绝。
提交复用主程序 `gen_api.submit()`，参数契约校验、执行器与任务表都只有一份。
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any

from . import gen_api, gen_catalog, tasks
from .plugin_bridge import (IMPORT_SLUG_RE, BridgeError, _import_namespace)

TASK_ID_RE = re.compile(r"^task_[0-9a-f]{32}$")
ALLOWED_FIELDS = frozenset({"model_id", "prompt", "params", "vars", "refs", "type"})
REF_BUCKETS = ("images", "videos", "audios")
REF_ITEM_KEYS = frozenset({"slot", "url", "path", "name"})
TYPE_RE = re.compile(r"^[a-z0-9_]{1,20}$")
RESULT_KEYS = ("images", "videos", "audios", "files", "outputs", "texts")
MAX_PROMPT_CHARS = 8000
MAX_PARAMS_BYTES = 64 * 1024
MAX_REF_ITEMS = 16
MAX_REF_CHARS = 512
MAX_RESULT_ITEMS = 20
SUBMIT_WINDOW = 60.0
SUBMIT_LIMIT = 12
_HITS: dict[str, list[float]] = {}
_LOCK = threading.Lock()


def _appid(rec: dict) -> str:
    return str(rec.get("appid") or rec.get("id") or "")


def _owned(appid: str, model_id: str) -> bool:
    prefix = "custom/" + _import_namespace(appid)
    if not model_id.startswith(prefix):
        return False
    return bool(IMPORT_SLUG_RE.fullmatch(model_id[len(prefix):]))


def _rate_limit(appid: str) -> None:
    """插件是第三方前端，按 appid 限一个短窗口，避免误触刷爆执行端队列。"""
    now = time.time()
    with _LOCK:
        hits = [stamp for stamp in _HITS.get(appid, []) if now - stamp < SUBMIT_WINDOW]
        if len(hits) >= SUBMIT_LIMIT:
            raise BridgeError("提交太频繁：每个插件 %d 秒内最多 %d 个任务" %
                              (int(SUBMIT_WINDOW), SUBMIT_LIMIT), 429)
        hits.append(now)
        _HITS[appid] = hits


def _ref_value(raw: Any) -> str:
    """refs 只许引用项目里已有的素材名，不许让插件指使服务端去取外链。"""
    text = str(raw or "").strip()
    if len(text) > MAX_REF_CHARS:
        raise BridgeError("素材引用超过 %d 字符" % MAX_REF_CHARS)
    low = text.lower()
    if "://" in text or low.startswith(("//", "file:", "data:", "\\\\")):
        raise BridgeError("插件提交只接受项目内的素材名，不接受外部 URL / 本地路径")
    return text


def _clean_refs(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise BridgeError("refs 必须是对象：{images: [], videos: [], audios: []}")
    out: dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key)
        if name in REF_BUCKETS:
            if not isinstance(value, list) or len(value) > MAX_REF_ITEMS:
                raise BridgeError("refs.%s 必须是数组，且不超过 %d 条" %
                                  (name, MAX_REF_ITEMS))
            rows = []
            for item in value:
                if isinstance(item, dict):
                    extra = set(item) - REF_ITEM_KEYS
                    if extra:
                        raise BridgeError("refs.%s 里有不认识的字段：%s" %
                                          (name, sorted(extra)[0]))
                    rows.append({k: _ref_value(v) for k, v in item.items()})
                else:
                    rows.append(_ref_value(item))
            out[name] = rows
        else:
            # 单值素材槽（如 ref_image）：只收标量字符串
            if isinstance(value, (dict, list)):
                raise BridgeError("refs.%s 只能是素材名字符串" % name)
            out[name] = _ref_value(value)
    return out


def _clean_payload(data: dict) -> dict:
    out: dict[str, Any] = {key: data[key] for key in ALLOWED_FIELDS if key in data}
    prompt = out.get("prompt")
    if prompt is not None and not isinstance(prompt, str):
        raise BridgeError("prompt 必须是字符串")
    if isinstance(prompt, str) and len(prompt) > MAX_PROMPT_CHARS:
        raise BridgeError("提示词超过 %d 字符" % MAX_PROMPT_CHARS)
    for key in ("params", "vars"):
        if key not in out:
            continue
        if not isinstance(out[key], dict):
            raise BridgeError("%s 必须是对象" % key)
        if len(json.dumps(out[key], ensure_ascii=False, default=str).encode("utf-8")) \
                > MAX_PARAMS_BYTES:
            raise BridgeError("%s 超过 64 KB" % key)
    if "type" in out and not TYPE_RE.fullmatch(str(out["type"])):
        raise BridgeError("type 只能是小写字母 / 数字 / 下划线")
    if "refs" in out:
        out["refs"] = _clean_refs(out["refs"])
    return out


def submit(rec: dict, data: dict) -> dict:
    """显式提交：model_id 只能是本插件 apps.import 引入的那一份。"""
    appid = _appid(rec)
    for legacy in ("workflow_json", "workflow"):
        if data.get(legacy):
            raise BridgeError("插件提交只支持 model_id 窄接口，不能直接夹带工作流")
    model_id = str(data.get("model_id") or "").strip()
    if not model_id:
        raise BridgeError("缺少 model_id：先用 apps.import 把工作流引入成 AI 应用")
    if not _owned(appid, model_id):
        raise BridgeError("只能提交本插件引入的 AI 应用（custom/plugin-%s-…）" %
                          _import_namespace(appid)[len("plugin-"):-1], 403)
    if not gen_catalog.model(model_id):
        raise BridgeError("这个应用不存在或已删除，请重新引入", 404)
    clean = _clean_payload({**data, "model_id": model_id})
    _rate_limit(appid)
    try:
        out = gen_api.submit(clean)
    except gen_api.GenError as exc:
        raise BridgeError(str(exc), 400) from exc
    task_id = str(out.get("task_id") or "")
    return {"ok": True, "source": "plugin", "appid": appid,
            "model_id": model_id, "task_id": task_id,
            "status": out.get("status"), "provider": out.get("provider"),
            "task_url": "/api/gen/tasks/" + task_id}


def read(rec: dict, data: dict) -> dict:
    """查状态：归属靠任务自己的 model_id 复核，不需要额外记一份台账。"""
    appid = _appid(rec)
    task_id = str(data.get("task_id") or "").strip()
    if not TASK_ID_RE.fullmatch(task_id):
        raise BridgeError("task_id 格式不对，应来自 gen.tasks.submit 的返回")
    task = tasks.get(task_id)
    if not task:
        raise BridgeError("任务不存在，可能服务已重启或任务已过期", 404)
    model_id = str(task.get("model_id") or "")
    if not _owned(appid, model_id):
        raise BridgeError("只能查看本插件提交的任务", 403)
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    slim = {}
    for key in RESULT_KEYS:
        rows = result.get(key)
        if isinstance(rows, list):
            slim[key] = [str(row)[:MAX_REF_CHARS] for row in rows[:MAX_RESULT_ITEMS]]
    return {"ok": True, "source": "plugin", "appid": appid,
            "task_id": task_id, "model_id": model_id,
            "status": task.get("status"), "error": str(task.get("error") or ""),
            "created_at": task.get("created_at"), "updated_at": task.get("updated_at"),
            "finished_at": task.get("finished_at"), "has_result": bool(result),
            "result": slim}
