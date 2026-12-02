# -*- coding: utf-8 -*-
"""流水线执行：可整跑、可跑一段、可只跑一步，且随时能停在确认点。

为什么执行器要在后端
--------------------
前端跑这条链只有一个下场：用户切走窗口，`runTool` 的轮询和上下文一起消失，
回来看到半张画布，也没有任何地方记着「做到第几步、下一步该做什么」。
生成任务本来就落在后端队列里，编排留在前端只会让状态分裂成两份。

为什么要有确认点
----------------
这条链后半段每一步都在花钱：一条镜头几毛到几块，二十个镜头一次跑完，
跑错方向就是几十个废片，而用户是在**跑完之后**才发现资产勾错了。
所以每一步都能声明两个闸：`gate_before`（跑之前确认参数）与
`gate_after`（跑完之后确认产物）。闸一开，run 就停在 `awaiting`，
人不动它就一直等 —— 等不是失败，是设计。

为什么单步与整跑是同一套逻辑
----------------------------
「从这里跑到那里」就能表达所有需求：
整跑 = 起点 0、终点不设；跑一段 = 起点 i、终点 j；只跑一步 = 起点 i、终点 i。
多一套 `run_one` 分支只会让两边的停止条件慢慢长歪。

状态分两层，别混
----------------
`step.status` 只回答「执行到哪了」（pending / running / done / failed / skipped / stale），
`step.waiting` 只回答「在等谁」（空 / params / result）。把「等确认」塞进 status 的话，
前端分不清「这步还没跑」和「这步跑完了等你点头」，而这两件事的操作完全不同。
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time
import uuid
from typing import Any, Callable

from . import config

VERSION = 1
RUN_ID_RE = re.compile(r"^run_[a-z0-9]{6,32}$")

# run 级状态。awaiting 是「停着等人」，不是异常；paused 是「用户主动停」。
RUN_STATES = ("pending", "running", "awaiting", "paused", "done", "failed", "cancelled")
# 步级状态：只描述执行进度，不描述等待。
STEP_STATES = ("pending", "running", "done", "failed", "skipped", "stale")
KIND_LABEL = {"text": "文本", "image": "图像", "video": "视频", "compose": "合成"}

MAX_LOG = 240          # 事件流上限：再长前端也不会读完，只是把 JSON 撑大
MAX_ARTIFACT_CHARS = 200_000   # 单步产物上限，挡住模型偶尔把整篇剧本回显
MAX_PARAMS_CHARS = 20_000
MAX_SOURCE = 60_000    # 剧本原文上限：一部短剧塞得下，再多该拆成两趟跑

# 过程流（trace）：一行一个事件，只追加不重写。
#
# 为什么不能塞进 run JSON 的 log 里
# -------------------------------
# run JSON 带着每一步的产物正文（一部短剧的资产清单 + 分镜就十几万字），
# 每次落盘都是「整份序列化 + fsync」。模型输出是一段一段来的，若每段都 save，
# 一步就要重写几百次几十万字的文件 —— 盘和 CPU 全耗在这上面，界面反而更卡。
# 所以过程走 append-only 的旁路文件：写一行是 O(1)，读是「从上次的位置往后读」。
TRACE_SUFFIX = ".trace.ndjson"
TRACE_MAX_BYTES = 4 * 1024 * 1024   # 单次执行的过程上限，超了只留状态不再留正文
TRACE_LINE = 2000                   # 单行正文上限：防止某个执行器把整幅图当文本吐
PREVIEW_CHARS = 6000                # 面板里产物预览的长度：够看对不对，不够看全文


class PipelineError(Exception):
    """配置或状态不允许这次操作。自带 HTTP 状态码，接口层直接用。

    不在这儿定码、让接口层猜字符串的话，「没这个 run」会被当成 400，
    前端就没法把「你点错了」和「状态不对」分开提示。
    """

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class RunnerMissing(PipelineError):
    """这一类步骤还没有执行器。是「还没接」，不是「跑错了」。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, status=409)


# ---------------------------------------------------------------- 落盘

def root():
    return config.DATA_DIR / "pipeline_runs"


def path_of(run_id: str):
    if not RUN_ID_RE.match(str(run_id or "")):
        raise PipelineError("run id 不合法")
    return root() / f"{run_id}.json"


