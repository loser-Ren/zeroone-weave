# -*- coding: utf-8 -*-
"""AI 助手配置与会话落盘（data/agents.json）。

设计要点，改动前先看这三条：

1. **API Key 只住服务端，而且不在这份 json 里。** 列表与 GET /agents/state 只回
   `has_key` + `key_hint`（末四位），整串 key 永远不出现在响应体里；`__clear__`
   是前端约定的「清除」哨兵。明文落 `secrets_store`（`data/secrets/agent_*.key`，
   0600），本文件只存 `key_ref`。改造前这里是明文 `_key`，谁把 `data/` 打包
   发出去排查问题，Key 就跟着走了。
   `_write_unlocked()` 是最后的闸门：无论上层怎么拼记录，写盘前一律把 `_key`
   搬进密钥文件并从 json 里摘掉，所以任何一条新代码路径都不会漏。
2. **删助手是软删。** 前端文案写的是「会话与绑定会保留，配置做软删」，所以删除
   是置 `deleted: true` 并改名归档，而不是从数组里 pop——否则老画布的 agent_id
   会瞬间失去绑定、会话历史也读不出来。
3. **会话按 (canvas_id, agent_id) 存。** 每个键只留最近 N 条正文消息，
   既让 /agents/state 能恢复上一轮，也不会把 json 撑大。

文件结构::

    {"agents": [...], "bindings": {"<canvas_id>": "<agent_id>"},
     "sessions": {"<canvas_id>::<agent_id>": [{"role":..., "content":...}]},
     "deleted": [...]}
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

from . import config, secrets_store

FILE = config.DATA_DIR / "agents.json"
_LOCK = threading.Lock()
MAX_MESSAGES = 60            # 单个会话保留的消息条数
MAX_CONTEXT_CHARS = 12000    # 单条消息超长时截断，防止 json 被一次粘贴撑爆

_ID_OK = re.compile(r"^[A-Za-z0-9_.\-]+$")

EMPTY: dict[str, Any] = {"agents": [], "bindings": {}, "sessions": {},
                         "threads": {}, "current_threads": {}, "deleted": []}

DEFAULT_SYSTEM_PROMPT = (
    "你是画布里的 AI 助手，能读画布、改提示词、建节点、批量编排、连线并触发生成。\n"
    "要执行画布操作，就在回复里附上工具调用块，格式：\n"
    "```agent-tool\n{\"tool\": \"<工具名>\", \"args\": {...}}\n```\n"
    "可以连续用多个工具块。只在你确实要操作时才用工具；其余时候正常回答，语言跟随用户。\n"
    "工具块必须单独成段（前后各留一个空行），块里只放一格 JSON，不要写注释或多余文字；"
    "先说要做什么，再跟工具块。\n"
    "工具（不要发明 get_node / create_node / move_node 之类的别名，只认下面这些）：\n"
    "- 读：canvas.stats / node.list(query,type,limit) / node.get(node_id) / asset.search(query)\n"
    "- 建：node.create(node_type=prompt|image|video|audio, text, x, y) / "
    "flow.batch(shots=[{prompt,name,duration,aspectRatio}], stages, reference_ids, auto_run, wait)\n"
    "  stages 写 [\"image\",\"video\"] 才会「首帧图 → 成片」两段；不写就只建视频节点。"
    "auto_run 先跑首帧；wait 开着时首帧回来后自动接着跑成片，"
    "一次调用就能走完整条链，产物在 shots[].image_url / shots[].video_url。\n"
    "- 改：prompt.set / prompt.append(node_id, text) / node.rename(node_id, name) / "
    "node.move(node_id, x, y 或 nodes=[{id,x,y}]) / "
    "node.set_params(node_ids[], params{model,aspectRatio,duration,seed}) / "
    "node.copy(node_ids[], count) / node.group(node_ids[], name)\n"
    "- 跑：node.generate(node_id, wait) / node.generate_many(node_ids[], wait) / "
    "node.delete（默认关闭）\n"
    "  wait 的单位是秒，也可以直接写 true（默认 600，最长 1800）。generate_many 和 "
    "flow.batch 默认就等；单条 node.generate 默认点了就返回，要等产物就显式写 wait:true。\n"
    "  等到产物之后直接讲结果（哪几条出片、产物是什么、哪几条没出、为什么），"
    "别再让用户催「生成了吗」；超时或没起来时返回值里是 pending / failed / error，"
    "照实说「还在跑」「没出片」，绝不要把排队说成完成。\n"
    "- 看：node.focus(node_id) / node.connect(from, to)\n"
    "批量作业（剧本 → 成片）按这个顺序，别跳步：拆镜头 → flow.batch 一次建链 → "
    "node.set_params 统一参数 → node.generate_many 生图 → 出片后再生成视频。"
    "生成是异步的，但 wait 会替你等：拿到产物再说结果，没拿到就说没拿到。\n"
    "提示词必须写进生成节点自身；提示词卡只是草稿，不参与生成。"
    "工作习惯（照做，这些能明显减少废操作）：\n"
    "- 先读后写：改节点前先 node.get 确认现状；不确定 id 先 node.list，不要凭记忆猜。\n"
    "- 用户说「这个 / 当前 / 选中的」指上下文里的选中节点，不要反问是哪个。\n"
    "- 上一轮工具结果里带了返回数据（节点 id / 资产地址 / 产物 URL）：引用真实值，\n"
    "  不要编造 id，也不要把已经成功的事再做一遍。\n"
    "- 生成失败、没出片或执行端不对劲，先 sys.check 体检（队列积压、最近失败原因\n"
    "  和修法），按建议处理后再汇报；不要空口道歉或让用户自己去查。\n"
    "- 批量建节点沿用默认间距和布局，不要手动堆在同一个位置；媒体节点保持原始比例。"
)

# 13 个画布工具按能力分组：read 基本无害，write 会改画布，
# delete 默认关闭。前端 isAllowed() 拿这份分组 + agent.capabilities 判定。
TOOL_GROUPS: dict[str, str] = {
    "canvas.stats": "read",
    "node.list": "read",
    "node.get": "read",
    "asset.search": "read",
    "prompt.set": "write",
    "prompt.append": "write",
    "node.create": "write",
    "node.move": "write",
    "node.rename": "write",
    "node.connect": "write",
    "node.focus": "write",
    "node.generate": "write",
    "node.delete": "delete",
    # 批量编排：页面里没有第二份实现，直接转给实况桥（canvas-live-bridge.js），
    # 和 MCP 走同一套执行器。加在这里才有权限分组，否则 isAllowed 会直接拦掉。
    "node.set_params": "write",
    "node.copy": "write",
    "node.generate_many": "write",
    "node.group": "write",
    "flow.batch": "write",
    "assets.save": "write",
    # 媒体工具：产物 = 新派生节点 + 连线（会写画布、插帧/放大还会花 GPU），归 write。
    # 实现只在 canvas-media-tools / h3-canvas 一份，这里只是协议登记。
    "media.op": "write",
    "media.crop": "write",
    "media.frame": "write",
    "media.interpolate": "write",
    "media.upscale": "write",
    "sys.check": "read",
    # 机检：只读一段文本、返回规则命中，不改任何东西。归 read 才不需要每次确认。
    "h3.lint": "read",
    # 确认卡：只是「把规格问清」，没有副作用，归 read；不登记就下不进协议文档，
    # 模型看不到这个工具，也就永远不会在开跑前停下来问用户。
    "ui.ask": "read",
    # 流水线：开跑与确认都算写（会花钱、会改产物）；查进度只读。
    # 单步执行靠 only_step 表达，所以不需要再拆一个「跑下一步」的工具。
    "pipeline.start": "write",
    "pipeline.status": "read",
    "pipeline.confirm": "write",
}

# 协议里有、但**没有前端执行分支**的工具。目前只有确认卡：它不是动作，
# 解析器会把它转成 ask 事件、前端渲染成表单；给执行器补一个空 case 只会让
# 后来的人以为它真的会做什么。契约测试按这份集合扣减（见 tests/test_core.py）。
NON_EXECUTABLE_TOOLS = frozenset({"ui.ask"})


def _read_unlocked() -> dict[str, Any]:
    if not FILE.is_file():
        return copy.deepcopy(EMPTY)
    try:
        text = FILE.read_text(encoding="utf-8")
    except OSError:
        return copy.deepcopy(EMPTY)
    try:
        data = json.loads(text)
    except ValueError:
        return copy.deepcopy(EMPTY)
    if not isinstance(data, dict):
        return copy.deepcopy(EMPTY)
    out = copy.deepcopy(EMPTY)
    for key in ("agents", "deleted"):
        value = data.get(key)
        if isinstance(value, list):
            out[key] = value
    for key in ("bindings", "sessions", "threads", "current_threads"):
        value = data.get(key)
        if isinstance(value, dict):
            out[key] = value
    # 读的时候按 ref 把明文补回内存：provider 层照旧只认 `_key`，一行不用改。
    # 补进来的明文只活在这次 read 的副本里，`_write_unlocked` 会再摘掉。
    #
    # 注意这里**不能**无条件赋值：老数据只有明文 `_key`、没有 `key_ref`，
    # 无条件写成 read("") 会把唯一一份 Key 直接抹掉（这个坑真踩过一次）。
    for agent in out["agents"]:
        if not isinstance(agent, dict):
            continue
        ref = str(agent.get("key_ref") or "")
        if ref:
            agent["_key"] = secrets_store.read(ref)
        # 没有 ref 就保留 json 里原有的 `_key`，等写盘时由闸门搬进密钥文件
        else:
            agent["_key"] = str(agent.get("_key") or "")
    return out


def _write_unlocked(data: dict[str, Any]) -> None:
    """写盘前把 `_key` 搬进密钥文件——这是明文不落盘的唯一保证。

    放在这里而不是 `upsert()` 里：`write()` 还可能被其它路径（导入、批量改）
    直接调用，闸门必须在最底层，否则「某条路径忘了处理」就又是一次明文落盘。
    """
    clean = copy.deepcopy(data)
    for agent in clean.get("agents") or []:
        if not isinstance(agent, dict):
            continue
        raw = str(agent.pop("_key", "") or "").strip()
        clear = bool(agent.pop("_clear_key", False))
        ref = str(agent.get("key_ref") or "") or secret_ref(str(agent.get("id") or ""))
        if clear:
            secrets_store.remove(ref)
            agent["key_ref"] = ""
            continue
        if raw:
            try:
                agent["key_ref"] = secrets_store.save(ref, raw)
            except secrets_store.SecretError:
                # 写不进密钥文件（磁盘满/权限）时**宁可让 Key 丢失**：
                # 回退成明文落盘等于把这次的防护全部作废。
                agent["key_ref"] = ""
            continue
        agent["key_ref"] = ref if secrets_store.exists(ref) else ""
    FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(clean, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(FILE.parent), prefix=".agents-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read() -> dict[str, Any]:
    with _LOCK:
        _migrate_locked()
        return _read_unlocked()


def secret_ref(agent_id: str) -> str:
    """一条助手记录的凭据引用名。`agent_` 前缀与 provider 的 `prov_` 分域，不会撞。"""
    return "agent_" + (secrets_store.safe_ref(agent_id) or "unknown")


_MIGRATED = [False]


def _migrate_locked() -> None:
    """把历史明文 `_key` 搬进密钥文件，只做一次。

    老版本的 `data/agents.json` 里 `_key` 是明文。不迁移的话，用户的 Key 会一直
    留在 json 里——改代码不改数据等于没改。这里在首次读取时顺手搬一次，
    `_write_unlocked` 的闸门负责真正的搬运与摘除。
    """
    if _MIGRATED[0]:
        return
    _MIGRATED[0] = True
    try:
        if not FILE.is_file():
            return
        raw = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    rows = raw.get("agents") if isinstance(raw, dict) else None
    plain = [a for a in (rows or [])
             if isinstance(a, dict) and str(a.get("_key") or "").strip()]
    if not plain:
        return
    try:
        _write_unlocked(_read_unlocked())
    except OSError:
        # 迁移失败不能挡住读：这次先按明文用，下次写入时闸门还会再搬一次
        _MIGRATED[0] = False


def write(data: dict[str, Any]) -> None:
    with _LOCK:
        _write_unlocked(data)


def mutate(fn: Callable[[dict[str, Any]], Any]) -> Any:
    """一次「读 → 改 → 写」在锁里完成。

    会话线程是高频写（每次对话两条消息），`read()` + `write()` 两次进锁
    中间会插进别的写入，后写的把前一次整份覆盖掉。所有增量修改都走这里。
    """
    with _LOCK:
        _migrate_locked()
        data = _read_unlocked()
        result = fn(data)
        _write_unlocked(data)
        return result


def hint_of(key: str) -> str:
    """Key 的可见部分：只留末四位，前面统一打点。太短的（<8）一位都不显示。"""
    key = str(key or "")
    if not key:
        return ""
    return "••••" + key[-4:] if len(key) >= 8 else "••••"


def public(agent: dict[str, Any]) -> dict[str, Any]:
    """把一个 agent 转成可以给前端的形状——不含 key 本体。"""
    agent = dict(agent or {})
    agent.pop("api_key", None)
    agent.pop("_clear_key", None)
    key = str(agent.get("_key", ""))
    if not key and agent.get("key_ref"):
        key = secrets_store.read(str(agent.get("key_ref")))
    agent["has_key"] = bool(key)
    agent["key_hint"] = hint_of(key)
    agent.pop("_key", None)
    agent.setdefault("type", "openai-http")
    agent.setdefault("transport", "http")
    caps = agent.get("capabilities") or {}
    agent["capabilities"] = {
        "read": caps.get("read", True),
        "write": caps.get("write", True),
        "delete": bool(caps.get("delete", False)),
    }
    return agent


def list_agents(include_disabled: bool = False) -> list[dict[str, Any]]:
    data = read()
    agents = [public(a) for a in data.get("agents", []) if isinstance(a, dict)]
    agents = [a for a in agents if not a.get("deleted")]
    if not include_disabled:
        agents = [a for a in agents if a.get("enabled", True)]
    return agents


def get_agent(agent_id: str, raw: bool = False) -> dict[str, Any] | None:
    if not agent_id:
        return None
    data = read()
    for item in data.get("agents", []):
        if isinstance(item, dict) and item.get("id") == agent_id:
            return copy.deepcopy(item) if raw else public(item)
    return None


def new_id(name: str = "") -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:24]
    stamp = uuid.uuid4().hex[:6]
    return f"{base}-{stamp}" if base else f"agent-{stamp}"


def _normalize_models(value: Any) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,，\n]+", value)
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def sanitize(payload: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """把前端表单收敛成一条 agent 记录。key 走 `_key` 字段，不进 public 形状。"""
    src = dict(existing or {})
    out: dict[str, Any] = {
        "id": str(src.get("id") or "").strip(),
        "name": str(payload.get("name") or src.get("name") or "新助手").strip()[:60] or "新助手",
        "base_url": str(payload.get("base_url") if payload.get("base_url") is not None
                        else src.get("base_url") or "").strip(),
        "models": _normalize_models(payload.get("models") if "models" in payload
                                    else src.get("models")),
        "system_prompt": str(payload.get("system_prompt") if payload.get("system_prompt") is not None
                             else src.get("system_prompt") or "").strip(),
        "temperature": _clamp(payload.get("temperature", src.get("temperature", 0.7)), 0.0, 2.0, 0.7),
        # 0 / 留空 = 不传 max_tokens，由上游模型按自身默认上限输出（见 openai_http）。
        "max_tokens": int(_clamp(payload.get("max_tokens", src.get("max_tokens", 0)), 0, 32000, 0)),
        # 上下文预算（字）。0 = 跟随模型窗口自动算（见 agent_context）——这是默认，
        # 也是推荐值：128K 的模型就该读十几万字，不该被一个写死的 2.4 万卡住。
        # 只有自建网关窗口特别小、想再压一压时才填：填了也只会更小，不会更大
        # （比窗口还大就等于发一个注定被 400 顶回来的请求）。
        "max_context_chars": int(_clamp(
            payload.get("max_context_chars", src.get("max_context_chars", 0)),
            0, 4000000, 0)),
        "enabled": bool(payload.get("enabled", src.get("enabled", True))),
        "type": str(payload.get("type") or src.get("type") or "openai-http").strip()[:32],
        "transport": str(payload.get("transport") or src.get("transport") or "http").strip()[:16],
        "exec": str(payload.get("exec") if payload.get("exec") is not None
                    else src.get("exec") or "").strip()[:255],
        "endpoint": str(payload.get("endpoint") if payload.get("endpoint") is not None
                        else src.get("endpoint") or "").strip()[:255],
        # 关联「设置 → 模型接入」的一条连接与其下某个文本模型。只是引用 id：
        # 地址 / Key / 真实模型名都在运行时从 provider_store 读，这里不复制任何凭据。
        # 不传就沿用原值，兼容老配置；空串表示「不关联，用手填的那套」。
        "provider_ref": str(payload.get("provider_ref") if payload.get("provider_ref") is not None
                            else src.get("provider_ref") or "").strip()[:64],
        "model_ref": str(payload.get("model_ref") if payload.get("model_ref") is not None
                         else src.get("model_ref") or "").strip()[:120],
        # 看图能力：auto（默认，按模型名猜）/ on（强制发图）/ off（从不发图）。
        # 名字里看不出会不会看图的模型（自建网关、改名发布的视觉模型）用这个后门。
        "vision": vision_mode(payload.get("vision") if "vision" in payload else src.get("vision")),
        "created_at": src.get("created_at") or int(time.time() * 1000),
        "updated_at": int(time.time() * 1000),
    }
    caps_in = payload.get("capabilities") or src.get("capabilities") or {}
    out["capabilities"] = {
        "read": bool(caps_in.get("read", True)),
        "write": bool(caps_in.get("write", True)),
        "delete": bool(caps_in.get("delete", False)),
    }
    key = payload.get("api_key")
    if key is None:
        # 没传 api_key 就沿用原值（**不要**用空值覆盖，否则改个温度就丢 Key）
        out["_key"] = str(src.get("_key") or "")
    elif str(key).strip() == "__clear__":
        out["_key"] = ""
        # 显式清除要连密钥文件一起删，不能只把 json 里的字段抹掉
        out["_clear_key"] = True
    else:
        out["_key"] = str(key).strip()
    return out


def vision_mode(value: Any) -> str:
    """规范 ``vision`` 字段：auto / on / off。别的值一律当 auto（猜）。

    为什么要有 on / off：模型名只是启发式（`-vl`、`flash`、`4o` 之类），
    自建网关与改名发布的视觉模型会落空；反过来，某个纯文本模型名字里恰好
    带这些片段时，off 能直接掐掉，不发一张注定被拒的图。
    """
    if isinstance(value, bool):
        return "on" if value else "off"
    text = str(value or "").strip().lower()
    return text if text in ("auto", "on", "off") else "auto"


def _clamp(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback
    if num != num:  # NaN
        return fallback
    return max(low, min(high, num))


def upsert(payload: dict[str, Any], agent_id: str = "") -> dict[str, Any]:
    agent_id = str(agent_id or payload.get("id") or "").strip()
    if agent_id and not _ID_OK.match(agent_id):
        raise ValueError("助手 id 只能包含字母、数字、下划线、点与连字符")
    data = read()
    agents = [a for a in data.get("agents", []) if isinstance(a, dict)]
    existing = None
    if agent_id:
        existing = next((a for a in agents if a.get("id") == agent_id), None)
    record = sanitize(payload, existing)
    if existing is None:
        record["id"] = agent_id if agent_id else new_id(record.get("name"))
        agents.append(record)
    else:
        record["id"] = agent_id
        agents = [record if a.get("id") == agent_id else a for a in agents]
    data["agents"] = agents
    write(data)
    return public(record)


def soft_delete(agent_id: str) -> dict[str, Any]:
    """软删：保留 id 与会话，只标记 deleted 并把名字归档。"""
    data = read()
    agents = [a for a in data.get("agents", []) if isinstance(a, dict)]
    hit = next((a for a in agents if a.get("id") == agent_id), None)
    if hit is None:
        raise KeyError(agent_id)
    hit["deleted"] = True
    hit["enabled"] = False
    hit["deleted_at"] = int(time.time() * 1000)
    hit["archived_name"] = hit.get("name", "")
    hit["name"] = f"（已删除）{hit.get('name', agent_id)}"
    data["agents"] = agents
    data.setdefault("deleted", []).append(agent_id)
    write(data)
    return public(hit)


def bind(canvas_id: str, agent_id: str) -> dict[str, Any]:
    canvas_id = str(canvas_id or "").strip()
    agent_id = str(agent_id or "").strip()
    if not canvas_id:
        raise ValueError("缺少 canvas_id")
    data = read()
    bindings = data.setdefault("bindings", {})
    if agent_id:
        agent = next((a for a in data.get("agents", []) if isinstance(a, dict)
                      and a.get("id") == agent_id), None)
        if agent is None:
            raise KeyError(agent_id)
        bindings[canvas_id] = agent_id
    else:
        bindings.pop(canvas_id, None)
    write(data)
    return {"canvas_id": canvas_id, "agent_id": bindings.get(canvas_id, "")}


def binding_of(canvas_id: str) -> str:
    if not canvas_id:
        return ""
    data = read()
    known = {a.get("id") for a in data.get("agents", []) if isinstance(a, dict)}
    hit = str((data.get("bindings") or {}).get(str(canvas_id)) or "")
    return hit if hit in known else ""


def session_key(canvas_id: str, agent_id: str) -> str:
    return f"{canvas_id}::{agent_id}"


def save_session(canvas_id: str, agent_id: str, messages: list[dict[str, Any]]) -> int:
    """覆盖式保存（前端每次发完整 messages），只留最近 MAX_MESSAGES 条。"""
    canvas_id = str(canvas_id or "").strip()
    agent_id = str(agent_id or "").strip()
    if not canvas_id or not agent_id:
        return 0
    clean: list[dict[str, Any]] = []
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "")
        if role not in ("user", "assistant") or not content.strip():
            continue
        clean.append({"role": role, "content": content[:MAX_CONTEXT_CHARS]})
    clean = clean[-MAX_MESSAGES:]
    data = read()
    sessions = data.setdefault("sessions", {})
    if clean:
        sessions[session_key(canvas_id, agent_id)] = clean
    else:
        sessions.pop(session_key(canvas_id, agent_id), None)
    write(data)
    return len(clean)


def load_session(canvas_id: str, agent_id: str) -> list[dict[str, Any]]:
    data = read()
    return list((data.get("sessions") or {}).get(session_key(canvas_id, agent_id)) or [])


def clear_session(canvas_id: str, agent_id: str = "") -> int:
    data = read()
    sessions = data.setdefault("sessions", {})
    keys = [k for k in list(sessions) if str(k).startswith(str(canvas_id or "") + "::")
            and (not agent_id or str(k).endswith("::" + str(agent_id)))]
    for key in keys:
        sessions.pop(key, None)
    write(data)
    return len(keys)


def state_for(canvas_id: str) -> dict[str, Any]:
    """前端 /agents/state 一次拿全：助手清单 + 工具分组 + 当前绑定 + 上轮会话。"""
    agents = list_agents()
    agent_id = binding_of(canvas_id)
    if not agent_id and agents:
        agent_id = ""
    return {
        "agents": agents,
        "tools": TOOL_GROUPS,
        "agent_id": agent_id,
        "messages": load_session(canvas_id, agent_id) if agent_id else [],
    }
