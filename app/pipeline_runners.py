# -*- coding: utf-8 -*-
"""流水线的真实执行器。

为什么先只接文本类
------------------
文本类（资产提取、分镜拆解）只吃一段字、吐一段字，不依赖画布，接上就能用。

图像类是另一回事：提交请求要 `buildImageBody` 那套「节点 → 请求体」的组装，
而现在节点树是前端内存对象（`window.__h3.state`），后端只持有磁盘副本。
后端自己拼一份 body 去提交，要么复刻前端的组装逻辑（参数、参考图、工作流绑定
全在里面），要么先回答「节点由谁创建」——而这会撞上一条已经定下的规矩：
**后端不直接写画布 JSON**，否则用户手上没保存的改动会被无声覆盖。

所以这里只把文本类接上。图像 / 视频 / 合成不注册，执行到就抛
`RunnerMissing`，界面显示「还没接」——显示「还没接」远好过显示「在跑」然后卡死。

执行器必须「一边跑一边说」
--------------------------
用户盯着的是一段可能几十秒的等待，期间只有「执行中」三个字的话，
他没法判断模型是在正常写、还是在复读任务要求、还是已经卡死。
所以执行器每收到一小段就 `pipeline_runs.emit()` 一次（见 `_collect`），
面板按偏移续读就能逐字看到过程。这批事件只往旁路文件追加，
不触发 run JSON 落盘 —— 否则一步就要重写几百次几十万字的文件。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from . import agent_providers as providers
from . import agent_store, gen_api, pipeline_runs, tasks
from .pipeline_runs import PipelineError

# 单条上游产物塞进上下文的字数上限。整份 JSON 铺进去，两步就能把窗口撑爆。
UPSTREAM_ONE = 4000
UPSTREAM_TOTAL = 28000

# 过程事件的聚合节奏：攒够 60 字、或者距上次已经 0.35 秒，就吐一段。
# 逐 token 写盘会让每步多几千次 open/write；攒太久又变成「一卡一卡地跳」。
DELTA_FLUSH_CHARS = 60
DELTA_FLUSH_SECS = 0.35

# 生成类：取进度的节奏与等待上限。一条 H3 视频要跑十几分钟，
# 上限给 45 分钟是为了「慢但不死」的情况别被误杀；真卡住了用户会点取消。
GEN_POLL = 0.7
GEN_TIMEOUT = 45 * 60


def _pick_agent(provider: str, model: str) -> tuple[dict[str, Any], str]:
    """按配置里指定的厂商 + 模型挑一个助手；没指定就退到第一个可用的。

    与 `routes_prompt_ai._pick` 同一套规则，但不 import 路由层——
    执行器不该依赖 HTTP 那一层，否则换个入口调用就得拖着 FastAPI。
    """
    aid = str(provider or "").strip()
    agent = agent_store.get_agent(aid, raw=True) if aid else None
    if agent is None or agent.get("enabled") is False:
        rows = agent_store.list_agents()
        if not rows:
            raise PipelineError("还没有配置 AI 大模型：先在「模型接入」里加一个并填 Key")
        if model:
            hit = next((r for r in rows if model in (r.get("models") or [])), None)
            if hit:
                agent = agent_store.get_agent(str(hit.get("id") or ""), raw=True)
        if agent is None or agent.get("enabled") is False:
            agent = agent_store.get_agent(str(rows[0].get("id") or ""), raw=True)
    if not agent:
        raise PipelineError("找不到可用的 AI 大模型")
    # 共用解析：助手关联了「模型接入」时模型清单在那条连接下，
    # agent.models 是空的——只读它会误报「还没填模型」。
    models = providers.openai_http.models_of(agent)
    if not models:
        raise PipelineError("这个助手还没填模型，没法跑文本步骤")
    wanted = str(model or "").strip()
    return agent, wanted if wanted in models else models[0]


def _skill_of(skill_id: str) -> dict[str, Any] | None:
    from . import agent_pipelines
    if not skill_id:
        return None
    return next((s for s in agent_pipelines.public()["skills"]
                 if str(s.get("id")) == str(skill_id)), None)


def _upstream(run: dict, step: dict) -> str:
    """把上一步之前所有跑完的结果带进来，最近的多带、早的少带。

    为什么倒着累加：分镜这一步最需要的是资产清单（紧邻上游），
    第 1 步的原始摘要反而可以不进窗口。正序截断会把最要紧的那份挤掉。
    """
    rows: list[str] = []
    # 正序走到自己就停——这是唯一能保证「只取上游」的写法。
    # 倒序遍历会先撞上排在自己后面的步骤，把下游产物喂回上游，形成自证循环。
    for prev in run.get("steps") or []:
        if str(prev.get("id")) == str(step.get("id")):
            break
        arts = prev.get("artifacts")
        if not arts:
            continue
        if isinstance(arts, dict) and isinstance(arts.get("text"), str):
            blob = arts["text"]
        else:
            blob = json.dumps(arts, ensure_ascii=False, default=str)
        rows.append(f"### {prev.get('name')}\n{blob[:UPSTREAM_ONE]}")
    rows.reverse()          # 最近的排前面，预算先给它

    kept: list[str] = []
    used = 0
    for row in rows:
        if used + len(row) > UPSTREAM_TOTAL:
            break
        kept.append(row)
        used += len(row)
    kept.reverse()
    return "\n\n".join(kept)


def _compose(step: dict, run: dict) -> str:
    parts: list[str] = []
    skill = _skill_of(str(step.get("skill") or ""))
    if skill:
        parts.append(f"【本步任务：{skill.get('name') or skill.get('id')}】\n{skill.get('prompt')}")
    else:
        parts.append(f"【本步任务：{step.get('name')}】")
    params = step.get("params") or {}
    if params:
        parts.append("【用户设定的参数】\n" + json.dumps(params, ensure_ascii=False, indent=2))
    if run.get("source"):
        parts.append("【原始输入】\n" + str(run["source"]))
    ups = _upstream(run, step)
    if ups:
        parts.append("【上游结果】\n" + ups)
    parts.append("直接给出结果本身。不要复述任务要求，不要写「好的」「以下是」这类开场话。")
    return "\n\n".join(parts)


async def _collect(agent: dict[str, Any], message: str, model: str,
                   run_id: str = "", step_id: str = "") -> tuple[str, float]:
    """收流并把过程吐出去。返回 (全文, 耗时秒)。

    边收边 `emit` 是这一层的全部意义。前端拿到的不是「跑完了」，
    而是一段一段长出来的正文 —— 用户能在第 3 秒就看出模型跑偏了。
    """
    chunks: list[str] = []
    buf: list[str] = []
    sent = 0
    started = time.time()
    last = 0.0

    def flush() -> None:
        nonlocal sent, last
        if not buf:
            return
        piece = "".join(buf)
        buf.clear()
        sent += len(piece)
        last = time.time()
        pipeline_runs.emit(run_id, "delta", piece, step_id,
                           {"chars": sent, "elapsed": round(last - started, 1)})

    async for chunk in providers.stream(agent, message, [], model, ""):
        if not chunk:
            continue
        chunks.append(chunk)
        buf.append(chunk)
        if sum(len(x) for x in buf) >= DELTA_FLUSH_CHARS or time.time() - last >= DELTA_FLUSH_SECS:
            flush()
    flush()
    return "".join(chunks), time.time() - started


def run_text(step: dict, run: dict) -> dict:
    """文本类步骤：调一次模型，把原文存进产物。"""
    rid = str(run.get("id") or "")
    sid = str(step.get("id") or "")
    agent, model = _pick_agent(str(step.get("provider") or ""), str(step.get("model") or ""))
    prompt = _compose(step, run)
    pipeline_runs.emit(rid, "stage",
                       f"上下文 {len(prompt)} 字，送给 {agent.get('name') or agent.get('id')} / {model}",
                       sid, {"prompt_chars": len(prompt), "model": model,
                             "provider": str(agent.get("id") or "")})
    # 纯文本任务关掉原生工具调用：否则模型可能顺手去建节点、改画布，
    # 而我们只是想要一段字。
    safe = dict(agent)
    safe["native_tools"] = False
    try:
        text, secs = asyncio.run(_collect(safe, prompt, model, rid, sid))
    except providers.ProviderError as exc:
        pipeline_runs.emit(rid, "error", f"模型调用失败：{exc}", sid)
        raise PipelineError(f"模型调用失败：{exc}") from exc
    if not text.strip():
        pipeline_runs.emit(rid, "error", "模型没有返回内容", sid)
        raise PipelineError("模型没有返回内容")
    pipeline_runs.emit(rid, "stage", f"收完 {len(text)} 字，用时 {secs:.1f}s", sid,
                       {"chars": len(text), "elapsed": round(secs, 1)})
    return {"text": text, "provider": str(agent.get("id") or ""),
            "model": model, "chars": len(text)}


def _nearest_text(run: dict, step: dict) -> str:
    """只取紧邻上游那一步的正文，不做 Markdown 包装。

    图像步骤要的是一段能直接喂模型的正向描述；`_upstream()` 的
    「### 步骤名」标题拼进去只会被当成画面内容的一部分。
    """
    last = ""
    for prev in run.get("steps") or []:
        if str(prev.get("id")) == str(step.get("id")):
            break
        arts = prev.get("artifacts")
        if isinstance(arts, dict) and isinstance(arts.get("text"), str) and arts["text"].strip():
            last = arts["text"]
    return last


def run_generate(step: dict, run: dict) -> dict:
    """图像 / 视频类步骤：提交一条生成任务，等它出片。

    为什么不让前端提交：前端提交要先把「节点 → 请求体」那一套在浏览器里做一遍，
    一旦用户切走窗口，`runTool` 的轮询和上下文一起消失，任务在跑但没人知道它在跑。
    后端提交则天然带着 `task_id`，重启也能接回来（`tasks._recover`）。

    产物只回 URL，**不建画布节点**：节点树是前端内存对象，后端写它会覆盖用户
    没保存的改动。要落到画布上，由面板「落到画布」按产物 URL 建节点 —— 那一步
    由前端做，因为它知道当前摆位。

    过程：ComfyUI 采样进度经 `progress_hub` 合成百分比，这里每 0.7 秒取一次，
    **只在文字变化时才 emit** —— 否则一条视频会往过程流里灌几千行「执行中」。
    """
    rid = str(run.get("id") or "")
    sid = str(step.get("id") or "")
    kind = str(step.get("kind") or "image")

    params = dict(step.get("params") or {})
    model_id = str(params.pop("model_id", "") or step.get("model") or "").strip()
    if not model_id:
        raise PipelineError(
            f"「{step.get('name')}」没选生成模型：在 AI 流程配置里给它指定一个"
            f"{'图片' if kind == 'image' else '视频'}模型")
    prompt = str(params.pop("prompt", "") or "").strip() or _nearest_text(run, step)
    if not prompt:
        raise PipelineError(f"「{step.get('name')}」没有提示词：上游没出正文，也没在参数里写 prompt")

    payload = {"model_id": model_id, "prompt": prompt, "params": params,
               "type": "pipeline"}
    pipeline_runs.emit(rid, "stage", f"提交 {model_id}（提示词 {len(prompt)} 字）", sid,
                       {"model": model_id, "prompt_chars": len(prompt)})
    try:
        task = gen_api.submit(payload)
    except Exception as exc:                # noqa: BLE001 - GenError 等一律转成这一步的失败
        pipeline_runs.emit(rid, "error", f"提交失败：{exc}", sid)
        raise PipelineError(f"提交失败：{exc}") from exc

    tid = str(task.get("id") or "")
    if not tid:
        raise PipelineError("提交后没拿到任务号，无法跟踪进度")
    pipeline_runs.emit(rid, "stage", f"已进队列（任务 {tid[:8]}），等待执行端", sid,
                       {"task_id": tid})

    deadline = time.time() + GEN_TIMEOUT
    last_line = ""
    last_emit = 0.0
    while time.time() < deadline:
        if pipeline_runs.cancelled(rid):
            # 取消要真的停：状态机在两 tick 之间才看取消标记，
            # 一条视频十分钟，这里不主动撤单就是「点了取消还在烧钱」。
            try:
                tasks.cancel(tid)
            except Exception:               # noqa: BLE001
                pass
            raise PipelineError("已取消")

        now = tasks.get(tid) or {}
        status = str(now.get("status") or "")
        progress = now.get("progress") if isinstance(now.get("progress"), dict) else {}

        if status == "succeeded":
            result = now.get("result") if isinstance(now.get("result"), dict) else {}
            items = [{"url": str(it.get("url") or ""), "kind": str(it.get("kind") or kind),
                      "name": str(it.get("name") or ""), "label": str(it.get("label") or "")}
                     for it in (result.get("items") or []) if isinstance(it, dict) and it.get("url")]
            if not items:
                raise PipelineError("任务跑完了但没有拿到产物（可能是工作流没有输出节点）")
            pipeline_runs.emit(rid, "stage", f"出片 {len(items)} 个", sid,
                               {"items": len(items), "elapsed": round(time.time() - (deadline - GEN_TIMEOUT), 1)})
            return {"kind": kind, "task_id": tid, "model_id": model_id,
                    "prompt": prompt[:500], "items": items,
                    "count": len(items),
                    "urls": [it["url"] for it in items]}

        if status in ("failed", "cancelled"):
            reason = str(now.get("error") or "执行失败")[:300]
            pipeline_runs.emit(rid, "error", reason, sid)
            raise PipelineError(reason)

        line = tasks.progress_text(now, progress) or "等待执行端"
        # 只有文案变了、且距上次至少一秒才记一行：
        # 采样百分比每次都在变，但「执行中」这三个字不变 —— 不节流就是几千行噪音。
        if line != last_line and time.time() - last_emit >= 1.0:
            last_emit = time.time()
            last_line = line
            pipeline_runs.emit(rid, "stage", line, sid,
                               {"status": status,
                                "percent": round(float(progress.get("percent") or 0) * 100)})
        time.sleep(GEN_POLL)

    try:
        tasks.cancel(tid)
    except Exception:                       # noqa: BLE001
        pass
    raise PipelineError(f"生成超时（等待上限 {GEN_TIMEOUT // 60} 分钟）")


def install() -> None:
    """把能跑的能力挂上去。没挂的能力执行时会被明确拒掉。

    图像 / 视频走 `run_generate`：同一套逻辑，差别只在模型目录里选的是哪一类模型。
    合成（compose）没接 —— 它要吃画布上多个镜头的排布，而后端不持有节点树，
    硬接会变成「凭磁盘副本猜用户当前摆了什么」，比不接更难查。
    """
    pipeline_runs.register("text", run_text)
    pipeline_runs.register("image", run_generate)
    pipeline_runs.register("video", run_generate)