def _atomic(path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".run-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load(run_id: str) -> dict:
    file = path_of(run_id)
    if not file.is_file():
        raise PipelineError(f"没有这个 run：{run_id}", 404)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PipelineError(f"run 文件读不出来：{exc}") from exc
    if not isinstance(data, dict):
        raise PipelineError("run 文件格式不对")
    data.setdefault("steps", [])
    data.setdefault("log", [])
    return data


def save(run: dict) -> dict:
    run["updated_at"] = time.time()
    _atomic(path_of(run["id"]), run)
    return run


def list_runs(canvas_id: str = "", limit: int = 30) -> list[dict]:
    """按更新时间倒序列出。run 数量是「一次几十个」级别，直接全读比维护索引省事。"""
    folder = root()
    if not folder.is_dir():
        return []
    rows: list[tuple[float, dict]] = []
    for file in folder.glob("run_*.json"):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("id"):
            continue
        if canvas_id and str(data.get("canvas_id") or "") != canvas_id:
            continue
        rows.append((float(data.get("updated_at") or 0), data))
    rows.sort(key=lambda x: x[0], reverse=True)
    return [_digest(d) for _, d in rows[:max(1, min(200, int(limit or 30)))]]


def _digest(run: dict) -> dict:
    """列表用的瘦身视图：不返回产物正文，只给计数与状态。几十个 run 全量返回会把面板拖死。"""
    steps = run.get("steps") or []
    counts: dict[str, int] = {}
    for step in steps:
        key = str(step.get("status") or "pending")
        counts[key] = counts.get(key, 0) + 1
    return {
        "id": run.get("id"),
        "pipeline_id": run.get("pipeline_id"),
        "pipeline_name": run.get("pipeline_name"),
        "canvas_id": run.get("canvas_id"),
        "status": run.get("status"),
        "cursor": run.get("cursor"),
        "total": len(steps),
        "counts": counts,
        "waiting_step": _waiting_step(run),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "error": run.get("error") or "",
    }


def _waiting_step(run: dict) -> dict | None:
    for step in run.get("steps") or []:
        if step.get("waiting"):
            return {"id": step.get("id"), "name": step.get("name"),
                    "kind": step.get("kind"), "waiting": step.get("waiting"),
                    "gate": step.get("gate") or {}}
    return None


# ---------------------------------------------------------------- 执行器注册

RUNNERS: dict[str, Callable[[dict, dict], Any]] = {}


def register(kind: str, fn: Callable[[dict, dict], Any]) -> None:
    """按步骤的一类能力注册执行器。签名 `fn(step, run) -> artifacts`。

    用注册而不是 if/elif：接一个新的能力（比如音频）只需要 register 一行，
    状态机一个字都不用改。
    """
    RUNNERS[str(kind)] = fn


def registered_kinds() -> list[str]:
    return sorted(RUNNERS)


# ---------------------------------------------------------------- 建 run

def _now() -> float:
    return time.time()


def _new_id() -> str:
    return "run_" + uuid.uuid4().hex[:12]


def create(pipeline_id: str, canvas_id: str = "", gates: dict | None = None,
           source: str = "") -> dict:
    """按流程配置生成一个 run。步骤从配置复制一份快照——

    为什么不引用配置：用户在跑的过程中改设置页，不应该改变正在跑的这次的定义。
    快照也让「这次到底按什么规格跑的」永远可查。

    `source` 是这一趟的原始输入（剧本正文）。它必须落在 run 里，
    不能只留在前端输入框：跑完回头看「当时喂进去的是什么」是唯一的复盘依据。
    """
    from . import agent_pipelines

    if not str(canvas_id or "").strip():
        raise PipelineError("缺 canvas_id：一次执行必须挂在某张画布上")
    data = agent_pipelines.public()
    pipe = next((p for p in data["pipelines"] if str(p.get("id")) == str(pipeline_id)), None)
    if not pipe:
        raise PipelineError(f"没有这个流程：{pipeline_id}", 404)
    raw_steps = [s for s in (pipe.get("steps") or []) if isinstance(s, dict)]
    if not raw_steps:
        raise PipelineError("这个流程一个步骤都没有")

    overrides = gates if isinstance(gates, dict) else {}
    steps = []
    for raw in raw_steps:
        if raw.get("enabled") is False:
            continue
        sid = str(raw.get("id") or "")
        if not sid:
            continue
        gate = raw.get("gate") if isinstance(raw.get("gate"), dict) else {}
        pick = overrides.get(sid) if isinstance(overrides.get(sid), dict) else {}
        steps.append({
            "id": sid,
            "name": str(raw.get("name") or sid),
            "kind": str(raw.get("capability") or "text"),
            "skill": str(raw.get("skill") or ""),
            "provider": str((raw.get("resolved") or {}).get("provider") or ""),
            "model": str((raw.get("resolved") or {}).get("model") or ""),
            # 配置层已把 when 归一成 before / after 两个布尔，这里只允许建 run 时临时覆盖
            # （「这次全程无人值守」是合理的临时决定，不该逼用户去改配置）。
            "gate_before": bool(pick.get("before", gate.get("before") is True)),
            "gate_after": bool(pick.get("after", gate.get("after") is True)),
            "gate": {"note": str(gate.get("note") or ""),
                     "groups": copy.deepcopy(gate.get("groups") or [])},
            "params": copy.deepcopy(raw.get("params") or {}),
            "status": "pending",
            "waiting": "",
            "params_confirmed": False,
            "result_confirmed": False,
            "artifacts": None,
            "attempt": 0,
            "error": "",
            "started_at": 0,
            "ended_at": 0,
        })
    if not steps:
        raise PipelineError("这个流程的步骤全部停用了")

    run = {
        "version": VERSION,
        "id": _new_id(),
        "pipeline_id": str(pipeline_id),
        "pipeline_name": str(pipe.get("name") or pipeline_id),
        "canvas_id": str(canvas_id),
        "source": str(source or "")[:MAX_SOURCE],
        "status": "pending",
        "cursor": 0,
        "stop_after": None,
        "steps": steps,
        "log": [],
        "error": "",
        "created_at": _now(),
        "updated_at": _now(),
    }
    _log(run, "create", f"建立执行：{run['pipeline_name']}（{len(steps)} 步）")
    return save(run)


# ---------------------------------------------------------------- 事件流

def _log(run: dict, kind: str, text: str) -> None:
    rows = run.setdefault("log", [])
    rows.append({"at": _now(), "kind": kind, "text": str(text)[:400]})
    if len(rows) > MAX_LOG:
        del rows[:len(rows) - MAX_LOG]
    # 同一句话同时进过程流：状态变化（开始 / 等确认 / 失败 / 完成）本来就是
    # 用户最想看见的过程，不该只有「正文片段」才有时序感。
    emit(str(run.get("id") or ""), kind, text)


# ---------------------------------------------------------------- 过程流

_TRACE_LOCK = threading.Lock()
_TRACE_FULL: set[str] = set()


def trace_path(run_id: str):
    if not RUN_ID_RE.match(str(run_id or "")):
        raise PipelineError("run id 不合法")
    return root() / f"{run_id}{TRACE_SUFFIX}"


def emit(run_id: str, kind: str, text: str, step: str = "",
         data: dict | None = None) -> None:
    """往过程流追加一行。

    这是**唯一**给「正在跑的那一步」用的写口：执行器边收流边调它，
    所以它必须便宜（一次 open/append/flush）、必须吞掉异常
    （过程看不见是遗憾，把正在跑的任务搞挂是事故）。

    `kind` 约定：
      `stage`   阶段说明（准备了什么、送给谁）
      `delta`   模型/生成器的增量输出（正文片段）
      `step`/`step_done`/`wait`/`error`/`start`/`pause`/`done` 状态机事件
      `trace_full` 过程已到上限，后续只有状态
    """
    rid = str(run_id or "")
    if not rid or not RUN_ID_RE.match(rid) or rid in _TRACE_FULL:
        return
    row: dict[str, Any] = {"at": round(_now(), 3), "kind": str(kind or "log")[:24],
                           "text": str(text or "")[:TRACE_LINE]}
    if step:
        row["step"] = str(step)[:40]
    if isinstance(data, dict) and data:
        row["data"] = data
    blob = (json.dumps(row, ensure_ascii=False, default=str) + "\n").encode("utf-8")

    with _TRACE_LOCK:
        path = trace_path(rid)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            size = path.stat().st_size if path.is_file() else 0
            if size + len(blob) > TRACE_MAX_BYTES:
                _TRACE_FULL.add(rid)
                blob = (json.dumps({
                    "at": round(_now(), 3), "kind": "trace_full",
                    "text": f"过程记录已到 {TRACE_MAX_BYTES // 1048576}MB，"
                            f"后续只保留状态变化",
                }, ensure_ascii=False) + "\n").encode("utf-8")
                with open(path, "ab") as fh:
                    fh.write(blob)
                    fh.flush()
                return
            with open(path, "ab") as fh:
                fh.write(blob)
                fh.flush()      # 只 flush 不 fsync：过程丢几行无所谓，卡住就有所谓
        except OSError:
            return


def _read_lines(path, start: int) -> tuple[list[dict], int, int]:
    """从字节偏移往后读**完整行**。返回 (rows, 新偏移, 文件总长)。

    必须按字节切：UTF-8 中文一个字三字节，按字符读会在 chunk 边界上
    切出半个字，前端就会看到「锟斤拷」。
    """
    if not path.is_file():
        return [], 0, 0
    try:
        total = path.stat().st_size
    except OSError:
        return [], start, start
    if start >= total:
        return [], total, total
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            chunk = fh.read(total - start)
    except OSError:
        return [], start, total
    cut = chunk.rfind(b"\n")
    if cut < 0:
        return [], start, total       # 只有半行：下一轮再来，绝不吞掉它
    body = chunk[:cut + 1]
    rows: list[dict] = []
    for line in body.split(b"\n"):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue                  # 坏行跳过：一行坏了不该拖死整段过程
        if isinstance(row, dict):
            rows.append(row)
    return rows, start + len(body), total


def trace_read(run_id: str, offset: int = 0, wait: float = 0.0) -> dict:
    """读增量过程。`wait` 秒内没新东西就挂着，等到有、或者状态变了、或者超时。

    长轮询而不是 SSE：run 的执行线程在同一个进程里，但前端还要处理
    「切走窗口再回来」「换了浏览器」「刷新页面」——按偏移续读天然都成立，
    不用维护连接、不用重放。
    """
    path = trace_path(run_id)
    run_file = path_of(run_id)
    start = max(0, int(offset or 0))
    deadline = time.time() + max(0.0, min(5.0, float(wait or 0)))

    try:
        stamp = run_file.stat().st_mtime
    except OSError:
        stamp = 0.0

    while True:
        rows, cursor, total = _read_lines(path, start)
        try:
            now_stamp = run_file.stat().st_mtime
        except OSError:
            now_stamp = stamp
        if rows or now_stamp != stamp or time.time() >= deadline:
            return {"rows": rows, "offset": cursor, "total": total,
                    "changed": bool(rows) or now_stamp != stamp}
        time.sleep(0.12)


# ---------------------------------------------------------------- 启动 / 恢复 / 确认

_RUNNING: dict[str, bool] = {}
_WORKER_LOCK = threading.Lock()
_CANCEL: set[str] = set()


def _spawn(run_id: str) -> None:
    with _WORKER_LOCK:
        if _RUNNING.get(run_id):
            return
        _RUNNING[run_id] = True
    thread = threading.Thread(target=_worker, args=(run_id,),
                              name=f"pipeline-{run_id}", daemon=True)
    thread.start()


def start(run_id: str, from_step: str = "", only_step: str = "",
          stop_after: str = "") -> dict:
    """把 run 推到 running 并唤醒执行线程。

    * 不传任何参数 = 从当前游标接着跑到底；
    * `from_step` = 从这一步开始（这一步必须是 pending / stale / failed，否则拒绝，
      否则「重跑」会变成「跳过」）；
    * `only_step` = 只跑这一步就停；
    * `stop_after` = 跑到这一步结束后停。
    """
    run = load(run_id)
    if run["status"] == "running":
        raise PipelineError("这个执行正在跑，等它停或先取消", 409)
    if run["status"] == "done":
        raise PipelineError("这个执行已经跑完了；要重来请新建一次执行", 409)

    steps = run["steps"]
    index = {str(s.get("id")): i for i, s in enumerate(steps)}

    if from_step:
        if from_step not in index:
            raise PipelineError(f"没有这一步：{from_step}", 404)
        idx = index[from_step]
        step = steps[idx]
        if step["status"] == "done" and not step.get("waiting"):
            raise PipelineError(f"「{step['name']}」已经完成；要重跑请显式重跑这一步", 409)
        run["cursor"] = idx
        # 从这一步重跑，意味着之前的确认对它不再成立
        step["params_confirmed"] = False
        step["result_confirmed"] = False
        step["waiting"] = ""
        if step["status"] in ("done", "failed"):
            step["status"] = "pending"
        step["error"] = ""

    if only_step:
        if only_step not in index:
            raise PipelineError(f"没有这一步：{only_step}", 404)
        run["cursor"] = index[only_step]
        run["stop_after"] = index[only_step]
        target = steps[index[only_step]]
        if target["status"] == "done" and not target.get("waiting"):
            target["status"] = "pending"
            target["params_confirmed"] = False
            target["result_confirmed"] = False
        target["error"] = ""
    elif stop_after:
        if stop_after not in index:
            raise PipelineError(f"没有这一步：{stop_after}", 404)
        run["stop_after"] = index[stop_after]
    else:
        run["stop_after"] = None

    # 前置确认没过的，先停在闸上，不要悄悄跳过
    run["status"] = "running"
    run["error"] = ""
    _CANCEL.discard(run_id)
    _log(run, "start", f"开始执行，从「{steps[run['cursor']]['name']}」起"
                       + (f"，到「{steps[run['stop_after']]['name']}」止"
                          if run.get("stop_after") is not None else ""))
    save(run)
    _spawn(run_id)
    return _public(run)


def resume(run_id: str) -> dict:
    """确认完之后继续。不动游标、不清确认标记，只是把状态推回 running。

    `stop_after` 必须清掉：那是上一次执行指令的边界（「只跑这一步」），
    不是这个 run 的属性。用户点「继续」的意思是往下走，若还留着旧边界，
    就会走一步又停一次，看起来像卡住了。

    `pending` 也放行：一个还没开始过的 run，「继续」和「开始」是同一件事。
    之前这里只认 awaiting/paused，而前端「开跑」按钮打的就是这个口 ——
    建完 run 点开跑只会得到一句 409，看着像按钮坏了。
    """
    run = load(run_id)
    if run["status"] == "pending":
        # 交给 start 走完整流程（清理 stop_after、起线程、发事件都在那边）
        return start(run_id)
    if run["status"] not in ("awaiting", "paused"):
        raise PipelineError(f"当前状态是 {run['status']}，不能继续", 409)
    run["status"] = "running"
    run["stop_after"] = None
    run["error"] = ""
    _CANCEL.discard(run_id)
    _log(run, "resume", "继续执行")
    save(run)
    _spawn(run_id)
    return _public(run)


def confirm(run_id: str, step_id: str, edits: dict | None = None,
            action: str = "approve", auto_resume: bool = True) -> dict:
    """在一个停在闸上的步骤上表态。

    * `approve`：params 闸 → 记下参数、放行；result 闸 → 记下产物取舍、放行；
    * `keep`：产物已过期（stale）但这次就沿用，不再重跑；
    * `rerun`：产物过期 / 不满意，重跑这一步（下游全部标过期）。

    `auto_resume=True` 时表态完直接继续 —— 用户点「确认」的心理预期是「往下走」，
    再让他点一次「继续」等于凭空多一步。
    """
    run = load(run_id)
    step = next((s for s in run["steps"] if str(s.get("id")) == str(step_id)), None)
    if step is None:
        raise PipelineError(f"没有这一步：{step_id}", 404)

    act = str(action or "approve").strip()
    if act not in ("approve", "keep", "rerun"):
        raise PipelineError("action 只能是 approve / keep / rerun")

    if act == "rerun":
        _mark_stale(run, step)
        _log(run, "confirm", f"「{step['name']}」重跑，下游标记过期")
        # 不继续时必须是 paused，不能是 running：
        # running 却没有线程在动，前端会一直转圈，而实际上谁都没干活。
        run["status"] = "running" if auto_resume else "paused"
        run["error"] = ""
        _CANCEL.discard(run_id)
        save(run)
        if auto_resume:
            _spawn(run_id)
        return _public(run)

    if not step.get("waiting"):
        raise PipelineError(f"「{step['name']}」没有在等确认，无需表态", 409)

    if isinstance(edits, dict) and edits:
        _apply_edits(step, edits)

    if act == "keep":
        step["result_confirmed"] = True
        step["waiting"] = ""
        step["status"] = "done"
        step["gated_kept"] = True
        _log(run, "confirm", f"「{step['name']}」沿用原产物")
    else:
        if step["waiting"] == "params":
            step["params_confirmed"] = True
            step["waiting"] = ""
        else:
            step["result_confirmed"] = True
            step["waiting"] = ""

    run["status"] = "running" if auto_resume else "paused"
    run["error"] = ""
    save(run)
    if auto_resume:
        _spawn(run_id)
    return _public(run)


def _apply_edits(step: dict, edits: dict) -> None:
    """把用户的修改写回这一步。

    `params` 是生成入参（画幅、风格、数量），`artifacts` 是产物取舍
    （比如资产清单被删掉两条、镜头少留一个）。两者分开存：
    产物改了就相当于换了一份输入给下游，直接决定后面出什么。
    """
    params = edits.get("params")
    if isinstance(params, dict) and params:
        merged = copy.deepcopy(step.get("params") or {})
        merged.update(params)
        blob = json.dumps(merged, ensure_ascii=False)
        if len(blob) > MAX_PARAMS_CHARS:
            raise PipelineError("入参太大了，改小一点")
        step["params"] = merged
    arts = edits.get("artifacts")
    if arts is not None:
        # 「只改正文」是一种常见动作（把某条资产改掉、删掉几句分镜），
        # 所以 `{"text": "..."}` 这种单字段写法按**合并**处理，
        # 把 provider / model / chars 这些元数据保住；
        # 其他形状（列表、完整对象）才是整体替换。
        base_art = step.get("artifacts")
        if (isinstance(arts, dict) and list(arts.keys()) == ["text"]
                and isinstance(base_art, dict)):
            merged_art = copy.deepcopy(base_art)
            merged_art["text"] = str(arts["text"])
            merged_art["chars"] = len(merged_art["text"])
            arts = merged_art
        blob = json.dumps(arts, ensure_ascii=False)
        if len(blob) > MAX_ARTIFACT_CHARS:
            raise PipelineError("产物太大，改小一点")
        step["artifacts"] = arts
        step["artifacts_edited_at"] = _now()


def _mark_stale(run: dict, step: dict) -> None:
    """重跑某一步：自己回 pending，后面所有已完成步标 stale（不改状态，只提示过期）。

    为什么下游不一并清空：用户可能只想重跑这一步看看，下游的产物还是好的。
    标成 stale 是「提醒你它可能过期了」，由人决定要不要接着重跑。
    """
    steps = run["steps"]
    idx = next(i for i, s in enumerate(steps) if s is step)
    step["status"] = "pending"
    step["waiting"] = ""
    step["params_confirmed"] = False
    step["result_confirmed"] = False
    step["error"] = ""
    step["artifacts"] = None
    run["cursor"] = idx
    for later in steps[idx + 1:]:
        if later["status"] == "done":
            later["status"] = "stale"
            later["waiting"] = ""
            later["result_confirmed"] = False


def cancelled(run_id: str) -> bool:
    """执行器用来问「用户是不是已经点了取消」。

    状态机在 `_tick` 之间才看取消标记，而一条视频可能跑十分钟 ——
    中间的等待循环不自己查的话，面板上点了取消，钱还在烧。
    """
    return str(run_id) in _CANCEL


def pause(run_id: str) -> dict:
    """停在这个步的边界上。正在跑的那一步让它跑完 —— 半路砍掉只会留下废产物。"""
    run = load(run_id)
    if run["status"] not in ("running", "pending"):
        raise PipelineError(f"当前状态是 {run['status']}，不用暂停", 409)
    run["status"] = "paused"
    _log(run, "pause", "已暂停，当前步骤跑完后停下")
    return _public(save(run))


def cancel(run_id: str) -> dict:
    run = load(run_id)
    if run["status"] in ("done", "cancelled"):
        return _public(run)
    _CANCEL.add(run_id)
    run["status"] = "cancelled"
    run["error"] = ""
    _log(run, "cancel", "已取消")
    return _public(save(run))


def recover_interrupted() -> int:
    """进程启动时把「上次还在 running」的 run 收尾。

    不做这件事，服务重启后这些 run 会永远卡在 running：前端显示「跑着呢」，
    实际上没有任何线程在动。标成 failed 并留一句为什么，用户才知道该点重跑。
    """
    if not root().is_dir():
        return 0
    fixed = 0
    for file in root().glob("run_*.json"):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("status") not in ("running",):
            continue
        data["status"] = "failed"
        data["error"] = "服务重启，执行中断；可从断点重跑"
        for step in data.get("steps") or []:
            if step.get("status") == "running":
                step["status"] = "failed"
                step["error"] = "服务重启，这一步被中断"
        _log(data, "recover", "服务重启，执行中断")
        try:
            save(data)
            fixed += 1
        except OSError:
            continue
    return fixed


# ---------------------------------------------------------------- 执行线程

def _worker(run_id: str) -> None:
    try:
        while True:
            if run_id in _CANCEL:
                _CANCEL.discard(run_id)
                return
            try:
                run = load(run_id)
            except PipelineError:
                return
            if run.get("status") != "running":
                return
            if not _tick(run):
                return
    except Exception:                       # noqa: BLE001
        # 线程里绝不能炸出来：炸掉的话 run 永远停在 running，比失败更难查
        try:
            run = load(run_id)
            run["status"] = "failed"
            run["error"] = "执行线程异常退出"
            _log(run, "error", "执行线程异常退出")
            save(run)
        except Exception:                   # noqa: BLE001
            pass
    finally:
        with _WORKER_LOCK:
            _RUNNING.pop(run_id, None)


def _tick(run: dict) -> bool:
    """推进一步。返回 True 表示继续循环，False 表示线程该收工了。"""
    steps = run["steps"]
    idx = int(run.get("cursor") or 0)

    if idx >= len(steps):
        run["status"] = "done"
        _log(run, "done", "全部步骤完成")
        save(run)
        return False

    step = steps[idx]

    if step["status"] in ("done", "skipped"):
        if step.get("waiting"):
            run["status"] = "awaiting"
            save(run)
            return False
        run["cursor"] = idx + 1
        if _hit_stop(run, idx):
            return False
        save(run)
        return True

    if step["status"] == "failed":
        run["status"] = "failed"
        run["error"] = f"「{step['name']}」失败：{step.get('error') or '未知原因'}"
        save(run)
        return False

    if step["status"] == "stale":
        # 过期产物要不要用，得人来定，不能替用户决定花不花这笔钱
        step["waiting"] = step.get("waiting") or "result"
        run["status"] = "awaiting"
        _log(run, "wait", f"「{step['name']}」上游已变更，等你决定重跑还是沿用")
        save(run)
        return False

    if step.get("waiting") == "params":
        run["status"] = "awaiting"
        save(run)
        return False

    if step.get("gate_before") and not step.get("params_confirmed"):
        step["waiting"] = "params"
        run["status"] = "awaiting"
        _log(run, "wait", f"「{step['name']}」等你确认参数")
        save(run)
        return False

    # ---- 真正执行
    step["status"] = "running"
    step["attempt"] = int(step.get("attempt") or 0) + 1
    step["started_at"] = _now()
    step["ended_at"] = 0
    step["error"] = ""
    _log(run, "step", f"开始「{step['name']}」（第 {step['attempt']} 次）")
    save(run)

    try:
        artifacts = _execute(step, run)
    except RunnerMissing as exc:
        step["status"] = "failed"
        step["error"] = f"未接执行器：{exc}"
        step["ended_at"] = _now()
        run["status"] = "failed"
        run["error"] = f"「{step['name']}」还没有接执行器"
        _log(run, "error", run["error"])
        save(run)
        return False
    except Exception as exc:                # noqa: BLE001
        step["status"] = "failed"
        step["error"] = str(exc)[:500] or exc.__class__.__name__
        step["ended_at"] = _now()
        run["status"] = "failed"
        run["error"] = f"「{step['name']}」失败：{step['error']}"
        _log(run, "error", run["error"])
        save(run)
        return False

    step["artifacts"] = artifacts
    step["status"] = "done"
    step["ended_at"] = _now()
    _log(run, "step_done", f"「{step['name']}」完成")

    if step.get("gate_after") and not step.get("result_confirmed"):
        step["waiting"] = "result"
        run["status"] = "awaiting"
        _log(run, "wait", f"「{step['name']}」等你确认产物")
        save(run)
        return False

    run["cursor"] = idx + 1
    if _hit_stop(run, idx):
        return False
    save(run)
    return True


def _hit_stop(run: dict, idx: int) -> bool:
    """走完了指定的终点就停成 paused。单步执行靠的就是这一句。"""
    stop = run.get("stop_after")
    if stop is None or idx < int(stop):
        return False
    run["status"] = "paused"
    _log(run, "pause", f"已跑完「{run['steps'][idx]['name']}」，按设定停在这里")
    save(run)
    return True


def _execute(step: dict, run: dict) -> Any:
    fn = RUNNERS.get(str(step.get("kind") or ""))
    if not fn:
        label = KIND_LABEL.get(str(step.get("kind") or ""), str(step.get("kind")))
        raise RunnerMissing(f"{label}类步骤（kind={step.get('kind')}）")
    out = fn(copy.deepcopy(step), copy.deepcopy(run))
    blob = json.dumps(out, ensure_ascii=False, default=str)
    if len(blob) > MAX_ARTIFACT_CHARS:
        raise PipelineError(f"这一步产物超过 {MAX_ARTIFACT_CHARS} 字符，不肯存")
    return out


# ---------------------------------------------------------------- 视图

def _public(run: dict) -> dict:
    out = copy.deepcopy(run)
    out["waiting_step"] = _waiting_step(run)
    out["total"] = len(run.get("steps") or [])
    return out


def panel(run: dict) -> dict:
    """给「执行面板」的视图：足够画步骤条和确认卡，又不会把响应撑到几兆。

    和 `_public` 的区别只有一处但是关键的：产物只给**正在等确认的那一步**的预览。
    九步各带六千字，一次轮询就是五万字往返，面板会比任务本身还慢。
    要看别的步产物，面板单独点、单独取（`product()`）。
    """
    waiting_id = ""
    for s in run.get("steps") or []:
        if s.get("waiting"):
            waiting_id = str(s.get("id") or "")
            break

    steps = []
    for s in run.get("steps") or []:
        art = s.get("artifacts")
        chars = 0
        if isinstance(art, dict):
            chars = int(art.get("chars") or 0)
        elif art:
            chars = len(json.dumps(art, ensure_ascii=False, default=str))
        row = {
            "id": s.get("id"), "name": s.get("name"), "kind": s.get("kind"),
            "status": s.get("status"), "waiting": s.get("waiting") or "",
            "gate_before": bool(s.get("gate_before")), "gate_after": bool(s.get("gate_after")),
            "attempt": int(s.get("attempt") or 0), "chars": chars,
            "error": str(s.get("error") or "")[:300],
            "started_at": s.get("started_at") or 0, "ended_at": s.get("ended_at") or 0,
            "params": copy.deepcopy(s.get("params") or {}),
        }
        if str(s.get("id") or "") == waiting_id:
            row["preview"] = _preview(art)
            row["gate_note"] = str((s.get("gate") or {}).get("note") or "")
            row["gate_groups"] = copy.deepcopy((s.get("gate") or {}).get("groups") or [])
        steps.append(row)

    out = {
        "id": run.get("id"),
        "pipeline_id": run.get("pipeline_id"),
        "pipeline_name": run.get("pipeline_name"),
        "canvas_id": run.get("canvas_id"),
        "status": run.get("status"),
        "cursor": int(run.get("cursor") or 0),
        "total": len(steps),
        "error": str(run.get("error") or "")[:500],
        "steps": steps,
        "waiting_step": _waiting_step(run),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
    }
    return out


def _preview(art) -> str:
    if not art:
        return ""
    if isinstance(art, dict) and isinstance(art.get("text"), str):
        return art["text"][:PREVIEW_CHARS]
    blob = json.dumps(art, ensure_ascii=False, default=str, indent=2)
    return blob[:PREVIEW_CHARS]


def product(run_id: str, step_id: str) -> dict:
    """取某一步的完整产物（面板里点开某一步时按需取，不塞进轮询）。"""
    run = load(run_id)
    step = next((s for s in run.get("steps") or [] if str(s.get("id")) == str(step_id)), None)
    if step is None:
        raise PipelineError(f"没有这一步：{step_id}", 404)
    art = step.get("artifacts")
    return {"id": step.get("id"), "name": step.get("name"), "status": step.get("status"),
            "waiting": step.get("waiting") or "", "params": step.get("params") or {},
            "artifacts": art, "text": _artifacts_text(art), "error": step.get("error") or ""}


def _artifacts_text(art) -> str:
    if not art:
        return ""
    if isinstance(art, dict) and isinstance(art.get("text"), str):
        return art["text"]
    return json.dumps(art, ensure_ascii=False, default=str, indent=2)


def detail(run_id: str) -> dict:
    return _public(load(run_id))


def delete(run_id: str) -> bool:
    file = path_of(run_id)
    if not file.is_file():
        return False
    if run_id in _RUNNING:
        raise PipelineError("这个执行还在跑，先取消再删", 409)
    file.unlink()
    try:
        trace_path(run_id).unlink()
    except OSError:
        pass
    return True
