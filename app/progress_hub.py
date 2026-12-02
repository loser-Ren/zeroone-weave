# -*- coding: utf-8 -*-
"""ComfyUI 采样进度合成。

为什么要有这一层：
  原来任务进度只有「队列第几位」——提交进 ComfyUI 之后采样到第几步完全不可见，
  一条 H3 视频要跑几分钟，前端只能干巴巴显示「执行中」。ComfyUI 的中途进度
  只通过 `/ws` 广播（`progress_state`：各节点的 value/max），history 要等跑完
  才有条目，轮询是拿不到的。

实现分两层：
  * 步骤计划（step plan）：提交前扫一遍工作流，把每个采样类节点的 steps 加总
    当总分母；运行时每个节点按「value/max 比例 × 该节点步数占比」累加。
  * 没有计划（拿不到工作流 / 没有采样节点）时退化为「所有进度节点取最大百分比」
    —— 粗但单调，总比没有强。

工程约束：
  * 一台执行端一条读线程，断线退避重连；连接失败静默降级——查不到进度只是
    「显示不出百分比」，绝不能影响生成链路。
  * 复用项目自带的最小 WebSocket 客户端（app/ws_client.py），不引新依赖。
  * 二进制预览帧（采样预览图）带出来落盘（app/preview_frames.py）：帧本身不带
    prompt_id，归属靠事件流里最近一条 `execution_start` / `executing` /
    `progress_state` 认领，所以这里要维护 base → 活跃 prompt_id。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional

from . import preview_frames, ws_client
from .ws_client import WebSocket, WebSocketError, WebSocketTimeout

# 进度记录的保质期：任务收尾后前端可能还来查一两次，过期才清。
TTL = 30 * 60.0
# 没有任务提交时读线程的最低轮询节奏：空转时每秒只做一次 STOP 检查。
READ_IDLE = 1.0

_LOCK = threading.Lock()
# prompt_id -> {"base":, "headers":, "total":, "nodes": {node_id: steps}}
PLANS: dict[str, dict] = {}
# prompt_id -> {"percent":, "step":, "total":, "state":, "ratios":, "updated_at":}
STATES: dict[str, dict] = {}
# 已经起了读线程的 base -> True；线程是 daemon，进程退出即收。
_READERS: dict[str, bool] = {}
# base -> 这条连接上最近在跑的 prompt_id。二进制预览帧不带 prompt_id，
# 只能按「谁在跑」认领；一条读线程对应一台执行端，所以键用 base 而不是全局单值。
_LIVE: dict[str, str] = {}

_STOP = threading.Event()

# 采样类节点：它们执行时 ComfyUI 会发 progress_state，steps 就是它在总步数里的权重。
# SamplerCustom 本身没有 steps，步数在它挂的 BasicScheduler 上，由下面那条覆盖。
_SAMPLER_RX = ("ksampler",)


def _reset_for_tests() -> None:
    """清空所有内存状态（仅测试用；读线程留着，反正状态空了它什么都不做）。"""
    with _LOCK:
        PLANS.clear()
        STATES.clear()
        _LIVE.clear()
    preview_frames.reset_for_tests()


def estimate_plan(workflow: dict) -> dict:
    """从工作流里估「总采样步数」与每个节点的步数权重。

    只认 class_type 含 KSampler 的节点（KSampler / KSamplerAdvanced / 各家魔改
    采样器命名基本都带这个词）。denoise < 1 的节点实际跑的步数少于 steps，
    但那是按比例缩不是按档位跳，权重仍按 steps 算——误差远小于「没有进度」。
    """
    nodes: dict[str, int] = {}
    total = 0
    for node_id, node in (workflow or {}).items():
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "")
        if _SAMPLER_RX[0] not in class_type.lower():
            continue
        try:
            steps = int(node.get("inputs", {}).get("steps") or 0)
        except (TypeError, ValueError):
            continue
        if steps > 0:
            nodes[str(node_id)] = steps
            total += steps
    return {"total": total, "nodes": nodes}


def bind_plan(prompt_id: str, workflow: dict) -> None:
    """提交成功后登记步骤计划，并确保这台执行端有读线程在跑。

    只在任务线程里调用：此刻 thread-local 还绑着选中的执行端，
    prompt_id → target 的映射也已由 mark_submitted 落好。
    """
    prompt_id = str(prompt_id or "")
    if not prompt_id or not isinstance(workflow, dict):
        return
    plan = estimate_plan(workflow)
    # 找回提交时那台机器：进度读线程要连的就是它（多端点池下别的机器没有这条任务）。
    base, headers = "", {}
    from . import comfy  # 延迟导入：comfy 会拉起渠道插件，别拖慢纯读取路径

    target = comfy.target_of(prompt_id)
    if isinstance(target, dict) and target.get("base"):
        base = str(target["base"])
        headers = dict(target.get("headers") or {})
    if not base:
        try:
            from . import channel_plugins

            resolved = channel_plugins.resolve()
            base, headers = str(resolved["base"]), dict(resolved.get("headers") or {})
        except Exception:  # noqa: BLE001 - 拿不到地址就不建线程，进度退化为「无」
            return
    with _LOCK:
        PLANS[prompt_id] = {"base": base, "headers": headers, **plan}
        STATES.setdefault(prompt_id, _new_state())
    _ensure_reader(base, headers)


def _new_state() -> dict:
    return {"percent": 0.0, "step": 0, "total": 0, "state": "queued",
            "ratios": {}, "updated_at": time.time()}


def snapshot(prompt_id: str) -> Optional[dict]:
    """取一条任务的合成进度；过期或没有就返回 None（调用方回退到队列位置）。"""
    prompt_id = str(prompt_id or "")
    with _LOCK:
        state = STATES.get(prompt_id)
    if not state:
        return None
    if time.time() - float(state.get("updated_at") or 0) > TTL:
        with _LOCK:
            STATES.pop(prompt_id, None)
        # 任务早就收尾了，预览图留在盘上只会越积越多（画布不会再来读它）
        preview_frames.drop(prompt_id)
        return None
    out = {key: state[key] for key in ("percent", "step", "total", "state") if key in state}
    if state.get("preview"):
        # 只有帧号：URL 由调用方按 prompt_id 拼，避免 hub 里再存一份路径约定
        out["preview"] = dict(state["preview"])
    # ratios 是内部累积量，不该漏给调用方
    return out


def _merge_ratios(state: dict, nodes: dict) -> None:
    """progress_state 是增量的：每条消息只带当前活跃节点的读数，历史节点要留着。"""
    ratios = state.setdefault("ratios", {})
    for node_id, node in (nodes or {}).items():
        if not isinstance(node, dict):
            continue
        try:
            value, maximum = float(node.get("value") or 0), float(node.get("max") or 0)
        except (TypeError, ValueError):
            continue
        if maximum > 0:
            ratio = min(1.0, max(0.0, value / maximum))
            # 只涨不跌：某些后端节点会在收尾时把 value 归零
            ratios[str(node_id)] = max(ratios.get(str(node_id), 0.0), ratio)


def _recompute(prompt_id: str) -> None:
    with _LOCK:
        state = STATES.get(prompt_id)
        if state is None:
            return
        plan = PLANS.get(prompt_id) or {}
        ratios = state.get("ratios") or {}
        planned = plan.get("nodes") or {}
        total = int(plan.get("total") or 0)
        if planned and total > 0:
            step = 0.0
            for node_id, weight in planned.items():
                step += ratios.get(str(node_id), 0.0) * weight
            percent = min(1.0, step / total)
            state["total"] = total
            state["step"] = int(round(percent * total))
        else:
            # 没有计划：取最大节点百分比。多采样器工作流会低估（先跑完的那个说了算），
            # 但单调不回退，方向感是对的。
            percent = max(ratios.values()) if ratios else 0.0
            state["total"] = 0
            state["step"] = 0
        state["percent"] = round(percent, 4)
        state["state"] = "running"
        state["updated_at"] = time.time()


def _finish(prompt_id: str, state_name: str) -> None:
    """execution_* 事件：只改状态字样，不动百分比。任务是否真成了由 history 判定。"""
    with _LOCK:
        state = STATES.get(prompt_id)
        if state is None:
            return
        state["state"] = state_name
        state["updated_at"] = time.time()


def _claim(base: str, prompt_id: str) -> None:
    """记住「这台执行端此刻在跑谁」——预览帧要靠它认领。"""
    if not base:
        return
    with _LOCK:
        if prompt_id:
            _LIVE[base] = prompt_id
        else:
            _LIVE.pop(base, None)


def _bump(prompt_id: str, ext: str = "") -> None:
    """预览帧换了：把远端看到的帧号 +1，前端拿它当缓存版本号。"""
    with _LOCK:
        state = STATES.setdefault(prompt_id, _new_state())
        frame = state.get("preview") if isinstance(state.get("preview"), dict) else {}
        state["preview"] = {"seq": int(frame.get("seq") or 0) + 1,
                            "ext": ext or frame.get("ext") or "png"}


def _on_executed(base: str, headers: dict, prompt_id: str, data: dict) -> None:
    """`executed` 里的 temp 预览图（工作流挂了 PreviewImage 才有）。

    采样预览走二进制帧，PreviewImage 的图只在这里出现一次；拉回来落成同一张
    「当前画面」，前端不用为两种来源写两套。
    """
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    images = [item for item in (output.get("images") or [])
              if isinstance(item, dict) and str(item.get("type") or "") == "temp"]
    if not images or not prompt_id:
        return
    blob = preview_frames.fetch_view(base, headers, images[-1])
    if not blob:
        return
    hit = preview_frames.strip_header(blob)
    if hit and preview_frames.save(prompt_id, *hit):
        _bump(prompt_id, hit[1])


def _dispatch(message: dict, base: str = "", headers: Optional[dict] = None) -> None:
    """处理一条 ComfyUI WS 广播。只认几类事件，其余（status / 资产索引等）忽略。"""
    if not isinstance(message, dict):
        return
    kind = str(message.get("type") or "")
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    prompt_id = str(data.get("prompt_id") or "")
    if kind == "progress_state":
        if prompt_id:
            _claim(base, prompt_id)
            with _LOCK:
                state = STATES.setdefault(prompt_id, _new_state())
            _merge_ratios(state, data.get("nodes") or {})
            _recompute(prompt_id)
    elif kind == "executed" and prompt_id:
        _on_executed(base, headers or {}, prompt_id, data)
    elif kind == "execution_success" and prompt_id:
        _finish(prompt_id, "done")
    elif kind == "execution_error" and prompt_id:
        _finish(prompt_id, "error")
    elif kind == "execution_interrupted" and prompt_id:
        _finish(prompt_id, "cancelled")
    elif kind == "execution_start" and prompt_id:
        _claim(base, prompt_id)
    elif kind == "executing":
        # node 为 None 是「这台机器跑空了」的收尾信号；有节点就说明谁在跑
        _claim(base, prompt_id if data.get("node") is not None else "")


def _on_binary(base: str, payload: bytes) -> None:
    """二进制帧：采样预览图。认领不到 prompt_id 就丢——宁可少一帧，不贴错人。"""
    with _LOCK:
        prompt_id = _LIVE.get(base, "")
    if not prompt_id:
        return
    hit = preview_frames.strip_header(payload)
    if not hit:
        return          # UNENCODED_PREVIEW_IMAGE（原始张量）之类，不是图片，跳过
    if preview_frames.save(prompt_id, *hit):
        _bump(prompt_id, hit[1])


# ---------------------------------------------------------------- 读线程

def _ws_url(base: str) -> str:
    url = str(base or "").rstrip("/")
    if url.startswith("https://"):
        return "wss://" + url[len("https://"):] + "/ws?clientId=libtvs"
    if url.startswith("http://"):
        return "ws://" + url[len("http://"):] + "/ws?clientId=libtvs"
    return url + "/ws?clientId=libtvs"


def _reader_loop(base: str, headers: dict) -> None:
    backoff = 1.0
    while not _STOP.is_set():
        try:
            ws = WebSocket(_ws_url(base), timeout=READ_IDLE * 5, headers=headers)
        except Exception:  # noqa: BLE001 - 连不上是常态（ComfyUI 没起 / 云端换了地址）
            if _STOP.wait(backoff):
                return
            backoff = min(backoff * 2, 30.0)
            continue
        backoff = 1.0
        try:
            while not _STOP.is_set():
                try:
                    message = ws.read()
                except WebSocketTimeout:
                    continue      # 这几秒没有事件，连接是活的
                if message is None:
                    break         # 对端优雅关闭
                opcode, payload = message
                if opcode == 2:
                    # 二进制帧 = 采样预览图。解析失败/写盘失败都不许影响读线程，
                    # 否则一次脏帧就能把整条进度连接带走。
                    try:
                        _on_binary(base, payload)
                    except Exception:  # noqa: BLE001
                        pass
                    continue
                if opcode != 1:
                    continue
                try:
                    data = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                try:
                    _dispatch(data, base, headers)
                except Exception:  # noqa: BLE001 - 单条事件出错只丢这一条
                    pass
        except (WebSocketError, OSError):
            pass                    # 断线：走下面的重连
        finally:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        if _STOP.wait(READ_IDLE):
            return


def _ensure_reader(base: str, headers: dict) -> None:
    with _LOCK:
        if _READERS.get(base):
            return
        _READERS[base] = True
    try:
        threading.Thread(target=_reader_loop, args=(base, headers),
                         name=f"comfy-progress-{base}", daemon=True).start()
    except Exception:  # noqa: BLE001 - 线程起不来就放弃进度，别影响提交
        with _LOCK:
            _READERS.pop(base, None)


def stats() -> dict:
    """给体检/测试看一眼：几张计划、几条状态、几个读线程在跑。"""
    with _LOCK:
        return {"plans": len(PLANS), "states": len(STATES), "readers": sorted(_READERS)}
