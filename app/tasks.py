# -*- coding: utf-8 -*-
"""生成任务：提交 ComfyUI、轮询历史、落盘输出、登记资产。

任务状态保存在内存 + data/tasks/<id>.json，服务重启后仍能查询到结果。

两条「可复现」相关的约定：
  1. 任务文件必须存下**当时的请求内容**（prompt/params/vars/type）。只存 workflow 文件名
     等于什么都没存，重启后既不能收尾也不能重跑。
  2. 提交前调用 snapshots.capture() 落一条跑片快照（含最终 workflow 副本与素材指纹），
     快照写失败不影响生成。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from typing import Any, Optional

from . import (comfy, comfy_result, config, diag, error_hints, exec_pool,
               gen_concurrency, preview_inject, progress_hub, snapshots, task_outputs,
               workflow_models, workflows)

LOCK = threading.RLock()
TASKS: dict[str, dict] = {}
MAX_PERSISTED = 400

# 任务记录（任务中心）用的两套标签：状态与来源。
# 「所有任务都是异步任务」——提交立刻返回 task_id，下面这张表就是它们共同的账本，
# 不分本机 ComfyUI / 外部 API / 云端：一套状态值、一份流水、一份出入参。
STATUS_LABEL = {
    "queued": "排队中", "submitting": "提交中", "running": "运行中",
    "succeeded": "成功", "failed": "失败", "cancelled": "已取消",
}
SOURCE_LABEL = {
    "local": "本机 ComfyUI", "external": "外部 API",
    # 云端厂商（RunningHub）已下线：只保留给历史任务显示来源，新任务不再产生。
    "cloud": "云端（已下线）", "plugin": "插件执行端",
    # comfy-local 是 provider 类别（自托管 ComfyUI），同一条链路可以落本机也可以落
    # 云端执行端。按任务实际记录的 endpoint 分开，别把云端跑的显示成「本机」。
    "comfy-cloud": "云端 ComfyUI",
}
# 各家对「这次花多少」的字段名不统一，列表只认这几个
COST_KEYS = ("credits", "consumeCoins", "coins", "cost", "amount")
# 一条任务的流水最多留这么多步：轮询每秒一次，留全量会把任务文件撑爆
EVENT_LIMIT = 60

# 任务提交后每隔几秒核一次「它还在 ComfyUI 队列/历史里吗」。
# ComfyUI 重启会把排队中的任务连号一起丢掉，只靠 history() 轮询要等到
# COMFY_HISTORY_TIMEOUT（默认一小时）才判超时，期间任务一直 running 且占着执行池。
# 模块级常量，测试可以临时改小。
LOST_CHECK_EVERY = 15.0

# 本地 ComfyUI 的执行位不再是模块级信号量：容量要能在运行期改（串行 / 并发 N 条），
# 而 BoundedSemaphore 一建出来就固定了。闸门统一交给 gen_concurrency，这里只做转发。
# 语义仍是「挡本地执行端、不挡云端 / 外部 API」——后者走的是别人家的算力。


def gate_stats() -> dict:
    """执行端现状：模式、并发上限、在跑 / 在等，外加每个插件执行池的明细。

    旧键（limit/running/waiting/retry）保持不动，老前端不会读到 undefined。
    """
    out = gen_concurrency.stats()
    out["pools"] = exec_pool.all_stats()
    return out


def _acquire_gate(task_id: str) -> bool:
    """等一个执行位。排队期间每秒看一次取消标记，取消返回 False。

    等太久（COMFY_QUEUE_TIMEOUT，默认 30 分钟）直接失败：
    宁可让用户看到「排队超时」，也不要它悄无声息地排到半夜。
    """
    try:
        return gen_concurrency.acquire(lambda: _cancel_requested(task_id))
    except gen_concurrency.GateTimeout as exc:
        cfg = gen_concurrency.load()
        raise RuntimeError(
            f"排队超时：{config.COMFY_QUEUE_TIMEOUT}s 内没等到执行位（并发上限 "
            f"{cfg['limit']}，模式 {cfg['mode']}），请稍后重试或调大并发数量") from exc


def _release_gate() -> None:
    gen_concurrency.release()


# 瞬时错误才重试。超时、参数错误、节点报错都不重试——重跑一小时换一个同样的错，
# 只会让用户多等一倍时间。
TRANSIENT_HINTS = (
    "outofmemory", "out of memory", "allocation on device",
    "cuda error", "connection refused", "connection reset", "connection aborted",
    "temporarily unavailable", "connectionerror", "max retries exceeded",
)


def _transient(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(hint in text for hint in TRANSIENT_HINTS)


def _task_path(task_id: str):
    return config.TASK_DIR / f"{task_id}.json"


def _persist(task: dict) -> None:
    try:
        config.TASK_DIR.mkdir(parents=True, exist_ok=True)
        target = _task_path(task["id"])
        tmp = target.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(task, handle, ensure_ascii=False)
        os.replace(tmp, target)
    except OSError:
        return


def _push_event(task: dict, note: str, status: str = "", **extra) -> None:
    """往任务里追加一步流水（提交 → 排队 → 提交远端 → 运行 → 收尾）。

    只记「有意义的状态变化或人工说明」，不记每次进度轮询：`_update` 里只有
    状态真的变了（或显式传了 `event=`）才落到这里，否则每秒一条，翻两页全是噪声。
    """
    events = task.get("events")
    if not isinstance(events, list):
        events = task["events"] = []
    item = {"at": round(time.time(), 3),
            "status": status or str(task.get("status") or ""),
            "note": str(note or "")[:300]}
    item.update(extra)
    events.append(item)
    del events[:-EVENT_LIMIT]


def _prune() -> None:
    if not config.TASK_DIR.is_dir():
        return
    files = sorted(config.TASK_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)
    for path in files[:-MAX_PERSISTED]:
        try:
            path.unlink()
        except OSError:
            pass


def _heal_degraded(task: dict) -> dict:
    """历史记录纠偏：兜底产物曾被写成 succeeded，读到就改判 failed。

    产物留着（还能下载），但状态不能再说「成功」——云端那次确实没跑。
    只在读盘时做一次并落盘，不做定时扫描。
    """
    result = task.get("result")
    if str(task.get("status") or "") != "succeeded" or not isinstance(result, dict):
        return task
    if not result.get("degraded"):
        return task
    reason = str(result.get("degraded_reason") or "云端没有产出")
    task["status"] = "failed"
    task["error"] = str(task.get("error") or "") or "云端没有产出：%s" % reason[:300]
    _push_event(task, "兜底产物不计成功，改判失败", "failed")
    try:
        _persist(task)
    except Exception as exc:  # noqa: BLE001 - 落盘失败不该让任务读不出来
        diag.note("tasks.heal_degraded", exc, detail=str(task.get("id") or ""))
    return task


def get(task_id: str) -> Optional[dict]:
    with LOCK:
        task = TASKS.get(task_id)
        if task:
            return dict(task)
    path = _task_path(task_id)
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            task = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    # 服务重启后内存里没有这个任务：查 ComfyUI 历史把它收尾，否则前端会一直等到超时。
    if task.get("status") in ("queued", "submitting", "running"):
        if task.get("remote_task_id"):
            # 云端通道（RunningHub）已下线，历史任务接不回来：如实判失败，
            # 别让它在列表里永远「运行中」骗人。
            task = _finish_offline_task(task)
        else:
            recovered = _recover(task)
            if recovered:
                return _heal_degraded(recovered)
    return _heal_degraded(task)


def _finish_offline_task(task: dict) -> dict:
    """把「云端通道已下线」的历史任务收尾成失败（只改状态，产物与审计记录原样保留）。"""
    task = dict(task)
    task["status"] = "failed"
    task["error"] = str(task.get("error") or "") or "云端通道已下线（RunningHub 已移除），这条任务无法再接回"
    task["finished_at"] = task.get("finished_at") or task.get("updated_at") or 0
    try:
        _persist(task)
    except Exception as exc:  # noqa: BLE001 - 落盘失败不该让历史任务读不出来
        diag.note("tasks.offline_task", exc, detail=str(task.get("id") or ""))
    return task


def _abandon(task: dict, reason: str) -> dict:
    """把「没人会再推进它」的任务收尾成失败，并把快照一起收掉。

    `interrupted` 让前端与审计能区分「跑挂了」和「服务重启把它弄丢了」——
    后者重试一次就好，不该被当成模型/模板的问题去查。
    """
    task.update(status="failed", error=reason, finished_at=time.time(), interrupted=True)
    _push_event(task, reason, "failed", interrupted=True)
    _persist(task)
    with LOCK:
        TASKS.setdefault(task["id"], task)
    snapshot_id = str(task.get("snapshot_id") or "")
    if snapshot_id:
        try:
            snapshots.attach_result(snapshot_id, status="failed", error=reason)
        except Exception:  # noqa: BLE001 - 快照收尾失败不影响任务状态
            pass
    return task


def _recover(task: dict) -> Optional[dict]:
    """从 ComfyUI 历史接回一个「内存已丢失」的任务。失败一律返回 None，不影响查询。

    只有「不在内存里」的任务才会走到这里 —— 内存里有条目说明本次进程的线程还在推进它，
    绝不能被当成僵尸收掉。三种情况：
      ① 连 ComfyUI 的 prompt_id 都没拿到：进程死在组图/提交之间 → 直接判中断；
      ② 有 prompt_id 但 ComfyUI 历史里没有：还在队列里就继续等，队列和历史都没有
         说明它随 ComfyUI 一起重启没了 → 判中断；
      ③ 历史里跑完了：按成功/失败收尾。
    """
    prompt_id = str(task.get("prompt_id") or "")
    if not prompt_id:
        if str(task.get("status") or "") == "submitting":
            # 提交请求已经发出、只是没等到 prompt_id 就断了（进程被杀 / 网络中断）。
            # 这时说「没提交」是错的，自动重投更错：ComfyUI 那边可能正在跑，
            # 重投就是同一份活儿跑两遍，付费渠道还要付两次钱。只能如实标「状态未知」。
            return _abandon(
                task, "提交状态未知：请求已发出但没收到任务号。"
                      "请先到 ComfyUI 队列核对是否已在执行，确认没有在跑再重新提交")
        return _abandon(task, "任务没跑到 ComfyUI 就中断了（服务重启 / 进程退出），请重新提交")
    try:
        entry = comfy.history(prompt_id)
    except Exception:  # noqa: BLE001 - ComfyUI 可能没起来：查不了 ≠ 判死
        return None
    if not entry:
        # 历史里没有：先看它是不是还在 ComfyUI 的队列里（正在跑的任务不会进 history）
        try:
            queued = comfy.queue_position(prompt_id)
        except Exception:  # noqa: BLE001
            return None
        if queued:
            return None
        return _abandon(
            task,
            "ComfyUI 里查不到这次提交（队列与历史都没有，通常是它重启过），任务已中断，请重新提交")
    verdict = comfy_result.judge(entry)
    if verdict["state"] == comfy_result.PENDING:
        # 还在跑（或 history 有条目但 completed=false）。返回 None 表示「下次再查」。
        return None
    if verdict["state"] in (comfy_result.FAILED, comfy_result.CANCELLED,
                            comfy_result.UNAVAILABLE):
        # UNAVAILABLE（跑完了但没有文件输出）也收在这一支：原来它落到
        # 「outputs 为空 → 返回 None」，任务永远停在 running，前端转圈到天荒地老。
        task.update(status="failed", finished_at=time.time(), error=verdict["reason"])
    else:
        try:
            request = task.get("request") or {}
            if not request.get("type"):
                # 老任务文件没存 request：至少把类型补上，产物前缀才不会退化成 comfy_
                request = dict(request, type=task.get("type") or "comfy")
            result = task_outputs.collect({}, entry, request, snapshot_id=str(task.get("snapshot_id") or ""),
                              task_id=str(task.get("id") or ""))
        except Exception:  # noqa: BLE001 - 下载失败就保持原状，下次再试
            return None
        task.update(status="succeeded", result=result, error="", finished_at=time.time())
        _attach_snapshot(task, result)
    _persist(task)
    with LOCK:
        TASKS.setdefault(task["id"], task)
    return task


def submit(request: dict) -> dict:
    task_id = f"task_{uuid.uuid4().hex}"
    stamp = time.time()
    task = {
        "id": task_id,
        "task_id": task_id,
        "type": str(request.get("type") or "comfy"),
        "provider": str(request.get("provider") or ""),
        "model_id": str(request.get("model_id") or ""),
        "status": "queued",
        "created_at": stamp,
        "updated_at": stamp,
        "workflow_json": request.get("workflow_json") if not isinstance(request.get("workflow_json"), dict) else "(inline)",
        "prompt_id": "",
        "snapshot_id": "",
        "request": _slim_request(request),
        "result": None,
        "error": "",
        "events": [],
    }
    _push_event(task, "已提交，任务进入队列（异步执行）", "queued")
    with LOCK:
        TASKS[task_id] = task
    _persist(task)
    threading.Thread(target=_run, args=(task_id, dict(request)), daemon=True).start()
    return {"task_id": task_id, "status": "queued"}


def _merged() -> dict[str, dict]:
    """内存 + 落盘合并成一张表；落盘里「上次进程留下的进行中」先尝试接回。

    接回这一步必须在列表入口做：任务中心是用户最先看到的地方，
    在这里显示一个永远不动的「运行中」，比显示「已中断」更误导。
    """
    rows: dict[str, dict] = {}
    with LOCK:
        for task in TASKS.values():
            rows[str(task.get("id"))] = dict(task)
    if config.TASK_DIR.is_dir():
        for path in config.TASK_DIR.glob("*.json"):
            if path.stem not in rows:
                try:
                    rows[path.stem] = _heal_degraded(json.loads(path.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    continue
    with LOCK:
        live = set(TASKS)
    for task_id, task in list(rows.items()):
        if task_id in live:
            continue
        if str(task.get("status") or "") not in ("queued", "submitting", "running"):
            continue
        recovered = get(task_id)      # 内部走 _recover：能接回就接回，接不回来就判中断
        if recovered:
            rows[task_id] = recovered
    return rows


def list_recent(model_id: str = "", limit: int = 20,
                node_id: str = "", canvas_id: str = "") -> list[dict]:
    """最近任务（任务审计的主动入口）：内存 + data/tasks 落盘合并，按创建时间倒序。

    每行自带耗时与审计（报文已脱敏截断）——排错就靠这一屏，不用再逐个任务查。

    `node_id` / `canvas_id` 取自提交时的 snapshot（画布点生成一定会带）：
    外部 agent 点完「生成」只知道自己动了哪个节点，按模型 id 反查会漏掉
    内置模板任务（它们的 model_id 是模板名，见 gen_api.submit 的旧契约分支）。
    """
    rows = _merged()
    want = str(model_id or "").strip()
    want_node = str(node_id or "").strip()
    want_canvas = str(canvas_id or "").strip()
    items = []
    for task in rows.values():
        if want and _row_model_id(task) != want:
            continue
        snap = (task.get("request") or {}).get("snapshot") or {}
        if want_node and str(snap.get("node_id") or "") != want_node:
            continue
        if want_canvas and str(snap.get("canvas_id") or "") != want_canvas:
            continue
        items.append(_audit_row(task))
    items.sort(key=lambda t: -(t.get("created_at") or 0))
    return items[: max(1, min(50, int(limit or 20)))]


def _row_model_id(task: dict) -> str:
    mid = str(task.get("model_id") or "")
    if mid:
        return mid
    return str(((task.get("request") or {}).get("params") or {}).get("model") or "")


def _audit_row(task: dict) -> dict:
    started = task.get("started_at") or 0
    finished = task.get("finished_at") or 0
    created = task.get("created_at") or 0
    return {
        "id": task.get("id"),
        "task_id": task.get("task_id") or task.get("id"),
        "status": task.get("status"),
        "type": task.get("type"),
        "provider": task.get("provider") or "",
        "model_id": _row_model_id(task),
        # 提交时挂的来源（画布点生成带 canvas_id / node_id / segment_id）：
        # 外部 agent 点完生成后要按节点查「这条任务」，只认模型 id 会漏掉
        # 内置模板任务。列表行带出来，调一次 list 就够。
        "node_id": str(((task.get("request") or {}).get("snapshot") or {}).get("node_id") or ""),
        "canvas_id": str(((task.get("request") or {}).get("snapshot") or {}).get("canvas_id") or ""),
        "prompt": str((task.get("request") or {}).get("prompt") or "")[:120],
        "created_at": created,
        "queued_s": (max(0, round(started - created)) if started and created else None),
        # 中断任务的 finished_at 是「服务重启后我们补记的」，减出来那一段不是真的跑过：
        # 报了反而让人以为它跑了 46 分钟。中断的任务不给运行时长。
        "run_s": (None if task.get("interrupted")
                  else (round(finished - started) if finished and started else None)),
        # 重试痕迹：被闸门/瞬时错误拖过的任务，光看 run_s 会以为是「跑得慢」
        "attempt": task.get("attempt"),
        "retry_count": task.get("retry_count"),
        "error": str(task.get("error") or "")[:300],
        # 「服务重启把它丢了」要和「跑挂了」分开：前者重提一次就好，
        # 后者才需要查模型/模板。前端据此选状态文案与颜色。
        "interrupted": bool(task.get("interrupted")),
        # comfy-local 是 provider 类别（相对 h3 / 模型接入登记的厂商），不是机器位置：
        # 同一类任务可以落在本机，也可以落在云端执行端。真正跑在哪看 endpoint，
        # 列表不带这个字段的话，前端只能显示「本地 ComfyUI 任务」——云端任务被误读。
        "endpoint": str(task.get("endpoint") or ""),
        # ComfyUI 任务的报文留痕在快照里（工作流 + 参数），列表没审计时给这个 id
        "snapshot_id": str(task.get("snapshot_id") or ""),
        "audit": task.get("audit") or {},
        # 成功任务带出产物 URL（不整份 result：workflow_json/items 太重）。
        # 模型应用页「最近任务」点选后靠它把生图结果往右侧大图区回放。
        "result_preview": _result_preview(task),
    }


def _result_preview(task: dict) -> dict:
    """历史行里的产物速览：分类 URL 列表，供前端渲染回放，不含工作流/参数原文。"""
    result = task.get("result") or {}
    if not isinstance(result, dict):
        return {}
    preview = {}
    for key in ("images", "videos", "audios", "texts", "files"):
        urls = [u for u in (result.get(key) or []) if isinstance(u, str) and u]
        if urls:
            preview[key] = urls[:8]
    return preview


def _slim_request(request: dict) -> dict:
    """任务文件里保存的请求副本：够审计、够人工重跑，不含整份 workflow。"""
    workflow_json = request.get("workflow_json")
    return {
        "type": request.get("type") or "",
        "provider": request.get("provider") or "",
        "model_id": request.get("model_id") or "",
        "client_id": request.get("client_id") or "",
        "prompt": request.get("prompt") or "",
        "params": request.get("params") or {},
        "vars": request.get("vars") or {},
        # 生成工具里用户实际选的那份选项：params 是「展开/写回后」的契约变量，
        # resolution 已被换成 width/height、output_route 更是只存在于顶层 request，
        # 没有这份原始值，画布就只知道像素、不知道用户选的是「9:16 + 1K」。
        "ui_options": request.get("ui_options") or {},
        "output_route": request.get("output_route") or "",
        # 静音出片（workflows._strip_output_audio 消费）：留档才能重放出一样的无声片
        "mute_audio": request.get("mute_audio") or False,
        "workflow_json": workflow_json if isinstance(workflow_json, str) else "(inline)",
        "snapshot": request.get("snapshot") or {},
    }


TERMINAL = ("succeeded", "failed", "cancelled")


# ------------------------- 任务记录（任务中心） -------------------------
#
# 一张表管两条执行路径（本机 ComfyUI / 外部 API），前端只认这一份结构：
#   row     —— 列表行：什么时候提的、发给谁、成没成、跑了多久、花了多少
#   detail  —— 详情：入参（含最终 workflow）、出参（产物 + usage）、审计报文、流水
#
# 「所有任务都是异步任务」体现在这里：提交即返回 task_id，进度与结果都靠这张表，
# 没有任何一条路径是「同步等结果再返回」。

def source_of(task: dict) -> str:
    """执行端归类：external（第三方 REST）/ cloud（已下线的云端通道，只有旧任务）/ local（本机 ComfyUI）。

    「模型接入」登记的模型（protocol-v2）在展示上等同 external：都是打厂商接口、
    都要等对方队列、都可能按次计费。差别只在执行器走哪条代码，不该让任务中心多一列。
    """
    remote = str(task.get("remote_provider") or "")
    if remote in ("external", "protocol-v2"):
        return "external"
    # runninghub 只在历史任务里还留着（通道 2026-11-22 已下线），照旧归到「云端」，
    # 免得老记录被重新分类成本机任务。
    if remote == "runninghub":
        return "cloud"
    result = task.get("result") or {}
    kind = str(result.get("provider") or result.get("type") or "")
    if kind == "external":
        return "external"
    if kind == "runninghub":
        return "cloud"
    provider = str(task.get("provider") or "")
    if provider in ("external", "protocol-v2"):
        return "external"
    if provider == "runninghub":
        return "cloud"
    # 剩下的都是自托管 ComfyUI（provider=comfy-local）。跑在本机还是云端执行端，
    # 看任务落下的 endpoint：它是执行池 lease.target.base。老任务没这个字段，
    # 继续算本机——不能凭空把历史记录改头换面。
    if _remote_endpoint(task.get("endpoint")):
        return "comfy-cloud"
    return "local"


def _remote_endpoint(endpoint: Any) -> bool:
    """endpoint 是不是一台远程 ComfyUI（不是 127.0.0.1 / localhost）。"""
    value = str(endpoint or "").strip()
    if not value:
        return False
    host = re.split(r"^https?://", value, maxsplit=1)[-1].split("/")[0].split(":")[0].lower()
    return host not in ("127.0.0.1", "localhost", "::1", "")


def cost_of(task: dict) -> float:
    """这次任务花了多少（积分/额度）。各家字段名不同，按 COST_KEYS 依次找。"""
    candidates = [(task.get("result") or {}).get("usage")]
    audit = task.get("audit")
    if isinstance(audit, dict) and isinstance(audit.get("response"), dict):
        candidates.append(audit["response"].get("usage"))
    for usage in candidates:
        if not isinstance(usage, dict):
            continue
        for key in COST_KEYS:
            try:
                value = float(usage.get(key))
            except (TypeError, ValueError):
                continue
            if value:
                return round(value, 2)
    return 0.0


def _elapsed_of(task: dict) -> Optional[float]:
    started = task.get("started_at") or 0
    finished = task.get("finished_at") or 0
    if started and finished:
        return round(finished - started, 1)
    if started and str(task.get("status") or "") in ("submitting", "running"):
        return round(time.time() - started, 1)
    return None


def _refs_of(request: dict) -> list[dict]:
    """入参里的参考素材：画布传的是文件名，外部渠道可能已经是 URL。"""
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    raw = params.get("images") or params.get("refs") or []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            out.append({"kind": "image", "name": item.split("/")[-1], "src": item})
        elif isinstance(item, dict):
            src = str(item.get("url") or item.get("name") or item.get("path") or "")
            out.append({"kind": str(item.get("kind") or "image"),
                        "name": src.split("/")[-1], "src": src})
    return out[:24]


def _live_progress(task: dict) -> dict:
    """运行中的任务取一次实时进度。

    外部 / 云端由执行器自己把 `progress` 回写进任务；本机 ComfyUI 没有持久化进度，
    只能现查队列。**只在有活跃任务时才查**（通常 0～2 条），不会把列表拖慢。
    """
    status = str(task.get("status") or "")
    progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
    if status not in ("queued", "submitting", "running"):
        return {}
    prompt_id = str(task.get("prompt_id") or "")
    if not prompt_id or task.get("remote_provider"):
        return progress
    try:
        return comfy.progress(prompt_id) or progress
    except Exception:  # noqa: BLE001 - 进度查不到不该让列表 500
        return progress


def progress_text(task: dict, progress: dict) -> str:
    """一句话说清「现在卡在哪」：排队第几位 / 等第三方 / 执行端没响应。"""
    status = str(task.get("status") or "")
    progress = progress or {}
    if status == "queued":
        pos = int(progress.get("queue_position") or 0)
        return ("排队中 · 前面还有 %d 个" % pos) if pos > 0 else "排队中"
    if status == "submitting":
        return str(progress.get("text") or "正在提交")
    if status == "running":
        if progress.get("remote"):
            return str(progress.get("text") or "第三方生成中")
        if progress.get("state") == "offline":
            return "执行端无响应"
        pos = int(progress.get("queue_position") or 0)
        if pos > 0:
            return "排队中 · 前面还有 %d 个" % pos
        # WS 采样进度（progress_hub）：有百分比就报百分比，没有再退回笼统的「执行中」。
        # total=0 说明这份工作流没估出步骤计划，只有最大节点百分比，报粗一点。
        percent = progress.get("percent")
        if percent:
            step, total = int(progress.get("step") or 0), int(progress.get("total") or 0)
            detail = "（第 %d/%d 步）" % (step, total) if total else ""
            return "执行中 · %d%%%s" % (round(percent * 100), detail)
        return "执行中"
    return ""


def _preview_of(task: dict, progress: dict) -> Optional[dict]:
    """生成过程的实时预览帧：有帧才给地址，`seq` 当缓存版本号。

    帧是 ComfyUI 采样途中推过来的小图（progress_hub → preview_frames 落盘），
    只有本地 ComfyUI 链路有；云端 / 第三方没有这一路，返回 None 前端就不显示。
    """
    frame = (progress or {}).get("preview")
    prompt_id = str(task.get("prompt_id") or "")
    seq = int(frame.get("seq") or 0) if isinstance(frame, dict) else 0
    if not prompt_id or seq <= 0:
        return None
    return {"seq": seq, "url": f"/api/gen/preview/{prompt_id}?v={seq}"}


def row_of(task: dict, *, name: str = "") -> dict:
    status = str(task.get("status") or "")
    source = source_of(task)
    created = task.get("created_at") or 0
    started = task.get("started_at") or 0
    finished = task.get("finished_at") or 0
    result = task.get("result") or {}
    progress = _live_progress(task)
    return {
        "task_id": task.get("task_id") or task.get("id"),
        "id": task.get("id"),
        "status": status,
        "status_label": STATUS_LABEL.get(status, status),
        # 服务重启弄丢的那条：和「跑挂了」分开，重提一次就好，不该去查模板
        "interrupted": bool(task.get("interrupted")),
        "cancelled": bool(task.get("cancelled")),
        "source": source,
        "source_label": SOURCE_LABEL.get(source, source),
        # 云端 ComfyUI 的来源徽标要带地址，否则「云端」和「本机」在屏幕上一样含糊
        "endpoint": str(task.get("endpoint") or ""),
        "type": task.get("type") or "",
        "model_id": _row_model_id(task),
        "name": name or task.get("workflow_name") or _row_model_id(task) or "画布任务",
        "prompt": str((task.get("request") or {}).get("prompt") or "")[:160],
        "created_at": created,
        "started_at": started,
        "finished_at": finished,
        "queued_s": (max(0, round(started - created)) if started and created else None),
        # 中断任务的 finished_at 是「重启后补记的」，减出来不是真跑过的时间
        "run_s": (None if task.get("interrupted")
                  else (round(finished - started) if finished and started else None)),
        "elapsed_s": _elapsed_of(task),
        "cost": cost_of(task),
        "attempt": task.get("attempt"),
        "retry_count": task.get("retry_count"),
        "error": str(task.get("error") or "")[:300],
        "remote_task_id": str(task.get("remote_task_id") or ""),
        "snapshot_id": str(task.get("snapshot_id") or ""),
        "outputs": list(result.get("outputs") or [])[:8],
        "progress": progress,
        "progress_text": progress_text(task, progress),
        # 生成过程预览帧（本地 ComfyUI 才有）；前端按 node_id 把图叠在对应节点上
        "preview": _preview_of(task, progress),
        "node_id": str(((task.get("request") or {}).get("snapshot") or {}).get("node_id") or ""),
        # 「重新生成」：本地靠快照原样重跑，远端靠留存的入参重发
        "can_retry": bool(task.get("snapshot_id") or source in ("external", "cloud")),
    }


def search(*, q: str = "", status: str = "", source: str = "", since: float = 0.0,
           until: float = 0.0, limit: int = 20, offset: int = 0) -> dict:
    """任务中心列表：关键词 / 状态 / 来源 / 时间范围，返回当页 + 汇总。

    汇总按**过滤后的全集**算（不是当页），否则「计费合计」翻页就变，等于没算。
    """
    rows = _merged()
    items = [row_of(task) for task in rows.values()]

    keyword = str(q or "").strip().lower()
    if keyword:
        words = [w for w in keyword.split() if w]

        def hit(row: dict) -> bool:
            blob = " ".join(str(row.get(key) or "") for key in
                            ("task_id", "model_id", "name", "prompt", "error", "remote_task_id")).lower()
            return all(word in blob for word in words)
        items = [row for row in items if hit(row)]

    want_status = {s.strip() for s in str(status or "").split(",") if s.strip()}
    if want_status:
        # active 是伪状态：用户关心的是「还在跑的那几条」，不该让他自己拼三个值
        if "active" in want_status:
            want_status |= {"queued", "submitting", "running"}
            want_status.discard("active")
        items = [row for row in items if row["status"] in want_status]

    want_source = str(source or "").strip()
    if want_source:
        items = [row for row in items if row["source"] == want_source]

    if since:
        items = [row for row in items if (row.get("created_at") or 0) >= since]
    if until:
        items = [row for row in items if (row.get("created_at") or 0) <= until]

    items.sort(key=lambda row: -(row.get("created_at") or 0))
    summary = {
        "count": len(items),
        "by_status": {key: sum(1 for row in items if row["status"] == key)
                      for key in STATUS_LABEL},
        "active": sum(1 for row in items if row["status"] in ("queued", "submitting", "running")),
        "run_s": round(sum(row.get("run_s") or 0 for row in items), 1),
        "cost": round(sum(row.get("cost") or 0 for row in items), 2),
    }
    limit = max(1, min(100, int(limit or 20)))
    offset = max(0, int(offset or 0))
    return {"items": items[offset:offset + limit], "total": len(items),
            "limit": limit, "offset": offset, "summary": summary}


def detail(task_id: str) -> Optional[dict]:
    """任务详情：入参（含最终 workflow）+ 出参 + 审计报文 + 状态流水。"""
    task = get(task_id)
    if not task:
        return None
    request = task.get("request") if isinstance(task.get("request"), dict) else {}
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    snapshot_id = str(task.get("snapshot_id") or "")
    workflow: dict = {}
    if snapshot_id:
        try:
            workflow = snapshots.get_workflow(snapshot_id) or {}
        except Exception:  # noqa: BLE001 - 快照丢了不该让详情打不开
            workflow = {}
    io_in = {
        "model_id": _row_model_id(task),
        "type": task.get("type") or "",
        "workflow_name": task.get("workflow_name") or "",
        "prompt": request.get("prompt") or "",
        "params": request.get("params") or {},
        "vars": request.get("vars") or {},
        "ui_options": request.get("ui_options") or {},
        "output_route": request.get("output_route") or "",
        "mute_audio": request.get("mute_audio") or False,
        "refs": _refs_of(request),
        "workflow": workflow,
    }
    io_out = {
        "items": result.get("items") or [],
        "outputs": result.get("outputs") or [],
        "usage": result.get("usage") or {},
        "error": task.get("error") or "",
        "remote_task_id": str(task.get("remote_task_id") or ""),
        # 云端跑不成时回落到预览取片，产物是工作流里的历史成片——界面要如实说明
        "degraded": bool(result.get("degraded")),
        "note": str(result.get("note") or ""),
        "degraded_reason": str(result.get("degraded_reason") or ""),
    }
    return {
        "task": task,
        "row": row_of(task),
        "io": {"in": io_in, "out": io_out},
        "audit": task.get("audit") or {},
        "events": task.get("events") or [],
        "snapshot": {"snapshot_id": snapshot_id, "has_workflow": bool(workflow)},
    }


def resubmit(task_id: str) -> dict:
    """按记录再跑一次（任务中心「重新生成」）。

    - 本机 ComfyUI：走快照原样重跑（素材先对齐，seed 用当时那个）；
    - 外部 / 云端：用留存的入参重发，模型与参数都取自当时那条记录。
    拿不到可复现的输入就抛 ValueError，让接口回 409 并说清楚缺什么。
    """
    task = get(task_id)
    if not task:
        raise ValueError("任务不存在，可能服务已重启或记录已过期")
    source = source_of(task)
    snapshot_id = str(task.get("snapshot_id") or "")
    if source == "local" and snapshot_id:
        return snapshots.rerun(snapshot_id, {"label": "rerun of %s" % task_id})
    request = task.get("request") if isinstance(task.get("request"), dict) else {}
    model_id = _row_model_id(task)
    if source in ("external", "cloud") and model_id:
        params = dict(request.get("params") or {})
        params.setdefault("model", model_id)
        submitted = submit({
            "type": task.get("type") or "comfy",
            "provider": task.get("provider") or "",
            "model_id": model_id,
            "prompt": request.get("prompt") or "",
            "params": params,
            "ui_options": request.get("ui_options") or {},
            "output_route": request.get("output_route") or "",
            "mute_audio": request.get("mute_audio") or False,
            "snapshot": {"label": "rerun of %s" % task_id, "parent": snapshot_id or ""},
        })
        return {"task_id": submitted["task_id"], "snapshot_id": "", "seed": None,
                "media_checked": 0}
    raise ValueError("这条任务没留下可复现的入参（缺快照，也没有模型与参数），请回画布重新生成")


def _update(task_id: str, **patch) -> None:
    """改任务字段；状态真的变了（或调用方显式传了 `event=`）就补一条流水。

    `event` 不写进任务本身，只落进 events —— 它描述的是「为什么变」，不是字段。
    """
    note = patch.pop("event", None)
    with LOCK:
        task = TASKS.get(task_id)
        if not task:
            return
        # 取消之后不许后台线程把状态改回 running / succeeded：
        # 前端是按状态收尾的，跳回去会让它以为还在跑（甚至把取消说成失败重来一次）。
        if task.get("cancelled") and patch.get("status") not in (None, "failed", "cancelled"):
            patch.pop("status", None)
            if not patch:
                return
        before = task.get("status")
        task.update(patch)
        task["updated_at"] = time.time()
        after = task.get("status")
        if note or (after and after != before):
            _push_event(task, note or STATUS_LABEL.get(str(after), str(after)), str(after or ""))
        snapshot = dict(task)
    _persist(snapshot)


def _cancel_requested(task_id: str) -> bool:
    with LOCK:
        task = TASKS.get(task_id)
        return bool(task and task.get("cancelled"))


def cancel(task_id: str) -> Optional[dict]:
    """取消一个生成任务。已经结束的任务按幂等处理，不报错。

    状态落成 `failed` 而不是 `cancelled`，是**故意的**：
    前端的 waitTask 只认 succeeded / failed（那是上游代码，R3 不许改），
    写 `cancelled` 它会当作"还没完"继续每秒轮询，一直转到 4000 次为止——
    等于把后端的等待搬到了前端。取消标记另存在 `cancelled: true` 上，审计够用。

    先落状态再通知 ComfyUI：反过来的话，通知期间前端来查还是 running，
    用户会以为没点上而重复点。
    """
    with LOCK:
        task = TASKS.get(task_id)
    if not task:
        # 服务重启过：内存里没有这个任务，但磁盘上有。不捞的话用户点取消会拿到 404，
        # 那条"卡住"的任务就永远卡着——正是这个功能要解决的场景。
        # 放在锁外取：get() 里可能走 _recover 连 ComfyUI，别把整张任务表堵住。
        task = get(task_id)
        if not task:
            return None
    with LOCK:
        task = TASKS.get(task_id) or task
        TASKS[task_id] = task
        if task.get("status") in TERMINAL:
            return dict(task)
        prompt_id = str(task.get("prompt_id") or "")
        task["status"] = "failed"
        task["cancelled"] = True
        task["error"] = "已取消"
        task["finished_at"] = time.time()
        task["updated_at"] = task["finished_at"]
        _push_event(task, "用户取消（已通知执行端停止）", "failed", cancelled=True)
        snapshot = dict(task)
    _persist(snapshot)

    # 云端任务没有取消接口：只停本地等待（轮询循环会看到 cancelled），别去连 ComfyUI 白等一次超时
    if task.get("remote_provider"):
        detail = {"remote": "云端任务无取消接口，已停止本地等待；平台侧仍会跑完并计费"}
    else:
        detail = comfy.cancel_prompt(prompt_id)
    _update(task_id, cancel_detail=detail)
    return get(task_id)


def _close_cancelled(snapshot_id: str) -> None:
    """把跑片快照也收成"已取消"，别让它永远挂在运行中。"""
    if not snapshot_id:
        return
    try:
        snapshots.attach_result(snapshot_id, status="failed", error="已取消")
    except Exception:  # noqa: BLE001
        pass


def _error_text(exc: Exception) -> str:
    """异常 → 给人看的一句话。

    `HTTPException` 的 `detail` 是 dict 时（契约校验、组装层都这样回报），starlette 的
    `__str__` 会拼成 `<状态码>: {'code': 'missing_required', ...}` —— 带单引号和大括号、
    中文说明埋在 dict 里，用户读不懂，也看不出该改哪个参数（2026-11-21 真机贴回来的
    就是这串）。detail 里本来就有 `message`，取它。
    """
    detail = getattr(exc, "detail", None)
    if detail is None or not hasattr(exc, "status_code"):
        return str(exc)
    if isinstance(detail, dict):
        message = str(detail.get("message") or "").strip()
        code = str(detail.get("code") or "").strip()
        if message:
            return f"{message}（{code}）" if code else message
        return json.dumps(detail, ensure_ascii=False)
    return str(detail)


def _run(task_id: str, request: dict) -> None:
    try:
        # 外部厂商与本地 ComfyUI 是两条完全不同的执行路径，但共用任务表、状态值与结果结构，
        # 前端 waitTask / pickOutputs / 取消按钮都不用改。
        provider = _remote_provider(request)
        if provider == "external":
            _update(task_id, started_at=time.time())
            from . import tasks_external
            tasks_external.run(task_id, request, update=_update, cancel_requested=_cancel_requested)
            return
        if provider == "protocol-v2":
            # 「模型接入」登记的模型：协议 v2 负责提交与轮询，执行器只做任务账与产物落盘
            _update(task_id, started_at=time.time())
            from . import tasks_provider
            tasks_provider.run(task_id, request, update=_update, cancel_requested=_cancel_requested)
            return
        # 两层闸门，顺序不能反：
        #   1) 全局执行位（模式 + 并发数量）——这台服务同时往所有执行端压几条；
        #   2) 插件执行池——选哪台端点、以及每台自己接几条（多 URL / 多执行端并发）。
        # 改造前两者是二选一：走池就不受全局闸门约束，于是「串行」在配了池以后
        # 悄悄失效，多台机器会一起被压满。现在是总闸套分闸，串行对所有执行端都算数。
        if not _acquire_gate(task_id):
            return                              # 排队期间被取消：不占显存、不提交
        lease = None
        failed = False
        try:
            lease = exec_pool.acquire_for(request, lambda: _cancel_requested(task_id))
            if lease is None and _cancel_requested(task_id):
                return                          # 池里排队期间被取消
            # 排到闸门才算「开始执行」：started_at 之前的时间（含等闸门）全算排队耗时。
            # 放在线程启动时写的话，被闸门挡住的那条任务审计里也是 queue_s=0，
            # 看起来像「没排队」，排障时正好把最该看的那段藏起来了。
            _update(task_id, started_at=time.time(),
                    endpoint=(lease.target.get("base") if lease else ""))
            if lease:
                comfy.bind_target(lease.target)
            try:
                _run_local(task_id, request)
            except Exception:
                failed = True
                raise
            finally:
                if lease:
                    comfy.clear_target()
        finally:
            # 先还端点位，再还总闸：反过来的话，总闸放进来的一条可能被池挡住，
            # 白白占着一个本该给别的任务用的执行位。
            if lease:
                exec_pool.release(lease, failed=failed)
            _release_gate()
    except Exception as exc:  # noqa: BLE001 - 任务失败需要原样回传前端
        # 「还没提交就失败」单独留痕：这类错误没有 ComfyUI 报文，前端只会显示
        # 「这条执行链路没有留痕报文」，用户看不出是配置问题还是服务坏了。
        # 记一条 diagnosis，失败面板据此换成「改配置，不是重试」。
        text = _error_text(exc)
        patch: dict = {}
        if error_hints.stage_of(text):
            current = get(task_id) or {}
            if not current.get("prompt_id"):
                audit = dict(current.get("audit") or {})
                audit["diagnosis"] = {
                    "stage": "preflight",
                    "kind": "config",
                    "message": text[:800],
                }
                patch["audit"] = audit
        _update(task_id, status="failed",
                error=error_hints.with_hint(text), finished_at=time.time(),
                event="失败：%s" % text[:160], **patch)
    finally:
        _prune()


def _run_local(task_id: str, request: dict) -> None:
    """本地 ComfyUI 执行：瞬时错误（OOM / 连接被拒）重试，其余直接抛给 _run 收尾。

    每次重试都重新组图、重新落快照、重新提交：崩溃的那一条在 ComfyUI 里已经废了，
    没有「断点续跑」这回事。上一个 prompt_id 会清掉，否则查询时可能接回那条废任务。
    """
    attempts = 1 + config.COMFY_RETRY
    for attempt in range(1, attempts + 1):
        try:
            _execute(task_id, request, attempt)
            return
        except Exception as exc:  # noqa: BLE001
            if attempt >= attempts or not _transient(exc):
                raise
            # OOM 重试前先让 ComfyUI 卸载模型：刚才那次就是它吃满显存导致的，
            # 原样重试等于把同一块石头再搬一次。队列里还有别人的任务时
            # free_memory 会自己跳过（不能为一家的重试搞挂别人的在跑任务）。
            if error_hints.is_oom(str(exc)):
                freed = comfy.free_memory(unload_models=True)
                note = ("OOM 后已请求卸载模型释放显存" if freed.get("ok")
                        else "OOM 后释放显存跳过：%s" % str(freed.get("reason") or "")[:120])
                _update(task_id, event=note)
            _update(task_id, status="queued", prompt_id="", error=str(exc)[:300],
                    retry_count=attempt, retry_reason=str(exc)[:120],
                    event="第 %d 次重试（%s）" % (attempt, str(exc)[:120]))
            time.sleep(min(5 * attempt, 15))


def _capture_snapshot(task_id: str, request: dict, workflow: dict, meta: dict) -> str:
    """落一张「吃进 ComfyUI 的那一份」快照；写失败只记一笔，绝不阻断生成。"""
    try:
        return snapshots.capture(request, workflow, meta, task_id=task_id)["snapshot_id"]
    except Exception as exc:  # noqa: BLE001
        _update(task_id, snapshot_error=str(exc)[:200])
        return ""


def _submit_workflow(task_id: str, workflow: dict, request: dict, meta: dict,
                     rewrites: Any, snapshot_id: str) -> tuple[str, dict, Any, str]:
    """提交；只在 ComfyUI 报「这个值不在我的清单里」时按它列的名字改一次再提。

    为什么值得自动做：那条报错本身就把候选清单带回来了（见 `comfy.value_repairs`），
    而清单是这台机器此刻真实的文件名。以前遇到这种情况只能让任务失败、用户自己去
    比对反斜杠和正斜杠——2026-11-28 就有一条 `FLUX2-IDEOGRAM4/flux2-vae.safetensors`
    卡了整张图。

    只改一次，且只改「挑得出唯一候选」的条目（`workflow_models.apply_repairs`）：
    第二次还被拒就把原始报错抛上去，重试不该变成猜谜。改了什么写进任务的
    `model_rewrites`，界面上有据可查；快照跟着重落，保证快照=真提交的那一份。
    """
    try:
        return comfy.submit(workflow, client_id="libtvs"), workflow, rewrites, snapshot_id
    except comfy.ComfyValidation as exc:
        fixed_wf, fixed = workflow_models.apply_repairs(
            workflow, comfy.value_repairs(exc.body))
        if not fixed:
            raise
        rewrites = list(rewrites or []) + fixed
        brief = "、".join("%s→%s" % (row["from"], row["to"]) for row in fixed)[:200]
        _update(task_id, model_rewrites=rewrites[:20],
                event="执行端不认 %d 处模型写法，已按它的候选清单改好后重提：%s"
                      % (len(fixed), brief))
        fresh = _capture_snapshot(task_id, request, fixed_wf, meta)
        return (comfy.submit(fixed_wf, client_id="libtvs"), fixed_wf, rewrites,
                fresh or snapshot_id)


def _execute(task_id: str, request: dict, attempt: int = 1) -> None:
    """单次执行：组图 → 快照 → 提交 → 轮询 → 收产物。

    失败时只把**本次**快照收成 failed 再往上抛，不写任务状态：
    重试场景下由 _run_local / _run 决定最终状态，避免前端看到一次假失败。
    """
    snapshot_id = ""
    try:
        workflow, meta = workflows.build_workflow(request)
        # 视频工作流补一个预览出口（解码完就出一帧，不等编码）：见 app/preview_inject.py。
        # 任何意外都原样返回，绝不因为挂预览让生成挂掉。
        workflow = preview_inject.attach_quietly(workflow)
        # 选中的执行端可能有自己的一套模型名（本机装了 200 个、云机是官方镜像那几十个）：
        # 组完图先按端点表改名，后面的占位符检查、模型体检、快照都看改名后的这一份。
        endpoint_id = workflow_models.current_endpoint_id()
        workflow = workflow_models.relocalize(workflow, endpoint_id)
        # 端点表只管「这台机器叫另一个名字」，管不了写法差异：工作流里是 Windows 的
        # `Moss\\x.safetensors`，跑在 Linux 上的 ComfyUI 只认 `Moss/x`——反斜杠那边
        # 不是分隔符。按执行端自己的候选清单反查一遍，把两种偏差（分隔符、子目录层数）
        # 一次对齐，剩下的才交给 ensure_known 判真假。
        workflow, rewrites = workflow_models.normalize_to_pool(workflow)
        if rewrites:
            _update(task_id, model_rewrites=rewrites[:20])
        # 占位符没配映射时提前报错，否则 ComfyUI 只回一句 "Value not in list"
        workflow_models.ensure_resolved(workflow)
        # 配了映射、但映射过去的文件名 ComfyUI 不认（改名/漏子目录/编码坏）同样提前报
        workflow_models.ensure_known(workflow, endpoint_id)
        # 模型名全绿不代表能跑：同一条工作流在本机装了节点包，云端官方镜像可能没装，
        # 提交过去只会得到含糊的 400 或静默跳过节点。按当前执行端的节点表提前核对。
        workflow_models.ensure_nodes(workflow, endpoint_id)
        # 快照必须在提交前落：这时拿到的就是「吃进 ComfyUI 的那一份」最终 workflow。
        # 快照写失败只记一笔，绝不阻断生成。
        snapshot_id = _capture_snapshot(task_id, request, workflow, meta)
        _update(task_id, status="submitting", snapshot_id=snapshot_id,
                workflow_name=meta.get("workflow_name", ""), attempt=attempt,
                event=("已组图并落快照 %s，正在提交 ComfyUI" % snapshot_id) if snapshot_id
                else "已组图，正在提交 ComfyUI（快照写入失败，不影响本次生成）")
        # 取消可能发生在排队期间：组图都要几秒，这时候提交上去就是白占一次显存
        if _cancel_requested(task_id):
            _close_cancelled(snapshot_id)
            return
        prompt_id, workflow, rewrites, snapshot_id = _submit_workflow(
            task_id, workflow, request, meta, rewrites, snapshot_id)
        comfy.mark_submitted(prompt_id)
        # 登记步骤计划：WS 读线程按它把各节点的采样进度加权成总百分比。
        # 登记失败不影响生成（快照已落，最坏情况是前端看不到百分比）。
        try:
            progress_hub.bind_plan(prompt_id, workflow)
        except Exception as exc:  # noqa: BLE001
            diag.note("progress_hub.bind_plan", exc, detail=prompt_id[:12])
        # prompt_id 拿到就立刻落盘，不等后面那几步。中间这段虽然只有几毫秒，
        # 但正好跨着「cancel 检查 + 状态切换」：进程在这里挂掉的话，
        # ComfyUI 那边在跑、我们这边没有 ID，只能判成「没提交」——同一份活儿
        # 用户会重投一次。先落 ID，最坏情况也只是任务卡在 submitting 被 _recover 接回。
        _update(task_id, prompt_id=prompt_id)
        if _cancel_requested(task_id):
            # 提交与取消撞上了：cancel() 拿到的 prompt_id 那时还是空的，这里补一刀
            comfy.cancel_prompt(prompt_id)
            _close_cancelled(snapshot_id)
            return
        _update(task_id, status="running", prompt_id=prompt_id,
                event="已提交 ComfyUI，任务号 %s" % prompt_id[:12])

        # 四档超时里的 poll / interval 由该插件的执行池决定；没配池就用全局值。
        times = (comfy.current_target() or {}).get("timeouts") or {}
        poll_timeout = float(times.get("poll") or config.COMFY_HISTORY_TIMEOUT)
        poll_interval = float(times.get("interval") or 1)
        # ComfyUI 重启会把排队中的任务一起丢掉：prompt_id 既不在队列也不在历史，
        # history() 永远返回 None，循环只能白等到一小时的超时上限 —— 这期间任务一直
        # 显示 running，还占着执行池名额，后面的任务全部排队不发车。
        # 所以每 LOST_CHECK_EVERY 秒核一次「它还在 ComfyUI 里吗」，连续两次都查不到才判
        # 中断：第一次可能是撞上「已提交、还没入队」的那道缝，不能一票定死。
        lost_checks = 0
        next_lost_check = time.time() + LOST_CHECK_EVERY
        entry = None
        deadline = time.time() + poll_timeout
        while time.time() < deadline:
            # 每秒看一次取消标记，不依赖 ComfyUI 是否配合：
            # 它整个掉线时这个循环会白等到一小时超时，那才是真正"卡住要一直等"。
            if _cancel_requested(task_id):
                comfy.cancel_prompt(prompt_id)
                _close_cancelled(snapshot_id)
                return
            entry = comfy.history(prompt_id)
            if entry:
                verdict = comfy_result.judge(entry)
                if verdict["state"] == comfy_result.PENDING:
                    # history 有条目 ≠ 跑完了：多节点工作流跑到一半就会写前面的输出，
                    # status.completed 明确为 false 时必须继续等，否则收上来的是半成品。
                    entry = None
                elif verdict["state"] in (comfy_result.FAILED, comfy_result.CANCELLED,
                                          comfy_result.UNAVAILABLE):
                    raise RuntimeError(verdict["reason"])
                else:
                    break
            elif time.time() >= next_lost_check:
                # 历史里没有它，才去看队列。有 history 条目说明它活着，不用多问。
                next_lost_check = time.time() + LOST_CHECK_EVERY
                where = comfy.queue_state(prompt_id)
                if where == "missing":
                    lost_checks += 1
                    if lost_checks >= 2:
                        raise RuntimeError(
                            "ComfyUI 里已经没有这个任务了（队列和历史都查不到，"
                            "通常是 ComfyUI 重启过），任务已中断，请重新提交")
                elif where != "unknown":
                    lost_checks = 0
                # unknown（队列读不到）什么也不做：查不了不等于它死了，继续等。
            time.sleep(poll_interval)
        if not entry:
            raise RuntimeError(f"ComfyUI 渲染超时（等待上限 {int(poll_timeout)}s）")

        result = task_outputs.collect(workflow, entry, request, snapshot_id=snapshot_id, task_id=task_id)
        _update(task_id, status="succeeded", result=result, error="", finished_at=time.time())
        if snapshot_id:
            try:
                snapshots.attach_result(snapshot_id, task_id=task_id, prompt_id=prompt_id,
                                        result=result)
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 - 原样往上抛，由调用方决定重试还是收尾
        if snapshot_id:
            try:
                snapshots.attach_result(snapshot_id, task_id=task_id, status="failed",
                                        error=str(exc)[:500])
            except Exception:  # noqa: BLE001
                pass
        raise


def _attach_snapshot(task: dict, result: dict) -> None:
    snapshot_id = str(task.get("snapshot_id") or "")
    if not snapshot_id:
        return
    try:
        snapshots.attach_result(snapshot_id, task_id=task.get("id", ""),
                                prompt_id=task.get("prompt_id", ""), result=result)
    except Exception:  # noqa: BLE001
        pass


def _remote_provider(request: dict) -> str:
    return str((request or {}).get("provider") or "").strip().lower()
